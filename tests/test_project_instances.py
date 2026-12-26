"""Metadata-only tests of source sharing, additive import and guarded v24 migration."""
from concurrent.futures import CancelledError
from dataclasses import replace
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from timelapse_maker import operations, preferences, relink, rendering
from timelapse_maker.automation import AutomationService
from timelapse_maker.cli import main
from timelapse_maker.engine import TimingMap
from timelapse_maker.operations import (ConflictError, ProjectSession, UpgradeRequired, add_folder, apply_edit,
                                        duplicate_edit, offline_sequences, scan_project)
from timelapse_maker.project import (PROJECT_VERSION, Crop, Lens, Project, SequenceRef, Timing, load_project,
                                     migration_backups, save_project)
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from test_project_sources import shoot


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, 'runtime_values', lambda: {'lens-auto-apply': False})
    folder = tmp_path / 'original'
    photos = shoot(folder)
    ref = SequenceRef.of(photos)
    project = Project(str(folder), selected_sequences=(ref,), active_sequence=ref,
                      crops=((ref, Crop(True, 4, 6, 32, 24)),), timings=((ref, Timing(hold_seconds=.5)),),
                      lenses=((ref, Lens(lens_manual_enabled=True, lens_manual_amount=.02)),),
                      markers=((ref, (1, 3)),))
    project = capture_sources(project, [photos])
    path = tmp_path / 'legacy.tlmaker'
    save_project(project, path)
    def old_ref(item):
        item.pop('instance_id', None)
        return item
    data = json.loads(path.read_text(), object_hook=old_ref)
    data['version'] = 24
    original = json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(original)
    return project, path, original


def _session(path):
    session = ProjectSession.open(path)
    session.set_catalog(scan_project(session.current))
    return session


def test_duplicate_is_a_shared_source_with_independent_edit_and_portable_registry(legacy, tmp_path):
    original, path, old = legacy
    session = _session(path)
    first = original.active_sequence
    project = duplicate_edit(session, first, expected_revision=0)
    second = project.active_sequence
    assert project.selected_sequences == project.display_order == (first, second)
    assert second != first and second.source_ref == first
    assert session.clip_id(first) == original.clips[0].id and second.instance_id == session.clip_id(second)
    assert project.clips[0].source is project.clips[1].source
    assert session.sequences[0].frames is session.sequences[1].frames
    assert project.settings_for(first) == project.settings_for(second)
    assert project.markers_for(first) == project.markers_for(second)
    assert session.undo() == original and len(session.sequences) == 1
    assert session.redo() == project and len(session.sequences) == 2
    with pytest.raises(ConflictError):
        duplicate_edit(session, first, expected_revision=0)
    edited = apply_edit(session, {'clip': second.instance_id, 'crop': {'crop_width': 64},
                                  'timing': {'hold_seconds': 0}, 'markers': {'set': [0, 4]}})
    assert edited.settings_for(first) == original.settings_for(first)
    assert edited.settings_for(second).crop_width == 64 and edited.settings_for(second).hold_seconds == 0
    assert edited.markers_for(first) == (1, 3) and edited.markers_for(second) == (0, 4)
    state = session.inspect()
    assert {row['source_id'] for row in state['clips']} == {original.clips[0].id}
    assert 'source' not in state['project']['clips'][1]
    saved = tmp_path / 'two.tlmaker'
    session.save(saved)
    assert path.read_bytes() == old and migration_backups(path) == ()
    data = json.loads(saved.read_text())
    assert data['version'] == PROJECT_VERSION >= 25
    assert data['clips'][1]['source_id'] == original.clips[0].id
    assert 'source' not in data['clips'][1] and 'source' in data['clips'][0]
    reopened = _session(saved)
    assert reopened.current == edited
    assert reopened.sequences[0].frames is reopened.sequences[1].frames
    assert reopened.current.clips[0].source is reopened.current.clips[1].source


