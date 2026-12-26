"""Compare preview axis tables with the unmodified projective sampler, pixel for pixel."""
import re

import pytest

from test_cleanup_native import command, curve, run, write_frames
from test_native import native_binary, pixels, rgb16_sequence
from test_spatial_cuda_native import jpeg_sequence, JW, JH
from timelapse_maker import hardware
from timelapse_maker.engine import find_sequences, RenderSettings
from timelapse_maker.native import IDENTITY_GEOMETRY, playback_cache_command, straighten_arguments
from timelapse_maker.runner import FFmpegRunner


def matrices(source, zoom=None):
    matrix = IDENTITY_GEOMETRY
    if zoom:
        args = straighten_arguments(RenderSettings(stabilize_enabled=True), source, stabilize_zoom=zoom)
        matrix = args[args.index('--geometry-inverse') + 1]
    # Multiplication and division by two are exact. The homogeneous scale
    # deliberately misses the normalized diagonal check and uses the reference path.
    return matrix, ','.join(repr(float(value) * 2) for value in matrix.split(','))


def geometry(args, matrix, size, crop, border, target):
    for key, value in zip(('--crop-x', '--crop-y', '--crop-width', '--crop-height'), crop):
        args[args.index(key) + 1] = str(value)
    args[args.index('--filter') + 1] = 'format=gbrp16le'
    args[args.index('--gpu-filter') + 1] = f'scale={target[0]}:{target[1]}:flags=lanczos,format=rgb48be'
    args.extend(('--geometry-inverse', matrix, '--geometry-source', f'{size[0]},{size[1]}',
                 '--geometry-border', border))


def compare(binary, source, root, size, crop, border, target, extra, region=None, zoom=None, tables=True):
    np = pytest.importorskip('numpy')
    images, base_estimates = [], []
    for i, matrix in enumerate(matrices(source, zoom)):
        output = root / 'out' / f'still-{i}.png'
        args = command(binary, source, output, 1, *extra, preview=True)
        if region:
            args.extend(('--output-region', ','.join(map(str, region))))
        geometry(args, matrix, size, crop, border, target)
        logs = run(args).stderr
        fields = {name: int(number) for name, number in re.findall(r'(\w+)=(\d+)', logs)}
        expected = tables and i == 0
        assert ('geometry_table_bytes' in fields) == expected, logs
        assert ('geometry_row_cache_bytes' in fields) == expected, logs
        reserved = fields.get('geometry_row_cache_bytes', 0)
        if expected:
            assert 0 < reserved <= fields['geometry_threads'] * 25 * 1024
        base_estimates.append(fields['working_memory_estimate'] - reserved - fields.get('geometry_table_bytes', 0))
        images.append(pixels(output, *(region[2:] if region else target)))
    assert base_estimates[0] == base_estimates[1]
    assert images[0].max() > 0 and np.array_equal(*images)
    return images[0]


@pytest.mark.parametrize('crop, border, target, offset, region', [
    ((0, 0, 0, 0), 'black', (96, 64), '3,-2', None),
    ((0, 0, 0, 0), 'clamp', (96, 64), '-0.625,0.375', None),
    ((6, 4, 84, 56), 'black', (42, 28), '-8.1875,6.8125', None),
    ((6, 4, 84, 56), 'clamp', (42, 28), '7.125,-14.5', (9, 3, 29, 11)),
    ((3, 2, 90, 60), 'clamp', (36, 24), None, None),  # maximum 16-tap footprint
    ((5, 4, 78, 52), 'black', (128, 84), None, None),
])
def test_rgb16_crop_and_shift_match_reference(
        rgb16_sequence, native_binary, tmp_path, crop, border, target, offset, region):
    sequence, _ = rgb16_sequence
    extra = ['--stabilize-offset', offset] if offset else []
    compare(native_binary, sequence.frames[0], tmp_path, (96, 64), crop, border, target, extra, region)


def test_paused_pan_box_uses_complete_canvas_coordinates(rgb16_sequence, native_binary, tmp_path):
    sequence, _ = rgb16_sequence
    compare(native_binary, sequence.frames[0], tmp_path, (96, 64), (6, 4, 84, 56), 'black', (54, 36),
            ['--stabilize-offset', '-4.25,2.25', '--pan-start', '8,8,72,48', '--pan-end', '14,10,60,40',
             '--pan-motion', 'linear', '--pan-moving', '3', '--pan-frame', '1'], (6, 4, 31, 25))


