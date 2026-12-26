"""Supplemental 100-photo Wayland diagnostic, separate from the P0/P2 scorecard.

Run this file alone in the guarded camera harness. One pass compares immediate
submission after correct paint with at least 100 ms between input starts. Both
wait for the previous response. No redraws or clock frames are forced. The
42/50 ms cutoffs flag individual events for investigation, not acceptance.
"""
import json
import os
import time

from benchmarks.engine.live_workflow import GLib, distribution, pump, settle, shoot
from timelapse_maker.framing_pipeline import stage_settings
from timelapse_maker.native import finished_pixel_settings
from timelapse_maker.viewer import viewport


_BLOCKS = ((0, 'immediate'), (0, 'spaced'), (15, 'spaced'), (15, 'immediate'))
_PAN = (8, 16, 24, 32, 40, 48, 56, 64, 55, 46, 37, 28, 19, 10, 0)
_LIMITS = {'cached-step': 42, 'processed-step': 42, 'cached-pan': 50, 'processed-pan': 50, 'crop': 50}


class _Placement:
    """Observe the Result texture's GSK destination as well as Observer's photo identity."""
    def __init__(self, snapshot, record, window):
        self.snapshot, self.record, self.window = snapshot, record, window

    def __getattr__(self, name):
        return getattr(self.snapshot, name)

    @staticmethod
    def box(bounds):
        return bounds.get_x(), bounds.get_y(), bounds.get_width(), bounds.get_height()

    def append_texture(self, texture, bounds):
        rect = self.box(bounds)
        self.record.append(('texture', rect, rect))
        return self.snapshot.append_texture(texture, bounds)

    def append_node(self, node):
        # A camera lens profile draws the proxy into an inner snapshot. Only
        # accept that exact Output node containing the current photo's texture.
        w = self.window
        cached = w._warp_preview.nodes.get(w.output_area)
        if cached and cached[1] is node and cached[0][0] is w._preview_texture:
            _, _, sx, sy, tx, ty, *_ = cached[0]
            width, height = w._preview_size
            # The uncropped proxy's mesh can extend beyond its canvas. Keep
            # both to check movement even when a finished texture replaces it.
            self.record.append(('mesh', self.box(node.get_bounds()), (tx, ty, width * sx, height * sy)))
        return self.snapshot.append_node(node)


def _finished(w, expected):
    cache, memo = getattr(w, '_finished_cache', None), getattr(w, '_finished_memo', None)
    if not (cache and memo and memo[0][0] == expected and memo[2] and cache.active == w.active_ref
            and not w._finished_pending and not getattr(w, '_motion_source', None)):
        return False
    clip = cache.clip(w.active_ref)
    return bool(clip and clip.recipe and clip.recipe.key == memo[2].key and cache.ready(w.active_ref, 20, 50))


def _summarize(trace, rows):
    """Defer event accounting until the timed interactions have finished."""
    groups = {}
    for row in rows:
        start = row.pop('start')
        events = trace.events[row.pop('first'):row.pop('end')]
        # A background decode event can land between reading the list size and
        # Observer.measure recording the input on the main thread.
        event = next(e for e in events if e[1] == row['name'])
        depths = [event[-1] for event in events if event[-1] is not None]
        presented = trace.presented.get(row['frame'])
        row.update(input_us=start - trace.start, queue_at_input=event[-1], queue_peak=max(depths),
                   revision=event[6], generation=event[7],
                   misses=sum(e[1] == 'miss' for e in events),
                   finished_unavailable=sum(e[1] == 'fallback' for e in events),
                   present_ms=(presented - start) / 1000 if presented else None)
        groups.setdefault(row['name'], []).append(row)
    result = {}
    for name, group in groups.items():
        limit = _LIMITS[group[0]['action']]
        result[name] = dict(
            within_block_gap_ms=distribution([r['gap_ms'] for r in group if r['sample'] not in (1, 16)]),
            submit_ms=distribution([r['submit_ms'] for r in group]),
            queue_peak=distribution([r['queue_peak'] for r in group]),
            late_paint=[r['sample'] for r in group if r['paint_ms'] is None or r['paint_ms'] >= limit],
            late_present=[r['sample'] for r in group if r['present_ms'] is not None and r['present_ms'] >= limit],
            no_presentation=[r['sample'] for r in group if r['present_ms'] is None])
    return result


