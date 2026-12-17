from relink_test_helpers import apply_verified_relocation
from dataclasses import asdict, replace
import json
import math

import pytest

from timelapse_maker.engine import RenderSettings, TimingMap, render_settings_from_dict
from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.retime import (RetimeNode, compile_speed_map, handle, change_mode, move_handle,
                                  nodes_from_data, speed_at, validate_nodes)


@pytest.mark.parametrize('speed', [.1, .5, 1, 2, 8])
def test_flat_speed_curve_matches_constant_time_map(speed):
    nodes = (RetimeNode(0, speed), RetimeNode(1, speed))
    for count in (1, 2, 76, 2600):
        curve = TimingMap(RenderSettings(retime_enabled=True, retime_nodes=nodes, hold_seconds=.125), count)
        constant = TimingMap(RenderSettings(retime_enabled=True, retime_speed=speed, hold_seconds=.125), count)
        assert curve.output_frames == constant.output_frames
        for i in (0, curve.moving_frames // 2, curve.output_frames - 1):
            assert curve.source_index(i) == constant.source_index(i)


def test_log_linear_speed_has_analytic_integral_and_tail():
    nodes = (RetimeNode(0, 1, 'straight'), RetimeNode(1, 4, 'straight'))
    curve = compile_speed_map(nodes, 2600, 24, 30)
    for x in [i / 100 for i in range(101)]:
        expected = 2599 * 30 / 24 * (1 - 4 ** (-x)) / math.log(4)
        assert curve.tick(x) == pytest.approx(expected, abs=.012)
        assert speed_at(nodes, x) == pytest.approx(4**x, abs=1e-10)
    duration = 2599 / 24 * .75 / math.log(4) + 1 / 24 / 4
    assert curve.moving_frames == math.floor(duration * 30 + .5)
    assert len(curve.positions) < 4097


def test_linked_and_split_handles_and_positive_speeds():
    nodes = (RetimeNode(0), RetimeNode(.5, .5), RetimeNode(1, 2))
    nodes = change_mode(nodes, 1, 'linked')
    nodes = move_handle(nodes, 1, 'out', .65, 1.5)
    left, right = handle(nodes, 1, 'in'), handle(nodes, 1, 'out')
    assert (left[1]+1)/(left[0]-.5) == pytest.approx((right[1]+1)/(right[0]-.5))
    nodes = change_mode(nodes, 1, 'split')
    previous = nodes[1].in_slope
    nodes = move_handle(nodes, 1, 'out', .7, -3)
    assert nodes[1].in_slope == previous and nodes[1].out_slope != previous
    assert all(.1 <= speed_at(nodes, i/100) <= 8 for i in range(101))


@pytest.mark.parametrize('data', [
    [asdict(RetimeNode(0, out_slope=10**400)), asdict(RetimeNode(1))],
    {}, [asdict(RetimeNode(0))], [asdict(RetimeNode(.1)), asdict(RetimeNode(1))],
    [asdict(RetimeNode(0)), asdict(RetimeNode(.5)), asdict(RetimeNode(.5)), asdict(RetimeNode(1))],
    [asdict(RetimeNode(0, 0)), asdict(RetimeNode(1))],
    [asdict(RetimeNode(0, mode='invalid')), asdict(RetimeNode(1))],
    [asdict(RetimeNode(0, out_reach=1)), asdict(RetimeNode(1))],
    [asdict(RetimeNode(0, in_slope=float('nan'))), asdict(RetimeNode(1))],
    [asdict(RetimeNode(0, mode='linked', out_slope=1)), asdict(RetimeNode(1))],
])
def test_invalid_nodes_rejected(data):
    with pytest.raises(ValueError): render_settings_from_dict({'retime_nodes': data})


def test_curve_roundtrip_relink_and_bypass(tmp_path):
    nodes = (RetimeNode(0), RetimeNode(.4, .5, 'split', .2, 1, .3, -1), RetimeNode(1, 2))
    settings = RenderSettings(trim_start=11, trim_end=86, hold_seconds=1, retime_enabled=True, retime_nodes=nodes)
    assert render_settings_from_dict(asdict(settings)) == settings
    ref = SequenceRef('/old', 'A', '.jpg', 1, 4)
    project = Project(active_sequence=ref, timings=((ref, Timing.of(settings)),))
    path = tmp_path / 'curve.tlmaker'; save_project(project, path)
    assert json.loads(path.read_text())['version'] == PROJECT_VERSION
    reopened = load_project(path)
    assert reopened == project
    moved = apply_verified_relocation(reopened, '/old', '/new')
    assert moved.settings_for(moved.active_sequence) == settings
    timing = TimingMap(settings, 115)
    assert timing.source_index(timing.output_frames-1) == timing.source_index(timing.moving_frames-1)
    bypassed = TimingMap(replace(settings, retime_enabled=False), 115)
    assert bypassed.output_frames == 100
    assert bypassed.settings.retime_nodes == nodes


def test_delivery_preset_preserves_creative_nodes(tmp_path, monkeypatch):
    from timelapse_maker import presets
    monkeypatch.setattr(presets, 'preset_dir', lambda: tmp_path)
    settings = RenderSettings(retime_enabled=True, retime_nodes=(RetimeNode(0), RetimeNode(1, 2)))
    presets.save_export_preset('Ramp', settings)
    loaded = presets.load_export_preset('Ramp')
    assert presets.apply_export_preset(settings, loaded) == settings


def test_map_and_cache_have_fixed_limits():
    from timelapse_maker.retime import MAX_POINTS
    nodes = (RetimeNode(0, .1, 'straight'), RetimeNode(1, 8, 'straight'))
    assert len(compile_speed_map(nodes, 11023, 24, 24).positions) <= MAX_POINTS
    with pytest.raises(ValueError, match='precision limit'):
        compile_speed_map(nodes, 100_000_000, 24, 24)
    assert compile_speed_map.cache_info().maxsize == 4


def test_filter_files_clean_up_on_failure(tmp_path, monkeypatch):
    from timelapse_maker.runner import FFmpegRunner, _filter_files
    command = ['worker', '--filter', 'x' * 20000]
    with pytest.raises(RuntimeError):
        with _filter_files(command) as prepared:
            path = __import__('pathlib').Path(prepared[-1])
            assert prepared[-2] == '--filter-file' and path.read_text() == command[-1]
            raise RuntimeError('callback failure')
    assert not path.exists()
    job = tmp_path / '.ptm-job-check'
    command = ['worker', '--ptm-native=1', '--temporary', str(job/'out.mkv'), '--output', str(tmp_path/'out.mkv'),
               '--filter', 'x' * (1024*1024+1)]
    with pytest.raises(ValueError, match='1 MiB'):
        FFmpegRunner().run(command)
    assert not job.exists()


def test_split_bezier_matches_independent_dense_quadrature():
    np = pytest.importorskip('numpy')
    nodes = (RetimeNode(0, mode='split', out_reach=.2, out_slope=5),
             RetimeNode(1, 2, 'split', in_reach=.3, in_slope=2/.3))
    curve = compile_speed_map(nodes, 2600, 24, 30)
    t = np.linspace(0., 1., 20001); v = 1-t
    x = 3*v*v*t*.2 + 3*v*t*t*.7 + t*t*t
    z = 3*v*v*t - 3*v*t*t + t*t*t
    dx = 3*(v*v*.2 + 2*v*t*.5 + t*t*.3)
    values = dx * np.exp2(-z)
    ticks = np.concatenate(([0.], np.cumsum((values[:-1]+values[1:])/40000))) * 2599*30/24
    for position in np.linspace(0, 1, 301):
        assert curve.tick(position) == pytest.approx(np.interp(position, x, ticks), abs=.012)
    assert curve.moving_frames == math.floor(ticks[-1] + 30/24/2 + .5)
