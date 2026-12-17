import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from timelapse_maker import palette
from timelapse_maker.timeline_ui import badge_colours, format_timecode, ruler_step


def test_format_timecode():
    assert format_timecode(0, 24) == "00:00:00:00"
    assert format_timecode(23, 24) == "00:00:00:23"
    assert format_timecode(24, 24) == "00:00:01:00"
    assert format_timecode(24 * 3661 + 5, 24) == "01:01:01:05"
    assert format_timecode(30, 29.97) == "00:00:01:00"  # non-drop at nominal 30
    assert format_timecode(-5, 25) == "00:00:00:00"


def test_badge_colours():
    assert badge_colours("lens") == (palette.FRAME_TOOL, palette.PANEL)
    assert badge_colours("retime") == (palette.TIME_TOOL, palette.PANEL)
    assert badge_colours("trim", mono=True) == (palette.RAISED, palette.MUTED)


def test_ruler_step_adapts_to_zoom():
    assert ruler_step(100, 24) == 1
    assert ruler_step(10, 24) == 10
    assert ruler_step(1, 24) == 120
    assert ruler_step(1e-6, 24) * 1e-6 >= 100
    assert ruler_step(0, 24) > 0
