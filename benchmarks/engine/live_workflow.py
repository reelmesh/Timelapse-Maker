"""Opt-in live GTK playback and delivery checks. Run only inside the guarded, isolated harness.

The 115 read-only camera originals repeat under distinct frame names. No original files are copied
to the reports. Tick identity comes from the live accepted texture and the frame clock.
"""
from bisect import bisect_left
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import sys
import time

import pytest

from benchmarks.engine.camera_guard import camera_sequence

sys.path.insert(0, str(Path(__file__).parent))
from edit_workflow import (DEFAULTS, GLib, Gio, Observer, distribution, pump, settle,
                           update_preferences, wait_preview, window_for_test)


@contextmanager
def shoot(tmp_path, patch, count, mode=None):
    original = camera_sequence(tmp_path, desktop=True)
    patch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    root = tmp_path / 'fixture'
    root.mkdir()
    paths = {}
    for i in range(count):
        photo = root / f'Take{i + 1:05d}.jpg'
        photo.symlink_to(original.frames[i % original.frame_count])
        paths[photo] = (0, i)
    settings = dict(DEFAULTS)
    if mode:
        settings['delivery-mode'] = mode
    update_preferences(settings)
    w = window_for_test(full=True)
    w.set_default_size(1600, 1000)
    patch.setattr(w, '_preview_cache_root', lambda: tmp_path / 'cache' / 'preview')
    patch.setattr(w, 'render_cache_folder', lambda: tmp_path / 'cache' / 'effects')
    settle()
    trace = Observer(w, patch, paths)
    report = dict(photos=count, unique=min(115, count), mode=mode)
    initial = time.monotonic()
    try:
        w._drop_folder(None, Gio.File.new_for_path(str(root)), 0, 0)
        wait_preview(w)
        w._confirm_import()
        wait_preview(w)
        w._open_in_framing()
        wait_preview(w)
        assert w._preview_size == (4592, 2584)
        assert w._preview_count() == count
        report['load_ms'] = round((time.monotonic() - initial) * 1000)
        yield w, trace, report
    finally:
        w.play_button.set_active(False)
        report.update(trace.report())
        (tmp_path / 'summary.json').write_text(json.dumps(report, indent=2))
        (tmp_path / 'events.json').write_text(json.dumps(dict(origin=trace.start, events=trace.events,
            paints=trace.paints, presented=trace.presented, samples=trace.samples)))
        w._stop_background_work()
        w.destroy()
        settle()
        update_preferences(DEFAULTS)
    assert not trace.exceptions, trace.exceptions


def warm(w, report, end):
    start = time.monotonic()
    w._scrub_fill()
    assert pump(lambda: bool(w._scrub_cache) and w._scrub_cache.ready(w.active_ref, 0, end), 240)
    report['warm_ms'] = round((time.monotonic() - start) * 1000)
    settle()


