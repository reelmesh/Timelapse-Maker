"""GTK speed-node editor with source-frame coordinates and logarithmic speed handles."""
from dataclasses import replace
import math

from gi.repository import Gdk, Gtk

from .window_lifetime import own_controller
from .engine import RETIME_PRESETS, TimingMap
from .graph_views import viewport
from .palette import AMBER, CURVE, GUIDE, LINE_STRONG, MUTED, PLAYHEAD, SELECTION
from .retime import (RetimeNode, MAX_NODES, MIN_SPEED, MAX_SPEED, MIN_LEVEL, MAX_LEVEL,
                     MODES, change_mode, handle, move_handle, replace_node, segments, cubic, speed_at)

LEFT = 44  # graph plot's left edge, which the node toolbar lines up with
GRAB = 6  # px either side of a playhead that a press or hover catches
_RESIZE = []


def draw_playhead(ctx, x, bottom, width=1.5):
    """Main-timeline playhead language: a line and a pentagon grab handle at the top (y 0..12)."""
    ctx.set_source_rgb(*PLAYHEAD); ctx.set_line_width(width)
    ctx.move_to(x, 0); ctx.line_to(x, bottom); ctx.stroke()
    ctx.move_to(x - 6, 0); ctx.line_to(x + 6, 0); ctx.line_to(x + 6, 6.6); ctx.line_to(x, 12); ctx.line_to(x - 6, 6.6)
    ctx.close_path(); ctx.fill()


def draw_readout(ctx, x, text, width):
    """Small label beside the playhead handle, flipped to its left near the right edge."""
    if x < 0 or x > width:
        return
    ctx.set_font_size(12); advance = ctx.text_extents(text).x_advance
    ctx.set_source_rgb(*PLAYHEAD)
    ctx.move_to(x + 9 if x + 9 + advance <= width - 2 else max(2, x - 9 - advance), 14); ctx.show_text(text)


def playhead_cursor(widget, near):
    """Horizontal-resize cursor while hovering a playhead; the default elsewhere."""
    if not _RESIZE: _RESIZE.append(Gdk.Cursor.new_from_name('ew-resize', None))
    if near != getattr(widget, '_playhead_near', False):
        widget._playhead_near = near; widget.set_cursor(_RESIZE[0] if near else None)


def step_slider(owner, keyval, state):
    """Left/Right one output frame (Shift: 10), Home/End the ends; the preview slider clamps and seeks."""
    slider = owner.preview_slider; adjustment = slider.get_adjustment()
    step = 10 if state & Gdk.ModifierType.SHIFT_MASK else 1; value = round(slider.get_value())
    target = {Gdk.KEY_Left: value - step, Gdk.KEY_Right: value + step,
              Gdk.KEY_Home: adjustment.get_lower(), Gdk.KEY_End: adjustment.get_upper()}.get(keyval)
    if target is None: return False
    owner.play_button.set_active(False)
    slider.set_value(max(adjustment.get_lower(), min(adjustment.get_upper(), target)))
    return True


def focus_keys(graph, owner):
    """Focusable graph whose arrow/Home/End keys step the preview."""
    graph.set_focusable(True)
    keys = Gtk.EventControllerKey()
    keys.connect('key-pressed', lambda _c, keyval, _code, state: step_slider(owner, keyval, state))
    own_controller(graph, keys)


def kept_x(timing, source, left, right, owner=None):
    """x of a source frame on a kept-frame axis: cut frames are skipped, as in output time on the timeline."""
    if view := viewport(owner):
        return left + view.fraction(min(view.last, view.before(source))) * (right - left)
    span = max(1, timing.trimmed_count - 1)
    return left + min(span, timing.kept_before(source)) / span * (right - left)


def kept_at(timing, x, left, right, owner=None):
    """Kept-frame index under x on a kept-frame axis."""
    fraction = max(0, min(1, (x - left) / max(1, right - left)))
    view = viewport(owner)
    return round(view.at(fraction) if view else fraction * max(0, timing.trimmed_count - 1))


