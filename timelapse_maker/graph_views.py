"""A shared retained-photo axis for the Edit curves. The viewport never edits timing."""
import math

from gi.repository import Gdk, Gtk

from .window_lifetime import own_controller
from .palette import AMBER, CURVE, INK, LINE_STRONG, MUTED, PLAYHEAD, SELECTION, STAGE
from .retime import cubic, segments
from .stabilize import node_delta


class GraphViewport:
    """Inclusive endpoints in the kept domain. Store one mapping per range, never one per photo."""
    def __init__(self, timing):
        self.offsets = timing.kept_offsets
        self.last = timing.trimmed_count - 1
        self.before = timing.kept_before
        self.kept = timing.kept_position
        self.fit()

    def fit(self):
        self.first, self.span = 0, self.last

    def at(self, fraction):
        return self.first + self.span*min(1., max(0., fraction))

    def fraction(self, kept):
        return (kept - self.first)/max(1, self.span)

    def move(self, first):
        self.first = max(0, min(self.last-self.span, round(first)))

    def zoom(self, factor, fraction=.5):
        if self.last < 2 or not (math.isfinite(factor) and factor > 0):
            return
        anchor = self.at(fraction)
        self.span = max(1, min(self.last, round(self.span/factor)))
        self.move(anchor - self.span*fraction)

    def reveal(self, kept):
        if kept is not None and not self.first <= kept <= self.first + self.span:
            self.move(kept - self.span/2)


def viewport(owner):
    return getattr(getattr(owner, 'graph_views', None), 'view', None)


def _button(icon, title):
    button = Gtk.Button(icon_name=icon, tooltip_text=title, css_classes=['compact-button'])
    button.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return button


