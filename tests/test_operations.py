from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import json
import subprocess
import sys

import pytest

from timelapse_maker.engine import Sequence
from timelapse_maker.operations import (
    ConflictError, ProjectFile, ProjectSession, apply_edit, import_folder, project_from_editor, scan_project,
)
from timelapse_maker.project import Crop, Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.relink import capture_sources, review_relink, apply_relink
from relink_test_helpers import apply_verified_relocation


def make_sequence(root, prefix="A", count=4):
    root.mkdir(parents=True, exist_ok=True)
    frames = tuple(root / f"{prefix}{index:03}.png" for index in range(count))
    for frame in frames:
        frame.touch()
    return Sequence(root, prefix, ".png", 0, 3, frames)


def test_scan_import_and_reopen_keep_offline_and_external_edits(tmp_path):
    root = tmp_path / "input"
    a = make_sequence(root)
    b = make_sequence(tmp_path / "external", "B")
    missing = SequenceRef(str(tmp_path / "missing"), "C", ".png", 0, 3)
    project = Project(input_folder=str(root), selected_sequences=(SequenceRef.of(b), missing),
                      crops=((SequenceRef.of(a), Crop(True, 0, 0, 10, 10)),))
    unchanged, sequences = import_folder(project, root)
    assert unchanged == project
    assert sequences == [a, b]
    assert scan_project(project) == sequences
    imported, sequences = import_folder(project, b.directory, replace_existing=True)
    assert imported.crops == () and imported.timings == () and imported.active_sequence is None
    assert imported.selected_sequences == (SequenceRef.of(b),)


