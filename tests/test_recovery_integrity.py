"""Metadata-only regressions for moving, publishing and retiring project versions."""
from dataclasses import replace
import shutil
from types import SimpleNamespace
from uuid import uuid4

import pytest

from timelapse_maker import operations, versions
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import Project, load_project, save_project
from timelapse_maker.versions import VersionLimits, archive_path, list_versions, previous_recoveries, store_version
from test_project_sources import saved_shoot


def test_moved_project_recognizes_its_own_versions_without_trusting_the_old_path(tmp_path):
    root = tmp_path / 'camera'
    root.mkdir()
    document = root / 'mountain.tlmaker'
    original = Project(notes='Original edit')
    session = ProjectSession(original)
    limits = VersionLimits(backups=1)
    session.save(document, limits=limits)
    session.commit(Project(notes='Second pass'))
    session.save(limits=limits)
    draft = Project(notes='Alternative colour')
    store_version(draft, document, kind='snapshot', label='Dawn', base=session.file.fingerprint, limits=limits)
    moved = root.rename(tmp_path / 'studio') / document.name
    root.mkdir()
    ProjectSession(Project(notes='Unrelated shoot')).save(document, limits=limits)

    def scoped(path):
        assert path.is_relative_to(moved.parent), 'The former location is outside the approved folder'
    snapshot, backup = list_versions(moved, check_read=scoped)
    assert snapshot.read(scoped) == draft and backup.read(scoped) == original
    assert all(row.needs_save_as(moved, session.file.fingerprint) for row in (snapshot, backup))

    # A same-name project may inherit an old sidecar without sharing any revisions.
    shutil.copyfile(document, moved)
    assert not list_versions(moved, check_read=scoped)
    archive_path(moved).rename(archive_path(document))
    copies = list_versions(document)
    unrelated = ProjectSession.open(document, limits=limits)
    assert len(copies) == 2 and all(row.needs_save_as(document, unrelated.file.fingerprint) for row in copies)
    unrelated.commit(Project(notes='Unrelated second pass'))
    unrelated.save(limits=limits)
    own, = [item for item in list_versions(document) if item not in copies]
    assert own.read().notes == 'Unrelated shoot'
    for item in copies:
        assert versions._digest(item.path.read_bytes()) == item.identifier
        assert item.needs_save_as(document, unrelated.file.fingerprint)


def test_backup_retention_remains_bounded_without_media_or_saved_history(tmp_path):
    session = ProjectSession()
    limits = VersionLimits(backups=1, history=0)
    document = tmp_path / 'draft.tlmaker'
    session.save(document, limits=limits)
    for edit in ('One', 'Two', 'Three'):
        session.commit(Project(notes=edit))
        session.save(limits=limits)
    backup, = list_versions(document)
    assert backup.kind == 'backup' and backup.read().notes == 'Two'
    assert not (archive_path(document) / 'history.json').exists()


@pytest.mark.parametrize('history', [0, 5])
def test_reused_document_does_not_inherit_the_previous_shoots_retention(tmp_path, history):
    document = tmp_path / 'draft.tlmaker'
    limits = VersionLimits(backups=1, history=history)
    first = ProjectSession(Project(notes='A1'))
    first.save(document, limits=limits)
    first.commit(Project(notes='A2'))
    first.save(limits=limits)
    original, = list_versions(document)
    assert original.successor == first.file.fingerprint
    before = original.path.read_bytes()
    save_project(Project(notes='B1'), document)
    for edit in ('B2', 'B3', 'B4'):
        # Reopen between saves so no in-memory state can supply the chain.
        second = ProjectSession.open(document, limits=limits)
        previous = second.current
        second.commit(Project(notes=edit))
        second.save(limits=limits)
        assert original.path.read_bytes() == before and original.needs_save_as(document, second.file.fingerprint)
        backup, = [entry for entry in list_versions(document) if entry != original]
        assert backup.read() == previous and backup.successor == second.file.fingerprint


def test_broken_revision_chain_cannot_authorize_deleting_an_earlier_copy(tmp_path):
    document = tmp_path / 'job.tlmaker'
    limits = VersionLimits(backups=2, history=0)
    session = ProjectSession(Project(notes='One'))
    session.save(document, limits=limits)
    for edit in ('Two', 'Three'):
        session.commit(Project(notes=edit))
        session.save(limits=limits)
    damaged, earliest = list_versions(document)
    damaged.path.write_bytes(damaged.path.read_bytes()[:-2])
    session.commit(Project(notes='Four'))
    session.save(limits=replace(limits, backups=1))
    assert earliest.read().notes == 'One' and damaged.path.exists()
    assert load_project(document).notes == 'Four'