class GraphViews:
    LABELS = ('Speed', 'Exposure ramp', 'Brightness', 'Colour drift', 'Stabilize', 'Temporal')
    LANES = ('retime', 'ramp', 'deflicker', 'color_drift', 'stabilize', 'temporal')
    INSET = 122

    def __init__(self, owner):
        self.owner = owner
        self.key = self.view = self.playhead = self._drag = None
        self.editors = (owner.retime_editor, owner.ramp_editor, owner.deflicker_editor,
                        owner.cleanup_editors['color_drift'], owner.stabilize_graph)
        self.graphs = tuple(getattr(editor, 'graph', editor) for editor in self.editors)
        self.controls = Gtk.Box(spacing=3, valign=Gtk.Align.CENTER, sensitive=False)
        self.mini = Gtk.DrawingArea(width_request=112, height_request=20)
        self.mini.set_draw_func(self._draw_mini)
        self.mini.set_tooltip_text('Drag the highlighted range to pan. Ctrl + scroll over a curve to zoom.')
        self.mini.update_property([Gtk.AccessibleProperty.LABEL], ['Visible range of retained photos'])
        self.controls.append(self.mini)
        self._wire_drag(self.mini, Gdk.BUTTON_PRIMARY)
        self.outward = _button('zoom-out-symbolic', 'Zoom out on curves')
        self.inward = _button('zoom-in-symbolic', 'Zoom in on curves')
        self.reset = _button('zoom-fit-best-symbolic', 'Fit curves to the clip')
        for button, action in ((self.outward, 'curve-zoom-out'), (self.inward, 'curve-zoom-in'), (self.reset, 'curve-fit')):
            button.set_action_name('win.'+action)
            self.controls.append(button)
        self._build_overview()
        self.pointer = {}
        for editor, graph in zip(self.editors, self.graphs):
            self._wire_drag(graph, Gdk.BUTTON_MIDDLE)
            motion = Gtk.EventControllerMotion()
            motion.connect('motion', lambda c, x, _y: self.pointer.update({c.get_widget(): x}))
            own_controller(graph, motion)
            wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
            wheel.connect('scroll', self._scroll)
            own_controller(graph, wheel)
            if editor in (owner.retime_editor, owner.deflicker_editor):
                continue
            bar = editor.add_button.get_parent()
            for step, icon, label in ((1, 'go-next-symbolic', 'Next node'), (-1, 'go-previous-symbolic', 'Previous node')):
                button = _button(icon, label)
                button.connect('clicked', lambda _, e=editor, s=step: self.navigate(e, s))
                bar.prepend(button)

    def sync(self, source):
        """Follow actual source changes without snapping a manually panned range back every draw."""
        w = self.owner
        timing = w._preview_timing
        key = (getattr(getattr(w, 'history', None), 'session_id', None), w.active_ref, timing.source_count,
               timing.settings.trim_start, timing.last_source, timing.settings.trim_cuts) if timing else None
        old = self.key
        if old != key:
            self.key = key
            self.view = GraphViewport(timing) if timing else None
            self._drag = None
            self.controls.set_sensitive(bool(self.view))
        value = self.view.kept(source) if self.view and source is not None else None
        if old != key or value != self.playhead:
            self.playhead = value
            moved = False
            if self.view:
                previous = self.view.first
                self.view.reveal(value)
                moved = previous != self.view.first
            self._changed(redraw=moved or old != key)
        elif self.popover.get_visible():
            self.overview.queue_draw()

    def _changed(self, redraw=True):
        view = self.view
        if view:
            self.inward.set_sensitive(view.span > 1)
            self.outward.set_sensitive(view.span < view.last)
            self.reset.set_sensitive(view.span < view.last)
            if redraw:
                timing = self.owner._preview_timing
                first, last = timing.kept_source(view.first)+1, timing.kept_source(view.first+view.span)+1
                self.range_label.set_label(f'Visible photos {first:,}–{last:,} · {view.span+1:,} retained')
        if redraw:
            for graph in self.graphs:
                graph.queue_draw()
        self.mini.queue_draw()
        self.overview.queue_draw()

    def zoom(self, factor, fraction=None):
        if self.view:
            if fraction is None:
                fraction = self.view.fraction(self.playhead) if self.playhead is not None else .5
                if not 0 <= fraction <= 1:
                    fraction = .5
            self.view.zoom(factor, fraction)
            self._changed()

    def fit(self):
        if self.view:
            self.view.fit()
            self._changed()

    def _wire_drag(self, widget, button):
        drag = Gtk.GestureDrag(button=button)
        drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._move)
        drag.connect('drag-end', self._end)
        drag.connect('cancel', self.cancel_pan)
        own_controller(widget, drag)

    def cancel_pan(self, gesture=None, *_):
        if not self._drag or gesture is not None and gesture.get_widget() is not self._drag[0]:
            return False
        self.view.move(self._drag[2])
        self._drag = None
        self._changed()
        return True

    def _left(self, graph):
        return 44 if graph is self.graphs[0] else 28 if graph is self.graphs[-1] else 16

    def _begin(self, gesture, x, _y):
        if not self.view:
            return
        graph = gesture.get_widget()
        if graph is not self.mini:
            graph.grab_focus()
        self._drag = (graph, x, self.view.first)

    def _move(self, gesture, dx, _dy):
        if not self._drag or gesture.get_widget() is not self._drag[0]:
            return
        graph, x, first = self._drag
        if graph is self.mini:
            scale = self.view.last/max(1, graph.get_width()-2)
            centre = first if first <= (x-1)*scale <= first+self.view.span else (x-1)*scale-self.view.span/2
            self.view.move(centre+dx*scale)
        else:
            width = max(1, graph.get_width()-self._left(graph)-16)
            self.view.move(first-dx*self.view.span/width)
        self._changed()

    def _end(self, gesture, dx, dy):
        if not self._drag or gesture.get_widget() is not self._drag[0]:
            return
        if gesture.get_widget() is self.mini and abs(dx) < 3:
            self._seek(self._drag[1]/max(1, self.mini.get_width()))
        else:
            self._move(gesture, dx, dy)
        self._drag = None

    def _scroll(self, controller, dx, dy):
        if not self.view or not (dx or dy):
            return False
        graph = controller.get_widget()
        if controller.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK:
            left = self._left(graph)
            x = self.pointer.get(graph, graph.get_width()/2)
            ratio = (x-left)/max(1, graph.get_width()-left-16)
            self.zoom(2. if (dy or dx) < 0 else .5, min(1., max(0., ratio)))
        elif self.view.span < self.view.last:
            delta = dx if abs(dx) > abs(dy) else dy
            self.view.move(self.view.first + math.copysign(max(1, abs(delta)*self.view.span/8), delta))
            self._changed()
        else:
            return False
        graph.grab_focus()
        return True

    def _seek(self, fraction):
        if not self.view:
            return
        kept = round(self.view.last*min(1., max(0., fraction)))
        self.view.reveal(kept)
        timing = self.owner._preview_timing
        self.owner.play_button.set_active(False)
        self.owner.preview_slider.set_value(min(timing.moving_frames-1, timing.source_tick(kept)))
        self._changed()

    def navigate(self, editor, step):
        """Visit kept nodes in photo order, including both visible motion axes."""
        if not self.view:
            return
        self.owner.play_button.set_active(False)
        if editor is self.owner.retime_editor:
            editor._select(step)
            editor.graph.grab_focus()
            return
        if editor is self.owner.stabilize_graph:
            if not editor.points:
                return
            nodes = sorted((f, a) for f, a, _ in editor.nodes if editor.axis_buttons[a].get_active()
                           and self.view.kept(f) is not None)
            widget = editor
        else:
            if not editor._editable():
                return
            nodes = [f for f, _ in editor._nodes() if self.view.kept(f) is not None]
            widget = editor.graph
        if not nodes:
            return
        positions = [self.view.kept(n[0] if isinstance(n, tuple) else n) for n in nodes]
        if editor.selected in nodes:
            selected = (nodes.index(editor.selected)+step) % len(nodes)
        else:
            current = self.playhead if self.playhead is not None else -1
            selected = next((i for i in range(len(nodes))[::step] if (positions[i]-current)*step > 0),
                            0 if step > 0 else -1)
        editor.selected = nodes[selected]
        editor._sync_buttons()
        self._seek(positions[selected] / max(1, self.view.last))
        widget.grab_focus()
        widget.queue_draw()

    def cancel(self, editor):
        """Escape a node or handle drag before its single commit on release."""
        drag = getattr(editor, '_drag', None)
        if drag is None or editor is self.owner.retime_editor and drag[0] == 'scrub':
            return False
        editor._drag = None
        if editor is self.owner.retime_editor:
            editor.nodes = drag[2]
            editor._snapped = False
            editor._sync()
        elif editor is self.owner.stabilize_graph:
            editor.nodes = drag[2]
        else:
            editor._draft = None
        getattr(editor, 'graph', editor).queue_draw()
        return True

    def _build_overview(self):
        self.popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8,
                      margin_start=8, margin_end=8)
        self.range_label = Gtk.Label(xalign=0, css_classes=['heading'])
        box.append(self.range_label)
        self.overview = Gtk.DrawingArea(width_request=540, height_request=222, focusable=True)
        self.row = 0
        self.overview.update_property([Gtk.AccessibleProperty.LABEL], ['Correction lanes across retained photos'])
        self.overview.set_draw_func(self._draw_overview)
        self.overview.connect('map', self._overview_open)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._overview_key)
        own_controller(self.overview, keys)
        click = Gtk.GestureClick()
        click.connect('pressed', self._overview_click)
        own_controller(self.overview, click)
        box.append(self.overview)
        box.append(Gtk.Label(label='Click a lane to seek. Use arrows to explore and Enter to open a curve. '
                                   'Cyan marks active corrections and amber marks cuts.',
                             xalign=0, wrap=True, max_width_chars=58, css_classes=['dim-label']))
        self.popover.set_child(box)
        self.button = Gtk.MenuButton(icon_name='view-list-symbolic', popover=self.popover,
                                     tooltip_text='Correction overview', css_classes=['compact-button'])
        self.button.update_property([Gtk.AccessibleProperty.LABEL], ['Correction overview'])
        self.controls.append(self.button)

    def _overview_open(self, widget):
        active = self.owner.curve_stack.get_visible_child_name()
        self._select_lane(self.LANES.index(active) if active in self.LANES else 0)
        widget.grab_focus()

    def _select_lane(self, index):
        self.row = index % len(self.LANES)
        self.overview.update_property([Gtk.AccessibleProperty.DESCRIPTION], [self.LABELS[self.row]])
        self.overview.queue_draw()

    def _overview_key(self, _controller, key, _code, _state):
        if not self.view:
            return False
        if key in (Gdk.KEY_Up, Gdk.KEY_Down):
            self._select_lane(self.row + (1 if key == Gdk.KEY_Down else -1))
        elif key in (Gdk.KEY_Left, Gdk.KEY_Right):
            # A fast curve can put several photos on the same tick. The last one wins.
            # Step to the preceding displayed photo, skipping repeats and end holds.
            timing = self.owner._preview_timing
            current = self.playhead or 0
            if key == Gdk.KEY_Left:
                tick = timing.source_tick(current)-1
            elif current < self.view.last:
                tick = timing.source_tick(current+1)
            else:
                return True
            if 0 <= tick < timing.moving_frames:
                self.owner.play_button.set_active(False)
                self.owner.preview_slider.set_value(tick)
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._open_lane(self.row)
        else:
            return False
        return True

    def _open_lane(self, index, fraction=None):
        self.button.popdown()
        if index < len(self.graphs) and not self.owner._select_edit_tool(self.LANES[index]):
            return
        if fraction is not None:
            self._seek(fraction)
        if index < len(self.graphs):
            self.graphs[index].grab_focus()
        else:
            self.owner.activate_action('win.pacing', None)

    def _overview_click(self, _gesture, _count, x, y):
        if not self.view:
            return
        index = min(len(self.LANES)-1, max(0, int(y*len(self.LANES)/max(1, self.overview.get_height()))))
        fraction = (x-self.INSET)/max(1, self.overview.get_width()-self.INSET-4) if x >= self.INSET else None
        self._open_lane(index, fraction)

    def _draw_range(self, ctx, left, right, height):
        view = self.view
        factor = (right-left)/max(1, view.last)
        if view.span < view.last:
            start = left + view.first*factor
            width = max(2, view.span*factor)
            ctx.set_source_rgba(*SELECTION, .16)
            ctx.rectangle(start, 1, width, height-2)
            ctx.fill_preserve()
            ctx.set_source_rgb(*SELECTION)
            ctx.set_line_width(1)
            ctx.stroke()
        ctx.set_source_rgb(*AMBER)
        for boundary in view.offsets[1:]:
            x = left + (boundary-.5)*factor
            ctx.rectangle(x-.5, 0, 1, height)
        ctx.fill()
        if self.playhead is not None:
            ctx.set_source_rgb(*PLAYHEAD)
            ctx.rectangle(left + self.playhead*factor-1, 0, 2, height)
            ctx.fill()

    def _draw_mini(self, _area, ctx, width, height):
        ctx.set_source_rgb(*STAGE)
        ctx.paint()
        if self.view:
            ctx.set_source_rgb(*LINE_STRONG)
            ctx.rectangle(1, height/2-2, width-2, 4)
            ctx.fill()
            self._draw_range(ctx, 1, width-1, height)

    def _series(self, index):
        """Use bounded editor samples only. No photo access or re-analysis in the drawing callback."""
        timing = self.owner._preview_timing
        start = timing.settings.trim_start
        if index == 0:
            for segment in segments(self.editors[0].nodes):
                xs, ys = zip(*segment)
                for step in range(17):
                    yield cubic(*xs, step/16)*self.view.last, cubic(*ys, step/16)
            return
        editor = self.editors[index]
        if index == 2:
            values = ((row, corrected-source) for row, source, corrected, valid in editor.graph_points if valid)
        elif index == 4:
            start = editor.first
            kept_x, kept_y = editor.kept_path(editor.points)
            values = ((row, math.hypot(x-kx, y-ky)) for (row, x, y, *_), kx, ky in
                      zip(editor.points, kept_x, kept_y))
        else:
            anchors, count = editor._anchors(), editor._count()
            points = editor.tint_points if index == 3 and editor.tint_axis else editor.points
            values = ((p[0], p[2] + node_delta(anchors, 0, p[0], count) - p[1]) for p in points)
        for row, value in values:
            kept = self.view.kept(start+row)
            if kept is not None:
                yield kept, value

    def _draw_overview(self, _area, ctx, width, height):
        if not self.view:
            return
        settings = self.owner._preview_timing.settings
        left, right = self.INSET, width-4
        factor = (right-left)/max(1, self.view.last)
        lane = height/len(self.LANES)
        ctx.set_font_size(13)
        for i, (name, title) in enumerate(zip(self.LANES, self.LABELS)):
            top = i*lane
            active = (any(value > 0 for _, _, value in settings.temporal_effects) or
                      settings.denoise_enabled and settings.denoise_strength > 0) if name == 'temporal' else (
                      getattr(settings, name+'_enabled') and getattr(settings, name+'_strength', 1) > 0)
            if self.row == i:
                ctx.set_source_rgb(*SELECTION)
                ctx.rectangle(0, top+6, 2, lane-12)
                ctx.fill()
            ctx.set_source_rgb(*(INK if active else MUTED))
            ctx.move_to(4, top+lane/2+4)
            ctx.show_text(title)
            ctx.set_source_rgba(*(CURVE if active else MUTED), .13 if active else .05)
            ctx.rectangle(left, top+2, right-left, lane-4)
            ctx.fill()
            status = '' if active else 'Off'
            if name == 'temporal':
                ctx.set_source_rgb(*CURVE)
                repairs = 0
                for row, *_ in settings.gap_repairs:
                    kept = self.view.kept(row)
                    if kept is not None:
                        repairs += 1
                        a, b = max(0, kept-.5), min(self.view.last, kept+.5)
                        ctx.rectangle(left+a*factor, top+3, max(2, (b-a)*factor), lane-6)
                ctx.fill()
                if repairs:
                    status = ''
                elif active:
                    status = 'On · entire clip'
            elif active:
                samples = list(self._series(i))
                if samples:
                    low, high = min(v for _, v in samples), max(v for _, v in samples)
                    ctx.set_source_rgb(*CURVE)
                    ctx.set_line_width(1.5)
                    for j, (kept, value) in enumerate(samples):
                        y = top + lane/2 - (value-(low+high)/2)*(lane-12)/max(.01, high-low)
                        (ctx.line_to if j else ctx.move_to)(left+kept*factor, y)
                    ctx.stroke()
                else:
                    status = 'On · no measurements yet'
            if status:
                ctx.set_source_rgb(*(CURVE if active else MUTED))
                ctx.move_to(left+8, top+lane/2+4)
                ctx.show_text(status)
        self._draw_range(ctx, left, right, height)
