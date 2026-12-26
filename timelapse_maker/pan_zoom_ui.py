"""Source-coordinate Start/End guides using the shared project and timing models."""
from dataclasses import replace
from math import gcd, isfinite

from gi.repository import Gtk

from .window_lifetime import own_controller
from .engine import TimingMap
from .export_ui import Choice
from .framing import drag_rect, fit_ratio, hit_test, resize_rect
from .pan_zoom import pan_zoom_domain, validate_pan_zoom
from .project import PanZoom
from .palette import AMBER, APP, CURVE, SELECTION


def _label(text, widget=None):
    """Inspector form label: dim 96 px column, wraps instead of widening the column."""
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=12, width_request=96,
                     mnemonic_widget=widget, css_classes=['form-label'])


class PanZoomEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['inspector-form'])
        self.owner = owner
        self.selected = 'start'
        self._syncing = False
        self._drag = None
        self._ref = None
        self.pending = {}
        self.enabled = Gtk.CheckButton(label='Apply camera move', css_classes=['tool-enable'])
        self.enabled.connect('toggled', self._enabled)
        self.append(self.enabled)
        form = Gtk.Grid(row_spacing=6, column_spacing=8)
        ends = Gtk.Box(css_classes=['linked'])
        self.ends = {}
        for name in ('start', 'end'):
            button = Gtk.ToggleButton(label=name.title())
            if self.ends: button.set_group(self.ends['start'])
            button.connect('toggled', lambda b, n=name: self.select(n) if b.get_active() and not self._syncing else None)
            self.ends[name] = button; ends.append(button)
        form.attach(_label('Edit box'), 0, 0, 1, 1); form.attach(ends, 1, 0, 1, 1)
        self.swap = Gtk.Button(label='Swap start / end', halign=Gtk.Align.START)
        self.swap.connect('clicked', lambda *_: self._swap())
        form.attach(self.swap, 1, 1, 1, 1)
        self.motion = Choice({'ease_in_out': 'Ease in / out', 'linear': 'Linear'})
        self.motion.connect('changed', self._motion)
        form.attach(_label('Motion', self.motion), 0, 2, 1, 1); form.attach(self.motion, 1, 2, 1, 1)
        self.format = Gtk.Button(label='Format · Source', tooltip_text='Choose the aspect ratio in Crop; reset boxes after changing format.')
        self.format.connect('clicked', lambda *_: owner.framing_tool.set_active_id('crop'))
        form.attach(_label('Format'), 0, 3, 1, 1); form.attach(self.format, 1, 3, 1, 1)
        self.fields = {}
        for row, (title, pair) in enumerate([('Position', [('X', 'Left', 'x'), ('Y', 'Top', 'y')]),
                                             ('Size', [('W', 'Width', 'width'), ('H', 'Height', 'height')])], 4):
            box = Gtk.Box(spacing=6)
            for short, label, axis in pair:
                widget = Gtk.SpinButton.new_with_range(0 if axis in ('x', 'y') else 2, 32768, 1)
                widget.set_width_chars(5); widget.set_hexpand(True)
                widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
                child = widget.get_first_child()
                while child:
                    if isinstance(child, Gtk.Button): child.set_visible(False)
                    child = child.get_next_sibling()
                widget.connect('value-changed', lambda _, a=axis: self._numeric(a))
                # No mnemonic link: the spin button keeps its full accessible name (Left, Top, Width, Height).
                box.append(Gtk.Label(label=short, tooltip_text=label, css_classes=['dim-label']))
                box.append(widget)
                self.fields[axis] = widget
            form.attach(_label(title), 0, row, 1, 1); form.attach(box, 1, row, 1, 1)
        self.zoom = Gtk.SpinButton.new_with_range(1, 16384, .05); self.zoom.set_digits(2); self.zoom.set_width_chars(6)
        self.zoom.set_numeric(False)  # Let a pasted decimal comma reach the normalizer.
        self.zoom.set_halign(Gtk.Align.START)
        self.zoom.connect('value-changed', self._zoom)
        form.attach(_label('Zoom ×', self.zoom), 0, 6, 1, 1); form.attach(self.zoom, 1, 6, 1, 1)
        self.append(form)
        actions = Gtk.Box(spacing=8)
        self.play = Gtk.Button(label='Play move')
        self.play.connect('clicked', lambda *_: self._play())
        self.reset = Gtk.Button(label='Reset boxes')
        self.reset.connect('clicked', lambda *_: self._reset())
        actions.append(self.play); actions.append(self.reset)
        self.append(actions)
        for axis, widget in {**self.fields, 'zoom': self.zoom}.items():
            widget.connect('changed', lambda w, a=axis: self._typed(a, w))
            focus = Gtk.EventControllerFocus()
            focus.connect('leave', lambda *_: self.finish_entry())
            own_controller(widget, focus)
        self.notice = Gtk.Label(label='Select a box or its Start/End label. Drag inside to pan, or drag a handle to zoom.',
                                wrap=True, xalign=0, max_width_chars=34)
        self.append(self.notice)

    def _typed(self, axis, widget):
        if self._syncing: return
        if axis == 'zoom' and ',' in widget.get_text():
            widget.set_text(widget.get_text().replace(',', '.'))
            return
        self.pending[axis] = widget.get_text()
        self.owner._refresh_document_state()

    def finish_entry(self):
        if not self.pending: return True
        entries, self.pending = self.pending, {}
        try:
            for axis, text in entries.items():
                value = float(text) if axis == 'zoom' else int(text)
                widget = self.zoom if axis == 'zoom' else self.fields[axis]
                limits = widget.get_adjustment()
                if not isfinite(value) or not limits.get_lower() <= value <= limits.get_upper():
                    raise ValueError('Enter a valid Pan & Zoom value within the field limits.')
                self._syncing = True
                try: widget.set_value(value)
                finally: self._syncing = False
                if (self._zoom(widget) if axis == 'zoom' else self._numeric(axis)) is False:
                    return False
            return True
        except ValueError as error:
            self.owner._toast(str(error)); self.sync(); return False

    def visible(self):
        return self.owner.tabs['Framing'].get_active() and self.owner.framing_tool.get_active_id() == 'pan_zoom'

    def domain(self):
        if self.owner.preview_pixbuf is None: raise ValueError('Wait for the source image before editing the move.')
        return pan_zoom_domain(self.owner._settings(), self.owner._preview_size)

    def rect(self):
        return getattr(self.owner._pan_zoom, 'pan_zoom_' + self.selected)

    def sync(self):
        if self._syncing or self.pending: return
        self._syncing = True
        try:
            if self._ref != self.owner.active_ref:
                self._ref = self.owner.active_ref; self.selected = 'start'; self._drag = None
            settings = self.owner._settings(); model = self.owner._pan_zoom
            self.enabled.set_active(model.pan_zoom_enabled)
            self.motion.set_active_id(model.pan_zoom_motion)
            self.ends[self.selected].set_active(True)
            available = self.owner.preview_pixbuf is not None and self.owner.active_ref is not None
            self.enabled.set_sensitive(available)
            for widget in (*self.ends.values(), self.swap, self.motion, self.play, *self.fields.values(), self.zoom):
                widget.set_sensitive(available and model.pan_zoom_enabled)
            self.play.set_sensitive(available and model.pan_zoom_enabled and not self.owner._rendering)
            self.reset.set_sensitive(available)
            rect = self.rect()
            if rect:
                for name, value in zip(('x', 'y', 'width', 'height'), rect): self.fields[name].set_value(value)
            message = 'Select a box or its Start/End label. Drag inside to pan, or drag a handle to zoom.'
            if available:
                try:
                    domain = self.domain()
                    ratio = domain[2] // gcd(*domain[2:]), domain[3] // gcd(*domain[2:])
                    self.format.set_label(f'Format · {ratio[0]}:{ratio[1]}')
                    self.zoom.set_range(1, max(1, min(domain[2:]) / 2))
                    self.zoom.set_value(domain[2] / rect[2] if rect else 1)
                    validate_pan_zoom(settings, self.owner._preview_size)
                except ValueError as error:
                    message = f'{error} Use Reset boxes to fit the current crop.'
                    self.play.set_sensitive(False)
            self.notice.set_label(message)
            self.play.set_label('Pause move' if self.owner._playing else 'Play move')
        finally:
            self._syncing = False

    def _apply(self, model, *, commit=True):
        self.owner.play_button.set_active(False)
        try:
            candidate = model.apply(self.owner._settings())
            validate_pan_zoom(candidate, self.owner._preview_size)
            self.owner._pan_zoom = model
            if commit: self.owner._commit_project_from_ui()
            self.owner._update_preview()
            self.sync()
            return True
        except ValueError as error:
            self.owner._toast(str(error)); self.sync(); return False

    def _initial(self):
        x, y, w, h = self.domain()
        rw, rh = max(2, round(w * .8)), max(2, round(h * .8))
        end = fit_ratio((x + (w-rw)//2, y + (h-rh)//2, rw, rh), self.owner._preview_size, (w//gcd(w,h), h//gcd(w,h)))
        return PanZoom(True, (x,y,w,h), end, self.owner._pan_zoom.pan_zoom_motion)

    def _enabled(self, _button):
        if self._syncing or not self.finish_entry(): return
        try:
            model = self.owner._pan_zoom
            if self.enabled.get_active() and (model.pan_zoom_start is None or model.pan_zoom_end is None):
                model = self._initial()
            else: model = replace(model, pan_zoom_enabled=self.enabled.get_active())
            self._apply(model)
        except ValueError as error:
            self.owner._toast(str(error)); self.sync()

    def _reset(self):
        if not self.finish_entry(): return
        try: self._apply(self._initial())
        except ValueError as error: self.owner._toast(str(error))

    def _motion(self, _choice):
        if not self._syncing and self.finish_entry():
            self._apply(replace(self.owner._pan_zoom, pan_zoom_motion=self.motion.get_active_id()))

    def _swap(self):
        if not self.finish_entry(): return
        self.owner.play_button.set_active(False)
        self.owner.history.swap_pan_zoom(self.owner.active_ref)
        self.owner._apply_project(self.owner.history.current.at_selection(self.owner.active_ref))
        self.select(self.selected)

    def select(self, name):
        if not self.finish_entry(): return
        self.selected = name
        if self.owner._pan_zoom.pan_zoom_enabled and self.owner._preview_sequence():
            timing = TimingMap(self.owner._settings(), self.owner._preview_sequence().frame_count)
            self.owner.play_button.set_active(False)
            self.owner._preview_index = 0 if name == 'start' else timing.moving_frames - 1
            self.owner._update_preview()
        self.sync()
        self.owner._redraw_viewers()

    def _set_rect(self, rect, commit=True):
        return self._apply(replace(self.owner._pan_zoom, **{'pan_zoom_' + self.selected: tuple(rect)}), commit=commit)

    def _numeric(self, axis):
        if self._syncing or self.rect() is None: return
        self.pending.pop(axis, None)
        rect = self.rect(); value = self.fields[axis].get_value_as_int()
        index = ('x','y','width','height').index(axis)
        if rect[index] == value: return
        try:
            domain = self.domain(); ratio = (domain[2]//gcd(*domain[2:]), domain[3]//gcd(*domain[2:]))
            if axis in ('width', 'height'): rect = resize_rect(rect, None, axis, value, ratio)
            else:
                values = list(rect); values[index] = value; rect = tuple(values)
            return self._set_rect(rect)
        except ValueError as error: self.owner._toast(str(error)); self.sync(); return False

    def _zoom(self, _widget):
        if self._syncing or self.rect() is None: return
        self.pending.pop('zoom', None)
        try:
            x,y,w,h = self.rect(); domain = self.domain()
            ratio = domain[2]//gcd(*domain[2:]), domain[3]//gcd(*domain[2:])
            _,_,nw,nh = resize_rect((0,0,w,h), None, 'width', max(2, round(domain[2]/self.zoom.get_value())), ratio)
            nx = max(domain[0], min(domain[0]+domain[2]-nw, x+(w-nw)//2))
            ny = max(domain[1], min(domain[1]+domain[3]-nh, y+(h-nh)//2))
            return self._set_rect((nx,ny,nw,nh))
        except ValueError as error: self.owner._toast(str(error)); self.sync(); return False

    def _play(self):
        if not self.finish_entry(): return
        if self.owner._playing:
            self.owner.play_button.set_active(False)
        else:
            self.owner._preview_index = 0; self.owner._update_preview()
            self.owner.play_button.set_active(True)
        self.sync()

    def begin(self, sx, sy):
        if not self.finish_entry(): return
        self._drag = None
        if not self.owner._pan_zoom.pan_zoom_enabled or self.owner.preview_pixbuf is None: return
        self.owner.play_button.set_active(False)
        area = self.owner.preview_area
        ox,oy,scale = self.owner._framing_source_geometry(area, area.get_width(), area.get_height())
        x,y = round((sx-ox)/scale), round((sy-oy)/scale)
        # Edges/labels win over overlapping interiors; current selection breaks ties.
        choices = []
        for name in (self.selected, 'end' if self.selected == 'start' else 'start'):
            rect = getattr(self.owner._pan_zoom, 'pan_zoom_'+name)
            if rect is None: continue
            mode = hit_test(rect,x,y,10/scale)
            label_x = ox+rect[0]*scale + (6 if name == 'start' else max(6, rect[2]*scale-50))
            label_y = oy+rect[1]*scale+6
            label_hit = label_x-4 <= sx <= label_x+52 and label_y-4 <= sy <= label_y+26
            if label_hit or mode != 'draw': choices.append((0 if label_hit else 1 if mode != 'move' else 2, name, 'move' if label_hit else mode, rect))
        if not choices: return
        _,name,mode,rect = min(choices, key=lambda item:item[0])
        domain = self.domain()
        self.select(name)
        self.owner.preview_area.grab_focus()
        self._drag = (mode,rect,(x,y),domain,scale)

    def move(self, dx, dy):
        if self._drag is None or (abs(dx)<1 and abs(dy)<1): return
        mode,rect,start,domain,scale = self._drag
        bx,by,bw,bh = domain
        local = (rect[0]-bx,rect[1]-by,*rect[2:]); begin = start[0]-bx,start[1]-by
        end = begin[0]+round(dx/scale),begin[1]+round(dy/scale)
        try:
            x,y,w,h = drag_rect(mode,local,begin,end,(bw,bh),(bw//gcd(bw,bh),bh//gcd(bw,bh)))
            self._set_rect((x+bx,y+by,w,h),commit=False)
        except ValueError as error: self.owner._toast(str(error))

    def end(self, dx, dy):
        if self._drag is not None:
            self.move(dx,dy); self._drag = None; self.owner._commit_project_from_ui()

    def draw(self, ctx, width, height):
        if not self.owner._pan_zoom.pan_zoom_enabled: return
        ox,oy,scale = self.owner._framing_source_geometry(self.owner.preview_area,width,height)
        for name in ('start','end'):
            rect = getattr(self.owner._pan_zoom,'pan_zoom_'+name)
            if rect is None: continue
            x,y,w,h = rect; x,y,w,h = ox+x*scale,oy+y*scale,w*scale,h*scale
            selected = name == self.selected
            colour = CURVE if name == 'start' else AMBER
            ctx.set_source_rgb(*colour)
            ctx.set_line_width(1.5); ctx.set_dash([] if selected else [5,4])
            ctx.rectangle(x,y,w,h); ctx.stroke(); ctx.set_dash([])
            if selected:
                for px in (x,x+w):
                    for py in (y,y+h): ctx.rectangle(px-3,py-3,6,6)
                ctx.set_source_rgb(*SELECTION); ctx.fill(); ctx.set_source_rgb(*colour)
            label_x = x + (6 if name == 'start' else max(6, w-50))
            ctx.rectangle(label_x,y+6,44,20); ctx.fill()
            ctx.set_source_rgb(*APP); ctx.set_font_size(12)
            ctx.move_to(label_x+4,y+21); ctx.show_text(name.title())
