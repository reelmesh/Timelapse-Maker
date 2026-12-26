"""Atomic recovery, migration, selective restore and bounded on-disk history."""
from dataclasses import replace
import errno
import json
from uuid import uuid4

import pytest

from timelapse_maker import _storage, versions
from timelapse_maker.operations import ProjectSession, ConflictError, UpgradeRequired, apply_edit
from timelapse_maker.project import Crop, PanZoom, Project, Transform, load_project, save_project
from timelapse_maker.variants import active, edit_variant, select
from timelapse_maker.versions import (VersionLimits, archive_path, clear_recoveries, list_versions,
                                      store_version, compare_versions, restore_parameters)
from test_project_sources import saved_shoot


@pytest.fixture(autouse=True)
def recovery_home(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))


def test_history_reopens_both_stacks_with_validated_shared_manifest(saved_shoot):
    session, _, path = saved_shoot
    original = session.current
    one = apply_edit(session, {'clip': 1, 'markers': {'set': [2]}})
    two = apply_edit(session, {'clip': 1, 'timing': {'hold_seconds': 1}})
    session.undo()
    session.save()
    reopened = ProjectSession.open(path)
    assert not reopened.file.warning and reopened.revision == 0
    assert reopened.history_snapshot() == ((original,), (two,))
    assert reopened.current == one and reopened.can_undo and reopened.can_redo
    assert reopened.history_target('redo').clips[0] is reopened.current.clips[0]
    assert reopened.redo() == two and reopened.undo() == one and reopened.undo() == original
    assert 'A001.png' not in (archive_path(path) / 'history.json').read_text()
    assert len(ProjectSession.open(path, limits=VersionLimits(history=1)).history_snapshot()[0]) == 1
    reopened.save(limits=VersionLimits(history=0))
    assert ProjectSession.open(path).history_snapshot() == ((), ())


@pytest.mark.parametrize('bad', ['truncated', 'schema', 'revision', 'identity', 'malformed', 'symlink'])
def test_bad_history_never_prevents_open_or_edits_the_document(saved_shoot, bad, tmp_path):
    session, _, path = saved_shoot
    session.commit(replace(session.current, combine_sequences=True))
    session.save()
    target = archive_path(path) / 'history.json'
    if bad == 'truncated':
        target.write_bytes(b'{"version"')
    elif bad == 'revision':
        save_project(replace(session.current, output_folder='changed'), path)
    elif bad == 'symlink':
        other = tmp_path / 'unrelated'
        target.rename(other)
        target.symlink_to(other)
    else:
        body = json.loads(target.read_text())
        if bad == 'schema':
            body['schema'] += 1
        elif bad == 'identity':
            body['undo'][0]['clips'] = [str(uuid4())]
        else:
            body['undo'] = [None]
        body.pop('checksum')
        target.write_bytes(versions._json(dict(body, checksum=versions._digest(versions._json(body)))))
    before = path.read_bytes()
    opened = ProjectSession.open(path)
    assert opened.current == load_project(path)
    assert opened.file.warning and not opened.can_undo and not opened.can_redo
    assert path.read_bytes() == before


def test_selective_restore_matches_source_and_changes_only_the_chosen_parameters(saved_shoot):
    session, _, path = saved_shoot
    original = session.current
    clip = original.clips[0].id
    version = store_version(original, path, kind='snapshot', label='Before crop', limits=VersionLimits())
    candidate = apply_edit(session, {'clip': clip, 'markers': {'set': [0, 3]}, 'timing': {'hold_seconds': 2}})
    assert compare_versions(candidate, version.read(), clip)['parameters'] == ['timing', 'markers']
    session.commit(restore_parameters(candidate, version.read(), clip, ['timing']))
    assert session.current.timings == original.timings
    assert session.current.markers == candidate.markers
    assert session.undo() == candidate
    other = replace(candidate, clips=(replace(candidate.clips[0], source=None),))
    with pytest.raises(ValueError, match='matching source'):
        restore_parameters(other, original, clip, ['markers'])
    assert load_project(path) == original


def test_selective_piece_transform_requires_the_same_photos_or_a_paired_timing_restore(saved_shoot):
    session, _, _ = saved_shoot
    clip = session.current.clips[0].id
    def adjust(boundary, angle, hold=0):
        return apply_edit(session, {'clip': clip, 'timing': {'trim_splits': [boundary], 'hold_seconds': hold},
                                    'transform': {'piece': 1, 'values': {'rotation': angle}}})
    before = adjust(2, 12)
    moved = adjust(3, -7)
    with pytest.raises(ValueError, match='Timing and Transform'):
        restore_parameters(moved, before, clip, ['transform'])
    assert restore_parameters(moved, before, clip, ['timing', 'transform']) == before
    held = adjust(2, -7, hold=1)
    restored = restore_parameters(held, before, clip, ['transform'])
    assert restored.timings == held.timings and restored.transforms == before.transforms