def test_failed_document_publication_keeps_distinct_backup_and_reuses_retry(tmp_path, monkeypatch):
    document = tmp_path / 'job.tlmaker'
    limits = VersionLimits(backups=1, history=0)
    session = ProjectSession(Project(notes='A'))
    session.save(document, limits=limits)
    session.commit(Project(notes='B'))
    session.save(limits=limits)
    original, = list_versions(document)
    def interrupt(*args, **kwargs):
        raise InterruptedError('Before project publication')
    with monkeypatch.context() as patch:
        patch.setattr(operations, 'save_project', interrupt)
        for edit in ('C', 'C', 'Changed C'):
            session.commit(Project(notes=edit))
            with pytest.raises(InterruptedError, match='publication'):
                session.save(limits=limits)
            assert original.read().notes == 'A' and load_project(document).notes == 'B'
            staged, = [entry for entry in list_versions(document) if entry != original]
            assert staged.read().notes == 'B'
    session.save(limits=limits)
    assert load_project(document).notes == 'Changed C'
    assert list_versions(document) == [staged]


def test_interrupted_cleanup_does_not_orphan_older_backups(tmp_path, monkeypatch):
    document = tmp_path / 'draft.tlmaker'
    session = ProjectSession(Project(notes='Zero'))
    limits = VersionLimits(backups=4, history=0)
    session.save(document, limits=limits)
    for edit in ('One', 'Two', 'Three', 'Four'):
        session.commit(Project(notes=edit))
        session.save(limits=limits)
    limits = replace(limits, backups=1)
    retire = versions._retire
    attempted = []
    def interrupt(entry, *args):
        attempted.append(entry)
        if len(attempted) == 2:
            raise OSError('Interrupted cleanup')
        retire(entry, *args)
    session.commit(Project(notes='Five'))
    with monkeypatch.context() as patch:
        patch.setattr(versions, '_retire', interrupt)
        session.save(limits=limits)
    assert 'Interrupted cleanup' in session.file.warning and load_project(document).notes == 'Five'
    session.commit(Project(notes='Six'))
    session.save(limits=limits)
    prior, = list_versions(document)
    assert prior.read().notes == 'Five'


def test_duplicate_registry_limit_keeps_the_nearest_redo_available(saved_shoot, monkeypatch):
    session, _, document = saved_shoot
    # Cross the registry cap using two synthetic duplicates instead of 10,001.
    monkeypatch.setattr(versions, '_HISTORY_MAX_INSTANCES', 1)
    one = apply_edit(session, {'duplicate_edit': 1})
    apply_edit(session, {'duplicate_edit': 1})
    session.undo()
    session.undo()
    session.save(limits=VersionLimits())
    reopened = ProjectSession.open(document, limits=VersionLimits())
    assert not reopened.file.warning
    assert reopened.redo() == one and not reopened.can_redo


@pytest.mark.parametrize('kind', ['recovery', 'backup'])
def test_damaged_publication_cannot_retire_a_good_copy(tmp_path, monkeypatch, kind):
    document = tmp_path / 'job.tlmaker'
    session = ProjectSession(Project(notes='Saved'))
    limits = VersionLimits(backups=1)
    session.save(document, limits=limits)
    before = document.read_bytes()
    options = dict(kind=kind, limits=limits, session=session.session_id)
    prior = store_version(Project(notes='Only good copy'), document, **options)
    if kind == 'recovery':
        for _ in range(2):
            store_version(Project(), document, **dict(options, session=str(uuid4())))
    publish = versions.atomic_write_bytes

    def corrupt(path, data, **kwargs):
        publish(path, data, **kwargs)
        if path.name.startswith(kind + '-'):
            path.write_bytes(data[:-2])
    monkeypatch.setattr(versions, 'atomic_write_bytes', corrupt)
    session.commit(Project(notes='New edit'))
    with pytest.raises(ValueError, match='verify the new project version'):
        if kind == 'backup':
            session.save(limits=limits)
        else:
            store_version(session.current, document, **options)
    assert prior.read().notes == 'Only good copy'
    assert document.read_bytes() == before
    if kind == 'recovery':
        assert prior in previous_recoveries(document, str(uuid4()))


def test_damaged_backups_never_displace_a_valid_fallback(tmp_path):
    document = tmp_path / 'job.tlmaker'
    options = dict(kind='backup', limits=VersionLimits(backups=2))
    good = store_version(Project(notes='Good'), document, **options)
    damaged = store_version(Project(notes='Bad'), document, **options)
    damaged.path.write_bytes(damaged.path.read_bytes()[:-2])
    latest = store_version(Project(notes='Latest'), document, **options)
    assert latest.read().notes == 'Latest' and good.read().notes == 'Good'
    assert damaged.path.exists()
    with pytest.raises(ValueError, match='damaged'):
        damaged.read()


