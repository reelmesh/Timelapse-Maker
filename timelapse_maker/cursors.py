"""Custom edit-tool mouse cursors (blade, roll, ripple, slip, slide, trim, select, crop, level), drawn with cairo."""
import math
import sys

import cairo
import gi

gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, GLib

SIZE = 32
_WHITE = (1, 1, 1)
_DARK = (0.063, 0.067, 0.071)
_LINE = 2.0      # white stroke width
_OUTLINE = 1.5   # dark border around every white mark

# Standard arrow pointer, tip at (0, 0).
_ARROW = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]


def _move(points, dx, dy, scale=1.0):
    return [(x * scale + dx, y * scale + dy) for x, y in points]


def _close(x, top, bottom):
    """A closing bracket ']' whose spine is at x."""
    return [(x - 4, top), (x, top), (x, bottom), (x - 4, bottom)]


def _open(x, top, bottom):
    """An opening bracket '[' whose spine is at x."""
    return [(x + 4, top), (x, top), (x, bottom), (x + 4, bottom)]


def _head(x, y, direction, size=4):
    """Filled arrowhead with its tip at (x, y) pointing left (-1) or right (+1)."""
    return [(x, y), (x - direction * size, y - size), (x - direction * size, y + size)]


def _crosshair(cx=16, cy=16, outer=12, gap=3):
    return [[(cx, cy - outer), (cx, cy - gap)], [(cx, cy + gap), (cx, cy + outer)],
            [(cx - outer, cy), (cx - gap, cy)], [(cx + gap, cy), (cx + outer, cy)]]


def _ripple_out():
    # ']' at x=20; two-way arrow on its left.
    return ([_close(20, 7, 25), [(6, 16), (13, 16)]],
            [_head(3, 16, -1), _head(16, 16, 1)])


_DX, _DY = 12 * math.cos(math.radians(20)), 12 * math.sin(math.radians(20))  # level's tilted edge

_DESIGNS = {
    # name: (lines, filled polygons, hotspot, fallback css name)
    'blade': ([[(16, 26), (16, 31)]],
              [[(13, 1), (19, 1), (19, 9), (13, 9)],              # handle
               [(12, 10), (20, 10), (20, 17), (16, 24), (12, 17)]],  # blade, point at (16, 24)
              (16, 24), 'crosshair'),
    'roll': ([_close(13, 8, 24), _open(19, 8, 24), [(5, 16), (9, 16)], [(23, 16), (27, 16)]],
             [_head(2, 16, -1), _head(30, 16, 1)], (16, 16), 'col-resize'),
    'ripple-out': (*_ripple_out(), (20, 16), 'col-resize'),
    'ripple-in': None,  # mirror of ripple-out, filled below
    # slip: the content moves inside a fixed clip ('[' and ']' joined by its top and bottom edges).
    'slip': ([_open(3, 5, 27), _close(29, 5, 27), [(10, 8), (22, 8)], [(10, 24), (22, 24)], [(12, 16), (20, 16)]],
             [_head(8, 16, -1), _head(24, 16, 1)], (16, 16), 'col-resize'),
    # slide: the whole clip moves; short brackets outside it and a two-way arrow under it.
    'slide': ([[(12, 10), (20, 10), (20, 20), (12, 20), (12, 10)], _close(8, 10, 20), _open(24, 10, 20),
               [(8, 27), (24, 27)]],
              [_head(3, 27, -1), _head(29, 27, 1)], (16, 16), 'col-resize'),
    'trim': ([_close(22, 19, 29), _open(25, 19, 29)], [_move(_ARROW, 3, 3)], (3, 3), 'default'),
    'select': ([], [_move(_ARROW, 3, 3, 1.25)], (3, 3), 'default'),
    'crop': (_crosshair() + [[(5, 11), (5, 5), (11, 5)], [(27, 21), (27, 27), (21, 27)]],
             [], (16, 16), 'crosshair'),
    'level': (_crosshair(gap=0, outer=7) + [[(16 - _DX, 16 + _DY), (16 + _DX, 16 - _DY)]],
              [], (16, 16), 'crosshair'),
}
_lines, _polys, (_hx, _hy), _ = _DESIGNS['ripple-out']
_DESIGNS['ripple-in'] = ([[(SIZE - x, y) for x, y in line] for line in _lines],
                         [[(SIZE - x, y) for x, y in poly] for poly in _polys], (SIZE - _hx, _hy), 'col-resize')


def _path(cr, points, closed):
    cr.move_to(*points[0])
    for point in points[1:]:
        cr.line_to(*point)
    if closed:
        cr.close_path()


def draw(name):
    """Return (ARGB32 surface of SIZE x SIZE, (hotspot_x, hotspot_y)) for a cursor name; KeyError if unknown."""
    lines, polys, hotspot, _ = _DESIGNS[name]
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, SIZE, SIZE)
    cr = cairo.Context(surface)
    cr.set_line_join(cairo.LINE_JOIN_MITER)
    cr.set_line_cap(cairo.LINE_CAP_SQUARE)
    # All outlines first, then all white marks, so one mark's outline never cuts into another.
    for colour, extra in ((_DARK, 2 * _OUTLINE), (_WHITE, 0)):
        cr.set_source_rgb(*colour)
        for line in lines:
            _path(cr, line, False)
            cr.set_line_width(_LINE + extra)
            cr.stroke()
        for poly in polys:
            _path(cr, poly, True)
            if extra:
                cr.set_line_width(extra)
                cr.stroke_preserve()
            cr.fill()
    surface.flush()
    return surface, hotspot


_FORMAT = (Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED if sys.byteorder == 'little'
           else Gdk.MemoryFormat.A8R8G8B8_PREMULTIPLIED)  # cairo ARGB32 is native-endian premultiplied
_CACHE = {}


def cursor(name):
    """Cached Gdk.Cursor for an edit tool; falls back to a standard CSS cursor name. KeyError if unknown."""
    if name not in _CACHE:
        surface, (x, y) = draw(name)
        texture = Gdk.MemoryTexture.new(SIZE, SIZE, _FORMAT, GLib.Bytes.new(bytes(surface.get_data())),
                                        surface.get_stride())
        # shortcut: 32 px texture is upscaled on HiDPI; use Gdk.Cursor.new_from_callback if blur matters.
        _CACHE[name] = Gdk.Cursor.new_from_texture(texture, x, y,
                                                   Gdk.Cursor.new_from_name(_DESIGNS[name][3], None))
    return _CACHE[name]
