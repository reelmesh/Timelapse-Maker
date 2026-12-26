"""Opt-in guarded GTK benchmark. Give pytest this path and select a size with -k.

Needs PTM_REAL_PHOTOS mounted read-only, isolated XDG state and an unoccluded Wayland
window. Outputs anonymous event and sample data to pytest's private temporary directory.
A paint is not a presentation. Never force a snapshot or spin a nested loop inside a callback.
"""
import json
import math
from pathlib import Path
import statistics
import sys
import time
import weakref

import pytest

from benchmarks.engine.camera_guard import camera_sequence
from timelapse_maker.app import Gio, GLib
from timelapse_maker.framing_pipeline import stage_settings
from timelapse_maker.preferences import DEFAULTS, update_preferences

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests'))
from test_relink_ui import window_for_test, settle  # noqa: E402
from test_workspace import wait_preview  # noqa: E402


def pump(until, seconds):
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        if context.pending():
            context.iteration(False)
        else:
            time.sleep(.001)
    return bool(until())


def distribution(values):
    if not values:
        return {'count': 0}
    return dict(count=len(values), median=round(statistics.median(values), 2),
                p95=round(sorted(values)[math.ceil(.95 * len(values)) - 1], 2),
                maximum=round(max(values), 2))


class Draw:
    """Observe the actual image and overlay nodes passed to GSK, including blank draws."""
    def __init__(self, snapshot, window):
        self.snapshot, self.window = snapshot, window
        self.image = self.finished = False
        self.rect = None

    def __getattr__(self, name):
        return getattr(self.snapshot, name)

    def append_texture(self, texture, bounds):
        w = self.window
        self.image |= texture is w._preview_texture
        shown = getattr(w, '_finished_shown', None)
        memo = getattr(w, '_finished_memo', None)
        if shown and shown[1] is texture and memo and memo[2] is not None:
            index = w._source_preview_index(w._preview_index)
            local = index - memo[0][0].trim_start
            self.finished = (shown[0] == (memo[2].key, index) and 0 <= local < memo[1].frame_count
                             and memo[1].frames[local] == w._preview_path)
        proof = getattr(w, 'proof', None)
        if proof and proof.key and any(texture is image for _, image in proof.images):
            _, sequence, generation, tick, *_ = proof.key
            self.finished = (sequence == id(w._preview_sequence()) and generation == w._still_generation
                             and tick == w._preview_index and w._shown_path == w._preview_path)
        return self.snapshot.append_texture(texture, bounds)

    def append_node(self, node):
        if any(node is value[1] for value in self.window._warp_preview.nodes.values()):
            self.image = True
        if node is self.window._framing_overlay:
            self.rect = self.window._framing_overlay_key[3]
        return self.snapshot.append_node(node)


