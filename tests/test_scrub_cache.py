"""Proxy media: viewer-sized decode plans; persistent per-clip JPEG windows built shown-clip-first within a disk budget."""
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

import timelapse_maker.scrub_cache as scrub
from timelapse_maker.scrub_cache import (ScrubManager, clear_proxies, decode_plan, proxy_coverage, proxy_names, proxy_plan,
                                         proxy_summary, proxy_usage, thumbnail_scale)


def test_decode_plan_snaps_to_jpeg_scales():
    photo = (4592, 2584)
    assert decode_plan(photo, [(730, 410)]) == (1148, 4)      # side-by-side viewer at 1080p
    assert decode_plan(photo, [(730, 410), (1500, 850)]) == (1280, 2)  # the larger viewer decides
    assert decode_plan(photo, [(4000, 2300)]) == (1280, 1)    # bigger than a 1/2 decode
    assert decode_plan(photo, [(300, 170)]) == (574, 8)
    assert decode_plan(photo, [(729, 410)]) == decode_plan(photo, [(735, 412)])  # small resizes keep the plan
    assert decode_plan(None, [(730, 410)]) == (1280, 1)
    assert decode_plan(photo, []) == (1280, 1)                # not mapped yet
    assert decode_plan((640, 480), [(730, 410)]) == (640, 1)  # small sources are never enlarged


def test_thumbnail_scale_covers_the_card():
    assert thumbnail_scale((4592, 2584), 220) == 8
    assert thumbnail_scale((1600, 900), 220) == 4
    assert thumbnail_scale((300, 200), 220) == 1
    assert thumbnail_scale(None, 220) == 1


def test_proxy_plan_keeps_a_1024_px_long_side():
    assert proxy_plan((4592, 2584)) == (1148, 4)
    assert proxy_plan((1600, 900)) == (1280, 1)
    assert proxy_plan((640, 480)) == (640, 1)
    assert proxy_plan(None) == proxy_plan((0, 0)) == (1280, 1)


class _Chunk:
    width, height, source_size = 16, 12, (4592, 2584)
    frame_bytes = 16 * 12 * 3
    indices = range(24)

    def __init__(self, start): self.start, self.closed = start, False
    def read(self, index): return bytes([(self.start + index) * 2 % 256]) * self.frame_bytes  # flat grey
    def close(self): self.closed = True


class _Runner:
    persistent = False
    def __init__(self):
        self.cancelled = False
        self._cancelled = SimpleNamespace(is_set=lambda: self.cancelled)
    def cancel(self): self.cancelled = True
    def close(self): pass


def _sequence(tmp_path, name, frames):
    folder = tmp_path / 'photos'; folder.mkdir(exist_ok=True)
    paths = tuple(folder / f'{name}{i:04}.jpg' for i in range(frames))
    for path in paths:
        if not path.exists(): path.write_bytes(b'x')
    return SimpleNamespace(frame_count=frames, directory=folder, suffix='.jpg', prefix=name, first_number=0, frames=paths)


def _raw_decode(data, width, height):
    if len(data) != width * height * 3:
        raise ValueError('Damaged proxy frame')
    return data


def test_proxy_frames_round_trip_through_jpeg():
    from gi.repository import GLib
    data = bytes([100]) * (16 * 12 * 3)
    try:
        jpeg = scrub._encode(data, 16, 12, 88)
    except GLib.Error as error:
        pytest.skip(f'GdkPixbuf cannot encode JPEG here: {error.message}')
    decoded = scrub._decode(jpeg, 16, 12)
    assert len(decoded) == len(data) and abs(decoded[0] - 100) <= 3 and abs(decoded[-1] - 100) <= 3


def _manager(tmp_path, monkeypatch, budget=lambda: 10**9, prepare=None, quality='medium', source=(4592, 2584)):
    built = []
    def default(sequence, start, root, runner, progress, indices, exposure, **sizing):
        built.append((sequence.prefix, start, sizing['decode_scale']))
        return _Chunk(start)
    monkeypatch.setattr(scrub, '_prepare_chunk', prepare or default)
    monkeypatch.setattr(scrub, '_source_size', lambda path: source)  # the header size guides the first estimate
    # Raw frames instead of JPEG: GdkPixbuf's glycin loaders cannot run in every sandbox (the CI `flatpak build`).
    monkeypatch.setattr(scrub, '_encode', lambda data, width, height, quality: bytes(data))
    monkeypatch.setattr(scrub, '_decode', _raw_decode)
    manager = ScrubManager(tmp_path / 'proxies', quality=quality, runner_factory=_Runner,
                           on_ready=lambda _m: None, disk_budget=budget)
    return manager, built


