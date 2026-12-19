"""Colour drift Inspector body and graph: evens out frame-to-frame white-balance drift (docs/CLEANUP_TOOLS.md).

``ColorDriftEditor(on_change, owner)``; ``sync(settings)``; the graph reads ``owner._preview_timing`` for its kept-frame
axis and seeks ``owner.preview_slider``. Patches: ``color_drift_enabled``, ``color_drift_strength`` (0–1),
``color_drift_window`` (odd 3–301), ``color_drift_nodes``. See cleanup_ui for the contract.
The window passes in the analysed balance (``ExposureSession.color_graph``); the editor draws it and edits the nodes:

- ``set_points(points)``: ``deflicker.read_color_graph`` rows ``(frame, measured, corrected, confidence, before,
  after)``, ``frame`` zero-based from In, ascending; balance is red minus blue in stops, ``corrected`` the trend Colour
  drift corrects toward (at the chosen strength) without nodes, ``before``/``after`` the frame's (R, G, B) in stops as
  measured and as exported. ``()`` clears the graph.

The graph draws each frame's colour cast in a Before and an After strip, a warm-above/cool-below backdrop, the gap
between each frame and the trend shaded warm or cool, the measured balance coloured the same way, and the editable
trend in Ink.
- ``set_playhead(frame | None)``: the frame the viewer shows, zero-based from In (cheap; call on every preview frame).
- ``set_status(text)``: e.g. why there is no graph yet.

Nodes (``color_drift_nodes``, ``(source frame, delta)``, delta in stops of red/blue balance, + warmer) offset the
corrected balance, linear between nodes and fading to zero at In and Out, as Exposure ramp nodes do. While Colour
drift is applied: double-click or Add node (N at the playhead) adds a node on the trend, drag it up or down (Up/Down
0.05, Shift 0.25), right-click, Delete or Delete node removes it; each edit is one undo step. Click or drag elsewhere
seeks; arrows step frames.

``editor.graph_panel`` (Add/Delete node toolbar over ``editor.graph``) is a direct child the window may move to the
curve panel.
"""
from bisect import bisect_left
import math

import cairo

from gi.repository import Gdk, Gtk

from .cleanup_ui import CleanupEditor
from .deflicker import ev_anchors
from .engine import MAX_COLOR_NODE_DELTA
from .palette import INK, LINE, LINE_STRONG, MUTED, SELECTION, STAGE, _rgb
from .retime_ui import GRAB, draw_cuts, draw_playhead, draw_readout, focus_keys, kept_at, kept_x, playhead_cursor
from .stabilize import node_delta

LEFT, RIGHT, TOP, NODE, STRIP = 16, 16, 16, 5, 10
WARM, COOL = _rgb('#f0a35e'), _rgb('#6aa6f0')   # warmer (more red) and cooler (more blue) than the trend


