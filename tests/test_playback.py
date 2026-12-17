import os
from pathlib import Path
import tempfile

import pytest

from timelapse_maker.engine import find_sequences
from timelapse_maker.native import playback_cache_command, still_preview_command
from timelapse_maker.playback import HEADER, PlaybackCache, prepare_playback
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels, _profiled_png, _matrix_icc


@pytest.mark.parametrize('count', [1, 23, 24, 25, 47, 48, 49, 115, 2600])
def test_playback_windows_cover_every_frame_without_a_short_tail(count):
    from timelapse_maker.playback import _chunk_bounds, CHUNK_FRAMES
    windows = []
    for index in range(count):
        start, end = _chunk_bounds(count, index)
        assert start <= index < end <= count
        if not windows or windows[-1] != (start, end):
            assert start == (windows[-1][1] if windows else 0)
            windows.append((start, end))
    assert windows[-1][1] == count
    sizes = [end - start for start, end in windows]
    assert max(sizes) <= CHUNK_FRAMES
    assert max(sizes) - min(sizes) <= 1


def test_balanced_tail_prefetches_start_with_only_two_windows(native_binary, tmp_path, monkeypatch):
    from timelapse_maker import playback
    image = pytest.importorskip('PIL.Image')
    budget = 2 * (HEADER.size + playback.CHUNK_FRAMES * 16 * 12 * 3)
    monkeypatch.setattr(playback, 'CACHE_MAX_BYTES', budget)
    source = tmp_path / 'source'; source.mkdir()
    for index in range(49):
        image.new('RGB', (16, 12), (index * 4, 40, 60)).save(source / f'A{index:02}.png')
    sequence = find_sequences(source)[0]
    built = []
    original = playback._prepare_chunk
    def prepare(sequence, start, root, runner, progress=None, indices=None, exposure=None):
        built.append(start)
        return original(sequence, start, root, runner, progress, indices, exposure)
    monkeypatch.setattr(playback, '_prepare_chunk', prepare)
    cache = prepare_playback(sequence, tmp_path / 'cache', FFmpegRunner(), start_index=48)
    try:
        assert cache._slots == 2
        assert list(cache._chunks) == [33]
        cache.read(33)
        assert cache._pending == 0
        cache._future.result(timeout=10)
        for index in (*range(34, 49), 0, 1):
            data = cache.read(index)
            assert all(abs(a - b) <= 1 for a, b in zip(data[:3], (index * 4, 40, 60)))
            assert data == data[:3] * (16 * 12)
            assert len(cache._chunks) + (cache._future is not None) <= 2
        assert built.count(0) == 1
    finally:
        folder = Path(cache.directory.name)
        cache.close()
    assert not folder.exists()


