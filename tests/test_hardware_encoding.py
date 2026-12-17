"""Opt-in NVENC qualification; run sequentially inside the external resource guard."""
from pathlib import Path
import json
import math
import os
import struct
import subprocess
import time

import pytest

from timelapse_maker.engine import CODECS, RenderSettings, Sequence, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, _matrix_icc, _profiled_png


PROFILES = {
    'h264_nvenc_mp4': ('h264', 'High', 'yuv420p', 'h264_mp4'),
    'h265_nvenc_mp4': ('hevc', 'Main', 'yuv420p', 'h265_mp4'),
    'h265_nvenc_10bit_mp4': ('hevc', 'Main 10', 'yuv420p10le', 'h265_10bit_mp4'),
}


@pytest.fixture
def hardware(native_binary):
    if os.environ.get('PTM_TEST_HW_ENCODER') != 'nvenc':
        pytest.skip('set PTM_TEST_HW_ENCODER=nvenc under the resource guard on NVIDIA hardware')
    return native_binary


def _photos(folder, width, height, count, prefixes=('A', 'B')):
    np = pytest.importorskip('numpy')
    folder.mkdir()
    y, x = np.mgrid[:height, :width]
    profile = _matrix_icc(transfer='srgb')
    for prefix in prefixes:
        for index in range(count):
            texture = 1700 * np.sin((x + index * 3) * .43) * np.cos(y * .31)
            channels = (8000 + x * 40000 / width + texture,
                        10000 + y * 38000 / height + texture,
                        15000 + (x + y + index * 5) % 100 * 260 + texture)
            image = np.clip(np.stack(channels, axis=-1), 0, 65535).astype('uint16')
            _profiled_png(folder / f'{prefix}{index:04d}.png', image, profile)
    return find_sequences(folder)


@pytest.fixture
def photos(tmp_path, hardware):
    return _photos(tmp_path / 'photos', 320, 192, 4)


def _probe(output):
    result = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_streams',
                             '-of', 'json', str(output)], capture_output=True, text=True,
                            timeout=60, check=True)
    return json.loads(result.stdout)['streams'][0]


def _decode(output, width, height, frames):
    np = pytest.importorskip('numpy')
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(output),
                             '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1'],
                            capture_output=True, timeout=90, check=True)
    assert len(result.stdout) == frames * height * width * 6
    return np.frombuffer(result.stdout, dtype='<u2').reshape(frames, height, width, 3)


