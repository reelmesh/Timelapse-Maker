"""Stabilize sub-timeline for the curve panel: the analysed camera path per axis, like Resolve's stabilizer graph.

``StabilizeGraph(owner)`` (owner: the window, for its preview slider, timing, Play button and ``_change_cleanup``);
``graph.panel`` (axis toggles and node buttons over the graph) goes into the curve panel.

- ``set_data(points, first, zoom, count, correction_fraction=1.)``: ``points`` from ``stabilize.graph_points`` (trimmed index In = 0, kept
  path without nodes), ``first`` the source index of In, ``zoom`` the fill zoom (math.inf: too large), ``count`` the
  analysed frames. The fill limit scales the correction after the requested node offsets.
- ``set_nodes(nodes)``: the clip's ``stabilize_nodes``, ``(source_frame, axis, delta)``; edits are sent back to the
  window as a ``stabilize_nodes`` patch (one undo step each).
- ``set_message(text)``: shown instead of curves (``set_data(())`` first), e.g. while analysing.
- ``set_playhead(index | None)``: trimmed index shown in the viewer; cheap, call on every preview frame.

X and Y lanes on one pixel scale (hide one to isolate the other at full height): the camera path in muted grey, what
is kept in Curve Cyan with its nodes, the shake removed shaded between them, unsure frames as Amber bands, the Coral
playhead. Click or drag seeks; double-click a lane adds a node on the kept path, drag a node up or down to move the
kept path there (it fades linearly to the neighbouring nodes and the clip ends), right-click or Delete removes it.
Keys: arrows step frames, Up/Down move the selected node 1 px (Shift: 10), N adds nodes at the playhead.
"""
from bisect import bisect_left
import math

from gi.repository import Gdk, Gtk

from .window_lifetime import own_controller
from .palette import AMBER, CURVE, LINE_STRONG, MUTED, SELECTION, STAGE
from .retime_ui import GRAB, clip_plot, draw_labels, draw_cuts, draw_playhead, draw_readout, focus_keys, kept_at, kept_x, playhead_cursor
from .stabilize import axis_nodes, node_delta

LEFT, RIGHT, TOP = 28, 16, 18
NODE = 5   # node half-size and hit radius, px