def _framed(project, side):
    ref = project.active_sequence
    motion = PanZoom(True, (0, 0, side, side), (2, 2, side - 4, side - 4))
    return replace(project, crops=((ref, Crop(True, 0, 0, side, side)),), pan_zooms=((ref, motion),),
                   transforms=((ref, Transform(transform_enabled=True, transform_rotation=side / 100)),))


@pytest.mark.parametrize('which', ['master', 'renamed'])
def test_restore_framing_uses_same_output_even_when_snapshot_viewed_another(saved_shoot, which):
    session, _, path = saved_shoot
    portrait = _framed(edit_variant(_framed(session.current, 480), dict(action='duplicate', name='Portrait')), 320)
    master = select(portrait, 'master')
    viewed, snapshot = (master, portrait) if which == 'master' else (portrait, master)
    saved = store_version(snapshot, path, kind='snapshot', label='Two outputs', limits=VersionLimits()).read()
    clip = viewed.clips[0].id
    assert compare_versions(viewed, saved, clip)['parameters'] == []
    assert compare_versions(viewed, saved, clip)['changed'] == ['active_variant']
    if which == 'renamed':
        viewed = edit_variant(viewed, dict(action='rename', name='Stories'))
    edited = _framed(viewed, 240).with_markers(viewed.active_sequence, (0,))
    comparison = compare_versions(edited, saved, clip)
    assert comparison['parameters'] == ['crop', 'pan_zoom', 'transform', 'markers']
    session.commit(edited)
    restored = restore_parameters(edited, saved, clip, ['crop', 'pan_zoom', 'transform'])
    session.commit(restored)
    assert restored == viewed.with_markers(viewed.active_sequence, (0,))
    assert session.undo() == edited


@pytest.mark.parametrize('which', ['replacement', 'linked'])
def test_selective_restore_never_crosses_output_identity_or_breaks_a_link(saved_shoot, which):
    session, _, _ = saved_shoot
    master = _framed(session.current, 480)
    if which == 'replacement':
        saved = _framed(edit_variant(master, dict(action='duplicate', name='Portrait')), 320)
        current = edit_variant(edit_variant(saved, dict(action='remove')), dict(action='duplicate', name='Portrait'))
        assert active(current).name == active(saved).name and current.active_variant != saved.active_variant
    else:
        saved = edit_variant(master, dict(action='proxy', name='Review'))
        current = select(_framed(select(saved, 'master'), 320), saved.active_variant)
        assert active(current).parent == 'master'
    ref, clip = current.active_sequence, current.clips[0].id
    edited = current.with_markers(ref, (0,))
    assert compare_versions(edited, saved, clip)['parameters'] == ['markers']
    with pytest.raises(ValueError, match='Choose changed parameters'):
        restore_parameters(edited, saved, clip, ['crop'])
    assert restore_parameters(edited, saved, clip, ['markers']) == current


def test_previous_saves_increment_only_on_change_and_never_evict_named_versions(saved_shoot):
    session, _, path = saved_shoot
    limits = VersionLimits(backups=2)
    protected = store_version(session.current, path, kind='snapshot', label='Start', limits=limits)
    for count in range(5):
        session.commit(replace(session.current, output_folder=str(count)))
        session.save(limits=limits)
        session.save(limits=limits)
    entries = list_versions(path)
    assert [row.read().output_folder for row in entries if row.kind == 'backup'] == ['3', '2']
    assert [row for row in entries if row.kind == 'snapshot'] == [protected]
    assert load_project(path).output_folder == '4'
    assert not protected.needs_save_as(path, session.file.fingerprint)
    save_project(Project(), path)
    assert protected.needs_save_as(path, session.file.fingerprint)
    with pytest.raises(ConflictError):
        session.save()
    assert load_project(path) == Project()


