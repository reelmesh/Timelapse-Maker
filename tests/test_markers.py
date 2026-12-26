"""Per-clip timeline markers: model, persistence, editor carry-over and the shared apply_edit action."""
from dataclasses import asdict
import json
from pathlib import Path

import pytest

from timelapse_maker.engine import Sequence
from timelapse_maker.operations import ProjectSession, apply_edit, import_folder, project_from_editor
from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, load_project, save_project


def sequence(name="a", count=20):
    root = Path("/clips") / name
    return Sequence(root, name, ".png", 0, 3, tuple(root / f"{name}{i:03}.png" for i in range(count)))


A, B = SequenceRef.of(sequence("a")), SequenceRef.of(sequence("b"))


def session(*seqs):
    seqs = seqs or (sequence("a"),)
    result = ProjectSession(Project(selected_sequences=tuple(map(SequenceRef.of, seqs))))
    result.set_catalog(list(seqs))
    return result


def test_model_validation():
    for bad in (((A, ()),), ((A, (3, 1)),), ((A, (1, 1)),), ((A, (-1,)),), ((A, (True,)),), ((A, (1.0,)),),
                ((A, [1]),), ((A, (1,)), (A, (2,))), (("a", (1,)),), [(A, (1,))]):
        with pytest.raises(ValueError):
            Project(markers=bad)
    project = Project(markers=((A, (1, 4)),))
    assert A in project.known_refs()  # a marked clip gets an identity like other per-clip data


def test_with_markers_and_markers_for():
    project = Project(selected_sequences=(A, B))
    assert project.markers_for(A) == ()
    marked = project.with_markers(A, [7, 2, 7]).with_markers(B, (1,))
    assert marked.markers_for(A) == (2, 7) and marked.markers_for(B) == (1,)
    assert project.markers == ()  # immutable
    assert marked.with_markers(A, ()).markers == ((B, (1,)),)
    with pytest.raises(ValueError):
        project.with_markers(A, [-1])
    # Not a render setting: effective settings stay identical.
    assert marked.settings_for(A) == project.settings_for(A)


def test_markers_survive_editor_reorder_and_inclusion():
    base = Project(selected_sequences=(A, B)).with_markers(A, (3, 9))
    edited = project_from_editor(base, base.settings, (A, B), (B,), B, "", "", False)
    assert edited.markers_for(A) == (3, 9)
    assert edited.with_included(A, True).move_sequence(A, 1).with_clips((A, B)).markers_for(A) == (3, 9)


def test_import_folder_resets_markers(tmp_path):
    base = Project(input_folder=str(tmp_path / "old"), selected_sequences=(A,)).with_markers(A, (1,))
    (tmp_path / "B001.png").touch()
    project, _ = import_folder(base, tmp_path, replace_existing=True)
    assert project.markers == ()


def test_round_trip_and_old_versions(tmp_path):
    path = tmp_path / "p.json"
    project = Project(selected_sequences=(A, B)).with_markers(A, (0, 5)).with_markers(B, (19,))
    save_project(project, path)
    data = json.loads(path.read_text())
    assert data["version"] == PROJECT_VERSION >= 20
    assert data["markers"][0] == {"sequence": asdict(A), "frames": [0, 5]}
    assert load_project(path) == project
    data["version"] = 18
    path.write_text(json.dumps(data))
    assert load_project(path).markers == ()  # v18 and older carry no markers
    for bad in ({"sequence": asdict(A), "frames": [2, 1]}, {"sequence": asdict(A)}, {"sequence": asdict(A), "frames": 1}):
        data.update(version=19, markers=[bad])
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            load_project(path)


def test_apply_edit_actions_and_undo():
    s = session()
    apply_edit(s, {"clip": 1, "markers": {"add": [5, 2]}})
    assert s.current.markers_for(A) == (2, 5)
    apply_edit(s, {"clip": 1, "markers": {"add": [5, 19]}})
    assert s.current.markers_for(A) == (2, 5, 19)
    apply_edit(s, {"clip": 1, "markers": {"remove": [5, 7]}})
    assert s.current.markers_for(A) == (2, 19)
    apply_edit(s, {"clip": 1, "markers": {"set": [0, 0, 10]}})
    assert s.current.markers_for(A) == (0, 10)
    assert s.inspect()["clips"][0]["markers"] == [0, 10]
    apply_edit(s, {"clip": 1, "markers": {"clear": True}})
    assert s.current.markers == ()
    s.undo()
    assert s.current.markers_for(A) == (0, 10)
    s.undo()
    assert s.current.markers_for(A) == (2, 19)


@pytest.mark.parametrize("patch, message", [
    ({"clip": 1, "markers": {"add": [20]}}, "outside"),
    ({"clip": 1, "markers": {"set": [-1]}}, "outside"),
    ({"clip": 1, "markers": {"add": [1.5]}}, "array"),
    ({"clip": 1, "markers": {"add": 3}}, "array"),
    ({"clip": 1, "markers": {"add": [1], "remove": [2]}}, "exactly one"),
    ({"clip": 1, "markers": {"move": [1]}}, "exactly one"),
    ({"clip": 1, "markers": {"clear": 1}}, "true"),
    ({"markers": {"add": [1]}}, "require a clip"),
])
def test_apply_edit_rejects_invalid(patch, message):
    s = session()
    revision = s.revision
    with pytest.raises(ValueError, match=message):
        apply_edit(s, patch)
    assert s.revision == revision and s.current.markers == ()


def test_offline_clip_allows_only_remove_and_clear():
    s = session()
    apply_edit(s, {"clip": 1, "markers": {"set": [3, 4]}})
    s.set_catalog([])
    with pytest.raises(ValueError, match="online"):
        apply_edit(s, {"clip": 1, "markers": {"add": [1]}})
    apply_edit(s, {"clip": 1, "markers": {"remove": [3]}})
    assert s.current.markers_for(A) == (4,)
