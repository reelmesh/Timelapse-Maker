"""Approved reference-area/brightness workspace; one cancellable analysis job and a bounded graph."""
from bisect import bisect_left
from dataclasses import replace
import math

from gi.repository import GLib, Gtk

from .window_lifetime import own_controller
from .deflicker import ExposureSession, curve_key
from .engine import TimingMap
from .exposure_controls import ReferenceControls
from .framing import drag_rect, hit_test
from .palette import CURVE, LINE_STRONG, MUTED
from .reference_exposure import UNRELIABLE
from .retime_ui import GRAB, clip_plot, draw_labels, draw_cuts, draw_playhead, draw_readout, focus_keys, kept_at, kept_x, playhead_cursor
from .runner import FFmpegRunner


def _label(text, widget=None):
    """Inspector form label: dim 96 px column, wraps instead of widening the column."""
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=12, width_request=96,
                     mnemonic_widget=widget, css_classes=['form-label'])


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
        self.playhead = self._timing = self._scrub = None
        self.hint = Gtk.Label(label='Drag a stable reference area, or analyze the full frame.', xalign=0, wrap=True,
                              max_width_chars=34, css_classes=['dim-label'])
        # The Edit workspace takes the graph and controls into its shared panes.
        self.graph = Gtk.DrawingArea(height_request=120, hexpand=True, vexpand=True)
        self.graph.set_draw_func(self._draw_graph); self.append(self.graph)
        graph_drag = Gtk.GestureDrag(); graph_drag.connect('drag-begin', self._graph_begin)
        graph_drag.connect('drag-update', self._graph_move); graph_drag.connect('drag-end', self._graph_end)
        own_controller(self.graph, graph_drag)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', lambda _c, x, _y: playhead_cursor(self.graph, self._near_playhead(x)))
        motion.connect('leave', lambda *_: playhead_cursor(self.graph, False)); own_controller(self.graph, motion)
        focus_keys(self.graph, owner)
        panel = self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['inspector-form'])
        self.caption = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=['dim-label']); panel.append(self.caption)
        panel.append(Gtk.Label(label='<span foreground="#a6aeb1">━ Source brightness</span>\n<span foreground="#84c8d1">━ Correction preview</span>', use_markup=True, xalign=0))
        panel.append(Gtk.Separator(margin_top=4, margin_bottom=4))
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.START)
        self.enabled = Gtk.CheckButton(label='Apply deflicker', css_classes=['tool-enable'])
        self.enabled.connect('toggled', lambda *_: self._change(deflicker_enabled=self.enabled.get_active()))
        buttons.append(self.enabled)
        full = Gtk.Button(label='Use full frame')
        self.references = ReferenceControls(self)
        full.connect('clicked', lambda *_: self.references.update_region(None)); buttons.append(full)
        self.coordinates = Gtk.Grid(row_spacing=6, column_spacing=6, hexpand=True)
        self.fields = []
        for i, label in enumerate(('X', 'Y', 'Width', 'Height')):
            field = Gtk.SpinButton.new_with_range(0 if i<2 else 2, 32768, 1); field.set_width_chars(5)
            field.add_css_class('compact-spin')
            field.set_hexpand(True)
            field.update_property([Gtk.AccessibleProperty.LABEL], [f'Reference area {label.lower()} in source pixels'])
            field.connect('value-changed', self._numeric_region)
            self.coordinates.attach(Gtk.Label(label=label, xalign=0, mnemonic_widget=field), i % 2, 2 * (i // 2), 1, 1)
            self.coordinates.attach(field, i % 2, 2 * (i // 2) + 1, 1, 1)
            self.fields.append(field)
        form = Gtk.Grid(row_spacing=6, column_spacing=8)
        self.strength = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.strength.set_draw_value(False); self.strength.set_hexpand(True)
        self.strength.update_property([Gtk.AccessibleProperty.LABEL], ['Deflicker strength percent'])
        self.percent = Gtk.Label(width_chars=4, css_classes=['monospace'])
        row = Gtk.Box(spacing=8); row.append(self.strength); row.append(self.percent)
        form.attach(_label('Strength', self.strength), 0, 0, 1, 1); form.attach(row, 1, 0, 1, 1)
        self.strength.connect('value-changed', lambda *_: self._change(deflicker_strength=self.strength.get_value()/100))
        self.window = Gtk.SpinButton.new_with_range(3, 301, 2); self.window.set_numeric(True); self.window.set_width_chars(5)
        self.window.set_halign(Gtk.Align.START)
        form.attach(_label('Analysis window · frames', self.window), 0, 1, 1, 1); form.attach(self.window, 1, 1, 1, 1)
        self.window.connect('value-changed', self._window_changed)
        form.attach(Gtk.Label(label='Larger windows smooth brightness over more frames.',
                              xalign=0, wrap=True, max_width_chars=24, css_classes=['dim-label']), 1, 2, 1, 1)
        panel.append(form)
        self.refresh = Gtk.Button(label='Analyze again', halign=Gtk.Align.START)
        self.refresh.connect('clicked', lambda *_: self._schedule(force=True))
        actions = Gtk.Box(spacing=12); actions.append(self.refresh); panel.append(actions)
        self.progress = Gtk.ProgressBar(show_text=True); panel.append(self.progress)
        self.compare = Gtk.CheckButton(label='Show correction')
        self.compare.connect('toggled', self._compare_changed); actions.append(self.compare)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=['dim-label']); panel.append(self.status)
        panel.append(self.references.next)
        panel.append(Gtk.Separator())
        panel.append(Gtk.Label(label='Reference area · source pixels', xalign=0, css_classes=['heading']))
        panel.append(self.references)
        panel.append(self.hint)
        panel.append(self.coordinates)
        panel.append(buttons)
        self.append(panel)

    @property
    def ready(self):
        return self._wanted is not None and self._result_key == self._wanted and self._runner is None

    def set_context(self, sequence, settings):
        context = (sequence, settings)
        new_sequence = sequence is not self.sequence
        self.sequence, self.settings = sequence, settings
        self.set_sensitive(sequence is not None)
        if context != self._context:
            self._context = context; self._syncing = True
            try:
                self.enabled.set_active(settings.deflicker_enabled)
                self.strength.set_value(settings.deflicker_strength*100)
                self.percent.set_label(f'{settings.deflicker_strength*100:.0f}%')
                self.window.set_value(settings.deflicker_window)
                self.references.sync(settings, new_sequence)
            finally: self._syncing = False
            self.sync_region()
        visible = self.owner._deflicker_visible()
        if visible:
            self.owner.source_heading.set_label("Correction preview" if self.compare.get_active() else "Reference area")
            self.hint.set_label('Turn off Show correction to edit the reference area.' if self.compare.get_active() else
                                'Drag a stable reference area, or analyze the full frame.')
        self._timing = TimingMap(settings, sequence.frame_count) if sequence else None
        if sequence:
            timing = self._timing
            count = timing.last_source - settings.trim_start + 1   # analysed: the whole In..Out range, cut frames too
            cut = count - timing.trimmed_count
            self.caption.set_label(f'Reference brightness across {count:,} source frames'
                                   + (f' · {cut:,} cut frames are not corrected' if cut else ''))
        else: self.caption.set_label('Choose a sequence')
        # Both halves of Edit draw the corrected result. Switching to a framing tool must
        # neither discard a ready curve nor interrupt its analysis.
        from .native import exposure_correcting
        editing = any(self.owner.tabs[name].get_active() for name in ('Timing', 'Framing') if name in self.owner.tabs)
        wanted = None
        if (sequence is not None and editing and not getattr(self.owner, '_rendering', False)
                and (visible or exposure_correcting(settings))):
            # A rescan can supply the same filenames with different pixels. Have the worker recheck
            # the source signature, keeping this in-memory generation out of persistent identities.
            request = (id(sequence), ExposureSession.analysis_key(sequence, settings), curve_key(settings))
            # An enabled ramp alone needs only metadata. Once the graph has requested luminance,
            # the more complete pass is also valid when the graph is hidden.
            measured = self._wanted is not None and self._wanted[:-1] == request and self._wanted[-1]
            pixels = True if visible or settings.deflicker_enabled or settings.color_drift_enabled or measured else None
            wanted = (*request, pixels)
        if wanted != self._wanted:
            self.graph_points = ()
            self.references.show_marks(())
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
            self.references.show_marks(())
            if self._runner: self._runner.cancel()
        force = force or bool(self._pending and self._pending[0] == self._generation and self._pending[3])
        self._pending = (self._generation, self.sequence, self.settings, force)
        self.status.set_label('Analyzing source brightness…'); self.progress.set_visible(True); self.progress.set_fraction(0); self.progress.set_text(''); self._colour_progress()
        self.graph.queue_draw()
        self._start()

    def _start(self):
        if self._runner is not None or self._pending is None: return
        generation, sequence, settings, force = self._pending; self._pending = None
        self._result_key = None
        self.owner._clear_playback(); self.owner._cancel_still_preview()
        runner = self._runner = FFmpegRunner()
        try: self.owner._submit_image_work(self._worker, generation, sequence, settings, force, runner, self.session,
                                           self._wanted[-1])
        except RuntimeError as error: self._done(generation, str(error))

    def _worker(self, generation, sequence, settings, force, runner, session, pixels):
        error = None
        try:
            if force: session.close()
            root = self.owner._preview_cache_root()
            runner.analysis_cache = root / 'analyses'
            runner.refresh_analysis = force
            session.prepare(sequence, settings, root / 'deflicker', runner,
                            lambda n,total: GLib.idle_add(self._progress, generation, n, total),
                            pixels=pixels)
            if runner._cancelled.is_set(): raise ValueError('Analysis cancelled')
        except Exception as failure: error = str(failure)
        GLib.idle_add(self._done, generation, error)

    def _colour_progress(self):
        getattr(self.owner, '_sync_colour_progress', lambda: None)()   # Colour drift's row shows this pass too

    def _progress(self, generation, value, total):
        if generation == self._generation and self._wanted is not None:
            self.progress.set_fraction(value/max(1,total)); self.progress.set_text(f'{value:,} / {total:,} source frames')
            self.graph.queue_draw(); self._colour_progress()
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
                marks = self.session.marks or tuple(
                    (row, UNRELIABLE) for row, _, _, confidence in self.graph_points if not confidence
                    and self._timing.kept_position(self.settings.trim_start + row) is not None)
                self.references.show_marks(marks)
                self._ready_status()
            self.graph.queue_draw()
            self.owner._cancel_still_preview(); self.owner._update_preview(); self._colour_progress()
        self._start()
        return False

    def _ready_status(self):
        if not self.settings.deflicker_enabled:
            self.status.set_label('Deflicker is bypassed.'); return
        s = self.session.summary
        status = f"Ready · {s.get('unreliable_frames', 0):,} unreliable frames · {s.get('limited_frames', 0):,} corrections limited to 1 EV"
        if 'passes_applied' in s:
            status += (f"\n{s['passes_applied']} of {self.settings.deflicker_passes} passes"
                       f" · Residual {s['residual_before_ev']:.3f} → {s['residual_after_ev']:.3f} EV")
        if s.get('flagged_frames'):
            status += f"\n{s['motion_frames']:,} with movement · {s['clipping_frames']:,} with possible clipping"
            if s['flagged_frames'] > len(self.references.marks):
                status += f" · First {len(self.references.marks):,} marked"
        self.status.set_label(status)

    def set_compare(self, active: bool):
        """Drive the before/after comparison from outside (replaces the checkbox)."""
        self.compare.set_active(active)

    def cancel(self, clear=False):
        self.references.show_marks(())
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
        region = self.references.region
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
        self.references.update_region((x,y,w,h))
        self.sync_region()

    def _begin(self, _gesture, x, y):
        self._drag = None
        if self.compare.get_active() or not self.owner._preview_size: return
        area = self.owner.preview_area; bounds = self.owner._preview_size
        ox,oy,scale = self.owner._viewer_geometry(area,area.get_width(),area.get_height(),*bounds)
        point = (round((x-ox)/scale),round((y-oy)/scale))
        if not (0<=point[0]<bounds[0] and 0<=point[1]<bounds[1]): return
        region=self.references.region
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
        self.references.update_region(region)

    def draw_region(self, ctx, width, height):
        if not self.settings or not self.owner._preview_size or self.compare.get_active(): return
        region=self._draft if self._drag else self.references.region
        ox,oy,scale=self.owner._viewer_geometry(self.owner.preview_area,width,height,*self.owner._preview_size)
        self.references.draw(ctx, ox, oy, scale, region)

    def update_playhead(self, source_index):
        """Source frame shown in the viewer; called on every preview frame, so it only queues a draw."""
        if source_index != self.playhead:
            self.playhead = source_index; self.graph.queue_draw()

    def _source_x(self, source):
        """x of a source frame on the kept-frame axis (cut frames are skipped, as on the timeline)."""
        return kept_x(self._timing, source, 16, self.graph.get_width()-16, self.owner)

    def _near_playhead(self, x):
        return self.playhead is not None and self.sequence is not None and abs(x-self._source_x(self.playhead)) <= GRAB

    def _graph_begin(self, _gesture, x, _y):
        self.graph.grab_focus()
        if not self.sequence: return
        self.owner.play_button.set_active(False)
        start = self._source_x(self.playhead) if self._near_playhead(x) else x  # grabbing the line does not jump
        self._scrub = (start, None); self._graph_clicked(None, 1, start, 0)

    def _graph_move(self, _gesture, dx, _dy):
        if self._scrub: self._graph_clicked(None, 1, self._scrub[0]+dx, 0)

    def _graph_end(self, gesture, dx, dy):
        self._graph_move(gesture, dx, dy); self._scrub = None

    def _graph_clicked(self, _gesture, _n, x, _y):
        if not self.sequence: return
        timing=self._timing
        kept=kept_at(timing, x, 16, self.graph.get_width()-16, self.owner)
        if self._scrub:
            if self._scrub[1] == kept: return  # same frame: no seek while scrubbing
            self._scrub = (self._scrub[0], kept)
        self.owner.preview_slider.set_value(min(timing.moving_frames-1,timing.source_tick(kept)))

    def readout(self):
        """Playhead source frame (1-based) with the nearest reliable graph point's brightness and correction."""
        if self.playhead is not None and self.settings:
            if warning := self.references.warning(self.playhead - self.settings.trim_start):
                return f'Frame {self.playhead + 1} · {warning}'
        point = self._playhead_point([p for p in self.graph_points if p[3]])
        if point is None: return f'Frame {self.playhead+1}' if self.playhead is not None and self.sequence else ''
        text = f'Frame {self.playhead+1} · {point[1]:.2f} EV'
        return text + (f' · {point[2]-point[1]:+.2f} EV' if self.settings.deflicker_enabled else '')

    def _playhead_point(self, points):
        if self.playhead is None or not self.sequence or not points: return None
        target = self.playhead-self.settings.trim_start
        i = bisect_left(points, target, key=lambda p: p[0])
        return min(points[max(0, i-1):i+1], key=lambda p: abs(p[0]-target))

    def _draw_graph(self, _area, ctx, width, height):
        left,right,top,bottom=16,width-16,20,height-30
        ctx.set_line_width(1);ctx.set_source_rgb(*LINE_STRONG)
        for i in range(4):
            y=top+(bottom-top)*i/3;ctx.move_to(left,y);ctx.line_to(right,y);ctx.stroke()
        timing,first=self._timing,self.settings.trim_start
        points=[p for p in self.graph_points if p[3] and timing is not None and timing.kept_position(first+p[0]) is not None]
        playhead=self._source_x(self.playhead) if self.playhead is not None and self.sequence else None
        if playhead is not None and not left <= playhead <= right:
            playhead = None
        if not points:
            self._draw_empty(ctx,width,(top+bottom)/2)
            clip_plot(ctx, left, right, height)
            self.references.draw_marks(ctx, top)
            ctx.restore()
            if timing:
                draw_cuts(ctx, timing, left, right, top, bottom, self.owner)
                draw_labels(ctx, timing, self.owner, left, right, height-8)
            if playhead is not None: draw_playhead(ctx,playhead,bottom); draw_readout(ctx,playhead,self.readout(),width)
            return
        columns=((1,MUTED),(2,CURVE)) if self.settings.deflicker_enabled else ((1,MUTED),)
        low=min(p[c] for p in points for c,_ in columns);high=max(p[c] for p in points for c,_ in columns)
        pad=max(.05,(high-low)*.1);low-=pad;high+=pad
        clip_plot(ctx, left, right, height)
        for column,color in columns:
            ctx.set_source_rgb(*color);ctx.set_line_width(1.5)
            for j,p in enumerate(points):
                value=p[column]
                x=self._source_x(first+p[0]);y=bottom-(value-low)/(high-low)*(bottom-top)
                (ctx.move_to if j==0 else ctx.line_to)(x,y)
            ctx.stroke()
        draw_cuts(ctx,timing,left,right,top,bottom,self.owner)
        self.references.draw_marks(ctx, top)
        ctx.restore()
        draw_labels(ctx, timing, self.owner, left, right, height-8)
        if playhead is None: return
        draw_playhead(ctx,playhead,bottom)
        point=self._playhead_point(points)
        if point is not None:
            x=self._source_x(first+point[0])
            for column,color in columns:
                ctx.set_source_rgb(*color);ctx.arc(x,bottom-(point[column]-low)/(high-low)*(bottom-top),3.5,0,math.tau);ctx.fill()
        draw_readout(ctx,playhead,self.readout(),width)

    def _draw_empty(self, ctx, width, middle):
        if self.sequence is None: lines = ('Choose a sequence',)
        elif self._error: lines = (f'Analysis unavailable: {self._error}', 'Use Analyze again to retry.')
        elif self.ready: lines = ('No reliable brightness samples in this reference area.', 'Drag a smaller area over a steady, mid-tone surface.')
        elif self._wanted is not None:
            lines = (f'Analyzing brightness… {self.progress.get_fraction()*100:.0f}%',)
        else: return
        ctx.set_source_rgb(*MUTED)
        for i,(text,size) in enumerate(zip(lines,(13,11))):
            ctx.set_font_size(size)
            extents=ctx.text_extents(text)
            ctx.move_to(max(16,(width-extents.x_advance)/2),middle+i*20);ctx.show_text(text)