@pytest.mark.parametrize('untitled', [True, False])
def test_recovery_keeps_saved_content_and_preserves_a_competing_session(saved_shoot, untitled):
    session, _, path = saved_shoot
    document, base = (None, None) if untitled else (path, session.file.fingerprint)
    before = path.read_bytes()
    project = replace(session.current, combine_sequences=True)
    item = store_version(project, document, kind='recovery', session=session.session_id, base=base, limits=VersionLimits())
    assert item.read() == project and item.needs_save_as(document, base) is untitled
    assert path.read_bytes() == before
    other = store_version(session.current, document, kind='recovery', session=str(uuid4()), base=base, limits=VersionLimits())
    assert item in list_versions(document, recovery=True)
    clear_recoveries(document, session.session_id)
    assert list_versions(document, recovery=True) == [other]
    assert other.read() == session.current


def test_failed_backup_and_interrupted_recovery_leave_valid_files(saved_shoot, monkeypatch):
    session, _, path = saved_shoot
    before = path.read_bytes()
    original = session.current
    options = dict(kind='recovery', limits=VersionLimits(), session=session.session_id)
    recovery = store_version(original, path, **options)
    session.commit(replace(original, output_folder='not saved'))
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'disk full')
    monkeypatch.setattr(_storage, 'publish_file', full)
    with pytest.raises(OSError, match='disk full'):
        store_version(session.current, path, **options)
    with pytest.raises(OSError, match='disk full'):
        session.save()
    assert path.read_bytes() == before and recovery.read() == original
    assert list_versions(path, recovery=True) == [recovery]
    assert session.file.fingerprint == versions._digest(before)


def test_failed_history_does_not_report_published_save_as_a_failed_project(saved_shoot, monkeypatch):
    session, _, path = saved_shoot
    session.commit(replace(session.current, output_folder='saved'))
    def no_history(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'disk full')
    monkeypatch.setattr('timelapse_maker.operations.save_history', no_history)
    session.save()
    assert 'disk full' in session.file.warning and load_project(path) == session.current


def test_archive_does_not_adopt_symlinks_or_foreign_directories(saved_shoot, tmp_path):
    session, _, path = saved_shoot
    foreign = tmp_path / 'photos'
    foreign.mkdir()
    target = archive_path(path)
    target.symlink_to(foreign, target_is_directory=True)
    with pytest.raises(ValueError, match='symbolic'):
        store_version(session.current, path, kind='snapshot', label='First', limits=VersionLimits())
    target.unlink()
    target.mkdir()
    with pytest.raises(ValueError, match='occupied'):
        store_version(session.current, path, kind='snapshot', label='Second', limits=VersionLimits())
    assert list(foreign.iterdir()) == [] and list(target.iterdir()) == []


def test_save_as_repeated_legacy_targets_have_separate_permission_and_stale_checks(tmp_path):
    paths = [tmp_path / f'{label}.tlmaker' for label in ('A', 'B', 'C')]
    for path in paths:
        path.write_text(json.dumps({'version': 1, 'input_folder': path.stem}))
    first, second, third = paths
    session = ProjectSession.open(first)
    session.save(second, overwrite=True, allow_upgrade=True)
    second_backup = session.file.backup_path
    assert load_project(second_backup).input_folder == 'B'
    with pytest.raises(UpgradeRequired):
        session.save(third, overwrite=True)
    assert session.file.path == second and load_project(third).input_folder == 'C'
    session.save(third, overwrite=True, allow_upgrade=True)
    assert session.file.backup_path != second_backup
    assert load_project(session.file.backup_path).input_folder == 'C'
    before = second_backup.read_bytes()
    third.write_text('other writer')
    with pytest.raises(ConflictError):
        session.save(overwrite=True, allow_upgrade=True)
    assert second_backup.read_bytes() == before


def test_redo_duplicate_is_restored_from_identical_original_without_a_second_manifest(saved_shoot):
    session, _, path = saved_shoot
    duplicate = apply_edit(session, {'duplicate_edit': 1})
    source = session.undo()
    session.save()
    reopened = ProjectSession.open(path)
    assert reopened.current == source and reopened.can_redo
    assert reopened.redo() == duplicate
    assert reopened.current.clips[0].source is reopened.current.clips[1].source
    assert 'A001.png' not in (archive_path(path) / 'history.json').read_text()


def test_recovery_retention_keeps_each_session_and_falls_back_after_damage(saved_shoot):
    session, _, path = saved_shoot
    limits = VersionLimits(backups=3)
    saved = store_version(session.current, path, kind='recovery', session=str(uuid4()), limits=limits)
    copies = [store_version(replace(session.current, notes=f'Progress {index}'), path, kind='recovery',
                            session=session.session_id, limits=limits) for index in range(6)]
    assert list_versions(path, recovery=True) == [copies[-1], copies[-2], saved]
    copies[-1].path.write_bytes(copies[-1].path.read_bytes()[:-2])
    available = versions.previous_recoveries(path, str(uuid4()))
    assert available == [copies[-2], saved]
    assert available[0].read().notes == 'Progress 4'
    other = store_version(session.current, path, kind='recovery', session=str(uuid4()), limits=limits)
    assert versions.previous_recoveries(path, str(uuid4())) == [other, copies[-2], saved]
    assert copies[-1].path.exists()  # Damaged content is left intact for inspection.