def test_byte_budget_reserves_other_windows_before_older_copies():
    options = dict(kind='recovery', limits=VersionLimits())
    first = store_version(Project(notes='First window'), None, session=str(uuid4()), **options)
    second = store_version(Project(notes='Second window'), None, session=str(uuid4()), **options)
    # Exercise exact byte boundaries using small copies, without writing a full-size archive.
    replacement = replace(first, size=first.size + 1)
    required = replacement.size + second.size
    with pytest.raises(ValueError, match='last recovery'):
        versions._retirements(replacement, 10, required - 1, None)
    assert versions._retirements(replacement, 10, required, None) == [first]
    assert versions._retirements(replacement, 10, required + first.size, None) == []
    assert first.read().notes == 'First window' and second.read().notes == 'Second window'


def test_reoccupied_archive_cannot_receive_cleanup(tmp_path, monkeypatch):
    document = tmp_path / 'job.tlmaker'
    options = dict(kind='backup', limits=VersionLimits(backups=1))
    first = store_version(Project(notes='Keep this'), document, **options)
    folder = first.path.parent
    detached = tmp_path / 'detached'
    publish = versions.atomic_write_bytes

    def switch_archive(path, data, **kwargs):
        publish(path, data, **kwargs)
        folder.rename(detached)
        shutil.copytree(detached, folder)
    monkeypatch.setattr(versions, 'atomic_write_bytes', switch_archive)
    with pytest.raises(ValueError, match='folder changed'):
        store_version(Project(notes='Second'), document, **options)
    assert first.read().notes == 'Keep this'
    assert (detached / first.path.name).read_bytes() == first.path.read_bytes()


@pytest.mark.parametrize('history', [0, 5])
@pytest.mark.parametrize('replacement', ['unmarked', 'marked', 'changed marker'])
def test_history_rechecks_archive_ownership_before_writing_or_clearing(tmp_path, monkeypatch, history, replacement):
    document = tmp_path / 'draft.tlmaker'
    store_version(Project(), document, kind='snapshot', label='Keep', limits=VersionLimits())
    folder = archive_path(document)
    target = folder / 'history.json'
    foreign = b'This file belongs to another folder.'
    original = versions._owned

    def swap(path, *args, **kwargs):
        identity = original(path, *args, **kwargs)
        if replacement != 'changed marker':
            folder.rename(tmp_path / 'detached')
            folder.mkdir()
            if replacement == 'marked':
                (folder / '.owner').write_bytes(versions._OWNER)
        target.write_bytes(foreign)
        return identity
    def check(path):
        if replacement == 'changed marker' and path == target:
            (folder / '.owner').write_bytes(b'?' * len(versions._OWNER))
    monkeypatch.setattr(versions, '_owned', swap)
    with pytest.raises(ValueError, match='version folder'):
        versions.save_history(document, Project(), 'a' * 64, ((Project(notes='Old'),), ()),
                              VersionLimits(history=history), check)
    assert target.read_bytes() == foreign


@pytest.fixture
def writer(monkeypatch):
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from timelapse_maker import versions_ui
    # Drive scheduling deterministically without presenting a window or waiting on timers.
    monkeypatch.setattr(versions_ui, '_work', lambda task, done, **kw: done(task(), None))
    owner = SimpleNamespace(history=ProjectSession(), saved_project=Project(), _project_file=None)
    manager = versions_ui.ProjectVersions(owner)
    manager.open()
    try:
        yield manager
    finally:
        manager.close()


def test_startup_and_retirement_distinguish_documents_in_one_save_as_session(writer, tmp_path):
    options = dict(kind='recovery', limits=VersionLimits(), session=str(uuid4()))
    first, second = [store_version(Project(notes=name), tmp_path / name, **options)
                     for name in ('first.tlmaker', 'second.tlmaker')]
    writer._previous = previous_recoveries(None, writer.owner.history.session_id)
    assert writer._previous == [second, first]
    writer.owner.history.commit(first.read())
    writer.restored(first)
    writer.owner.saved_project = writer.owner.history.current
    writer.owner._project_file = SimpleNamespace(path=tmp_path / 'restored.tlmaker')
    writer.saved()
    assert writer._previous == previous_recoveries(None, str(uuid4())) == [second]
    assert second.read().notes == 'second.tlmaker'


