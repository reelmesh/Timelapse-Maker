"""Synthetic orientation acceptance; media checks require the guarded native queue."""
import json
import os
import struct
import subprocess
import zlib

import pytest

from timelapse_maker.engine import RenderSettings, find_sequences, ffmpeg_command
from timelapse_maker.native import still_preview_command
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Crop, Project, SequenceRef, load_project, save_project
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires guarded native environment')

DISPLAY_MATRIX_NAMES = {'Display Matrix', '3x3 displaymatrix'}


def orientation_pixels():
    np = pytest.importorskip('numpy')
    y, x = np.mgrid[:24, :40]
    return np.stack((1000 + x * 911 + y * 173, 2000 + x * 137 + y * 1511,
                     3000 + x * 547 + y * 719), axis=-1).astype('uint16')


def _exif_orientation(orientation):
    return b'II' + struct.pack('<HIH', 42, 8, 1) + struct.pack('<HHIHHI', 274, 3, 1, orientation, 0, 0)


def write_tagged_image(path, pixels, orientation):
    """Write literal sample rows; metadata never transforms the fixture's pixels."""
    height, width, _ = pixels.shape
    if path.suffix == '.png':
        def chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
        rows = b''.join(b'\0' + row.astype('>u2').tobytes() for row in pixels)
        path.write_bytes(b'\x89PNG\r\n\x1a\n' +
                         chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 16, 2, 0, 0, 0)) +
                         chunk(b'eXIf', _exif_orientation(orientation)) +
                         chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))
        return
    count = 11
    bits_offset = 8 + 2 + count * 12 + 4
    data_offset = bits_offset + 6
    samples = pixels.astype('<u2').tobytes()
    entries = [(256, 4, 1, width), (257, 4, 1, height), (258, 3, 3, bits_offset),
               (259, 3, 1, 1), (262, 3, 1, 2), (273, 4, 1, data_offset),
               (274, 3, 1, orientation), (277, 3, 1, 3), (278, 4, 1, height),
               (279, 4, 1, len(samples)), (284, 3, 1, 1)]
    directory = b''.join(struct.pack('<HHII', *entry) for entry in entries)
    path.write_bytes(b'II' + struct.pack('<HIH', 42, 8, count) + directory +
                     struct.pack('<IHHH', 0, 16, 16, 16) + samples)


def decoded_image(path, *, autorotate=True):
    """Keep metadata and raw/default consumer decoding separate to catch leaked tags."""
    np = pytest.importorskip('numpy')
    probe = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_frames', '-show_streams',
                                               '-of', 'json', str(path)]))
    stream = probe['streams'][0]
    width, height = stream['width'], stream['height']
    command = ['ffmpeg', '-v', 'error', '-nostdin']
    if not autorotate:
        command.append('-noautorotate')
    command += ['-i', str(path), '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1']
    raw = subprocess.run(command, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype='<u2').reshape(-1, height, width, 3), probe


def assert_output_raster(path, expected):
    np = pytest.importorskip('numpy')
    decoded, probe = decoded_image(path)
    stream = probe['streams'][0]
    assert (stream['width'], stream['height']) == (expected.shape[2], expected.shape[1]), probe
    records = [*probe['streams'], *probe.get('frames', ())]
    assert not [side for record in records for side in record.get('side_data_list', ())
                if side.get('side_data_type') in DISPLAY_MATRIX_NAMES], probe
    assert all('rotate' not in record.get('tags', {}) for record in records), probe
    assert np.array_equal(decoded, expected), str(path)


@pytest.mark.parametrize('suffix', ['.tif', '.png'])
@pytest.mark.parametrize('orientation', range(1, 9))
def test_tagged_orientation_parity(native_binary, tmp_path, suffix, orientation):
    np = pytest.importorskip('numpy')
    original = orientation_pixels()
    root = tmp_path / 'photos'; root.mkdir()
    source = root / ('A001' + suffix)
    write_tagged_image(source, original, orientation)
    before = source.read_bytes()
    raw, probe = decoded_image(source, autorotate=False)
    assert np.array_equal(raw[0], original)
    assert (probe['streams'][0]['width'], probe['streams'][0]['height']) == (40, 24)
    if orientation != 1:
        assert any(side.get('side_data_type') in DISPLAY_MATRIX_NAMES
                   for record in [*probe.get('streams', ()), *probe.get('frames', ())]
                   for side in record.get('side_data_list', ())), probe
    native = tmp_path / 'native.png'
    logs = []
    assert FFmpegRunner().run(still_preview_command(source, native), on_log=logs.append) == 0, logs
    assert 'source_size=40x24' in ''.join(logs)
    assert_output_raster(native, original[None])
    sequence, = find_sequences(root)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), selected_sequences=(SequenceRef.of(sequence),))
    rendered = render_project(project, [sequence], tmp_path / 'native-export', FFmpegRunner(), tmp_path / 'cache')
    assert rendered.success, rendered.message
    assert_output_raster(rendered.completed[0], original[None])
    command, fallback = ffmpeg_command(sequence, tmp_path, project.settings)
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    assert_output_raster(fallback, original[None])
    assert source.read_bytes() == before
    assert not list(tmp_path.rglob('.ptm-job-*'))


