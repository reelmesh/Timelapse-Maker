"""Clean-up tool fields: validation, the timing patch and project round trip (docs/CLEANUP_TOOLS.md)."""
import json

import pytest

from timelapse_maker.engine import Sequence, render_settings_from_dict
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, load_project, save_project


def _sequence(root, count=4):
    root.mkdir(parents=True, exist_ok=True)
    frames = tuple(root / f"A{index:03}.png" for index in range(count))
    for frame in frames: frame.touch()
    return Sequence(root, "A", ".png", 0, 3, frames)


@pytest.mark.parametrize("bad", [{"spots": [[1, 2, .1]]}, {"spots": [[1, 2]]}, {"spots": [[0, 0, 1]] * 513},
                                 {"denoise_frames": 4}, {"ramp_window": 4}, {"color_drift_window": 2},
                                 {"stabilize_smoothing": 2}, {"stabilize_region": [0, 0, 8, 8]},
                                 {"color_drift_strength": 1.5}, {"denoise_strength": -.1}, {"ramp_enabled": 1}])
def test_invalid_cleanup_values_are_rejected(bad):
    with pytest.raises(ValueError):
        render_settings_from_dict(bad)


def test_timing_patch_round_trips_through_the_project_file(tmp_path):
    sequence = _sequence(tmp_path / "a")
    ref = SequenceRef.of(sequence)
    session = ProjectSession(Project(selected_sequences=(ref,)).with_clips((ref,)))
    session.set_catalog((sequence,))
    fields = {"ramp_enabled": True, "ramp_window": 41, "color_drift_enabled": True, "spots_enabled": True,
              "spots": [[10.5, 20.5, 3]], "stabilize_enabled": True, "stabilize_smoothing": 15,
              "stabilize_region": [4, 4, 100, 80], "denoise_enabled": True, "denoise_frames": 5}
    apply_edit(session, {"clip": session.clip_id(ref), "timing": fields})
    settings = session.current.settings_for(ref)
    assert settings.spots == ((10.5, 20.5, 3),) and settings.stabilize_region == (4, 4, 100, 80)
    assert session.current.settings.spots == ()  # the edit stays on the clip
    path = tmp_path / "job.tlmaker"
    save_project(session.current, path)
    assert json.loads(path.read_text())["version"] == PROJECT_VERSION == 21
    assert load_project(path).settings_for(ref) == settings
