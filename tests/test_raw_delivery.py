"""Uncompressed output storage, sustained playback rate and video-to-video admission."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker import size_estimate, video_convert
from timelapse_maker.editor_check import editor_check
from timelapse_maker.engine import CODECS, RenderSettings
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video
from test_native import native_binary, rgb16_sequence
from test_video_convert import local
from test_video_inspect_native import _render


@pytest.mark.parametrize('codec,bpp', [('raw_rgb_mov', 6), ('raw_yuv_mov', 2)])
def test_reserve_and_playback_rate_for_camera_size(tmp_path, monkeypatch, codec, bpp):
    settings = RenderSettings(codec_id=codec)
    w, h, count = 4592, 2584, 2000
    payload, rate = size_estimate.uncompressed_demand(settings, w, h, count)
    assert (payload, rate) == (w * h * bpp * count, w * h * bpp * 24)
    assert size_estimate.estimate_bytes(settings, w, h, count, 24) == payload
    check = editor_check(settings, w, h, count)
    assert any(f'{rate/1e6:.1f} MB/s' in warning for warning in check['warnings'])
    demand = ((payload, rate), count)
    monkeypatch.setattr(size_estimate.shutil, 'disk_usage', lambda directory: SimpleNamespace(
        free=size_estimate.OUTPUT_RESERVE_BYTES + payload + (1 << 20) + count * 128))
    notes = []
    size_estimate.check_uncompressed_space(tmp_path, [demand], notes.append)
    assert len(notes) == 1 and 'MB/s' in notes[0]
    with pytest.raises(ValueError, match='5 GiB'):
        size_estimate.check_uncompressed_space(tmp_path, [demand, demand])


@pytest.mark.parametrize('options,count', [
    ({}, 12), ({'start': '0.25'}, 6), ({'end': '0.20'}, 5),
    ({'interval': '0.1'}, 5), ({'indexes': (1, 3, 4)}, 3),
    ({'output_fps': '30000/1001'}, 15)])
def test_conversion_admission_uses_requested_duration_or_sampling(local, options, count):
    source, output, _ = local
    review = video_convert.review_conversion(source, output.with_suffix('.mov'), mode='transcode',
                                            codec_id='raw_rgb_mov', **options)
    assert review.raw_demand()[1] == count
    assert review.summary()['estimated_bytes'] == 16 * 8 * 6 * count


def test_unknown_duration_needs_an_explicit_end_or_indexes(local):
    source, output, metadata = local
    metadata['duration_us'] = None
    with pytest.raises(ValueError, match='known duration'):
        video_convert.review_conversion(source, output.with_suffix('.mov'), mode='transcode', codec_id='raw_rgb_mov')


def test_failed_storage_check_prevents_any_render_even_during_validation(rgb16_sequence, tmp_path, monkeypatch):
    seq, _ = rgb16_sequence
    project = Project(settings=RenderSettings(codec_id='raw_rgb_mov'), selected_sequences=(SequenceRef.of(seq),))
    runner = FFmpegRunner()
    runner.run = Mock(side_effect=AssertionError('admission must precede any encoder open'))
    monkeypatch.setattr(size_estimate.shutil, 'disk_usage', lambda directory: SimpleNamespace(
        free=size_estimate.OUTPUT_RESERVE_BYTES + 1024))
    result = render_project(project, [seq], tmp_path / 'new', runner, tmp_path / 'cache', validate_only=True)
    assert not result.success and 'Uncompressed' in result.message and '5 GiB' in result.message
    assert not list((tmp_path / 'new').iterdir())


@pytest.mark.parametrize('profile', ['raw_rgb_mov', 'raw_yuv_mov', 'huffyuv_mkv', 'ffvhuff_mkv',
                                      'av1_webm', 'av1_10bit_webm', 'av1_12bit_webm'])
def test_local_transcode_and_reopen(native_binary, tmp_path, profile):
    movie, _ = _render(tmp_path, RenderSettings(codec_id='ffv1_mkv'), count=5)
    target = tmp_path / ('converted' + CODECS[profile].extension)
    review = video_convert.review_conversion(movie, target, mode='transcode', codec_id=profile,
                                            indexes=(0, 2, 4))
    logs = []
    result = video_convert.convert_video(review, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    video, = inspect_video(target)['streams']
    assert video['decoder_available'] and video['pixel_format'] == CODECS[profile].pix_fmt
    assert video['frames'] in (None, 3)
