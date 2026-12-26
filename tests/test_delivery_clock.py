"""Exact broadcast preset clocks, MOV tmcd and preservation of old decimal projects."""
from dataclasses import replace
from fractions import Fraction
import json
from pathlib import Path
import subprocess

import pytest

from timelapse_maker import native, presets
from timelapse_maker.engine import (BROADCAST_RATES, RenderSettings, Sequence, TimingMap,
                                     ffmpeg_command, find_sequences, render_settings_from_dict)
from timelapse_maker.project import Project, SequenceRef, load_project, save_project
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.video_inspect import inspect_video, verify_video
from test_native import _profiled_png, native_binary


@pytest.mark.parametrize('rate,tc', [
    ('24000/1001', '01:02:03:23'), ('30000/1001', '02:01:00;02'), ('60000/1001', '00:01:00;04'),
    ('30000/1001', '12:10:00;00'), ('60000/1001', '23:59:59:59'), ('', '00:00:00:00'),
])
def test_clock_survives_project_preset_and_command(tmp_path, monkeypatch, rate, tc):
    fps = BROADCAST_RATES[rate] if rate else 24.0
    settings = RenderSettings(codec_id='prores_mov', rate=rate, output_fps=fps, timecode=tc)
    project = Project(settings=settings)
    path = tmp_path / 'clock.tlmaker'
    save_project(project, path)
    assert load_project(path).settings == settings
    preset = presets.save_export_preset('Handoff', settings, tmp_path / 'presets')
    loaded = presets.load_export_preset('Handoff', preset.parent)
    assert loaded == settings
    assert presets.apply_export_preset(RenderSettings(), loaded) == settings
    assert presets.apply_export_preset(settings, RenderSettings()).rate == ''
    clip = Sequence(tmp_path, 'A', '.tif', 1, 4, (tmp_path / 'A0001.tif',))
    cli, destination = ffmpeg_command(clip, tmp_path, settings)
    assert cli[cli.index('-timecode') + 1] == tc
    monkeypatch.setattr(native, 'native_executable', lambda: Path('/mock/native'))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    command = native.native_command(clip, settings, destination, [])
    assert command[command.index('--output-fps') + 1] == (rate or '24.0')
    assert command[command.index('--timecode') + 1] == tc
    if rate:
        filters = command[command.index('--filter') + 1]
        assert f'fps={rate},' in filters and f'settb=expr=1/({rate})' in filters


def test_literal_decimal_and_broadcast_do_not_collapse(tmp_path):
    old = tmp_path / 'Legacy.json'
    old.write_text('{"codec_id":"prores_mov","output_fps":23.976}')
    literal = presets.load_export_preset('Legacy', tmp_path)
    exact = replace(literal, rate='24000/1001', output_fps=24000 / 1001)
    assert literal.rate == literal.timecode == ''
    assert literal.output_fps != exact.output_fps
    assert TimingMap(literal, 1_000_000).output_frames == 999000
    assert TimingMap(exact, 1_000_000).output_frames == 999001


@pytest.mark.parametrize('override', [
    {'rate': None}, {'rate': 24}, {'rate': []}, {'rate': ''}, {'rate': '24000/0'}, {'rate': '24000/1001\n'},
    {'rate': '30000/1001'}, {'output_fps': 23.976}, {'codec_id': 'h264_mp4'}, {'timecode': []},
    {'timecode': 0}, {'timecode': '24:00:00:00'}, {'timecode': '00:60:00:00'}, {'timecode': '00:00:60:00'},
    {'timecode': '00:00:00:24'}, {'timecode': '00:00:00;00'}, {'timecode': '0:00:00:00'},
    {'timecode': '00:00:00:00\n'}, {'timecode': '00:00:00:00 --output'},
    {'timecode': '00:01:00;01', 'rate': '30000/1001', 'output_fps': 30000/1001},
    {'timecode': '00:01:00;03', 'rate': '60000/1001', 'output_fps': 60000/1001},
])
def test_untrusted_project_clock_rejects_mismatches(override):
    fields = dict(codec_id='prores_mov', rate='24000/1001', output_fps=24000 / 1001, timecode='01:00:00:00')
    with pytest.raises(ValueError):
        render_settings_from_dict({**fields, **override})


