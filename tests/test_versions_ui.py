"""Actual history and recovery dialogs with metadata-only projects."""
from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from timelapse_maker.app import Gdk
from timelapse_maker.operations import ProjectFile, ProjectSession, apply_edit
from timelapse_maker.project import Crop, Project
from timelapse_maker.variants import edit_variant, select
from timelapse_maker.versions import VersionLimits, clear_recoveries, list_versions, store_version
from timelapse_maker.versions_ui import ProjectVersions
from test_project_sources import saved_shoot
from test_relink_ui import window_for_test, settle

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    window = window_for_test()
    window.history = ProjectSession()
    window._project_file = None
    window.saved_project = window.history.current
    window._toast, window._restore_project_version = Mock(), Mock()
    window.versions = ProjectVersions(window)
    try:
        yield window
    finally:
        window.versions.close()
        window.destroy()
        settle()


def test_untitled_recovery_stays_separate_until_intentional_save(owner, tmp_path):
    owner.versions.open()
    owner.history.commit(Project(notes='An unfinished sunrise'))
    owner.versions.autosave()
    settle()
    row, = list_versions(None, recovery=True)
    assert row.read() == owner.history.current
    assert owner._project_file is None and owner.saved_project == Project()
    owner.history.save(tmp_path / 'first.tlmaker')
    owner._project_file = owner.history.file
    owner.saved_project = owner.history.current
    owner.versions.saved()
    settle()
    assert not list_versions(None, recovery=True)


def test_open_offers_recovery_and_conflicts_require_a_new_file(owner, tmp_path):
    previous = Project(notes='Interrupted session')
    project_path = tmp_path / 'job.tlmaker'
    owner.history.save(project_path)
    owner._project_file = owner.history.file
    item = store_version(previous, project_path, kind='recovery', base='0' * 64, session=str(uuid4()),
                         limits=VersionLimits())
    owner.versions.open()
    settle()
    assert owner.versions.prompt.get_default_response() == 'later'
    owner.versions.prompt.emit('response', 'review')
    settle()
    dialog = owner.versions.dialog
    assert item in dialog.items
    dialog.selection.set_selected(dialog.items.index(item))
    settle()
    assert 'Save As' in dialog.restore.get_label()
    owner._restore_project_version.assert_not_called()
    dialog.restore.emit('clicked')
    settle()
    owner._restore_project_version.assert_called_once_with(previous, save_as=True, recovery=item)
    assert item.read() == previous


def test_review_does_not_offer_a_copy_retired_since_the_prompt(owner, tmp_path):
    item = store_version(Project(notes='Another window'), tmp_path / 'job.tlmaker', kind='recovery',
                         session=str(uuid4()), limits=VersionLimits())
    owner.versions.open()
    settle()
    assert owner.versions._previous == [item]
    clear_recoveries(item.document, item.session)
    owner.versions.prompt.emit('response', 'review')
    settle()
    assert item not in owner.versions.dialog.items


def test_named_snapshot_appears_beside_history_and_restores_only_selected_group(owner, saved_shoot):
    session, _, _ = saved_shoot
    owner.history = session
    owner._project_file = session.file
    owner.saved_project = session.current
    owner.versions.open()
    settle()
    dialog = owner.versions.present()
    settle()
    dialog.name.set_text('First pass')
    dialog.snapshot.emit('clicked')
    settle()
    assert dialog.items and dialog.items[0].label == 'First pass'
    dialog.force_close()
    settle()
    edited = apply_edit(session, {'clip': 1, 'markers': {'set': [2]}, 'timing': {'hold_seconds': 1}})
    dialog = owner.versions.present()
    settle()
    assert len(dialog.items) >= 2
    dialog.selection.set_selected(0)
    settle()
    assert not dialog.selective.get_sensitive()
    dialog.checks['markers'].set_active(True)
    assert dialog.selective.get_sensitive()
    dialog.selective.emit('clicked')
    settle()
    owner._restore_project_version.assert_called_once_with(
        replace(edited, markers=owner.saved_project.markers), save_as=False, recovery=None)


