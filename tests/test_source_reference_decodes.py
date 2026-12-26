"""Verify stored photo values through the lossless CPU delivery path."""
import subprocess

import pytest

from timelapse_maker.engine import RenderSettings, find_sequences
from test_native import _profiled_png, native_binary, pixels, render


@pytest.mark.parametrize('suffix', ['jpg', 'png', 'tif', 'webp'])
def test_reference_rgb_photo_codes(native_binary, tmp_path, suffix):
    np, image = pytest.importorskip('numpy'), pytest.importorskip('PIL.Image')
    # Distinct channel values, neutral gradients and flat fields catch order and range changes.
    x = np.arange(256, dtype=np.uint8)
    sample = np.broadcast_to(np.stack((x, x, x), axis=-1), (64, 256, 3)).copy()
    sample[32:, :128] = (53, 147, 226)
    sample[32:, 128:] = (233, 81, 31)
    path = tmp_path / f'A001.{suffix}'
    image.fromarray(sample).save(path, lossless=True, quality=100, subsampling=0)
    with image.open(path) as file:
        expected = np.asarray(file.convert('RGB')).astype(np.int32)
    clip, = find_sequences(tmp_path)
    code, output, logs, _ = render(clip, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    decoded = pixels(output, 256, 64)[0].astype(np.int32)
    # FFmpeg may expand code 255 to 65280 rather than 65535. JPEG also has
    # decoder-dependent YCbCr matrix and fixed-point rounding.
    tolerance = 3 if suffix == 'jpg' else 1
    assert np.abs(np.rint(decoded / 257.) - expected).max() <= tolerance


@pytest.mark.parametrize('suffix', ['tif', 'png'])
def test_every_16_bit_level_survives_the_lossless_reference_decode(native_binary, tmp_path, suffix):
    np = pytest.importorskip('numpy')
    gradient = np.arange(65536, dtype=np.uint16).reshape(256, 256)
    expected = np.stack((gradient, gradient.T, np.flipud(gradient)), axis=-1)[None]
    path = tmp_path / f'A001.{suffix}'
    if suffix == 'png':
        _profiled_png(path, expected[0], None)
    else:
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', '256x256', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff', str(path)],
                       input=expected.astype('<u2').tobytes(), check=True, capture_output=True)
    clip, = find_sequences(tmp_path)
    code, output, logs, _ = render(clip, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    actual = pixels(output, expected.shape[2], expected.shape[1])
    assert np.array_equal(actual, expected)
