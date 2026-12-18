"""Stabilize sub-timeline for the curve panel: the analysed camera path per axis, like Resolve's stabilizer graph.

``StabilizeGraph(owner)`` (owner: the window, for its preview slider, timing and Play button):

- ``set_data(points, first, zoom)``: ``points`` from ``stabilize.graph_points`` (trimmed index In = 0), ``first`` the
  source index of In (trim start), ``zoom`` the fill zoom the result needs (math.inf: motion too large).
- ``set_message(text)``: shown instead of curves (``set_data(())`` first), e.g. while analysing.
- ``set_playhead(index | None)``: trimmed index shown in the viewer; cheap, call on every preview frame.

Two lanes, X over Y, on one pixel scale: the camera path in muted grey, what is kept in Curve Cyan, the shake removed
shaded between them, unsure frames as Amber bands, the Coral playhead. Click or drag seeks; arrows step.
"""
from bisect import bisect_left
import math

from gi.repository import Gtk

from .palette import AMBER, CURVE, LINE_STRONG, MUTED
from .retime_ui import GRAB, draw_playhead, draw_readout, focus_keys, kept_before, playhead_cursor

LEFT, RIGHT, TOP = 28, 16, 18


class StabilizeGraph(Gtk.DrawingArea):
    def __init__(self, owner):
        super().__init__(height_request=120, hexpand=True, vexpand=True)
        self.owner, self.points, self.first, self.zoom = owner, (), 0, 1.
        self.playhead, self.message, self._scrub = None, 'Turn on Apply stabilize to analyse the camera motion', None
        self.update_property([Gtk.AccessibleProperty.LABEL], ['Stabilize camera motion graph'])
        self.set_draw_func(self._draw)
        focus_keys(self, owner)
        drag = Gtk.GestureDrag(); drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._move); drag.connect('drag-end', self._move); self.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', lambda _c, x, _y: playhead_cursor(self, self._near_playhead(x)))
        motion.connect('leave', lambda *_: playhead_cursor(self, False)); self.add_controller(motion)

    def set_data(self, points, first=0, zoom=1.):
        self.points, self.first, self.zoom = tuple(points), first, zoom
        self.queue_draw()

    def set_message(self, text):
        if text != self.message: self.message = text; self.queue_draw()

    def set_playhead(self, index):
        if index != self.playhead: self.playhead = index; self.queue_draw()

    # Frames span the analysed In..Out range (cut frames keep their place, as in the motion file).
    def _span(self):
        return max(1, self.points[-1][0]) if self.points else 1

    def _x(self, index):
        return LEFT + max(0, min(1, index / self._span())) * max(1, self.get_width() - LEFT - RIGHT)

    def _index(self, x):
        return round(max(0, min(1, (x - LEFT) / max(1, self.get_width() - LEFT - RIGHT))) * self._span())

    def _near_playhead(self, x):
        return self.playhead is not None and bool(self.points) and abs(x - self._x(self.playhead)) <= GRAB

    def _begin(self, _gesture, x, _y):
        self.grab_focus()
        if not self.points: return
        self.owner.play_button.set_active(False)
        start = self._x(self.playhead) if self._near_playhead(x) else x   # grabbing the line does not jump
        self._scrub = (start, None); self._seek(start)

    def _move(self, _gesture, dx, _dy):
        if self._scrub: self._seek(self._scrub[0] + dx)

    def _seek(self, x):
        timing = self.owner._preview_timing
        index = self._index(x)
        if timing is None or index == self._scrub[1]: return   # same frame: no seek while scrubbing
        self._scrub = (self._scrub[0], index)
        kept = min(timing.trimmed_count - 1, kept_before(timing, self.first + index))
        self.owner.preview_slider.set_value(min(timing.moving_frames - 1, timing.source_tick(kept)))

    def _point(self):
        if self.playhead is None or not self.points: return None
        i = bisect_left(self.points, self.playhead, key=lambda p: p[0])
        return min(self.points[max(0, i - 1):i + 1], key=lambda p: abs(p[0] - self.playhead))

    def readout(self):
        if self.playhead is None: return ''
        point = self._point()
        text = f'Frame {self.first + self.playhead + 1}'
        if point is None: return text
        return text + f' · removes X {point[1] - point[3]:+.1f} Y {point[2] - point[4]:+.1f} px' + \
            ('' if point[5] else ' · unsure')

    def zoom_text(self):
        return 'Motion too large to fill' if not math.isfinite(self.zoom) else f'Needs zoom ×{self.zoom:.2f}'

    def _draw(self, _area, ctx, width, height):
        left, right, top, bottom = LEFT, width - RIGHT, TOP, height - 26
        middle = (top + bottom) / 2
        ctx.set_line_width(1); ctx.set_source_rgb(*LINE_STRONG)
        for y in (top, middle, bottom): ctx.move_to(left, y); ctx.line_to(right, y); ctx.stroke()
        ctx.set_font_size(11)
        if not self.points:
            ctx.set_source_rgb(*MUTED)
            ctx.move_to(max(16, (width - ctx.text_extents(self.message).x_advance) / 2), middle + 4)
            ctx.show_text(self.message)
            return
        points = self.points
        # Unsure frames: Amber bands reaching halfway to the neighbouring samples, so runs tile without seams.
        xs = [self._x(p[0]) for p in points]
        edges = [left] + [(a + b) / 2 for a, b in zip(xs, xs[1:])] + [right]
        ctx.set_source_rgba(*AMBER, .28)
        for k, p in enumerate(points):
            if not p[5]: ctx.rectangle(edges[k], top, max(1., edges[k + 1] - edges[k]), bottom - top)
        ctx.fill()
        # One pixel scale for both lanes, each centred on its own range, so X and Y compare honestly.
        ranges = [(min(min(p[a], p[a + 2]) for p in points), max(max(p[a], p[a + 2]) for p in points)) for a in (1, 2)]
        span = max(2., *(high - low for low, high in ranges)) * 1.15
        for lane, (axis, (low, high)) in enumerate(zip((1, 2), ranges)):
            lane_top = top if lane == 0 else middle
            centre, height_px = (low + high) / 2, middle - top - 6
            y_of = lambda v: lane_top + 3 + height_px * (.5 - (v - centre) / span)
            ctx.set_source_rgb(*MUTED); ctx.move_to(8, lane_top + (middle - top) / 2 + 4); ctx.show_text('XY'[lane])
            # Removed shake: the area between the camera path and the kept path.
            for j, p in enumerate(points): (ctx.move_to if j == 0 else ctx.line_to)(self._x(p[0]), y_of(p[axis]))
            for p in reversed(points): ctx.line_to(self._x(p[0]), y_of(p[axis + 2]))
            ctx.close_path(); ctx.set_source_rgba(*CURVE, .16); ctx.fill()
            for column, colour, line in ((axis, MUTED, 1.), (axis + 2, CURVE, 1.75)):
                ctx.set_source_rgb(*colour); ctx.set_line_width(line)
                for j, p in enumerate(points): (ctx.move_to if j == 0 else ctx.line_to)(self._x(p[0]), y_of(p[column]))
                ctx.stroke()
        ctx.set_font_size(11); ctx.set_source_rgb(*MUTED)
        last = points[-1][0]
        for fraction in (0, .5, 1):
            label = f'{self.first + 1 + round(last * fraction):03}'
            advance = ctx.text_extents(label).x_advance
            ctx.move_to(left + (right - left) * fraction - advance * fraction, height - 8); ctx.show_text(label)
        text = f'Lane height {span:.1f} px'
        ctx.move_to(left + (right - left) * .25 - ctx.text_extents(text).x_advance / 2, height - 8); ctx.show_text(text)
        # The zoom the result needs; Amber once it is large enough to cost visible detail.
        text = self.zoom_text()
        ctx.set_source_rgb(*(AMBER if not math.isfinite(self.zoom) or self.zoom > 1.1 else MUTED))
        ctx.move_to(left + (right - left) * .75 - ctx.text_extents(text).x_advance / 2, height - 8); ctx.show_text(text)
        if self.playhead is None: return
        x = self._x(self.playhead)
        draw_playhead(ctx, x, bottom)
        draw_readout(ctx, x, self.readout(), width)
