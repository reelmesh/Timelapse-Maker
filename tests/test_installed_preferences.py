"""Opt-in installed preference persistence across actual GTK, CLI and stdio MCP."""
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'),
                               reason='installed qualification only')


def test_installed_preferences_gui_cli_mcp_roundtrip(tmp_path, monkeypatch, request):
    import anyio
    import mcp
    from mcp import Client, StdioServerParameters
    import timelapse_maker.app as app
    from timelapse_maker.preferences import FOLDER_KEYS, read_preferences, update_preferences
    from test_relink_ui import settle, window_for_test

    assert Path(app.__file__).is_relative_to('/app/')
    assert Path(mcp.__file__).is_relative_to('/app/')
    assert not os.environ.get('GSETTINGS_SCHEMA_DIR')
    assert os.environ['GSETTINGS_BACKEND'] == 'keyfile'
    config = Path(os.environ['XDG_CONFIG_HOME'])
    assert config.is_absolute() and not config.is_relative_to(Path.home() / '.var/app')
    monkeypatch.setenv('TIMELAPSE_GUI_SOCKET', f'/tmp/ptm-prefs-{uuid4().hex}.sock')
    monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
    monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(config), str(tmp_path)]))
    env = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}

    def cli():
        result = subprocess.run(['/app/bin/timelapse-maker', 'preferences-get', '--json'],
                                cwd='/tmp', env=env, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    # Earlier GUI tests can remember their own fixtures outside this test's limited MCP roots.
    saved = read_preferences()['values']
    request.addfinalizer(lambda: update_preferences(saved))
    update_preferences({key: '' for key in (*FOLDER_KEYS, 'cache-roots')})
    before = cli()
    window = window_for_test(full=True)
    try:
        project, revision = window.history.current, window.history.revision
        window._show_preferences(); settle()
        dialog = window._preferences_window
        labels = not before['values']['toolbar-labels']
        cache = 256 if before['values']['preview-cache-mib'] != 256 else 128
        dialog.controls['toolbar-labels'].set_active(labels)
        dialog.controls['preview-cache-mib'].set_value(cache)
        settle()
        assert not dialog.error.get_text()
        changed = cli()
        assert changed['values']['toolbar-labels'] == labels
        assert changed['values']['preview-cache-mib'] == cache
        assert changed['revision'] != before['revision']
        assert read_preferences() == changed
        assert window.history.current == project and window.history.revision == revision
        dialog.close(); settle()

        async def update():
            server = StdioServerParameters(command='/app/bin/timelapse-maker', cwd='/tmp', env=env,
                args=['mcp', '--read-root', str(config), '--write-root', str(config),
                      '--write-root', str(tmp_path),
                      '--cache-dir', str(tmp_path / 'mcp-cache')])
            async with Client(server, mode='auto', read_timeout_seconds=15) as client:
                read = await client.call_tool('preferences_get', {})
                assert not read.is_error and read.structured_content == changed
                patch = {'toolbar-labels': not labels,
                         'show-canvas-overlay': not changed['values']['show-canvas-overlay']}
                result = await client.call_tool('preferences_set', {
                    'patch': patch, 'expected_revision': changed['revision']})
                assert not result.is_error
                stale = await client.call_tool('preferences_set', {
                    'patch': {'toolbar-labels': labels}, 'expected_revision': changed['revision']})
                assert stale.is_error
                return result.structured_content

        updated = anyio.run(update)
        assert cli() == updated
        settle()
        window._show_preferences(); settle()
        reopened = window._preferences_window
        assert not reopened.error.get_text()
        assert reopened.controls['toolbar-labels'].get_active() == updated['values']['toolbar-labels']
        assert reopened.controls['show-canvas-overlay'].get_active() == updated['values']['show-canvas-overlay']
        assert reopened.controls['preview-cache-mib'].get_value_as_int() == cache
        assert window.history.current == project and window.history.revision == revision
        assert read_preferences() == updated
        assert (config / 'glib-2.0/settings/keyfile').is_file()
    finally:
        window._stop_background_work(); window.destroy(); settle()