def test_native_playback_random_access_matches_managed_stills(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'source'; source.mkdir()
    ramp = np.arange(256 * 256, dtype=np.uint16).reshape(256, 256)
    profile = _matrix_icc(False)
    for index in range(3):
        rgb = np.stack([ramp, np.roll(ramp, index * 20, axis=1), np.flip(ramp, 0)], axis=-1)
        _profiled_png(source / f'A{index:03}.png', rgb, profile)
    sequence = find_sequences(source)[0]
    cache = prepare_playback(sequence, tmp_path / 'cache', FFmpegRunner())
    try:
        assert cache.source_size == (256, 256)
        assert os.fstat(cache.fd).st_size == HEADER.size + 3 * 256 * 256 * 3
        for index in (2, 0, 1):
            output = tmp_path / 'still.png'
            assert FFmpegRunner().run(still_preview_command(sequence.frames[index], output)) == 0
            expected = (pixels(output, 256, 256)[0] >> 8).astype('uint8').tobytes()
            assert cache.read(index) == expected
            assert cache.index_of(sequence.frames[index]) == index
        assert cache.index_of(source / 'B000.png') is None
        with pytest.raises(ValueError): cache.read(-1)
        with pytest.raises(ValueError): cache.read(3)
    finally:
        folder = Path(cache.directory.name)
        cache.close()
    assert not folder.exists()


def test_native_playback_disk_budget_preserves_previous_cache(native_binary, tmp_path):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    for index in range(2): image.new('RGB', (512, 512), (20, 40, 60)).save(source / f'A{index}.png')
    sequence = find_sequences(source)[0]
    output = tmp_path / 'previous.ptmcache'; output.write_bytes(b'previous')
    logs = []
    assert FFmpegRunner().run(playback_cache_command(sequence, output, 1), on_log=logs.append) != 0
    assert 'disk budget' in ''.join(logs)
    assert output.read_bytes() == b'previous'
    assert not list(tmp_path.glob('.ptm-job-*'))
    original = sequence.frames[0].read_bytes()
    assert FFmpegRunner().run(playback_cache_command(sequence, sequence.frames[0])) != 0
    assert sequence.frames[0].read_bytes() == original


def test_cancel_preparation_removes_partial_cache(native_binary, tmp_path):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    image.new('RGB', (1000, 600), (20, 40, 60)).save(source / 'A00.png')
    for index in range(1, 20): os.link(source / 'A00.png', source / f'A{index:02}.png')
    runner = FFmpegRunner()
    with pytest.raises(ValueError):
        prepare_playback(find_sequences(source)[0], tmp_path / 'cache', runner,
                         lambda *_: runner.cancel())
    assert not list((tmp_path / 'cache/playback').glob('session-*'))


def test_cache_rejects_truncation_and_source_mutation(tmp_path, monkeypatch):
    source = tmp_path / 'source'; source.mkdir(); (source / 'A0.png').write_bytes(b'source')
    sequence = find_sequences(source)[0]
    directory = tempfile.TemporaryDirectory(dir=tmp_path)
    (Path(directory.name) / 'frames.ptmcache').write_bytes(HEADER.pack(b'PTMCACHE', 1, 2, 2, 2, 2, 1))
    with pytest.raises(ValueError, match='incomplete'): PlaybackCache(directory, sequence)
    assert not Path(directory.name).exists()
    class MutatingRunner:
        _cancelled = __import__('threading').Event()
        def run(self, *args, **kwargs):
            sequence.frames[0].write_bytes(b'changed-source')
            return 0
    monkeypatch.setattr('timelapse_maker.playback.playback_cache_command', lambda *_, **__: [])
    with pytest.raises(ValueError, match='changed'):
        prepare_playback(sequence, tmp_path / 'cache', MutatingRunner())
    assert not list((tmp_path / 'cache/playback').glob('session-*'))


def test_cache_lease_protects_active_cache_and_reclaims_abandoned_session(native_binary, tmp_path):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    image.new('RGB', (16, 12)).save(source / 'A0.png')
    sequence = find_sequences(source)[0]
    root = tmp_path / 'cache'
    cache = prepare_playback(sequence, root, FFmpegRunner())
    try:
        assert cache._slots <= 128
        with pytest.raises(ValueError, match='in use'):
            prepare_playback(sequence, root, FFmpegRunner())
        assert len(cache.read(0)) == 16 * 12 * 3
    finally:
        cache.close()
    abandoned = root / 'playback/session-abandoned'; abandoned.mkdir()
    (abandoned / 'partial.ptmcache').write_bytes(b'partial')
    cache = prepare_playback(sequence, root, FFmpegRunner())
    try:
        assert not abandoned.exists()
    finally:
        cache.close()


def test_window_eviction_and_seek_exceed_total_disk_budget(native_binary, tmp_path, monkeypatch):
    from timelapse_maker import playback
    image = pytest.importorskip('PIL.Image')
    monkeypatch.setattr(playback, 'CHUNK_FRAMES', 2)
    budget = 2 * (HEADER.size + 2 * 16 * 12 * 3)
    monkeypatch.setattr(playback, 'CACHE_MAX_BYTES', budget)
    source = tmp_path / 'source'; source.mkdir()
    for index in range(10):
        image.new('RGB', (16, 12), (index * 20, 40, 60)).save(source / f'A{index:02}.png')
    seq = find_sequences(source)[0]
    cache = prepare_playback(seq, tmp_path / 'cache', FFmpegRunner(), start_index=8)
    try:
        assert cache.sequence.frame_count == 10
        for index in (8, 9, 0, 2, 6, 1, 9):
            data = cache.read(index)
            assert all(abs(actual - expected) <= 1 for actual, expected in zip(data[:3], (index * 20, 40, 60)))
            assert data == data[:3] * (16 * 12)
            files = list(Path(cache.directory.name).rglob('*'))
            total = 0
            for path in files:
                try:
                    if path.is_file(): total += path.stat().st_size
                except FileNotFoundError: pass  # The builder atomically publishes its file.
            assert total <= budget
        assert cache.index_of(seq.frames[9]) == 9
    finally:
        cache.close()
    assert cache.fd is None and not Path(cache.directory.name).exists()
    with pytest.raises(ValueError, match='closed'): cache.read(0)


def test_close_cancels_background_window_and_releases_lease(native_binary, tmp_path, monkeypatch):
    import threading
    import time
    from timelapse_maker import playback
    image = pytest.importorskip('PIL.Image')
    monkeypatch.setattr(playback, 'CHUNK_FRAMES', 2)
    source = tmp_path / 'source'; source.mkdir()
    for index in range(4): image.new('RGB', (16, 12)).save(source / f'A{index}.png')
    sequence = find_sequences(source)[0]
    root = tmp_path / 'cache'
    cache = prepare_playback(sequence, root, FFmpegRunner())
    entered = threading.Event()
    original = playback._prepare_chunk
    def blocked(sequence, start, root, runner, progress=None, indices=None, exposure=None):
        entered.set()
        assert runner._cancelled.wait(2)
        raise ValueError('cancelled')
    monkeypatch.setattr(playback, '_prepare_chunk', blocked)
    try:
        cache.read(0)
        assert entered.wait(1)
    finally:
        begin = time.monotonic(); cache.close()
    assert time.monotonic() - begin < 1
    assert not Path(cache.directory.name).exists()
    monkeypatch.setattr(playback, '_prepare_chunk', original)
    prepare_playback(sequence, root, FFmpegRunner()).close()


@pytest.mark.parametrize('corrected', [False, True])
@pytest.mark.parametrize('indices', [None, (1, 3, 4)])
@pytest.mark.parametrize('mode,subsampling,progressive', [
    ('RGB', 0, False), ('RGB', 1, False), ('RGB', 2, False),
    ('RGB', 2, True), ('L', 0, False), ('L', 0, True),
])
def test_parallel_jpeg_decode_matches_serial_managed_pixels(native_binary, tmp_path, mode, subsampling, progressive, indices, corrected):
    np = pytest.importorskip('numpy')
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    rng = np.random.default_rng(817)
    profile = _matrix_icc(mode == 'L')
    shape = (513, 1315) if corrected else (193, 259)
    shape = (*shape, 3) if mode == 'RGB' else shape
    for i in range(5):
        image.fromarray(rng.integers(0, 256, shape, dtype=np.uint8)).save(
            source / f'A{i:03}.jpg', quality=97, subsampling=subsampling,
            progressive=progressive, icc_profile=profile)
    seq = find_sequences(source)[0]
    directory = tempfile.TemporaryDirectory(dir=tmp_path)
    output = Path(directory.name) / 'frames.ptmcache'
    logs = []
    command = playback_cache_command(seq, output, indices=indices)
    if corrected:
        from timelapse_maker.deflicker import HEADER as EXP_HEADER, GAIN, with_exposure
        curve=tmp_path/'exposure.ptm'
        curve.write_bytes(EXP_HEADER.pack(b'PTMEXPO1',5,8)+b''.join(GAIN.pack(v) for v in (-.7,.3,0,1,-1)))
        command=with_exposure(command,curve)
    assert FFmpegRunner().run(command, on_log=logs.append) == 0
    assert 'preview_decode_workers=2' in '\n'.join(logs)
    cache = PlaybackCache(directory, seq, indices=indices)
    try:
        for i in ((4, 0, 3, 1, 2) if indices is None else reversed(indices)):
            still = tmp_path / 'still.png'
            command=still_preview_command(seq.frames[i], still)
            if corrected: command=with_exposure(command,curve,start=i)
            assert FFmpegRunner().run(command) == 0
            expected = (pixels(still, cache.width, cache.height)[0] >> 8).astype('uint8').tobytes()
            assert cache.read(i) == expected
    finally:
        cache.close()


@pytest.mark.parametrize('corrected', [False, True])
@pytest.mark.parametrize('indices', [None, (0, 1, 3, 6)])
@pytest.mark.parametrize('failure', ['corrupt', 'missing', 'geometry', 'profile', 'cancel'])
def test_parallel_decode_failure_preserves_destination(native_binary, tmp_path, failure, indices, corrected):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    profile = _matrix_icc(False)
    for i in range(7):
        image.new('RGB', (640, 480), (i * 20, 40, 60)).save(source / f'A{i}.jpg', icc_profile=profile)
    seq = find_sequences(source)[0]
    if failure == 'corrupt': seq.frames[1].write_bytes(b'corrupt JPEG')
    elif failure == 'missing': seq.frames[-1].unlink()
    elif failure == 'geometry': image.new('RGB', (642, 480)).save(seq.frames[3], icc_profile=profile)
    elif failure == 'profile': image.new('RGB', (640, 480)).save(seq.frames[1])
    output = tmp_path / 'previous.cache'; output.write_bytes(b'previous')
    runner = FFmpegRunner(); logs = []
    progress = (lambda *_: runner.cancel()) if failure == 'cancel' else None
    command=playback_cache_command(seq, output, indices=indices)
    if corrected:
        from timelapse_maker.deflicker import HEADER as EXP_HEADER, GAIN, with_exposure
        curve=tmp_path/'exposure.ptm';curve.write_bytes(EXP_HEADER.pack(b'PTMEXPO1',7,8)+GAIN.pack(.5)*7)
        command=with_exposure(command,curve)
    assert runner.run(command, seq.frame_count,
                      on_progress=progress, on_log=logs.append) != 0
    assert 'preview_decode_workers=2' in '\n'.join(logs)
    assert output.read_bytes() == b'previous'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_trimmed_domain_balances_loop_windows_without_extra_slots(native_binary, tmp_path, monkeypatch):
    from timelapse_maker import playback
    from timelapse_maker.engine import RenderSettings, trimmed_sequence
    image = pytest.importorskip('PIL.Image')
    monkeypatch.setattr(playback, 'CACHE_MAX_BYTES', 2 * (HEADER.size + playback.CHUNK_FRAMES * 16 * 12 * 3))
    source = tmp_path / 'source'; source.mkdir()
    for i in range(115):
        image.new('RGB', (16, 12), (i * 2, 40, 60)).save(source / f'A{i:03}.png')
    sequence = trimmed_sequence(find_sequences(source)[0], RenderSettings(trim_start=11, trim_end=86))
    built = []; original = playback._prepare_chunk
    def prepare(sequence, start, root, runner, progress=None, indices=None, exposure=None):
        built.append(start)
        return original(sequence, start, root, runner, progress, indices, exposure)
    monkeypatch.setattr(playback, '_prepare_chunk', prepare)
    cache = prepare_playback(sequence, tmp_path / 'cache', FFmpegRunner(), start_index=57)
    try:
        cache.read(57)
        assert cache._pending == 0
        cache._future.result(timeout=10)
        for i in (*range(58, 76), *([75] * 24), 0, 1):
            data = cache.read(i)
            assert abs(data[0] - (i + 11) * 2) <= 1
            assert len(cache._chunks) + (cache._future is not None) <= 2
        assert built.count(0) == 1
        assert cache.index_of(source / 'A011.png') == 0
        assert cache.index_of(source / 'A087.png') is None
        assert all(playback._chunk_bounds(76, i)[1] - playback._chunk_bounds(76, i)[0] == 19 for i in range(76))
    finally:
        cache.close()


@pytest.mark.parametrize('speed,preset', [(0.5, 'linear'), (2, 'linear'), (8, 'linear'), (2, 'ease_in_out')])
@pytest.mark.parametrize('count', [1, 49, 115])
def test_sparse_window_selection_matches_output_clock(speed, preset, count):
    from timelapse_maker.engine import TimingMap, RenderSettings
    from timelapse_maker.playback import _window_indices, _chunk_bounds
    timing = TimingMap(RenderSettings(trim_start=3, trim_end=count+2, retime_enabled=True,
                                     retime_speed=speed, retime_preset=preset, hold_seconds=1), count+7)
    wanted = {timing.source_index(i) - 3 for i in range(timing.output_frames)}
    selected = set()
    start = 0
    while start < count:
        _, end = _chunk_bounds(count, start)
        selected.update(start + i for i in _window_indices(timing, start, end))
        start = end
    assert selected == wanted


def test_sparse_retime_windows_skip_empty_windows_and_upgrade_after_edits(native_binary, tmp_path, monkeypatch):
    from timelapse_maker import playback
    from timelapse_maker.engine import TimingMap, RenderSettings, trimmed_sequence
    image = pytest.importorskip('PIL.Image')
    monkeypatch.setattr(playback, 'CHUNK_FRAMES', 2)
    budget = 2 * (HEADER.size + 2 * 16 * 12 * 3)
    monkeypatch.setattr(playback, 'CACHE_MAX_BYTES', budget)
    source = tmp_path / 'source'; source.mkdir()
    for i in range(27):
        image.new('RGB', (16, 12), (i * 8, 40, 60)).save(source / f'A{i:02}.png')
    sequence = find_sequences(source)[0]
    settings = RenderSettings(trim_start=3, trim_end=22, retime_enabled=True, retime_speed=8, hold_seconds=.1)
    timing = TimingMap(settings, sequence.frame_count)
    trimmed = trimmed_sequence(sequence, settings)
    indices = [timing.source_index(i) - 3 for i in range(timing.output_frames)]
    cache = prepare_playback(trimmed, tmp_path / 'cache', FFmpegRunner(), start_index=indices[0], timing=timing)
    try:
        assert len(next(iter(cache._chunks.values())).indices) == 1
        for index in indices * 2:
            assert abs(cache.read(index)[0] - (index + 3) * 8) <= 1
            assert len(cache._chunks) + (cache._future is not None) <= 2
        cache.timing = None
        for index in (indices[-1] - 1, 0, *range(20)):
            assert abs(cache.read(index)[0] - (index + 3) * 8) <= 1
            assert len(cache._chunks) + (cache._future is not None) <= 2
    finally:
        cache.close()
    assert not list((tmp_path / 'cache/playback').glob('session-*'))


@pytest.mark.parametrize('indices', ['', '0,0', '2,1', '-1', '+1', ' 1', '0,,2', '0,', '3', ','])
def test_native_rejects_invalid_preview_selection_without_touching_output(native_binary, tmp_path, indices):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    for i in range(3): image.new('RGB', (16, 12)).save(source / f'A{i}.png')
    sequence = find_sequences(source)[0]
    output = tmp_path / 'previous.cache'; output.write_bytes(b'previous')
    command = playback_cache_command(sequence, output) + ['--preview-indices', indices]
    assert FFmpegRunner().run(command) != 0
    assert output.read_bytes() == b'previous'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_selected_high_bit_depth_cache_matches_full_cache(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'source'; source.mkdir()
    ramp = np.arange(256 * 256, dtype=np.uint16).reshape(256, 256)
    for i in range(4):
        rgb = np.stack([ramp, np.roll(ramp, i * 20, axis=1), np.flip(ramp, 0)], axis=-1)
        _profiled_png(source / f'A{i}.png', rgb, _matrix_icc(False))
    sequence = find_sequences(source)[0]
    from timelapse_maker.playback import _prepare_chunk
    full = _prepare_chunk(sequence, 0, tmp_path, FFmpegRunner())
    sparse = _prepare_chunk(sequence, 0, tmp_path, FFmpegRunner(), indices=(1, 3))
    try:
        for i in (1, 3): assert sparse.read(i) == full.read(i)
        assert os.fstat(sparse.fd).st_size == HEADER.size + 2 * sparse.frame_bytes
        with pytest.raises(ValueError): sparse.read(0)
    finally:
        full.close(); sparse.close()


def test_sparse_node_curve_selection_matches_fractional_frame_clock():
    from timelapse_maker.engine import TimingMap, RenderSettings
    from timelapse_maker.retime import RetimeNode
    from timelapse_maker.playback import _window_indices, _chunk_bounds
    nodes = (RetimeNode(0, 1), RetimeNode(.35, .5, 'split', out_slope=6.75),
             RetimeNode(.67, 2), RetimeNode(1, 1))
    timing = TimingMap(RenderSettings(trim_start=11, trim_end=986, input_fps=29.97, output_fps=23.976,
                                     retime_enabled=True, retime_nodes=nodes, hold_seconds=1), 999)
    wanted = {timing.source_index(i) - 11 for i in range(timing.output_frames)}
    selected = set(); start = 0
    while start < timing.trimmed_count:
        _, end = _chunk_bounds(timing.trimmed_count, start)
        selected.update(start + i for i in _window_indices(timing, start, end))
        start = end
    assert selected == wanted


def test_preview_selection_rejects_noncache_mode_and_oversized_windows(native_binary, tmp_path):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'source'; source.mkdir()
    image.new('RGB', (16, 12)).save(source / 'A0.png')
    sequence = find_sequences(source)[0]
    output = tmp_path / 'previous.png'; output.write_bytes(b'previous')
    still = still_preview_command(sequence.frames[0], output) + ['--preview-indices', '0']
    oversized = playback_cache_command(sequence, output) + ['--preview-indices', '0']
    oversized[oversized.index('--frames')+1] = '25'
    for command in (still, oversized):
        assert FFmpegRunner().run(command) != 0
        assert output.read_bytes() == b'previous'
    for indices in ((), (True,), (0, 0), (1,), (-1,)):
        with pytest.raises(ValueError): playback_cache_command(sequence, output, indices=indices)
