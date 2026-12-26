"""Reviewed delivery through the public command line and automation operations."""
from dataclasses import replace
import json

import pytest

from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.operations import apply_edit
from test_jobs import finish
from test_persistent_queue import delivery, fake_renderer, saved_shoot


def test_cli_requires_review_for_add_and_copy_then_runs_only_explicitly(delivery, monkeypatch, capsys):
    session, store = delivery
    path = str(session.file.path)
    calls = fake_renderer(monkeypatch)
    def command(action, *args, exit_code=0):
        result = cli.main(['queue-' + action, *args, '--json', '--queue-dir', str(store.root)])
        output = capsys.readouterr()
        assert result == exit_code, output
        return json.loads(output.out)
    options = (path, '--output', session.current.output_folder, '--full-verification')
    batch = command('review', *options)
    assert batch['jobs'][0]['full_verification'] and not command('list')['jobs']
    assert command('add', *options[:-1], '--token', batch['token'], exit_code=1)['error']
    state = command('add', *options, '--token', batch['token'])
    key = state['jobs'][0]['id']
    assert command('pause', key)['jobs'][0]['state'] == 'paused'
    assert command('resume', key)['jobs'][0]['state'] == 'queued'
    duplicate = (key, '--destination', str(store.root.parent / 'copy'))
    review = command('duplicate', *duplicate)
    copy = command('duplicate', *duplicate, '--token', review['token'])['jobs'][1]['id']
    assert command('move', copy, '--index', '0')['jobs'][0]['id'] == copy
    assert command('cancel', copy)['jobs'][0]['state'] == 'cancelled'
    assert len(command('remove', copy)['jobs']) == 1
    assert not calls
    assert command('run', '--id', key)['success']
    assert command('list')['jobs'][0]['state'] == 'completed'
    assert len(calls) == 1 and calls[0][-1]['full_verification']


def test_desktop_cli_and_scoped_automation_share_the_same_queue_and_revisions(delivery, monkeypatch, capsys):
    from timelapse_maker.operations import ConflictError
    from timelapse_maker.persistent_queue import QueueStore
    session, isolated = delivery
    root = isolated.root.parent
    monkeypatch.setenv('XDG_STATE_HOME', str(root / 'state'))
    desktop = QueueStore()
    args = [str(session.file.path), '--output', session.current.output_folder, '--json']
    assert cli.main(['queue-review', *args]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert cli.main(['queue-add', *args, '--token', plan['token']]) == 0
    queued = json.loads(capsys.readouterr().out)
    assert queued == desktop.inspect()
    delivery_id = queued['jobs'][0]['id']
    server = AutomationService([], [root], root / 'cache')
    calls = fake_renderer(monkeypatch)
    try:
        directory = str(desktop.root)
        assert server.queue_list(directory) == queued
        paused = server.queue_change(directory, delivery_id, 'pause', expected_revision=queued['revision'])
        assert desktop.inspect() == paused and not calls
        with pytest.raises((ValueError, ConflictError), match='queue changed'):
            desktop.change('remove', delivery_id, expected_revision=queued['revision'])
        ready = desktop.change('resume', delivery_id, expected_revision=paused['revision'])
        assert server.queue_list(directory) == ready
        job = server.queue_run(directory, delivery_id, expected_revision=ready['revision'])
        assert finish(server.jobs, job)['state'] == 'succeeded'
        assert cli.main(['queue-list', '--json']) == 0
        completed = json.loads(capsys.readouterr().out)
        assert completed == desktop.inspect() == server.queue_list(directory)
        assert len(calls) == 1 and completed['jobs'][0]['state'] == 'completed'
    finally:
        server.close()


def test_mcp_frozen_review_binds_scope_policy_revision_and_terminal_status(delivery, monkeypatch):
    session, store = delivery
    root = store.root.parent
    service = AutomationService([], [root], root / 'cache')
    calls = fake_renderer(monkeypatch, hook=lambda _index, runner: runner.cancel())
    try:
        state = service.project_open(session.file.path)
        folder = dict(directory=str(store.root))
        args = dict(**folder, session_id=state['session_id'], expected_revision=state['revision'],
                    output_folder=session.current.output_folder)
        with pytest.raises(PermissionError):
            service.queue_list(root.parent / 'outside')
        with pytest.raises(PermissionError):
            service.queue_add(**dict(args, output_folder=str(root.parent / 'outside')))
        review = service.call('queue_add', args)
        with pytest.raises(ValueError, match='changed'):
            service.queue_add(**args, full_verification=True, token=review['token'])
        queued = service.queue_add(**args, token=review['token'])
        row, = queued['jobs']
        key = row['id']
        with pytest.raises(ValueError, match='changed'):
            service.queue_change(**folder, identifier=key, action='pause', expected_revision=0)
        duplicate = service.queue_duplicate(**folder, identifier=key, destination=root / 'copy')
        assert duplicate['token'] != review['token']
        assert not calls
        job = service.queue_run(**folder, expected_revision=queued['revision'])
        finished = finish(service.jobs, job)
        assert finished['state'] == 'succeeded' and finished['result']['completed'] == row['paths']
        assert service.call('queue_list', folder)['jobs'][0]['state'] == 'completed'
    finally:
        service.close()


def test_photos_are_not_movie_targets_and_inspect_reports_each_variant(saved_shoot, tmp_path, capsys):
    session, _, path = saved_shoot
    session.commit(replace(session.current, output_folder=str(tmp_path / 'master')))
    apply_edit(session, {'variant': dict(action='duplicate', name='Stills')})
    apply_edit(session, {'variant': dict(action='configure', kind='photos', mode='retained')})
    session.save()
    assert cli.main(['render', str(path), '--json']) == 1
    assert 'export-photos' in json.loads(capsys.readouterr().out)['error']['message']
    assert cli.main(['inspect', str(path)]) == 0
    assert 'Active · Stills · photos' in capsys.readouterr().out
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        state = server.project_open(path)
        assert state['active_variant'] == state['variants'][1]['id']
        assert state['variants'][0]['output_folder'] == str(tmp_path / 'master')
        with pytest.raises(ValueError, match='photo_export'):
            server.render_start(state['session_id'], state['revision'])
        server.jobs.check_available()
    finally:
        server.close()


def test_inactive_variant_folder_is_scoped_on_load_and_edit(saved_shoot, tmp_path):
    session, _, path = saved_shoot
    session.commit(replace(session.current, output_folder=str(tmp_path.parent / 'outside')))
    apply_edit(session, {'variant': dict(action='duplicate', name='Local')})
    session.commit(replace(session.current, output_folder=str(tmp_path / 'allowed')))
    session.save()
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        with pytest.raises(PermissionError):
            server.project_open(path)
        state = server.project_create(output_folder=str(tmp_path / 'active'))
        target = tmp_path / 'active'
        target.mkdir()
        (target / 'Outside').symlink_to(tmp_path.parent)
        with pytest.raises(PermissionError):
            server.project_edit(state['session_id'], state['revision'], {'variant': dict(action='duplicate', name='Outside')})
        current = server.project_inspect(state['session_id'])
        assert current['revision'] == state['revision'] and len(current['variants']) == 1
    finally:
        server.close()