@pytest.mark.parametrize('half', ['0.5', '0.5000000001', '0.4999999999'])
def test_rgb16_rounding_at_half_codes_across_stripes_and_bands(native_binary, tmp_path, half):
    np = pytest.importorskip('numpy')
    y, x = np.mgrid[:94, :198]
    # Each horizontal or vertical pair averages to 32767.5. Rounding the
    # separable sum without a tie guard can drift by one RGB16 code here.
    pattern = np.stack(((x % 2) * 65535, (y % 2) * 65535, ((x + y) % 2) * 65535), axis=-1)
    source = write_frames(tmp_path / 'src', [pattern]).parent / 'A0001.tif'
    image = compare(native_binary, source, tmp_path, (198, 94), (0, 0, 0, 0), 'clamp', (198, 94),
                    ['--stabilize-offset', f'{half},{half}'])
    assert image.shape == (1, 94, 198, 3)
    assert np.isin(image[0, 5:-5, 5:-5], [32767, 32768]).all()


def test_wide_preview_keeps_direct_sampler_without_extra_workspace(rgb16_sequence, native_binary, tmp_path):
    sequence, _ = rgb16_sequence
    compare(native_binary, sequence.frames[0], tmp_path, (96, 64), (0, 0, 0, 0), 'clamp', (2050, 48),
            ['--stabilize-offset', '2.125,-2.5'], tables=False)


@pytest.mark.parametrize('zoom, size, region', [
    (1.00301, (64, 42), (10, 4, 51, 35)), (1.8, (24, 16), None), (2., (48, 32), None),
])
def test_stabilize_fill_matches_original_rgb16_sampler(rgb16_sequence, native_binary, tmp_path, zoom, size, region):
    sequence, _ = rgb16_sequence
    compare(native_binary, sequence.frames[0], tmp_path, (96, 64), (6, 4, 84, 56), 'clamp', size,
            ['--stabilize-offset', '-4.125,7.625'], region, zoom)


@pytest.mark.parametrize('reduction, border', [(2, 'black'), (4, 'clamp'), (8, 'black')])
def test_reduced_jpeg_still_matches_reference(jpeg_sequence, native_binary, tmp_path, reduction, border):
    compare(native_binary, jpeg_sequence.frames[0], tmp_path, (JW, JH), (10, 6, 72, 48), border, (22, 16),
            ['--decode-scale', str(reduction), '--stabilize-offset', '-11.125,7.625'])


@pytest.mark.parametrize('zoom', [None, 1.05263])
def test_sparse_finished_window_matches_reference_on_one_thread(jpeg_sequence, tmp_path, monkeypatch, zoom):
    monkeypatch.setattr(hardware, 'decode_device', lambda *_: None)
    monkeypatch.setenv('TIMELAPSE_THREADS', '1')
    original = jpeg_sequence.frames[0]
    for n in (2, 3, 4):
        original.with_name(f'J{n:04}.jpg').write_bytes(original.read_bytes())
    seq, = find_sequences(original.parent)
    shifts = curve(tmp_path / 'shifts.ptm', b'PTMSTAB1', [(0, 0), (.1, 0), (-.5, 1), (2, -3.25)])
    buffers = []
    for i, matrix in enumerate(matrices(original, zoom)):
        target = tmp_path / f'window-{i}.ptmcache'
        args = playback_cache_command(seq, target, indices=(0, 2, 3), decode_scale=2)
        geometry(args, matrix, (JW, JH), (10, 6, 72, 48), 'clamp', (22, 16))
        args += ['--stabilize-file', str(shifts), '--stabilize-start', '0']
        logs = []
        assert FFmpegRunner().run(args, on_log=logs.append) == 0, logs
        log = '\n'.join(logs)
        assert 'geometry_threads=1' in log and 'preview_decode_workers=1' in log
        assert ('geometry_table_bytes=' in log) == (i == 0)
        assert ('geometry_row_cache_bytes=' in log) == (i == 0)
        buffers.append(target.read_bytes())
    assert len(buffers[0]) == 32 + 22 * 16 * 3 * 3 and buffers[0] == buffers[1]
