"""Public version commands and opt-in running GUI transfer preflight."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import queue
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.access import FileScope
from timelapse_maker.automation import AutomationService
from timelapse_maker.cli import main
from timelapse_maker.gui_bridge import GuiServer, gui_request
from timelapse_maker.gui_control import GuiControl
from timelapse_maker.operations import ProjectSession, apply_edit, ConflictError
from timelapse_maker.project import Project, load_project
from test_gui_bridge import private
from test_project_sources import saved_shoot


def test_cli_named_snapshot_and_undo_redo(saved_shoot, tmp_path, capsys):
    session, _, path = saved_shoot
    identifier = session.current.clips[0].id
    def invoke(action, *args):
        assert main(['--json', action, str(path), *args]) == 0
        return json.loads(capsys.readouterr().out)
    version = invoke('snapshot', '--name', 'Before the edit')['snapshot']['id']
    patch = tmp_path / 'edit.json'
    patch.write_text(json.dumps({'clip': identifier, 'markers': {'set': [2]}, 'notes': 'First sunrise'}))
    invoke('edit', '--patch', str(patch))
    assert invoke('versions')['undo'] == 1
    assert invoke('compare-version', '--id', version, '--clip', identifier)['comparison']['parameters'] == ['markers']
    invoke('restore-version', '--id', version, '--clip', identifier, '--parameter', 'markers')
    assert load_project(path).markers == session.current.markers
    assert load_project(path).notes == 'First sunrise'
    invoke('undo')
    assert load_project(path).markers != session.current.markers
    invoke('redo')
    assert load_project(path).markers == session.current.markers
    copy = tmp_path / 'copy.tlmaker'
    invoke('restore-version', '--id', version, '--save-as', str(copy))
    assert load_project(path).notes == 'First sunrise' and load_project(copy).notes == ''


def test_scoped_version_restore_is_one_unsaved_edit_and_requires_fresh_revision(saved_shoot, tmp_path):
    session, _, path = saved_shoot
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        state = server.project_open(path)
        def args(state):
            return dict(session_id=state['session_id'], expected_revision=state['revision'])
        before = args(state)
        item = server.call('project_version', dict(before, action='snapshot', name='Sky'))['snapshot']
        edit = server.project_edit(**before, patch={'notes': 'Dawn'})
        with pytest.raises(ConflictError):
            server.project_version(**before, action='restore', version_id=item['id'])
        current = args(edit)
        assert server.project_version(**current, action='list')['versions'] == [item]
        result = server.project_version(**current, action='restore', version_id=item['id'])
        assert result['revision'] == edit['revision'] + 1
        assert load_project(path) == session.current
        reverted = server.project_history(state['session_id'], result['revision'], 'undo')
        assert reverted['project']['notes'] == 'Dawn'
    finally:
        server.close()


def test_restore_conflicting_snapshot_as_new_file_and_preserve_undo(saved_shoot, tmp_path):
    other, _, path = saved_shoot
    before = other.current
    copy = tmp_path / 'recovered.tlmaker'
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = server.project_open(path)
        key = opened['session_id']
        version = server.project_version(key, opened['revision'], 'snapshot', name='Sky')['snapshot']
        changed = server.project_edit(key, opened['revision'], {'notes': 'Unsaved change'})
        args = dict(session_id=key, expected_revision=changed['revision'], version_id=version['id'])
        other.commit(replace(other.current, notes='Another writer'))
        other.save()
        newer = path.read_bytes()
        assert server.project_version(**args, action='compare')['save_as_required']
        with pytest.raises(ConflictError):
            server.project_version(**args, action='restore')
        assert server.project_inspect(key) == changed
        result = server.call('project_version', dict(args, action='restore', save_as=str(copy)))
        assert result['path'] == str(copy) and result['revision'] == changed['revision'] + 1
        assert path.read_bytes() == newer and load_project(copy) == before
        assert server.project_inspect(key)['path'] == str(copy)
        with pytest.raises(ConflictError):
            server.project_save(key, changed['revision'])
        restored = server.project_history(key, result['revision'], 'undo')
        assert restored['project']['notes'] == 'Unsaved change'
        server.project_save(key, restored['revision'])
        assert path.read_bytes() == newer and load_project(copy).notes == 'Unsaved change'
    finally:
        server.close()


def test_restore_rejects_aliases_changed_folder_and_failed_publication_without_rebinding(
        saved_shoot, tmp_path, monkeypatch):
    from timelapse_maker import operations
    _, _, path = saved_shoot
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = server.project_open(path)
        key = opened['session_id']
        version = server.project_version(key, opened['revision'], 'snapshot', name='Sky')['snapshot']
        changed = server.project_edit(key, opened['revision'], {'notes': 'Keep this change'})
        args = dict(session_id=key, expected_revision=changed['revision'], version_id=version['id'])
        source = path.read_bytes()
        folder = tmp_path / 'copies'
        folder.mkdir()
        target = folder / 'copy.tlmaker'
        alias = tmp_path / 'alias.tlmaker'
        alias.symlink_to(target)
        hardlink = tmp_path / 'hardlink.tlmaker'
        hardlink.hardlink_to(path)
        with pytest.raises(ValueError, match='Unexpected'):
            server.project_version(**args, action='compare', save_as=target)
        for invalid in (path, hardlink, alias, 'relative.tlmaker', tmp_path / 'file.png'):
            with pytest.raises(ValueError):
                server.project_version(**args, action='restore', save_as=invalid)
        with pytest.raises(PermissionError):
            server.project_version(**args, action='restore', save_as=tmp_path.parent / 'outside.tlmaker')
        def fail(*_, **kwargs):
            raise OSError('Disk full')
        with monkeypatch.context() as patch:
            patch.setattr(operations, 'save_project', fail)
            with pytest.raises(OSError, match='Disk full'):
                server.project_version(**args, action='restore', save_as=target)
        previous = operations.scan_project
        def redirect(*scan_args, **kwargs):
            folder.rename(tmp_path / 'moved')
            folder.mkdir()
            return previous(*scan_args, **kwargs)
        monkeypatch.setattr(operations, 'scan_project', redirect)
        with pytest.raises(ConflictError, match='folder changed'):
            server.project_version(**args, action='restore', save_as=target)
        assert path.read_bytes() == source and not target.exists()
        assert server.project_inspect(key) == changed
    finally:
        server.close()


def test_snapshot_cannot_write_after_a_project_folder_is_replaced(saved_shoot, tmp_path):
    from timelapse_maker.versions import archive_path

    session, _, _ = saved_shoot
    folder = tmp_path / 'mounted-volume'
    folder.mkdir()
    path = folder / 'session.tlmaker'
    session.save(path)
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = server.project_open(path)
        folder.rename(tmp_path / 'offline-volume')
        folder.mkdir()
        with pytest.raises(ConflictError, match='folder changed'):
            server.project_version(opened['session_id'], opened['revision'], 'snapshot', name='Sky')
        assert not archive_path(path).exists()
    finally:
        server.close()


@pytest.mark.parametrize('action', ['save', 'restore'])
def test_restore_identical_contents_invalidates_pre_copy_revision(saved_shoot, tmp_path, action):
    _, _, path = saved_shoot
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = server.project_open(path)
        key = opened['session_id']
        version = server.project_version(key, opened['revision'], 'snapshot', name='Sky')['snapshot']
        copy = tmp_path / 'new.tlmaker'
        if action == 'save':
            result = server.project_save(key, opened['revision'], path=copy)
        else:
            result = server.project_version(key, opened['revision'], 'restore', version_id=version['id'],
                                            save_as=copy)
        assert result['revision'] == opened['revision'] + 1
        with pytest.raises(ConflictError):
            server.project_save(key, opened['revision'])
        with pytest.raises(ConflictError):
            server.project_version(key, opened['revision'], 'snapshot', name='Sky again')
        assert server.project_save(key, result['revision'])['revision'] == result['revision']
    finally:
        server.close()


@pytest.mark.parametrize('transfer', ['framing_transfer', 'tool_transfer'])
@pytest.mark.parametrize('stale', [None, 'edit', 'rescan'])
def test_gui_transfer_probes_off_main_thread_and_rechecks_before_commit(private, monkeypatch, transfer, stale):
    callbacks, probes = queue.Queue(), []
    scope = FileScope([], [private])
    session = ProjectSession()
    window = SimpleNamespace(history=session, sequences=[SimpleNamespace(directory=private, frames=())],
                             project_path=None, _apply_project=Mock(),
                             _project_from_ui=lambda: session.current)
    control = GuiControl(window)
    control._busy = lambda: False
    control._gui_ranges = lambda candidate: None
    control.inspect = lambda: {'revision': window.history.revision}
    def project(candidate, _patch):
        probes.append(threading.current_thread())
        candidate.commit(replace(candidate.current, notes='Projected on worker'))
    monkeypatch.setattr('timelapse_maker.gui_control.apply_edit', project)
    server = GuiServer(private / 'bridge', control, callbacks.put, scope=scope).start()
    try:
        args = {'session_id': session.session_id, 'expected_revision': 0, 'patch': {transfer: {}}}
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(gui_request, server.path, 'edit', args, scope)
            assert callbacks.get(timeout=2)() is False
            callback = callbacks.get(timeout=2)
            assert probes and probes[0] is not threading.current_thread()
            assert session.current.notes == ''
            if stale == 'edit':
                session.commit(Project(notes='User edit'))
            elif stale == 'rescan':
                # The scanner can return equal paths and counts after a source file changes.
                window.sequences = [SimpleNamespace(directory=private, frames=())]
            assert callback() is False
            if stale:
                with pytest.raises(ConflictError):
                    future.result(timeout=2)
                assert session.current.notes == ('User edit' if stale == 'edit' else '')
                window._apply_project.assert_not_called()
            else:
                assert future.result(timeout=2) == {'revision': 1}
                assert session.current.notes == 'Projected on worker'
                window._apply_project.assert_called_once_with(session.current)
    finally:
        server.close()