@pytest.mark.parametrize('count,seconds', [(500, 10), (2000, 60)])
def test_playback(tmp_path, monkeypatch, count, seconds):
    with shoot(tmp_path, monkeypatch, count) as (w, trace, report):
        warm(w, report, count - 1)
        report['rates'] = []
        scheduled = []
        advance = w._proxy_play_tick

        def observe(now):
            previous = w._preview_index
            result = advance(now)
            if previous != w._preview_index:
                # Timers advance between paints. The preceding clock frame cannot contain this image.
                scheduled.append((trace.clock.get_frame_counter() + 1, w._preview_index, now, w._playing))
            return result
        monkeypatch.setattr(w, '_proxy_play_tick', observe)
        for rate in (24, 30):
            # Cross the end hold, loop, and jump over two cuts, all within the observed period.
            settings = replace(w._settings(), input_fps=rate, output_fps=rate,
                               trim_cuts=((10, 14), (80, 83)), hold_seconds=.25)
            w._set_timing_settings(settings)
            wait_preview(w)
            timing = w._preview_timing
            assert timing.output_frames == count - 7 + round(.25 * rate)
            start = timing.output_frames - 2 * rate
            assert w.timeline_editor.seek(start)
            assert pump(lambda: w._shown_path == w._preview_frames[timing.source_index(start)], 5)
            settle()
            scheduled.clear()
            first = len(trace.paints)
            first_gap = len(trace.gaps)
            before = w.history.revision
            w.play_button.set_active(True)
            expected = rate * seconds
            assert pump(lambda: len(scheduled) >= expected + 1 and len(trace.paints) > first
                        and trace.paints[-1][1] >= scheduled[-1][0], 3 * seconds + 15)
            w.play_button.set_active(False)
            settle()
            (tmp_path / f'scheduled-{rate}.json').write_text(json.dumps(scheduled))
            records = trace.paints[first:]
            counters = [frame for _, frame, _ in records]
            delays = []
            order, missed, wrong, times, visible, clock = [], [], [], [], [], []
            held = jumps = wraps = 0
            previous = timing.source_index(start)
            for i, (frame, tick, now, playing) in enumerate(scheduled[:expected + 1], 1):
                wanted = (start + i) % timing.output_frames
                source = timing.source_index(wanted)
                held += int(previous == source)
                jumps += int(source > previous + 1)
                wraps += int(source < previous)
                previous = source
                if tick != wanted or not playing:
                    order.append(i)
                clock.append(now)
                # A draw belongs to this tick only until the next scheduled advance.
                position = bisect_left(counters, frame)
                if (position == len(records)
                        or i < len(scheduled) and counters[position] >= scheduled[i][0]):
                    missed.append(i)
                    continue
                stamp, drawn, (key, actual, *_rest) = records[position]
                delays.append(drawn - frame)
                if (key != (0, source) or actual != wanted or stamp < now
                        or i < len(scheduled) and stamp > scheduled[i][2]):
                    wrong.append(i)
                times.append(stamp)
                if drawn in trace.presented:
                    visible.append(trace.presented[drawn])

            def cadence(values):
                if len(values) < 2:
                    return dict(count=len(values))
                return dict(count=len(values), fps=round((len(values)-1)*1e6/(values[-1]-values[0]), 3),
                            gap_ms=distribution([(b-a)/1000 for a,b in zip(values, values[1:])]))
            row = dict(fps=rate, seconds=seconds, ticks=expected + 1, order_errors=order, missing_paints=missed,
                       wrong_images=wrong, holds=held, cuts=jumps, loops=wraps, clock=cadence(clock),
                       late_draws=sum(d > 0 for d in delays), refresh_delay=distribution(delays),
                       after_paint=cadence(times), presentation=cadence(visible),
                       heartbeat_ms=distribution(trace.gaps[first_gap:]))
            report['rates'].append(row)
            (tmp_path / 'summary.json').write_text(json.dumps(report, indent=2))
            assert w.history.revision == before and not w._playing and not w._playback_cache
        for row in report['rates']:
            assert not row['order_errors'] and not row['missing_paints'] and not row['wrong_images'], row
            assert row['holds'] == round(.25 * row['fps']) and row['cuts'] == 2 and row['loops'] == 1


def test_spaced_inputs(tmp_path, monkeypatch):
    """Distinguish isolated inputs from immediate reversals in the scorecard."""
    with shoot(tmp_path, monkeypatch, 100) as (w, trace, report):
        warm(w, report, 51)
        report['interval_ms'] = 120
        # The regular scorecard submits immediately after paint, before presentation.
        def sample(*args):
            before = time.monotonic()
            assert trace.measure(*args)
            pump(lambda: False, max(0, .120 - (time.monotonic() - before)))

        for i in range(30):
            tick = 21 + i
            sample('step', lambda: w.timeline_editor.seek(tick), tick, 'crop')
            tool = 'stabilize' if i % 2 else 'color_drift'
            activate = w._rail_tool if tool in w.tool_rail.buttons else w._inspector_tool
            sample('tool', lambda: activate(tool), tick, tool)
            sample('return', lambda: w._rail_tool('crop'), tick, 'crop')
            rect = (320 + 4 * i, 180, 3840, 2160)
            sample('crop', lambda: w._set_crop(rect), tick, 'crop', rect)
        settle()


def prepare_delivery(w, tmp_path):
    root = tmp_path / 'review'
    root.mkdir()
    w.output_entry.set_text(str(root))
    w._set_timing_settings(replace(w._settings(), codec_id='prores_mov', scale='custom',
                                   custom_width=1920, custom_height=1080))
    wait_preview(w)
    return root


