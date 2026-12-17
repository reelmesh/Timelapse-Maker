"""Pan & Zoom uses the existing atomic CLI/MCP project-edit operation."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker import automation, cli
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import Crop, Timing, load_project
from test_metadata import png
from timelapse_maker.project import PROJECT_VERSION


MOVE = {'pan_zoom_enabled': True, 'pan_zoom_start': [0, 0, 640, 480],
        'pan_zoom_end': [160, 120, 320, 240], 'pan_zoom_motion': 'ease_in_out'}


def move_values(settings):
    return json.loads(json.dumps({key: getattr(settings, key) for key in MOVE}))


@pytest.fixture
def workspace(tmp_path, capsys):
    source = tmp_path / 'read'; source.mkdir()
    writable = tmp_path / 'write'; writable.mkdir()
    for prefix in ('A', 'B'):
        for index in range(3):
            (source / f'{prefix}{index:03}.png').write_bytes(png())
    path = writable / 'project.tlmaker'
    assert cli.main(['create', str(path), '--input', str(source), '--json']) == 0
    opened = json.loads(capsys.readouterr().out)
    identifier = opened['clips'][0]['id']
    patch_path = writable / 'patch.json'

    def edit(patch, *, success=True):
        patch_path.write_text(json.dumps(patch))
        result = cli.main(['edit', str(path), '--patch', str(patch_path), '--json'])
        output = json.loads(capsys.readouterr().out)
        assert result == (0 if success else 1), output
        return output

    edit({'clip': identifier, 'crop': {'crop_enabled': True, 'crop_width': 640,
          'crop_height': 480, 'crop_ratio': [4, 3]},
          'timing': {'trim_start': 1, 'trim_end': 2, 'hold_seconds': .5},
          'select': [2, 1], 'view': identifier})
    return source, writable, path, identifier, edit


def test_cli_pan_zoom_swap_bypass_and_persistence_preserve_other_edits(workspace):
    source, _, path, identifier, edit = workspace
    original_files = {p.name: p.read_bytes() for p in source.iterdir()}
    initial = load_project(path); ref = initial.clips[0].reference
    edit({'clip': identifier, 'pan_zoom': MOVE})
    moved = load_project(path)
    assert move_values(moved.settings_for(ref)) == MOVE
    assert json.loads(path.read_text())['version'] == PROJECT_VERSION
    assert moved.clips == initial.clips and moved.selected_sequences == initial.selected_sequences
    assert Crop.of(moved.settings_for(ref)) == Crop.of(initial.settings_for(ref))
    assert Timing.of(moved.settings_for(ref)) == Timing.of(initial.settings_for(ref))
    assert not moved.settings_for(initial.clips[1].reference).pan_zoom_enabled
    edit({'clip': identifier, 'pan_zoom': {'swap': True}})
    swapped = {**MOVE, 'pan_zoom_start': MOVE['pan_zoom_end'], 'pan_zoom_end': MOVE['pan_zoom_start']}
    assert move_values(load_project(path).settings_for(ref)) == swapped
    edit({'clip': identifier, 'pan_zoom': {'pan_zoom_enabled': False}})
    assert move_values(load_project(path).settings_for(ref)) == {**swapped, 'pan_zoom_enabled': False}
    edit({'clip': identifier, 'pan_zoom': {'swap': True}})
    assert move_values(load_project(path).settings_for(ref)) == {**MOVE, 'pan_zoom_enabled': False}
    assert {p.name: p.read_bytes() for p in source.iterdir()} == original_files


@pytest.mark.parametrize('bad', [
    {'pan_zoom_enabled': 1}, {'pan_zoom_motion': 'unknown'}, {'pan_zoom_motion': True},
    {'pan_zoom_start': [False, 0, 640, 480]}, {'pan_zoom_end': [1, 2, 3]},
    {'pan_zoom_end': [1.0, 2, 320, 240]}, {'pan_zoom_end': [-1, 2, 320, 240]},
    {'pan_zoom_end': [1, 2, 0, 240]}, {'unknown': True}, {'swap': False},
    {'swap': 1}, {'swap': True, 'pan_zoom_enabled': False},
])
def test_invalid_cli_motion_patch_is_atomic(workspace, bad):
    _, _, path, identifier, edit = workspace
    edit({'clip': identifier, 'pan_zoom': MOVE})
    before = path.read_bytes()
    result = edit({'clip': identifier, 'output_folder': '/uncommitted-output', 'pan_zoom': bad}, success=False)
    assert 'error' in result and path.read_bytes() == before


def test_service_revision_history_scope_and_offline_motion_edits(workspace):
    source, writable, path, identifier, _ = workspace
    saved = path.read_bytes()
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        arguments = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
        moved = service.call('project_edit', {**arguments, 'patch': {'clip': identifier, 'pan_zoom': MOVE}})
        assert moved['revision'] == opened['revision'] + 1
        with pytest.raises(ConflictError):
            service.call('project_edit', {**arguments, 'patch': {'clip': identifier, 'pan_zoom': {'swap': True}}})
        arguments['expected_revision'] = moved['revision']
        with pytest.raises(PermissionError):
            service.call('project_edit', {**arguments, 'patch': {'clip': identifier,
                'pan_zoom': {'swap': True}, 'output_folder': str(writable.parent / 'outside')}})
        assert service.project_inspect(opened['session_id']) == moved
        swapped = service.call('project_edit', {**arguments, 'patch': {'clip': identifier, 'pan_zoom': {'swap': True}}})
        assert swapped['revision'] == moved['revision'] + 1
        undone = service.project_history(opened['session_id'], swapped['revision'], 'undo')
        assert undone['project'] == moved['project']
        redone = service.project_history(opened['session_id'], undone['revision'], 'redo')
        assert redone['project'] == swapped['project']
        for photo in source.iterdir(): photo.unlink()
        offline = service.project_scan(opened['session_id'], redone['revision'])
        assert all(not clip['available'] for clip in offline['clips'])
        bypass = service.project_edit(opened['session_id'], offline['revision'],
            {'clip': identifier, 'pan_zoom': {'pan_zoom_enabled': False}})
        assert bypass['project']['clips'] == opened['project']['clips']
        assert path.read_bytes() == saved
        assert 'pan_zoom' in service.capabilities()
    finally:
        service.close()


@pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires the primary guarded SDK queue')
def test_standalone_mcp_pan_zoom_edit_swap_history_save_and_cli_parity(workspace):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client, StdioServerParameters

    source, writable, path, identifier, _ = workspace
    initial = path.read_bytes()
    originals = {p.name: p.read_bytes() for p in source.iterdir()}
    repo = Path(__file__).resolve().parents[1]
    environment = {key: value for key, value in os.environ.items()
                   if key.startswith('TIMELAPSE_') or key in {
                       'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                       'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))
    cache = writable / 'mcp-cache'
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(source), '--write-root', str(writable),
              '--cache-dir', str(cache)], cwd=str(repo), env=environment)
    target = writable / 'mcp.tlmaker'

    async def check():
        with anyio.fail_after(35):
            async with Client(server, mode='auto', read_timeout_seconds=5) as client:
                async def call(tool_name, **arguments):
                    reply = await client.call_tool(tool_name, arguments)
                    assert not reply.is_error, reply.structured_content
                    return reply.structured_content

                tools = await client.list_tools()
                edit_tool = next(tool for tool in tools.tools if tool.name == 'project_edit')
                assert edit_tool.input_schema['additionalProperties'] is False
                assert 'pan_zoom' in edit_tool.input_schema['properties']['patch']['description']
                assert (await call('capabilities'))['project_schema'] == PROJECT_VERSION
                opened = await call('project_open', path=str(path))
                arguments = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
                for invalid in ({**arguments, 'expected_revision': True}, {**arguments, 'extra': True}):
                    reply = await client.call_tool('project_edit', {**invalid, 'patch': {'clip': identifier, 'pan_zoom': MOVE}})
                    assert reply.is_error
                moved = await call('project_edit', **arguments, patch={'clip': identifier, 'pan_zoom': MOVE})
                assert moved['revision'] == opened['revision'] + 1
                stale = await client.call_tool('project_edit', {**arguments, 'patch': {'clip': identifier, 'pan_zoom': {'swap': True}}})
                assert stale.is_error
                arguments['expected_revision'] = moved['revision']
                invalid = await client.call_tool('project_edit', {**arguments, 'patch': {
                    'clip': identifier, 'pan_zoom': {'pan_zoom_end': [True, 0, 320, 240]}}})
                assert invalid.is_error
                assert (await call('project_inspect', session_id=arguments['session_id'])) == moved
                swapped = await call('project_edit', **arguments, patch={'clip': identifier, 'pan_zoom': {'swap': True}})
                undone = await call('project_history', session_id=arguments['session_id'],
                                    expected_revision=swapped['revision'], action='undo')
                assert undone['project'] == moved['project']
                redone = await call('project_history', session_id=arguments['session_id'],
                                    expected_revision=undone['revision'], action='redo')
                assert redone['project'] == swapped['project']
                denied = await client.call_tool('project_save', {'session_id': arguments['session_id'],
                    'expected_revision': redone['revision'], 'path': str(source / 'denied.tlmaker')})
                assert denied.is_error and not (source / 'denied.tlmaker').exists()
                await call('project_save', session_id=arguments['session_id'],
                           expected_revision=redone['revision'], path=str(target))
                await call('project_close', session_id=arguments['session_id'])
                reopened = await call('project_open', path=str(target))
                assert reopened['project'] == swapped['project']
                await call('project_close', session_id=reopened['session_id'])

    anyio.run(check)
    # Real CLI subprocesses use the same semantic operation without a display.
    cli_path = writable / 'cli.tlmaker'; cli_path.write_bytes(initial)
    patch = writable / 'motion.json'
    for motion in (MOVE, {'swap': True}):
        patch.write_text(json.dumps({'clip': identifier, 'pan_zoom': motion}))
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', 'edit', str(cli_path),
            '--patch', str(patch), '--json'], cwd=repo, env=environment,
            capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr + result.stdout
    assert load_project(cli_path) == load_project(target)
    assert path.read_bytes() == initial and {p.name: p.read_bytes() for p in source.iterdir()} == originals
    assert not list(cache.iterdir())