def test_scan_empty_root_only_reads_referenced_folders(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    make_sequence(tmp_path, "Ignored")
    assert scan_project(Project()) == []
    seq = make_sequence(tmp_path / "external")
    assert scan_project(Project(selected_sequences=(SequenceRef.of(seq),))) == [seq]


def test_import_cancelled_and_missing_root(tmp_path):
    make_sequence(tmp_path / "input")
    with pytest.raises(CancelledError):
        import_folder(Project(), tmp_path / "input", lambda: True)
    with pytest.raises(ValueError, match="readable"):
        import_folder(Project(), tmp_path / "missing")


def test_editor_and_semantic_edit_produce_same_project(tmp_path):
    a, b = make_sequence(tmp_path / "a"), make_sequence(tmp_path / "b")
    ar, br = SequenceRef.of(a), SequenceRef.of(b)
    offline = replace(ar, directory="/offline")
    base = Project(input_folder=str(tmp_path), selected_sequences=(br, ar, offline))
    settings = replace(base.settings, crop_enabled=True, crop_x=3, crop_y=4, crop_width=20,
                       crop_height=30, trim_start=1, trim_end=2, hold_seconds=.25)
    ui_project = project_from_editor(base, settings, (ar, br), (ar,), ar,
                                     base.input_folder, "", False)
    session = ProjectSession(base)
    session.set_catalog((a, b))
    session.select((ar, offline))
    session.view(ar)
    session.set_crop(ar, Crop.of(settings))
    apply_edit(session, {"clip": session.clip_id(ar), "timing": asdict(Timing.of(settings))})
    assert session.current == ui_project
    assert br not in session.current.selected_sequences
    assert session.current.settings == base.settings


def test_default_edit_removes_override_without_changing_other_clip(tmp_path):
    a, b = make_sequence(tmp_path / "a"), make_sequence(tmp_path / "b")
    ar, br = SequenceRef.of(a), SequenceRef.of(b)
    crop, timing = Crop(True, 0, 0, 20, 20), Timing(trim_start=1)
    session = ProjectSession(Project(crops=((ar, crop), (br, crop)), timings=((ar, timing), (br, timing))))
    session.set_crop(ar, Crop())
    apply_edit(session, {"clip": session.clip_id(ar), "timing": asdict(Timing())})
    assert session.current.crops == ((br, crop),)
    assert session.current.timings == ((br, timing),)


def test_revision_conflicts_even_on_noop_and_undo_redo():
    session = ProjectSession()
    session.commit(session.current, expected_revision=0)
    assert session.revision == 0
    session.commit(Project(input_folder="a"), expected_revision=0)
    assert session.revision == 1
    with pytest.raises(ConflictError):
        session.commit(session.current, expected_revision=0)
    with pytest.raises(ConflictError):
        session.undo(expected_revision=False)
    session.undo(expected_revision=1)
    assert session.revision == 2
    session.redo(expected_revision=2)
    assert session.revision == 3 and session.current.input_folder == "a"
    session.redo(expected_revision=3)
    assert session.revision == 3


def test_clip_ids_survive_relink_history_and_reopen(tmp_path):
    seq = make_sequence(tmp_path / "old")
    ref = SequenceRef.of(seq)
    session = ProjectSession(capture_sources(
        Project(input_folder=ref.directory, selected_sequences=(ref,), active_sequence=ref), [seq]))
    session.set_catalog([seq])
    identifier = session.clip_id(ref)
    new = str(tmp_path / "new")
    seq.directory.rename(new)
    review = review_relink(session.current, ref.directory, new)
    session.commit(apply_relink(session.current, review, {identifier: new}))
    moved = replace(ref, directory=new)
    assert session.resolve_clip(identifier) == moved
    session.undo()
    assert session.resolve_clip(identifier) == ref
    session.redo()
    assert session.resolve_clip(identifier) == moved
    info = session.inspect()
    json.dumps(info)
    assert info["clips"][0]["available"] is False
    path = tmp_path / "project.tlmaker"
    session.save(path)
    reopened = ProjectSession.open(path)
    assert reopened.session_id != session.session_id
    assert reopened.clip_id(moved) == identifier


def test_relink_rejects_merging_existing_clips():
    a = SequenceRef("/a", "A", ".png", 0, 3)
    b = replace(a, directory="/b")
    session = ProjectSession(Project(selected_sequences=(a, b)))
    with pytest.raises(ValueError, match="merge"):
        session.commit(apply_verified_relocation(session.current, "/a", "/b"))
    assert session.current.selected_sequences == (a, b)


def test_relink_same_folder_preserves_catalog_and_still_checks_revision(tmp_path):
    seq = make_sequence(tmp_path)
    ref = SequenceRef.of(seq)
    project = capture_sources(Project(input_folder=ref.directory, selected_sequences=(ref,)), [seq])
    session = ProjectSession(project)
    session.set_catalog([seq])
    identifier = session.clip_id(ref)
    review = review_relink(project, ref.directory, ref.directory)
    relocated = apply_relink(project, review, {identifier: ref.directory})
    session.commit(relocated, expected_revision=0)
    assert session.sequences == (seq,) and session.current == project
    assert session.revision == 0 and not session.can_undo
    assert session.resolve_clip(identifier) == ref
    with pytest.raises(ConflictError):
        session.commit(relocated, expected_revision=1)


def test_edit_validation_and_view_independence(tmp_path):
    seq = make_sequence(tmp_path)
    ref = SequenceRef.of(seq)
    session = ProjectSession()
    session.set_catalog([seq])
    session.view(ref)
    assert session.current.selected_sequences == ()
    session.select([ref])
    session.view(None)
    assert session.current.selected_sequences == (ref,)
    before = session.current
    with pytest.raises(ValueError):
        session.select([ref, ref])
    with pytest.raises(ValueError):
        session.view(replace(ref, prefix="missing"))
    with pytest.raises(ValueError):
        session.set_crop(ref, Crop(True))
    with pytest.raises(ValueError):
        apply_edit(session, {"clip": session.clip_id(ref), "timing": asdict(Timing(trim_start=10))})
    assert session.current == before


def test_save_reopen_detects_competing_writer(tmp_path):
    path = tmp_path / "job.tlmaker"
    first = ProjectSession(Project(input_folder="a"))
    first.save(path)
    second = ProjectSession.open(path)
    first.commit(Project(input_folder="b"))
    first.save()
    second.commit(Project(input_folder="c"))
    with pytest.raises(ConflictError, match="changed on disk"):
        second.save(overwrite=True)
    assert load_project(path).input_folder == "b"
    alternative = tmp_path / "copy.tlmaker"
    second.save(alternative)
    assert load_project(alternative).input_folder == "c"


def test_new_path_overwrite_is_explicit_and_save_failure_retains_binding(tmp_path, monkeypatch):
    path = tmp_path / "job.tlmaker"
    save_project(Project(input_folder="old"), path)
    session = ProjectSession(Project(input_folder="new"))
    with pytest.raises(FileExistsError):
        session.save(path)
    assert session.file is None
    session.save(path, overwrite=True)
    assert load_project(path).input_folder == "new"
    before = session.file.fingerprint
    session.commit(Project(input_folder="unsaved"))
    from timelapse_maker import _storage
    monkeypatch.setattr(_storage.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("disk error")))
    with pytest.raises(OSError, match="disk error"):
        session.save()
    assert session.file.fingerprint == before
    assert load_project(path).input_folder == "new"