class Observer:
    """Track accepted buffers independently of _preview_path, which can run ahead of pixels."""
    def __init__(self, window, patch, paths):
        self.window, self.paths = window, paths
        self.clock = window.get_frame_clock()
        self.start = self.last = GLib.get_monotonic_time()
        self.events, self.samples, self.gaps, self.paints = [], {}, [], []
        self.pending, self.presented = {}, {}
        self.buffer = lambda: None
        self.accepted = None
        self.requests = {}
        self.exceptions = []
        previous_hook = sys.excepthook
        def report_failure(kind, error, tb):
            self.exceptions.append(kind.__name__)
            previous_hook(kind, error, tb)
        patch.setattr(sys, "excepthook", report_failure)
        self.drawn = None
        self.overlay = None
        for method in ('_request_still_preview', '_cancel_still_preview', '_start_still_preview',
                       '_show_scrub_frame', '_still_preview_done', '_finished_frame', '_finished_recipe_done'):
            patch.setattr(window, method, self.observe(method, getattr(window, method)))
        for area in (window.preview_area, window.output_area):
            patch.setattr(area, '_snapshot_func', self.draw(area._snapshot_func))
        worker = window._still_preview_worker
        def decoding(generation, path, *args, **kwargs):
            self.events.append([GLib.get_monotonic_time() - self.start, 'decode', self.paths.get(path),
                                None, None, None, None, generation, None])
            return worker(generation, path, *args, **kwargs)
        patch.setattr(window, '_still_preview_worker', decoding)
        if hasattr(window, 'proof'):
            for method in ('_start', 'invalidate', '_done'):
                patch.setattr(window.proof, method, self.observe('proof-' + method.lstrip('_'), getattr(window.proof, method)))
        self.handler = self.clock.connect('after-paint', self.paint)
        self.timer = GLib.timeout_add(10, self.heartbeat)

    def event(self, name, target=None):
        w = self.window
        self.events.append([GLib.get_monotonic_time() - self.start, name,
                            self.paths.get(target or w._preview_path), self.accepted, w._preview_index,
                            w.inspector._active, w.history.revision, w._still_generation,
                            int(bool(w._still_pending)) + int(bool(w._still_runner))])

    def observe(self, name, call):
        def traced(*args, **kwargs):
            w = self.window
            previous = w.preview_pixbuf
            self.event(name, args[0] if name == '_request_still_preview' else None)
            result = call(*args, **kwargs)
            if name == '_request_still_preview':
                self.requests[w._still_generation] = args[0]
            if name == '_finished_frame':
                self.event('finished-hit' if result is not None else 'fallback')
            if name in ('_show_scrub_frame', '_still_preview_done'):
                if w.preview_pixbuf is not None and previous is not w.preview_pixbuf:
                    self.buffer = weakref.ref(w.preview_pixbuf)
                    self.accepted = self.paths.get(args[0] if name == '_show_scrub_frame' else self.requests.get(args[0]))
                    self.event('accepted')
                else:
                    self.event('miss' if name == '_show_scrub_frame' else 'discarded')
            return result
        return traced

    def draw(self, call):
        def traced(area, snapshot, *args):
            w = self.window
            draw = Draw(snapshot, w)
            call(area, draw, *args)
            active = w.inspector._active
            key = self.accepted if w.preview_pixbuf is not None and w.preview_pixbuf is self.buffer() else None
            if not (draw.image or draw.finished):
                key = None
            if draw.rect and key:
                self.overlay = (key, draw.rect)
            if area is not w.output_area and w.output_area.get_mapped():
                if draw.rect is not None:
                    self.event('overlay' if key else 'no-source')
                return
            rail = w.tool_rail.active if active in w.tool_rail.buttons else active
            self.drawn = (key, w._preview_index, rail, active, draw.finished)
            self.event(('output' if area is w.output_area else 'source') if key else
                       'empty' if w.preview_pixbuf is None else 'unverified' if draw.image else 'no-texture')
        return traced

    def heartbeat(self):
        now = GLib.get_monotonic_time()
        self.gaps.append((now - self.last) / 1000)
        if self.gaps[-1] > 100:
            self.event(f"heartbeat-{self.gaps[-1]:.0f}ms")
        self.last = now
        return True

    def paint(self, clock):
        frame = clock.get_frame_counter()
        if self.drawn is not None:
            key, tick, rail, active, finished = self.drawn
            crop = self.overlay[1] if self.overlay and self.overlay[0] == key else None
            self.paints.append((GLib.get_monotonic_time(), frame, (key, tick, rail, active, crop, finished)))
            self.pending[frame] = clock.get_current_timings()
            self.drawn = None
        self.overlay = None
        for key, timing in list(self.pending.items()):
            if timing is None or timing.get_complete() or frame - key > 15:
                if timing is not None and timing.get_presentation_time():
                    self.presented[key] = timing.get_presentation_time()
                del self.pending[key]

    def measure(self, name, change, tick, tool, rect=None, timeout=.6, finished=False):
        self.event(name)
        before = len(self.paints)
        start = GLib.get_monotonic_time()
        change()
        expected = self.window.timeline_editor.timeline.locate(tick)

        def matches():
            if len(self.paints) <= before:
                return False
            key, local, rail, inspector, crop, refined = self.paints[-1][2]
            return (key == (0, expected.source_index) and local == expected.local_frame and rail == inspector == tool
                    and (rect is None or rect == crop) and (not finished or refined))

        hit = pump(matches, timeout)
        self.samples.setdefault(name, []).append((start, self.paints[-1][:2] if hit else None))
        return hit

    def report(self):
        self.clock.disconnect(self.handler)
        GLib.source_remove(self.timer)
        return dict(viewport=[self.window.get_width(), self.window.get_height(), self.window.get_scale_factor()],
                    renderer=self.window.get_renderer().__gtype__.name,
                    active=self.window.is_active(), heartbeat_ms=distribution(self.gaps),
                    stalls_100ms=sum(x > 100 for x in self.gaps), stalls_500ms=sum(x > 500 for x in self.gaps),
                    painted=len(self.paints), presented=len(self.presented), exceptions=self.exceptions,
                    empty=sum(key is None for _, _, (key, *_) in self.paints),
                    samples={name: dict(attempts=len(rows),
                                       paint_ms=distribution([(hit[0] - start) / 1000 for start, hit in rows if hit]),
                                       present_ms=distribution([(self.presented[hit[1]] - start) / 1000
                                                                for start, hit in rows if hit and hit[1] in self.presented]))
                             for name, rows in self.samples.items()})