def draw_cuts(ctx, timing, left, right, top, bottom, owner=None):
    """Amber line at each Trim cut on a kept-frame axis, between the kept frames either side, as on the timeline."""
    view = viewport(owner)
    first, span = (view.first, view.span) if view else (0, timing.trimmed_count - 1)
    ctx.set_source_rgb(*AMBER); ctx.set_line_width(1.5)
    boundaries = view.offsets[1:] if view else timing.kept_offsets[1:]
    for boundary in boundaries:
        if first < boundary <= first + span:
            x = left + (boundary - first - .5) / max(1, span) * (right - left)
            ctx.move_to(x, top); ctx.line_to(x, bottom); ctx.stroke()


def frame_labels(timing, owner=None, intervals=2):
    """Keep cut labels honest and place a single label per visible photo on short clips."""
    view = viewport(owner)
    first, span = (view.first, view.span) if view else (0, timing.trimmed_count - 1)
    steps = min(span, intervals)
    for i in range(steps+1):
        kept = round(i*span/max(1, steps))
        yield kept/max(1, span), timing.kept_source(first+kept)+1


def handle_source(timing, position):
    """Source-frame coordinate of a fractional speed handle, interpolated across gaps."""
    scaled = position*(timing.trimmed_count-1)
    i = math.floor(scaled)
    a = timing.kept_source(i)
    b = timing.kept_source(min(timing.trimmed_count-1, i+1))
    return 1+a+(b-a)*(scaled-i)


def handle_position(timing, frame):
    source = frame-1
    span = timing.trimmed_count-1
    right = timing.kept_before(math.ceil(source))
    if right == 0: return 0.
    if right > span: return 1.
    a, b = timing.kept_source(right-1), timing.kept_source(right)
    return (right-1 + (source-a)/(b-a))/span


def draw_labels(ctx, timing, owner, left, right, y, intervals=2):
    ctx.set_source_rgb(*MUTED)
    ctx.set_font_size(11)
    for fraction, source in frame_labels(timing, owner, intervals):
        text = f'{source:,}'
        ctx.move_to(left+(right-left-ctx.text_extents(text).x_advance)*fraction, y)
        ctx.show_text(text)


