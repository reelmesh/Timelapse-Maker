"""Custom edit-tool cursors: drawing (no display) and Gdk.Cursor construction (display)."""
import pytest

from timelapse_maker import cursors
from timelapse_maker.app import Gdk  # importing the app opens the display (guarded runtime)

EXPECTED = {
    'blade': ((16, 24), 'crosshair'),
    'roll': ((16, 16), 'col-resize'),
    'ripple-out': ((20, 16), 'col-resize'),
    'ripple-in': ((12, 16), 'col-resize'),
    'slip': ((16, 16), 'col-resize'),
    'slide': ((16, 16), 'col-resize'),
    'trim': ((3, 3), 'default'),
    'select': ((3, 3), 'default'),
    'crop': ((16, 16), 'crosshair'),
    'level': ((16, 16), 'crosshair'),
}


@pytest.mark.parametrize('name', EXPECTED)
def test_draw_has_white_glyph_and_dark_outline(name):
    surface, hotspot = cursors.draw(name)
    assert (surface.get_width(), surface.get_height()) == (32, 32)
    assert hotspot == EXPECTED[name][0]
    data, stride = bytes(surface.get_data()), surface.get_stride()
    pixels = [data[y * stride + x * 4:y * stride + x * 4 + 4] for y in range(32) for x in range(32)]
    assert any(p == b'\xff\xff\xff\xff' for p in pixels)
    assert any(p[3] == 255 and max(p[:3]) < 40 for p in pixels)
    assert any(p[3] == 0 for p in pixels)


def test_unknown_name_raises():
    with pytest.raises(KeyError):
        cursors.draw('nope')
    with pytest.raises(KeyError):
        cursors.cursor('nope')


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
@pytest.mark.parametrize('name', EXPECTED)
def test_cursor_texture_hotspot_and_fallback(name):
    result = cursors.cursor(name)
    assert isinstance(result, Gdk.Cursor)
    texture = result.get_texture()
    assert (texture.get_width(), texture.get_height()) == (32, 32)
    assert (result.get_hotspot_x(), result.get_hotspot_y()) == EXPECTED[name][0]
    assert 0 <= result.get_hotspot_x() < 32 and 0 <= result.get_hotspot_y() < 32
    assert result.get_fallback().get_name() == EXPECTED[name][1]
    assert cursors.cursor(name) is result