def test_external_deletion_can_be_saved_but_stale_revision_is_rejected(tmp_path):
    path = tmp_path / "job.tlmaker"
    session = ProjectSession()
    session.save(path)
    with pytest.raises(ConflictError):
        session.save(expected_revision=3)
    path.unlink()
    session.save()
    assert load_project(path) == session.current


def test_load_rejects_file_changed_during_read(tmp_path, monkeypatch):
    from timelapse_maker import operations
    path = tmp_path / "job.tlmaker"
    save_project(Project(input_folder="a"), path)
    def changed_load(path):
        project = load_project(path)
        save_project(Project(input_folder="b"), path)
        return project
    monkeypatch.setattr(operations, "load_project", changed_load)
    with pytest.raises(ConflictError, match="while opening"):
        ProjectFile(path).load()


def test_new_project_race_does_not_replace_concurrent_file(tmp_path, monkeypatch):
    from timelapse_maker import operations
    path = tmp_path / "job.tlmaker"
    def raced_save(project, path, *, overwrite):
        save_project(Project(input_folder="other writer"), path)
        save_project(project, path, overwrite=overwrite)
    monkeypatch.setattr(operations, "save_project", raced_save)
    binding = ProjectFile(path)
    with pytest.raises(FileExistsError):
        binding.save(Project(input_folder="mine"))
    assert load_project(path).input_folder == "other writer"
    assert not binding.loaded