def clip_plot(ctx, left, right, height):
    ctx.save()
    ctx.rectangle(left, 0, right-left, height)
    ctx.clip()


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
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True, css_classes=['inspector-form'])
        self.owner = owner
        self.sequence = self.settings = None
        self.nodes = (RetimeNode(0), RetimeNode(1))
        self.selected = 0
        self._syncing = False
        self._drag = None
        self._context = self._timing = None
        self.playhead = None
        self._snapped = False
        self._scrub_kept = None
        self.append(Gtk.Label(label='Playback speed', xalign=0, css_classes=['section-title']))
        # Five presets wrap onto two rows to fit the Inspector column.
        presets = Gtk.Grid(row_spacing=4, column_spacing=4)
        self.preset_buttons = {}
        for i, (key, (label, _)) in enumerate(RETIME_PRESETS.items()):
            button = Gtk.Button(label=label, css_classes=['compact-button'])
            button.connect('clicked', lambda _, k=key: self._legacy(k))
            self.preset_buttons[key] = button; presets.attach(button, i % 3, i // 3, 1, 1)
        self.append(Gtk.Label(label='Presets', xalign=0, css_classes=['form-label'])); self.append(presets)
        self.append(Gtk.Label(label='Double-click to add a node; drag square handles to shape the curve.',
                              wrap=True, xalign=0, max_width_chars=34, css_classes=['dim-label']))
        self.graph = Gtk.DrawingArea(height_request=120, hexpand=True, vexpand=True)
        self.graph.set_draw_func(self._draw)
        click = Gtk.GestureClick(); click.connect('pressed', self._clicked); own_controller(self.graph, click)
        drag = Gtk.GestureDrag(); drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._move); drag.connect('drag-end', self._end); own_controller(self.graph, drag)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', lambda _c, x, _y: playhead_cursor(self.graph, self._near_playhead(x)))
        motion.connect('leave', lambda *_: playhead_cursor(self.graph, False)); own_controller(self.graph, motion)
        focus_keys(self.graph, owner)
        # Node toolbar over the graph, as Stabilize's: node type, previous/next, frame and speed, add/remove.
        bar = Gtk.Box(spacing=4, margin_start=LEFT - 4, margin_top=2)
        bar.update_property([Gtk.AccessibleProperty.LABEL], ['Selected node'])
        self.modes = {}
        for name in MODES:
            button = Gtk.CheckButton(label=name.title(), tooltip_text=f'Node type: {name}')
            if self.modes: button.set_group(next(iter(self.modes.values())))
            button.connect('toggled', lambda b, m=name: self._mode(m) if b.get_active() else None)
            self.modes[name] = button; bar.append(button)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for step, icon, label in ((-1, 'go-previous-symbolic', 'Previous node'), (1, 'go-next-symbolic', 'Next node')):
            button = Gtk.Button(icon_name=icon, tooltip_text=label, css_classes=['compact-button'])
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect('clicked', lambda _, step=step: self._select(step))
            bar.append(button)
        self.frame = Gtk.SpinButton.new_with_range(1, 1_000_000_000, 1); self.frame.set_width_chars(6)
        self.speed = Gtk.SpinButton.new_with_range(MIN_SPEED, MAX_SPEED, .05); self.speed.set_digits(2); self.speed.set_width_chars(5)
        for label, widget in (('Frame', self.frame), ('Speed ×', self.speed)):
            widget.add_css_class('compact-spin'); widget.set_valign(Gtk.Align.CENTER)
            bar.append(Gtk.Label(label=label, mnemonic_widget=widget, css_classes=['dim-label'])); bar.append(widget)
            widget.connect('value-changed', self._numeric)
        self.frame.update_property([Gtk.AccessibleProperty.LABEL], ['Selected node source frame'])
        self.speed.update_property([Gtk.AccessibleProperty.LABEL], ['Selected node speed multiplier'])
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.add = Gtk.Button(icon_name='list-add-symbolic', css_classes=['compact-button'],
                              tooltip_text='Add a node on the curve at the playhead (double-click the graph also adds)')
        self.add.connect('clicked', lambda *_: self._add())
        self.remove = Gtk.Button(icon_name='list-remove-symbolic', css_classes=['compact-button'],
                                 tooltip_text='Remove the selected node')
        self.remove.connect('clicked', lambda *_: self._remove())
        self.add.update_property([Gtk.AccessibleProperty.LABEL], ['Add node'])
        self.remove.update_property([Gtk.AccessibleProperty.LABEL], ['Delete node'])
        bar.append(self.add); bar.append(self.remove)
        # app.py moves graph_panel (bar + graph) into the curve panel; nothing else depends on its position.
        self.graph_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.graph_panel.append(bar); self.graph_panel.append(self.graph)
        self.append(self.graph_panel)
        reset = Gtk.Button(label='Reset curve'); reset.connect('clicked', lambda *_: self._apply((RetimeNode(0), RetimeNode(1)), multiplier=1))
        example = Gtk.Button(label='Load example'); example.connect('clicked', lambda *_: self._example())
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
        grid = Gtk.Grid(row_spacing=6, column_spacing=8)
        for row, side in enumerate(('in', 'out')):
            frame = Gtk.SpinButton.new_with_range(1, 1_000_000_000, .1); frame.set_digits(2); frame.set_width_chars(8)
            speed = Gtk.SpinButton.new_with_range(MIN_SPEED, MAX_SPEED, .05); speed.set_digits(2); speed.set_width_chars(5)
            frame.add_css_class('compact-spin'); speed.add_css_class('compact-spin')
            grid.attach(Gtk.Label(label=f'{side.title()} handle', xalign=0, css_classes=['form-label']), 0,row,1,1); grid.attach(frame,1,row,1,1)
            grid.attach(Gtk.Label(label='×', tooltip_text='Speed ×', css_classes=['dim-label']),2,row,1,1); grid.attach(speed,3,row,1,1)
            frame.connect('value-changed', lambda _, s=side: self._numeric_handle(s))
            speed.connect('value-changed', lambda _, s=side: self._numeric_handle(s))
            frame.update_property([Gtk.AccessibleProperty.LABEL], [f'{side.title()} handle source frame'])
            speed.update_property([Gtk.AccessibleProperty.LABEL], [f'{side.title()} handle speed multiplier'])
            self.handle_fields[side] = frame, speed
        self.handles = grid
        grid.set_halign(Gtk.Align.START)
        grid.update_property([Gtk.AccessibleProperty.LABEL], ['Handle coordinates'])
        self.append(grid)
        self.append(Gtk.Separator(margin_top=2, margin_bottom=2))
        resets = Gtk.Box(spacing=8)
        resets.append(reset); resets.append(example); self.append(resets)
        self.summary = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=['lime'])
        self.append(self.summary)

    def set_context(self, sequence, settings):
        context = (sequence, settings)
        if context == self._context: return
        self._context = context
        self.sequence, self.settings = sequence, settings
        self.nodes = settings.retime_nodes or preset_nodes(settings.retime_preset)
        self.selected = min(self.selected, len(self.nodes)-1)
        self._timing = TimingMap(settings, sequence.frame_count) if sequence else None
        self.set_sensitive(sequence is not None)
        self.graph_panel.set_sensitive(sequence is not None)   # it lives in the curve panel, outside this box
        self.sequence_controls.set_sensitive(sequence is not None)
        self._sync()
        self.graph.queue_draw()
        if sequence:
            timing = TimingMap(settings, sequence.frame_count)
            self.summary.set_label(f'{timing.moving_frames:,} moving + {timing.hold_frames:,} held = {timing.output_frames:,} frames · {timing.duration:.2f} s')
        else: self.summary.set_label('Choose a sequence')

    def _bounds(self):
        return self.settings.trim_start + 1, self._timing.trimmed_count - 1

    def _playhead_position(self):
        """Playhead as a curve position 0..1 (kept-frame space), or None without one."""
        if self.playhead is None or self.sequence is None: return None
        span = self._timing.trimmed_count - 1
        return max(0, min(span, self._timing.kept_before(self.playhead))) / max(span, 1)

    def _playhead_x(self):
        position = self._playhead_position()
        return None if position is None else self._xy(position, 0)[0]

    def _near_playhead(self, x):
        px = self._playhead_x()
        return px is not None and abs(x - px) <= GRAB

    def readout(self):
        """Source frame (1-based) and curve speed at the playhead."""
        position = self._playhead_position()
        if position is None: return ''
        return f'Frame {self.playhead + 1} · {speed_at(self.nodes, position):.2f}×'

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
            span = self._timing.trimmed_count-1 if self.sequence else 0
            first = self._timing.kept_source(0)+1 if self.sequence else 1
            last = self._timing.kept_source(span)+1 if self.sequence else 1
            self.frame.set_range(first, max(first+1, last))
            self.frame.set_value(self._timing.kept_source(round(span*node.position))+1 if self.sequence else first)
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
                    frame.set_range(first, max(first+1, last))
                    frame.set_value(handle_source(self._timing, point[0]) if self.sequence else first)
                    speed.set_value(2**point[1])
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
        self.owner.play_button.set_active(False)
        self.selected = (self.selected + step) % len(self.nodes)
        self._sync(); self.graph.queue_draw(); self._seek()
        self.graph.grab_focus()

    def _nudge(self, step):
        if self.sequence:
            speed = max(MIN_SPEED, min(MAX_SPEED, round(self.nodes[self.selected].speed+step, 3)))
            if speed != self.nodes[self.selected].speed:
                self._apply(replace_node(self.nodes, self.selected, speed=speed))

    def _mode(self, mode):
        if not self._syncing and self.sequence: self._apply(change_mode(self.nodes, self.selected, mode))

    def _numeric(self, widget):
        if self._syncing or not self.sequence: return
        node = self.nodes[self.selected]
        if widget is self.speed: self._apply(replace_node(self.nodes, self.selected, speed=self.speed.get_value()))
        else:
            if not 0 < self.selected < len(self.nodes)-1: return
            span = self._timing.trimmed_count-1
            source = self.frame.get_value_as_int()-1
            kept = self._timing.kept_position(source)
            if kept is None:
                # A spin step from either side skips the omitted stretch in the chosen direction.
                forward = source > self._timing.kept_source(round(node.position*span))
                kept = self._timing.kept_before(source) - (0 if forward else 1)
            position = kept/max(span, 1)
            lo, hi = self.nodes[self.selected-1].position, self.nodes[self.selected+1].position
            self._apply(replace_node(self.nodes, self.selected, position=max(lo+1.01e-9,min(hi-1.01e-9,position))))

    def _numeric_handle(self, side):
        if self._syncing or not self.sequence: return
        frame,speed = self.handle_fields[side]
        self._apply(move_handle(self.nodes,self.selected,side,handle_position(self._timing, frame.get_value()),
                                math.log2(speed.get_value())))

    def add_at_playhead(self):
        """N always acts here. The toolbar also offers an insertion in the longest empty segment."""
        self.owner.play_button.set_active(False)
        position = self._playhead_position()
        if position is None:
            return
        for index, node in enumerate(self.nodes):
            if abs(node.position-position) < 1e-6:
                self.selected = index
                self._sync()
                self.graph.queue_draw()
                self.owner._toast('Selected the existing speed node at the playhead.')
                return
        if len(self.nodes) >= MAX_NODES:
            self.owner._toast('Remove a speed node before adding another.')
            return
        self._add(position, speed_at(self.nodes, position))

    def _add(self, position=None, speed=1):
        if not self.sequence or len(self.nodes) >= MAX_NODES: return
        _,span = self._bounds()
        if span < 2: return
        playhead = self._playhead_position()
        if position is None and playhead is not None and 0 < playhead < 1 and \
                all(abs(n.position-playhead) > 1e-6 for n in self.nodes):
            position, speed = playhead, speed_at(self.nodes, playhead)  # on the curve: shape unchanged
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
        if view := viewport(self.owner):
            position = view.fraction(position*view.last)
        return 44+position*max(1,self.graph.get_width()-60), 22+(MAX_LEVEL-level)/(MAX_LEVEL-MIN_LEVEL)*max(1,self.graph.get_height()-54)

    def _value(self, x, y):
        position = max(0,min(1,(x-44)/max(1,self.graph.get_width()-60)))
        if view := viewport(self.owner):
            position = view.at(position) / max(1, view.last)
        level = max(MIN_LEVEL,min(MAX_LEVEL,MAX_LEVEL-(y-22)/max(1,self.graph.get_height()-54)*(MAX_LEVEL-MIN_LEVEL)))
        return position,level

    def _draw(self, _area, ctx, width, height):
        ctx.set_font_size(11)
        for speed in (.1,.25,.5,1,2,4,8):
            _,y = self._xy(0,math.log2(speed))
            ctx.set_source_rgb(*LINE_STRONG); ctx.move_to(44,y);ctx.line_to(width-16,y);ctx.stroke()
            ctx.set_source_rgb(*MUTED);ctx.move_to(2,y+4);ctx.show_text(f'{speed:g}×')
        if not self.sequence: return
        draw_labels(ctx, self._timing, self.owner, LEFT, width-16, height-8, intervals=5)
        clip_plot(ctx, LEFT-7, width-9, height)
        ctx.set_source_rgb(*CURVE);ctx.set_line_width(2)
        for segment in segments(self.nodes):
            xs,zs = zip(*segment)
            for j in range(41):
                x,y = self._xy(cubic(*xs,j/40),cubic(*zs,j/40))
                (ctx.move_to if j == 0 else ctx.line_to)(x,y)
            ctx.stroke()
        draw_cuts(ctx, self._timing, 44, width - 16, 20, height - 28, self.owner)
        node = self.nodes[self.selected]
        if node.mode in ('linked','split'):
            nx,ny = self._xy(node.position,math.log2(node.speed))
            for side in ('in','out'):
                point=handle(self.nodes,self.selected,side)
                if point:
                    x,y=self._xy(*point);ctx.set_source_rgb(*GUIDE)
                    ctx.set_line_width(1);ctx.move_to(nx,ny);ctx.line_to(x,y);ctx.stroke();ctx.rectangle(x-4,y-4,8,8);ctx.fill()
        for i,node in enumerate(self.nodes):
            x,y=self._xy(node.position,math.log2(node.speed));ctx.set_source_rgb(*(SELECTION if i==self.selected else CURVE))
            ctx.arc(x,y,7 if i==self.selected else 5,0,2*math.pi)
            if i==self.selected: ctx.fill()
            else: ctx.stroke()

        ctx.restore()
        x = self._playhead_x()
        if x is not None and LEFT-.01 <= x <= width-15.99:
            draw_playhead(ctx, x, height - 28, 3 if self._snapped else 1.5)
            draw_readout(ctx, x, self.readout(), width)

    def update_playhead(self, source_index):
        if source_index != self.playhead:
            self.playhead = source_index; self.graph.queue_draw()

    def _hit(self, x, y):
        # Short segments can put both handles and the node in the same hit area.
        hits = []
        if self.nodes[self.selected].mode in ('linked', 'split'):
            for side in ('in', 'out'):
                point = handle(self.nodes, self.selected, side)
                if point:
                    xy = self._xy(*point)
                    if math.dist((x, y), xy) <= 12:
                        hits.append((self.selected, side, xy))
        for index, node in enumerate(self.nodes):
            xy = self._xy(node.position, math.log2(node.speed))
            if math.dist((x, y), xy) <= 14:
                hits.append((index, None, xy))
        return min(hits, key=lambda hit: math.dist((x, y), hit[2]), default=None)

    def _clicked(self, _gesture, presses, x, y):
        if presses == 2:
            position,level=self._value(x,y);self._add(position,2**level)

    def _begin(self, _gesture, x, y):
        self.graph.grab_focus()
        if not self.sequence: return
        self.owner.play_button.set_active(False)
        # The playhead's pentagon wins over a node under it; elsewhere nodes and handles keep their drags.
        hit=None if y <= 14 and self._near_playhead(x) else self._hit(x,y)
        if hit:
            self.selected,side,xy=hit
            self._drag=(side,xy,self.nodes);self._sync();self.graph.queue_draw()
        else:
            start = self._playhead_x() if self._near_playhead(x) else x  # grabbing the line does not jump
            self._drag = ('scrub', start); self._scrub_kept = None; self._scrub(start)

    def _scrub(self, x):
        """Seek to the kept frame under x; only when that frame changes."""
        timing = self.owner._preview_timing
        if timing is None: return
        kept = round(self._value(x, 0)[0] * (timing.trimmed_count-1))
        if kept != self._scrub_kept:
            self._scrub_kept = kept
            self.owner.preview_slider.set_value(min(timing.moving_frames-1, timing.source_tick(kept)))

    def _move(self, _gesture, dx, dy):
        if self._drag is None: return
        if self._drag[0] == 'scrub': self._scrub(self._drag[1]+dx); return
        side,(x,y),original=self._drag
        position,level=self._value(x+dx,y+dy)
        if side: self.nodes=move_handle(original,self.selected,side,position,level)
        else:
            if self.selected in (0,len(original)-1): position=original[self.selected].position
            else:
                _,span=self._bounds();position=round(position*max(span,1))/max(span,1)
                playhead=self._playhead_x()
                self._snapped=playhead is not None and abs(x+dx-playhead) <= GRAB
                if self._snapped: position=self._playhead_position()
                position=max(original[self.selected-1].position+1.01e-9,min(original[self.selected+1].position-1.01e-9,position))
            self.nodes=replace_node(original,self.selected,position=position,speed=2**level)
        self._sync();self.graph.queue_draw()

    def _end(self, gesture, dx, dy):
        if self._drag is not None and self._drag[0] == 'scrub':
            self._move(gesture,dx,dy);self._drag=None
        elif self._drag is not None:
            original = self._drag[2]
            self._move(gesture,dx,dy);self._drag=None;self._snapped=False
            if self.nodes != original: self._apply(self.nodes)
            else: self._seek()

    def _seek(self):
        timing = self.owner._preview_timing
        if timing is not None:
            source = round(self.nodes[self.selected].position * (timing.trimmed_count-1))
            self.owner.preview_slider.set_value(min(timing.moving_frames-1, timing.source_tick(source)))