def test_duplicate_of_excluded_and_offline_source_is_independent_and_relinks_once(legacy, tmp_path, monkeypatch):
    original, _, _ = legacy
    first = original.active_sequence
    project = original.with_included(first, False).duplicate_edit(first)
    second = project.active_sequence
    project = project.with_markers(second, (2,)).with_included(second, True)
    assert project.display_order == (first, second) and project.selected_sequences == (second,)
    moved = Path(first.directory).rename(tmp_path / 'moved')
    assert offline_sequences(project, scan_project(project)) == (first, second)
    report = review_relink(project, first.directory, str(moved))
    row, = report['clips']
    assert row['shared_edits'] == [second.instance_id]
    located = apply_relink(project, report, {second.instance_id: str(moved)})
    heads = []
    digest = relink._digest
    def observe(path, *args):
        heads.append(path.name)
        return digest(path, *args)
    monkeypatch.setattr(relink, '_digest', observe)
    catalog = scan_project(located)
    assert heads == ['A001.png', 'A003.png', 'A005.png']
    assert len(catalog) == 2 and catalog[0].frames is catalog[1].frames
    original_ref, copied_ref = located.display_order
    assert original_ref.directory == copied_ref.directory == str(moved)
    assert located.markers_for(original_ref) == (1, 3) and located.markers_for(copied_ref) == (2,)
    assert located.ordered_sequences(catalog) == [catalog[1]]
    assert located.ordered_sequences([catalog[0]]) == [catalog[1]]


def test_render_paths_and_timing_follow_duplicate_identity_through_reorder(legacy, tmp_path):
    original, _, _ = legacy
    first = original.active_sequence
    session = ProjectSession(original)
    session.set_catalog(scan_project(original))
    apply_edit(session, {'duplicate_edit': session.clip_id(first)})
    second = session.current.active_sequence
    edited = apply_edit(session, {'clip': second.instance_id, 'timing': {'trim_start': 2, 'hold_seconds': 0}})
    durations = [TimingMap(edited.settings_for(SequenceRef.of(seq)), seq.frame_count).output_frames
                 for seq in edited.ordered_sequences(session.sequences)]
    assert durations == [17, 3]
    paths = rendering.planned_outputs(edited, session.sequences, tmp_path, '{sequence}')
    assert len(set(paths)) == 2
    assert paths[0] == rendering.planned_outputs(original, session.sequences[:1], tmp_path, '{sequence}')[0]
    assert paths[::-1] == rendering.planned_outputs(edited.move_sequence(second, -1), session.sequences,
                                                   tmp_path, '{sequence}')
    assert (paths[1],) == rendering.planned_outputs(edited.with_included(first, False), session.sequences,
                                                  tmp_path, '{sequence}')
    os.link(session.sequences[0].frames[0], paths[1])
    with pytest.raises(ValueError, match='source frame'):
        rendering._validate_destinations((paths[1],), session.sequences[1:], edited)


@pytest.mark.parametrize('bad', ['source', 'missing', 'self', 'identity', 'different_path', 'old_schema'])
def test_reject_invalid_or_circular_instance_reference(legacy, tmp_path, bad):
    original, _, _ = legacy
    path = tmp_path / 'corrupt.tlmaker'
    save_project(original.duplicate_edit(original.active_sequence), path)
    data = json.loads(path.read_text())
    first, second = data['clips']
    if bad == 'source':
        second['source'] = first['source']
    elif bad == 'missing':
        second['source_id'] = str(uuid4())
    elif bad == 'self':
        second['source_id'] = second['id']
    elif bad == 'identity':
        second['id'] = str(uuid4())
    elif bad == 'different_path':
        second['reference']['directory'] += '/other'
    else:
        data['version'] = 24
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        load_project(path)


def test_upgrade_needs_explicit_consent_and_preserves_a_reopenable_exact_copy(legacy, tmp_path):
    original, path, contents = legacy
    session = _session(path)
    session.commit(original.duplicate_edit(original.active_sequence))
    with pytest.raises(UpgradeRequired) as required:
        session.save(overwrite=True)
    assert required.value.version == 24 and not required.value.backup_path.exists()
    assert path.read_bytes() == contents
    approvals = []
    session.save(allow_upgrade=True, check_write=approvals.append)
    backup, = migration_backups(path)
    assert backup == required.value.backup_path == session.file.backup_path and backup in approvals
    assert load_project(backup) == original and backup.read_bytes() == contents
    assert load_project(path) == session.current
    assert all(key not in json.loads(path.read_text()) for key in ('allow_upgrade', 'overwrite'))
    session.save()
    assert migration_backups(path) == (backup,)
    alias = tmp_path / 'export.mov'
    os.link(backup, alias)
    with pytest.raises(ValueError, match='backup'):
        rendering.protect_project_files([alias], ProjectSession.open(path).file.path)


