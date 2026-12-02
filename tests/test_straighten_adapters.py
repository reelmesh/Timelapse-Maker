"""Straighten remains an atomic, scoped CLI/MCP project edit."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker import automation
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import Crop, PanZoom, Timing, load_project
from test_pan_zoom_adapters import MOVE, workspace
from timelapse_maker.project import PROJECT_VERSION


ALIGN = {'straighten_enabled': True, 'straighten_mode': 'rotation',
         'straighten_angle': 3.5, 'straighten_horizon': None,
         'straighten_edge_a': None, 'straighten_edge_b': None,
         'straighten_auto_fill': True, 'straighten_flip_horizontal': True,
         'straighten_flip_vertical': False}


def alignment(settings):
    return json.loads(json.dumps({key: getattr(settings, key) for key in ALIGN}))


def test_cli_straighten_partial_guides_bypass_flips_and_persistence(workspace):
    source, _, path, identifier, edit = workspace
    originals = {p.name: p.read_bytes() for p in source.iterdir()}
    edit({'clip': identifier, 'pan_zoom': MOVE})
    before = load_project(path); ref = before.clips[0].reference
    edit({'clip': identifier, 'straighten': ALIGN})
    corrected = load_project(path)
    assert alignment(corrected.settings_for(ref)) == ALIGN
    assert json.loads(path.read_text())['version'] == PROJECT_VERSION
    assert corrected.clips == before.clips and corrected.selected_sequences == before.selected_sequences
    for model in (Crop, Timing, PanZoom):
        assert model.of(corrected.settings_for(ref)) == model.of(before.settings_for(ref))
    assert not corrected.settings_for(before.clips[1].reference).straighten_enabled
    # A partial perspective construction is persisted without inventing its second edge.
    edit({'clip': identifier, 'straighten': {'straighten_mode': 'perspective',
        'straighten_edge_a': [20.5, 20, 30, 460]}})
    partial = alignment(load_project(path).settings_for(ref))
    assert partial['straighten_edge_a'] == [20.5, 20, 30, 460] and partial['straighten_edge_b'] is None
    edit({'clip': identifier, 'straighten': {'straighten_edge_b': [620, 30, 610, 450],
        'straighten_flip_vertical': True}})
    complete = alignment(load_project(path).settings_for(ref))
    edit({'clip': identifier, 'straighten': {'straighten_enabled': False}})
    assert alignment(load_project(path).settings_for(ref)) == {**complete, 'straighten_enabled': False}
    edit({'clip': identifier, 'straighten': {'straighten_enabled': True}})
    assert alignment(load_project(path).settings_for(ref)) == complete
    assert {p.name: p.read_bytes() for p in source.iterdir()} == originals


def test_cli_horizon_and_angle_edits_share_one_consistent_operation(workspace):
    _, _, path, identifier, edit = workspace
    edit({'clip': identifier, 'straighten': ALIGN})
    guide = [100, 100, 500, 140]
    edit({'clip': identifier, 'straighten': {'straighten_horizon': guide}})
    project = load_project(path); ref = project.clips[0].reference
    settings = project.settings_for(ref)
    assert settings.straighten_horizon == tuple(guide)
    assert settings.straighten_angle == pytest.approx(-math.degrees(math.atan(.1)))
    before = path.read_bytes()
    edit({'clip': identifier, 'straighten': {'straighten_horizon': guide, 'straighten_angle': 0}}, success=False)
    assert path.read_bytes() == before
    edit({'clip': identifier, 'straighten': {'straighten_angle': 2}})
    settings = load_project(path).settings_for(ref)
    assert settings.straighten_angle == 2 and settings.straighten_horizon is None
    assert settings.straighten_flip_horizontal


@pytest.mark.parametrize('bad', [
    {'straighten_enabled': 1}, {'straighten_auto_fill': 0},
    {'straighten_flip_horizontal': 'true'}, {'straighten_flip_vertical': 1},
    {'straighten_mode': 'unknown'}, {'straighten_mode': True},
    {'straighten_angle': True}, {'straighten_angle': '3'}, {'straighten_angle': 45.1},
    {'straighten_angle': float('nan')}, {'straighten_angle': float('inf')},
    {'straighten_horizon': [0, 0, 1]}, {'straighten_horizon': [False, 0, 100, 0]},
    {'straighten_horizon': [0, 0, 0, 0]}, {'straighten_edge_a': [-1, 0, 10, 20]},
    {'straighten_edge_b': [0, 0, float('inf'), 20]}, {'unknown': True},
    {'straighten_mode': 'perspective', 'straighten_edge_a': [0, 0, 640, 480],
     'straighten_edge_b': [640, 0, 0, 480]},
])
def test_cli_invalid_straighten_rejects_whole_patch(workspace, bad):
    _, _, path, identifier, edit = workspace
    edit({'clip': identifier, 'straighten': ALIGN})
    before = path.read_bytes()
    result = edit({'clip': identifier, 'output_folder': '/uncommitted-output',
                   'straighten': bad}, success=False)
    assert 'error' in result and path.read_bytes() == before


def test_service_straighten_revision_history_scope_offline_and_neutral(workspace):
    source, writable, path, identifier, _ = workspace
    saved = path.read_bytes()
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path)); sid = opened['session_id']
        changed = service.project_edit(sid, opened['revision'], {'clip': identifier, 'straighten': ALIGN})
        assert changed['revision'] == opened['revision'] + 1
        with pytest.raises(ConflictError):
            service.project_edit(sid, opened['revision'], {'clip': identifier, 'straighten': {'straighten_angle': 0}})
        with pytest.raises(PermissionError):
            service.project_edit(sid, changed['revision'], {'clip': identifier,
                'straighten': {'straighten_angle': 0}, 'output_folder': str(writable.parent / 'outside')})
        assert service.project_inspect(sid) == changed
        undone = service.project_history(sid, changed['revision'], 'undo')
        assert undone['project'] == opened['project']
        redone = service.project_history(sid, undone['revision'], 'redo')
        assert redone['project'] == changed['project']
        for photo in source.iterdir(): photo.unlink()
        offline = service.project_scan(sid, redone['revision'])
        assert all(not clip['available'] for clip in offline['clips'])
        disabled = service.project_edit(sid, offline['revision'],
            {'clip': identifier, 'straighten': {'straighten_enabled': False}})
        assert disabled['project']['clips'] == opened['project']['clips']
        assert path.read_bytes() == saved and 'straighten' in service.capabilities()
    finally:
        service.close()


@pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires the primary guarded SDK queue')
def test_standalone_straighten_mcp_cli_persistence_and_failure_parity(workspace):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client, StdioServerParameters

    source, writable, path, identifier, _ = workspace
    original = path.read_bytes(); photos = {p.name: p.read_bytes() for p in source.iterdir()}
    repo = Path(__file__).resolve().parents[1]
    environment = {key: value for key, value in os.environ.items() if key.startswith('TIMELAPSE_') or key in {
        'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))
    cache = writable / 'mcp-cache'; target = writable / 'mcp.tlmaker'
    server = StdioServerParameters(command=sys.executable, args=['-m', 'timelapse_maker', 'mcp',
        '--read-root', str(source), '--write-root', str(writable), '--cache-dir', str(cache)], cwd=str(repo), env=environment)
    final_patch = {'straighten_enabled': False, 'straighten_flip_vertical': True}

    async def check():
        with anyio.fail_after(35):
            async with Client(server, mode='auto', read_timeout_seconds=5) as client:
                async def call(tool_name, **arguments):
                    reply = await client.call_tool(tool_name, arguments)
                    assert not reply.is_error, reply.structured_content
                    return reply.structured_content
                listed = await client.list_tools()
                schema = next(t for t in listed.tools if t.name == 'project_edit').input_schema
                assert schema['additionalProperties'] is False
                assert 'straighten' in schema['properties']['patch']['description']
                capabilities = await call('capabilities')
                assert capabilities['project_schema'] == PROJECT_VERSION and 'straighten' in capabilities
                opened = await call('project_open', path=str(path)); sid = opened['session_id']
                args = {'session_id': sid, 'expected_revision': opened['revision']}
                changed = await call('project_edit', **args, patch={'clip': identifier, 'straighten': ALIGN})
                stale = await client.call_tool('project_edit', {**args, 'patch': {'clip': identifier, 'straighten': final_patch}})
                assert stale.is_error
                for invalid in ({'straighten_angle': True}, {'straighten_horizon': [1, 1, 1, 1]}):
                    reply = await client.call_tool('project_edit', {'session_id': sid, 'expected_revision': changed['revision'],
                        'patch': {'clip': identifier, 'straighten': invalid}})
                    assert reply.is_error
                assert await call('project_inspect', session_id=sid) == changed
                undone = await call('project_history', session_id=sid, expected_revision=changed['revision'], action='undo')
                assert undone['project'] == opened['project']
                redone = await call('project_history', session_id=sid, expected_revision=undone['revision'], action='redo')
                assert redone['project'] == changed['project']
                final = await call('project_edit', session_id=sid, expected_revision=redone['revision'],
                                   patch={'clip': identifier, 'straighten': final_patch})
                denied = await client.call_tool('project_save', {'session_id': sid, 'expected_revision': final['revision'],
                                                                 'path': str(source / 'denied.tlmaker')})
                assert denied.is_error and not (source / 'denied.tlmaker').exists()
                await call('project_save', session_id=sid, expected_revision=final['revision'], path=str(target))
                await call('project_close', session_id=sid)
                reopened = await call('project_open', path=str(target))
                assert reopened['project'] == final['project']
                await call('project_close', session_id=reopened['session_id'])
    anyio.run(check)
    cli_path = writable / 'cli.tlmaker'; cli_path.write_bytes(original)
    patch_path = writable / 'straighten.json'
    for patch in (ALIGN, final_patch):
        patch_path.write_text(json.dumps({'clip': identifier, 'straighten': patch}))
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', 'edit', str(cli_path), '--patch', str(patch_path), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
    assert load_project(cli_path) == load_project(target)
    assert path.read_bytes() == original and {p.name: p.read_bytes() for p in source.iterdir()} == photos
    assert not list(cache.iterdir())