def _drain(manager):
    while manager.fill():
        manager._future.exception()
    manager._collect()


def _grey(hit, value):
    data, width, height, source = hit
    assert (width, height, source, len(data)) == (16, 12, (4592, 2584), 16 * 12 * 3)
    return abs(data[0] - value * 2) <= 3 and abs(data[-1] - value * 2) <= 3  # JPEG is lossy


def test_shown_clip_first_then_priority_order(tmp_path, monkeypatch):
    manager, built = _manager(tmp_path, monkeypatch)
    a, b, c = (_sequence(tmp_path, n, f) for n, f in (('A', 48), ('B', 100), ('C', 30)))
    try:
        manager.set_clips([('a', a), ('c', c), ('b', b)], 'b')
        assert manager.status('a').state == 'pending'   # fingerprinted on the builder thread
        manager.want('b', 50)
        _drain(manager)
        order = [(name, start) for name, start, _ in built]
        assert order[:5] == [('B', 40), ('B', 60), ('B', 20), ('B', 80), ('B', 0)]  # around the playhead
        assert [name for name, _ in order[5:]] == ['A', 'A', 'C', 'C']  # then the list order
        assert all(scale == 4 for *_, scale in built)
        assert manager.complete and manager.progress() == (178, 178)
        assert _grey(manager.frame('b', 53), 53)
        assert manager.status('c')[:3] == ('cached', 30, 30) and manager.ready('b', 0, 99) and manager.rate() > 0
        assert manager.clip('a').index_of(tmp_path / 'photos' / 'A0007.jpg') == 7
    finally:
        manager.close()
    assert not list((tmp_path / 'proxies').glob('scrub-*'))  # the scratch folder goes; proxies stay
    assert manager.disk_usage() == proxy_usage(tmp_path / 'proxies') > 0


def test_proxies_persist_until_a_photo_changes(tmp_path, monkeypatch):
    a = _sequence(tmp_path, 'A', 48)
    first, built = _manager(tmp_path, monkeypatch)
    first.set_clips([('a', a)], 'a'); _drain(first); first.close()
    assert len(built) == 2
    second, built = _manager(tmp_path, monkeypatch)
    try:
        second.set_clips([('a', a)], 'a'); _drain(second)
        assert built == [] and second.status('a').state == 'cached' and _grey(second.frame('a', 30), 30)
    finally:
        second.close()
    os.utime(a.frames[5], ns=(0, 10**9))
    third, built = _manager(tmp_path, monkeypatch)
    try:
        third.set_clips([('a', a)], 'a'); _drain(third)
        assert len(built) == 2 and len([p for p in (tmp_path / 'proxies').iterdir() if len(p.name) == 32]) == 2
    finally:
        third.close()
    other, built = _manager(tmp_path, monkeypatch, quality='high')  # another quality is another proxy
    try:
        other.set_clips([('a', a)], 'a'); _drain(other)
        assert len(built) == 2
    finally:
        other.close()


def test_budget_leaves_the_last_clips_out_but_the_shown_clip_builds(tmp_path, monkeypatch):
    a, b, c = (_sequence(tmp_path, n, 48) for n in 'ABC')
    probe, _ = _manager(tmp_path, monkeypatch)
    probe.set_clips([('a', a)], 'a'); _drain(probe); probe.close()
    clip_bytes = proxy_usage(tmp_path / 'proxies')
    assert clear_proxies(tmp_path / 'proxies') == clip_bytes and proxy_usage(tmp_path / 'proxies') == 0
    limit = [int(2.4 * clip_bytes)]
    manager, built = _manager(tmp_path, monkeypatch, budget=lambda: limit[0], source=(16, 12))
    try:
        manager.set_clips([('c', c), ('a', a), ('b', b)], 'c'); _drain(manager)
        assert [manager.status(r).state for r in 'cab'] == ['cached', 'cached', 'over_budget']
        assert manager.progress() == (96, 96)  # clips left out are not counted
        manager.set_clips([('c', c), ('a', a), ('b', b)], 'b'); _drain(manager)
        # The shown clip made room from the lowest-priority clip (a); c, above it, keeps its proxy.
        assert [manager.status(r).state for r in 'bca'] == ['cached', 'cached', 'over_budget']
        assert manager.disk_usage() <= limit[0]
        limit[0] = 0
        manager.set_clips([('c', c), ('a', a), ('b', b)], 'a'); _drain(manager)
        assert manager.status('a').state == 'over_budget'  # nothing at all fits
    finally:
        manager.close()