def test_backup_collision_failure_and_concurrent_writer_never_overwrite_an_old_project(legacy, monkeypatch):
    _, path, contents = legacy
    session = _session(path)
    with pytest.raises(UpgradeRequired) as error:
        session.save()
    backup = error.value.backup_path
    backup.write_bytes(b'other')
    with pytest.raises(ConflictError, match='backup'):
        session.save(allow_upgrade=True)
    assert backup.read_bytes() == b'other' and path.read_bytes() == contents
    backup.unlink()
    def fail(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(operations, 'atomic_write_bytes', fail)
    with pytest.raises(OSError, match='disk full'):
        session.save(allow_upgrade=True)
    assert path.read_bytes() == contents
    def race(target, data, **kwargs):
        target.write_bytes(data)
        path.write_bytes(b'changed elsewhere')
    monkeypatch.setattr(operations, 'atomic_write_bytes', race)
    with pytest.raises(ConflictError, match='changed during backup'):
        session.save(allow_upgrade=True)
    assert path.read_bytes() == b'changed elsewhere' and backup.read_bytes() == contents


def test_additive_import_preserves_inclusion_order_duplicates_offline_and_existing_boundaries(legacy, tmp_path):
    original, _, _ = legacy
    ref = original.active_sequence
    base = original.duplicate_edit(ref).with_included(ref, False)
    added_seq = shoot(tmp_path / 'more', 'B')
    added_ref = SequenceRef.of(added_seq)
    (Path(ref.directory) / 'A006.png').write_bytes(b'append')
    unchanged, rows = add_folder(base, ref.directory)
    assert unchanged == base and [row.frame_count for row in rows] == [5, 5]
    more, rows = add_folder(base, added_seq.directory)
    assert more.display_order == base.display_order + (added_ref,)
    assert more.selected_sequences == base.selected_sequences + (added_ref,)
    assert more.active_sequence == base.active_sequence and more.lenses == base.lenses
    assert more.clips[:2] == base.clips
    assert len(rows) == 3 and rows[0].frames is rows[1].frames
    saved = tmp_path / 'added.tlmaker'
    save_project(more, saved)
    assert scan_project(load_project(saved)) == rows
    Path(ref.directory).rename(tmp_path / 'offline')
    assert offline_sequences(more, scan_project(more)) == base.display_order
    with pytest.raises(CancelledError):
        add_folder(more, added_seq.directory, lambda: True)


def test_add_and_duplicate_through_automation_and_cli(legacy, tmp_path, capsys):
    original, path, contents = legacy
    extra = shoot(tmp_path / 'more', 'B')
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        start = service.project_open(str(path))
        sid = start['session_id']
        with pytest.raises(ValueError, match='add'):
            service.project_scan(sid, start['revision'], str(extra.directory), add=True, replace_existing=True)
        added = service.project_scan(sid, start['revision'], str(extra.directory), add=True)
        assert len(added['clips']) == 2 and added['revision'] == start['revision'] + 1
        edited = service.project_edit(sid, added['revision'], {'duplicate_edit': original.clips[0].id})
        assert len(edited['clips']) == 3 and edited['clips'][2]['source_id'] == original.clips[0].id
        restored = service.project_history(sid, edited['revision'], 'undo')
        assert restored['clips'] == added['clips']
        with pytest.raises(UpgradeRequired):
            service.project_save(sid, restored['revision'])
        assert path.read_bytes() == contents
    finally:
        service.close()
    assert main(['add-folder', str(path), '--input', str(extra.directory), '--json']) == 1
    assert json.loads(capsys.readouterr().out)['error']['type'] == 'UpgradeRequired'
    assert main(['add-folder', str(path), '--input', str(extra.directory), '--allow-upgrade', '--json']) == 0
    assert len(json.loads(capsys.readouterr().out)['clips']) == 2
    assert migration_backups(path)[0].read_bytes() == contents