class StabilizeGraph(Gtk.DrawingArea):
    def __init__(self, owner):
        super().__init__(height_request=120, hexpand=True, vexpand=True)
        self.owner, self.points, self.first, self.zoom, self.count = owner, (), 0, 1., 1
        self.correction_fraction = 1.
        self.playhead, self.message, self._scrub = None, 'Turn on Apply stabilize to analyse the camera motion', None
        self.nodes, self.selected, self._drag, self._lanes, self._lane_bounds, self._scale = (), None, None, {}, {}, 1.
        self.update_property([Gtk.AccessibleProperty.LABEL], ['Stabilize camera motion graph'])
        self.set_draw_func(self._draw)
        keys = Gtk.EventControllerKey(); keys.connect('key-pressed', self._key); own_controller(self, keys)
        focus_keys(self, owner)
        drag = Gtk.GestureDrag(); drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._move); drag.connect('drag-end', self._end); own_controller(self, drag)
        clicks = Gtk.GestureClick(button=0); clicks.connect('pressed', self._clicked); own_controller(self, clicks)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', lambda _c, x, y: playhead_cursor(self, self._near_playhead(x) and not self._hit(x, y)))
        motion.connect('leave', lambda *_: playhead_cursor(self, False)); own_controller(self, motion)
        # Toolbar: isolate an axis, add or delete nodes.
        bar = Gtk.Box(spacing=4, margin_start=LEFT - 4, margin_top=2)
        self.axis_buttons = []
        for axis, name in enumerate('XY'):
            button = Gtk.ToggleButton(label=name, active=True, css_classes=['compact-button'],
                                      tooltip_text=f'Show the {name} (' + ('horizontal' if axis == 0 else 'vertical')
                                      + ') lane; hide the other to isolate it')
            button.connect('toggled', self._axis_toggled, axis); self.axis_buttons.append(button); bar.append(button)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.add_button = Gtk.Button(label='Add node', css_classes=['compact-button'], sensitive=False,
                                     tooltip_text='Pin the kept path at the playhead on the shown axes (N)')
        self.add_button.connect('clicked', lambda *_: self.add_at_playhead())
        self.delete_button = Gtk.Button(label='Delete node', css_classes=['compact-button'], sensitive=False,
                                        tooltip_text='Remove the selected node (Delete)')
        self.delete_button.connect('clicked', lambda *_: self.delete_selected())
        bar.append(self.add_button); bar.append(self.delete_button)
        self.panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.panel.append(bar); self.panel.append(self)

    # Data from the window.
    def set_data(self, points, first=0, zoom=1., count=None, *, correction_fraction=1.):
        self.points, self.first, self.zoom = tuple(points), first, zoom
        self.correction_fraction = correction_fraction
        self.count = count if count else (self.points[-1][0] + 1 if self.points else 1)
        self._sync_buttons(); self.queue_draw()

    def set_nodes(self, nodes):
        nodes = tuple(nodes)
        if nodes != self.nodes and self._drag is None:
            self.nodes = nodes
            if self.selected not in {(f, a) for f, a, _ in nodes}: self.selected = None
            self._sync_buttons(); self.queue_draw()

    def set_message(self, text):
        if text != self.message: self.message = text; self.queue_draw()

    def set_playhead(self, index):
        if index != self.playhead: self.playhead = index; self.queue_draw()

    def _sync_buttons(self):
        self.add_button.set_sensitive(bool(self.points))
        self.delete_button.set_sensitive(bool(self.points) and self.selected is not None)

    def _axis_toggled(self, _button, axis):
        if not any(b.get_active() for b in self.axis_buttons):   # keep one lane: hiding the last shows the other
            self.axis_buttons[1 - axis].set_active(True)
        if self.selected and not self.axis_buttons[self.selected[1]].get_active(): self.selected = None
        self._sync_buttons(); self.queue_draw()

    # Nodes: source frames in the model, trimmed indices for drawing and interpolation.
    def _trimmed(self, nodes=None):
        return tuple((f - self.first, a, d) for f, a, d in (self.nodes if nodes is None else nodes)
                     if 0 <= f - self.first < self.count)

    def _delta(self, axis, index, trimmed):
        return node_delta(trimmed, axis, index, self.count)

    def _commit(self, nodes):
        nodes = tuple(sorted(nodes, key=lambda n: (n[1], n[0])))
        self._sync_buttons(); self.queue_draw()
        if nodes == self.nodes: return
        self.nodes = nodes
        self.owner._change_cleanup({'stabilize_nodes': nodes})

    def _add(self, index, axes):
        trimmed, nodes = self._trimmed(), {(f, a): d for f, a, d in self.nodes}
        for axis in axes:   # the new node starts where the kept path already is, so nothing jumps
            nodes.setdefault((self.first + index, axis), round(self._delta(axis, index, trimmed), 3))
        self.selected = (self.first + index, axes[0])
        self._commit((f, a, d) for (f, a), d in nodes.items())

    def add_at_playhead(self):
        if self.points and self.playhead is not None:
            self._add(max(0, min(self.count - 1, self.playhead)), [a for a in (0, 1) if self.axis_buttons[a].get_active()])

    def delete_selected(self):
        if self.selected is None: return
        key, self.selected = self.selected, None
        self._commit(n for n in self.nodes if n[:2] != key)

    def _nudge(self, step):
        self._commit((f, a, round(d + step, 3) if (f, a) == self.selected else d) for f, a, d in self.nodes)

    # Geometry: indices are trimmed (In = 0, cut frames included, as in the motion file); x runs over kept frames,
    # so cut frames are skipped and each cut is one line, as on the timeline.
    def _x(self, index):
        timing = self.owner._preview_timing
        if timing is None:
            return LEFT + max(0, min(1, index / max(1, self.count - 1))) * max(1, self.get_width() - LEFT - RIGHT)
        return kept_x(timing, self.first + index, LEFT, self.get_width() - RIGHT, self.owner)

    def _index(self, x):
        timing = self.owner._preview_timing
        if timing is None:
            return round(max(0, min(1, (x - LEFT) / max(1, self.get_width() - LEFT - RIGHT))) * max(1, self.count - 1))
        return timing.kept_source(kept_at(timing, x, LEFT, self.get_width() - RIGHT, self.owner)) - self.first

    def _kept(self, point, axis, delta):
        """Only the applied portion of the requested correction can reduce the measured shake."""
        camera = point[1 + axis]
        requested = point[3 + axis] + delta
        return camera + self.correction_fraction * (requested - camera)

    def kept_path(self, points):
        """Share the node-adjusted, fill-limited path with the correction overview."""
        trimmed = self._trimmed()
        anchors = [axis_nodes(trimmed, axis, self.count) for axis in (0, 1)]
        return [[self._kept(p, a, node_delta(anchors[a], a, p[0], self.count)) for p in points] for a in (0, 1)]

    def _node_kept(self, axis, index, delta):
        """Interpolate the same limited curve for a node between graph samples."""
        points = self.points
        i = bisect_left(points, index, key=lambda p: p[0])
        if i == 0 or i == len(points):
            return self._kept(points[min(i, len(points) - 1)], axis, delta)
        a, b = points[i - 1], points[i]
        t = (index - a[0]) / max(1, b[0] - a[0])
        return (1-t)*self._kept(a, axis, delta) + t*self._kept(b, axis, delta)

    def _node_xy(self, frame, axis, delta):
        index = frame - self.first
        return self._x(index), self._lanes[axis](self._node_kept(axis, index, delta))

    def _hit(self, x, y):
        """(source_frame, axis) of the node under (x, y), if any."""
        if not self.points: return None
        for f, a, d in self.nodes:
            if (a in self._lanes and 0 <= f - self.first < self.count
                    and (self.owner._preview_timing is None or self.owner._preview_timing.kept_position(f) is not None)):
                nx, ny = self._node_xy(f, a, d)
                if abs(nx - x) <= NODE + 1 and abs(ny - y) <= NODE + 1: return f, a
        return None

    def _lane_at(self, y):
        return next((axis for axis, (low, high) in self._lane_bounds.items() if low <= y <= high), None)

    def _near_playhead(self, x):
        return self.playhead is not None and bool(self.points) and abs(x - self._x(self.playhead)) <= GRAB

    # Pointer and keys.
    def _begin(self, _gesture, x, y):
        self.grab_focus()
        if not self.points: return
        self.owner.play_button.set_active(False)
        hit = self._hit(x, y)
        if hit is not None:   # pick a node: select it, show its frame, and drag it up or down
            self.selected = hit; self._sync_buttons()
            self._drag = (hit, next(d for f, a, d in self.nodes if (f, a) == hit), self.nodes)
            self._scrub = (self._x(hit[0] - self.first), None); self._seek(self._scrub[0]); self._scrub = None
            self.queue_draw(); return
        if self.selected is not None: self.selected = None; self._sync_buttons(); self.queue_draw()
        start = self._x(self.playhead) if self._near_playhead(x) else x   # grabbing the line does not jump
        self._scrub = (start, None); self._seek(start)

    def _move(self, _gesture, dx, dy):
        if self._drag is not None:
            key, delta, original = self._drag
            value = round(delta - dy / max(1e-9, self._scale), 3)   # screen up = larger value
            self.nodes = tuple((f, a, value if (f, a) == key else d) for f, a, d in original)
            self.queue_draw()
        elif self._scrub:
            self._seek(self._scrub[0] + dx)

    def _end(self, gesture, dx, dy):
        self._move(gesture, dx, dy)
        if self._drag is not None:   # one undo step per drag
            original = self._drag[2]; self._drag = None
            nodes, self.nodes = self.nodes, original
            self._commit(nodes)
        self._scrub = None

    def _clicked(self, gesture, n_press, x, y):
        if not self.points: return
        button, hit = gesture.get_current_button(), self._hit(x, y)
        if button == Gdk.BUTTON_SECONDARY and hit is not None:
            self.selected = hit; self.delete_selected()
        elif button == Gdk.BUTTON_PRIMARY and n_press == 2 and hit is None:
            axis = self._lane_at(y)
            if axis is not None: self._add(self._index(x), [axis])

    def _key(self, _controller, keyval, _code, state):
        big = state & Gdk.ModifierType.SHIFT_MASK
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.selected is not None:
            self.delete_selected(); return True
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down) and self.selected is not None:
            self._nudge((10 if big else 1) * (1 if keyval == Gdk.KEY_Up else -1)); return True
        if keyval in (Gdk.KEY_n, Gdk.KEY_N):
            self.add_at_playhead(); return True
        return False

    def _seek(self, x):
        timing = self.owner._preview_timing
        index = self._index(x)
        if timing is None or index == self._scrub[1]: return   # same frame: no seek while scrubbing
        self._scrub = (self._scrub[0], index)
        kept = min(timing.trimmed_count - 1, timing.kept_before(self.first + index))
        self.owner.preview_slider.set_value(min(timing.moving_frames - 1, timing.source_tick(kept)))

    # Readouts.
    def _point(self):
        if self.playhead is None or not self.points: return None
        i = bisect_left(self.points, self.playhead, key=lambda p: p[0])
        return min(self.points[max(0, i - 1):i + 1], key=lambda p: abs(p[0] - self.playhead))

    def readout(self):
        if self.playhead is None: return ''
        point = self._point()
        text = f'Frame {self.first + self.playhead + 1}'
        if point is None: return text
        trimmed = self._trimmed()
        removed = [point[1 + a] - self._kept(point, a, self._delta(a, point[0], trimmed)) for a in (0, 1)]
        text += ' · removes ' + ' '.join(f'{"XY"[a]} {removed[a]:+.1f}' for a in (0, 1)
                                         if self.axis_buttons[a].get_active()) + ' px'
        if self.correction_fraction < 1:
            text += f' · {self.correction_fraction:.0%} applied'
        delta = next((d for f, a, d in self.nodes if (f, a) == self.selected), None)
        if delta is not None: text += f' · node {"XY"[self.selected[1]]} {delta:+.1f} px'
        return text + ('' if point[5] else ' · unsure')

    def zoom_text(self):
        if self.correction_fraction < 1:
            return f'Fill limit ×{self.zoom:.2f}'
        return 'Motion too large to fill' if not math.isfinite(self.zoom) else f'Needs zoom ×{self.zoom:.2f}'

    def _draw(self, _area, ctx, width, height):
        left, right, top, bottom = LEFT, width - RIGHT, TOP, height - 26
        axes = [a for a in (0, 1) if self.axis_buttons[a].get_active()]
        lane_height = (bottom - top) / len(axes)
        self._lanes = {}
        self._lane_bounds = {a: (top + k * lane_height, top + (k + 1) * lane_height) for k, a in enumerate(axes)}
        ctx.set_line_width(1); ctx.set_source_rgb(*LINE_STRONG)
        for k in range(len(axes) + 1):
            y = top + k * lane_height; ctx.move_to(left, y); ctx.line_to(right, y); ctx.stroke()
        ctx.set_font_size(11)
        if not self.points:
            ctx.set_source_rgb(*MUTED)
            ctx.move_to(max(16, (width - ctx.text_extents(self.message).x_advance) / 2), (top + bottom) / 2 + 4)
            ctx.show_text(self.message)
            return
        timing = self.owner._preview_timing
        points = self.points if timing is None else tuple(
            p for p in self.points if timing.kept_position(self.first + p[0]) is not None) or self.points
        kept = self.kept_path(points)
        xs = [self._x(p[0]) for p in points]
        # Unsure frames: Amber bands reaching halfway to the neighbouring samples, so runs tile without seams.
        edges = [left] + [(a + b) / 2 for a, b in zip(xs, xs[1:])] + [right]
        clip_plot(ctx, left, right, height)
        ctx.set_source_rgba(*AMBER, .28)
        for k, p in enumerate(points):
            if not p[5] and edges[k+1] > left and edges[k] < right:
                ctx.rectangle(edges[k], top, max(1., edges[k + 1] - edges[k]), bottom - top)
        ctx.fill()
        ctx.restore()
        # One pixel scale for the shown lanes, each centred on its own range, so X and Y compare honestly.
        ranges = {a: (min(min(p[1 + a] for p in points), min(kept[a])),
                      max(max(p[1 + a] for p in points), max(kept[a]))) for a in axes}
        span = max(2., *(high - low for low, high in ranges.values())) * 1.15
        self._scale = (lane_height - 6) / span
        for k, axis in enumerate(axes):
            lane_top, (low, high) = top + k * lane_height, ranges[axis]
            y_of = self._lanes[axis] = (lambda lt, c: lambda v: lt + 3 + (lane_height - 6) * (.5 - (v - c) / span))(
                lane_top, (low + high) / 2)
            ctx.set_source_rgb(*MUTED); ctx.move_to(8, lane_top + lane_height / 2 + 4); ctx.show_text('XY'[axis])
            # Removed shake: the area between the camera path and the kept path.
            clip_plot(ctx, left, right, height)
            for j, p in enumerate(points): (ctx.move_to if j == 0 else ctx.line_to)(xs[j], y_of(p[1 + axis]))
            for j in reversed(range(len(points))): ctx.line_to(xs[j], y_of(kept[axis][j]))
            ctx.close_path(); ctx.set_source_rgba(*CURVE, .16); ctx.fill()
            for values, colour, line in (([p[1 + axis] for p in points], MUTED, 1.), (kept[axis], CURVE, 1.75)):
                ctx.set_source_rgb(*colour); ctx.set_line_width(line)
                for j, v in enumerate(values): (ctx.move_to if j == 0 else ctx.line_to)(xs[j], y_of(v))
                ctx.stroke()
            ctx.restore()
            # Nodes: diamonds on the kept path; the selected one in Selection blue.
            for f, a, d in self.nodes:
                if a != axis or not 0 <= f - self.first < self.count: continue
                if timing and timing.kept_position(f) is None: continue
                x, y = self._node_xy(f, a, d)
                if not left <= x <= right: continue
                ctx.move_to(x, y - NODE); ctx.line_to(x + NODE, y); ctx.line_to(x, y + NODE); ctx.line_to(x - NODE, y)
                ctx.close_path(); ctx.set_source_rgb(*(SELECTION if (f, a) == self.selected else CURVE))
                ctx.fill_preserve(); ctx.set_source_rgb(*STAGE); ctx.set_line_width(1); ctx.stroke()
        if timing is not None: draw_cuts(ctx, timing, left, right, top, bottom, self.owner)
        ctx.set_font_size(11); ctx.set_source_rgb(*MUTED)
        if timing is not None:
            draw_labels(ctx, timing, self.owner, left, right, height-8)
        text = f'Lane height {span:.1f} px'
        ctx.move_to(left + (right - left) * .25 - ctx.text_extents(text).x_advance / 2, height - 8); ctx.show_text(text)
        # The zoom the result needs; Amber once it is large enough to cost visible detail.
        text = self.zoom_text()
        ctx.set_source_rgb(*(AMBER if self.correction_fraction < 1 or not math.isfinite(self.zoom) or self.zoom > 1.1 else MUTED))
        ctx.move_to(left + (right - left) * .75 - ctx.text_extents(text).x_advance / 2, height - 8); ctx.show_text(text)
        if self.playhead is None: return
        x = self._x(self.playhead)
        if not left <= x <= right: return
        draw_playhead(ctx, x, bottom)
        draw_readout(ctx, x, self.readout(), width)