def test_stale_proxies_are_evicted_least_recently_used_first(tmp_path, monkeypatch):
    a, b, c = (_sequence(tmp_path, n, 24) for n in 'ABC')
    for name, sequence in (('a', a), ('b', b)):
        manager, _ = _manager(tmp_path, monkeypatch); manager.set_clips([(name, sequence)], name); _drain(manager)
        folder = manager.clip(name).directory; manager.close(); time.sleep(0.01)
        if name == 'a': old = folder
    size = proxy_usage(tmp_path / 'proxies')
    manager, built = _manager(tmp_path, monkeypatch, budget=lambda: size, source=(16, 12))
    try:
        manager.set_clips([('c', c)], 'c'); _drain(manager)
        assert built and not old.exists() and folder.exists()
    finally:
        manager.close()


def test_a_damaged_window_is_rebuilt(tmp_path, monkeypatch):
    a = _sequence(tmp_path, 'A', 48)
    manager, built = _manager(tmp_path, monkeypatch)
    manager.set_clips([('a', a)], 'a'); _drain(manager)
    window = manager.clip('a').directory / 'w000024.ptmproxy'
    manager.close()
    window.write_bytes(window.read_bytes()[:-10])  # truncated
    manager, built = _manager(tmp_path, monkeypatch)
    try:
        manager.set_clips([('a', a)], 'a'); _drain(manager)
        assert [start for _, start, _ in built] == [24]
        data = bytearray(window.read_bytes()); data[:8] = b'XXXXXXXX'; window.write_bytes(bytes(data))
        manager.clip('a').windows[24] = len(data)
        assert manager.frame('a', 30) is None and not manager.clip('a').cached(30)  # read failure: missing
        _drain(manager)
        assert [start for _, start, _ in built] == [24, 24] and _grey(manager.frame('a', 30), 30)
    finally:
        manager.close()


def test_clear_skips_proxies_a_live_manager_holds(tmp_path, monkeypatch):
    a, b = _sequence(tmp_path, 'A', 24), _sequence(tmp_path, 'B', 24)
    old, _ = _manager(tmp_path, monkeypatch); old.set_clips([('b', b)], 'b'); _drain(old); old.close()
    manager, _ = _manager(tmp_path, monkeypatch)
    try:
        manager.set_clips([('a', a)], 'a'); _drain(manager)
        held = manager.clip('a').directory
        assert clear_proxies(tmp_path / 'proxies') > 0 and held.exists() and proxy_usage(tmp_path / 'proxies') > 0
    finally:
        manager.close()
    assert clear_proxies(tmp_path / 'proxies') > 0 and proxy_usage(tmp_path / 'proxies') == 0


def test_cancelled_build_is_retried_and_failed_reduced_decode_falls_back(tmp_path, monkeypatch):
    calls = []
    def prepare(sequence, start, root, runner, progress, indices, exposure, **sizing):
        calls.append(sizing['decode_scale'])
        if len(calls) == 1:
            runner.cancel()
            raise ValueError('preview_decode_workers=2\ndecode_lowres=2')  # worker log text, no "cancel"
        if len(calls) == 2:
            raise ValueError('reduced decode produced unexpected dimensions')
        return _Chunk(start)
    manager, _ = _manager(tmp_path, monkeypatch, prepare=prepare)
    try:
        manager.set_clips([('a', _sequence(tmp_path, 'A', 10))], 'a')
        _drain(manager)
        assert calls == [4, 4, 1] and not manager.clip('a').failed and _grey(manager.frame('a', 3), 3)
    finally:
        manager.close()


