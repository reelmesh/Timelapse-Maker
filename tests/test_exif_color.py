"""Explicit EXIF sRGB is metadata, not a reason to alter decoded samples."""
from dataclasses import replace
import io
import json
import os
import struct
import subprocess

import pytest

from timelapse_maker.combined import combined_path, render_combined
from timelapse_maker.engine import RenderSettings, ffmpeg_command, find_sequences
from timelapse_maker.project import Project, SequenceRef, Timing
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from test_native import CODEC_IDS, _matrix_icc, native_binary, pixels, render


def jpeg(level=80, profile=None):
    image = pytest.importorskip('PIL.Image')
    output = io.BytesIO()
    image.new('RGB', (256, 144), (level, level + 30, level + 60)).save(
        output, format='JPEG', quality=95, icc_profile=profile)
    return output.getvalue()


def with_exif(data, color_space):
    if color_space is None:
        return data
    # IFD0 points to ExifIFD; ColorSpace is one SHORT, stored inline.
    tiff = (b'II' + struct.pack('<HIH', 42, 8, 1)
            + struct.pack('<HHII', 0x8769, 4, 1, 26) + struct.pack('<I', 0)
            + struct.pack('<H', 1) + struct.pack('<HHIHH', 0xA001, 3, 1, color_space, 0)
            + struct.pack('<I', 0))
    payload = b'Exif\0\0' + tiff
    assert data[:2] == b'\xff\xd8'
    return data[:2] + b'\xff\xe1' + struct.pack('>H', len(payload) + 2) + payload + data[2:]


def without_exif(data):
    # Our fixture adds exactly one APP1 immediately after SOI; preserve compressed pixels.
    assert data[2:4] == b'\xff\xe1' and data[6:12] == b'Exif\0\0'
    return data[:2] + data[4 + int.from_bytes(data[4:6], 'big'):]


def stream(path):
    return json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(path)]))['streams'][0]


def assert_srgb(path):
    metadata = stream(path)
    assert metadata['color_primaries'] == 'bt709'
    assert metadata['color_transfer'] == 'iec61966-2-1'


@pytest.mark.parametrize('codec_id', CODEC_IDS)
def test_explicit_exif_srgb_delivery_metadata(native_binary, tmp_path, codec_id):
    (tmp_path / 'A001.jpg').write_bytes(with_exif(jpeg(), 1))
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id=codec_id))
    assert code == 0, logs
    assert_srgb(output)


@pytest.mark.parametrize('color_space', [None, 65535, 2, 0])
def test_unknown_exif_does_not_invent_primaries_or_transfer(native_binary, tmp_path, color_space):
    (tmp_path / 'A001.jpg').write_bytes(with_exif(jpeg(), color_space))
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    metadata = stream(output)
    assert metadata.get('color_primaries', 'unknown') == 'unknown'
    assert metadata.get('color_transfer', 'unknown') == 'unknown'