def test_edit_latency(tmp_path, monkeypatch):
    if not os.environ.get('PTM_REAL_PHOTOS') or not os.environ.get('PTM_TEST_RENDERER'):
        raise RuntimeError('Run in the guarded read-only camera harness.')
    deadline = time.monotonic() + 165

    def budget(maximum):
        remaining = deadline - time.monotonic()
        assert remaining > 0, 'Supplemental diagnostic exhausted its time budget.'
        return min(maximum, remaining)

    with shoot(tmp_path, monkeypatch, 100) as (w, trace, report):
        rows = []
        report.update(supplemental=True, interval_ms=100, diagnostic_cutoffs_ms=_LIMITS,
                      queue_definition='Observer events, still request pending plus worker running',
                      cache_lanes_definition='Outstanding current and prefetch read requests after submission',
                      order='Immediate first on samples 1–15, spaced first on 16–30')
        seek = w.timeline_editor.seek
        area = w.output_area
        prior = None

        def measure(action, cadence, sample, change, tick, rect=None):
            nonlocal prior
            name = action + '-' + cadence if sample else 'setup'
            processed = action.startswith('processed')
            if cadence == 'spaced' and prior is not None:
                pump(lambda: GLib.get_monotonic_time() >= prior + 100_000, budget(.1))
            submitted = None
            lanes = {}

            def submit():
                nonlocal submitted
                change()
                submitted = GLib.get_monotonic_time()
                for kind in ('scrub', 'finished'):
                    cache = getattr(w, f'_{kind}_cache', None)
                    lanes[kind] = len(cache._reads) if cache else 0

            first = len(trace.events)
            hit = trace.measure(name, submit, tick, 'warp' if processed else 'crop', rect,
                                timeout=budget(1.5 if sample else 5), finished=processed)
            start, paint = trace.samples[name][-1]
            if sample:
                rows.append(dict(name=name, action=action, sample=sample, tick=tick,
                                 start=start, first=first, end=len(trace.events), cache_lanes=lanes,
                                 gap_ms=(start - prior) / 1000 if prior else None,
                                 submit_ms=(submitted - start) / 1000,
                                 paint_ms=(paint[0] - start) / 1000 if paint else None,
                                 frame=paint[1] if paint else None))
            prior = start
            assert hit, f'No correct paint for {name} sample {sample} at tick {tick}.'
            assert w.is_active(), 'The benchmark window lost foreground focus.'
            return paint[1]

        def steps(action):
            for base, cadence in _BLOCKS:
                if w._preview_index != 20 + base:
                    measure(action, '', 0, lambda: seek(20 + base), 20 + base)
                for i in range(base, base + 15):
                    tick = 21 + i
                    measure(action, cadence, i + 1, lambda: seek(tick), tick)

        def pans(action):
            # Let the 150 ms coarse scrub mesh settle before measuring pans.
            settle()
            original = area._snapshot_func
            placements = {}

            def record(widget, snapshot, *args):
                boxes = placements[trace.clock.get_frame_counter()] = []
                original(widget, _Placement(snapshot, boxes, w), *args)

            with monkeypatch.context() as patch:
                patch.setattr(area, '_snapshot_func', record)
                frame = measure(action, '', 0, lambda: w._viewer_zoom(area, 2), 50)
                (kind, bounds, (x, y, width, height)), = placements[frame]
                origins = {kind: bounds}
                assert 0 < viewport(w, area).scale < 1 and x < -max(_PAN)
                w._viewer_pan_begin(area)
                for base, cadence in _BLOCKS:
                    for j, offset in enumerate(_PAN):
                        dx = -offset if base else offset
                        frame = measure(action, cadence, base + j + 1, lambda: w._viewer_pan(area, dx, 0), 50)
                        (kind, bounds, canvas), = placements[frame]
                        rows[-1].update(surface=kind, bounds=bounds, dx=dx)
                        # The keyed canvas and the actual GSK bounds must move
                        # together. A fresh paint in the old position cannot pass.
                        origin = origins.setdefault(kind, (bounds[0] - dx, *bounds[1:]))
                        for actual, expected in ((canvas, (x, y, width, height)), (bounds, origin)):
                            target = (expected[0] + dx, *expected[1:])
                            assert all(abs(a - b) < .1 for a, b in zip(actual, target)), (
                                action, cadence, base + j + 1, kind, actual, target)
            w._viewer_zoom(area, 'fit')
            settle()

        def crop(i):
            return 320 + 4 * i, 180, 3840, 2160

        try:
            assert w._select_edit_tool('crop')
            began = time.monotonic()
            w._scrub_fill()
            assert pump(lambda: bool(w._scrub_cache) and w._scrub_cache.ready(w.active_ref, 20, 50), budget(50))
            report['proxy_warm_ms'] = round((time.monotonic() - began) * 1000)
            settle()
            steps('cached-step')
            pans('cached-pan')
            for base, cadence in _BLOCKS:
                if w._crop_rect() != crop(base - 1):
                    measure('crop', '', 0, lambda: w._set_crop(crop(base - 1)), 50, crop(base - 1))
                for i in range(base, base + 15):
                    measure('crop', cadence, i + 1, lambda: w._set_crop(crop(i)), 50, crop(i))
            w._commit_project_from_ui()
            assert w._select_edit_tool('warp')
            expected = finished_pixel_settings(stage_settings(w._settings(), 'warp', output=True))
            assert expected.crop_enabled
            began = time.monotonic()
            assert pump(lambda: _finished(w, expected), budget(65)), 'The processed range did not warm.'
            report['processed_warm_ms'] = round((time.monotonic() - began) * 1000)
            steps('processed-step')
            pans('processed-pan')
            settle()
        finally:
            report['diagnostics'] = _summarize(trace, rows)
            (tmp_path / 'latency.json').write_text(json.dumps(rows, indent=2))
        assert len(rows) == 300 and all(len(trace.samples[tag]) == 30 for tag in report['diagnostics'])
