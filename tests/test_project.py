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


def test_clip_crop_overrides_survive_relink_and_keep_legacy_default(tmp_path: Path) -> None:
    from dataclasses import replace
    from timelapse_maker.project import Crop

    path = tmp_path / "old.tlmaker"
    path.write_text(json.dumps({"version": 2, "input_folder": "/old", "settings": {
        "crop_enabled": True, "crop_width": 80, "crop_height": 60
    }}))
    legacy = load_project(path)
    first = SequenceRef("/old", "A", ".jpg", 1, 4)
    second = SequenceRef("/old", "B", ".jpg", 1, 4)
    assert legacy.settings_for(first).crop_width == 80
    edited = replace(legacy, selected_sequences=(second,), active_sequence=first,
                     crops=((first, Crop(True, 5, 6, 40, 30)),))
    moved = relink_path(edited, "/old", "/new")
    save_project(moved, path)
    restored = load_project(path)
    assert restored == moved
    assert restored.settings_for(restored.active_sequence).crop_x == 5
    assert restored.settings_for(restored.selected_sequences[0]).crop_width == 80


@pytest.mark.parametrize('version', [1, 2, 3, 4])
def test_legacy_timing_defaults_and_independent_clip_edits(tmp_path, version):
    from dataclasses import replace, asdict
    from timelapse_maker.project import Timing
    a = SequenceRef('/old', 'A', '.tif', 1, 4)
    b = SequenceRef('/old', 'B', '.tif', 1, 4)
    path = tmp_path / 'old.tlmaker'
    path.write_text(json.dumps({'version': version, 'settings': {'retime_enabled': True, 'retime_speed': .5},
                               'selected_sequences': [asdict(a), asdict(b)]}))
    legacy = load_project(path)
    assert legacy.settings_for(a).retime_speed == legacy.settings_for(b).retime_speed == .5
    timing = Timing.of(replace(legacy.settings, trim_start=2, trim_end=5, hold_seconds=.75, retime_speed=2))
    edited = replace(legacy, timings=((a, timing),), selected_sequences=(b,), active_sequence=a)
    moved = relink_path(edited, '/old', '/new')
    save_project(moved, path)
    assert json.loads(path.read_text())['version'] == 7
    restored = load_project(path)
    assert restored == moved
    assert restored.settings_for(restored.active_sequence).trim_end == 5
    assert restored.settings_for(restored.selected_sequences[0]).trim_start == 0
    assert restored.settings_for(restored.selected_sequences[0]).retime_speed == .5
    assert '/new' in restored.missing_paths()


@pytest.mark.parametrize('entries', [{}, [None], [{'sequence': {}, 'timing': {}}],
    [{'sequence': {'directory': '/a', 'prefix': 'A', 'suffix': '.jpg', 'first_number': 1, 'digits': 3},
      'timing': {'trim_start': 5, 'trim_end': 2}}]])
def test_project_rejects_invalid_clip_timings(tmp_path, entries):
    path = tmp_path / 'bad.tlmaker'
    path.write_text(json.dumps({'version': 4, 'timings': entries}))
    with pytest.raises(ValueError): load_project(path)


def test_combined_mode_order_roundtrip_history_and_relink(tmp_path):
    from dataclasses import replace
    from timelapse_maker.project import SequenceRef, ProjectHistory, relink_path
    a=SequenceRef(str(tmp_path/'old'),'A','.png',0,3); b=replace(a,prefix='B')
    project=Project(input_folder=a.directory,selected_sequences=(a,b),active_sequence=a,combine_sequences=True)
    moved=project.move_sequence(b,-1)
    assert moved.selected_sequences==(b,a) and moved.active_sequence==a
    history=ProjectHistory(project);history.commit(moved)
    assert history.undo()==project and history.redo()==moved
    path=tmp_path/'combined.tlmaker';save_project(moved,path)
    assert load_project(path)==moved
    linked=relink_path(moved,a.directory,str(tmp_path/'new'))
    assert linked.combine_sequences and tuple(ref.prefix for ref in linked.selected_sequences)==('B','A')
    assert all(ref.directory==str(tmp_path/'new') for ref in linked.selected_sequences)
    payload=json.loads(path.read_text());payload['version']=6
    path.write_text(json.dumps(payload))
    assert not load_project(path).combine_sequences
    payload['version']=7;payload['combine_sequences']='yes';path.write_text(json.dumps(payload))
    with pytest.raises(ValueError,match='mode'):load_project(path)


def test_export_order_rejects_missing_or_duplicate_sequences(tmp_path):
    from dataclasses import replace
    from timelapse_maker.engine import Sequence
    from timelapse_maker.project import SequenceRef
    seq=Sequence(tmp_path,'A','.png',0,3,(tmp_path/'A000.png',));ref=SequenceRef.of(seq)
    project=Project(selected_sequences=(ref,))
    assert project.ordered_sequences([seq])==[seq]
    with pytest.raises(ValueError,match='missing'):project.ordered_sequences([])
    with pytest.raises(ValueError,match='duplicates'):replace(project,selected_sequences=(ref,ref)).ordered_sequences([seq])