@pytest.mark.parametrize('which', ['renamed', 'replacement', 'linked'])
def test_version_dialog_identifies_framing_target_and_protects_shared_settings(owner, saved_shoot, which):
    session, _, path = saved_shoot
    owner.history, owner._project_file, owner.saved_project = session, session.file, session.current
    ref = session.current.active_sequence
    master = replace(session.current, crops=((ref, Crop(True, 0, 0, 480, 320)),))
    if which == 'linked':
        output = edit_variant(master, dict(action='proxy', name='Review'))
        changed = replace(select(output, 'master'), crops=())
        current = select(changed, output.active_variant)
    else:
        output = edit_variant(master, dict(action='duplicate', name='Portrait'))
        output = replace(output, crops=((ref, Crop(True, 0, 0, 160, 320)),))
        if which == 'renamed':
            current = replace(edit_variant(output, dict(action='rename', name='Stories')), crops=())
        else:
            current = edit_variant(edit_variant(output, dict(action='remove')), dict(action='duplicate', name='Portrait'))
    snapshot = store_version(select(output, 'master'), path, kind='snapshot', label='Two outputs',
                             limits=VersionLimits())
    edited = current.with_markers(ref, (0,))
    session.commit(edited)
    owner.versions.open()
    settle()
    dialog = owner.versions.present()
    settle()
    dialog.selection.set_selected(dialog.items.index(snapshot))
    settle()
    assert 'markers' in dialog.checks
    hint = dialog.groups.get_first_child().get_next_sibling().get_label()
    assert 'across all outputs' in hint
    if which == 'renamed':
        assert '“Stories”' in hint and 'saved as “Portrait”' in hint
        dialog.checks['crop'].set_active(True)
        dialog.selective.emit('clicked')
        settle()
        owner._restore_project_version.assert_called_once_with(
            replace(edited, crops=output.crops), save_as=False, recovery=None)
    else:
        assert 'crop' not in dialog.checks
        assert ('Select “Master”' if which == 'linked' else 'no matching output') in hint


def test_recovery_remains_available_during_background_delivery(owner):
    owner.versions.open()
    owner._rendering = True
    owner.history.commit(Project(notes='An edit while a frozen delivery runs'))
    owner.versions.autosave()
    settle()
    row, = list_versions(None, recovery=True)
    assert row.read() == owner.history.current


def test_version_dialog_rejects_rebinding_without_an_edit(owner, tmp_path):
    first = tmp_path / 'first.tlmaker'
    owner.history.save(first)
    owner._project_file = owner.history.file
    owner.versions.open()
    settle()
    dialog = owner.versions.present()
    settle()
    # GTK can replace its file binding independently of the undo session.
    binding = ProjectFile(tmp_path / 'second.tlmaker')
    binding.save(owner.history.current)
    owner._project_file = binding
    assert owner.history.revision == dialog.revision
    dialog.name.set_text('Should not be archived')
    dialog.snapshot.emit('clicked')
    settle()
    assert 'Reopen history' in dialog.info.get_label()
    assert not list_versions(first) and not list_versions(owner._project_file.path)


def test_saving_a_recovery_does_not_discard_newer_edits_in_the_originating_window(owner, tmp_path):
    owner.versions.open()
    settle()
    identity = str(uuid4())
    options = dict(kind='recovery', session=identity, limits=VersionLimits())
    earlier = store_version(Project(notes='Recovered'), None, **options)
    owner.history.commit(earlier.read())
    owner.versions.restored(earlier)
    latest = store_version(Project(notes='Another window continued editing'), None, **options)
    owner.history.save(tmp_path / 'restored.tlmaker')
    owner._project_file = owner.history.file
    owner.saved_project = owner.history.current
    owner.versions.saved()
    settle()
    assert list_versions(None, recovery=True) == [latest]
    assert latest.read().notes == 'Another window continued editing'
