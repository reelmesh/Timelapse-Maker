"""Opt-in installed upgrade rehearsal; seed/backup/Flatpak rollback belong to the runner."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_UPGRADE_ROOT'),
                                reason='isolated installed upgrade qualification only')


def test_installed_legacy_upgrade_and_verified_recovery(monkeypatch):
    import anyio
    import mcp
    from mcp import Client, StdioServerParameters
    import timelapse_maker.app as app
    from timelapse_maker.preferences import DEFAULTS
    from timelapse_maker.project import PROJECT_VERSION, load_project
    from test_gui_session_integration import args_for
    from test_relink_ui import settle, window_for_test

    assert Path(app.__file__).is_relative_to('/app/')
    assert Path(mcp.__file__).is_relative_to('/app/')
    assert os.environ['GSETTINGS_BACKEND'] == 'keyfile'
    root = Path(os.environ['PTM_UPGRADE_ROOT'])
    assert Path(os.environ['XDG_CONFIG_HOME']).is_relative_to(root)
    original = root / 'original.tlmaker'
    source, moved = root / 'photos', root / 'moved-photos'
    upgraded, recovered = root / 'upgraded.tlmaker', root / 'recovered.tlmaker'
    original_bytes = original.read_bytes()
    assert json.loads(original_bytes)['version'] == 7
    expected = json.loads((root / 'seed-expectations.json').read_text())
    legacy = load_project(original)
    legacy_settings = legacy.settings_for(legacy.selected_sequences[0])
    assert legacy_settings.output_fps == 24 and legacy_settings.crf == 19
    env = {key: value for key, value in os.environ.items()
           if key not in ('PYTHONPATH', 'TIMELAPSE_GUI_SOCKET')}

    def cli(*arguments):
        result = subprocess.run(['/app/bin/timelapse-maker', *arguments, '--json'],
                                env=env, cwd='/tmp', capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    preferences = cli('preferences-get')
    for key, value in expected['preferences'].items():
        assert preferences['values'][key] == value
    for key in ('toolbar-labels', 'preview-cache-mib', 'processing-backend'):
        assert preferences['values'][key] == DEFAULTS[key]
    preset_files = {path: path.read_bytes() for path in
                    (Path(os.environ['XDG_CONFIG_HOME']) / 'timelapse-maker' / 'presets').glob('*.json')}
    assert expected.get('preset_name') and preset_files, 'A seeded legacy preset is required'

    with tempfile.TemporaryDirectory(prefix='ptm-upgrade-') as socket_dir:
        endpoint = Path(socket_dir) / 'gui.sock'
        monkeypatch.setenv('TIMELAPSE_GUI_SOCKET', str(endpoint))
        monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
        monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(root)]))
        window = window_for_test(full=True)

        async def workflow():
            server = StdioServerParameters(command='/app/bin/timelapse-maker', args=[
                'mcp', '--read-root', str(root), '--write-root', str(root),
                '--cache-dir', str(root / 'mcp-cache'), '--gui-socket', str(endpoint)], env=env, cwd='/tmp')
            async with Client(server, mode='auto', read_timeout_seconds=15) as client:
                async def call(name, **arguments):
                    result = await client.call_tool(name, arguments)
                    assert not result.is_error, (name, result)
                    return result.structured_content

                async def file(action, path=None, success=True, **extra):
                    state = await call('gui_inspect')
                    arguments = {**args_for(state), 'action': action, **extra}
                    if path is not None:
                        arguments['path'] = str(path)
                    operation = await call('gui_file', **arguments)
                    with anyio.fail_after(20):
                        while operation['state'] == 'running':
                            await anyio.sleep(.02)
                            operation = await call('gui_operation', operation_id=operation['id'])
                    assert operation['state'] == ('succeeded' if success else 'failed'), operation
                    return operation

                assert (await call('preferences_get')) == preferences
                changed_preferences = await call('preferences_set', patch={
                    'toolbar-labels': True, 'preview-cache-mib': 128},
                    expected_revision=preferences['revision'])
                assert cli('preferences-get') == changed_preferences
                if expected.get('preset_name'):
                    presets = (await call('delivery_preset_list'))['presets']
                    preset, = [row for row in presets if row['name'] == expected['preset_name']]
                    assert not preset.get('builtin', False)
                    assert preset['settings']['output_fps'] == 24 and preset['settings']['crf'] == 19

                await file('open', original)
                state = await call('gui_inspect')
                assert len(state['project']['clips']) == 1 and state['project']['clips'][0]['available']
                clip_id = state['project']['clips'][0]['id']
                assert original.read_bytes() == original_bytes
                await file('save', upgraded)
                migrated = load_project(upgraded)
                assert json.loads(upgraded.read_text())['version'] == PROJECT_VERSION
                assert migrated.clips[0].id == clip_id and migrated.clips[0].source is not None
                assert migrated.settings_for(migrated.clips[0].reference) == legacy_settings
                assert original.read_bytes() == original_bytes
                assert cli('inspect', str(upgraded))['clips'][0]['id'] == clip_id

                # A valid external rewrite still invalidates the GUI's saved fingerprint.
                upgraded_bytes = upgraded.read_bytes()
                external_bytes = upgraded_bytes + b'\n'
                upgraded.write_bytes(external_bytes)
                failed = await file('save', success=False, overwrite=True)
                assert 'changed on disk' in failed['result']['message']
                assert upgraded.read_bytes() == external_bytes
                assert (await call('gui_inspect'))['project']['path'] == str(upgraded)
                await file('open', upgraded, discard=True)

                source.rename(moved)
                await file('open', upgraded, discard=True)
                offline = await call('gui_inspect')
                assert not offline['project']['clips'][0]['available']
                assert offline['project']['clips'][0]['id'] == clip_id
                reviewed = await file('relink_review', moved, review={'old_path': str(source)})
                review = reviewed['result']
                assert review['clips'][0]['status'] == 'complete'
                await file('relink', review=review, choices={clip_id: str(moved)})
                linked = await call('gui_inspect')
                assert linked['project']['clips'][0]['available']
                assert linked['project']['clips'][0]['id'] == clip_id
                await file('save', recovered)
                restored = load_project(recovered)
                assert restored.clips[0].source == migrated.clips[0].source
                assert restored.settings_for(restored.clips[0].reference) == legacy_settings
                assert restored.clips[0].reference.directory == str(moved)
                reopened = await call('project_open', path=str(recovered))
                assert reopened['clips'][0]['id'] == clip_id and reopened['clips'][0]['available']
                inspected = cli('inspect', str(recovered))
                assert inspected['clips'] == reopened['clips']
                await file('open', recovered)
                final = await call('gui_inspect')
                assert not final['dirty'] and final['project']['clips'] == inspected['clips']
                assert recovered.stat().st_mode & 0o777 == upgraded.stat().st_mode & 0o777
                assert original.read_bytes() == original_bytes
                assert all(path.read_bytes() == contents for path, contents in preset_files.items())
                (root / 'candidate-result.json').write_text(json.dumps({
                    'source_version': 7, 'saved_version': PROJECT_VERSION,
                    'clip_id': clip_id, 'original_preserved': True,
                    'preferences_migrated_and_persisted': True, 'presets_preserved': True,
                    'stale_save_rejected_with_overwrite': True,
                    'offline_verified_relink_retains_settings_and_identity': True,
                    'gui_cli_mcp_reopen_agree': True,
                }, indent=2) + '\n')

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(anyio.run, workflow)
                deadline = time.monotonic() + 90
                while not future.done():
                    assert time.monotonic() < deadline
                    settle()
                future.result()
        finally:
            window._stop_background_work(); window.destroy(); settle()
            if moved.exists():
                moved.rename(source)
        assert not endpoint.exists()
    assert original.read_bytes() == original_bytes
