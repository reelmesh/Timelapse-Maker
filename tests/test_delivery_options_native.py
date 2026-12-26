"""Small guarded encodes, pixel comparisons, and direct-worker rejection of unsupported controls."""
from dataclasses import replace
import hashlib

import pytest

from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video
from test_native import _matrix_icc, _profiled_png, native_binary, pixels, rgb16_sequence


@pytest.fixture
def clips(tmp_path, native_binary):
    import numpy as np
    source = tmp_path / 'camera'
    source.mkdir()
    y, x = np.mgrid[:96, :160]
    frame = np.stack((x * 390, y * 640, (x + y) * 215), axis=-1).astype('uint16')
    profile = _matrix_icc()
    for prefix in ('A', 'B'):
        for index in range(6):
            _profiled_png(source / f'{prefix}{index:03}.png', frame + index * 189, profile)
    return find_sequences(source)


def _movie(clips, folder, settings, *, combined=False):
    selected = clips if combined else clips[:1]
    project = Project(settings=settings, selected_sequences=tuple(map(SequenceRef.of, selected)), combine_sequences=combined)
    logs = []
    result = render_project(project, selected, folder, FFmpegRunner(), folder / 'cache', log=logs.append,
                            full_verification=True)
    assert result.success, (result.message, logs)
    assert not list(folder.glob('.ptm-*'))
    return result.completed[0], '\n'.join(logs)


@pytest.mark.parametrize('codec_id,speed,tune,profile,level,output_range', [
    ('h264_mp4', 'fast', 'film', 'main', '4.1', 'limited'),
    ('h264_mp4', 'medium', 'animation', 'baseline', '3.2', 'full'),
    ('h265_mp4', 'ultrafast', 'grain', '', '', 'limited'),
    ('h265_10bit_mp4', 'fast', 'fastdecode', '', '', 'full'),
    ('vp9_webm', 'fast', 'ssim', '', '', 'auto'),
    ('vp9_10bit_webm', 'medium', 'psnr', '', '', 'auto'),
    ('av1_webm', 'fast', 'ssim', '', '', 'auto'),
    ('av1_10bit_webm', 'medium', 'psnr', '', '', 'auto'),
    ('av1_12bit_webm', 'fast', 'ssim', '', '', 'auto'),
])
def test_custom_encoder_and_colour_controls(clips, tmp_path, codec_id, speed, tune, profile, level, output_range):
    settings = RenderSettings(codec_id=codec_id, enc_speed=speed, enc_tune=tune, enc_level=level, enc_profile=profile,
                              output_range=output_range, rate_control='bitrate', bitrate_kbps=1400,
                              metadata_mode='custom', metadata_comment='Dawn · Camera 1', output_colour='tag-bt709')
    movie, _ = _movie(clips, tmp_path / 'output', settings)
    info = inspect_video(movie)
    stream, = info['streams']
    assert info['comment_sha256'] == hashlib.sha256(settings.metadata_comment.encode()).hexdigest()
    assert stream['color_transfer'] == stream['color_primaries'] == 'bt709'
    if profile:
        assert profile in stream['profile'].lower()
        assert stream['level'] == int(level.replace('.', ''))
    if output_range != 'auto':
        assert stream['color_range'] == ('pc' if output_range == 'full' else 'tv')


@pytest.mark.parametrize('combined', [False, True])
@pytest.mark.parametrize('codec_id', ['vp9_webm', 'vp9_10bit_webm'])
def test_two_pass_video_uses_memory_only_and_preserves_every_frame(clips, tmp_path, combined, codec_id):
    settings = RenderSettings(codec_id=codec_id, enc_speed='fast', two_pass=True, rate_control='size', target_mib=1,
                              metadata_mode='none')
    movie, logs = _movie(clips, tmp_path / 'output', settings, combined=combined)
    assert 'encoding_pass=1/2' in logs and 'encoding_pass=2/2' in logs
    assert inspect_video(movie)['comment_sha256'] is None
    assert not list(tmp_path.rglob('*.log'))


def test_transfer_conversion_changes_rgb16_pixels_while_retagging_does_not(clips, tmp_path):
    import numpy as np
    frames = {}
    for value in ('source', 'tag-bt709', 'convert-bt709'):
        settings = RenderSettings(codec_id='ffv1_mkv', output_colour=value)
        movie, _ = _movie(clips, tmp_path / value, settings)
        frames[value] = pixels(movie, 160, 96)
        assert inspect_video(movie)['streams'][0]['color_transfer'] == ('iec61966-2-1' if value == 'source' else 'bt709')
    assert np.array_equal(frames['source'], frames['tag-bt709'])
    srgb = frames['source'] / 65535.
    linear = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + .055) / 1.055)**2.4)
    converted = np.where(linear < .018, 4.5 * linear, 1.099 * linear**.45 - .099)
    assert np.max(abs(frames['convert-bt709'] - converted * 65535)) <= 1


@pytest.mark.parametrize('algorithm', ['lanczos', 'bicubic', 'bilinear', 'area', 'neighbor', 'spline'])
def test_custom_sampling_and_sharpen_preserve_high_precision(clips, tmp_path, algorithm):
    import numpy as np
    settings = RenderSettings(codec_id='ffv1_mkv', scale_algorithm=algorithm, sharpen=32,
                              scale='custom', custom_width=96, custom_height=64,
                              pan_zoom_enabled=True, pan_zoom_start=(0, 0, 160, 96), pan_zoom_end=(20, 12, 120, 72))
    movie, _ = _movie(clips, tmp_path / 'sharpen', settings)
    result = pixels(movie, 96, 64)
    assert np.any(result % 257) and len(result) == 6
    if algorithm == 'bicubic':
        neutral, _ = _movie(clips, tmp_path / 'neutral', replace(settings, sharpen=0))
        assert not np.array_equal(result, pixels(neutral, 96, 64))


@pytest.mark.parametrize('args', [
    ('--option', 'tune', 'film:threads=20'), ('--option', 'b', '9000000'), ('--option', 'threads', '20'),
    ('--option', 'profile', 'high444'), ('--option', 'level', '9.9'), ('--two-pass', '6'),
    ('--output-colour', 'hdr'), ('--output-range', 'full'), ('--custom-sampler', '9')])
def test_raw_worker_rejects_conflicting_options_and_preserves_existing(clips, tmp_path, args):
    path = tmp_path / 'existing.mp4'
    path.write_bytes(b'old movie')
    command = native_command(clips[0], RenderSettings(), path, [])
    assert FFmpegRunner().run(command + list(args)) != 0
    assert path.read_bytes() == b'old movie'


def test_level_limits_and_untagged_colour_fail_before_publication(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    for settings in (RenderSettings(scale='1080p', enc_level='3.1'), RenderSettings(output_colour='convert-bt709')):
        path = tmp_path / 'out.mp4'
        command = native_command(seq, settings, path, [])
        assert FFmpegRunner().run(command + ['--preflight', '1']) != 0
        assert not path.exists()
