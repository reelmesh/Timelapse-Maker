"""Strict RGB16 parity between the preview kernel and the scalar Lanczos sampler."""
import os
from pathlib import Path
import re

import pytest

from test_cleanup_native import command, curve, run
from test_native import _profiled_png, native_binary, pixels
from test_spatial_cuda_native import jpeg_sequence, JW, JH
from test_translation_sampler import geometry, matrices
from timelapse_maker import hardware
from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.lens import detected_lens_profile
from timelapse_maker.metadata import inspect_file
from timelapse_maker.native import native_command, playback_cache_command, straighten_arguments
from timelapse_maker.runner import FFmpegRunner


def _arguments(size, k, tca):
    cx, cy = size[0] / 2, size[1] / 2
    centre = f'{cx},{cy},{1 / (cx**2 + cy**2)**.5}'
    args = ['--lens-stages', f'{centre},1,0,{k},0,0']
    if tca:
        args += ['--lens-tca', f'{centre},{tca}']
    return args


def _compare(binary, source, root, size, target, args, *, region=None, zoom=None, crop=(0, 0, 0, 0), prior=None):
    np = pytest.importorskip('numpy')
    images, base = [], []
    # Scaling the homogeneous matrix by two preserves its coordinates exactly
    # and bypasses the normalized-matrix gate. A prior binary needs no scaling.
    normalized, doubled = matrices(source, zoom)
    for i, (worker, matrix) in enumerate(((binary, normalized), (prior or binary, normalized if prior else doubled))):
        output = root / 'out' / f'still-{i}.png'
        cmd = command(worker, source, output, 1, *args, preview=True)
        if region:
            cmd.extend(('--output-region', ','.join(map(str, region))))
        geometry(cmd, matrix, size, crop, 'black', target)
        logs = run(cmd).stderr
        fields = {name: int(number) for name, number in re.findall(r'(\w+)=(\d+)', logs)}
        reserved = fields.get('geometry_lens_kernel_bytes', 0)
        assert reserved == (6145 * 8 if not i else 0), logs
        assert 'geometry_table_bytes' not in fields and 'geometry_row_cache_bytes' not in fields
        base.append(fields['working_memory_estimate'] - reserved)
        images.append(pixels(output, *(region[2:] if region else target)))
    if not prior:
        assert base[0] == base[1]
    assert images[0].max() > 0 and np.array_equal(*images)
    return images[0]


@pytest.mark.parametrize('k,tca,target,region', [
    (-.14, None, (321, 202), None),
    (.25, '1.001,0,0,.996,0,0', (200, 128), (2, 1, 172, 113)),
    (-.05, '1,.008,-.03,.96,-.01,.02', (150, 100), None),
    (.15, '1,.008,-.03,.96,-.01,.02', (64, 42), None),  # large footprints keep scalar weights
])
def test_nonuniform_lens_kernel_matches_scalar_rgb16(native_binary, tmp_path, k, tca, target, region):
    np = pytest.importorskip('numpy')
    size = 372, 252
    source = tmp_path / 'take.png'
    _profiled_png(source, np.random.default_rng(42).integers(0, 65536, size=(252, 372, 3), dtype='uint16'), None)
    args = _arguments(size, k, tca) + ['--stabilize-offset', '-4.375,3.8125']
    _compare(native_binary, source, tmp_path, size, target, args, crop=(4, 6, 360, 240), region=region, zoom=1.05263)


@pytest.mark.parametrize('offset', ['0.5', '0.5000000001', '0.4999999999'])
def test_half_codes_use_reference_rounding(native_binary, tmp_path, offset):
    np = pytest.importorskip('numpy')
    size = 198, 94
    y, x = np.mgrid[:94, :198]
    pattern = np.stack((x % 2, y % 2, (x + y) % 2), axis=-1).astype('uint16') * 65535
    source = tmp_path / 'tie.png'
    _profiled_png(source, pattern, None)
    args = _arguments(size, 0., '1,0,0,1,0,0') + ['--stabilize-offset', f'{offset},{offset}']
    image = _compare(native_binary, source, tmp_path, size, size, args)
    assert np.isin(image[0, 5:-5, 5:-5], [32767, 32768]).all()


def test_sparse_reduced_jpeg_lens_window_and_delivery(jpeg_sequence, tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, 'decode_device', lambda *_: None)
    monkeypatch.setenv('TIMELAPSE_THREADS', '1')
    original = jpeg_sequence.frames[0]
    for n in (2, 3, 4):
        original.with_name(f'J{n:04}.jpg').write_bytes(original.read_bytes())
    seq, = find_sequences(original.parent)
    shifts = curve(tmp_path / 'shifts.ptm', b'PTMSTAB1', [(0, 0), (.1, 0), (-.5, 1), (2, -3.25)])
    buffers = []
    for i, matrix in enumerate(matrices(original, 1.05263)):
        target = tmp_path / f'window-{i}.ptmcache'
        args = playback_cache_command(seq, target, indices=(0, 2, 3), decode_scale=2)
        geometry(args, matrix, (JW, JH), (10, 6, 72, 48), 'black', (22, 16))
        args += _arguments((JW, JH), -.12, '1.01,0,0,.99,0,0')
        args += ['--stabilize-file', str(shifts), '--stabilize-start', '0']
        logs = []
        assert FFmpegRunner().run(args, on_log=logs.append) == 0, logs
        assert ('geometry_lens_kernel_bytes=49160' in '\n'.join(logs)) == (i == 0)
        buffers.append(target.read_bytes())
    assert len(buffers[0]) == 32 + 22 * 16 * 3 * 3 and buffers[0] == buffers[1]
    settings = RenderSettings(codec_id='ffv1_mkv', lens_manual_enabled=True, lens_manual_amount=.07)
    logs = []
    args = native_command(seq, settings, tmp_path / 'delivery.mkv', [])
    assert FFmpegRunner().run(args, on_log=logs.append) == 0, logs
    assert 'geometry_lens_kernel_bytes' not in '\n'.join(logs)


@pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS'), reason='optional read-only Panasonic fixture')
def test_actual_panasonic_calibration_against_scalar_renderer(native_binary, tmp_path):
    source = Path(os.environ['PTM_REAL_PHOTOS']) / 'P1250061.JPG'
    if not source.is_file():
        pytest.skip('Panasonic sample unavailable')
    metadata = inspect_file(source)
    size = metadata['width'], metadata['height']
    assert size == (4592, 2584)
    profile = detected_lens_profile(metadata, size)
    assert profile is not None
    settings = RenderSettings(stabilize_enabled=True, lens_profile=profile)
    args = straighten_arguments(settings, source, stabilize_zoom=1.05263, metadata=metadata)
    assert '--lens-stages' in args
    flags = args[args.index('--lens-stages'):] + ['--decode-scale', '2', '--stabilize-offset', '-7.13,9.25']
    prior = os.environ.get('PTM_LENS_BASELINE')
    _compare(native_binary, source, tmp_path, size, (1280, 720), flags,
             zoom=1.05263, prior=Path(prior) if prior else None)
