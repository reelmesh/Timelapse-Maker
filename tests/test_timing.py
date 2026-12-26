from dataclasses import replace

import pytest

from timelapse_maker.engine import RenderSettings, TimingMap
from timelapse_maker.project import Project, ProjectHistory, load_project, save_project


@pytest.mark.parametrize('input_fps,output_fps,speed,expected', [
    (24, 24, 1, [0, 1, 2, 3]),
    (24, 24, .5, [0, 0, 1, 1, 2, 2, 3, 3]),
    (24, 24, 2, [0, 2]),
    (12, 24, 1, [0, 0, 1, 1, 2, 2, 3, 3]),
    (24, 12, 1, [0, 2]),
])
def test_output_clock_selects_expected_source_frames(input_fps, output_fps, speed, expected):
    timing = TimingMap(RenderSettings(input_fps=input_fps, output_fps=output_fps,
                                     retime_enabled=True, retime_speed=speed), 4)
    assert timing.output_frames == len(expected)
    assert timing.duration == len(expected) / output_fps
    assert [timing.source_index(i) for i in range(timing.output_frames)] == expected
    for index in (-1, timing.output_frames, 1.5, True):
        with pytest.raises(ValueError): timing.source_index(index)


def test_timing_roundtrip_undo_and_disabled_retime(tmp_path):
    original = Project()
    edited = replace(original, settings=RenderSettings(input_fps=23.976, output_fps=30,
                     retime_enabled=True, retime_speed=.5, retime_preset='ease_in_out'))
    path = tmp_path / 'timing.tlmaker'
    save_project(edited, path)
    restored = load_project(path)
    assert TimingMap(restored.settings, 37) == TimingMap(edited.settings, 37)
    history = ProjectHistory(original); history.commit(restored)
    assert history.undo() == original
    assert history.redo() == edited
    disabled = TimingMap(replace(edited.settings, retime_enabled=False), 37)
    default = TimingMap(RenderSettings(input_fps=23.976, output_fps=30), 37)
    assert disabled.output_frames == default.output_frames
    assert [disabled.source_index(i) for i in range(disabled.output_frames)] == [
        default.source_index(i) for i in range(default.output_frames)]


def test_large_timeline_does_not_materialize_frame_map():
    timing = TimingMap(RenderSettings(retime_enabled=True, retime_speed=.1), 100_000_000)
    assert timing.output_frames == 1_000_000_000
    assert timing.source_index(999_999_999) == 99_999_999
    # Cached counts are scalars. No index may scale with those billion output ticks.
    assert all(type(value) is int for key, value in vars(timing).items() if key != 'settings')
    cut = TimingMap(replace(timing.settings, trim_cuts=((10, 90_000_000),)), timing.source_count)
    assert cut.kept_source(10) == 90_000_000
    assert cut.kept_offsets == (0, 10)
    assert cut.kept_before(20_000_000) == 10 and cut.kept_position(20_000_000) is None


@pytest.mark.parametrize('start,end,speed,hold,expected', [
    (1, 3, 1, .125, [1, 2, 3, 3, 3, 3]),
    (2, 2, .5, .125, [2, 2, 2, 2, 2]),
    (1, 4, 2, .125, [1, 3, 3, 3, 3]),
])
def test_inclusive_trim_then_retime_then_hold(start, end, speed, hold, expected):
    timing = TimingMap(RenderSettings(trim_start=start, trim_end=end, hold_seconds=hold,
                       retime_enabled=True, retime_speed=speed), 6)
    assert timing.trimmed_count == end - start + 1
    assert timing.hold_frames == 3
    assert [timing.source_index(i) for i in range(timing.output_frames)] == expected


@pytest.mark.parametrize('values', [
    {'trim_start': -1}, {'trim_start': True}, {'trim_start': 1.2}, {'trim_end': False},
    {'trim_start': 3, 'trim_end': 2}, {'hold_seconds': -1}, {'hold_seconds': True},
    {'hold_seconds': float('inf')}, {'hold_seconds': float('nan')},
])
def test_trim_settings_reject_invalid_data(values):
    from timelapse_maker.engine import render_settings_from_dict
    with pytest.raises(ValueError): render_settings_from_dict(values)
    with pytest.raises(ValueError): TimingMap(RenderSettings(**values), 10)


@pytest.mark.parametrize('values', [{'trim_start': 5}, {'trim_end': 5}])
def test_trim_rejects_missing_source_range(values):
    with pytest.raises(ValueError, match='beyond'): TimingMap(RenderSettings(**values), 5)
