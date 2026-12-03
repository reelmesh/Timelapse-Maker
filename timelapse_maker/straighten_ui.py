"""Original-source guides for rotation and opposite-edge perspective correction."""
from dataclasses import replace
from math import hypot, isfinite

from gi.repository import Gdk, Gtk

from .export_ui import Choice
from .project import Straighten
from .straighten import horizon_angle, ordered_quad, validate_straighten


class StraightenEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER)
        self.owner = owner
        self._syncing = False
        self.pending = {}
        self._drag = None; self._drag_error = None
        self._angle_drag = False
        self._angle_blocked = False
        self.edge = 'a'
        self._ref = None
        row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.enabled = Gtk.CheckButton(label='Apply straighten', css_classes=['tool-enable'])
        self.enabled.connect('toggled', lambda w: self.change(straighten_enabled=w.get_active()))
        row.append(self.enabled)
        self.mode = Choice({'rotation': 'Single-line rotation', 'perspective': 'Two-line perspective'})
        self.mode.set_hexpand(False)
        self.mode.connect('changed', lambda w: self.change(straighten_mode=w.get_active_id()))
        row.append(self.mode)
        self.angle = Gtk.Entry(width_chars=7, max_width_chars=7)
        self.angle.connect('changed', lambda w: self.typed('angle', w))
        self.angle.connect('activate', lambda *_: self.finish_entry())
        focus = Gtk.EventControllerFocus(); focus.connect('leave', lambda *_: self.finish_entry()); self.angle.add_controller(focus)
        self.angle_label = Gtk.Label(label='Rotation °', margin_start=8)
        row.append(self.angle_label)
        self.rotation = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -45, 45, .1)
        self.rotation.set_size_request(200, -1); self.rotation.set_draw_value(False)
        self.rotation.set_tooltip_text('Rotation in degrees; drag to preview, release to keep the change')
        self.rotation.connect('value-changed', self.rotate)
        pointer = Gtk.EventControllerLegacy()
        pointer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pointer.connect('event', self.rotation_event); self.rotation.add_controller(pointer)
        row.append(self.rotation); row.append(self.angle)
        self.edges = {}
        for name in ('a', 'b'):
            button = Gtk.ToggleButton(label='Edge ' + name.upper())
            if self.edges: button.set_group(self.edges['a'])
            button.connect('toggled', lambda w, n=name: self.select_edge(n) if w.get_active() else None)
            row.append(button); self.edges[name] = button
        self.corner = Choice({'0': 'Corner 1', '1': 'Corner 2'})
        self.corner.set_hexpand(False); self.corner.set_active_id('0')
        self.corner.connect('changed', lambda *_: self.sync())
        row.append(self.corner)
        self.append(row)
        row = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        self.grid = Gtk.CheckButton(label='Grid'); self.grid.set_active(True)
        self.grid.connect('toggled', lambda *_: owner._redraw_viewers()); row.append(self.grid)
        self.fill = Gtk.CheckButton(label='Auto-fill edges')
        self.fill.connect('toggled', lambda w: self.change(straighten_auto_fill=w.get_active()))
        row.append(self.fill)
        self.clear = Gtk.Button(label='Clear guides')
        self.clear.connect('clicked', lambda *_: self.clear_guides()); row.append(self.clear)
        row.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=4, margin_end=4))
        row.append(Gtk.Label(label='Flip'))
        self.flips = {}
        for axis, label in [('horizontal', 'Left / right'), ('vertical', 'Top / bottom')]:
            button = Gtk.ToggleButton(label=label)
            button.connect('toggled', lambda w, a=axis: self.change(**{'straighten_flip_' + a: w.get_active()}))
            row.append(button); self.flips[axis] = button
        self.append(row)
        self.notice = Gtk.Label(wrap=True)
        self.append(self.notice)

    def visible(self):
        return self.owner.tabs['Framing'].get_active() and self.owner.framing_tool.get_active_id() == 'straighten'

    def typed(self, axis, widget):
        if not self._syncing:
            self.pending[axis] = widget.get_text(); self.owner._refresh_document_state()

    def finish_entry(self):
        if not self.pending: return True
        text = self.pending.pop('angle')
        try:
            value = float(text.strip().replace(',', '.'))  # locale decimal comma or point
            if not isfinite(value) or not -45 <= value <= 45: raise ValueError('Rotation must be between −45° and 45°.')
            return self.apply(replace(self.owner._straighten, straighten_angle=value, straighten_horizon=None))
        except ValueError as error:
            self.owner._toast(str(error)); self.sync(); return False

    def rotation_event(self, controller, event):
        # PyGObject can pass None for the legacy event argument; the controller still knows the event.
        event = event if event is not None else controller.get_current_event()
        if event is None: return False
        kind = event.get_event_type()
        if kind in (Gdk.EventType.BUTTON_PRESS, Gdk.EventType.TOUCH_BEGIN):
            self.begin_rotation()
        elif kind in (Gdk.EventType.BUTTON_RELEASE, Gdk.EventType.TOUCH_END, Gdk.EventType.TOUCH_CANCEL):
            self.end_rotation()
        return False

    def begin_rotation(self):
        self._angle_blocked = not self.finish_entry()
        self._angle_drag = not self._angle_blocked

    def end_rotation(self):
        if self._angle_drag:
            self._angle_drag = False
            self.owner._commit_project_from_ui()
        self._angle_blocked = False
        self.sync()

    def rotate(self, widget):
        if self._syncing or self._angle_blocked: return
        value = widget.get_value()
        if not self.finish_entry(): return
        self.apply(replace(self.owner._straighten, straighten_angle=value, straighten_horizon=None),
                   commit=not self._angle_drag)

    def change(self, **values):
        if self._syncing or not self.finish_entry(): return
        try: self.apply(replace(self.owner._straighten, **values))
        except ValueError as error: self.owner._toast(str(error)); self.sync()

    def apply(self, model, commit=True, quiet=False):
        self.owner.play_button.set_active(False)
        self._drag_error = None
        try:
            validate_straighten(model.apply(self.owner._settings()), self.owner._preview_size)
            self.owner._straighten = model
            if commit: self.owner._commit_project_from_ui()
            self.owner._redraw_viewers(); self.sync()
            return True
        except ValueError as error:
            if quiet: self._drag_error = str(error)  # reported once on release, not per motion event
            else: self.owner._toast(str(error))
            self.sync(); return False

    def clear_guides(self):
        if self.finish_entry():
            self.apply(replace(self.owner._straighten, straighten_angle=0., straighten_horizon=None,
                               straighten_edge_a=None, straighten_edge_b=None))

    def select_edge(self, name):
        if self._syncing or not self.finish_entry(): return
        self.edge = name; self.corner.set_active_id('0'); self.sync(); self.owner._redraw_viewers()

    def sync(self):
        if self._syncing or self.pending: return
        self._syncing = True
        try:
            if self._ref != self.owner.active_ref:
                self._ref = self.owner.active_ref; self.edge = 'a'; self._drag = None
            model = self.owner._straighten
            available = self.owner.preview_pixbuf is not None and self.owner.active_ref is not None
            self.enabled.set_active(model.straighten_enabled); self.enabled.set_sensitive(available)
            self.mode.set_active_id(model.straighten_mode)
            perspective = model.straighten_mode == 'perspective'
            self.angle.set_text(f'{model.straighten_angle:g}')
            self.rotation.set_value(model.straighten_angle); self.rotation.set_visible(not perspective)
            self.angle.set_visible(not perspective); self.angle_label.set_visible(not perspective)
            for name, button in self.edges.items():
                button.set_visible(perspective); button.set_active(name == self.edge)
            self.corner.set_visible(perspective)
            self.fill.set_active(model.straighten_auto_fill)
            for axis, widget in self.flips.items(): widget.set_active(getattr(model, 'straighten_flip_' + axis))
            for widget in (self.mode, self.angle, self.rotation, *self.edges.values(), self.corner, self.fill, self.clear, *self.flips.values()):
                widget.set_sensitive(available and model.straighten_enabled)
            message = ('Draw two opposite edges from corner to corner. Drag an endpoint; arrow keys adjust the selected corner.' if perspective else
                       'Draw along a horizontal or vertical edge. Drag either endpoint to refine it.')
            if perspective and (model.straighten_edge_a is None or model.straighten_edge_b is None):
                message = 'Draw Edge A and Edge B to apply perspective correction.'
            self.notice.set_label(message)
        finally: self._syncing = False

    def lines(self):
        model = self.owner._straighten
        if model.straighten_mode == 'rotation': return {'horizon': model.straighten_horizon}
        return {'a': model.straighten_edge_a, 'b': model.straighten_edge_b}

    def begin(self, sx, sy):
        self._drag = None
        if not self.finish_entry() or not self.owner._straighten.straighten_enabled or self.owner.preview_pixbuf is None: return
        self.owner.play_button.set_active(False)
        area = self.owner.preview_area; bounds = self.owner._preview_size
        ox, oy, scale = self.owner._framing_source_geometry(area, area.get_width(), area.get_height())
        point = ((sx-ox)/scale, (sy-oy)/scale)
        from .framing_pipeline import framing_domain
        bounds = framing_domain(self.owner._settings(), bounds)
        bx,by,bw,bh = bounds
        if not (bx <= point[0] <= bx+bw and by <= point[1] <= by+bh): return
        name = 'horizon' if self.owner._straighten.straighten_mode == 'rotation' else self.edge
        hit, nearest = None, 12/scale
        for key, line in self.lines().items():
            if line:
                for i in (0, 1):
                    distance = hypot(point[0]-line[2*i], point[1]-line[2*i+1])
                    if distance < nearest: nearest = distance; hit = key, i
        if hit:
            name, corner = hit
            point = self.lines()[name][2*corner:2*corner+2]
        else:
            corner = 1
            for key, candidate in self.lines().items():
                if candidate is None: continue
                x,y,u,v = candidate; dx,dy = u-x,v-y
                t = max(0, min(1, ((point[0]-x)*dx+(point[1]-y)*dy)/(dx*dx+dy*dy)))
                if hypot(point[0]-x-t*dx,point[1]-y-t*dy) < 8/scale:
                    name,corner,hit = key,'move',True; break
        old = self.lines()[name]
        line = old if hit else (*point, *point)
        if name != 'horizon':
            self.edge = name
            if corner != 'move': self.corner.set_active_id(str(corner))
        self._drag = name, corner, line, point, scale, bounds, self.owner._straighten
        area.grab_focus()

    def move(self, dx, dy):
        if self._drag is None: return
        name, corner, line, start, scale, bounds, old = self._drag
        bx,by,bw,bh = bounds
        point = max(bx, min(bx+bw, start[0]+dx/scale)), max(by, min(by+bh, start[1]+dy/scale))
        values = list(line)
        if corner == 'move':
            mx = max(bx-min(line[0],line[2]),min(bx+bw-max(line[0],line[2]),dx/scale))
            my = max(by-min(line[1],line[3]),min(by+bh-max(line[1],line[3]),dy/scale))
            values = [line[0]+mx,line[1]+my,line[2]+mx,line[3]+my]
        else: values[2*corner:2*corner+2] = point
        if hypot(values[2]-values[0], values[3]-values[1]) < 2: return
        try:
            changes = {'straighten_horizon': tuple(values), 'straighten_angle': horizon_angle(values)} if name == 'horizon' else {'straighten_edge_'+name: tuple(values)}
            self.apply(replace(old, **changes), commit=False, quiet=True)
        except ValueError as error: self._drag_error = str(error)

    def end(self, dx, dy):
        if self._drag is not None:
            self._drag_error = None
            self.move(dx, dy); self._drag = None; self.owner._commit_project_from_ui()
            if self._drag_error: self.owner._toast(self._drag_error)

    def key(self, key):
        if not self.owner._straighten.straighten_enabled or self.owner.preview_pixbuf is None: return False
        moves = {Gdk.KEY_Left: (-1,0), Gdk.KEY_Right: (1,0), Gdk.KEY_Up: (0,-1), Gdk.KEY_Down: (0,1)}
        if key not in moves or self.owner._straighten.straighten_mode != 'perspective': return False
        line = self.lines()[self.edge]
        if line is None: return False
        i = int(self.corner.get_active_id())*2; values = list(line); delta = moves[key]
        values[i] += delta[0]; values[i+1] += delta[1]
        try: self.change(**{'straighten_edge_'+self.edge: tuple(values)})
        except ValueError as error: self.owner._toast(str(error))
        return True

    def draw(self, ctx, width, height):
        if not self.owner._straighten.straighten_enabled: return
        ox,oy,scale = self.owner._framing_source_geometry(self.owner.preview_area,width,height)
        model = self.owner._straighten
        if model.straighten_mode == 'perspective' and model.straighten_edge_a and model.straighten_edge_b:
            try:
                quad = ordered_quad(model.straighten_edge_a,model.straighten_edge_b)
                ctx.set_source_rgba(.94,.94,.88,.7); ctx.set_line_width(1); ctx.set_dash([5,4])
                for i,(x,y) in enumerate(quad):
                    if i: ctx.line_to(ox+x*scale,oy+y*scale)
                    else: ctx.move_to(ox+x*scale,oy+y*scale)
                ctx.close_path(); ctx.stroke(); ctx.set_dash([])
            except ValueError: pass
        for name, line in self.lines().items():
            if line is None: continue
            selected = name in ('horizon', self.edge)
            ctx.set_source_rgba(*((.77,.93,.57,1) if selected else (.94,.94,.88,.95)))
            x,y,u,v = line; x,y,u,v = ox+x*scale,oy+y*scale,ox+u*scale,oy+v*scale
            ctx.set_line_width(1.5); ctx.move_to(x,y); ctx.line_to(u,v); ctx.stroke()
            for px,py in ((x,y),(u,v)):
                ctx.arc(px,py,4,0,6.283185307); ctx.fill()
            if name != 'horizon':
                ctx.set_font_size(12); ctx.move_to((x+u)/2+8,(y+v)/2); ctx.show_text(name.upper())

    def draw_grid(self, ctx, x, y, width, height):
        if not self.grid.get_active(): return
        ctx.set_source_rgba(.9,.94,.85,.35); ctx.set_line_width(1)
        for fraction in (.25,.5,.75):
            ctx.move_to(x+width*fraction,y); ctx.line_to(x+width*fraction,y+height)
            ctx.move_to(x,y+height*fraction); ctx.line_to(x+width,y+height*fraction)
        ctx.stroke()
