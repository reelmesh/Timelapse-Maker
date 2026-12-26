"""Non-destructive output sizing, including real edited and spatial preview pixels."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess

import pytest

from timelapse_maker import native, presets
from timelapse_maker.engine import RenderSettings, Sequence, find_sequences, render_settings_from_dict, scale_filter
from timelapse_maker.preview import frame_preview, output_size
from timelapse_maker.project import Project, SequenceRef, load_project, save_project
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video
from test_native import _profiled_png, native_binary, pixels, rgb16_sequence


def _custom(policy, width=64, height=64, **options):
    return RenderSettings(codec_id='ffv1_mkv', scale='custom', scale_policy=policy,
                          custom_width=width, custom_height=height, **options)


def test_old_preset_preserves_resize_and_omitted_scale(tmp_path):
    values = dict(scale='custom', custom_width=33, custom_height=42)
    (tmp_path / 'Legacy.json').write_text(json.dumps(values))
    old = presets.load_export_preset('Legacy', tmp_path)
    assert old.scale_policy == 'legacy'
    assert scale_filter(old) == 'scale=33:42:flags=lanczos'
    assert output_size(old, (96, 64)) == (33, 42)
    assert scale_filter(RenderSettings(scale='custom')) == ''
    assert presets.apply_export_preset(_custom('pad'), old).scale_policy == 'legacy'


@pytest.mark.parametrize('policy', ['fit', 'limit', 'crop', 'pad'])
def test_framing_policy_survives_project_and_preset(policy, tmp_path):
    original = _custom(policy, 1080, 1920)
    file = tmp_path / 'framing.tlmaker'
    save_project(Project(settings=original), file)
    assert load_project(file).settings == original
    presets.save_export_preset('Tall', original, tmp_path)
    assert presets.load_export_preset('Tall', tmp_path) == original
    assert output_size(original, (4592, 2584)) == ((1080, 608) if policy in ('fit', 'limit') else (1080, 1920))
    assert output_size(replace(original, crop_enabled=True, crop_width=200, crop_height=400),
                       (4592, 2584)) == {'fit': (960, 1920), 'limit': (200, 400)}.get(policy, (1080, 1920))


@pytest.mark.parametrize('fields', [
    {'scale_policy': 'zoom'}, {'scale_policy': None}, {'scale_policy': []}, {'scale_policy': 'fit,scale=12:-2'},
    {'scale': 'original'}, {'scale': '720p'}, {'custom_width': None}, {'custom_width': 0},
    {'custom_width': 32770}, {'custom_height': 32767}, {'custom_height': True}, {'custom_height': '8,format=rgb24'},
])
def test_untrusted_scale_policy_and_limits_are_rejected(fields):
    values = dict(scale='custom', custom_width=48, custom_height=48, scale_policy='fit')
    with pytest.raises(ValueError):
        render_settings_from_dict({**values, **fields})


@pytest.mark.parametrize('policy', ['crop', 'pad'])
def test_gpu_cannot_ignore_framing(policy, tmp_path, monkeypatch):
    monkeypatch.setattr(native, 'native_executable', lambda: Path('/mock/native'))
    sequence = Sequence(tmp_path, 'A', '.tif', 1, 4, (tmp_path / 'A0001.tif',))
    destination = tmp_path / 'movie.mkv'
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    command = native.native_command(sequence, _custom(policy), destination, [])
    assert command[command.index('--backend') + 1] == 'cpu'
    assert command[command.index('--layout-size') + 1] == '64,64'
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cuda')
    with pytest.raises(ValueError, match='CPU processing'):
        native.native_command(sequence, _custom(policy), destination, [])


def test_native_scaling_registry(native_binary):
    caps = json.loads(subprocess.check_output([str(native_binary), '--capabilities'], timeout=10))
    assert caps['custom_scaling'] == dict(fit=True, limit=True, pad=True, crop=True)


@pytest.mark.parametrize('policy,side', [('fit', 64), ('crop', 64), ('pad', 96), ('limit', 64), ('limit', 128)])
@pytest.mark.parametrize('stage', ['plain', 'pan', 'spatial'])
def test_output_region_matches_movie_with_framing(rgb16_sequence, tmp_path, policy, side, stage):
    np = pytest.importorskip('numpy')
    seq, original = rgb16_sequence
    settings = _custom(policy, side, side, trim_cuts=((1, 2),), retime_enabled=True,
                       retime_speed=.5, hold_seconds=2/24, pan_zoom_enabled=stage != 'plain',
                       pan_zoom_start=(0, 0, 96, 64), pan_zoom_end=(24, 16, 48, 32),
                       straighten_enabled=stage == 'spatial', straighten_angle=2.)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(seq),))
    logs = []
    result = render_project(project, [seq], tmp_path / 'exports', FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success, (result.message, logs)
    target, = result.completed
    expected = (64, 42) if policy in ('fit', 'limit') else (side, side)
    if policy == 'limit' and side == 128:
        expected = 96, 64
    width, height = output_size(settings, (96, 64))
    assert expected == (width, height)
    stream, = inspect_video(target)['streams']
    assert (stream['width'], stream['height']) == expected
    assert stream['sample_aspect'] in (None, '1/1')
    frames = pixels(target, width, height)
    assert len(frames) == 8 and np.any(frames % 257)
    assert np.array_equal(frames[-1], frames[-2])
    if policy == 'pad':
        assert not frames[:, :16].any() and not frames[:, -16:].any()
        if stage == 'plain': assert np.array_equal(frames[0, 16:-16], original[0])
    elif policy == 'crop' and stage == 'plain':
        assert np.array_equal(frames[0], original[0, :, 16:-16])
    region = (7, 5, width - 18, height - 12)
    info, data = frame_preview(project, seq, tmp_path / 'cache', FFmpegRunner(), output_frame=3, region=region)
    assert (info['output_width'], info['output_height'], info['source_index']) == (width, height, 2)
    tile = tmp_path / 'processed.png'
    tile.write_bytes(data)
    assert np.array_equal(pixels(tile, *region[2:])[0], frames[3, 5:-7, 7:-11])


@pytest.mark.parametrize('policy,complete', [('fit', False), ('pad', True), ('crop', True)])
def test_combined_mixed_aspects_must_produce_one_canvas(native_binary, tmp_path, policy, complete):
    np = pytest.importorskip('numpy')
    folder = tmp_path / 'source'
    folder.mkdir()
    for prefix, shape in [('A', (64, 96)), ('B', (96, 64))]:
        for index in range(2):
            _profiled_png(folder / f'{prefix}{index:02}.png',
                          np.full((*shape, 3), 10527 + index * 202, dtype='uint16'), None)
    clips = find_sequences(folder)
    assert len(clips) == 2
    project = Project(settings=_custom(policy), selected_sequences=tuple(map(SequenceRef.of, clips)),
                      combine_sequences=True)
    logs = []
    result = render_project(project, clips, tmp_path / 'delivery', FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success == complete, (result.message, logs)
    if complete:
        frames = pixels(result.completed[0], 64, 64)
        assert frames.shape == (4, 64, 64, 3)
        if policy == 'pad':
            assert not frames[0, 0].any() and not frames[2, :, 0].any()
        else:
            assert frames.min() > 0
    else:
        assert not list((tmp_path / 'delivery').glob('*.mkv'))
