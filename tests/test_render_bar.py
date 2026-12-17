"""Timeline render bar: grey (no proxy), amber (effects not rendered), green (ready); tooltip over the bar."""
from types import SimpleNamespace

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
cairo = pytest.importorskip("cairo")
from timelapse_maker import palette
from timelapse_maker.timeline_ui import BAR_TIP, LANE_TOP, RULER, TimelineEditor


class Timing:   # hashable like the real TimingMap; one source frame per output frame
    output_frames = 10

    def source_index(self, local):
        return local


TIMING = Timing()


class States:
    def __init__(self, levels, version=0):
        self.levels, self.version = levels, version

    def state(self, index):
        return self.levels[index]


def draw(owner, area=None):
    area = area or SimpleNamespace(owner=owner)
    clip = SimpleNamespace(reference='clip', timing=TIMING)
    surface = cairo.ImageSurface(cairo.FORMAT_RGB24, 100, 40)
    TimelineEditor._cached_bar(area, cairo.Context(surface), clip, 0, 100, 0, 100)
    surface.flush()
    data, stride = surface.get_data(), surface.get_stride()
    y = RULER + 2

    def pixel(px):
        b, g, r = data[y * stride + px * 4: y * stride + px * 4 + 3]
        return Colour((r, g, b))
    return pixel


class Colour(tuple):   # cairo may round a channel either way
    def __eq__(self, other):
        return all(abs(a - b) <= 1 for a, b in zip(self, other))

    __hash__ = tuple.__hash__


def rgb(colour):
    return tuple(round(c * 255) for c in colour)


def test_without_render_states_falls_back_to_proxy_green():
    cache = SimpleNamespace(cached=lambda i: i < 5)
    pixel = draw(SimpleNamespace(_scrub_cached_clip=lambda ref: cache))
    assert pixel(5) == rgb(palette.SUCCESS)
    assert pixel(95) == rgb(palette.LINE)
    owner = SimpleNamespace(_render_states=lambda ref: None, _scrub_cached_clip=lambda ref: cache)
    assert draw(owner)(5) == rgb(palette.SUCCESS)


def test_states_draw_grey_amber_green():
    states = States([0] * 3 + [1] * 3 + [2] * 4)   # 10 frames over 100 px: 10 px per frame
    pixel = draw(SimpleNamespace(_render_states=lambda ref: states))
    assert pixel(15) == rgb(palette.LINE)
    assert pixel(45) == rgb(palette.AMBER)
    assert pixel(85) == rgb(palette.SUCCESS)


def test_memo_invalidates_when_version_changes():
    states = States([1] * 10)
    owner = SimpleNamespace(_render_states=lambda ref: states)
    area = SimpleNamespace(owner=owner)
    assert draw(owner, area)(50) == rgb(palette.AMBER)
    states.levels = [2] * 10
    assert draw(owner, area)(50) == rgb(palette.AMBER)   # same version: memoised runs
    states.version = 1
    assert draw(owner, area)(50) == rgb(palette.SUCCESS)


def test_tooltip_explains_colours_over_the_bar():
    tips = {'text': 'hint'}
    area = SimpleNamespace(get_width=lambda: 400, get_tooltip_text=lambda: tips['text'],
                           set_tooltip_text=lambda text: tips.update(text=text))
    editor = SimpleNamespace(area=area, layout=[object()], _hint='hint', _trim_drag=None,
                             _tool=lambda: 'select', _set_cursor=lambda name: None)
    TimelineEditor._hover(editor, None, 100, RULER + 3)
    assert tips['text'] == BAR_TIP
    TimelineEditor._hover(editor, None, 100, LANE_TOP + 40)
    assert tips['text'] == 'hint'
    TimelineEditor._hover(editor, None, 100, RULER + 3)
    TimelineEditor._hover(editor, None, None, None)   # leave restores the general hint
    assert tips['text'] == 'hint'