@pytest.mark.parametrize('suffix', ['.tif', '.png'])
@pytest.mark.parametrize('orientation', [6, 8])
def test_tagged_crop_preview_and_reopen_use_source_raster(native_binary, tmp_path, suffix, orientation):
    original = orientation_pixels()
    root = tmp_path / 'photos'; root.mkdir()
    source = root / ('A001' + suffix)
    write_tagged_image(source, original, orientation)
    sequence, = find_sequences(root)
    ref = SequenceRef.of(sequence)
    project = Project(input_folder=str(root), settings=RenderSettings(codec_id='ffv1_mkv'),
                      selected_sequences=(ref,), active_sequence=ref, crops=((ref, Crop(True, 5, 3, 12, 8)),))
    path = tmp_path / 'crop.tlmaker'
    save_project(project, path)
    reopened = load_project(path)
    assert reopened == project
    for view, expected in (('source', original), ('output', original[3:11, 5:17])):
        metadata, data = frame_preview(reopened, sequence, tmp_path / 'cache', FFmpegRunner(), view=view)
        assert (metadata['source_width'], metadata['source_height']) == (40, 24)
        assert (metadata['width'], metadata['height']) == (expected.shape[1], expected.shape[0])
        output = tmp_path / (view + '.png'); output.write_bytes(data)
        assert_output_raster(output, expected[None])
    rendered = render_project(reopened, [sequence], tmp_path / 'export', FFmpegRunner(), tmp_path / 'cache')
    assert rendered.success, rendered.message
    assert_output_raster(rendered.completed[0], original[None, 3:11, 5:17])
    assert not list((tmp_path / 'cache').iterdir())
    assert not list(tmp_path.rglob('.ptm-job-*'))


@pytest.mark.parametrize('suffix', ['.tif', '.png'])
def test_mixed_orientation_tags_never_change_sequence_raster(native_binary, tmp_path, suffix):
    np = pytest.importorskip('numpy')
    root = tmp_path / 'photos'; root.mkdir()
    original = orientation_pixels()
    expected = np.stack((original, (original.astype('uint32') + 271).astype('uint16'),
                         (original.astype('uint32') + 519).astype('uint16')))
    for index, orientation in enumerate((6, 1, 8)):
        write_tagged_image(root / (f'A{index + 1:03d}' + suffix), expected[index], orientation)
    sequence, = find_sequences(root)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), selected_sequences=(SequenceRef.of(sequence),))
    rendered = render_project(project, [sequence], tmp_path / 'native', FFmpegRunner(), tmp_path / 'cache')
    assert rendered.success, rendered.message
    assert_output_raster(rendered.completed[0], expected)
    command, fallback = ffmpeg_command(sequence, tmp_path, project.settings)
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    assert_output_raster(fallback, expected)


def encoded_jpeg(pixels):
    """Generate once, then vary APP1 only; entropy-coded samples stay identical."""
    source = (pixels >> 8).astype('uint8')
    height, width, _ = source.shape
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb24',
                             '-video_size', f'{width}x{height}', '-i', 'pipe:0', '-frames:v', '1',
                             '-c:v', 'mjpeg', '-pix_fmt', 'yuvj444p', '-q:v', '2',
                             '-f', 'image2pipe', 'pipe:1'], input=source.tobytes(), capture_output=True, check=True)
    assert result.stdout[:2] == b'\xff\xd8'
    return result.stdout


def write_tagged_jpeg(path, encoded, orientation):
    payload = b'Exif\0\0' + _exif_orientation(orientation)
    path.write_bytes(encoded[:2] + b'\xff\xe1' + struct.pack('>H', len(payload) + 2) + payload + encoded[2:])


def jpeg_outputs(sequence, directory):
    directory.mkdir()
    still = directory / 'still.png'
    logs = []
    assert FFmpegRunner().run(still_preview_command(sequence.frames[0], still), on_log=logs.append) == 0, logs
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), selected_sequences=(SequenceRef.of(sequence),))
    rendered = render_project(project, [sequence], directory / 'native-export', FFmpegRunner(), directory / 'cache')
    assert rendered.success, rendered.message
    command, fallback = ffmpeg_command(sequence, directory, project.settings)
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    return still, rendered.completed[0], fallback


