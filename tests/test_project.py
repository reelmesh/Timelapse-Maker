import json
from pathlib import Path

import pytest

from timelapse_maker import _storage
from timelapse_maker.engine import RenderSettings
from timelapse_maker.project import Project, ProjectHistory, SequenceRef, load_project, relink_path, save_project


def test_project_round_trip_keeps_settings_and_refs(tmp_path: Path) -> None:
    project = Project(
        input_folder=str(tmp_path / "input"),
        output_folder=str(tmp_path / "output"),
        settings=RenderSettings(
            input_fps=12, output_fps=24, codec_id="prores_mov", scale="original", retime_enabled=True, retime_speed=0.25
        ),
        selected_sequences=(SequenceRef(str(tmp_path / "input"), "IMG_", ".jpg", 1, 4),),
    )
    path = tmp_path / "shot.tlmaker"

    save_project(project, path)

    assert load_project(path) == project
    assert "IMG_0001.jpg" not in path.read_text(encoding="utf-8")


def test_save_project_preserves_existing_file_when_replace_fails(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "shot.tlmaker"
    original = '{"version": 2}'
    path.write_text(original, encoding="utf-8")

    def fail_replace(*_args) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(_storage.os, "replace", fail_replace)

    with pytest.raises(OSError, match="replace failed"):
        save_project(Project(input_folder="new"), path)

    assert path.read_text(encoding="utf-8") == original
    assert list(tmp_path.iterdir()) == [path]


def test_save_project_rejects_settings_it_cannot_reload(tmp_path: Path) -> None:
    path = tmp_path / "invalid.tlmaker"

    with pytest.raises(ValueError, match="crop_width"):
        save_project(Project(settings=RenderSettings(crop_width=1)), path)

    assert not path.exists()


def test_v1_project_migrates_retime_into_settings(tmp_path: Path) -> None:
    payload = {
        "version": 1,
        "input_folder": str(tmp_path),
        "output_folder": "",
        "settings": {"codec_id": "h264_mp4"},
        "selected_sequences": [],
        "retime_enabled": True,
        "retime_points": [[0.0, 1.0], [0.5, 2.0], [1.0, 1.0]],
    }
    path = tmp_path / "v1.tlmaker"
    path.write_text(json.dumps(payload), encoding="utf-8")

    project = load_project(path)

    assert project.settings.retime_enabled is True
    assert project.settings.retime_speed == 2.0  # midpoint of the v1 ramp


def test_missing_paths_reports_stale_references(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    project = Project(input_folder=str(existing), output_folder=str(tmp_path / "missing"))

    assert project.missing_paths() == [str(tmp_path / "missing")]


def test_project_history_undo_redo() -> None:
    history = ProjectHistory(Project(input_folder="a"))

    history.commit(Project(input_folder="b"))

    assert history.can_undo
    assert history.undo().input_folder == "a"
    assert history.can_redo
    assert history.redo().input_folder == "b"


def test_relink_path_updates_project_refs() -> None:
    project = Project(
        input_folder="/old",
        output_folder="/out",
        selected_sequences=(SequenceRef("/old", "A", ".jpg", 1, 4), SequenceRef("/other", "B", ".jpg", 1, 4)),
    )

    updated = relink_path(project, "/old", "/new")

    assert updated.input_folder == "/new"
    assert updated.output_folder == "/out"
    assert [ref.directory for ref in updated.selected_sequences] == ["/new", "/other"]


def test_load_project_rejects_newer_version(tmp_path: Path) -> None:
    path = tmp_path / "future.tlmaker"
    path.write_text(json.dumps({"version": 99, "settings": {}}), encoding="utf-8")

    with pytest.raises(ValueError):
        load_project(path)


def test_load_project_rejects_non_object_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.tlmaker"
    path.write_text("[]", encoding="utf-8")

    with pytest.raises(ValueError, match="JSON object"):
        load_project(path)


@pytest.mark.parametrize(
    "payload",
    [
        {"input_folder": 123, "settings": {}},
        {"settings": [], "selected_sequences": []},
        {"settings": {}, "selected_sequences": [{"directory": 4, "prefix": "A", "suffix": ".jpg", "first_number": 1, "digits": 4}]},
    ],
)
def test_load_project_rejects_wrong_field_types(tmp_path: Path, payload: dict) -> None:
    path = tmp_path / "bad.tlmaker"
    path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError):
        load_project(path)


def test_load_project_drops_unknown_settings_keys(tmp_path: Path) -> None:
    payload = {
        "version": 1,
        "input_folder": str(tmp_path),
        "settings": {"codec_id": "h265_mp4", "future_knob": 7},
    }
    path = tmp_path / "future.tlmaker"
    path.write_text(json.dumps(payload), encoding="utf-8")

    project = load_project(path)

    assert project.settings.codec_id == "h265_mp4"
