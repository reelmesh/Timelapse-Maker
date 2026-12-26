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
    clock_key = (10,)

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


def test_scrolled_playhead_leaves_labels_clear_and_keeps_frame_centre():
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 100, 60)
    editor = SimpleNamespace(
        layout=[object()], timeline=object(), position=8, _active_exported=lambda: True,
        _to_display=lambda frame: frame + 1, _x=lambda frame, width: frame * width / 20,
        area=SimpleNamespace(get_width=lambda: 200, get_height=lambda: 60),
        scroll=SimpleNamespace(get_hadjustment=lambda: SimpleNamespace(get_value=lambda: 30)))
    TimelineEditor._draw_playhead(editor, None, cairo.Context(surface), 100, 60)
    surface.flush()
    data, stride = surface.get_data(), surface.get_stride()
    assert not any(data[:15 * stride])
    assert (RULER, LANE_TOP) == (24, 30)  # existing render-bar and clip hit targets
    # Display frame 9.5 at 10 pixels/frame, scrolled by 30 pixels.
    for y, start, end in ((17, 60, 70), (40, 64, 66)):
        row = data[y * stride:(y + 1) * stride]
        assert [x for x in range(100) if any(row[4 * x:4 * x + 4])] == list(range(start, end))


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


def test_readiness_reuses_pixels_but_a_new_clock_remaps_them(monkeypatch):
    states = States([1] * 10)
    owner = SimpleNamespace(_render_states=lambda ref: states)
    area = SimpleNamespace(owner=owner)
    visits = []
    monkeypatch.setattr(TIMING, 'source_index', lambda local: visits.append(local) or local)
    draw(owner, area)
    states.version += 1
    states.levels[6] = 2
    assert draw(owner, area)(65) == rgb(palette.SUCCESS)
    assert visits == list(range(10))
    monkeypatch.setattr(TIMING, 'clock_key', (10, 'hold'))
    monkeypatch.setattr(TIMING, 'source_index', lambda local: min(local, 6))
    assert draw(owner, area)(95) == rgb(palette.SUCCESS)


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
