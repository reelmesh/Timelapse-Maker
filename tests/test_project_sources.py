"""Metadata-only checks for changing a source folder in an existing project."""

from concurrent.futures import CancelledError
from pathlib import Path

import pytest

from timelapse_maker.engine import find_sequences
from timelapse_maker.operations import (ProjectSession, import_folder, missing_source_paths,
                                        offline_sequences, requires_replacement, scan_project)
from timelapse_maker.project import Project, SequenceRef, load_project, save_project
from timelapse_maker.relink import apply_relink, capture_sources, review_relink


def shoot(root, prefix="A"):
    root.mkdir(parents=True)
    for index in range(1, 6):
        (root / f"{prefix}{index:03}.png").write_bytes(bytes([index]) * 50)
    sequence, = find_sequences(root)
    return sequence


@pytest.fixture
def saved_shoot(tmp_path):
    root = tmp_path / "shoot"
    sequence = shoot(root)
    ref = SequenceRef.of(sequence)
    edited = Project(input_folder=str(root), selected_sequences=(ref,), active_sequence=ref)
    path = tmp_path / "edited.tlmaker"
    save_project(capture_sources(edited.with_markers(ref, (1, 4)), [sequence]), path)
    session = ProjectSession.open(path)
    session.set_catalog(scan_project(session.current))
    return session, root, path


def test_same_folder_scan_does_not_silently_adopt_appended_photos(saved_shoot):
    session, root, path = saved_shoot
    before = session.current
    (root / "A006.png").write_bytes(b"added later")
    detected, = find_sequences(root)
    assert detected.frame_count == 6

    assert not requires_replacement(before, root)
    candidate, sequences = import_folder(before, root)
    session.commit(candidate)
    session.set_catalog(sequences)
    recorded, = session.sequences
    assert recorded.frame_count == 5
    assert session.current == before == load_project(path)
    assert not session.can_undo


def test_same_folder_alias_keeps_markers_and_recorded_references(saved_shoot, tmp_path):
    session, root, _ = saved_shoot
    target = tmp_path / "real"
    root.rename(target)
    root.symlink_to(target, target_is_directory=True)
    candidate, sequences = import_folder(session.current, target, replace_existing=True)
    assert candidate == session.current
    assert tuple(sequences) == session.sequences


@pytest.mark.parametrize("filename", ["A001.png", "A003.png", "A005.png"])
def test_equal_size_sample_replacement_stays_offline_until_restored(saved_shoot, filename):
    session, root, path = saved_shoot
    before = session.current
    frame = root / filename
    original = frame.read_bytes()
    frame.write_bytes(b"x" * len(original))
    project, available = import_folder(before, root)
    assert not available
    assert offline_sequences(project, available) == before.selected_sequences
    assert project == before == load_project(path)
    frame.write_bytes(original)
    assert tuple(scan_project(project)) == session.sequences


def test_rescan_hashes_only_the_three_recorded_samples_and_checks_scope(saved_shoot, monkeypatch):
    from timelapse_maker import relink

    session, _, _ = saved_shoot
    hashed, authorized = [], set()
    original = relink._digest

    def observe(path, *args):
        assert path in authorized
        hashed.append(path.name)
        return original(path, *args)

    monkeypatch.setattr(relink, "_digest", observe)
    assert tuple(scan_project(session.current, check_path=authorized.add)) == session.sequences
    assert hashed == ["A001.png", "A003.png", "A005.png"]
    assert authorized == set(session.sequences[0].frames)


def test_empty_cancelled_or_failed_replacement_preserves_edited_shoot(saved_shoot, tmp_path):
    session, _, path = saved_shoot
    before, binding, catalog = session.current, session.file, session.sequences
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "readme.txt").touch()
    assert requires_replacement(before, empty)
    with pytest.raises(ValueError, match="No image sequences"):
        import_folder(before, empty, replace_existing=True)
    with pytest.raises(ValueError, match="readable"):
        import_folder(before, "", replace_existing=True)
    with pytest.raises(ValueError, match="readable"):
        import_folder(before, tmp_path / "missing", replace_existing=True)
    with pytest.raises(CancelledError):
        import_folder(before, empty, lambda: True, replace_existing=True)
    assert session.current == before == load_project(path)
    assert session.sequences == catalog
    assert session.file is binding
    assert not session.can_undo


def test_different_folder_requires_explicit_undoable_replacement(saved_shoot, tmp_path):
    session, _, path = saved_shoot
    before, binding = session.current, session.file
    other = shoot(tmp_path / "other", "B")
    assert not requires_replacement(Project(), other.directory)
    assert requires_replacement(before, other.directory)
    with pytest.raises(ValueError, match="Confirm replacement"):
        import_folder(before, other.directory)
    with pytest.raises(ValueError, match="true or false"):
        import_folder(before, other.directory, replace_existing="yes")
    candidate, sequences = import_folder(before, other.directory, replace_existing=True)
    session.commit(capture_sources(candidate, sequences))
    session.set_catalog(sequences)
    replacement = session.current
    assert replacement.selected_sequences == (SequenceRef.of(other),)
    assert replacement.markers == ()
    assert session.undo() == before
    assert not session.can_undo
    assert session.redo() == replacement
    assert session.file is binding
    assert load_project(path) == before


def test_locate_missing_folders_in_reverse_order_and_restore_excluded_clip(tmp_path):
    root = tmp_path / "shoots"
    sequences = [shoot(root / "day", "A"), shoot(root / "night", "B")]
    a, b = map(SequenceRef.of, sequences)
    original = Project(str(root), selected_sequences=(a, b)).with_markers(a, (1,)).with_markers(b, (3,))
    project = capture_sources(original, sequences)
    ids = {clip.reference: clip.id for clip in project.clips}
    moved = tmp_path / "moved"
    root.rename(moved)
    assert offline_sequences(project, scan_project(project)) == (a, b)

    path = tmp_path / "offline.tlmaker"
    save_project(project.with_included(a, False), path)
    project = load_project(path)
    for ref, remaining in ((b, (a,)), (a, ())):
        folder = moved / Path(ref.directory).name
        review = review_relink(project, ref.directory, str(folder))
        project = apply_relink(project, review, {ids[ref]: str(folder)})
        assert offline_sequences(project, scan_project(project)) == remaining

    save_project(project, path)
    restored = load_project(path)
    assert missing_source_paths(restored, scan_project(restored)) == []
    first, second = restored.display_order
    assert restored.selected_sequences == (second,)
    assert restored.with_included(first, True).selected_sequences == (first, second)
    assert [clip.id for clip in restored.clips] == [ids[a], ids[b]]
    assert dict(restored.markers) == {first: (1,), second: (3,)}
