"""Targeted real GSettings, GUI and stdio checks; run in the guarded runtime."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_persistent_cli_and_real_mcp_preferences(tmp_path):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client, StdioServerParameters
    assert os.environ.get('GSETTINGS_SCHEMA_DIR'), 'Use the staged preference schema'
    env = dict(os.environ, GSETTINGS_BACKEND='keyfile', XDG_CONFIG_HOME=str(tmp_path / 'config'))
    env.pop('DISPLAY', None); env.pop('WAYLAND_DISPLAY', None)
    repo = Path(__file__).resolve().parents[1]
    def cli(*args):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *args, '--json'],
                                env=env, cwd=repo, text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)
    before = cli('preferences-get')
    patch = tmp_path / 'preferences.json'
    patch.write_text(json.dumps({'toolbar-labels': True, 'preview-cache-mib': 256,
                                'last-input-folder': str(tmp_path)}))
    changed = cli('preferences-set', '--patch', str(patch), '--expected-revision', before['revision'])
    assert cli('preferences-get') == changed
    server = StdioServerParameters(command=sys.executable, cwd=str(repo), env=env,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(tmp_path),
              '--write-root', str(tmp_path), '--cache-dir', str(tmp_path / 'cache')])
    async def check():
        with anyio.fail_after(25):
            async with Client(server, mode='auto', read_timeout_seconds=10) as client:
                names = {tool.name for tool in (await client.list_tools()).tools}
                assert {'preferences_get', 'preferences_set'} <= names
                state = await client.call_tool('preferences_get', {})
                assert not state.is_error and state.structured_content == changed
                updated = await client.call_tool('preferences_set', {
                    'patch': {'processing-backend': 'auto'}, 'expected_revision': changed['revision']})
                assert not updated.is_error
                stale = await client.call_tool('preferences_set', {
                    'patch': {'toolbar-labels': False}, 'expected_revision': before['revision']})
                assert stale.is_error
                return updated.structured_content
    updated = anyio.run(check)
    assert cli('preferences-get') == updated
    assert updated['values']['toolbar-labels'] and updated['values']['processing-backend'] == 'auto'


def test_preferences_dialog_live_updates_folders_and_project_isolation(tmp_path, monkeypatch):
    from timelapse_maker.app import Gdk, GdkPixbuf, Gio, Gtk
    from timelapse_maker.preferences import DEFAULTS, read_preferences, update_preferences
    from test_relink_ui import window_for_test, settle
    from test_workspace import wait_preview
    from test_m3_viewer import snapshot
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    update_preferences(DEFAULTS)
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    source = tmp_path / 'photos'; source.mkdir()
    photo = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    photo.fill(0x558877ff); photo.savev(str(source / 'A001.png'), 'png', [], [])
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
        assert read_preferences()['values']['last-input-folder'] == str(source)
        project, revision = window.history.current, window.history.revision
        window._show_preferences(); settle()
        dialog = window._preferences_window
        dialog.controls['toolbar-labels'].set_active(True)
        dialog.controls['show-hardware-meters'].set_active(False)
        dialog.controls['show-canvas-overlay'].set_active(False)
        dialog.controls['restore-last-folders'].set_active(False)
        dialog.controls['preview-cache-mib'].set_value(256)
        dialog.controls['processing-backend'].set_active_id('auto'); settle()
        assert not dialog.error.get_text()
        assert not window.monitor_label.get_visible()
        assert all(button.get_label() == label for button, _, label in window._toolbar_buttons)
        assert not dialog.frame_info.get_visible() and not dialog.meters.get_visible()
        assert window.history.current == project and window.history.revision == revision
        # A separate shared operation reaches the existing window through GSettings notifications.
        update_preferences({'show-hardware-meters': True}); settle()
        assert window.monitor_label.get_visible() and dialog.controls['show-hardware-meters'].get_active()
        window._remember_folder('last-output-folder', str(tmp_path / 'exports'))
        assert read_preferences()['values']['last-output-folder'] == str(tmp_path / 'exports')
        for name, width, height in [('normal', 820, 640), ('compact', 740, 560)]:
            dialog.set_default_size(width, height); settle()
            assert dialog.get_width() <= width and dialog.get_height() <= height
            snapshot(dialog, tmp_path / f'preferences-{name}.png')
        dialog.resources.set_expanded(True); settle()
        assert dialog.get_height() <= 560
        scrolling = dialog.controls['preview-cache-mib'].get_ancestor(Gtk.ScrolledWindow)
        adjustment = scrolling.get_vadjustment()
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size()); settle()
        valid, bounds = dialog.controls['preview-cache-mib'].compute_bounds(scrolling)
        assert valid and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= scrolling.get_height()
        snapshot(dialog, tmp_path / 'preferences-resources.png')
        dialog.maximize(); settle()
        snapshot(dialog, tmp_path / 'preferences-maximized.png')
        dialog.close(); settle()
        window._show_preferences(); settle()
        assert window._preferences_window.controls['toolbar-labels'].get_active()
        assert window._preferences_window.controls['preview-cache-mib'].get_value_as_int() == 256
    finally:
        window._stop_background_work(); window.destroy(); settle()
        update_preferences(DEFAULTS)