def test_exif_assignment_preserves_pixels_matrix_and_range(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    tagged = with_exif(jpeg(), 1)
    (tmp_path / 'A001.jpg').write_bytes(tagged)
    (tmp_path / 'B001.jpg').write_bytes(without_exif(tagged))
    outputs = []
    for seq in find_sequences(tmp_path):
        code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
        assert code == 0, logs
        outputs.append(output)
    assert len(outputs) == 2
    assert np.array_equal(pixels(outputs[0], 256, 144), pixels(outputs[1], 256, 144))
    tagged_metadata, untagged_metadata = map(stream, outputs)
    for key in ('color_space', 'color_range', 'pix_fmt'):
        assert tagged_metadata.get(key) == untagged_metadata.get(key)


def test_icc_conversion_takes_precedence_over_exif_srgb(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    tagged = with_exif(jpeg(profile=_matrix_icc()), 1)  # Linear ICC contradicts EXIF's sRGB transfer.
    (tmp_path / 'A001.jpg').write_bytes(tagged)
    (tmp_path / 'B001.jpg').write_bytes(without_exif(tagged))
    outputs = []
    for seq in find_sequences(tmp_path):
        code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
        assert code == 0, logs
        assert_srgb(output)
        outputs.append(output)
    assert np.array_equal(pixels(outputs[0], 256, 144), pixels(outputs[1], 256, 144))
    # A metadata-only implementation must not accidentally skip the linear ICC conversion.
    assert pixels(outputs[0], 256, 144).mean() > pixels(tmp_path / 'A001.jpg', 256, 144).mean() + 10000


@pytest.mark.parametrize('declarations', [(1, None), (None, 1), (1, 65535)])
def test_changed_exif_color_preserves_previous_destination(native_binary, tmp_path, declarations):
    source = jpeg()
    for index, declaration in enumerate(declarations, 1):
        (tmp_path / f'A{index:03}.jpg').write_bytes(with_exif(source, declaration))
    seq = find_sequences(tmp_path)[0]
    settings = RenderSettings(codec_id='ffv1_mkv')
    _, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'previous export')
    code, _, logs, _ = render(seq, tmp_path, settings)
    assert code != 0, logs
    assert 'color' in ''.join(logs).lower()
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


def combined_fixture(folder, declarations=(1, 1), deflicker=False):
    folder.mkdir()
    for prefix, declaration in zip(('A', 'B'), declarations):
        for index, level in enumerate((70, 90, 80), 1):
            (folder / f'{prefix}{index:03}.jpg').write_bytes(with_exif(jpeg(level), declaration))
    sequences = find_sequences(folder)
    refs = tuple(map(SequenceRef.of, reversed(sequences)))
    project = Project(settings=RenderSettings(codec_id='prores_mov'), selected_sequences=refs,
                      combine_sequences=True,
                      timings=tuple((ref, Timing(deflicker_enabled=deflicker, deflicker_window=3,
                                                  deflicker_strength=.5)) for ref in refs))
    return sequences, project


@pytest.mark.parametrize('codec_id,correction', [
    ('prores_mov', 'direct'), ('prores_proxy_mov', 'direct'), ('prores_mov', 'deflicker'),
    ('prores_mov', 'sharpen'), ('dnxhr_hqx_mov', 'direct'), ('dnxhr_lb_mov', 'direct')])
def test_verified_exif_handoff_preserves_negotiated_matrix(native_binary, tmp_path, codec_id, correction):
    sequences, project = combined_fixture(tmp_path / 'photos', deflicker=correction == 'deflicker')
    settings = replace(project.settings, codec_id=codec_id, timecode='01:00:00:00',
                       sharpen=10 if correction == 'sharpen' else 0)
    project = replace(project, settings=settings)
    runner, logs = FFmpegRunner(), []
    result = render_project(project, sequences, tmp_path, runner, tmp_path / 'cache', full_verification=True,
                            log=logs.append)
    assert result.success, (result.message, logs[-4:])
    movie, = result.completed
    metadata = stream(movie)
    assert metadata['color_space'] == runner.output_color_space == ('bt470bg' if correction == 'direct' else 'bt709')
    assert metadata['color_primaries'] == 'bt709' and metadata['color_transfer'] == 'iec61966-2-1'


@pytest.mark.parametrize('backend', ['cpu', 'cuda'])
@pytest.mark.parametrize('deflicker', [False, True])
def test_combined_exif_color_with_deflicker(native_binary, tmp_path, monkeypatch, backend, deflicker):
    if backend == 'cuda' and os.environ.get('PTM_TEST_GPU') != 'cuda':
        pytest.skip('CUDA qualification not requested')
    monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
    sequences, project = combined_fixture(tmp_path / 'photos', deflicker=deflicker)
    cache = tmp_path / 'cache'
    logs = []
    assert render_combined(project, sequences, tmp_path, FFmpegRunner(), cache, log=logs.append) == 0, logs
    metadata = stream(combined_path(project, tmp_path))
    assert metadata['color_primaries'] == 'bt709' and metadata['color_transfer'] == 'iec61966-2-1'
    assert metadata['color_space'] == ('bt709' if deflicker or backend == 'cuda' else 'bt470bg')
    assert not list(cache.iterdir()) and not list(tmp_path.glob('.ptm-job-*'))


def test_combined_declared_and_unknown_color_are_incompatible(native_binary, tmp_path):
    sequences, project = combined_fixture(tmp_path / 'photos', declarations=(1, None))
    output = combined_path(project, tmp_path)
    output.write_bytes(b'previous master')
    cache = tmp_path / 'cache'
    logs = []
    assert render_combined(project, sequences, tmp_path, FFmpegRunner(), cache, log=logs.append) != 0, logs
    assert 'color metadata' in ''.join(logs)
    assert output.read_bytes() == b'previous master'
    assert not list(cache.iterdir()) and not list(tmp_path.glob('.ptm-job-*'))
