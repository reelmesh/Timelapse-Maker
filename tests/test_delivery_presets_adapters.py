"""Delivery snapshots across headless CLI, scoped MCP and existing GUI callbacks."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker import cli, presets
from timelapse_maker.automation import AutomationService
from timelapse_maker.engine import RenderSettings
from timelapse_maker.operations import ConflictError, ProjectSession
from timelapse_maker.project import Project, load_project


@pytest.fixture
def saved_project(tmp_path):
    project = Project(str(tmp_path / 'offline source'), str(tmp_path / 'output'),
                      RenderSettings(output_basename='My film', trim_start=3, input_fps=12,
                                     output_fps=25, retime_enabled=True, retime_speed=2),
                      combine_sequences=True)
    path = tmp_path / 'film.tlmaker'
    ProjectSession(project).save(path)
    return path, project


def test_cli_delivery_lifecycle_preserves_project_and_outputs(saved_project, tmp_path, capsys):
    path, project = saved_project
    directory = tmp_path / 'library'
    common = ['--preset-dir', str(directory), '--json']
    def run(*args):
        assert cli.main([*args, *common]) == 0
        return json.loads(capsys.readouterr().out)
    listed = run('delivery-preset-list')
    assert len(listed['presets']) == 2 and not directory.exists()
    before = path.read_bytes()
    run('delivery-preset-save', str(path), '--name', 'Original')
    assert path.read_bytes() == before
    run('delivery-preset-apply', str(path), '--name', 'ProRes master')
    expected = replace(project, settings=presets.apply_export_preset(project.settings, presets.EXPORT_BUILTINS['ProRes master']))
    assert load_project(path) == expected
    run('delivery-preset-apply', str(path), '--name', 'Original')
    assert load_project(path) == project
    # Always print a usable receipt, including human mode.
    assert cli.main(['delivery-preset-remove', '--name', 'Original', '--preset-dir', str(directory)]) == 0
    receipt = tmp_path / 'receipt.json'; receipt.write_text(capsys.readouterr().out)
    run('delivery-preset-restore', '--record', str(receipt))
    assert cli.main(['delivery-preset-restore', '--record', str(receipt), *common]) == 1
    assert json.loads(capsys.readouterr().out)['error']['type'] == 'FileExistsError'
    assert load_project(path) == project


def test_delivery_service_scope_revision_and_history(saved_project, tmp_path, monkeypatch):
    path, project = saved_project
    library = tmp_path / 'library'
    outside = tmp_path.parent / (tmp_path.name + '-outside')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(outside))
    service = AutomationService([tmp_path], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_open(str(path))
        args = dict(session_id=opened['session_id'], expected_revision=opened['revision'])
        applied = service.delivery_preset_apply(**args, name='ProRes master')
        with pytest.raises(ConflictError):
            service.delivery_preset_save(**args, name='Stale', directory=str(library))
        assert not (library / 'Stale.json').exists()
        args['expected_revision'] = applied['revision']
        saved = service.delivery_preset_save(**args, name='Master', directory=str(library))
        assert saved['revision'] == applied['revision']
        session = service.sessions[opened['session_id']]
        session.undo(); assert session.current == project
        session.redo(); assert session.current.settings.codec_id == 'prores_mov'
        receipt = service.delivery_preset_remove(name='Master', directory=str(library))
        service.delivery_preset_restore(**receipt, directory=str(library))
        for tool, kwargs in [('delivery_preset_list', {}),
                             ('delivery_preset_save', {**args, 'expected_revision': session.revision, 'name': 'Denied'}),
                             ('delivery_preset_apply', {**args, 'expected_revision': session.revision, 'name': 'Denied'}),
                             ('delivery_preset_remove', {'name': 'Denied'}),
                             ('delivery_preset_restore', receipt)]:
            with pytest.raises(PermissionError):
                service.call(tool, kwargs)
        assert not outside.exists()
        assert load_project(path) == project  # MCP apply is not an implicit project save.
    finally:
        service.close()


def test_real_stdio_delivery_presets_interoperate_with_cli(saved_project, tmp_path):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client, StdioServerParameters
    path, project = saved_project
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / 'config'))
    env.pop('DISPLAY', None); env.pop('WAYLAND_DISPLAY', None)
    directory = str(tmp_path / 'library')
    def command(*args):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *args, '--json'],
                                cwd=repo, env=env, text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)
    command('delivery-preset-save', str(path), '--name', 'Original', '--preset-dir', directory)
    server = StdioServerParameters(command=sys.executable, cwd=str(repo), env=env,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(tmp_path),
              '--write-root', str(tmp_path), '--cache-dir', str(tmp_path / 'cache')])
    async def check():
        with anyio.fail_after(25):
            async with Client(server, mode='auto', read_timeout_seconds=10) as client:
                names = {tool.name for tool in (await client.list_tools()).tools}
                assert {'delivery_preset_' + action for action in ('list','save','apply','remove','restore')} <= names
                async def call(name, args):
                    result = await client.call_tool(name, args)
                    assert not result.is_error, result
                    return result.structured_content
                listed = await call('delivery_preset_list', {'directory': directory})
                assert len(listed['presets']) == 3
                opened = await call('project_open', {'path': str(path)})
                args = dict(session_id=opened['session_id'], expected_revision=opened['revision'])
                changed = await call('delivery_preset_apply', {**args, 'name': 'MP4 for sharing'})
                bad = await client.call_tool('delivery_preset_save', {**args, 'name': 'Stale', 'directory': directory})
                assert bad.is_error
                args['expected_revision'] = changed['revision']
                strict = await client.call_tool('delivery_preset_save', {**args, 'name': 'Bad', 'directory': directory, 'overwrite': 'yes'})
                assert strict.is_error
                await call('delivery_preset_save', {**args, 'name': 'Sharing', 'directory': directory})
                receipt = await call('delivery_preset_remove', {'name': 'Sharing', 'directory': directory})
                await call('delivery_preset_restore', {**receipt, 'directory': directory})
                await call('project_save', args)
    anyio.run(check)
    expected = replace(project, settings=presets.apply_export_preset(project.settings, presets.EXPORT_BUILTINS['MP4 for sharing']))
    assert load_project(path) == expected
    command('delivery-preset-apply', str(path), '--name', 'Original', '--preset-dir', directory)
    assert load_project(path) == project


def test_gui_delivery_library_and_one_step_undo(saved_project, tmp_path, monkeypatch):
    from timelapse_maker import app
    from test_relink_ui import window_for_test, settle
    if app.Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    path, original = saved_project
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    try:
        window.history = ProjectSession(original)
        window._apply_project(original)
        # The fixture has no catalog; isolate the actual preset callbacks from rescanning.
        monkeypatch.setattr(window, '_project_from_ui', lambda: window.history.current)
        before = window.history.current
        revision = window.history.revision
        window._load_preset('ProRes master'); settle()
        assert window.history.revision == revision + 1
        assert window.history.current == replace(before, settings=presets.apply_export_preset(before.settings, presets.EXPORT_BUILTINS['ProRes master']))
        assert window.history.undo() == before
        window._apply_project(window.history.redo())
        window.preset_entry.set_text('GUI Master')
        window._save_preset(); settle()
        assert presets.load_export_preset('GUI Master').codec_id == 'prores_mov'
        unchanged = window.history.current
        window._remove_export_preset(); settle()
        assert presets.list_export_presets() == []
        assert window.history.current == unchanged
        window._undo_export_preset_removal(); settle()
        window._refresh_export_presets()
        assert presets.list_export_presets()[0]['name'] == 'GUI Master'
        assert window.history.current == unchanged
    finally:
        window._stop_background_work(); window.destroy(); settle()
