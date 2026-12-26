"""Guarded native smoke checks for the folder itself. No Resolve installation or API is used."""
import json

import pytest

from timelapse_maker.engine import BROADCAST_RATES, RenderSettings
from timelapse_maker.project import Crop, Project, SequenceRef
from timelapse_maker.resolve_handoff import publish_handoff, review_handoff
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video
from test_delivery_clock import native_binary, takes


def test_native_proxy_keeps_small_original_and_crop_in_one_delivery(takes, tmp_path):
    refs = tuple(map(SequenceRef.of, takes))
    project = Project(selected_sequences=refs, crops=((refs[1], Crop(True, 40, 12, 96, 120)),))
    plan = review_handoff(project, takes, tmp_path / 'small', profile='prores', full_verification=True)
    expected = [[256, 144], [96, 120]]
    assert [asset['proxy_size'] for asset in plan.summary()['sample_assets']] == expected
    result = publish_handoff(plan, FFmpegRunner())
    assert result.success, result.message
    folder, = result.completed
    data = json.loads((folder / 'manifest.json').read_text())
    assert len(data['assets']) == 2
    for asset, size in zip(data['assets'], expected):
        assert asset['size'] == asset['proxy_size'] == size
        for key in ('master', 'proxy'):
            video = inspect_video(folder / asset[key])['streams'][0]
            assert [video['width'], video['height']] == size and video['frames'] == 5


@pytest.mark.parametrize('profile,combined', [('prores', False), ('dnxhr', True)])
def test_verified_media_and_corrected_photos_are_relocatable(takes, tmp_path, profile, combined):
    rate = '24000/1001'
    tc = '01:02:03:04'
    settings = RenderSettings(codec_id='prores_mov', timecode=tc, rate=rate, output_fps=BROADCAST_RATES[rate],
                              scale='custom', custom_width=256, custom_height=144,
                              metadata_mode='custom', metadata_comment='do not share',
                              trim_cuts=((1, 2),), hold_seconds=1 / 24)
    refs = tuple(map(SequenceRef.of, takes))
    project = Project(settings=settings, selected_sequences=refs, combine_sequences=combined)
    project = project.with_markers(refs[0], (1, 4))
    plan = review_handoff(project, takes, tmp_path / 'handoff', profile=profile, photos=True, full_verification=True)
    logs = []
    result = publish_handoff(plan, FFmpegRunner(), log=logs.append)
    assert result.success, (result.message, logs)
    folder = result.completed[0].rename(tmp_path / 'moved')
    data = json.loads((folder / 'manifest.json').read_text())
    assert data['frames'] == 10 and data['markers'][0]['status'] == 'excluded'
    assert data['markers'][1]['duration'] == 2
    assert len(list((folder / 'Photographs').glob('*/*.png'))) == 10
    for asset in data['assets']:
        for key in ('master', 'proxy'):
            report = inspect_video(folder / asset[key])
            video, track = report['streams']
            assert report['comment_sha256'] is None
            assert video['avg_rate'] == rate and track['timecode'] == video['timecode'] == tc
            assert video['frames'] == asset['frames'] == (10 if combined else 5)
            assert [video['width'], video['height']] == asset['size']