def test_pause_cancels_and_removed_clips_release_their_lock(tmp_path, monkeypatch):
    manager, built = _manager(tmp_path, monkeypatch)
    try:
        manager.set_clips([('a', _sequence(tmp_path, 'A', 30))], 'a')
        _drain(manager)
        clip = manager.clip('a'); clip.windows.pop(0)
        runner = _Runner()
        manager._future, manager._pending, manager._runner = SimpleNamespace(done=lambda: False), ('build', 'a', 0, clip), runner
        assert manager.building('a', 3) and manager.status('a').state == 'caching'
        manager.want('a', 25)
        assert runner.cancelled
        manager._future = None
        manager.pause()
        assert not manager.fill()
        manager.resume(); _drain(manager)
        manager.set_clips([], None)
        assert clip.lease is None and not manager.clips
        assert clear_proxies(tmp_path / 'proxies') > 0  # no longer held
    finally:
        manager.close()


def test_abandoned_folders_are_removed_but_live_ones_kept(tmp_path, monkeypatch):
    root = tmp_path / 'proxies'; root.mkdir()
    abandoned = root / 'scrub-old'; abandoned.mkdir(); (abandoned / '.lock').write_text('')
    os.utime(abandoned, (time.time() - 3600, time.time() - 3600))
    live, _ = _manager(tmp_path, monkeypatch)
    live._executor.submit(lambda: None).result()  # cleanup runs on the builder thread
    assert not abandoned.exists()
    os.utime(live.directory.name, (time.time() - 3600, time.time() - 3600))
    other, _ = _manager(tmp_path, monkeypatch)
    try:
        other._executor.submit(lambda: None).result()
        assert Path(live.directory.name).exists()
    finally:
        other.close(); live.close()


def test_failed_window_skipped_stale_window_dropped_and_outside_output_last(tmp_path, monkeypatch):
    built = []
    def prepare(sequence, start, root, runner, progress, indices, exposure, **sizing):
        built.append((sequence.prefix, start))
        if (sequence.prefix, start) == ('A', 24) and sizing['decode_scale'] == 1:
            raise ValueError('corrupt frame')
        return _Chunk(start)
    manager, _ = _manager(tmp_path, monkeypatch, prepare=prepare)
    try:
        a = _sequence(tmp_path, 'A', 48)
        manager.set_clips([('a', a)], 'a')
        manager.fill(); manager._future.exception(); manager.fill(); manager._future.exception(); manager._collect()
        manager.clip('a').decode_scale = 1
        _drain(manager)
        assert manager.clip('a').failed == {24} and list(manager.clip('a').windows) == [0]  # only that window
        assert manager.status('a').state == 'cached'  # failed only if nothing builds
        # A clip replaced while its window is built does not receive the old frames.
        b = _sequence(tmp_path, 'B', 48)
        manager.set_clips([('b', b)], 'b')
        while manager.fill() and manager._pending[0] != 'build':
            manager._future.exception()
        manager._future.exception()
        manager.set_clips([('b', _sequence(tmp_path, 'B', 47))], 'b')
        manager._collect()
        assert not manager.clip('b').windows
        # Windows outside the output (trimmed) are built last.
        c = _sequence(tmp_path, 'C', 96)
        manager.set_clips([('c', c)], 'c', used={'c': (0, 30)})
        ranks = manager.clip('c').window_ranks()
        assert ranks[0] < ranks[24] < ranks[48] and ranks[72] > ranks[24]
    finally:
        manager.close()


def test_peek_reads_without_moving_the_fill_target(tmp_path, monkeypatch):
    manager, _ = _manager(tmp_path, monkeypatch)
    try:
        manager.set_clips([('a', _sequence(tmp_path, 'A', 48))], 'a')
        _drain(manager)
        assert _grey(manager.peek('a', 30), 30) and manager.clip('a').target == 0
        manager.focus('a', 40)
        assert manager.clip('a').target == 40
        assert manager.peek('missing', 1) is None
    finally:
        manager.close()


def test_evicting_a_folder_that_is_already_gone_counts_as_freed(tmp_path):
    gone = tmp_path / 'proxies' / ('0' * 32)
    assert scrub._evict([gone]) == [(gone.name, True)]  # not "held by another instance"


def test_status_follows_the_build_queue_without_flickering(tmp_path, monkeypatch):
    manager, _ = _manager(tmp_path, monkeypatch)
    try:
        manager.set_clips([('a', _sequence(tmp_path, 'A', 48)), ('b', _sequence(tmp_path, 'B', 48))], 'a')
        assert manager.fill(); manager._future.exception(); manager._collect()   # fingerprints first
        while manager.clip('a').directory is None or manager.clip('b').directory is None:
            assert manager.fill(); manager._future.exception(); manager._collect()
        # Between two windows nothing runs, yet the shown clip is still the one caching, and B waits second.
        assert manager.status('a')[:1] == ('caching',) and manager.status('a').position == 1
        assert manager.status('b').state == 'queued' and manager.status('b').position == 2
        _drain(manager)
        assert manager.status('a').state == manager.status('b').state == 'cached' and manager.queue() == []
    finally:
        manager.close()


