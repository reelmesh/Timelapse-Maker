from pathlib import Path

from timelapse_maker.engine import RenderSettings
from timelapse_maker.project import Project, ProjectHistory, SequenceRef, load_project, relink_path, save_project


def test_project_round_trip_keeps_settings_and_refs(tmp_path: Path) -> None:
    project = Project(
        input_folder=str(tmp_path / "input"),
        output_folder=str(tmp_path / "output"),
        settings=RenderSettings(input_fps=12, output_fps=24, codec_id="prores_mov", scale="original"),
        selected_sequences=(SequenceRef(str(tmp_path / "input"), "IMG_", ".jpg", 1, 4),),
        retime_enabled=True,
        retime_points=((0.0, 1.0), (0.5, 0.25), (1.0, 1.0)),
    )
    path = tmp_path / "shot.tlmaker"

    save_project(project, path)

    assert load_project(path) == project
    assert "IMG_0001.jpg" not in path.read_text(encoding="utf-8")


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
