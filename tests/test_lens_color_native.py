"""Bounded RGB16 Lens vignetting and lateral colour (TCA) acceptance; native/media work belongs to the primary queue.

An identity Lens stage keeps geometry exact, so references are per source pixel. The colour
arguments are written directly into the worker command, independent of Python planning.
"""
from dataclasses import replace
import json
import math
import os
import subprocess

import pytest

from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels, rgb16_sequence

guarded = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')
IDENTITY_LENS = '48,32,.02,1,0,0,0,0'
NORM = 1/math.hypot(48, 32)  # Corners of the 96x64 fixture sit at radius 1.


def settings(**changes):
    return replace(RenderSettings(codec_id='ffv1_mkv', lens_manual_enabled=True, lens_manual_amount=.08), **changes)


def command(sequence, path, arguments, edited=None):
    result = native_command(sequence, edited or settings(), path, [])
    if '--lens-stages' in result:
        arguments = {'--lens-stages': IDENTITY_LENS, **arguments}
    for flag, value in arguments.items():
        if flag in result: result[result.index(flag)+1] = value
        else: result += [flag, value]
    return result


def export(sequence, path, arguments):
    logs = []
    assert FFmpegRunner().run(command(sequence, path, arguments), on_log=logs.append) == 0, logs
    return pixels(path, 96, 64)


def sequence_of(folder, image, count=2):
    folder.mkdir()
    for index in range(count):
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', '96x64', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff',
                        str(folder/f'A{index+1:04d}.tif')], input=image.astype('<u2').tobytes(),
                       capture_output=True, check=True)
    return find_sequences(folder)[0]


def srgb_decode(code):
    np = pytest.importorskip('numpy'); v = code/65535
    return np.where(v <= .04045, v/12.92, ((v+.055)/1.055)**2.4)


def srgb_encode(linear):
    np = pytest.importorskip('numpy'); v = np.clip(linear, 0, 1)
    return np.floor(65535*np.where(v <= .0031308, v*12.92, 1.055*v**(1/2.4)-.055)+.5)


def vignetting_reference(image, k, strength):
    np = pytest.importorskip('numpy'); y, x = np.mgrid[:64, :96]
    s = ((x+.5-48)**2+(y+.5-32)**2)*NORM**2
    gain = (1/(1+k[0]*s+k[1]*s*s+k[2]*s**3))**strength
    return srgb_encode(srgb_decode(image.astype(float))*gain[..., None])


def tca_reference(plane, coefficients):
    """Lanczos-3 at unit scale with black extension, at c+(p-c)*(v+c*r+b*r^2) in edge coordinates."""
    np = pytest.importorskip('numpy'); output = np.zeros((64, 96))
    scale, linear, quadratic = coefficients
    for y in range(64):
        for x in range(96):
            dx, dy = x+.5-48, y+.5-32
            r = math.hypot(dx, dy)*NORM; s = scale+linear*r+quadratic*r*r
            u, v = 48+dx*s-.5, 32+dy*s-.5
            xs = np.arange(math.ceil(u-3), math.floor(u+3)+1); ys = np.arange(math.ceil(v-3), math.floor(v+3)+1)
            xx, yy = u-xs, v-ys
            wx = np.sinc(xx)*np.sinc(xx/3)*(np.abs(xx) < 3); wx /= wx.sum()
            wy = np.sinc(yy)*np.sinc(yy/3)*(np.abs(yy) < 3); wy /= wy.sum()
            vx, vy = (xs >= 0) & (xs < 96), (ys >= 0) & (ys < 64)
            output[y, x] = np.einsum('yx,y,x->', plane[np.ix_(ys[vy], xs[vx])].astype(float), wy[vy], wx[vx])
    return np.floor(np.clip(output, 0, 65535)+.5)


@guarded
@pytest.mark.parametrize('level,k,strength', [(32768, (-.3, .1, -.02), 1.), (60000, (-.45, .05, 0.), .6),
                                              (32768, (.2, 0., 0.), 2.)])
def test_vignetting_matches_linear_light_reference(native_binary, tmp_path, level, k, strength):
    np = pytest.importorskip('numpy')
    grey = np.full((64, 96, 3), level, dtype='<u2')
    sequence = sequence_of(tmp_path/'grey', grey)
    actual = export(sequence, tmp_path/'vignetting.mkv',
                    {'--lens-vignetting': ','.join(map(repr, (48., 32., NORM, *k, strength)))})
    expected = vignetting_reference(grey, k, strength)
    assert len(actual) == 2 and int(np.abs(actual.astype('int32')-expected).max()) <= 1
    corner, center = actual[0, 0, 0, 0], actual[0, 31, 47, 0]
    assert abs(int(center)-level) <= 1 and (corner > center) == (k[0] < 0)
    if level == 60000: assert actual.max() == 65535  # Gains above full scale clip.


