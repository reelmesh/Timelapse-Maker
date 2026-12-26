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
                                 {"color_drift_strength": 1.5}, {"denoise_strength": -.1}, {"ramp_enabled": 1},
                                 {"stabilize_nodes": [[1, 0]]}, {"stabilize_nodes": [[-1, 0, 1]]},
                                 {"stabilize_nodes": [[True, 0, 1]]}, {"stabilize_nodes": [[1, 2, 1]]},
                                 {"stabilize_nodes": [[1, 0, float("nan")]]}, {"stabilize_nodes": [[1, 0, 40000]]},
                                 {"stabilize_nodes": [[1, 0, "1"]]}, {"stabilize_nodes": [[1, 0, 1], [1, 0, 2]]},
                                 {"stabilize_nodes": [[4, 0, 1], [1, 0, 2]]}, {"stabilize_nodes": [[1, 1, 1], [4, 0, 2]]},
                                 {"stabilize_nodes": [[i, 0, 1] for i in range(1001)]}, {"stabilize_nodes": 5},
                                 {"ramp_nodes": [[1]]}, {"ramp_nodes": [[-1, 1]]}, {"ramp_nodes": [[True, 1]]},
                                 {"ramp_nodes": [[1, float("inf")]]}, {"ramp_nodes": [[1, 4.5]]},
                                 {"ramp_nodes": [[1, "1"]]}, {"ramp_nodes": [[1, 1], [1, 2]]},
                                 {"ramp_nodes": [[4, 1], [1, 2]]}, {"ramp_nodes": [[i, 1] for i in range(1001)]},
                                 {"ramp_nodes": 5}])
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
              "stabilize_region": [4, 4, 100, 80], "stabilize_nodes": [[2, 0, 4.5], [1, 1, -3]],
              "ramp_nodes": [[1, -4], [3, .5]], "denoise_enabled": True, "denoise_frames": 5}
    apply_edit(session, {"clip": session.clip_id(ref), "timing": fields})
    settings = session.current.settings_for(ref)
    assert settings.spots == ((10.5, 20.5, 3),) and settings.stabilize_region == (4, 4, 100, 80)
    assert settings.stabilize_nodes == ((2, 0, 4.5), (1, 1, -3)) and settings.ramp_nodes == ((1, -4), (3, .5))
    assert session.current.settings.spots == ()  # the edit stays on the clip
    path = tmp_path / "job.tlmaker"
    save_project(session.current, path)
    assert json.loads(path.read_text())["version"] == PROJECT_VERSION >= 24
    assert load_project(path).settings_for(ref) == settings


def test_format_21_project_loads_without_stabilize_nodes(tmp_path):
    sequence = _sequence(tmp_path / "a")
    ref = SequenceRef.of(sequence)
    session = ProjectSession(Project(selected_sequences=(ref,)).with_clips((ref,)))
    session.set_catalog((sequence,))
    apply_edit(session, {"clip": session.clip_id(ref), "timing": {"stabilize_enabled": True, "stabilize_smoothing": 15}})
    path = tmp_path / "old.tlmaker"
    save_project(session.current, path)
    payload = json.loads(path.read_text())
    payload["version"] = 21
    for item in payload["timings"]: item["timing"].pop("stabilize_nodes")
    payload["settings"].pop("stabilize_nodes")
    path.write_text(json.dumps(payload))
    settings = load_project(path).settings_for(ref)
    assert settings.stabilize_nodes == () and settings.stabilize_smoothing == 15


def test_format_22_project_loads_without_ramp_nodes(tmp_path):
    sequence = _sequence(tmp_path / "a")
    ref = SequenceRef.of(sequence)
    session = ProjectSession(Project(selected_sequences=(ref,)).with_clips((ref,)))
    session.set_catalog((sequence,))
    apply_edit(session, {"clip": session.clip_id(ref), "timing": {"ramp_enabled": True, "ramp_window": 41}})
    path = tmp_path / "old.tlmaker"
    save_project(session.current, path)
    payload = json.loads(path.read_text())
    payload["version"] = 22
    for item in payload["timings"]: item["timing"].pop("ramp_nodes")
    payload["settings"].pop("ramp_nodes")
    path.write_text(json.dumps(payload))
    settings = load_project(path).settings_for(ref)
    assert settings.ramp_nodes == () and settings.ramp_window == 41