def start(w, mode):
    result = []
    w._render_selected(completion=lambda summary, error: result.append((summary, error)))
    assert not result and w._rendering, result
    assert w._delivery_session.mode == mode and not w._playing and not w.play_button.is_sensitive()
    assert pump(lambda: bool(result) or (w.runner.process is not None and w.runner.process.poll() is None
                 and w.current_progress.get_text().startswith('Rendering') and w.current_progress.get_fraction() > 0),
                40), w.current_progress.get_text()
    assert not result and not w._pending_export and w._delivery_released(), result
    return result


def cancel(w, trace, result):
    assert not result and w.progress.get_mapped()
    valid, rect = w.progress.compute_bounds(w)
    assert valid and 0 <= rect.get_y() < w.get_height()
    runner = w.runner
    draws = []
    def feedback(clock):
        if not draws and w.progress.get_mapped() and 'cancel' in w.progress.get_text().lower():
            draws.append((GLib.get_monotonic_time(), clock.get_frame_counter()))
            trace.pending[draws[0][1]] = clock.get_current_timings()
    handler = trace.clock.connect('after-paint', feedback)
    try:
        start_us = GLib.get_monotonic_time()
        w.export_cancel.emit('clicked')
        assert pump(lambda: bool(result), 15)
        released = (GLib.get_monotonic_time() - start_us) / 1000
        assert pump(lambda: bool(draws), 2), w.progress.get_text()
        trace.samples.setdefault('cancel', []).append((start_us, draws[0]))
    finally:
        trace.clock.disconnect(handler)
    (summary, error), = result
    assert error is None and summary['cancelled'] and not summary['completed'], result
    assert not w._rendering and not w._playing and w.play_button.is_sensitive()
    assert runner.process.poll() is not None and w.runner is None
    return released


@pytest.mark.parametrize('mode', ['adaptive', 'background'])
def test_during_delivery(tmp_path, monkeypatch, mode):
    with shoot(tmp_path, monkeypatch, 500, mode) as (w, trace, report):
        root = prepare_delivery(w, tmp_path)
        warm(w, report, 51)
        w.play_button.set_active(True)
        assert w._playing
        result = start(w, mode)
        preview = w._scrub_cache
        assert preview.paused and not preview.busy and not preview._worker
        frozen = w._export_snapshot
        first = len(trace.gaps)
        states = set()
        for i in range(30):
            tick = 21 + i
            trace.measure('step', lambda: w.timeline_editor.seek(tick), tick, 'crop')
            tool = 'stabilize' if i % 2 else 'color_drift'
            activate = w._rail_tool if tool in w.tool_rail.buttons else w._inspector_tool
            trace.measure('tool', lambda: activate(tool), tick, tool)
            trace.measure('return', lambda: w._rail_tool('crop'), tick, 'crop')
            rect = (320 + 4 * i, 180, 3840, 2160)
            trace.measure('crop', lambda: w._set_crop(rect), tick, 'crop', rect)
            assert not result and w._rendering and not w.play_button.is_sensitive()
            assert w._export_snapshot is frozen and w._scrub_cache is preview
            states.add(w._delivery_session.state)
        w._commit_project_from_ui()
        report.update(states=sorted(states), interaction_heartbeat_ms=distribution(trace.gaps[first:]))
        assert w.history.current != frozen and w._export_snapshot is frozen
        if mode == 'adaptive':
            assert states & {1, 2}
            assert pump(lambda: not w._delivery_session.state or result, 4)
            assert not result and w._delivery_session.state == 0
            report['idle_recovered'] = True
        w.tabs['Export'].set_active(True)
        settle()
        report['released_ms'] = round(cancel(w, trace, result), 2)
        assert not list(root.iterdir())
        settle()


def test_cancellation(tmp_path, monkeypatch):
    with shoot(tmp_path, monkeypatch, 100, 'adaptive') as (w, trace, report):
        root = prepare_delivery(w, tmp_path)
        w.tabs['Export'].set_active(True)
        settle()
        times = []
        for _ in range(30):
            result = start(w, 'adaptive')
            times.append(cancel(w, trace, result))
            assert not list(root.iterdir())
            report['released_ms'] = distribution(times)
            (tmp_path / 'summary.json').write_text(json.dumps(report, indent=2))
        settle()