def test_saving_after_undo_never_discards_another_windows_recovery(writer, tmp_path):
    limits = VersionLimits(history=0)
    session = writer.owner.history
    session.save(tmp_path / 'job.tlmaker', limits=limits)
    writer.owner._project_file = session.file
    writer.open()
    entry = store_version(Project(notes='Only copy'), session.file.path, kind='recovery', session=str(uuid4()),
                          base=session.file.fingerprint, limits=limits)
    writer._previous = [entry]
    session.commit(entry.read())
    writer.restored(entry)
    session.undo()
    session.save(limits=limits)
    writer.owner.saved_project = session.current
    writer.saved()
    assert writer._previous == previous_recoveries(session.file.path, session.session_id) == [entry]
    assert entry.read().notes == 'Only copy'


def test_restore_and_save_as_preserves_the_previously_open_unsaved_work(writer, tmp_path):
    limits = VersionLimits(history=0)
    session = writer.owner.history
    session.commit(Project(notes='Independent edits'))
    writer.autosave(limits)
    prior, = list_versions(None, recovery=True)
    restored = store_version(Project(notes='Recovered'), tmp_path / 'other.tlmaker',
                             kind='recovery', session=str(uuid4()), limits=limits)
    session.commit(restored.read())
    session.save(tmp_path / 'new.tlmaker', limits=limits)
    writer.owner._project_file, writer.owner.saved_project = session.file, session.current
    writer.restored(restored)
    writer.saved()
    assert prior.read().notes == 'Independent edits'
    assert not restored.path.exists() and load_project(session.file.path).notes == 'Recovered'


def test_reopen_during_cleanup_does_not_offer_an_obsolete_copy(writer, monkeypatch):
    from timelapse_maker import versions_ui
    writer.owner.history.commit(Project(notes='Undone'))
    writer.autosave(VersionLimits())
    writer.owner.history.undo()
    work = []
    monkeypatch.setattr(versions_ui, '_work', lambda task, done, **kw: work.append((task, done)))
    writer.owner.history = ProjectSession()
    writer.open()
    (clear, done), (discover, found) = work
    copies = discover()
    assert len(copies) == 1
    found(copies, None)
    assert not writer._previous and writer.prompt is None
    done(clear(), None)
    assert not copies[0].path.exists()


@pytest.mark.parametrize('editor', ['crop', 'pan_zoom_editor', 'lens_editor', 'warp_editor'])
def test_pending_framing_entries_cannot_be_omitted_from_a_snapshot(writer, editor):
    messages = []
    writer.owner._toast = messages.append
    if editor == 'crop':
        writer.owner._pending_crop_axis = lambda: 'width'
    else:
        setattr(writer.owner, editor, SimpleNamespace(pending=True))
    assert writer.present() is None
    assert writer.dialog is None and messages


@pytest.mark.parametrize('action', ['autosave', 'open', 'close'])
def test_undo_to_saved_revision_retires_stale_autosave(writer, action):
    writer.owner.history.commit(Project(notes='Temporary edit'))
    writer.autosave(VersionLimits())
    entry, = list_versions(None, recovery=True)
    assert entry.read().notes == 'Temporary edit'
    writer.owner.history.undo()
    if action == 'open':
        writer.owner.saved_project = Project(notes='Different document')
        writer.owner.history = ProjectSession(writer.owner.saved_project)
    getattr(writer, action)()
    assert not entry.path.exists()


def test_dirty_close_preserves_recovery(writer):
    writer.owner.history.commit(Project(notes='Unfinished'))
    writer.autosave(VersionLimits())
    writer.close()
    entry, = previous_recoveries(None, str(uuid4()))
    assert entry.read().notes == 'Unfinished'


def test_discard_covers_a_late_writer_without_deleting_its_next_edit(writer, monkeypatch):
    from timelapse_maker import versions_ui
    work = []
    monkeypatch.setattr(versions_ui, '_work', lambda task, done, **kw: work.append((task, done)))
    writer.owner.history.commit(Project(notes='About to discard'))
    writer.autosave(VersionLimits())
    publish, complete = work.pop()
    entry = publish()
    # Simulate the writer publishing just after the click, before the queued cleanup runs.
    monkeypatch.setattr(versions_ui, 'time', SimpleNamespace(time_ns=lambda: entry.created - 1))
    writer.discard()
    complete(entry, None)
    newer = store_version(Project(notes='Next edit'), None, kind='recovery', session=entry.session,
                          limits=VersionLimits())
    clear, done = work.pop()
    done(clear(), None)
    assert list_versions(None, recovery=True) == [newer]
