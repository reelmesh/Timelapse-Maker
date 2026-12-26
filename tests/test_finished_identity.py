"""Finished windows are per source photograph and include the actual sampling path."""
from dataclasses import replace
import os

import pytest

from timelapse_maker import metadata
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.native import _recipe_files, finished_pixel_settings, finished_window_recipe


CROP = RenderSettings(crop_enabled=True, crop_width=2048, crop_height=1152)


def test_draft_encoding_and_clock_keep_pending_finished_window():
    delivery = replace(CROP, codec_id='prores_mov', output_basename='Resolve', metadata_mode='custom',
                       metadata_comment='alternate', input_fps=20, output_fps=24000 / 1001,
                       rate='24000/1001', timecode='01:00:00:00', retime_enabled=True,
                       retime_speed=2, hold_seconds=2)
    compression = replace(CROP, crf=19, enc_speed='fast', enc_profile='high',
                          rate_control='bitrate', bitrate_kbps=32000)
    assert finished_pixel_settings(CROP) is CROP
    assert finished_pixel_settings(delivery) == finished_pixel_settings(compression) == CROP
    assert delivery.timecode == '01:00:00:00'


@pytest.mark.parametrize('change', [
    dict(crop_x=8), dict(trim_start=2), dict(trim_cuts=((10, 15),)),
    dict(deflicker_enabled=True), dict(stabilize_enabled=True), dict(scale_algorithm='bicubic'),
    dict(sharpen=12), dict(output_colour='convert-bt709'), dict(output_range='limited'),
    dict(temporal_effects=(('blend', 3, 0.5),)),
])
def test_finished_memo_reacts_to_pixel_edits(change):
    settings = replace(CROP, codec_id='prores_mov', **change)
    assert finished_pixel_settings(settings) == replace(CROP, **change) != CROP


def test_original_scale_custom_sampler_changes_finished_cache_identity(tmp_path, monkeypatch):
    monkeypatch.setenv('TIMELAPSE_PREVIEW_BACKEND', 'cpu')
    monkeypatch.setattr(metadata, 'inspect_file', lambda _path: {'width': 4592, 'height': 2584})
    photo = tmp_path / 'take0001.jpg'
    photo.write_bytes(b'photo')
    sequence = Sequence(tmp_path, 'take', '.jpg', 1, 4, (photo,))
    default_key, plan, default = finished_window_recipe(sequence, CROP)
    custom_key, custom_plan, custom = finished_window_recipe(sequence, replace(CROP, scale_algorithm='bicubic'))
    assert plan == custom_plan
    assert default_key != custom_key
    command = ['--filter', 'viewer', '--gpu-filter', 'viewer', '--backend', 'cpu',
               '--crop-x', '0', '--crop-y', '0', '--crop-width', '0', '--crop-height', '0']
    assert custom(command, 0) == default(command, 0) + ['--custom-sampler', '1']


@pytest.mark.parametrize('which', ['renders', 'recipes', 'key', 'during-publication'])
def test_snapshot_directory_redirection_cannot_replace_unrelated_files(tmp_path, monkeypatch, which):
    source = tmp_path / 'analysis'
    source.write_bytes(b'corrected offsets')
    root = tmp_path / 'renders' / 'recipes'
    unrelated = tmp_path / 'other'
    unrelated.mkdir()
    sentinel = unrelated / 'offsets.ptm'
    sentinel.write_bytes(b'keep')
    inputs = {'offsets.ptm': source}
    key, _ = _recipe_files({}, inputs, None, lambda: False)
    if which == 'during-publication':
        replace_file = os.replace

        def redirect(*args, **kwargs):
            folder = root / key
            folder.rename(root / 'moved')
            folder.symlink_to(unrelated)
            return replace_file(*args, **kwargs)

        monkeypatch.setattr(os, 'replace', redirect)
        failure = pytest.raises(ValueError, match='folder changed')
    else:
        redirect = {'renders': root.parent, 'recipes': root, 'key': root / key}[which]
        redirect.parent.mkdir(parents=True, exist_ok=True)
        redirect.symlink_to(unrelated)
        failure = pytest.raises(OSError)
    with failure:
        _recipe_files({}, inputs, root, lambda: False)
    assert sentinel.read_bytes() == b'keep'
    assert list(unrelated.iterdir()) == [sentinel]
    assert not list(tmp_path.rglob('.recipe-*'))


def test_cancelled_snapshot_removes_private_partial(tmp_path):
    source = tmp_path / 'analysis'
    source.write_bytes(b'offsets')
    root = tmp_path / 'renders' / 'recipes'
    with pytest.raises(ValueError, match='cancelled'):
        _recipe_files({}, {'offsets.ptm': source}, root, lambda: True)
    assert list(root.iterdir()) == []