def test_coverage_counts_missing_frames_and_keep_spares_named_proxies(tmp_path, monkeypatch):
    a, b = _sequence(tmp_path, 'A', 48), _sequence(tmp_path, 'B', 30)
    root = tmp_path / 'proxies'
    monkeypatch.setattr(scrub, '_source_size', lambda path: (4592, 2584))
    nothing = proxy_coverage(root, [a, b], 'medium')
    side = proxy_plan((4592, 2584))[0]
    assert nothing[:3] == (2, 2, 78) and nothing.bytes == round(side * (2584 * side / 4592) / 2 * 78)  # header, 4 bits/px
    manager, _ = _manager(tmp_path, monkeypatch)
    manager.set_clips([('a', a)], 'a'); _drain(manager); manager.close()
    partly = proxy_coverage(root, [a, b], 'medium')
    per_frame = proxy_usage(root) / 48
    assert partly[:3] == (1, 2, 30) and abs(partly.bytes - per_frame * 30) <= per_frame  # built windows guide it
    assert partly.ready == (0,)
    assert proxy_coverage(root, [a], 'medium')[:3] == (0, 1, 0)
    assert proxy_coverage(root, [a], 'high')[:3] == (1, 1, 48)  # another quality is another proxy
    manager, _ = _manager(tmp_path, monkeypatch)
    manager.set_clips([('b', b)], 'b'); _drain(manager); manager.close()
    assert proxy_summary(root)[1] == 2
    kept = proxy_names([a], 'medium')
    assert clear_proxies(root, keep=kept) > 0
    assert {p.name for p in root.iterdir() if len(p.name) == 32} == kept
    assert proxy_coverage(root, [a, b], 'medium')[:3] == (1, 2, 30)


def test_recipe_key_names_its_own_folder_and_plain_proxies_keep_theirs(tmp_path):
    import hashlib, json
    a = _sequence(tmp_path, 'A', 3)
    digest = hashlib.sha256(json.dumps([scrub.FORMAT, 88, str(a.directory), a.suffix]).encode())
    for path in a.frames:
        stat = path.stat(); digest.update(f'{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}\n'.encode())
    plain = scrub._fingerprint(a, 88)
    assert plain == scrub._fingerprint(a, 88, None) == digest.hexdigest()[:32]   # existing proxies stay valid
    assert len({plain, scrub._fingerprint(a, 88, 'crop=1'), scrub._fingerprint(a, 88, 'crop=2')}) == 3


def test_recipe_plan_and_command_hook_reach_the_build_and_a_new_key_replaces_the_clip(tmp_path, monkeypatch):
    calls = []
    def prepare(sequence, start, root, runner, progress, indices, exposure, **sizing):
        hook = sizing.get('command_hook')
        calls.append((sizing['max_size'], sizing['decode_scale'], hook and hook(['cache'], start)))
        return _Chunk(start)
    manager, _ = _manager(tmp_path, monkeypatch, prepare=prepare)
    a = _sequence(tmp_path, 'A', 48)
    recipe = lambda key: scrub.Recipe(key, (640, 2), lambda command, start: [*command, key, start])
    try:
        manager.set_clips([('a', a)], 'a', recipes={'a': recipe('k1')})
        clip = manager.clip('a')
        assert clip.recipe.key == 'k1'
        _drain(manager)
        assert sorted(calls) == [(640, 2, ['cache', 'k1', 0]), (640, 2, ['cache', 'k1', 24])]   # plan beats proxy_plan
        assert clip.directory.name == scrub._fingerprint(a, scrub.QUALITY['medium'], 'k1')
        manager.set_clips([('a', a)], 'a', recipes={'a': recipe('k1')})
        assert manager.clip('a') is clip                                    # same key: kept
        manager.set_clips([('a', a)], 'a', recipes={'a': recipe('k2')})
        assert manager.clip('a') is not clip and clip.lease is None         # new key: replaced
        assert clip.directory.name in manager._stale                        # old folder left for LRU eviction
        calls.clear(); _drain(manager)
        assert sorted(calls) == [(640, 2, ['cache', 'k2', 0]), (640, 2, ['cache', 'k2', 24])]
        manager.set_clips([('a', a)], 'a')                                  # no recipe: the plain proxy again
        calls.clear(); _drain(manager)
        assert sorted(calls) == [(1148, 4, None), (1148, 4, None)]
    finally:
        manager.close()


