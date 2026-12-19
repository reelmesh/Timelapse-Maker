"""Exposure ramp Inspector body and graph: spreads shutter/ISO/aperture steps over a window (docs/CLEANUP_TOOLS.md).

``RampEditor(on_change, owner)``; ``sync(settings)``; the graph reads ``owner._preview_timing`` for its kept-frame axis. Patches: ``ramp_enabled``, ``ramp_window`` (odd 3–301).
The window computes the curve (ramp.py) and passes it in; the editor only draws it:

- ``set_points(points)``: ``(frame, settings_ev, ramped_ev)`` per source frame, ``frame`` zero-based source index,
  ascending; ``settings_ev`` is S_i and ``ramped_ev`` smooth(S)_i, so the correction is their difference.
  ``()`` clears the graph.
- ``set_playhead(frame | None)``: the source frame the viewer shows (cheap; call on every preview frame).
- ``set_status(text)``: e.g. "3 settings changes · 12 frames without metadata", or why there is no curve.

``editor.graph`` is a DrawingArea the window may move to the curve panel, as with Deflicker.
"""
from bisect import bisect_left
import math

from gi.repository import Gtk

from .cleanup_ui import CleanupEditor
from .palette import CURVE, LINE_STRONG, MUTED
from .retime_ui import draw_cuts, draw_playhead, draw_readout, kept_x


class RampEditor(CleanupEditor):
    ENABLE, LABEL = 'ramp_enabled', 'Apply exposure ramp'
    DEFAULTS = {'ramp_window': 31}

    def __init__(self, on_change, owner=None):
        self.owner = owner
        super().__init__(on_change, 'Reads shutter, ISO and aperture from each photo and spreads every settings '
                                    'change over the window, so exposure steps become a smooth ramp.')
        self.points, self.playhead = (), None
        self.window = self.window_spin('ramp_window', 'Exposure ramp window in frames')
        self.add_row('Ramp window · frames', self.window, self.window)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=['dim-label'])
        self.append(self.status)
        self.append(Gtk.Label(label='<span foreground="#a6aeb1">━ Camera settings EV</span>\n'
                                    '<span foreground="#84c8d1">━ Ramped exposure</span>', use_markup=True, xalign=0))
        self.graph = Gtk.DrawingArea(height_request=120, hexpand=True, vexpand=True)
        self.graph.update_property([Gtk.AccessibleProperty.LABEL], ['Exposure ramp graph'])
        self.graph.set_draw_func(self._draw)
        self.append(self.graph)
        self.finish()

    def _sync(self, s):
        self.window.set_value(s.ramp_window)
        self.graph.queue_draw()

    def set_points(self, points) -> None:
        self.points = tuple(points)
        self.graph.queue_draw()

    def set_playhead(self, frame) -> None:
        if frame != self.playhead:
            self.playhead = frame
            self.graph.queue_draw()

    def set_status(self, text: str) -> None:
        self.status.set_label(text)

    def _point(self):
        if self.playhead is None or not self.points: return None
        i = bisect_left(self.points, self.playhead, key=lambda p: p[0])
        return min(self.points[max(0, i - 1):i + 1], key=lambda p: abs(p[0] - self.playhead))

    def readout(self) -> str:
        point = self._point()
        if point is None: return '' if self.playhead is None else f'Frame {self.playhead + 1}'
        text = f'Frame {point[0] + 1} · {point[1]:.2f} EV'
        on = self.settings is not None and self.settings.ramp_enabled
        return text + (f' · {point[2] - point[1]:+.2f} EV' if on else '')

    def _draw(self, _area, ctx, width, height):
        left, right, top, bottom = 16, width - 16, 16, height - 30
        ctx.set_line_width(1); ctx.set_source_rgb(*LINE_STRONG)
        for i in range(4):
            y = top + (bottom - top) * i / 3; ctx.move_to(left, y); ctx.line_to(right, y); ctx.stroke()
        points = self.points
        if not points:
            ctx.set_source_rgb(*MUTED); ctx.set_font_size(12)
            text = 'No exposure data yet' if self.settings is not None else 'Choose a sequence'
            ctx.move_to(max(16, (width - ctx.text_extents(text).x_advance) / 2), (top + bottom) / 2); ctx.show_text(text)
            return
        # Frame 0 is In, as in the Deflicker graph; x runs over kept frames, so each cut is one line.
        timing = None if self.owner is None or self.settings is None else self.owner._preview_timing
        if timing is None:
            first, last = points[0][0], max(points[0][0] + 1, points[-1][0])
            x_of = lambda frame: left + (max(first, min(last, frame)) - first) / (last - first) * (right - left)
            label_of = lambda fraction: first + 1 + round((last - first) * fraction)
        else:
            start = self.settings.trim_start
            x_of = lambda frame: kept_x(timing, start + frame, left, right)
            label_of = lambda fraction: timing.kept_source(round((timing.trimmed_count - 1) * fraction)) + 1
            points = tuple(p for p in points if timing.kept_position(start + p[0]) is not None) or points
        on = self.settings is not None and self.settings.ramp_enabled
        columns = ((1, MUTED, True), (2, CURVE, False)) if on else ((1, MUTED, True),)
        low = min(p[c] for p in points for c, *_ in columns); high = max(p[c] for p in points for c, *_ in columns)
        pad = max(.05, (high - low) * .1); low -= pad; high += pad
        y_of = lambda ev: bottom - (ev - low) / (high - low) * (bottom - top)
        for column, colour, steps in columns:
            ctx.set_source_rgb(*colour); ctx.set_line_width(1.5)
            previous = None
            for j, p in enumerate(points):
                x, y = x_of(p[0]), y_of(p[column])
                if j == 0: ctx.move_to(x, y)
                elif steps: ctx.line_to(x, previous); ctx.line_to(x, y)  # camera settings change in steps
                else: ctx.line_to(x, y)
                previous = y
            ctx.stroke()
        if timing is not None: draw_cuts(ctx, timing, left, right, top, bottom)
        ctx.set_source_rgb(*MUTED); ctx.set_font_size(11)
        for fraction in (0, .5, 1):
            label = f'{label_of(fraction):03}'
            ctx.move_to(left + (right - left) * fraction - (len(label) * 6 if fraction == 1 else 0), height - 8)
            ctx.show_text(label)
        if self.playhead is None: return
        x = x_of(self.playhead)
        draw_playhead(ctx, x, bottom)
        point = self._point()
        if point is not None:
            for column, colour, _steps in columns:
                ctx.set_source_rgb(*colour); ctx.arc(x_of(point[0]), y_of(point[column]), 3.5, 0, math.tau); ctx.fill()
        draw_readout(ctx, x, self.readout(), width)