@pytest.fixture
def takes(tmp_path, native_binary):
    np = pytest.importorskip('numpy')
    src = tmp_path / 'take'
    src.mkdir()
    for prefix in ('A', 'B'):
        for i in range(5):
            image = np.full((144, 256, 3), (i + 1) * (4105 if prefix == 'A' else 8012), dtype='uint16')
            _profiled_png(src / f'{prefix}{i:03}.png', image, None)
    return find_sequences(src)


@pytest.mark.parametrize('rate,tc,combined,full', [
    ('24000/1001', '01:00:00:00', False, False),
    ('30000/1001', '03:01:00;02', True, True),
    ('60000/1001', '00:01:00;04', True, False),
    ('', '01:00:00:00', False, True),
])
@pytest.mark.parametrize('family', [('prores_mov', 'prores_proxy_mov'), ('dnxhr_hqx_mov', 'dnxhr_lb_mov')])
def test_resolve_pair_actual_timecode_rate_and_cadence(takes, tmp_path, rate, tc, combined, full, family):
    fps = BROADCAST_RATES.get(rate, 24.0)
    pairs = []
    for codec_id in family:
        settings = RenderSettings(codec_id=codec_id, rate=rate, input_fps=fps, output_fps=fps, timecode=tc)
        project = Project(settings=settings, selected_sequences=tuple(map(SequenceRef.of, takes)),
                          combine_sequences=combined)
        logs = []
        result = render_project(project, takes, tmp_path / codec_id, FFmpegRunner(), tmp_path / 'cache',
                                full_verification=full, log=logs.append)
        assert result.success, (result.message, logs)
        output = result.completed[0]
        report = inspect_video(output)
        video, track = report['streams']
        assert video['timecode'] == track['timecode'] == tc
        assert track['codec'] == 'tmcd' and track['type'] == 'data'
        assert video['avg_rate'] == (rate or '24/1')
        count = 10 if combined else 5
        raw = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)],
                                      timeout=15)
        first, second = json.loads(raw)['streams']
        assert first['tags']['timecode'] == second['tags']['timecode'] == tc
        assert second['codec_tag_string'] == 'tmcd' and first['avg_frame_rate'] == video['avg_rate']
        with pytest.raises(ValueError, match='timecode'):
            verify_video(output, replace(settings, timecode='00:00:00:01'), 256, 144, count)
        pairs.append((first['avg_frame_rate'], first['tags']['timecode'], int(first['nb_frames'])))
    assert pairs[0] == pairs[1] == (rate or '24/1', tc, count)


def test_decimal_movie_remains_decimal_and_has_no_tmcd(takes, tmp_path):
    settings = RenderSettings(codec_id='prores_mov', output_fps=23.976)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(takes[0]),))
    result = render_project(project, takes, tmp_path / 'out', FFmpegRunner(), tmp_path / 'cache')
    assert result.success, result.message
    video, = inspect_video(result.completed[0])['streams']
    assert video['timecode'] is None and Fraction(video['avg_rate']) == Fraction(2997, 125)


@pytest.mark.parametrize('tc', ['01:23:59:60', '00:01:00;01', '00:00:00:01\n', '00:00:00/01', '99999999999'])
def test_worker_rechecks_bad_timecode_before_opening_output(takes, tmp_path, tc):
    target = tmp_path / 'target.mov'
    target.write_bytes(b'prior movie')
    settings = RenderSettings(codec_id='prores_mov', output_fps=30000/1001, rate='30000/1001')
    command = native.native_command(takes[0], settings, target, [])
    logs = []
    assert FFmpegRunner().run(command + ['--timecode', tc], on_log=logs.append) != 0
    assert 'timecode' in ''.join(logs) and target.read_bytes() == b'prior movie'
