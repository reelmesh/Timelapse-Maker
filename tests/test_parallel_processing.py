from dataclasses import replace
import time

import pytest

from test_native import native_binary, rgb16_sequence, render, _matrix_icc
from timelapse_maker.deflicker import HEADER, analysis_command, write_corrections
from timelapse_maker.engine import RenderSettings, find_sequences, ffmpeg_command
from timelapse_maker.native import native_command
from timelapse_maker.runner import FFmpegRunner


def test_worker_stage_cap_also_limits_analysis_and_spatial_render(native_binary, tmp_path, monkeypatch):
    image = pytest.importorskip('PIL.Image')
    for index in range(3):
        image.new('RGB', (96, 64), (30 + index, 100, 160)).save(tmp_path / f'A{index:03}.jpg')
    sequence, = find_sequences(tmp_path)
    monkeypatch.setenv('TIMELAPSE_THREADS', '1')
    logs = []
    analysis = analysis_command(sequence, RenderSettings(), tmp_path / 'samples.ptm')
    assert FFmpegRunner().run(analysis, on_log=logs.append) == 0, logs
    assert 'analysis_decode_workers=1' in '\n'.join(logs)

    settings = RenderSettings(codec_id='ffv1_mkv', denoise_enabled=True,
                              transform_enabled=True, transform_rotation=1.5)
    command = native_command(sequence, settings, tmp_path / 'result.mkv', [])
    logs.clear()
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    for stage in ('stage_thread_limit', 'denoise_threads', 'geometry_threads', 'encoder_threads'):
        assert f'{stage}=1' in '\n'.join(logs), logs


@pytest.mark.parametrize('region', [None, (5, 3, 36, 30)])
@pytest.mark.parametrize('mode,progressive,subsampling,profile', [
    ('RGB', False, 0, False), ('RGB', False, 1, False), ('RGB', False, 2, False),
    ('RGB', True, 2, False), ('L', False, 0, False),
    ('RGB', True, 2, True), ('L', False, 0, True),
])
def test_parallel_analysis_matches_serial_samples_and_curves(
        native_binary, tmp_path, mode, progressive, subsampling, profile, region):
    image = pytest.importorskip('PIL.Image'); np = pytest.importorskip('numpy')
    folder = tmp_path/'photos'; folder.mkdir()
    y, x = np.mgrid[:48, :64]
    for index in range(7):
        values = ((x*3+y*7+index*19) % 210 + 20).astype('uint8')
        if mode == 'RGB': values = np.stack([values, np.flip(values, 0), np.flip(values, 1)], axis=-1)
        kwargs = {'icc_profile': _matrix_icc(gray=mode=='L', transfer=2.2)} if profile else {}
        image.fromarray(values).save(folder/f'A{index:03}.jpg', quality=95,
                                     progressive=progressive, subsampling=subsampling, **kwargs)
    sequence = find_sequences(folder)[0]; settings = RenderSettings()
    output = tmp_path/'parallel.ptm'; logs = []
    assert FFmpegRunner().run(analysis_command(sequence, settings, output, region), on_log=logs.append) == 0, logs
    assert 'analysis_decode_workers=2' in '\n'.join(logs)
    serial = bytearray(output.read_bytes()[:HEADER.size])
    for index, frame in enumerate(sequence.frames):
        part = replace(sequence, first_number=sequence.first_number+index, frames=(frame,))
        single = tmp_path/'single.ptm'; logs = []
        assert FFmpegRunner().run(analysis_command(part, settings, single, region), on_log=logs.append) == 0, logs
        assert 'analysis_decode_workers=1' in '\n'.join(logs)
        serial.extend(single.read_bytes()[HEADER.size:])
    assert output.read_bytes() == serial
    baseline = tmp_path/'serial.ptm'; baseline.write_bytes(serial)
    a, b = tmp_path/'parallel-curve', tmp_path/'serial-curve'
    write_corrections(output, a, window=5, strength=.6)
    write_corrections(baseline, b, window=5, strength=.6)
    assert a.read_bytes() == b.read_bytes()
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('damage', ['corrupt', 'geometry', 'profile', 'cancel'])
def test_parallel_analysis_failure_preserves_destination(native_binary, tmp_path, damage):
    image = pytest.importorskip('PIL.Image'); folder = tmp_path/'photos'; folder.mkdir()
    first = folder/'A000.jpg'; image.new('RGB', (1280,720), (70,110,150)).save(first)
    for index in range(1,30): (folder/f'A{index:03}.jpg').write_bytes(first.read_bytes())
    if damage == 'corrupt': (folder/'A015.jpg').write_bytes(b'broken jpeg')
    if damage == 'geometry': image.new('RGB',(64,48),(70,110,150)).save(folder/'A015.jpg')
    if damage == 'profile': image.new('RGB',(1280,720),(70,110,150)).save(folder/'A015.jpg',icc_profile=_matrix_icc())
    output = tmp_path/'previous.ptm'; output.write_bytes(b'previous')
    runner = FFmpegRunner(); logs = []; cancelled = []
    def progress(*_):
        if damage == 'cancel' and not cancelled:
            cancelled.append(time.monotonic()); runner.cancel()
    code = runner.run(analysis_command(find_sequences(folder)[0], RenderSettings(), output),
                      on_progress=progress, on_log=logs.append)
    assert code != 0, logs
    assert 'analysis_decode_workers=2' in '\n'.join(logs)
    assert output.read_bytes() == b'previous' and not list(tmp_path.glob('.ptm-job-*'))
    if damage == 'cancel': assert cancelled and time.monotonic()-cancelled[0] < 3


def test_dnxhr_slices_share_the_encoder_rate_control_table(rgb16_sequence, tmp_path):
    sequence, _ = rgb16_sequence
    settings = RenderSettings(codec_id='dnxhr_hqx_mov', scale='custom', custom_width=512, custom_height=288)
    code, output, logs, _ = render(sequence, tmp_path, settings)
    assert code == 0 and output.stat().st_size, logs
    assert 'dnxhr_thread_type=slice' in '\n'.join(logs)


def test_prores_thread_admission_and_reserved_options(rgb16_sequence, tmp_path):
    sequence, _ = rgb16_sequence
    settings = RenderSettings(codec_id='prores_mov', scale='custom', custom_width=3840, custom_height=2160)
    code, output, logs, _ = render(sequence, tmp_path, settings, [('--memory-mib', 600)])
    assert code == 0, logs
    assert 'encoder_threads=2' in '\n'.join(logs)
    previous = output.read_bytes()
    for option in ('threads', 'thread_type'):
        fallback, destination = ffmpeg_command(sequence, tmp_path, settings)
        command = native_command(sequence, settings, destination, fallback) + ['--option', option, '0']
        logs = []
        assert FFmpegRunner().run(command, on_log=logs.append) != 0, logs
        assert 'ProRes threading is controlled' in '\n'.join(logs)
        assert output.read_bytes() == previous and not list(tmp_path.glob('.ptm-job-*'))
