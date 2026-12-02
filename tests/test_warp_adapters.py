"""Warp uses existing atomic CLI/MCP edits and source-aware rendering validation."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker import automation
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import Crop, PanZoom, Straighten, Timing, load_project
from test_pan_zoom_adapters import MOVE, workspace
from test_straighten_adapters import ALIGN
from timelapse_maker.project import PROJECT_VERSION


MESH = {'warp_enabled': True, 'warp_columns': 4, 'warp_rows': 4,
        'warp_influence': .3, 'warp_diffusion': .65,
        'warp_points': [[.5, .5, .01, -.015], [.3, .4, -.005, .005]]}


def mesh(settings):
    return json.loads(json.dumps({key: getattr(settings, key) for key in MESH}))


def test_cli_warp_grid_changes_hidden_anchors_bypass_reset_and_persistence(workspace):
    source, _, path, identifier, edit = workspace
    originals = {p.name: p.read_bytes() for p in source.iterdir()}
    edit({'clip': identifier, 'pan_zoom': MOVE, 'straighten': ALIGN})
    before = load_project(path); ref = before.clips[0].reference
    edit({'clip': identifier, 'warp': MESH})
    edited = load_project(path)
    assert mesh(edited.settings_for(ref)) == MESH
    assert json.loads(path.read_text())['version'] == PROJECT_VERSION
    assert edited.clips == before.clips and edited.selected_sequences == before.selected_sequences
    for model in (Crop, Timing, PanZoom, Straighten):
        assert model.of(edited.settings_for(ref)) == model.of(before.settings_for(ref))
    assert not edited.settings_for(before.clips[1].reference).warp_enabled
    for columns, rows in ((2, 2), (16, 3), (4, 4)):
        edit({'clip': identifier, 'warp': {'warp_columns': columns, 'warp_rows': rows}})
        assert mesh(load_project(path).settings_for(ref)) == {**MESH, 'warp_columns': columns, 'warp_rows': rows}
    edit({'clip': identifier, 'warp': {'warp_influence': .2}})
    assert load_project(path).settings_for(ref).warp_diffusion == MESH['warp_diffusion']
    edit({'clip': identifier, 'warp': {'warp_diffusion': .4, 'warp_enabled': False}})
    retained = {**MESH, 'warp_influence': .2, 'warp_diffusion': .4, 'warp_enabled': False}
    assert mesh(load_project(path).settings_for(ref)) == retained
    edit({'clip': identifier, 'warp': {'warp_points': []}})
    assert mesh(load_project(path).settings_for(ref)) == {**retained, 'warp_points': []}
    edit({'clip': identifier, 'warp': {'warp_points': [[.5, .5, 0, 0]]}})
    assert load_project(path).settings_for(ref).warp_points == ()
    assert {p.name: p.read_bytes() for p in source.iterdir()} == originals


@pytest.mark.parametrize('bad', [
    {'warp_enabled': 1}, {'warp_columns': True}, {'warp_columns': 4.0}, {'warp_columns': 1},
    {'warp_rows': 17}, {'warp_influence': True}, {'warp_influence': -.01}, {'warp_influence': 1.01},
    {'warp_diffusion': '0.5'}, {'warp_diffusion': float('nan')}, {'warp_influence': float('inf')},
    {'warp_influence': 10**400}, {'warp_points': [[.5, .5, 10**400, 0]]},
    {'warp_points': None}, {'warp_points': [[.5, .5, .1]]},
    {'warp_points': [[True, .5, .1, 0]]}, {'warp_points': [[0, .5, .1, 0]]},
    {'warp_points': [[.5, 1, .1, 0]]}, {'warp_points': [[.5, .5, .5001, 0]]},
    {'warp_points': [[.5, .5, 0, -.5001]]}, {'warp_points': [[.5, .5, float('inf'), 0]]},
    {'warp_points': [[.5, .5, .01, 0], [.5, .5, 0, .01]]},
    {'warp_points': [[(i+1)/258, .5, .001, 0] for i in range(257)]}, {'unknown': True},
])
def test_invalid_warp_patch_rejects_every_edit_and_preserves_saved_bytes(workspace, bad):
    _, _, path, identifier, edit = workspace
    edit({'clip': identifier, 'warp': MESH})
    before = path.read_bytes()
    result = edit({'clip': identifier, 'output_folder': '/uncommitted-output', 'warp': bad}, success=False)
    assert 'error' in result and path.read_bytes() == before


def test_service_warp_revision_history_scope_and_offline_structure(workspace):
    source, writable, path, identifier, _ = workspace
    saved = path.read_bytes()
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path)); sid = opened['session_id']
        changed = service.project_edit(sid, opened['revision'], {'clip': identifier, 'warp': MESH})
        assert changed['revision'] == opened['revision'] + 1
        with pytest.raises(ConflictError):
            service.project_edit(sid, opened['revision'], {'clip': identifier, 'warp': {'warp_points': []}})
        with pytest.raises(PermissionError):
            service.project_edit(sid, changed['revision'], {'clip': identifier, 'warp': {'warp_points': []},
                'output_folder': str(writable.parent / 'outside')})
        assert service.project_inspect(sid) == changed
        reset = service.project_edit(sid, changed['revision'], {'clip': identifier, 'warp': {'warp_points': []}})
        undone = service.project_history(sid, reset['revision'], 'undo')
        assert undone['project'] == changed['project']
        redone = service.project_history(sid, undone['revision'], 'redo')
        assert redone['project'] == reset['project']
        for photo in source.iterdir(): photo.unlink()
        offline = service.project_scan(sid, redone['revision'])
        assert all(not clip['available'] for clip in offline['clips'])
        # Offline model edits retain structurally valid anchors. Actual dimensions and
        # the global deformation bound are checked by source-aware preview/export.
        saved_offline = service.project_edit(sid, offline['revision'], {'clip': identifier,
            'warp': {'warp_points': MESH['warp_points'], 'warp_enabled': False}})
        assert saved_offline['project']['clips'] == opened['project']['clips']
        assert path.read_bytes() == saved and 'warp' in service.capabilities()
    finally:
        service.close()


@pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires the primary guarded SDK queue')
def test_standalone_warp_mcp_history_save_and_cli_parity(workspace):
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
    final_patch = {'warp_enabled': False, 'warp_columns': 2, 'warp_rows': 2}

    async def check():
        with anyio.fail_after(35):
            async with Client(server, mode='auto', read_timeout_seconds=5) as client:
                async def call(tool_name, **arguments):
                    reply = await client.call_tool(tool_name, arguments)
                    assert not reply.is_error, reply.structured_content
                    return reply.structured_content
                listed = await client.list_tools()
                schema = next(t for t in listed.tools if t.name == 'project_edit').input_schema
                assert schema['additionalProperties'] is False and 'warp' in schema['properties']['patch']['description']
                capabilities = await call('capabilities')
                assert capabilities['project_schema'] == PROJECT_VERSION and 'warp' in capabilities
                opened = await call('project_open', path=str(path)); sid = opened['session_id']
                args = {'session_id': sid, 'expected_revision': opened['revision']}
                changed = await call('project_edit', **args, patch={'clip': identifier, 'warp': MESH})
                stale = await client.call_tool('project_edit', {**args, 'patch': {'clip': identifier, 'warp': final_patch}})
                assert stale.is_error
                for invalid in ({'warp_influence': True}, {'warp_points': [[0, .5, .01, 0]]}):
                    reply = await client.call_tool('project_edit', {'session_id': sid, 'expected_revision': changed['revision'],
                        'patch': {'clip': identifier, 'warp': invalid}})
                    assert reply.is_error
                assert await call('project_inspect', session_id=sid) == changed
                undone = await call('project_history', session_id=sid, expected_revision=changed['revision'], action='undo')
                assert undone['project'] == opened['project']
                redone = await call('project_history', session_id=sid, expected_revision=undone['revision'], action='redo')
                assert redone['project'] == changed['project']
                final = await call('project_edit', session_id=sid, expected_revision=redone['revision'],
                                   patch={'clip': identifier, 'warp': final_patch})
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
    patch_path = writable / 'warp.json'
    for patch in (MESH, final_patch):
        patch_path.write_text(json.dumps({'clip': identifier, 'warp': patch}))
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', 'edit', str(cli_path), '--patch', str(patch_path), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
    assert load_project(cli_path) == load_project(target)
    assert path.read_bytes() == original and {p.name: p.read_bytes() for p in source.iterdir()} == photos
    assert not list(cache.iterdir())
