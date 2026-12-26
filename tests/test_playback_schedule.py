"""Drive the real playback timer and proxy decisions without a display or any media I/O."""
from types import MethodType, SimpleNamespace

import pytest

from timelapse_maker.app import GLib, MainWindow
from timelapse_maker.engine import RenderSettings, TimingMap


def _playback(monkeypatch, *, play_all=False):
    settings = RenderSettings(input_fps=12, output_fps=12, trim_cuts=((1, 3),), hold_seconds=2 / 12)
    frames = tuple(f'photo-{i}' for i in range(6))
    timing = TimingMap(settings, len(frames))
    state = SimpleNamespace(now=0, cached=True, decoded=True, unavailable=False, mapped=True,
                            timer=None, draws=[], reads=[], redraws=[])
    clip = SimpleNamespace(sequence=SimpleNamespace(frames=frames), cached=lambda _: state.cached,
                           index_of=frames.index)
    manager = SimpleNamespace(active='a', clip=lambda ref: clip if ref == 'a' else None, _collect=lambda: None,
                              rate=lambda: 0, focus=lambda *_: None,
                              complete=True, want=lambda *_: None, resume=lambda: None, fill=lambda: None)
    area = SimpleNamespace(get_mapped=lambda: True, queue_draw=lambda: state.redraws.append(state.now))
    timeline = SimpleNamespace(spans=tuple(SimpleNamespace(reference=ref) for ref in ('a', 'b')))
    window = SimpleNamespace(
        _playback_generation=1, _thumbnail_generation=2, _playing=True, _closed=False,
        _playback_pending=None, _playback_building=False, _playback_cache=None,
        _play_wait_label=None, _play_next=0, _play_first_tick=play_all, _play_all=play_all,
        _proxy_play=True, _proxy_waiting=True, _scrub_cache=manager,
        _preview_timing=timing, _preview_frames=frames, _preview_index=0, _preview_path=frames[0],
        _shown_path=frames[0], preview_pixbuf=object(), _preview_metadata={},
        _still_runner=None, _still_pending=None, _still_error=None, _scrub_waiting=None, _thumbnail_active=None,
        _playback_sequence=lambda: frames, _start_still_preview=lambda: None,
        play_button=SimpleNamespace(set_active=lambda active: setattr(window, '_playing', active)),
        active_ref='a', timeline_editor=SimpleNamespace(timeline=timeline, review=None),
        output_fps=SimpleNamespace(get_value=lambda: settings.output_fps),
        preview_label=SimpleNamespace(get_text=lambda: 'Frame 1', set_label=lambda _: None),
        get_mapped=lambda: state.mapped, _proxy_unreachable=lambda *_: state.unavailable)
    for name in ('_play_wakeup', '_play_preview_tick', '_combined_boundary', '_proxy_play_tick',
                 '_proxy_ahead', '_source_preview_index', '_preview_count', '_proxy_fallback'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))

    def request(_manager, _clip, source, lane):
        assert lane == 'play'
        state.reads.append(source)
        return state.decoded

    def advance():
        source = timing.source_index(window._preview_index)
        window._preview_path = window._shown_path = frames[source]
        state.draws.append((window._preview_index, source))
        window._play_pending_draw = area

    def schedule(delay, callback, generation):
        assert state.timer is None and delay > 0
        state.timer = callback, generation
        return 42

    def wake(stamp, *, painted=True):
        state.now = stamp
        if painted:
            window._play_pending_draw = None
        callback, generation = state.timer
        state.timer = None
        assert not callback(generation)

    window._queue_proxy_read, window._scrub_preview = request, advance
    state.timer = window._play_wakeup, window._playback_generation
    monkeypatch.setattr(GLib, 'get_monotonic_time', lambda: state.now)
    monkeypatch.setattr(GLib, 'timeout_add', schedule)
    return window, state, wake


