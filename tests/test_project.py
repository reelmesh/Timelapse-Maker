from relink_test_helpers import apply_verified_relocation
from timelapse_maker.operations import missing_source_paths, scan_project
import json
from pathlib import Path

import pytest

from timelapse_maker import _storage
from timelapse_maker.engine import RenderSettings
from timelapse_maker.project import PROJECT_VERSION, Project, ProjectHistory, SequenceRef, load_project, save_project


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


def test_old_active_stabilize_preserves_previous_fill_ceiling(tmp_path):
    path = tmp_path / "v24.tlmaker"
    ref = {"directory": str(tmp_path), "prefix": "IMG_", "suffix": ".jpg", "first_number": 1, "digits": 4}
    payload = {"version": 24, "settings": {"stabilize_enabled": True},
               "clips": [{"id": "32aaeefa-fbd5-454d-b18f-c2cda8521365", "reference": ref, "source": None}],
               "timings": [{"sequence": ref, "timing": {"stabilize_enabled": True}}]}
    path.write_text(json.dumps(payload))
    project = load_project(path)
    assert project.settings.stabilize_zoom_limit == 2.
    assert project.timings[0][1].stabilize_zoom_limit == 2.
    assert RenderSettings().stabilize_zoom_limit == 1.05


def test_missing_source_paths_reports_stale_references(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    project = Project(input_folder=str(tmp_path / "missing"), output_folder=str(existing))

    assert missing_source_paths(project, scan_project(project)) == [str(tmp_path / "missing")]


def test_project_history_undo_redo() -> None:
    history = ProjectHistory(Project(input_folder="a"))

    history.commit(Project(input_folder="b"))

    assert history.can_undo
    assert history.undo().input_folder == "a"
    assert history.can_redo
    assert history.redo().input_folder == "b"


def test_project_history_discards_oldest_edits_and_keeps_redo_bounded():
    history = ProjectHistory(max_history=2)
    for name in ("a", "b", "c"):
        history.commit(Project(input_folder=name))
    assert history.undo().input_folder == "b"
    assert history.undo().input_folder == "a"
    assert not history.can_undo
    assert history.redo().input_folder == "b"
    history.commit(Project(input_folder="d"))
    assert not history.can_redo
    assert len(history._undo) <= 2


@pytest.mark.parametrize("limit", [0, -1, True, 2.5])
def test_project_history_rejects_invalid_limit(limit):
    with pytest.raises(ValueError, match="History limit"):
        ProjectHistory(max_history=limit)


def test_project_save_no_overwrite_preserves_existing(tmp_path):
    path = tmp_path / "existing.tlmaker"
    save_project(Project(input_folder="original"), path)
    with pytest.raises(FileExistsError):
        save_project(Project(input_folder="replacement"), path, overwrite=False)
    assert load_project(path).input_folder == "original"


def test_verified_relocation_updates_project_refs() -> None:
    project = Project(
        input_folder="/old",
        output_folder="/out",
        selected_sequences=(SequenceRef("/old", "A", ".jpg", 1, 4), SequenceRef("/other", "B", ".jpg", 1, 4)),
    )

    updated = apply_verified_relocation(project, "/old", "/new")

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
    moved = apply_verified_relocation(edited, "/old", "/new")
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
    moved = apply_verified_relocation(edited, '/old', '/new')
    save_project(moved, path)
    assert json.loads(path.read_text())['version'] == PROJECT_VERSION
    restored = load_project(path)
    assert restored == moved
    assert restored.settings_for(restored.active_sequence).trim_end == 5
    assert restored.settings_for(restored.selected_sequences[0]).trim_start == 0
    assert restored.settings_for(restored.selected_sequences[0]).retime_speed == .5
    assert '/new' in missing_source_paths(restored, scan_project(restored))


@pytest.mark.parametrize('entries', [{}, [None], [{'sequence': {}, 'timing': {}}],
    [{'sequence': {'directory': '/a', 'prefix': 'A', 'suffix': '.jpg', 'first_number': 1, 'digits': 3},
      'timing': {'trim_start': 5, 'trim_end': 2}}]])
def test_project_rejects_invalid_clip_timings(tmp_path, entries):
    path = tmp_path / 'bad.tlmaker'
    path.write_text(json.dumps({'version': 4, 'timings': entries}))
    with pytest.raises(ValueError): load_project(path)


def test_combined_mode_order_roundtrip_history_and_relink(tmp_path):
    from dataclasses import replace
    from timelapse_maker.project import SequenceRef, ProjectHistory
    a=SequenceRef(str(tmp_path/'old'),'A','.png',0,3); b=replace(a,prefix='B')
    project=Project(input_folder=a.directory,selected_sequences=(a,b),active_sequence=a,combine_sequences=True)
    moved=project.move_sequence(b,-1)
    assert moved.selected_sequences==(b,a) and moved.active_sequence==a
    history=ProjectHistory(project);history.commit(moved)
    assert history.undo()==project and history.redo()==moved
    path=tmp_path/'combined.tlmaker';save_project(moved,path)
    assert load_project(path)==moved
    linked=apply_verified_relocation(moved,a.directory,str(tmp_path/'new'))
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


def test_durable_clip_survives_last_override_reset_offline_and_reopen(tmp_path):
    from dataclasses import replace
    from timelapse_maker.project import Crop

    ref = SequenceRef(str(tmp_path / 'offline'), 'A', '.tif', 1, 4)
    project = Project(crops=((ref, Crop(True, 0, 0, 20, 20)),))
    identifier = project.clips[0].id
    reset = replace(project, crops=())
    assert reset.known_refs() == (ref,)
    assert missing_source_paths(reset, scan_project(reset)) == [ref.directory]
    path = tmp_path / 'offline.tlmaker'
    save_project(reset, path)
    reopened = load_project(path)
    assert reopened == reset
    assert reopened.clips[0].id == identifier
    assert not reopened.selected_sequences
    assert not reopened.crops


def test_catalog_identity_preserves_ids_across_order_relink_history_and_save_as(tmp_path):
    from dataclasses import replace

    a = SequenceRef('/old', 'A', '.tif', 1, 4)
    b = replace(a, prefix='B')
    project = Project().with_clips((a, b, a))
    assert len(project.clips) == 2
    assert project.with_clips((b, a)) is project
    selected = replace(project, selected_sequences=(b, a), active_sequence=b, combine_sequences=True)
    linked = apply_verified_relocation(selected, '/old', '/new')
    assert [clip.id for clip in linked.clips] == [clip.id for clip in project.clips]
    assert all(ref.directory == '/new' for ref in linked.known_refs())
    history = ProjectHistory(selected)
    history.commit(linked)
    assert history.undo().clips == selected.clips
    assert history.redo().clips == linked.clips
    for name in ('first.tlmaker', 'copy.tlmaker'):
        path = tmp_path / name
        save_project(linked, path)
        assert load_project(path) == linked


@pytest.mark.parametrize('version', range(1, 8))
def test_legacy_identity_migration_keeps_all_references_and_saved_identity(tmp_path, version):
    from dataclasses import asdict, replace
    from timelapse_maker.project import Crop, Timing

    refs = tuple(SequenceRef('/offline', prefix, '.tif', 1, 4) for prefix in 'ABCD')
    source = tmp_path / 'legacy.tlmaker'
    payload = {
        'version': version, 'settings': {'input_fps': 12},
        'selected_sequences': [asdict(refs[0])], 'active_sequence': asdict(refs[1]),
        'crops': [{'sequence': asdict(refs[2]), 'crop': asdict(Crop(True, 2, 3, 20, 20))}],
        'timings': [{'sequence': asdict(refs[3]), 'timing': asdict(Timing(hold_seconds=2))}],
        'combine_sequences': True,
    }
    original = json.dumps(payload)
    source.write_text(original)
    migrated = load_project(source)
    assert set(migrated.known_refs()) == set(refs)
    assert len({clip.id for clip in migrated.clips}) == 4
    assert migrated.settings.input_fps == 12
    assert migrated.settings_for(refs[2]).crop_x == 2
    assert migrated.settings_for(refs[3]).hold_seconds == 2
    assert migrated.combine_sequences is (version >= 7)
    assert source.read_text() == original
    saved = tmp_path / 'migrated.tlmaker'
    save_project(migrated, saved)
    assert load_project(saved) == migrated


@pytest.mark.parametrize('corruption', ['missing', 'incomplete', 'duplicate_id', 'duplicate_ref', 'bad_id', 'extra_field'])
def test_schema_eight_rejects_corrupt_identity_registry(tmp_path, corruption):
    from dataclasses import replace

    a = SequenceRef('/offline', 'A', '.tif', 1, 4)
    project = Project(selected_sequences=(a, replace(a, prefix='B')))
    path = tmp_path / 'invalid.tlmaker'
    save_project(project, path)
    payload = json.loads(path.read_text())
    if corruption == 'missing':
        del payload['clips']
    elif corruption == 'incomplete':
        payload['clips'].pop()
    elif corruption == 'duplicate_id':
        payload['clips'][1]['id'] = payload['clips'][0]['id']
    elif corruption == 'duplicate_ref':
        payload['clips'].append(dict(payload['clips'][0]))
        payload['clips'][-1]['id'] = '00000000-0000-0000-0000-000000000001'
    elif corruption == 'bad_id':
        payload['clips'][0]['id'] = 'not-a-uuid'
    else:
        payload['clips'][0]['future_field'] = True
    invalid = json.dumps(payload)
    path.write_text(invalid)
    with pytest.raises(ValueError, match='[Cc]lip|[Ii]dentity'):
        load_project(path)
    assert path.read_text() == invalid


def test_relink_rejects_collision_even_for_unselected_offline_clips():
    from dataclasses import replace

    a = SequenceRef('/old', 'A', '.tif', 1, 4)
    b = replace(a, directory='/new')
    project = Project().with_clips((a, b))
    with pytest.raises(ValueError, match='merge existing clips'):
        apply_verified_relocation(project, '/old', '/new')
    assert project.known_refs() == (a, b)


def test_history_group_is_one_undo_step():
    from timelapse_maker.project import Project, ProjectHistory
    first = Project()
    history = ProjectHistory(first)
    a, b, c = (Project(output_folder=n) for n in ('a', 'b', 'c'))
    history.begin_group()
    for step in (a, b, c): history.commit(step)
    history.end_group()
    assert history.current == c and history.undo() == first and not history.can_undo
    assert history.redo() == c
    history.begin_group(); history.end_group()  # an empty group pushes nothing
    assert history.undo() == first