@guarded
@pytest.mark.parametrize('vignetting', ['48,32,0.02,-0.3,0.1,-0.02,0', '48,32,0.02,0,0,0,1'])
def test_neutral_vignetting_preserves_every_source_bit(rgb16_sequence, tmp_path, vignetting):
    np = pytest.importorskip('numpy'); sequence, original = rgb16_sequence
    actual = export(sequence, tmp_path/'neutral.mkv', {'--lens-vignetting': vignetting})
    assert np.array_equal(actual, original) and np.any(actual % 257)


@guarded
def test_tca_moves_red_and_blue_edges_against_reference(native_binary, tmp_path):
    np = pytest.importorskip('numpy'); y, x = np.mgrid[:64, :96]
    disc = np.where(np.hypot(x+.5-48, y+.5-32) < 20, 65535, 0)
    image = np.repeat(disc[..., None], 3, axis=-1).astype('<u2')
    sequence = sequence_of(tmp_path/'disc', image)
    red, blue = (1.01, 0., 0.), (.99, 0., 0.)
    actual = export(sequence, tmp_path/'tca.mkv',
                    {'--lens-tca': ','.join(map(repr, (48., 32., NORM, *red, *blue)))})[0].astype('int32')
    assert np.array_equal(actual[..., 1], disc)  # Green keeps the identity sample path.
    for channel, coefficients in ((0, red), (2, blue)):
        error = int(np.abs(actual[..., channel]-tca_reference(disc, coefficients)).max())
        assert error <= 1, (channel, error)
    # Red samples 1% further out, so its disc shrinks; blue samples further in, so its disc grows.
    assert actual[..., 0].sum() < actual[..., 1].sum() < actual[..., 2].sum()


@guarded
def test_identity_tca_preserves_every_source_bit(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy'); sequence, original = rgb16_sequence
    actual = export(sequence, tmp_path/'identity.mkv', {'--lens-tca': '48,32,0.02,1,0,0,1,0,0'})
    assert np.array_equal(actual, original)
    capabilities = json.loads(subprocess.check_output([os.environ['TIMELAPSE_RENDERER'], '--capabilities'], timeout=5))
    assert capabilities['lens_vignetting'] and capabilities['lens_tca']


@guarded
@pytest.mark.parametrize('flag,value', [
    ('--lens-vignetting', '48,32,0.02,0,0,0'), ('--lens-vignetting', '48,32,0,0,0,0,1'),
    ('--lens-vignetting', '48,32,0.02,nan,0,0,1'), ('--lens-vignetting', '48,32,0.02,0,0,0,2.5'),
    ('--lens-vignetting', f'48,32,{NORM!r},-2,0,0,1'),
    ('--lens-tca', '48,32,0.02,1,0,0,1,0'), ('--lens-tca', f'48,32,{NORM!r},.3,0,0,1,0,0'),
    ('--lens-tca', f'48,32,{NORM!r},1,0,-3,1,0,0')])
def test_invalid_color_correction_preserves_previous_output(rgb16_sequence, tmp_path, flag, value):
    sequence, _ = rgb16_sequence
    destination = tmp_path/'previous.mkv'; destination.write_bytes(b'previous export')
    assert FFmpegRunner().run([*command(sequence, destination, {flag: value}), '--preflight', '1']) != 0
    assert destination.read_bytes() == b'previous export' and not list(tmp_path.glob('.ptm-job-*'))


@guarded
@pytest.mark.parametrize('flag,value', [('--lens-vignetting', '48,32,0.02,-0.3,0,0,1'),
                                        ('--lens-tca', '48,32,0.02,1.01,0,0,0.99,0,0')])
def test_color_correction_requires_lens_stages(rgb16_sequence, tmp_path, flag, value):
    sequence, _ = rgb16_sequence
    edited = settings(lens_manual_enabled=False)
    full = command(sequence, tmp_path/'nolens.mkv', {flag: value}, edited)
    assert '--lens-stages' not in full and FFmpegRunner().run([*full, '--preflight', '1']) != 0