def test_full_untitled_recovery_never_evicts_the_only_copy_from_another_window():
    limits = VersionLimits(backups=3)
    def save(name, session):
        return store_version(Project(notes=name), None, kind='recovery', session=session, limits=limits)
    first, second, third = [save(name, str(uuid4())) for name in ('One', 'Two', 'Three')]
    with pytest.raises(ValueError, match='last recovery'):
        save('Four', str(uuid4()))
    assert [entry.read().notes for entry in list_versions(None, recovery=True)] == ['Three', 'Two', 'One']
    updated = save('Revised', first.session)
    assert list_versions(None, recovery=True) == [updated, third, second]
    clear_recoveries(None, second.session)
    newest = save('Four', str(uuid4()))
    assert list_versions(None, recovery=True) == [newest, updated, third]


@pytest.mark.parametrize('saved', [False, True])
@pytest.mark.parametrize('kind', ['recovery', 'snapshot'])
@pytest.mark.parametrize('link', ['symlink', 'hardlink'])
def test_untitled_versions_always_protected_at_review_and_replacement(saved_shoot, tmp_path, saved, kind, link):
    from timelapse_maker.rendering import OutputReview, _directory_id, _output_identity, review_outputs
    session, _, document = saved_shoot
    entry = store_version(Project(notes='Only copy'), None, kind=kind, label='Keep',
                          session=str(uuid4()), limits=VersionLimits())
    target = tmp_path / 'delivery'
    target.mkdir()
    path = document if saved else None
    output, = review_outputs(session.current, session.sequences, target, project_path=path).paths
    if link == 'symlink':
        output.symlink_to(entry.path)
    else:
        output.hardlink_to(entry.path)
    with pytest.raises(ValueError, match='project file'):
        review_outputs(session.current, session.sequences, target, project_path=path)
    # Even a complete prior review supplied independently must recheck the protected version.
    approved = OutputReview('', (output,), (_output_identity(output),), target, _directory_id(target), path)
    with pytest.raises(ValueError, match='project file'):
        approved.check(0)
    assert entry.read().notes == 'Only copy' and output.samefile(entry.path)


def test_restore_one_clip_review_notes_and_label_does_not_change_framing_or_cuts(saved_shoot):
    from timelapse_maker.frame_review import ReviewDecision
    session, _, _ = saved_shoot
    initial = session.current
    clip = initial.clips[0]
    review = ReviewDecision(clip.id, 0, ('numbering',), 'keep', 'Beginning of a new take')
    earlier = replace(initial.with_label(clip.reference, 'Dawn', 'green'), review_decisions=(review,))
    current = apply_edit(session, {'clip': 1, 'timing': dict(trim_cuts=[[1, 2]])})
    restored = restore_parameters(current, earlier, clip.id, ['label', 'review'])
    assert restored.review_decisions == (review,)
    assert restored.label_for(clip.reference) == ('Dawn', 'green')
    assert restored.settings_for(clip.reference).trim_cuts == ((1, 2),)


@pytest.mark.parametrize('replace_folder', ['empty', 'redirect'])
def test_open_project_cannot_be_saved_to_a_different_volume_at_the_same_path(tmp_path, replace_folder):
    root = tmp_path / 'mount'
    root.mkdir()
    session = ProjectSession(Project(notes='Last intentional save'))
    session.save(root / 'job.tlmaker')
    moved = root.rename(tmp_path / 'disconnected')
    if replace_folder == 'empty':
        root.mkdir()
    else:
        root.symlink_to(moved, target_is_directory=True)
    session.commit(Project(notes='In memory only'))
    with pytest.raises(ConflictError, match='folder changed'):
        session.save()
    with pytest.raises(ConflictError, match='folder changed'):
        session.save(root / 'job.tlmaker', overwrite=True)
    assert load_project(moved / 'job.tlmaker').notes == 'Last intentional save'
    if replace_folder == 'empty':
        assert not list(root.iterdir())
    session.save(tmp_path / 'safe copy.tlmaker')
    assert load_project(tmp_path / 'safe copy.tlmaker').notes == 'In memory only'