@pytest.mark.parametrize('orientation', range(1, 9))
def test_jpeg_orientation_matches_identical_untagged_pipeline(native_binary, tmp_path, orientation):
    np = pytest.importorskip('numpy')
    encoded = encoded_jpeg(orientation_pixels())
    neutral_root = tmp_path / 'neutral'; neutral_root.mkdir()
    tagged_root = tmp_path / 'tagged'; tagged_root.mkdir()
    neutral = neutral_root / 'A001.jpg'; neutral.write_bytes(encoded)
    tagged = tagged_root / 'A001.jpg'; write_tagged_jpeg(tagged, encoded, orientation)
    before = tagged.read_bytes()
    reference, _ = decoded_image(neutral, autorotate=False)
    raw, probe = decoded_image(tagged, autorotate=False)
    assert np.array_equal(raw, reference)
    assert (probe['streams'][0]['width'], probe['streams'][0]['height']) == (40, 24)
    if orientation != 1:
        assert any(side.get('side_data_type') in DISPLAY_MATRIX_NAMES
                   for record in [*probe.get('streams', ()), *probe.get('frames', ())]
                   for side in record.get('side_data_list', ())), probe
    neutral_sequence, = find_sequences(neutral_root)
    tagged_sequence, = find_sequences(tagged_root)
    originals = jpeg_outputs(neutral_sequence, tmp_path / 'neutral-output')
    outputs = jpeg_outputs(tagged_sequence, tmp_path / 'tagged-output')
    for untagged, output in zip(originals, outputs):
        expected, _ = decoded_image(untagged)
        assert expected.shape == (1, 24, 40, 3)
        assert_output_raster(untagged, expected)
        assert_output_raster(output, expected)
    assert tagged.read_bytes() == before and neutral.read_bytes() == encoded
    assert not list(tmp_path.rglob('.ptm-job-*'))


def test_mixed_jpeg_tags_preserve_parallel_preview_cache(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    from timelapse_maker.native import playback_cache_command
    original = orientation_pixels()
    neutral_root = tmp_path / 'neutral'; neutral_root.mkdir()
    tagged_root = tmp_path / 'tagged'; tagged_root.mkdir()
    for index, orientation in enumerate((6, 1, 8, 2)):
        frame = (original.astype('uint32') + index * 521).astype('uint16')
        encoded = encoded_jpeg(frame)
        (neutral_root / f'A{index + 1:03d}.jpg').write_bytes(encoded)
        write_tagged_jpeg(tagged_root / f'A{index + 1:03d}.jpg', encoded, orientation)
    neutral_sequence, = find_sequences(neutral_root)
    tagged_sequence, = find_sequences(tagged_root)
    cache_outputs = []
    for name, sequence in (('neutral', neutral_sequence), ('tagged', tagged_sequence)):
        destination = tmp_path / (name + '.cache')
        logs = []
        assert FFmpegRunner().run(playback_cache_command(sequence, destination, cache_mib=1), on_log=logs.append) == 0, logs
        assert 'preview_decode_workers=2' in ''.join(logs)
        cache_outputs.append(destination.read_bytes())
    assert cache_outputs[0] == cache_outputs[1]
    originals = jpeg_outputs(neutral_sequence, tmp_path / 'neutral-output')
    outputs = jpeg_outputs(tagged_sequence, tmp_path / 'tagged-output')
    for untagged, output in zip(originals, outputs):
        expected, _ = decoded_image(untagged)
        assert expected.shape[1:] == (24, 40, 3)
        assert_output_raster(untagged, expected)
        assert_output_raster(output, expected)
    assert not list(tmp_path.rglob('.ptm-job-*'))


def encoded_webp(pixels):
    source = (pixels >> 8).astype('uint8')
    height, width, _ = source.shape
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb24',
                             '-video_size', f'{width}x{height}', '-i', 'pipe:0', '-frames:v', '1',
                             '-c:v', 'libwebp', '-lossless', '1', '-compression_level', '0',
                             '-f', 'webp', 'pipe:1'], input=source.tobytes(), capture_output=True, check=True)
    assert result.stdout[:4] == b'RIFF' and result.stdout[8:12] == b'WEBP'
    return result.stdout


def webp_chunks(encoded):
    assert encoded[:4] == b'RIFF' and encoded[8:12] == b'WEBP'
    assert struct.unpack('<I', encoded[4:8])[0] == len(encoded) - 8
    chunks = []
    position = 12
    while position < len(encoded):
        assert position + 8 <= len(encoded)
        kind, size = encoded[position:position + 4], struct.unpack('<I', encoded[position + 4:position + 8])[0]
        end = position + 8 + size + (size & 1)
        assert end <= len(encoded)
        chunks.append((kind, encoded[position + 8:position + 8 + size]))
        position = end
    assert position == len(encoded)
    return chunks


