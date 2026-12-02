"""Timeline navigation shares the GUI clock without changing saved edits."""
import json
from dataclasses import replace

import pytest

from timelapse_maker import automation, cli
from timelapse_maker.operations import ConflictError, ProjectSession, project_timeline, timeline_inspect
from timelapse_maker.project import load_project
from test_pan_zoom_adapters import workspace


def test_cli_service_mode_boundaries_hold_reorder_and_history(workspace, capsys):
    source, writable, path, identifier, edit = workspace
    edit({'combine_sequences': True})
    saved = path.read_bytes()
    assert cli.main(['timeline-inspect', str(path), '--json']) == 0
    expected = json.loads(capsys.readouterr().out)
    assert expected['mode'] == 'combined' and len(expected['spans']) == 2
    assert expected['spans'][1]['clip_id'] == identifier
    boundary = expected['spans'][1]['start_frame']
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
        inspected = service.call('timeline_inspect', args)
        assert {k: v for k, v in inspected.items() if k != 'revision'} == expected
        for tick, local, hold in ((boundary, 0, False), (expected['output_frames'] - 1, expected['output_frames'] - boundary - 1, True)):
            point = service.call('timeline_inspect', {**args, 'output_frame': tick})['position']
            assert point == {'output_frame': tick, 'clip_id': identifier, 'local_frame': local,
                             'source_index': 1 if tick == boundary else 2, 'hold': hold}
        changed = service.call('project_edit', {**args, 'patch': {'combine_sequences': False}})
        with pytest.raises(ConflictError):
            service.call('timeline_inspect', args)
        args['expected_revision'] = changed['revision']
        single = service.call('timeline_inspect', args)
        assert single['mode'] == 'single' and single['spans'] == expected['spans']
        restored = service.project_history(**args, action='undo')
        args['expected_revision'] = restored['revision']
        assert service.call('timeline_inspect', args)['spans'] == expected['spans']
        assert path.read_bytes() == saved
    finally:
        service.close()


def test_single_mode_active_excluded_falls_back_without_changing_project(workspace):
    _, _, path, identifier, _ = workspace
    session = ProjectSession.open(path)
    from timelapse_maker.operations import scan_project
    session.set_catalog(scan_project(session.current))
    other = next(c for c in session.current.clips if c.id != identifier)
    project = replace(session.current, selected_sequences=(other.reference,))
    result = project_timeline(project, session.sequences)
    assert [s.clip_id for s in result.spans] == [other.id]
    assert project.active_sequence != other.reference
    with pytest.raises(ValueError):
        project_timeline(project, session.sequences, clip_id=identifier)


@pytest.mark.parametrize('tick', [-1, True, 1.5, 10**12])
def test_invalid_timeline_ticks_do_not_start_preview(workspace, tick, monkeypatch):
    source, writable, path, _, _ = workspace
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
        monkeypatch.setattr(service.jobs, 'start_preview', lambda *a, **k: pytest.fail('Invalid tick started media work'))
        with pytest.raises(ValueError):
            service.frame_preview(**args, timeline=True, output_frame=tick)
        assert service.project_inspect(opened['session_id'])['revision'] == opened['revision']
    finally:
        service.close()


@pytest.mark.parametrize('target', [{}, {'timeline': True, 'clip_id': 'both'}, {'timeline': 1}])
def test_preview_requires_exactly_one_target(workspace, target):
    source, writable, path, _, _ = workspace
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        with pytest.raises(ValueError, match='exactly one'):
            service.frame_preview(opened['session_id'], opened['revision'], **target)
    finally:
        service.close()


def test_timeline_preview_uses_local_tick_and_keeps_global_metadata(workspace, capsys, monkeypatch):
    source, writable, path, identifier, edit = workspace
    edit({'combine_sequences': True})
    before = path.read_bytes()
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
        clock = service.timeline_inspect(**args)
        tick = clock['output_frames'] - 1
        expected = service.timeline_inspect(**args, output_frame=tick)['position']
        position = {**expected, 'output_frames': clock['output_frames']}
        calls = []
        def start(project, sequence, **kwargs):
            calls.append((sequence, kwargs))
            return {'id': 'preview'}
        monkeypatch.setattr(service.jobs, 'start_preview', start)
        assert service.frame_preview(**args, timeline=True, output_frame=tick) == {'id': 'preview'}
        assert calls[0][1] == {'output_frame': expected['local_frame'], 'view': 'output', 'timeline_position': position}
        def preview(project, sequence, cache, runner, **kwargs):
            assert sequence == calls[0][0] and kwargs['output_frame'] == expected['local_frame']
            return {'output_frame': kwargs['output_frame']}, b'fixture'
        monkeypatch.setattr(cli, 'frame_preview', preview)
        destination = writable / 'preview.png'
        assert cli.main(['frame-preview', str(path), '--timeline', '--output-frame', str(tick),
                         '--output', str(destination), '--json']) == 0
        result = json.loads(capsys.readouterr().out)
        assert result['timeline_position'] == position
        assert result['output_frame'] == expected['local_frame']
        assert destination.read_bytes() == b'fixture' and path.read_bytes() == before
    finally:
        service.close()


def test_timeline_mcp_schema_is_strict_and_backward_compatible():
    pytest.importorskip('mcp.server.lowlevel')
    from timelapse_maker.mcp_server import argument_models
    models = argument_models()[0]
    base = {'session_id': 'session', 'expected_revision': 0}
    assert models['frame_preview'](**base, clip_id='clip').timeline is False
    assert models['frame_preview'](**base, timeline=True).clip_id is None
    assert models['timeline_inspect'](**base).output_frame is None
    for bad in ({'output_frame': True}, {'output_frame': -1}, {'output_frame': '1'}, {'unknown': 1}):
        with pytest.raises(ValueError):
            models['timeline_inspect'](**base, **bad)


def test_preview_job_retains_timeline_snapshot_in_polled_result(tmp_path, monkeypatch):
    from timelapse_maker import jobs
    from timelapse_maker.project import Project
    from test_jobs import finish
    monkeypatch.setattr(jobs, 'frame_preview', lambda *args, **kwargs: ({'output_frame': 2}, b'png'))
    manager = jobs.JobManager(tmp_path / 'jobs')
    position = {'output_frame': 12, 'clip_id': 'clip', 'local_frame': 2}
    try:
        job = manager.start_preview(Project(), None, output_frame=2, timeline_position=position)
        position['output_frame'] = 999
        result = finish(manager, job)['result']
        assert result['output_frame'] == 2
        assert result['timeline_position'] == {'output_frame': 12, 'clip_id': 'clip', 'local_frame': 2}
    finally:
        manager.close()