@pytest.mark.parametrize('count', [100, 500, 1000, 2000])
def test_walkthrough(tmp_path, monkeypatch, count):
    original = camera_sequence(tmp_path, desktop=True)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    root = tmp_path / 'fixture'
    root.mkdir()
    paths = {}
    for i in range(count):
        path = root / f'Take{i + 1:05d}.jpg'
        path.symlink_to(original.frames[i % len(original.frames)])
        paths[path] = (0, i)
    update_preferences(DEFAULTS)
    w = window_for_test(full=True)
    w.set_default_size(1600, 1000)
    monkeypatch.setattr(w, '_preview_cache_root', lambda: tmp_path / 'cache' / 'preview')
    monkeypatch.setattr(w, 'render_cache_folder', lambda: tmp_path / 'cache' / 'effects')
    settle()
    trace = Observer(w, monkeypatch, paths)
    report = dict(photos=count, unique=min(115, count))

    def checkpoint():
        (tmp_path / 'events.json').write_text(json.dumps(dict(origin=trace.start, events=trace.events,
            paints=trace.paints, presented=trace.presented, samples=trace.samples)))
        (tmp_path / 'summary.json').write_text(json.dumps(report, indent=2))

    try:
        start = time.monotonic()
        w._drop_folder(None, Gio.File.new_for_path(str(root)), 0, 0)
        wait_preview(w)
        w._confirm_import()
        wait_preview(w)
        w._open_in_framing()
        wait_preview(w)
        report['load_ms'] = round((time.monotonic() - start) * 1000)
        assert w._preview_size == (4592, 2584)
        assert w._preview_count() == count
        seek = w.timeline_editor.seek
        trace.measure('cold', lambda: seek(20), 20, w.inspector._active, timeout=5)
        for tool in ('color_drift', 'crop', 'stabilize', 'color_drift'):
            activate = w._rail_tool if tool in w.tool_rail.buttons else w._inspector_tool
            trace.measure('cold-' + tool, lambda: activate(tool), 20, tool)
            if tool == 'crop':
                rect = (300, 180, 3840, 2160)
                trace.measure('cold-crop-drag', lambda: w._set_crop(rect), 20, tool, rect)
                w._commit_project_from_ui()
        w._undo_project()
        report['undo_tick'] = w._preview_index
        checkpoint()
        w._select_edit_tool('crop')
        proxy_start = time.monotonic()
        report['proxy_ready'] = pump(lambda: bool(getattr(w, '_scrub_cache', None))
                                      and w._scrub_cache.ready(w._scrub_cache.active, 0, 51), 60)
        report['proxy_wait_ms'] = round((time.monotonic() - proxy_start) * 1000)
        checkpoint()
        for i in range(30):
            tick = i + 21
            trace.measure('step', lambda: seek(tick), tick, 'crop')
            tool = 'stabilize' if i % 2 else 'color_drift'
            activate = w._rail_tool if tool in w.tool_rail.buttons else w._inspector_tool
            trace.measure('tool', lambda: activate(tool), tick, tool)
            trace.measure('return', lambda: w._rail_tool('crop'), tick, 'crop')
            rect = (320 + 4 * i, 180, 3840, 2160)
            trace.measure('crop', lambda: w._set_crop(rect), tick, 'crop', rect)
        first = len(trace.paints)
        changes = 0
        def drag():
            nonlocal changes
            w._set_crop((320 + 2 * (changes % 150), 180, 3840, 2160))
            changes += 1
            return True
        drag_start = GLib.get_monotonic_time()
        source = GLib.timeout_add(17, drag)
        try:
            pump(lambda: False, 10)
        finally:
            GLib.source_remove(source)
        stop = len(trace.paints)
        frames = [(ts, value[4]) for ts, _, value in trace.paints[first:stop] if value[0] == (0, 50) and value[4]]
        distinct = [ts for i, (ts, rect) in enumerate(frames) if not i or rect != frames[i - 1][1]]
        report['drag'] = dict(changes=changes, draws=len(distinct), gap_ms=distribution(
            [(b - a) / 1000 for a, b in zip(distinct, distinct[1:])]))
        w._commit_project_from_ui()
        checkpoint()
        trace.measure('warp', lambda: w._select_edit_tool('warp'), 50, 'warp')
        from timelapse_maker.native import finished_pixel_settings
        expected = finished_pixel_settings(stage_settings(w._settings(), 'warp', output=True))
        def processed():
            # A settled crop may still have the previous tool's warm windows for the same clip.
            cache, memo = getattr(w, '_finished_cache', None), getattr(w, '_finished_memo', None)
            return (cache and memo and memo[0][0] == expected and not getattr(w, '_motion_source', None)
                    and memo[2] and not w._finished_pending and cache.active == w.active_ref
                    and cache.clip(w.active_ref).recipe.key == memo[2].key and cache.ready(w.active_ref, 20, 50))
        finished_start = time.monotonic()
        report['finished_within_60s'] = pump(processed, 60)
        # Keep the original one-minute observation and time the full cold analysis separately.
        report['finished_ready'] = report['finished_within_60s'] or pump(processed, max(60, count * .18))
        report['finished_wait_ms'] = round((time.monotonic() - finished_start) * 1000)
        for label in ('scrub', 'finished'):
            manager = getattr(w, '_' + label + '_cache', None)
            clip = manager.clip(w.active_ref) if manager else None
            if clip:
                status = manager.status(w.active_ref)
                report[label] = dict(state=status.state, frames=status.done, target=clip.target,
                                     disk_bytes=manager.disk_usage(), failed_windows=len(clip.failed),
                                     paused=manager.paused, pending=manager._pending[0] if manager._pending else None)
        report['finished_blocked'] = getattr(w, '_finished_blocked', None)
        report['proof_status'] = w.proof.status if hasattr(w, 'proof') else None
        checkpoint()
        if report['finished_ready']:
            for tick in range(20, 50):
                trace.measure('processed', lambda: seek(tick), tick, 'warp', finished=True)
        settle()
        # Multiple paints can reach the same refresh. Count only the last crop at each
        # compositor-confirmed presentation during the original ten-second gesture.
        visible = {}
        for _, frame, (key, tick, rail, inspector, rect, _) in trace.paints[first:stop]:
            stamp = trace.presented.get(frame)
            if (stamp and drag_start <= stamp < drag_start + 10_000_000 and key == (0, 50)
                    and tick == 50 and rail == inspector == 'crop' and rect):
                visible[stamp] = rect
        ordered = sorted(visible.items())
        shown = [t for i, (t, rect) in enumerate(ordered) if not i or rect != ordered[i-1][1]]
        bounds = [drag_start, *shown, drag_start + 10_000_000]
        report['drag'].update(presentations=len(visible), visible_changes=len(shown),
                              visible_fps=len(shown) / 10 if shown else None,
                              visible_gap_ms=distribution([(b - a) / 1000 for a, b in zip(bounds, bounds[1:])]) if shown else None)
    finally:
        report.update(trace.report())
        checkpoint()
        w._stop_background_work()
        w.destroy()
        settle()
        update_preferences(DEFAULTS)
    assert not trace.exceptions, trace.exceptions
