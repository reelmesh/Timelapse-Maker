"""Persistence acceptance across shared GUI snapshots and headless operations."""
from timelapse_maker.operations import missing_source_paths, scan_project
from dataclasses import replace

import pytest

from timelapse_maker.engine import Sequence
from timelapse_maker.operations import ProjectSession, apply_edit, project_from_editor, scan_project
from timelapse_maker.project import Crop, Project, SequenceRef, Timing
from timelapse_maker.relink import capture_sources, review_relink, apply_relink


def test_gui_snapshot_and_headless_edit_preserve_the_same_clip_identities(tmp_path):
    first = SequenceRef(str(tmp_path / "first"), "A", ".png", 0, 3)
    second = replace(first, directory=str(tmp_path / "second"), prefix="B")
    offline = replace(first, directory=str(tmp_path / "offline"), prefix="C")
    base = Project(input_folder=str(tmp_path), selected_sequences=(second, first, offline),
                   crops=((second, Crop(True, 1, 2, 40, 50)),),
                   timings=((offline, Timing(trim_start=2, trim_end=5)),))
    session = ProjectSession(base)
    identifiers = {ref: session.clip_id(ref) for ref in base.known_refs()}
    settings = replace(base.settings, crop_enabled=True, crop_x=3, crop_y=4,
                       crop_width=20, crop_height=30, trim_start=1, trim_end=3,
                       hold_seconds=.25)
    gui = project_from_editor(base, settings, (first, second), (first,), first,
                              base.input_folder, str(tmp_path / "output"), True)
    apply_edit(session, {
        "clip": identifiers[first], "view": identifiers[first],
        "select": [identifiers[first], identifiers[offline]], "combine_sequences": True,
        "output_folder": str(tmp_path / "output"),
        "crop": {"crop_enabled": True, "crop_x": 3, "crop_y": 4, "crop_width": 20, "crop_height": 30},
        "timing": {"trim_start": 1, "trim_end": 3, "hold_seconds": .25},
    })
    assert session.current == gui
    assert gui.clips == base.clips
    path = tmp_path / "edited.tlmaker"
    session.save(path)
    reopened = ProjectSession.open(path)
    assert reopened.current == gui
    assert {ref: reopened.clip_id(ref) for ref in reopened.current.known_refs()} == identifiers
    assert reopened.current.settings_for(second).crop_x == 1
    assert reopened.current.settings_for(offline).trim_start == 2


@pytest.mark.parametrize("override", ["crop", "timing"])
def test_offline_last_override_reset_survives_reopen_relink_and_undo(tmp_path, override):
    old = tmp_path / "unavailable"
    new = tmp_path / "relocated"
    ref = SequenceRef(str(old), "A", ".png", 0, 3)
    kwargs = {"crops": ((ref, Crop(True, 0, 0, 20, 20)),)} if override == "crop" else {
        "timings": ((ref, Timing(trim_start=1)),)}
    old.mkdir()
    frames = tuple(old / f"A{index:03}.png" for index in range(2))
    for frame in frames:
        frame.write_bytes(b"identity fixture; no decoding")
    sequence = Sequence(old, "A", ".png", 0, 3, frames)
    session = ProjectSession(capture_sources(Project(**kwargs), [sequence]))
    old.rename(new)
    identifier = session.clip_id(ref)
    reset = {"crop_enabled": False, "crop_x": 0, "crop_y": 0, "crop_width": None, "crop_height": None} if override == "crop" else {"trim_start": 0}
    apply_edit(session, {"clip": identifier, override: reset, "select": [], "view": None})
    assert session.current.crops == () and session.current.timings == ()
    assert session.current.selected_sequences == () and session.current.active_sequence is None
    assert session.resolve_clip(identifier) == ref
    path = tmp_path / "offline.tlmaker"
    session.save(path)
    reopened = ProjectSession.open(path)
    assert reopened.resolve_clip(identifier) == ref
    assert reopened.inspect()["clips"][0]["available"] is False
    assert str(old) in missing_source_paths(reopened.current, scan_project(reopened.current))

    review = review_relink(reopened.current, str(old), str(new))
    reopened.commit(apply_relink(reopened.current, review, {identifier: str(new)}))
    moved = replace(ref, directory=str(new))
    assert reopened.resolve_clip(identifier) == moved
    reopened.undo()
    assert reopened.resolve_clip(identifier) == ref
    reopened.redo()
    assert reopened.resolve_clip(identifier) == moved
    reopened.save()
    final = ProjectSession.open(path)
    assert final.resolve_clip(identifier) == moved
    assert final.current.selected_sequences == ()
    assert final.current.crops == () and final.current.timings == ()
    assert final.session_id != reopened.session_id


def test_unselected_catalog_clip_survives_empty_catalog_gui_snapshot_and_save(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    frames = tuple(root / f"A{index:03}.png" for index in range(2))
    for frame in frames:
        frame.write_bytes(b"scan-only fixture; never decoded")
    sequence = Sequence(root, "A", ".png", 0, 3, frames)
    ref = SequenceRef.of(sequence)
    session = ProjectSession()
    session.set_catalog((sequence,))
    identifier = session.clip_id(ref)
    session.set_catalog(())
    gui = project_from_editor(session.current, session.current.settings, (), (), None, "", "", False)
    session.commit(gui)
    path = tmp_path / "catalog.tlmaker"
    session.save(path)
    reopened = ProjectSession.open(path)
    assert reopened.current.selected_sequences == ()
    assert reopened.resolve_clip(identifier) == ref
    assert scan_project(reopened.current) == [sequence]
    reopened.set_catalog(scan_project(reopened.current))
    assert reopened.inspect()["clips"][0]["available"] is True
    assert reopened.clip_id(ref) == identifier