def write_tagged_webp(path, encoded, orientation, width=40, height=24):
    """Add raw TIFF EXIF; preserve the lossless image chunk byte for byte."""
    chunks = webp_chunks(encoded)
    assert not any(kind in (b'ANIM', b'ANMF', b'EXIF') for kind, _ in chunks)
    if any(kind == b'VP8X' for kind, _ in chunks):
        chunks = [(kind, bytes((data[0] | 0x08,)) + data[1:] if kind == b'VP8X' else data)
                  for kind, data in chunks]
    else:
        chunks.insert(0, (b'VP8X', bytes((0x08, 0, 0, 0)) +
                            (width - 1).to_bytes(3, 'little') + (height - 1).to_bytes(3, 'little')))
    chunks.append((b'EXIF', _exif_orientation(orientation)))
    payload = b'WEBP' + b''.join(kind + struct.pack('<I', len(data)) + data + b'\0' * (len(data) & 1)
                                for kind, data in chunks)
    tagged = b'RIFF' + struct.pack('<I', len(payload)) + payload
    assert [data for kind, data in webp_chunks(tagged) if kind == b'VP8L'] == [
        data for kind, data in webp_chunks(encoded) if kind == b'VP8L']
    assert any(kind == b'VP8L' for kind, _ in chunks)
    path.write_bytes(tagged)


@pytest.mark.parametrize('orientation', range(1, 9))
def test_webp_orientation_matches_identical_untagged_pipeline(native_binary, tmp_path, orientation):
    np = pytest.importorskip('numpy')
    encoded = encoded_webp(orientation_pixels())
    neutral_root = tmp_path / 'neutral'; neutral_root.mkdir()
    tagged_root = tmp_path / 'tagged'; tagged_root.mkdir()
    neutral = neutral_root / 'A001.webp'; neutral.write_bytes(encoded)
    tagged = tagged_root / 'A001.webp'; write_tagged_webp(tagged, encoded, orientation)
    before = tagged.read_bytes()
    reference, _ = decoded_image(neutral, autorotate=False)
    raw, probe = decoded_image(tagged, autorotate=False)
    assert np.array_equal(raw, reference)
    assert (probe['streams'][0]['width'], probe['streams'][0]['height']) == (40, 24)
    if orientation != 1:
        assert any(side.get('side_data_type') in DISPLAY_MATRIX_NAMES
                   for record in [*probe.get('streams', ()), *probe.get('frames', ())]
                   for side in record.get('side_data_list', ())), probe
    neutral_sequence, = find_sequences(neutral_root)
    tagged_sequence, = find_sequences(tagged_root)
    originals = jpeg_outputs(neutral_sequence, tmp_path / 'neutral-output')
    outputs = jpeg_outputs(tagged_sequence, tmp_path / 'tagged-output')
    for untagged, output in zip(originals, outputs):
        expected, _ = decoded_image(untagged)
        assert expected.shape == (1, 24, 40, 3)
        assert_output_raster(untagged, expected)
        assert_output_raster(output, expected)
    assert tagged.read_bytes() == before and neutral.read_bytes() == encoded
    assert not list(tmp_path.rglob('.ptm-job-*'))


def test_mixed_webp_tags_preserve_sequence_raster(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    original = orientation_pixels()
    neutral_root = tmp_path / 'neutral'; neutral_root.mkdir()
    tagged_root = tmp_path / 'tagged'; tagged_root.mkdir()
    sources = {}
    for index, orientation in enumerate((6, 1, 8, 2)):
        frame = (original.astype('uint32') + index * 521).astype('uint16')
        encoded = encoded_webp(frame)
        neutral = neutral_root / f'A{index + 1:03d}.webp'; neutral.write_bytes(encoded)
        tagged = tagged_root / f'A{index + 1:03d}.webp'; write_tagged_webp(tagged, encoded, orientation)
        sources[neutral] = neutral.read_bytes()
        sources[tagged] = tagged.read_bytes()
    neutral_sequence, = find_sequences(neutral_root)
    tagged_sequence, = find_sequences(tagged_root)
    originals = jpeg_outputs(neutral_sequence, tmp_path / 'neutral-output')
    outputs = jpeg_outputs(tagged_sequence, tmp_path / 'tagged-output')
    for untagged, output in zip(originals, outputs):
        expected, _ = decoded_image(untagged)
        assert expected.shape[1:] == (24, 40, 3)
        assert_output_raster(untagged, expected)
        assert_output_raster(output, expected)
    assert all(path.read_bytes() == data for path, data in sources.items())
    assert not list(tmp_path.rglob('.ptm-job-*'))
