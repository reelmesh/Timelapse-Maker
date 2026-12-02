"""Crop presets use the same snapshot/history contract through CLI and MCP."""
from dataclasses import asdict
import json

import pytest

from timelapse_maker import automation, cli, crop_presets
from timelapse_maker.operations import ConflictError, ProjectSession
from timelapse_maker.project import Crop, load_project
from test_metadata import png


@pytest.fixture
def environment(tmp_path, capsys):
    source = tmp_path / 'read'; source.mkdir()
    writable = tmp_path / 'write'; writable.mkdir()
    for index in range(3):
        (source / f'A{index:03}.png').write_bytes(png())
    project = writable / 'project.tlmaker'
    assert cli.main(['create', str(project), '--input', str(source), '--json']) == 0
    created = json.loads(capsys.readouterr().out)
    return source, writable, project, created['clips'][0]['id']


def test_cli_apply_save_list_remove_restore_and_exact_persistence(environment, capsys):
    source, writable, path, clip_id = environment
    directory = writable / 'presets'
    original = {item.name: item.read_bytes() for item in source.iterdir()}
    common = ['--preset-dir', str(directory), '--json']
    assert cli.main(['crop-preset-list', *common]) == 0
    assert len(json.loads(capsys.readouterr().out)['presets']) == 4 and not directory.exists()
    assert cli.main(['crop-preset-apply', str(path), '--clip', clip_id, '--name', 'Widescreen · 16:9', *common]) == 0
    capsys.readouterr()
    project = load_project(path); ref = project.clips[0].reference
    expected = Crop(True, 0, 60, 640, 360, crop_ratio=(16, 9))
    assert Crop.of(project.settings_for(ref)) == expected
    before = path.read_bytes()
    assert cli.main(['crop-preset-save', str(path), '--clip', clip_id, '--name', 'Wide', *common]) == 0
    capsys.readouterr()
    assert path.read_bytes() == before
    assert crop_presets.load_crop_preset('Wide', directory) == expected
    # Removal always emits a usable receipt, including the default human CLI mode.
    assert cli.main(['crop-preset-remove', '--name', 'Wide', '--preset-dir', str(directory)]) == 0
    receipt = writable / 'receipt.json'; receipt.write_text(capsys.readouterr().out)
    assert cli.main(['crop-preset-restore', '--record', str(receipt), *common]) == 0
    capsys.readouterr()
    assert cli.main(['crop-preset-restore', '--record', str(receipt), *common]) == 1
    assert json.loads(capsys.readouterr().out)['error']['type'] == 'FileExistsError'
    assert {item.name: item.read_bytes() for item in source.iterdir()} == original


def test_service_read_only_sources_revision_scope_and_restore(environment, tmp_path, monkeypatch):
    source, writable, path, clip_id = environment
    directory = writable / 'presets'
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        args = {'session_id': opened['session_id'], 'expected_revision': opened['revision'], 'clip_id': clip_id}
        changed = service.call('crop_preset_apply', {**args, 'name': 'Square · 1:1'})
        with pytest.raises(ConflictError):
            service.call('crop_preset_save', {**args, 'name': 'stale', 'directory': str(directory)})
        assert not directory.exists()
        args['expected_revision'] = changed['revision']
        saved = service.call('crop_preset_save', {**args, 'name': 'Square', 'directory': str(directory)})
        assert saved['revision'] == changed['revision']
        assert crop_presets.load_crop_preset('Square', directory).crop_ratio == (1, 1)
        session = service.sessions[opened['session_id']]
        session.undo()
        assert session.current == ProjectSession.open(path).current
        receipt = service.call('crop_preset_remove', {'name': 'Square', 'directory': str(directory)})
        service.call('crop_preset_restore', {**receipt, 'directory': str(directory)})
        with pytest.raises(FileExistsError):
            service.call('crop_preset_restore', {**receipt, 'directory': str(directory)})
        outside = tmp_path / 'outside'
        monkeypatch.setenv('XDG_CONFIG_HOME', str(outside))
        for name, arguments in [('crop_preset_list', {}),
                                ('crop_preset_restore', receipt),
                                ('crop_preset_remove', {'name': 'Square'})]:
            with pytest.raises(PermissionError):
                service.call(name, arguments)
        assert not outside.exists()
        with pytest.raises(PermissionError):
            service.call('crop_preset_restore', {**receipt, 'directory': str(source / 'library')})
        assert not (source / 'library').exists()
        linked = writable / 'linked'; linked.symlink_to(directory, target_is_directory=True)
        with pytest.raises(ValueError, match='Linked'):
            service.call('crop_preset_list', {'directory': str(linked)})
    finally:
        service.close()


def test_real_mcp_sdk_round_trip_and_strict_input(environment):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client
    from timelapse_maker.mcp_server import create_server
    source, writable, path, clip_id = environment
    service = automation.AutomationService([source], [writable], writable / 'cache')
    directory = str(writable / 'presets')

    async def run():
        async with Client(create_server(service), read_timeout_seconds=3) as client:
            discovered = await client.list_tools()
            assert {'crop_preset_list', 'crop_preset_apply', 'crop_preset_save', 'crop_preset_remove', 'crop_preset_restore'} <= {tool.name for tool in discovered.tools}
            opened = (await client.call_tool('project_open', {'path': str(path)})).structured_content
            args = {'session_id': opened['session_id'], 'expected_revision': opened['revision'], 'clip_id': clip_id}
            invalid = await client.call_tool('crop_preset_apply', {**args, 'expected_revision': True, 'name': 'Square · 1:1'})
            assert invalid.is_error
            applied = await client.call_tool('crop_preset_apply', {**args, 'name': 'Portrait · 4:5'})
            assert not applied.is_error
            args['expected_revision'] = applied.structured_content['revision']
            saved = await client.call_tool('crop_preset_save', {**args, 'name': 'Portrait', 'directory': directory})
            assert not saved.is_error
            expected = asdict(Crop(True, 128, 0, 384, 480, crop_ratio=(4, 5)))
            listed = (await client.call_tool('crop_preset_list', {'directory': directory})).structured_content
            snapshot = next(item['crop'] for item in listed['presets'] if item['name'] == 'Portrait')
            assert snapshot == json.loads(json.dumps(expected))
            removed = await client.call_tool('crop_preset_remove', {'name': 'Portrait', 'directory': directory})
            restored = await client.call_tool('crop_preset_restore', {**removed.structured_content, 'directory': directory})
            assert not restored.is_error
            assert (await client.call_tool('crop_preset_restore', {**removed.structured_content, 'directory': directory})).is_error
            undone = await client.call_tool('project_history', {'session_id': args['session_id'], 'expected_revision': args['expected_revision'], 'action': 'undo'})
            assert not undone.is_error
            assert undone.structured_content['project'] == opened['project']
    async def bounded():
        with anyio.fail_after(15):
            await run()
    anyio.run(bounded)
