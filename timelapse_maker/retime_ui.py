"""GTK speed-node editor with source-frame coordinates and logarithmic speed handles."""
from dataclasses import replace
import math

from gi.repository import Gtk

from .engine import RETIME_PRESETS, TimingMap
from .retime import (RetimeNode, MAX_NODES, MIN_SPEED, MAX_SPEED, MIN_LEVEL, MAX_LEVEL,
                     MODES, change_mode, handle, move_handle, replace_node, segments, cubic)


def preset_nodes(key):
    """Canonical editable preset curves; loaded legacy timing is not rewritten."""
    mapping = RETIME_PRESETS[key][1]
    result = []
    samples = {
        'linear': (0, 1),
        'ease_in': (0, .1, .25, .5, 1),
        'ease_out': (0, .5, .75, .9, 1),
        'ease_in_out': (0, .1, .25, .5, .75, .9, 1),
        'bullet_time': (0, .25, .4, .5, .6, .75, 1),
    }
    for t in samples[key]:
        lo, hi = max(0, t - .001), min(1, t + .001)
        speed = max(MIN_SPEED, min(MAX_SPEED, (mapping(hi) - mapping(lo)) / (hi - lo)))
        result.append(RetimeNode(mapping(t), speed))
    nodes = tuple(result)
    for i in range(len(nodes)): nodes = change_mode(nodes, i, 'linked')
    return nodes


class RetimeEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
        self.owner = owner
        self.sequence = self.settings = None
        self.nodes = (RetimeNode(0), RetimeNode(1))
        self.selected = 0
        self._syncing = False
        self._drag = None
        self._context = None
        self.playhead = None
        self.append(Gtk.Label(label='Playback speed', xalign=0, css_classes=['section-title']))
        presets = Gtk.Box(spacing=6)
        presets.append(Gtk.Label(label='Presets', css_classes=['dim-label']))
        self.preset_buttons = {}
        for key, (label, _) in RETIME_PRESETS.items():
            button = Gtk.Button(label=label, css_classes=['compact-button'])
            button.connect('clicked', lambda _, k=key: self._legacy(k))
            self.preset_buttons[key] = button; presets.append(button)
        self.append(presets)
        self.append(Gtk.Label(label='Double-click to add a node; drag square handles to shape the curve.',
                              wrap=True, xalign=0, css_classes=['dim-label']))
        self.graph = Gtk.DrawingArea(height_request=255, hexpand=True)
        self.graph.set_draw_func(self._draw)
        click = Gtk.GestureClick(); click.connect('pressed', self._clicked); self.graph.add_controller(click)
        drag = Gtk.GestureDrag(); drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._move); drag.connect('drag-end', self._end); self.graph.add_controller(drag)
        self.append(self.graph)
        modes = Gtk.Box(spacing=12)
        modes.append(Gtk.Label(label='Selected node', xalign=0, css_classes=['dim-label']))
        self.modes = {}
        for name in MODES:
            button = Gtk.CheckButton(label=name.title())
            if self.modes: button.set_group(next(iter(self.modes.values())))
            button.connect('toggled', lambda b, m=name: self._mode(m) if b.get_active() else None)
            self.modes[name] = button; modes.append(button)
        self.append(modes)
        fields = Gtk.Box(spacing=6)
        self.frame = Gtk.SpinButton.new_with_range(1, 1_000_000_000, 1); self.frame.set_width_chars(6)
        self.speed = Gtk.SpinButton.new_with_range(MIN_SPEED, MAX_SPEED, .05); self.speed.set_digits(2); self.speed.set_width_chars(5)
        for label, widget in (('Source frame', self.frame), ('Speed ×', self.speed)):
            widget.add_css_class('compact-spin')
            fields.append(Gtk.Label(label=label, mnemonic_widget=widget)); fields.append(widget)
            widget.connect('value-changed', self._numeric)
        for step, icon, label in ((-1, 'go-previous-symbolic', 'Previous node'), (1, 'go-next-symbolic', 'Next node')):
            button = Gtk.Button(icon_name=icon, tooltip_text=label)
            button.connect('clicked', lambda _, step=step: self._select(step))
            fields.append(button)
        self.frame.update_property([Gtk.AccessibleProperty.LABEL], ['Selected node source frame'])
        self.speed.update_property([Gtk.AccessibleProperty.LABEL], ['Selected node speed multiplier'])
        self.append(fields)
        self.add = Gtk.Button(icon_name='list-add-symbolic', tooltip_text='Add node'); self.add.connect('clicked', lambda *_: self._add())
        self.remove = Gtk.Button(icon_name='list-remove-symbolic', tooltip_text='Remove node'); self.remove.connect('clicked', lambda *_: self._remove())
        reset = Gtk.Button(label='Reset curve'); reset.connect('clicked', lambda *_: self._apply((RetimeNode(0), RetimeNode(1)), multiplier=1))
        example = Gtk.Button(label='Load example'); example.connect('clicked', lambda *_: self._example())
        node_actions = Gtk.Box(spacing=4, hexpand=True, halign=Gtk.Align.END)
        for widget, label in ((self.add, 'Add node'), (self.remove, 'Remove node')):
            widget.update_property([Gtk.AccessibleProperty.LABEL], [label]); node_actions.append(widget)
        fields.append(node_actions)
        controls = Gtk.Box(spacing=8)
        controls.append(owner.retime_enabled)
        owner.retime_speed.set_width_chars(4)  # "8.0" at one decimal
        for widget in (owner.retime_speed, owner.input_fps): widget.add_css_class('compact-spin')
        controls.append(Gtk.Label(label='Overall speed ×', mnemonic_widget=owner.retime_speed)); controls.append(owner.retime_speed)
        controls.append(Gtk.Label(label='Input FPS', mnemonic_widget=owner.input_fps)); controls.append(owner.input_fps)
        self.sequence_controls = Gtk.Box(spacing=8, halign=Gtk.Align.START)
        self.sequence_controls.update_property([Gtk.AccessibleProperty.LABEL], ['Sequence settings'])
        self.sequence_controls.append(controls)
        self.handle_fields = {}
        grid = Gtk.Grid(row_spacing=8, column_spacing=8)
        for row, side in enumerate(('in', 'out')):
            frame = Gtk.SpinButton.new_with_range(1, 1_000_000_000, .1); frame.set_digits(2); frame.set_width_chars(8)
            speed = Gtk.SpinButton.new_with_range(MIN_SPEED, MAX_SPEED, .05); speed.set_digits(2); speed.set_width_chars(5)
            frame.add_css_class('compact-spin'); speed.add_css_class('compact-spin')
            grid.attach(Gtk.Label(label=f'{side.title()} handle frame'), 0,row,1,1); grid.attach(frame,1,row,1,1)
            grid.attach(Gtk.Label(label='Speed ×'),2,row,1,1); grid.attach(speed,3,row,1,1)
            frame.connect('value-changed', lambda _, s=side: self._numeric_handle(s))
            speed.connect('value-changed', lambda _, s=side: self._numeric_handle(s))
            frame.update_property([Gtk.AccessibleProperty.LABEL], [f'{side.title()} handle source frame'])
            speed.update_property([Gtk.AccessibleProperty.LABEL], [f'{side.title()} handle speed multiplier'])
            self.handle_fields[side] = frame, speed
        self.handles = grid
        grid.set_halign(Gtk.Align.CENTER)
        grid.update_property([Gtk.AccessibleProperty.LABEL], ['Handle coordinates'])
        self.append(grid)
        self.append(Gtk.Separator(margin_top=2, margin_bottom=2))
        resets = Gtk.Box(spacing=8)
        resets.append(reset); resets.append(example); self.append(resets)
        self.summary = Gtk.Label(xalign=1, wrap=True, hexpand=True, max_width_chars=24, css_classes=['lime'])
        resets.append(self.summary)

    def set_context(self, sequence, settings):
        context = (sequence, settings)
        if context == self._context: return
        self._context = context
        self.sequence, self.settings = sequence, settings
        self.nodes = settings.retime_nodes or preset_nodes(settings.retime_preset)
        self.selected = min(self.selected, len(self.nodes)-1)
        self.set_sensitive(sequence is not None)
        self.sequence_controls.set_sensitive(sequence is not None)
        self._sync()
        self.graph.queue_draw()
        if sequence:
            timing = TimingMap(settings, sequence.frame_count)
            self.summary.set_label(f'{timing.moving_frames:,} moving + {timing.hold_frames:,} held = {timing.output_frames:,} frames · {timing.duration:.2f} s')
        else: self.summary.set_label('Choose a sequence')

    def _bounds(self):
        timing = TimingMap(self.settings, self.sequence.frame_count)
        return self.settings.trim_start + 1, timing.trimmed_count - 1

    def _legacy_active(self):
        return self.settings is not None and not self.settings.retime_nodes and self.settings.retime_preset != 'linear'

    def _preset_active(self, key):
        return bool(self.settings and self.settings.retime_preset == key and
                    (not self.settings.retime_nodes or self.settings.retime_nodes == preset_nodes(key)))

    def _sync(self):
        self._syncing = True
        try:
            node = self.nodes[self.selected]
            self.modes[node.mode].set_active(True)
            self.speed.set_value(node.speed)
            first, span = self._bounds() if self.sequence else (1, 0)
            self.frame.set_range(first, first+max(span,1)); self.frame.set_value(first+span*node.position)
            interior = 0 < self.selected < len(self.nodes)-1
            legacy = self._legacy_active()
            for key, button in self.preset_buttons.items():
                active = self._preset_active(key)
                if active: button.add_css_class('selected')
                else: button.remove_css_class('selected')
            self.frame.set_sensitive(interior and span > 0)
            self.speed.set_sensitive(True)
            self.remove.set_sensitive(interior)
            self.add.set_sensitive(span > 1 and len(self.nodes) < MAX_NODES)
            for button in self.modes.values(): button.set_sensitive(True)
            self.handles.set_sensitive(node.mode in ('linked', 'split'))
            for side, (frame, speed) in self.handle_fields.items():
                point = handle(self.nodes, self.selected, side)
                frame.set_sensitive(point is not None); speed.set_sensitive(point is not None)
                if point:
                    frame.set_range(first, first+max(span,1)); frame.set_value(first+span*point[0]); speed.set_value(2**point[1])
            text = ''
            if legacy: text = 'Preset timing is preserved. Editing converts this preview to a bounded speed curve; timing may change.'
            elif not self.settings or not self.settings.retime_enabled: text = 'Retime bypassed. Your curve is retained.'
            elif span == 0: text = 'One source frame: the first node sets its duration.'
            self.graph.set_tooltip_text(text or 'Drag nodes and handles to edit the speed curve.')
            self.graph.update_property([Gtk.AccessibleProperty.DESCRIPTION], [text])
        finally: self._syncing = False

    def _apply(self, nodes, multiplier=None):
        if self.sequence is None: return
        try:
            settings = replace(self.settings, retime_nodes=tuple(nodes), retime_enabled=True, retime_preset='linear',
                               retime_speed=self.settings.retime_speed if multiplier is None else multiplier)
            self.owner._set_timing_settings(settings)
            self._seek()
        except ValueError as error:
            self.owner._toast(str(error)); self._context = None
            self.set_context(self.sequence, self.owner._settings())

    def _legacy(self, key):
        if self.sequence:
            self.owner._set_timing_settings(replace(self.settings, retime_enabled=True, retime_nodes=preset_nodes(key), retime_preset=key))

    def _select(self, step):
        self.selected = (self.selected + step) % len(self.nodes)
        self._sync(); self.graph.queue_draw(); self._seek()

    def _mode(self, mode):
        if not self._syncing and self.sequence: self._apply(change_mode(self.nodes, self.selected, mode))

    def _numeric(self, widget):
        if self._syncing or not self.sequence: return
        node = self.nodes[self.selected]
        if widget is self.speed: self._apply(replace_node(self.nodes, self.selected, speed=self.speed.get_value()))
        else:
            if not 0 < self.selected < len(self.nodes)-1: return
            first, span = self._bounds()
            position = (self.frame.get_value()-first)/max(span,1)
            lo, hi = self.nodes[self.selected-1].position, self.nodes[self.selected+1].position
            self._apply(replace_node(self.nodes, self.selected, position=max(lo+1.01e-9,min(hi-1.01e-9,position))))

    def _numeric_handle(self, side):
        if self._syncing or not self.sequence: return
        first, span = self._bounds(); frame,speed = self.handle_fields[side]
        self._apply(move_handle(self.nodes,self.selected,side,(frame.get_value()-first)/max(span,1),math.log2(speed.get_value())))

    def _add(self, position=None, speed=1):
        if not self.sequence or len(self.nodes) >= MAX_NODES: return
        _,span = self._bounds()
        if span < 2: return
        if position is None:
            a,b = max(zip(self.nodes,self.nodes[1:]),key=lambda pair: pair[1].position-pair[0].position)
            position = (a.position+b.position)/2
        position = round(position*span)/span
        if any(abs(n.position-position) < 1e-6 for n in self.nodes): return
        nodes = sorted((*self.nodes,RetimeNode(position,speed)),key=lambda n:n.position)
        self.selected = next(i for i,n in enumerate(nodes) if n.position == position)
        self._apply(nodes)

    def _remove(self):
        if 0 < self.selected < len(self.nodes)-1:
            index = self.selected; self.selected -= 1
            self._apply(self.nodes[:index]+self.nodes[index+1:])

    def _example(self):
        if not self.sequence: return
        _,span = self._bounds()
        if span < 3: self._apply((RetimeNode(0),RetimeNode(1)),multiplier=1); return
        nodes = (RetimeNode(0), RetimeNode(round(span*.35)/span,.5,'split',out_slope=6.75),
                 RetimeNode(round(span*.67)/span,2),RetimeNode(1))
        self.selected = 1; self._apply(nodes,multiplier=1)

    def _xy(self, position, level):
        return 44+position*max(1,self.graph.get_width()-60), 12+(MAX_LEVEL-level)/(MAX_LEVEL-MIN_LEVEL)*max(1,self.graph.get_height()-45)

    def _value(self, x, y):
        position = max(0,min(1,(x-44)/max(1,self.graph.get_width()-60)))
        level = max(MIN_LEVEL,min(MAX_LEVEL,MAX_LEVEL-(y-12)/max(1,self.graph.get_height()-45)*(MAX_LEVEL-MIN_LEVEL)))
        return position,level

    def _draw(self, _area, ctx, width, height):
        ctx.set_font_size(11)
        for speed in (.1,.25,.5,1,2,4,8):
            _,y = self._xy(0,math.log2(speed))
            ctx.set_source_rgb(.23,.28,.24); ctx.move_to(44,y);ctx.line_to(width-16,y);ctx.stroke()
            ctx.set_source_rgb(.7,.75,.7);ctx.move_to(2,y+4);ctx.show_text(f'{speed:g}×')
        if not self.sequence: return
        first,span = self._bounds()
        for i in range(6):
            x,_ = self._xy(i/5,0);ctx.move_to(x-9,height-4);ctx.show_text(f'{first+round(span*i/5)}')
        ctx.set_source_rgb(.78,.94,.59);ctx.set_line_width(2)
        for segment in segments(self.nodes):
            xs,zs = zip(*segment)
            for j in range(41):
                x,y = self._xy(cubic(*xs,j/40),cubic(*zs,j/40))
                (ctx.move_to if j == 0 else ctx.line_to)(x,y)
            ctx.stroke()
        node = self.nodes[self.selected]
        if node.mode in ('linked','split'):
            nx,ny = self._xy(node.position,math.log2(node.speed))
            for side in ('in','out'):
                point=handle(self.nodes,self.selected,side)
                if point:
                    x,y=self._xy(*point);ctx.set_source_rgb(.93,.87,.59)
                    ctx.set_line_width(1);ctx.move_to(nx,ny);ctx.line_to(x,y);ctx.stroke();ctx.rectangle(x-4,y-4,8,8);ctx.fill()
        for i,node in enumerate(self.nodes):
            x,y=self._xy(node.position,math.log2(node.speed));ctx.set_source_rgb(.78,.94,.59)
            ctx.arc(x,y,7 if i==self.selected else 5,0,2*math.pi)
            if i==self.selected: ctx.fill()
            else: ctx.stroke()

        if self.playhead is not None:
            position = max(0, min(1, (self.playhead - (first - 1)) / max(span, 1)))
            x, _ = self._xy(position, 0)
            ctx.set_source_rgba(1, 1, 1, .8); ctx.set_line_width(1)
            ctx.move_to(x, 12); ctx.line_to(x, height - 28); ctx.stroke()

    def update_playhead(self, source_index):
        self.playhead = source_index
        self.graph.queue_draw()

    def _hit(self, x, y):
        if self.nodes[self.selected].mode in ('linked','split'):
            for side in ('in','out'):
                point=handle(self.nodes,self.selected,side)
                if point and math.dist((x,y),self._xy(*point)) <= 12: return self.selected,side,self._xy(*point)
        for i,node in enumerate(self.nodes):
            xy=self._xy(node.position,math.log2(node.speed))
            if math.dist((x,y),xy) <= 14: return i,None,xy
        return None

    def _clicked(self, _gesture, presses, x, y):
        if presses == 2:
            position,level=self._value(x,y);self._add(position,2**level)

    def _begin(self, _gesture, x, y):
        if not self.sequence: return
        hit=self._hit(x,y)
        if hit:
            self.owner.play_button.set_active(False)
            self.selected,side,xy=hit
            self._drag=(side,xy,self.nodes);self._sync();self.graph.queue_draw()

    def _move(self, _gesture, dx, dy):
        if self._drag is None: return
        side,(x,y),original=self._drag
        position,level=self._value(x+dx,y+dy)
        if side: self.nodes=move_handle(original,self.selected,side,position,level)
        else:
            if self.selected in (0,len(original)-1): position=original[self.selected].position
            else:
                _,span=self._bounds();position=round(position*max(span,1))/max(span,1)
                position=max(original[self.selected-1].position+1.01e-9,min(original[self.selected+1].position-1.01e-9,position))
            self.nodes=replace_node(original,self.selected,position=position,speed=2**level)
        self._sync();self.graph.queue_draw()

    def _end(self, gesture, dx, dy):
        if self._drag is not None:
            original = self._drag[2]
            self._move(gesture,dx,dy);self._drag=None
            if self.nodes != original: self._apply(self.nodes)
            else: self._seek()

    def _seek(self):
        timing = self.owner._preview_timing
        if timing is not None:
            source = round(self.nodes[self.selected].position * (timing.trimmed_count-1))
            self.owner.preview_slider.set_value(min(timing.moving_frames-1, timing.source_tick(source)))
