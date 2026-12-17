"""CUDA spatial resampling parity with the CPU worker; real device, primary guarded queue only.

Each case exports the same 16-bit fixture with FFV1 on CPU and CUDA; every decoded sample
must agree within one 16-bit code value.
"""
from dataclasses import replace
import math
import os
import struct
import subprocess

import pytest

from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER') or os.environ.get('PTM_TEST_GPU') != 'cuda',
                                reason='requires the primary guarded native queue and PTM_TEST_GPU=cuda')
W, H = 96, 64
NORM = 1/math.hypot(W/2, H/2)
LENS = {'lens_manual_enabled': True, 'lens_manual_amount': .08}
PERSPECTIVE = {'straighten_enabled': True, 'straighten_mode': 'perspective',
               'straighten_edge_a': (8., 6., 3., 58.), 'straighten_edge_b': (87., 2., 93., 61.)}
PAN = {'pan_zoom_enabled': True, 'pan_zoom_start': (0, 0, 96, 64), 'pan_zoom_end': (12, 8, 48, 32),
       'pan_zoom_motion': 'linear'}
CASES = {
    'lens': (LENS, {}),
    'lens_vignetting_tca': ({**LENS, 'lens_manual_amount': -.12},
                            {'--lens-vignetting': f'48,32,{NORM!r},-0.3,0.1,-0.02,1',
                             '--lens-tca': f'48,32,{NORM!r},1.01,0,0,0.99,0,0'}),
    'lens_crop': ({**LENS, 'crop_enabled': True, 'crop_x': 8, 'crop_y': 6, 'crop_width': 72, 'crop_height': 48}, {}),
    'perspective_black': ({**PERSPECTIVE, 'straighten_auto_fill': False}, {}),
    'perspective_clamp': ({**PERSPECTIVE, 'straighten_auto_fill': True}, {}),
    'pan_zoom_lens': ({**LENS, **PAN}, {}),
    'warp_lens': ({**LENS, 'warp_enabled': True, 'warp_points': ((.5, .5, .04, -.03), (.25, .7, -.02, .02))}, {}),
    'downscale_integer': ({**LENS, 'straighten_enabled': True, 'straighten_angle': 7., 'straighten_auto_fill': False,
                           'scale': 'custom', 'custom_width': 24, 'custom_height': 16}, {}),
    'downscale_fractional': ({**LENS, 'scale': 'custom', 'custom_width': 40, 'custom_height': 26}, {}),
    # ~16x minification: ~100x100 taps per pixel exercises GPU accumulation precision.
    'downscale_strong': ({**LENS, 'scale': 'custom', 'custom_width': 6, 'custom_height': 4}, {}),
}