@pytest.mark.skipif(sys.platform != "linux", reason="Local project locks currently use Linux flock")
def test_cooperating_process_waits_for_lock_then_rejects_stale_save(tmp_path):
    from timelapse_maker.operations import _project_lock
    path = tmp_path / "job.tlmaker"
    save_project(Project(input_folder="original"), path)
    script = """
import sys
from timelapse_maker.operations import ProjectFile, ConflictError
from timelapse_maker.project import Project
file = ProjectFile(sys.argv[1])
file.load()
print('ready', flush=True)
try:
    file.save(Project(input_folder='child'))
except ConflictError:
    print('conflict', flush=True)
else:
    raise SystemExit('unexpected overwrite')
"""
    child = None
    try:
        with _project_lock(path):
            child = subprocess.Popen([sys.executable, "-c", script, str(path)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            assert child.stdout.readline().strip() == "ready"
            with pytest.raises(subprocess.TimeoutExpired):
                child.communicate(timeout=.1)
            save_project(Project(input_folder="parent"), path)
        stdout, stderr = child.communicate(timeout=5)
        assert child.returncode == 0, stderr
        assert stdout.strip() == "conflict"
        assert load_project(path).input_folder == "parent"
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.communicate()


def test_apply_edit_is_one_undo_step_and_failed_patch_preserves_history(tmp_path):
    seq = make_sequence(tmp_path)
    ref = SequenceRef.of(seq)
    original = Project(selected_sequences=(ref,))
    session = ProjectSession(original)
    session.set_catalog([seq])
    patch = {"settings": {"output_fps": 30}, "output_folder": str(tmp_path / 'out'),
             "combine_sequences": True, "view": 1, "select": [], "clip": 1,
             "crop": {"crop_enabled": True, "crop_width": 20, "crop_height": 30},
             "timing": {"trim_start": 1, "trim_end": 2}}
    result = apply_edit(session, patch, expected_revision=0)
    assert result == session.current and session.revision == 1
    assert result.settings.output_fps == 30 and result.combine_sequences
    assert result.selected_sequences == () and result.active_sequence == ref
    assert result.settings_for(ref).trim_start == 1 and result.settings_for(ref).crop_width == 20
    assert session.undo() == original and not session.can_undo
    before_revision, before_redo = session.revision, list(session._redo)
    with pytest.raises(ValueError):
        apply_edit(session, {**patch, "select": [1, 1]}, expected_revision=before_revision)
    assert session.current == original and session.revision == before_revision
    assert session._redo == before_redo and not session.can_undo
    assert session.redo() == result


def test_apply_edit_noop_and_stale_revision(tmp_path):
    session = ProjectSession()
    original = session.current
    assert apply_edit(session, {}, expected_revision=0) == original
    assert session.revision == 0 and not session.can_undo
    with pytest.raises(ConflictError):
        apply_edit(session, {}, expected_revision=1)
    with pytest.raises(ConflictError):
        apply_edit(session, {"output_folder": str(tmp_path)}, expected_revision=False)
    assert session.current == original and session.revision == 0


@pytest.mark.parametrize('selector', ['index', 'reference', 'id'])
def test_apply_edit_selectors_use_initial_snapshot_and_keep_offline_target(selector):
    ref = SequenceRef('/offline', 'A', '.png', 0, 3)
    original = Project(crops=((ref, Crop(True, 0, 0, 20, 30)),))
    session = ProjectSession(original)
    value = {'index': 1, 'reference': asdict(ref), 'id': session.clip_id(ref)}[selector]
    result = apply_edit(session, {'clip': value, 'crop': {'crop_enabled': False, 'crop_width': None, 'crop_height': None},
                                  'timing': {'hold_seconds': .5}, 'select': [], 'view': value})
    assert result.crops == () and result.selected_sequences == ()
    assert result.active_sequence == ref and result.timings == ((ref, Timing(hold_seconds=.5)),)
    assert session.revision == 1 and session.undo() == original


@pytest.mark.parametrize('patch', [
    {'unknown': 1}, {'settings': {'unknown': 1}}, {'clip': 1, 'crop': {'unknown': 1}},
    {'clip': 1, 'timing': {'unknown': 1}}, {'select': [True]}, {'select': [1, 1]},
    {'view': 'not-a-session-id'}, {'clip': 1, 'timing': {'trim_start': 100}},
    {'settings': {'output_fps': 30}, 'output_folder': None},
])
def test_apply_edit_rejects_entire_invalid_patch(tmp_path, patch):
    seq = make_sequence(tmp_path)
    session = ProjectSession(Project(selected_sequences=(SequenceRef.of(seq),)))
    session.set_catalog([seq])
    before = session.current
    with pytest.raises(ValueError):
        apply_edit(session, patch)
    assert session.current == before and session.revision == 0
    assert not session.can_undo and not session.can_redo


def test_apply_edit_validates_final_timing_after_global_and_clip_edits(tmp_path):
    seq = make_sequence(tmp_path)
    ref = SequenceRef.of(seq)
    session = ProjectSession(Project(selected_sequences=(ref,)))
    session.set_catalog([seq])
    result = apply_edit(session, {'settings': {'trim_start': 100}, 'clip': 1,
                                  'timing': {'trim_start': 1},
                                  'crop': {'crop_enabled': True, 'crop_width': 20, 'crop_height': 20}})
    assert result.settings.trim_start == 100 and result.settings_for(ref).trim_start == 1
    before = session.current
    with pytest.raises(ValueError):
        apply_edit(session, {'clip': 1, 'timing': {'trim_start': 100}})
    assert session.current == before and session.revision == 1


def test_apply_edit_serializes_competing_expected_revisions(tmp_path):
    import threading
    session = ProjectSession()
    barrier = threading.Barrier(3)
    outcomes = []
    def edit(name):
        barrier.wait(timeout=5)
        try:
            apply_edit(session, {'output_folder': str(tmp_path / name)}, expected_revision=0)
        except ConflictError:
            outcomes.append('conflict')
        else:
            outcomes.append('applied')
    workers = [threading.Thread(target=edit, args=(name,)) for name in ('first', 'second')]
    for worker in workers:
        worker.start()
    barrier.wait(timeout=5)
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert sorted(outcomes) == ['applied', 'conflict']
    assert session.revision == 1 and len(session._undo) == 1


@pytest.mark.parametrize("value", [1, "false", None])
def test_project_file_requires_boolean_overwrite(tmp_path, value):
    path = tmp_path / "project.tlmaker"
    with pytest.raises(ValueError, match="Overwrite permission"):
        ProjectFile(path).save(Project(), overwrite=value)
    assert not path.exists()


def test_catalog_registration_is_undoable_and_rescan_keeps_identity(tmp_path):
    sequence = make_sequence(tmp_path / "input")
    ref = SequenceRef.of(sequence)
    session = ProjectSession()
    session.set_catalog([sequence])
    identifier = session.clip_id(ref)
    assert session.revision == 1 and session.can_undo
    session.set_catalog([sequence])
    assert session.revision == 1 and session.clip_id(ref) == identifier
    session.undo()
    assert session.inspect()["clips"] == []
    with pytest.raises(ValueError, match="Unknown clip"):
        session.resolve_clip(identifier)
    session.save(tmp_path / "empty.tlmaker")
    session.redo()
    assert session.clip_id(ref) == identifier


def test_offline_last_override_reset_retains_identity_across_save_and_edits(tmp_path):
    ref = SequenceRef(str(tmp_path / "offline"), "A", ".png", 0, 3)
    session = ProjectSession(Project(crops=((ref, Crop(True, 1, 2, 10, 20)),)))
    identifier = session.clip_id(ref)
    apply_edit(session, {"clip": identifier, "crop": asdict(Crop()), "select": [], "view": None})
    assert session.current.crops == ()
    session.set_catalog([])
    info = session.inspect()["clips"]
    assert len(info) == 1 and info[0]["id"] == identifier and not info[0]["available"]
    path = tmp_path / "offline.tlmaker"
    session.save(path)
    reopened = ProjectSession.open(path)
    apply_edit(reopened, {"clip": identifier, "timing": {"hold_seconds": .5}})
    assert reopened.current.timings == ((ref, Timing(hold_seconds=.5)),)
    assert reopened.clip_id(ref) == identifier


def test_editor_keeps_unedited_offline_and_deselected_catalog_ids(tmp_path):
    sequence = make_sequence(tmp_path / "available")
    ref = SequenceRef.of(sequence)
    offline = replace(ref, directory=str(tmp_path / "offline"))
    base = Project(crops=((offline, Crop(True, 0, 0, 20, 30)),)).with_clips([ref])
    reset = project_from_editor(base, base.settings, [ref, offline], [], offline, "", "", False)
    final = project_from_editor(reset, reset.settings, [ref], [], None, "", "", False)
    assert final.clips == base.clips and final.crops == ()
    assert set(final.known_refs()) == {ref, offline}


def test_import_new_folder_resets_registry_but_preserves_undo_identity(tmp_path):
    old, new = make_sequence(tmp_path / "old"), make_sequence(tmp_path / "new")
    original, sequences = import_folder(Project(), old.directory)
    session = ProjectSession(original)
    session.set_catalog(sequences)
    identifier = session.clip_id(SequenceRef.of(old))
    imported, sequences = import_folder(session.current, new.directory, replace_existing=True)
    session.commit(imported)
    session.set_catalog(sequences)
    assert session.current.known_refs() == (SequenceRef.of(new),)
    session.undo()
    assert session.clip_id(SequenceRef.of(old)) == identifier



def test_import_applies_detected_lens_profiles_unless_turned_off(tmp_path, monkeypatch):
    """darktable-style: an unambiguous detected profile is applied to new clips on import; a preference turns it off."""
    from timelapse_maker import lens as lens_module, operations, preferences
    from timelapse_maker.project import Project
    folder = tmp_path / "shoot"; folder.mkdir()
    for index in range(3):
        (folder / f"IMG_{index:04}.png").write_bytes(b"")
    profile = lens_module.LensProfile("Synthetic Camera", "Synthetic Lens", 35., 1.5, 1.5, (96, 64), "poly3", (.01,), "lensfun:synthetic.xml:" + "0" * 64)
    seen = []
    monkeypatch.setattr("timelapse_maker.metadata.inspect_file", lambda path: {"width": 96, "height": 64})
    monkeypatch.setattr(lens_module, "detected_lens_profile", lambda metadata, size: seen.append(size) or profile)
    monkeypatch.setattr(preferences, "runtime_values", lambda: {"lens-auto-apply": True})
    project, sequences = operations.import_folder(Project(), folder)
    (ref, lens), = project.lenses
    assert ref == SequenceRef.of(sequences[0]) and lens.lens_profile == profile and seen == [(96, 64)]
    monkeypatch.setattr(preferences, "runtime_values", lambda: {"lens-auto-apply": False})
    assert operations.import_folder(Project(), folder)[0].lenses == ()
    # Unreadable metadata never blocks an import.
    monkeypatch.setattr(preferences, "runtime_values", lambda: {"lens-auto-apply": True})
    monkeypatch.setattr("timelapse_maker.metadata.inspect_file", lambda path: (_ for _ in ()).throw(OSError("gone")))
    assert operations.import_folder(Project(), folder)[0].lenses == ()


def test_auto_lens_skips_zoom_during_shoot_and_drops_vignetting_on_aperture_change(tmp_path, monkeypatch):
    """Review fix: detection must look at the whole clip, not only its first frame."""
    from dataclasses import replace as dc_replace
    from timelapse_maker import lens as lens_module, operations, preferences
    from timelapse_maker.project import Project, RenderSettings
    folder = tmp_path / "shoot"; folder.mkdir()
    for index in range(3):
        (folder / f"IMG_{index:04}.png").write_bytes(b"")
    profile = lens_module.LensProfile("Synthetic Camera", "Synthetic Lens", 35., 1.5, 1.5, (96, 64), "poly3", (.01,),
                                      "lensfun:synthetic.xml:" + "0" * 64, aperture=5., vignetting=(-.1, 0., 0.))
    monkeypatch.setattr(lens_module, "detected_lens_profile", lambda metadata, size: profile)
    monkeypatch.setattr(preferences, "runtime_values", lambda: {"lens-auto-apply": True})
    base = {"width": 96, "height": 64, "camera_make": "Synthetic", "lens": "Synthetic Lens", "focal_length_mm": 35., "aperture": "5"}
    frames = {}
    monkeypatch.setattr("timelapse_maker.metadata.inspect_file", lambda path: frames.get(path.name, base))
    frames["IMG_0002.png"] = {**base, "focal_length_mm": 50.}
    assert operations.import_folder(Project(), folder)[0].lenses == ()  # zoomed mid-shoot: leave it to the user
    frames["IMG_0002.png"] = {**base, "aperture": "8"}
    project = Project(settings=RenderSettings(lens_tca_strength=.5))
    (_, lens), = operations.import_folder(project, folder)[0].lenses
    assert lens.lens_profile.vignetting is None and lens.lens_profile.aperture is None
    assert lens.lens_tca_strength == .5  # project-level lens settings are kept
