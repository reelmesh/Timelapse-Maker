"""Approved reference-area/brightness workspace; one cancellable analysis job and a bounded graph."""
from dataclasses import replace

from gi.repository import GLib, Gtk

from .deflicker import ExposureSession
from .engine import TimingMap
from .framing import drag_rect, fit_image, hit_test
from .runner import FFmpegRunner


class DeflickerEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, vexpand=True)
        self.owner = owner
        self.sequence = self.settings = None
        self.session = ExposureSession()
        self.graph_points = ()
        self._context = self._wanted = self._result_key = self._failed_key = None
        self._pending = self._runner = self._drag = self._error = None
        self._generation = 0; self._syncing = False
        pair = Gtk.Box(spacing=36, homogeneous=True, vexpand=True)
        self.left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        self.hint = Gtk.Label(label='Drag a stable reference area, or analyze the full frame.', xalign=0, wrap=True,
                              css_classes=['dim-label'])
        pair.append(self.left)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True, vexpand=True)
        self.caption = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label']); panel.append(self.caption)
        self.graph = Gtk.DrawingArea(height_request=150, hexpand=True, vexpand=True)
        self.graph.set_draw_func(self._draw_graph); panel.append(self.graph)
        graph_click = Gtk.GestureClick(); graph_click.connect('pressed', self._graph_clicked); self.graph.add_controller(graph_click)
        panel.append(Gtk.Label(label='<span foreground="#a8b3ad">━ Source brightness</span>     <span foreground="#c4ed91">━ Correction preview</span>', use_markup=True, xalign=0))
        panel.append(Gtk.Separator(margin_top=4, margin_bottom=4))
        under_image = Gtk.Box(spacing=16)
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.START)
        self.enabled = Gtk.ToggleButton(label='Turn on Deflicker', css_classes=['deflicker-enable'])
        self.enabled.connect('toggled', lambda *_: self._change(deflicker_enabled=self.enabled.get_active()))
        buttons.append(self.enabled)
        full = Gtk.Button(label='Use full frame')
        full.connect('clicked', lambda *_: self._change(deflicker_region=None)); buttons.append(full)
        under_image.append(buttons)
        self.coordinates = Gtk.Grid(row_spacing=8, column_spacing=8, hexpand=True, halign=Gtk.Align.END)
        self.fields = []
        for i, label in enumerate(('X', 'Y', 'Width', 'Height')):
            field = Gtk.SpinButton.new_with_range(0 if i<2 else 2, 32768, 1); field.set_width_chars(4)
            field.update_property([Gtk.AccessibleProperty.LABEL], [f'Reference area {label.lower()} in source pixels'])
            field.connect('value-changed', self._numeric_region)
            self.coordinates.attach(Gtk.Label(label=label, mnemonic_widget=field), (i%2)*2, i//2, 1, 1)
            self.coordinates.attach(field, (i%2)*2+1, i//2, 1, 1); self.fields.append(field)
        under_image.append(self.coordinates)
        self.left.append(under_image); self.left.append(self.hint)
        self.strength = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.strength.set_draw_value(False); self.strength.set_hexpand(True)
        self.strength.update_property([Gtk.AccessibleProperty.LABEL], ['Deflicker strength percent'])
        self.percent = Gtk.Label(width_chars=4, css_classes=['monospace'])
        row = Gtk.Box(spacing=16); row.append(Gtk.Label(label='Strength', mnemonic_widget=self.strength))
        row.append(self.strength); row.append(self.percent); panel.append(row)
        self.strength.connect('value-changed', lambda *_: self._change(deflicker_strength=self.strength.get_value()/100))
        self.window = Gtk.SpinButton.new_with_range(3, 301, 2); self.window.set_numeric(True); self.window.set_width_chars(5)
        row = Gtk.Box(spacing=16); row.append(Gtk.Label(label='Analysis window · frames', mnemonic_widget=self.window)); row.append(self.window)
        self.window.connect('value-changed', self._window_changed); panel.append(row)
        row.append(Gtk.Label(label='Larger windows smooth brightness over more frames.',
                             xalign=0, wrap=True, max_width_chars=24, hexpand=True, css_classes=['dim-label']))
        self.refresh = Gtk.Button(label='Analyze again', halign=Gtk.Align.START)
        self.refresh.connect('clicked', lambda *_: self._schedule(force=True))
        actions = Gtk.Box(spacing=12); actions.append(self.refresh); panel.append(actions)
        self.progress = Gtk.ProgressBar(show_text=True); panel.append(self.progress)
        self.compare = Gtk.CheckButton(label='Show correction')
        self.compare.connect('toggled', self._compare_changed); actions.append(self.compare)
        self.status = Gtk.Label(xalign=1, wrap=True, max_width_chars=24, hexpand=True, css_classes=['dim-label']); actions.append(self.status)
        pair.append(Gtk.ScrolledWindow(child=panel, hscrollbar_policy=Gtk.PolicyType.NEVER, hexpand=True, vexpand=True))
        self.append(pair)
        self.footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.append(self.footer)

    @property
    def ready(self):
        return self._wanted is not None and self._result_key == self._wanted and self._runner is None

    def set_context(self, sequence, settings):
        context = (sequence, settings)
        self.sequence, self.settings = sequence, settings
        self.set_sensitive(sequence is not None)
        if context != self._context:
            self._context = context; self._syncing = True
            try:
                self.enabled.set_active(settings.deflicker_enabled)
                self.enabled.set_label('Turn off Deflicker' if settings.deflicker_enabled else 'Turn on Deflicker')
                if settings.deflicker_enabled: self.enabled.add_css_class('suggested-action')
                else: self.enabled.remove_css_class('suggested-action')
                self.strength.set_value(settings.deflicker_strength*100)
                self.percent.set_label(f'{settings.deflicker_strength*100:.0f}%')
                self.window.set_value(settings.deflicker_window)
            finally: self._syncing = False
            self.sync_region()
        if self.owner._deflicker_visible():
            self.owner.source_heading.set_label("Correction preview" if self.compare.get_active() else "Reference area")
            self.hint.set_label('Turn off Show correction to edit the reference area.' if self.compare.get_active() else
                                'Drag a stable reference area, or analyze the full frame.')
        if sequence:
            count = TimingMap(settings, sequence.frame_count).trimmed_count
            self.caption.set_label(f'Reference brightness across {count:,} included source frames')
        else: self.caption.set_label('Choose a sequence')
        # Source brightness is analyzed while the tool is visible, even bypassed; elsewhere only when enabled.
        needed = sequence is not None and self.owner.tabs['Timing'].get_active() and (
            settings.deflicker_enabled or self.owner._deflicker_visible())
        wanted = (ExposureSession.analysis_key(sequence, settings), settings.deflicker_strength, settings.deflicker_window) if needed else None
        if wanted != self._wanted:
            self.graph_points = ()
            self._generation += 1; self._wanted = wanted; self._pending = None; self._failed_key = self._error = None
            if self._runner: self._runner.cancel()
        if wanted is None:
            self.status.set_label('Deflicker is bypassed.' if sequence else 'Choose a sequence')
            self.progress.set_visible(False)
        elif self.ready:
            self._ready_status()
        elif self._failed_key != wanted:
            self._schedule()
        self.graph.queue_draw()

    def _schedule(self, force=False):
        if self._wanted is None: return
        if force:
            self._generation += 1; self._result_key = self._failed_key = self._error = None
            if self._runner: self._runner.cancel()
        force = force or bool(self._pending and self._pending[0] == self._generation and self._pending[3])
        self._pending = (self._generation, self.sequence, self.settings, force)
        self.status.set_label('Analyzing source brightness…'); self.progress.set_visible(True); self.progress.set_fraction(0)
        self.graph.queue_draw()
        self._start()

    def _start(self):
        if self._runner is not None or self._pending is None: return
        generation, sequence, settings, force = self._pending; self._pending = None
        self._result_key = None
        self.owner._clear_playback(); self.owner._cancel_still_preview()
        runner = self._runner = FFmpegRunner()
        try: self.owner._submit_image_work(self._worker, generation, sequence, settings, force, runner, self.session)
        except RuntimeError as error: self._done(generation, str(error))

    def _worker(self, generation, sequence, settings, force, runner, session):
        error = None
        try:
            if force: session.close()
            session.prepare(sequence, settings, self.owner._preview_cache_root()/'deflicker', runner,
                            lambda n,total: GLib.idle_add(self._progress, generation, n, total))
            if runner._cancelled.is_set(): raise ValueError('Analysis cancelled')
        except Exception as failure: error = str(failure)
        GLib.idle_add(self._done, generation, error)

    def _progress(self, generation, value, total):
        if generation == self._generation and self._wanted is not None:
            self.progress.set_fraction(value/max(1,total)); self.progress.set_text(f'{value:,} / {total:,} source frames')
            self.graph.queue_draw()
        return False

    def _done(self, generation, error):
        self._runner = None
        if generation == self._generation and self._wanted is not None:
            self._pending = None
            self.progress.set_visible(False)
            if error:
                self._failed_key = self._wanted; self.graph_points = (); self._error = error
                self.status.set_label(f'Analysis unavailable: {error}')
            else:
                self._result_key = self._wanted; self.graph_points = self.session.graph
                self._ready_status()
            self.graph.queue_draw()
            self.owner._cancel_still_preview(); self.owner._update_preview()
        self._start()
        return False

    def _ready_status(self):
        if not self.settings.deflicker_enabled:
            self.status.set_label('Deflicker is bypassed.'); return
        s = self.session.summary
        self.status.set_label(f"Ready · {s['unreliable_frames']:,} unreliable frames · {s['limited_frames']:,} corrections limited to 1 EV")

    def set_compare(self, active: bool):
        """Drive the before/after comparison from outside (replaces the checkbox)."""
        self.compare.set_active(active)

    def cancel(self, clear=False):
        self._generation += 1; self._pending = self._wanted = self._result_key = self._failed_key = self._error = None
        if self._runner: self._runner.cancel()
        if clear:
            previous, self.session = self.session, ExposureSession()
            self.graph_points = (); self._context = None
            try: self.owner._submit_image_work(previous.close)
            except RuntimeError: previous.close()

    def _change(self, **values):
        if self._syncing or self.sequence is None: return
        self.owner._set_timing_settings(replace(self.settings, **values))

    def _window_changed(self, *_):
        if self._syncing: return
        value = min(301, self.window.get_value_as_int() | 1)
        self._syncing = True
        try: self.window.set_value(value)
        finally: self._syncing = False
        self._change(deflicker_window=value)

    def _compare_changed(self, *_):
        self.owner.play_button.set_active(False)
        self.owner._update_preview()

    def sync_region(self):
        bounds = self.owner._preview_size
        region = self.settings.deflicker_region if self.settings else None
        if bounds is None: return
        self._syncing = True
        try:
            for field,value in zip(self.fields,region or (0,0,*bounds)): field.set_value(value)
        finally: self._syncing = False

    def _numeric_region(self, *_):
        if self._syncing or self.owner._preview_size is None: return
        x,y,w,h = (f.get_value_as_int() for f in self.fields)
        sw,sh = self.owner._preview_size
        x,y = min(x,sw-2),min(y,sh-2); w,h = min(w,sw-x),min(h,sh-y)
        self._change(deflicker_region=(x,y,w,h))
        self.sync_region()

    def _begin(self, _gesture, x, y):
        self._drag = None
        if self.compare.get_active() or not self.owner._preview_size: return
        area = self.owner.preview_area; bounds = self.owner._preview_size
        ox,oy,scale = fit_image(area.get_width(),area.get_height(),*bounds)
        point = (round((x-ox)/scale),round((y-oy)/scale))
        if not (0<=point[0]<bounds[0] and 0<=point[1]<bounds[1]): return
        region=self.settings.deflicker_region
        self.owner.play_button.set_active(False)
        self._drag=(x,y,point,region,hit_test(region,*point,6/scale),bounds,scale)
        self._draft=region

    def _move(self, _gesture, dx, dy):
        if not self._drag: return
        _,_,start,region,mode,bounds,scale=self._drag
        end=(round(start[0]+dx/scale),round(start[1]+dy/scale))
        self._draft=drag_rect(mode,region,start,end,bounds)
        self.owner.preview_area.queue_draw()

    def _end(self, gesture, dx, dy):
        if not self._drag: return
        self._move(gesture,dx,dy); region=self._draft; self._drag=None
        self._change(deflicker_region=region)

    def draw_region(self, ctx, width, height):
        if not self.settings or not self.owner._preview_size or self.compare.get_active(): return
        region=self._draft if self._drag else self.settings.deflicker_region
        if region:
            ox,oy,scale=fit_image(width,height,*self.owner._preview_size)
            x,y,w,h=region
            ctx.set_source_rgb(.77,.93,.57);ctx.set_line_width(1.5)
            ctx.rectangle(ox+x*scale,oy+y*scale,w*scale,h*scale);ctx.stroke()
            for px in (x,x+w):
                for py in (y,y+h): ctx.rectangle(ox+px*scale-3,oy+py*scale-3,6,6)
            ctx.fill()

    def _graph_clicked(self, _gesture, _n, x, _y):
        if not self.sequence: return
        timing=TimingMap(self.settings,self.sequence.frame_count)
        i=round(max(0,min(1,(x-16)/max(1,self.graph.get_width()-32)))*(timing.trimmed_count-1))
        self.owner.preview_slider.set_value(min(timing.moving_frames-1,timing.source_tick(i)))

    def _draw_graph(self, _area, ctx, width, height):
        left,right,top,bottom=16,width-16,16,height-30
        ctx.set_line_width(1);ctx.set_source_rgba(.65,.7,.66,.25)
        for i in range(4):
            y=top+(bottom-top)*i/3;ctx.move_to(left,y);ctx.line_to(right,y);ctx.stroke()
        points=[p for p in self.graph_points if p[3]]
        if not points:
            self._draw_empty(ctx,width,(top+bottom)/2); return
        columns=((1,(.66,.7,.68)),(2,(.77,.93,.57))) if self.settings.deflicker_enabled else ((1,(.66,.7,.68)),)
        low=min(p[c] for p in points for c,_ in columns);high=max(p[c] for p in points for c,_ in columns)
        pad=max(.05,(high-low)*.1);low-=pad;high+=pad
        count=max(1,self.graph_points[-1][0])
        for column,color in columns:
            ctx.set_source_rgb(*color);ctx.set_line_width(1.5)
            for j,p in enumerate(points):
                value=p[column]
                x=left+p[0]/count*(right-left);y=bottom-(value-low)/(high-low)*(bottom-top)
                (ctx.move_to if j==0 else ctx.line_to)(x,y)
            ctx.stroke()
        ctx.set_source_rgb(.66,.7,.68);ctx.set_font_size(11)
        first=self.settings.trim_start+1
        for fraction in (0,.5,1):
            label=f'{first+round(count*fraction):03}'
            ctx.move_to(left+(right-left)*fraction-(len(label)*6 if fraction==1 else 0),height-8);ctx.show_text(label)

    def _draw_empty(self, ctx, width, middle):
        if self.sequence is None: lines = ('Choose a sequence',)
        elif self._error: lines = (f'Analysis unavailable: {self._error}', 'Use Analyze again to retry.')
        elif self.ready: lines = ('No reliable brightness samples in this reference area.', 'Drag a smaller area over a steady, mid-tone surface.')
        elif self._wanted is not None:
            lines = (f'Analyzing brightness… {self.progress.get_fraction()*100:.0f}%',)
        else: return
        ctx.set_source_rgb(.66,.7,.68)
        for i,(text,size) in enumerate(zip(lines,(13,11))):
            ctx.set_font_size(size)
            extents=ctx.text_extents(text)
            ctx.move_to(max(16,(width-extents.x_advance)/2),middle+i*20);ctx.show_text(text)