def test_recipe_clip_estimates_without_the_source_aspect_until_built(tmp_path, monkeypatch):
    a = _sequence(tmp_path, 'A', 24)
    monkeypatch.setattr(scrub, '_source_size', lambda path: (4592, 2584))
    plain = scrub._prepare(tmp_path, a, 88)
    cropped = scrub._prepare(tmp_path, a, 88, scrub.Recipe('crop', (640, 2), lambda c, s: c))
    try:
        assert plain['size'] == (1148, 646) and cropped['size'] == (640, 640) and cropped['plan'] == (640, 2)
    finally:
        os.close(plain['lease']); os.close(cropped['lease'])


def test_prepare_chunk_runs_the_hooked_command(tmp_path, monkeypatch):
    import threading
    from timelapse_maker import playback
    from timelapse_maker.engine import Sequence
    monkeypatch.setattr(playback, 'playback_cache_command', lambda chunk, path, indices=None, **sizing: ['cache', chunk.first_number])
    ran = []
    class Runner:
        _cancelled = threading.Event()
        def run(self, command, count, on_progress=None, on_log=None):
            ran.append(command); on_log('stop'); return 1
    sequence = Sequence(tmp_path, 'A', '.jpg', 10, 4, tuple(tmp_path / f'A{i:04}.jpg' for i in range(48)))
    for path in sequence.frames: path.write_bytes(b'x')
    with pytest.raises(ValueError, match='stop'):   # the fake worker fails after recording what it was given
        playback._prepare_chunk(sequence, 24, tmp_path, Runner(), command_hook=lambda command, start: [*command, 'hooked', start])
    assert ran == [['cache', 34, 'hooked', 24]]


def test_render_budget_is_half_the_space_above_the_reserves(tmp_path, monkeypatch):
    from collections import namedtuple
    from timelapse_maker import scrub_cache
    GIB = 1024**3
    usage = namedtuple('usage', 'total used free')
    monkeypatch.setattr(scrub_cache.shutil, 'disk_usage', lambda _p: usage(500 * GIB, 300 * GIB, 200 * GIB))
    root = tmp_path / 'not' / 'yet' / 'there'   # measured on the nearest existing folder
    keep = 50 * GIB + 5 * GIB                     # 10 % of 500 GiB beats 20 GiB, plus the export reserve
    assert scrub_cache.render_budget(root) == (200 * GIB - keep) // 2
    assert scrub_cache.render_budget(root, used=10 * GIB) == (210 * GIB - keep) // 2   # its own bytes count as available
    assert scrub_cache.render_budget(root, cap_gib=3) == 3 * GIB
    monkeypatch.setattr(scrub_cache.shutil, 'disk_usage', lambda _p: usage(100 * GIB, 90 * GIB, 10 * GIB))
    assert scrub_cache.render_budget(root) == 0   # a nearly full disk renders nothing


def test_failed_gpu_window_is_rendered_again_through_the_recipe_fallback(tmp_path, monkeypatch):
    state = {'backend': 'cuda'}
    seen = []
    def prepare(sequence, start, root, runner, progress, indices, exposure, **sizing):
        command = sizing['command_hook'](['cache'], start)
        seen.append(command[-1])
        if command[-1] == 'cuda':
            raise ValueError('CUDA out of memory')
        return _Chunk(start)
    def fallback():
        if state['backend'] == 'cpu': return False
        state['backend'] = 'cpu'; return True
    manager, _ = _manager(tmp_path, monkeypatch, prepare=prepare)
    recipe = scrub.Recipe('k', (640, 2), lambda command, start: [*command, state['backend']], fallback)
    try:
        manager.set_clips([('a', _sequence(tmp_path, 'A', 10))], 'a', recipes={'a': recipe})
        _drain(manager)
        clip = manager.clip('a')
        assert seen == ['cuda', 'cpu'] and not clip.failed and list(clip.windows) == [0]
    finally:
        manager.close()

