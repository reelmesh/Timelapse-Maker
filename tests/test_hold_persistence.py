"""Saved disabled hold durations do not affect output timing."""
from dataclasses import replace
import json

import pytest

from timelapse_maker.engine import RenderSettings, TimingMap, render_settings_from_dict
from timelapse_maker.project import Project, SequenceRef, Timing, load_project, save_project


def test_disabled_hold_round_trips_per_sequence_without_adding_frames(tmp_path):
    refs = tuple(SequenceRef(str(tmp_path), name, '.png', 1, 3) for name in ('A', 'B'))
    project = Project(selected_sequences=refs, timings=tuple(
        (ref, Timing(hold_saved_seconds=seconds)) for ref, seconds in zip(refs, (2.25, 4.5))))
    path = tmp_path / 'holds.tlmaker'
    save_project(project, path)
    reopened = load_project(path)
    assert reopened == project
    for ref, expected in zip(refs, (2.25, 4.5)):
        settings = reopened.settings_for(ref)
        assert settings.hold_saved_seconds == expected
        assert TimingMap(settings, 120).hold_frames == 0
        assert TimingMap(replace(settings, hold_seconds=expected), 120).hold_frames == round(expected * 24)


def test_old_project_keeps_active_hold_and_defaults_saved_value(tmp_path):
    path = tmp_path / 'old.tlmaker'
    save_project(Project(settings=RenderSettings(hold_seconds=3)), path)
    data = json.loads(path.read_text()); data['version'] = 14
    data['settings'].pop('hold_saved_seconds')
    path.write_text(json.dumps(data))
    settings = load_project(path).settings
    assert settings.hold_seconds == 3 and settings.hold_saved_seconds == 1
    assert TimingMap(settings, 120).hold_frames == 72


@pytest.mark.parametrize('value', [0, -1, True, float('nan'), float('inf'), '2'])
def test_saved_hold_requires_positive_finite_number(value):
    with pytest.raises(ValueError, match='Saved end hold'):
        render_settings_from_dict({'hold_saved_seconds': value})