@pytest.mark.parametrize('codec_id', PROFILES)
@pytest.mark.parametrize('combined', [False, True])
def test_nvenc_native_preflight_encode_full_decode(photos, tmp_path, codec_id, combined):
    project = Project(settings=RenderSettings(codec_id=codec_id, crf=19),
                      selected_sequences=tuple(map(SequenceRef.of, photos)), combine_sequences=combined)
    destination = tmp_path / 'out'
    logs = []
    checked = render_project(project, photos, destination, FFmpegRunner(), tmp_path / 'cache',
                             log=logs.append, validate_only=True)
    assert checked.success and not checked.completed, '\n'.join(logs)
    assert all(not path.exists() for path in checked.planned)
    result = render_project(project, photos, destination, FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success, '\n'.join(logs) + result.message
    assert len(result.completed) == (1 if combined else 2)
    codec, profile, pixel_format, _ = PROFILES[codec_id]
    frames = 8 if combined else 4
    for output in result.completed:
        stream = _probe(output)
        assert (stream['codec_name'], stream['profile'], stream['pix_fmt']) == (codec, profile, pixel_format)
        assert (stream['width'], stream['height'], int(stream['nb_read_frames'])) == (320, 192, frames)
        assert stream['color_primaries'] == stream['color_space'] == 'bt709'
        assert stream['color_transfer'] == 'iec61966-2-1'
        assert stream['color_range'] == 'tv'
        _decode(output, 320, 192, frames)
    assert not list(destination.glob('.ptm-*'))
    assert not list((tmp_path / 'cache').glob('combined-*'))


@pytest.mark.parametrize('codec_id', PROFILES)
def test_nvenc_unavailable_device_preserves_existing_destination(photos, tmp_path, codec_id):
    output = tmp_path / 'previous.mp4'
    output.write_bytes(b'previous export')
    command = native_command(photos[0], RenderSettings(codec_id=codec_id), output, [])
    command += ['--option', 'gpu', '999']
    for preflight in (True, False):
        logs = []
        code = FFmpegRunner().run(command + (['--preflight', '1'] if preflight else []), on_log=logs.append)
        assert code != 0, logs
        assert output.read_bytes() == b'previous export'
        assert not list(tmp_path.glob('.ptm-*'))
        assert any('encoder' in line.lower() or 'device' in line.lower() for line in logs), logs


def test_nvenc_bounded_quality_size_time_tradeoff(tmp_path, hardware):
    np = pytest.importorskip('numpy')
    sequences = _photos(tmp_path / 'texture', 960, 540, 24, prefixes=('A',))
    reference = None
    rows = []
    # CQ and CRF are separate controls; matching numbers do not imply matching quality.
    codec_ids = ['ffv1_mkv', *[entry[3] for entry in PROFILES.values()], *PROFILES]
    for codec_id in codec_ids:
        settings = RenderSettings(codec_id=codec_id, crf=19)
        project = Project(settings=settings, selected_sequences=tuple(map(SequenceRef.of, sequences)))
        logs = []
        started = time.monotonic()
        result = render_project(project, sequences, tmp_path / codec_id, FFmpegRunner(),
                                tmp_path / 'cache', log=logs.append)
        elapsed = time.monotonic() - started
        assert result.success and len(result.completed) == 1, '\n'.join(logs) + result.message
        output = result.completed[0]
        decoded = _decode(output, 960, 540, 24)
        if reference is None:
            reference = decoded
            psnr = None
        else:
            squared_error = 0.
            for actual, expected in zip(decoded, reference):
                delta = actual.astype('float64') - expected
                squared_error += float(np.sum(delta * delta))
            mse = squared_error / decoded.size
            assert mse > 0 and math.isfinite(mse)
            psnr = 10 * math.log10(65535 ** 2 / mse)
            assert psnr > 20, f'{codec_id}: gross decoded fidelity failure ({psnr:.2f} dB)'
        rows.append({'codec_id': codec_id, 'quality_control': CODECS[codec_id].quality,
                     'quality_value': None if codec_id == 'ffv1_mkv' else settings.crf,
                     'render_start_monotonic': started, 'render_end_monotonic': started + elapsed,
                     'render_and_preflight_seconds': elapsed, 'bytes': output.stat().st_size,
                     'rgb16_psnr_db_against_ffv1': psnr, 'stream': _probe(output)})
        assert not list(output.parent.glob('.ptm-*'))
    metrics = Path(os.environ.get('PTM_HW_METRICS', str(tmp_path / 'hardware-metrics.json')))
    metrics.parent.mkdir(parents=True, exist_ok=True)
    metrics.write_text(json.dumps({'dimensions': [960, 540], 'frames': 24,
        'processing_backend': 'cpu', 'reference': 'native FFV1 decoded RGB16',
        'limits': 'Synthetic local sample; CQ and CRF are not equivalent. Resource peaks belong to the external batch guard.',
        'renders': rows}, indent=2) + '\n')


@pytest.mark.parametrize('encoder', ['h264_nvenc', 'hevc_nvenc'])
def test_cpu_processing_nvenc_requires_memory_scope(monkeypatch, encoder):
    from timelapse_maker import runner
    monkeypatch.setattr(runner.os.path, 'exists', lambda path: False)
    monkeypatch.setattr(runner.shutil, 'which', lambda name: '/usr/bin/systemd-run')
    command = ['renderer', '--ptm-native=1', '--backend', 'cpu', '--encoder', encoder, '--memory-mib', '2048']
    wrapped = runner._with_memory_scope(command)
    assert wrapped[-len(command):] == command
    assert '--property=MemoryMax=2147483648' in wrapped
    assert '--property=MemorySwapMax=0' in wrapped
    monkeypatch.setattr(runner.shutil, 'which', lambda name: None)
    with pytest.raises(ValueError, match='requires systemd-run'):
        runner._with_memory_scope(command)


@pytest.mark.parametrize('codec_id', PROFILES)
def test_hardware_encoding_refuses_uncontained_fallback(tmp_path, monkeypatch, codec_id):
    from timelapse_maker import native
    monkeypatch.setattr(native, 'native_executable', lambda: None)
    sequence = Sequence(tmp_path, 'A', '.png', 0, 4, (tmp_path / 'A0000.png',))
    with pytest.raises(ValueError, match='Hardware encoding requires'):
        native_command(sequence, RenderSettings(codec_id=codec_id), tmp_path / 'out.mp4', ['ffmpeg'])


@pytest.mark.parametrize('codec_id', PROFILES)
def test_combined_propagates_hardware_encoder_and_clip_options(tmp_path, monkeypatch, codec_id):
    from timelapse_maker import native
    from timelapse_maker.combined import render_combined
    monkeypatch.setattr(native, 'native_executable', lambda: Path('/mock/timelapse-render'))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    sequences = [Sequence(tmp_path, prefix, '.png', 0, 4, (tmp_path / f'{prefix}0000.png',)) for prefix in ('A', 'B')]
    project = Project(settings=RenderSettings(codec_id=codec_id, crf=17),
                      selected_sequences=tuple(map(SequenceRef.of, sequences)), combine_sequences=True)
    calls = []
    def inspect_plan(command, *args, **kwargs):
        calls.append(command)
        assert command[command.index('--encoder') + 1] == CODECS[codec_id].codec
        assert command[command.index('--backend') + 1] == 'cpu'
        data = Path(command[command.index('--combined') + 1]).read_bytes()
        assert data[:8] == b'PTMCMB01'
        cursor, clips = 8, []
        while cursor < len(data):
            size, = struct.unpack_from('<I', data, cursor)
            cursor += 4
            clip = data[cursor:cursor + size].decode().rstrip('\0').split('\0')
            cursor += size
            clips.append(clip)
            assert clip[clip.index('--encoder') + 1] == CODECS[codec_id].codec
            assert clip[clip.index('--pixel-format') + 1] == CODECS[codec_id].pix_fmt
            options = {clip[i + 1]: clip[i + 2] for i, value in enumerate(clip) if value == '--option'}
            assert options['cq'] == '17' and options['rc'] == 'vbr' and options['preset'] == 'p5'
        assert len(clips) == 2
        return 0
    runner = FFmpegRunner()
    monkeypatch.setattr(runner, 'run', inspect_plan)
    assert render_combined(project, sequences, tmp_path / 'out', runner, tmp_path / 'cache', validate_only=True) == 0
    assert len(calls) == 1
    assert not list((tmp_path / 'cache').iterdir())


@pytest.mark.parametrize('codec_id', PROFILES)
def test_nvenc_cancel_after_first_frame_preserves_output(photos, tmp_path, codec_id):
    output = tmp_path / 'existing.mp4'; output.write_bytes(b'previous export')
    command = native_command(photos[0], RenderSettings(codec_id=codec_id, hold_seconds=100), output, [])
    runner = FFmpegRunner(); progress = []
    def cancel(frame, total):
        progress.append(frame)
        runner.cancel()
    assert runner.run(command, total_frames=4, on_progress=cancel) != 0
    assert progress and progress[0] >= 1
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-*'))