@pytest.fixture
def detailed_sequence(tmp_path, native_binary):
    """Full-range gradients, hard edges and noise; each frame differs."""
    np = pytest.importorskip('numpy'); rng = np.random.default_rng(1234)
    y, x = np.mgrid[:H, :W]
    base = np.stack([x*65535/(W-1), y*65535/(H-1), ((x//6+y//6) % 2)*65535.], axis=-1)
    base[20:44, 30:66] = (65535, 0, 65535)  # Sharp block exercises Lanczos ringing and clipping.
    folder = tmp_path/'source'; folder.mkdir()
    for index in range(3):
        image = np.clip(np.roll(base, 5*index, axis=1)+rng.normal(0, 1500, base.shape), 0, 65535).astype('<u2')
        image[0, 0], image[-1, -1] = 0, 65535
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', f'{W}x{H}', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff',
                        str(folder/f'A{index+1:04d}.tif')], input=image.tobytes(), capture_output=True, check=True)
    return find_sequences(folder)[0]


def command(sequence, path, changes, overrides):
    result = native_command(sequence, replace(RenderSettings(codec_id='ffv1_mkv'), **changes), path, [])
    for flag, value in overrides.items():
        if flag in result: result[result.index(flag)+1] = value
        else: result += [flag, value]
    return result


def run(monkeypatch, backend, sequence, path, changes, overrides):
    monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
    logs = []
    code = FFmpegRunner().run(command(sequence, path, changes, overrides), on_log=logs.append)
    return code, '\n'.join(logs)


def output_size(changes):
    if changes.get('scale') == 'custom': return changes['custom_width'], changes['custom_height']
    if changes.get('crop_enabled'): return changes['crop_width'], changes['crop_height']
    return W, H


@pytest.mark.parametrize('case', CASES)
def test_cuda_spatial_matches_cpu_within_one_code_value(detailed_sequence, tmp_path, monkeypatch, case):
    np = pytest.importorskip('numpy'); changes, overrides = CASES[case]
    decoded = {}
    for backend in ('cpu', 'cuda'):
        path = tmp_path/f'{backend}.mkv'
        code, logs = run(monkeypatch, backend, detailed_sequence, path, changes, overrides)
        assert code == 0, logs
        assert f'spatial_backend={backend}' in logs, logs
        decoded[backend] = pixels(path, *output_size(changes)).astype('int32')
    cpu, cuda = decoded['cpu'], decoded['cuda']
    assert cpu.shape == cuda.shape and len(cpu) >= 2
    if case != 'downscale_strong':  # 16x averaging cannot reach the extremes
        assert cpu.min() < 1000 and cpu.max() > 64535  # The comparison covers the full 16-bit range.
    error = int(np.abs(cpu-cuda).max())
    assert error <= 1, (case, error, np.argwhere(np.abs(cpu-cuda) > 1)[:8].tolist())


@pytest.mark.parametrize('overrides', [{'--lens-stages': '48,32,.02,1,0,-2,0,0'},
                                       {'--lens-tca': f'48,32,{NORM!r},.3,0,0,1,0,0'}])
def test_cuda_fails_like_cpu_on_unstable_lens(detailed_sequence, tmp_path, monkeypatch, overrides):
    for backend in ('cpu', 'cuda'):
        destination = tmp_path/f'{backend}.mkv'; destination.write_bytes(b'previous export')
        code, logs = run(monkeypatch, backend, detailed_sequence, destination, LENS, overrides)
        assert code != 0, (backend, logs)
        assert destination.read_bytes() == b'previous export' and not list(tmp_path.glob('.ptm-job-*')), backend


def test_auto_falls_back_to_cpu_without_cuda_module(detailed_sequence, tmp_path, monkeypatch):
    empty = tmp_path/'no-gpu'; empty.mkdir()
    monkeypatch.setenv('TIMELAPSE_GPU_DIR', str(empty))
    code, logs = run(monkeypatch, 'auto', detailed_sequence, tmp_path/'auto.mkv', LENS, {})
    assert code == 0 and 'spatial_backend=cpu' in logs and 'spatial_backend=cuda' not in logs, logs
    code, logs = run(monkeypatch, 'cuda', detailed_sequence, tmp_path/'cuda.mkv', LENS, {})
    assert code != 0 and 'requested GPU backend unavailable' in logs, logs
    assert not (tmp_path/'cuda.mkv').exists() and not list(tmp_path.glob('.ptm-job-*'))


# Reduced JPEG decodes: odd sizes make ceil(full/2^k) and fractional crop tap limits non-trivial.
JW, JH = 98, 66
JNORM = 1/math.hypot(JW/2, JH/2)
JCROP = {'crop_enabled': True, 'crop_x': 10, 'crop_y': 6, 'crop_width': 72, 'crop_height': 48}
# Perspective guides must lie inside the crop (Straighten validates them against the cropped frame).
JPERSPECTIVE = {**PERSPECTIVE, 'straighten_edge_a': (14., 10., 12., 50.), 'straighten_edge_b': (78., 8., 80., 52.)}
REDUCED = {  # decode scale, settings, flag overrides, output size
    'lens_vignetting_tca': (4, {**LENS, 'lens_manual_amount': -.12},
                            {'--lens-vignetting': f'49,33,{JNORM!r},-0.3,0.1,-0.02,1',
                             '--lens-tca': f'49,33,{JNORM!r},1.01,0,0,0.99,0,0'}, (JW, JH)),
    'lens_crop': (2, {**LENS, **JCROP}, {}, (72, 48)),
    'perspective_crop_clamp': (4, {**JPERSPECTIVE, **JCROP, 'straighten_auto_fill': True, 'scale': 'custom',
                                   'custom_width': 24, 'custom_height': 16}, {}, (24, 16)),
    'perspective_crop_black': (8, {**JPERSPECTIVE, **JCROP, 'straighten_auto_fill': False}, {}, (72, 48)),
}


@pytest.fixture
def jpeg_sequence(tmp_path, native_binary):
    np = pytest.importorskip('numpy'); rng = np.random.default_rng(99)
    y, x = np.mgrid[:JH, :JW]
    image = np.stack([x*255/(JW-1), y*255/(JH-1), ((x//5+y//5) % 2)*255.], axis=-1)
    image[18:40, 30:66] = (255, 0, 255)
    image = np.clip(image+rng.normal(0, 6, image.shape), 0, 255).astype('u1')
    folder = tmp_path/'jpeg'; folder.mkdir()
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb24',
                    '-video_size', f'{JW}x{JH}', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'mjpeg', '-q:v', '2',
                    '-pix_fmt', 'yuvj444p', str(folder/'J0001.jpg')], input=image.tobytes(), capture_output=True, check=True)
    return find_sequences(folder)[0]


@pytest.mark.parametrize('case', REDUCED)
def test_cuda_spatial_matches_cpu_on_reduced_decode(jpeg_sequence, tmp_path, monkeypatch, case):
    """Still preview of a JPEG IDCT-reduced decode: geometry in full-source pixels, taps in decoded pixels."""
    np = pytest.importorskip('numpy'); scale, changes, overrides, size = REDUCED[case]
    decoded = {}
    for backend in ('cpu', 'cuda'):
        path = tmp_path/backend/'still.png'; path.parent.mkdir()
        arguments = command(jpeg_sequence, path, changes, overrides)
        while '--option' in arguments:
            index = arguments.index('--option'); del arguments[index:index+3]
        gpu_filter = arguments[arguments.index('--gpu-filter')+1].replace('format=gbrp16le', 'format=rgb48be')
        # As preview.py: the sampler reads the decode directly; scaling happens in the geometry pass.
        for flag, value in {'--input': str(jpeg_sequence.frames[0]), '--encoder': 'png', '--pixel-format': 'rgb48be',
                            '--backend': backend, '--filter': 'format=gbrp16le', '--gpu-filter': gpu_filter}.items():
            arguments[arguments.index(flag)+1] = value
        arguments += ['--still-preview', '1', '--decode-scale', str(scale)]
        logs = []
        code = FFmpegRunner().run(arguments, on_log=logs.append)
        logs = '\n'.join(logs)
        assert code == 0, logs
        assert f'spatial_backend={backend}' in logs and f'decode_lowres={scale.bit_length()-1}' in logs, logs
        decoded[backend] = pixels(path, *size).astype('int32')
    cpu, cuda = decoded['cpu'], decoded['cuda']
    assert cpu.shape == cuda.shape and cpu.max() > 30000
    error = int(np.abs(cpu-cuda).max())
    assert error <= 1, (case, error, np.argwhere(np.abs(cpu-cuda) > 1)[:8].tolist())


@pytest.mark.parametrize('fill', [False, True])
def test_cuda_spatial_matches_cpu_with_stabilize_shift(detailed_sequence, tmp_path, monkeypatch, fill):
    """Per-frame shifts, the first one zero: a stabilized crop samples the whole source on both backends."""
    np = pytest.importorskip('numpy')
    offsets = tmp_path/'offsets'
    rows = ((0., 0.), (3.25, -2.5), (-1.5, 4.))
    offsets.write_bytes(struct.pack('<8sII', b'PTMSTAB1', len(rows), 16) + b''.join(struct.pack('<2d', *r) for r in rows))
    changes = {'straighten_enabled': True, 'straighten_angle': 2., 'straighten_auto_fill': fill,
               'crop_enabled': True, 'crop_x': 8, 'crop_y': 6, 'crop_width': 72, 'crop_height': 48}
    overrides = {'--stabilize-file': str(offsets), '--stabilize-start': '0'}
    decoded = {}
    # Explicit --backend cuda still rejects Stabilize; auto must pick the CUDA module.
    for backend, expected in (('cpu', 'cpu'), ('auto', 'cuda')):
        path = tmp_path/f'{backend}.mkv'
        code, logs = run(monkeypatch, backend, detailed_sequence, path, changes, overrides)
        assert code == 0, logs
        assert f'spatial_backend={expected}' in logs, logs
        decoded[expected] = pixels(path, 72, 48).astype('int32')
    cpu, cuda = decoded['cpu'], decoded['cuda']
    assert cpu.shape == cuda.shape and len(cpu) == 3
    error = int(np.abs(cpu-cuda).max())
    assert error <= 1, (fill, error, np.argwhere(np.abs(cpu-cuda) > 1)[:8].tolist())