class ColorDriftEditor(CleanupEditor):
    ENABLE, LABEL = 'color_drift_enabled', 'Apply colour drift correction'
    DEFAULTS = {'color_drift_strength': 1., 'color_drift_window': 25, 'color_drift_nodes': ()}

    def __init__(self, on_change, owner=None):
        self.owner = owner
        super().__init__(on_change, 'Corrects the red/blue balance toward its smooth trend; brightness is left to '
                                    'Deflicker.')
        self.points, self.playhead = (), None
        self.selected = self._drag = self._scrub = self._draft = None
        self._scale, self._y, self._range = 1., lambda v: 0., None   # px per stop, stops → y and range of the last draw
        row, self.strength, self.percent = self.percent_scale('color_drift_strength', 'Colour drift strength percent')
        self.add_row('Strength', row, self.strength)
        self.window = self.window_spin('color_drift_window', 'Colour drift analysis window in frames')
        self.add_row('Analysis window · frames', self.window, self.window)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=['dim-label'])
        self.append(self.status)
        self.append(Gtk.Label(label='<span foreground="#f0a35e">━ Warmer</span> / <span foreground="#6aa6f0">━ cooler'
                                    '</span> than the trend: measured red/blue balance\n'
                                    '<span foreground="#e9ecea">━ Corrected trend</span> · strips: each frame\'s colour '
                                    'before and after', use_markup=True, xalign=0, wrap=True, max_width_chars=34))
        self.graph = Gtk.DrawingArea(height_request=120, hexpand=True, vexpand=True)
        self.graph.update_property([Gtk.AccessibleProperty.LABEL], ['Colour drift graph'])
        self.graph.set_draw_func(self._draw)
        if owner is not None:
            keys = Gtk.EventControllerKey(); keys.connect('key-pressed', self._key); self.graph.add_controller(keys)
            focus_keys(self.graph, owner)
            drag = Gtk.GestureDrag(); drag.connect('drag-begin', self._begin)
            drag.connect('drag-update', self._move); drag.connect('drag-end', self._end); self.graph.add_controller(drag)
            clicks = Gtk.GestureClick(button=0); clicks.connect('pressed', self._clicked); self.graph.add_controller(clicks)
            motion = Gtk.EventControllerMotion()
            motion.connect('motion', lambda _c, x, y: playhead_cursor(self.graph, self._near_playhead(x) and self._hit(x, y) is None))
            motion.connect('leave', lambda *_: playhead_cursor(self.graph, False)); self.graph.add_controller(motion)
        # Toolbar over the graph, as in Stabilize.
        bar = Gtk.Box(spacing=4, margin_start=LEFT - 4, margin_top=2)
        self.add_button = Gtk.Button(label='Add node', css_classes=['compact-button'], sensitive=False,
                                     tooltip_text='Pin the corrected balance at the playhead (N)')
        self.add_button.connect('clicked', lambda *_: self.add_at_playhead())
        self.delete_button = Gtk.Button(label='Delete node', css_classes=['compact-button'], sensitive=False,
                                        tooltip_text='Remove the selected node (Delete)')
        self.delete_button.connect('clicked', lambda *_: self.delete_selected())
        bar.append(self.add_button); bar.append(self.delete_button)
        self.graph_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.graph_panel.append(bar); self.graph_panel.append(self.graph)
        self.append(self.graph_panel)
        self.finish()

    def _sync(self, s):
        self.strength.set_value(s.color_drift_strength * 100)
        self.window.set_value(s.color_drift_window)
        if self.selected is not None and self.selected not in {f for f, _ in s.color_drift_nodes}: self.selected = None
        self._sync_buttons(); self.graph.queue_draw()

    def set_points(self, points) -> None:
        self.points = tuple(points)
        self._sync_buttons(); self.graph.queue_draw()

    def set_playhead(self, frame) -> None:
        if frame != self.playhead:
            self.playhead = frame; self.graph.queue_draw()

    def set_status(self, text: str) -> None:
        self.status.set_label(text)

    def _sync_buttons(self):
        editable = self._editable()
        self.add_button.set_sensitive(editable)
        self.delete_button.set_sensitive(editable and self.selected is not None)

    # Model: nodes at source frames; rows count from In (cut rows included), as the curve file does.
    def _timing(self):
        return None if self.owner is None or self.settings is None else self.owner._preview_timing

    def _start(self):
        return self.settings.trim_start if self.settings is not None else 0

    def _count(self):
        return self.points[-1][0] + 1 if self.points else 1

    def _nodes(self):
        if self._draft is not None: return self._draft
        return self.settings.color_drift_nodes if self.settings is not None else ()

    def _editable(self):
        return bool(self.points) and self._timing() is not None and self.settings.color_drift_enabled

    def _anchors(self, nodes=None):
        return ev_anchors(self._nodes() if nodes is None else nodes, self._start(), self._count())

    def _auto(self, row):
        """The corrected balance without nodes at a row, interpolated between graph samples."""
        points = self.points
        i = bisect_left(points, row, key=lambda p: p[0])
        if i == 0 or i == len(points): return points[min(i, len(points) - 1)][2]
        a, b = points[i - 1], points[i]
        return a[2] + (row - a[0]) / max(1, b[0] - a[0]) * (b[2] - a[2])

    def _commit(self, nodes):
        nodes = tuple(sorted(nodes))
        self._sync_buttons(); self.graph.queue_draw()
        if nodes != self.settings.color_drift_nodes: self.emit_patch(color_drift_nodes=nodes)

    def _add(self, row):
        row = max(0, min(self._count() - 1, row))
        frame, nodes = self._start() + row, dict(self._nodes())
        nodes.setdefault(frame, round(node_delta(self._anchors(), 0, row, self._count()), 3))   # nothing jumps
        self.selected = frame
        self._commit(nodes.items())

    def add_at_playhead(self):
        if self._editable() and self.playhead is not None: self._add(self.playhead)

    def delete_selected(self):
        if self.selected is None: return
        frame, self.selected = self.selected, None
        self._commit(n for n in self._nodes() if n[0] != frame)

    def _nudge(self, step):
        self._commit((f, _clamp(round(d + step, 3)) if f == self.selected else d) for f, d in self._nodes())

    # Geometry: x runs over kept frames, so cut frames are skipped and each cut is one line, as on the timeline.
    def _x(self, row):
        timing, width = self._timing(), self.graph.get_width()
        if timing is None:
            last = max(1, self._count() - 1)
            return LEFT + max(0, min(1, row / last)) * (width - LEFT - RIGHT)
        return kept_x(timing, self._start() + row, LEFT, width - RIGHT)

    def _row(self, x):
        timing = self._timing()
        return timing.kept_source(kept_at(timing, x, LEFT, self.graph.get_width() - RIGHT)) - self._start()

    def _node_xy(self, frame, delta):
        row = frame - self._start()
        return self._x(row), self._y(self._auto(row) + delta)

    def _hit(self, x, y):
        """Source frame of the node under (x, y), if any."""
        if not self._editable(): return None
        for f, d in self._nodes():
            if 0 <= f - self._start() < self._count():
                nx, ny = self._node_xy(f, d)
                if abs(nx - x) <= NODE + 1 and abs(ny - y) <= NODE + 1: return f
        return None

    def _near_playhead(self, x):
        return self.playhead is not None and self._timing() is not None and abs(x - self._x(self.playhead)) <= GRAB

    # Pointer and keys.
    def _begin(self, _gesture, x, y):
        self.graph.grab_focus()
        if self._timing() is None: return   # scrubbing needs only the clip's timing, not the analysis
        self.owner.play_button.set_active(False)
        hit = self._hit(x, y)
        if hit is not None:   # pick a node: select it, show its frame, and drag it up or down
            self.selected = hit
            self._drag = (hit, dict(self._nodes())[hit], self._nodes())
            self._scrub = (self._x(hit - self._start()), None); self._seek(self._scrub[0]); self._scrub = None
            self._sync_buttons(); self.graph.queue_draw(); return
        if self.selected is not None: self.selected = None; self._sync_buttons(); self.graph.queue_draw()
        start = self._x(self.playhead) if self._near_playhead(x) else x   # grabbing the line does not jump
        self._scrub = (start, None); self._seek(start)

    def _move(self, _gesture, dx, dy):
        if self._drag is not None:
            frame, delta, original = self._drag
            value = _clamp(round(delta - dy / max(1e-9, self._scale), 3))   # screen up = warmer
            self._draft = tuple((f, value if f == frame else d) for f, d in original)
            self.graph.queue_draw()
        elif self._scrub:
            self._seek(self._scrub[0] + dx)

    def _end(self, gesture, dx, dy):
        self._move(gesture, dx, dy)
        if self._drag is not None:   # one undo step per drag
            self._drag = None
            nodes, self._draft = self._draft, None
            if nodes is not None: self._commit(nodes)
        self._scrub = None

    def _clicked(self, gesture, n_press, x, y):
        if not self._editable(): return
        button, hit = gesture.get_current_button(), self._hit(x, y)
        if button == Gdk.BUTTON_SECONDARY and hit is not None:
            self.selected = hit; self.delete_selected()
        elif button == Gdk.BUTTON_PRIMARY and n_press == 2 and hit is None:
            self._add(self._row(x))

    def _key(self, _controller, keyval, _code, state):
        if not self._editable(): return False
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.selected is not None:
            self.delete_selected(); return True
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down) and self.selected is not None:
            step = .25 if state & Gdk.ModifierType.SHIFT_MASK else .05
            self._nudge(step if keyval == Gdk.KEY_Up else -step); return True
        if keyval in (Gdk.KEY_n, Gdk.KEY_N):
            self.add_at_playhead(); return True
        return False

    def _seek(self, x):
        timing = self._timing()
        kept = kept_at(timing, x, LEFT, self.graph.get_width() - RIGHT)
        if kept == self._scrub[1]: return   # same frame: no seek while scrubbing
        self._scrub = (self._scrub[0], kept)
        self.owner.preview_slider.set_value(min(timing.moving_frames - 1, timing.source_tick(kept)))

    # Readouts and drawing.
    def _point(self):
        if self.playhead is None or not self.points: return None
        i = bisect_left(self.points, self.playhead, key=lambda p: p[0])
        return min(self.points[max(0, i - 1):i + 1], key=lambda p: abs(p[0] - self.playhead))

    def readout(self) -> str:
        if self.playhead is None: return ''
        text = f'Frame {self._start() + self.playhead + 1}'
        point = self._point()
        if point is None: return text
        text += f' · balance {point[1]:+.2f}'
        if self.settings is None or not self.settings.color_drift_enabled: return text
        correction = self._auto(self.playhead) + node_delta(self._anchors(), 0, self.playhead, self._count()) - point[1]
        text += f' · {correction:+.2f}'
        delta = dict(self._nodes()).get(self.selected)
        return text + (f' · node {delta:+.2f}' if delta is not None else '')

    def _draw(self, _area, ctx, width, height):
        self._sync_buttons()   # the clip's timing can arrive after the points; every redraw follows it
        left, right = LEFT, width - RIGHT
        strips, bottom = TOP, height - 30          # Before/After colour strips, then the balance plot
        top = strips + 2 * (STRIP + 2) + 4
        points = self.points
        if not points:
            ctx.set_line_width(1); ctx.set_source_rgb(*LINE_STRONG)
            for i in range(4):
                y = top + (bottom - top) * i / 3; ctx.move_to(left, y); ctx.line_to(right, y); ctx.stroke()
            ctx.set_source_rgb(*MUTED); ctx.set_font_size(12)
            text = ('Choose a sequence' if self.settings is None else 'No colour analysis yet'
                    if self.settings.color_drift_enabled else 'Turn on Apply colour drift correction to analyse the colour')
            ctx.move_to(max(16, (width - ctx.text_extents(text).x_advance) / 2), (top + bottom) / 2); ctx.show_text(text)
            if self._timing() is not None:   # the timeline still scrubs while the analysis runs
                draw_cuts(ctx, self._timing(), left, right, strips, bottom)
                if self.playhead is not None: draw_playhead(ctx, self._x(self.playhead), bottom)
            return
        # Warm above, cool below: red − blue rises as the light warms.
        backdrop = cairo.LinearGradient(0, top, 0, bottom)
        backdrop.add_color_stop_rgba(0, *WARM, .16); backdrop.add_color_stop_rgba(.5, *WARM, 0)
        backdrop.add_color_stop_rgba(.5, *COOL, 0); backdrop.add_color_stop_rgba(1, *COOL, .16)
        ctx.set_source(backdrop); ctx.rectangle(left, top, right - left, bottom - top); ctx.fill()
        ctx.set_line_width(1); ctx.set_source_rgb(*LINE_STRONG)
        for i in range(4):
            y = top + (bottom - top) * i / 3; ctx.move_to(left, y); ctx.line_to(right, y); ctx.stroke()
        timing, start, count = self._timing(), self._start(), self._count()
        if timing is not None:
            points = tuple(p for p in points if timing.kept_position(start + p[0]) is not None) or points
            label_of = lambda fraction: timing.kept_source(round((timing.trimmed_count - 1) * fraction)) + 1
        else:
            label_of = lambda fraction: start + 1 + round((count - 1) * fraction)
        on = self.settings is not None and self.settings.color_drift_enabled
        anchors = self._anchors()
        measured = [p[1] for p in points]
        trend = [p[2] + node_delta(anchors, 0, p[0], count) for p in points] if on else None
        nodes = [(f, d) for f, d in self._nodes() if 0 <= f - start < count] if on else []
        values = measured + (trend or []) + [self._auto(f - start) + d for f, d in nodes]
        if self._drag is not None and self._range is not None:
            low, high = self._range   # a dragged node stays under the pointer: no rescale until the drag ends
        else:
            low, high = min(values), max(values)
            middle, half = (low + high) / 2, max(.1, (high - low) * .55)   # at least 0.2 stop tall, so drags stay usable
            low, high = self._range = middle - half, middle + half
        self._scale = (bottom - top) / (high - low)
        self._y = y_of = lambda v: bottom - (v - low) * self._scale
        xs = [self._x(p[0]) for p in points]
        self._draw_strips(ctx, points, xs, left, right, strips, on)
        # Drift: the gap to the trend, shaded warm where a frame is warmer than it and cool where cooler.
        reference = trend or [sum(measured) / len(measured)] * len(measured)
        spread = max(.02, max(abs(m - r) for m, r in zip(measured, reference)))
        for j in range(len(points) - 1):
            drift = (measured[j] + measured[j + 1] - reference[j] - reference[j + 1]) / 2
            ctx.move_to(xs[j], y_of(measured[j])); ctx.line_to(xs[j + 1], y_of(measured[j + 1]))
            ctx.line_to(xs[j + 1], y_of(reference[j + 1])); ctx.line_to(xs[j], y_of(reference[j])); ctx.close_path()
            ctx.set_source_rgba(*(WARM if drift > 0 else COOL), .12 + .3 * min(1, abs(drift) / spread)); ctx.fill()
        ctx.set_line_width(1.5); ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        for j in range(len(points) - 1):   # the measured balance, coloured by how far it drifts and which way
            drift = (measured[j] + measured[j + 1] - reference[j] - reference[j + 1]) / 2
            ctx.set_source_rgb(*_mix(MUTED, WARM if drift > 0 else COOL, min(1, abs(drift) / spread)))
            ctx.move_to(xs[j], y_of(measured[j])); ctx.line_to(xs[j + 1], y_of(measured[j + 1])); ctx.stroke()
        if trend:
            ctx.set_source_rgb(*INK); ctx.set_line_width(2)
            for j, (x, v) in enumerate(zip(xs, trend)): (ctx.move_to if j == 0 else ctx.line_to)(x, y_of(v))
            ctx.stroke()
        if timing is not None: draw_cuts(ctx, timing, left, right, strips, bottom)
        ctx.set_source_rgb(*MUTED); ctx.set_font_size(11)
        for fraction in (0, .5, 1):
            label = f'{label_of(fraction):03}'
            ctx.move_to(left + (right - left) * fraction - (len(label) * 6 if fraction == 1 else 0), height - 8)
            ctx.show_text(label)
        ctx.set_font_size(10)
        for text, y in (('warmer', top + 11), ('cooler', bottom - 4)):
            ctx.set_source_rgb(*(WARM if text == 'warmer' else COOL))
            ctx.move_to(right - ctx.text_extents(text).x_advance - 4, y); ctx.show_text(text)
        if self.playhead is not None:
            x = self._x(self.playhead)
            draw_playhead(ctx, x, bottom)
            point = self._point()
            if point is not None:
                dots = [(point[1], MUTED)]
                if on: dots.append((self._auto(point[0]) + node_delta(anchors, 0, point[0], count), INK))
                for value, colour in dots:
                    ctx.set_source_rgb(*colour); ctx.arc(self._x(point[0]), y_of(value), 3.5, 0, math.tau); ctx.fill()
            draw_readout(ctx, x, self.readout(), width)
        for f, d in nodes:   # diamonds on the trend, over the playhead dots; the selected one in Selection blue
            x, y = self._node_xy(f, d)
            ctx.move_to(x, y - NODE); ctx.line_to(x + NODE, y); ctx.line_to(x, y + NODE); ctx.line_to(x - NODE, y)
            ctx.close_path(); ctx.set_source_rgb(*(SELECTION if f == self.selected else INK))
            ctx.fill_preserve(); ctx.set_source_rgb(*STAGE); ctx.set_line_width(1); ctx.stroke()

    def _draw_strips(self, ctx, points, xs, left, right, top, on):
        """Each frame's colour cast before and after correction, exaggerated alike so drift is visible and the
        After strip reads as even when the correction works."""
        def casts(rows):
            out = []
            for r, g, b in rows:
                level = (r + g + b) / 3
                out.append((r - level, g - level, b - level))
            mean = [sum(c[i] for c in out) / len(out) for i in range(3)]
            return [tuple(c[i] - mean[i] for i in range(3)) for c in out]
        before = casts(p[4] for p in points)
        after = casts(p[5] for p in points) if on else None
        gain = 1.6 / max(.1, max(abs(v) for c in before for v in c))   # the largest cast shows strongly
        edges = [left] + [(a + b) / 2 for a, b in zip(xs, xs[1:])] + [right]
        ctx.set_font_size(9)
        for row, (label, cast) in enumerate((('Before', before), ('After', after))):
            y = top + row * (STRIP + 2)
            if cast is None:
                ctx.set_source_rgb(*LINE); ctx.rectangle(left, y, right - left, STRIP); ctx.fill()
            for j, c in enumerate(cast or ()):
                ctx.set_source_rgb(*(max(0, min(1, .42 * 2 ** (gain * v))) for v in c))
                ctx.rectangle(edges[j], y, edges[j + 1] - edges[j] + .5, STRIP); ctx.fill()
            ctx.set_source_rgba(*STAGE, .7); ctx.rectangle(left, y, ctx.text_extents(label).x_advance + 6, STRIP); ctx.fill()
            ctx.set_source_rgb(*INK); ctx.move_to(left + 3, y + STRIP - 2); ctx.show_text(label)


def _mix(a, b, t):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def _clamp(delta):
    return max(-MAX_COLOR_NODE_DELTA, min(MAX_COLOR_NODE_DELTA, delta))