@pytest.mark.parametrize('fallback', [False, True])
def test_fast_proxy_or_cache_preparation_preserves_play_all_first_interval(monkeypatch, fallback):
    window, state, wake = _playback(monkeypatch, play_all=True)
    state.cached, state.unavailable = False, fallback
    wake(0)
    if fallback:
        assert window._playback_pending is window._preview_frames
        window._playback_pending = None
        state.now = 12_000
        cache = SimpleNamespace(sequence=window._preview_frames)
        MainWindow._playback_prepared(window, (2, 1), cache, None)
        window._queue_playback_frame = lambda: setattr(window, '_play_ready', True)
        window._present_playback_frame = lambda: state.draws.append((1, 3))
    else:
        state.cached = True
    wake(34_000)
    wake(68_000)
    wake(83_000)
    assert state.draws == []
    wake(86_000)
    assert state.draws == [(1, 3)]


@pytest.mark.parametrize('pending', ['_still_runner', '_still_pending'])
def test_play_all_waits_for_the_first_photo_to_load_before_starting_the_clock(monkeypatch, pending):
    window, state, wake = _playback(monkeypatch, play_all=True)
    window.preview_pixbuf = window._preview_metadata = window._shown_path = None
    setattr(window, pending, object() if pending == '_still_runner' else (1, window._preview_path))
    wake(0)
    wake(120_000)
    assert not state.draws and window._preview_index == 0

    setattr(window, pending, None)
    window.preview_pixbuf, window._preview_metadata = object(), {}
    window._shown_path = window._preview_path
    wake(154_000)
    wake(189_000)
    assert not state.draws
    wake(240_000)
    assert state.draws == [(1, 3)]


@pytest.mark.parametrize('error', [None, 'Preview unavailable'])
def test_missing_first_picture_prepares_fallback_or_stops_on_a_decode_error(monkeypatch, error):
    window, state, wake = _playback(monkeypatch)
    window.preview_pixbuf = window._preview_metadata = window._shown_path = None
    window._still_error = error
    wake(0)
    assert not state.draws and window._preview_index == 0
    if error:
        assert not window._playing and state.timer is None
    else:
        assert window._playing and not window._proxy_play
        assert window._playback_pending is window._preview_frames


def test_a_pending_seek_to_the_end_photo_cannot_hold_the_previous_picture(monkeypatch):
    window, state, wake = _playback(monkeypatch)
    window._preview_index = window._preview_timing.moving_frames - 1
    window._preview_path = window._scrub_waiting = window._preview_frames[5]
    window._shown_path = window._preview_frames[4]
    wake(0)
    wake(120_000)
    assert not state.draws and window._preview_index == 3

    # A proxy window that completes after Play was pressed still owes this seek its photo.
    window._schedule_fill = lambda _: None
    window._proxy_export = lambda: ((), {}, {})
    window.PROXY_WINDOW = 3
    window._refresh_cache_views = lambda: None
    window._show_scrub_frame = lambda path: setattr(window, '_shown_path', path) or True
    MainWindow._scrub_ready(window, window._scrub_cache)
    assert window._shown_path == window._preview_path and window._scrub_waiting is None
    wake(154_000)
    if not state.draws:
        wake(240_000)
    assert state.draws == [(4, 5)]


def test_deferred_paint_guards_the_cut_and_late_timer_advances_through_each_hold(monkeypatch):
    window, state, wake = _playback(monkeypatch)
    wake(0)
    wake(90_000, painted=False)
    assert state.redraws == [90_000] and state.draws == [(1, 3)]
    for stamp in (103_000, 172_000, 260_000, 340_000, 800_000):
        wake(stamp)
    assert state.draws == [(1, 3), (2, 4), (3, 5), (4, 5), (5, 5), (0, 0)]
    assert state.reads == [3, 4, 5, 0]
    assert window._play_next == pytest.approx(800_000 + 1_000_000 / 12)


def test_a_cached_but_undecoded_proxy_and_hidden_window_do_not_advance_the_clock(monkeypatch):
    window, state, wake = _playback(monkeypatch)
    state.decoded = False
    wake(0)
    wake(240_000)
    assert window._play_wait_label and window._preview_index == 0
    state.decoded, state.mapped = True, False
    wake(260_000)
    assert not state.draws and window._preview_index == 0
    state.mapped = True
    wake(370_000)
    assert window._play_wait_label is None and state.draws == [(1, 3)]
