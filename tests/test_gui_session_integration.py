"""Guarded real GTK window reached by local CLI and stdio MCP clients."""
from concurrent.futures import ThreadPoolExecutor
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pytest

from timelapse_maker.access import FileScope
from timelapse_maker.gui_bridge import gui_request
from test_relink_ui import window_for_test, settle
from test_workspace import wait_preview


@pytest.fixture
def live(tmp_path, monkeypatch):
    from timelapse_maker.app import GdkPixbuf, Gio
    # Unix socket names are limited to 107 bytes, independently of file scope.
    with tempfile.TemporaryDirectory(prefix='ptm-gui-') as private:
        endpoint = str(Path(private) / 'desktop.sock')
        monkeypatch.setenv('TIMELAPSE_GUI_SOCKET', endpoint)
        monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
        monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(tmp_path)]))
        monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
        window = window_for_test(full=True)
        source = tmp_path / 'photos'; source.mkdir()
        pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 640, 480)
        for prefix in ('A', 'B'):
            for index, color in enumerate((0x448866ff, 0x775588ff)):
                pixbuf.fill(color); pixbuf.savev(str(source / f'{prefix}{index:03}.png'), 'png', [], [])
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window)
        # Other workspaces stay blocked until the scan is confirmed; this opens Sequences.
        window._confirm_import(); settle(); wait_preview(window)
        assert window.tabs['Sequences'].get_active() and window.viewer.get_mapped()
        scope = FileScope([tmp_path], [tmp_path])
        pool = ThreadPoolExecutor(max_workers=1)
        def background(callback):
            future = pool.submit(callback)
            deadline = time.monotonic() + 35
            while not future.done():
                assert time.monotonic() < deadline
                settle()
            return future.result()
        def call(action='inspect', arguments=None, alternate_scope=None):
            return background(lambda: gui_request(endpoint, action, arguments or {}, alternate_scope or scope))
        try:
            yield window, endpoint, call, background
        finally:
            window._stop_background_work(); window.destroy(); settle()
            pool.shutdown(wait=True)
        assert not Path(endpoint).exists()


def args_for(state, *, view=False):
    args = {'session_id': state['session_id'], 'expected_revision': state['revision']}
    if view: args['expected_view_revision'] = state['view_revision']
    return args


def test_attached_edit_history_viewport_and_capture(live):
    window, endpoint, call, background = live
    state = call()
    before = window.history.current
    changed = call('edit', {**args_for(state), 'patch': {'settings': {'output_basename': 'GUI attached'}}})
    assert window.history.current.settings.output_basename == 'GUI attached'
    assert changed['revision'] == state['revision'] + 1 and changed['dirty']
    with pytest.raises(Exception, match='[Ss]tale'):
        call('edit', {**args_for(state), 'patch': {'settings': {'output_basename': 'stale'}}})
    undone = call('history', {**args_for(changed), 'action': 'undo'})
    assert window.history.current == before
    redone = call('history', {**args_for(undone), 'action': 'redo'})
    assert window.history.current.settings.output_basename == 'GUI attached'
    state = call()
    frame = call('viewer', {**args_for(state, view=True), 'patch': {'frame': 1}})
    assert window._preview_index == 1 and frame['revision'] == redone['revision']
    wait_preview(window); state = call()
    zoom = call('viewer', {**args_for(state, view=True), 'patch': {'zoom': 'actual'}})
    assert window._viewports[window.preview_area].scale == 1
    with pytest.raises(Exception, match='viewer changed'):
        call('viewer', {**args_for(state, view=True), 'patch': {'zoom': 'fit'}})
    state = call()
    call('viewer', {**args_for(state, view=True), 'patch': {'pan': [12, -8]}})
    # Capture the actual rendered widget, not an unrelated headless frame.
    wait_preview(window); state = call()
    capture = call('capture', {**args_for(state, view=True), 'view': 'source'})
    assert base64.b64decode(capture['png_base64']).startswith(b'\x89PNG\r\n\x1a\n')
    assert capture['width'] > 0 and capture['height'] > 0
    assert window.history.revision == redone['revision']
    state = call()
    other = next(clip['id'] for clip in state['project']['clips'] if clip['id'] != state['viewer']['clip_id'])
    selected = call('viewer', {**args_for(state, view=True), 'patch': {'clip_id': other}})
    assert selected['viewer']['clip_id'] == other and selected['revision'] == state['revision'] + 1
    wait_preview(window); settle()
    state = call()
    timing = call('viewer', {**args_for(state, view=True), 'patch': {'workspace': 'Timing'}})
    assert timing['viewer']['workspace'] == 'Timing'


def test_gui_scope_busy_and_replaced_session_fail_closed(live, tmp_path):
    window, endpoint, call, background = live
    state = call(); before = window.history.current
    restricted = tmp_path / 'restricted'; restricted.mkdir()
    with pytest.raises(PermissionError, match='outside') as denied:
        call(alternate_scope=FileScope([restricted], [restricted]))
    assert str(tmp_path) not in str(denied.value)
    with pytest.raises(Exception, match='outside'):
        call('edit', {**args_for(state), 'patch': {'output_folder': '/outside-gui-scope'}})
    with pytest.raises(Exception, match='GUI control range'):
        call('edit', {**args_for(state), 'patch': {'settings': {'output_fps': 240}}})
    assert window.history.current == before and window.history.revision == state['revision']
    window._rendering = True
    try:
        with pytest.raises(Exception, match='busy'):
            call('history', {**args_for(state), 'action': 'undo'})
    finally:
        window._rendering = False
    # Two included clips: Framing shows its setup page, which still changes the requested view.
    window.tabs['Framing'].set_active(True); settle()
    assert window.workspace.get_visible_child_name() == 'Framing setup'
    with pytest.raises(Exception, match='viewer changed'):
        call('viewer', {**args_for(state, view=True), 'patch': {'frame': 0}})
    window._reset_project(); settle()
    with pytest.raises(Exception, match='session changed'):
        call('edit', {**args_for(state), 'patch': {'settings': {'output_basename': 'old session'}}})


def test_real_cli_and_stdio_mcp_share_open_gui(live, tmp_path):
    pytest.importorskip('mcp.server.lowlevel')
    from mcp import Client, StdioServerParameters
    import anyio
    window, endpoint, call, background = live
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.pop('DISPLAY', None); env.pop('WAYLAND_DISPLAY', None)
    common = ['--socket', endpoint, '--read-root', str(tmp_path), '--write-root', str(tmp_path), '--json']
    def cli(*args):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *args, *common],
                                env=env, cwd=repo, text=True, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)
    state = background(lambda: cli('gui-inspect'))
    patch = tmp_path / 'patch.json'; patch.write_text(json.dumps({'settings': {'output_basename': 'CLI attached'}}))
    changed = background(lambda: cli('gui-edit', '--session', state['session_id'], '--expected-revision', str(state['revision']), '--patch', str(patch)))
    assert window.history.current.settings.output_basename == 'CLI attached'
    server = StdioServerParameters(command=sys.executable, cwd=str(repo), env=env,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(tmp_path), '--write-root', str(tmp_path),
              '--cache-dir', str(tmp_path / 'mcp-cache'), '--gui-socket', endpoint])
    async def protocol():
        with anyio.fail_after(25):
            async with Client(server, mode='auto', read_timeout_seconds=10) as client:
                tools = {tool.name for tool in (await client.list_tools()).tools}
                assert {'gui_inspect','gui_edit','gui_history','gui_viewer','gui_capture'} <= tools
                inspected = await client.call_tool('gui_inspect', {})
                assert not inspected.is_error
                current = inspected.structured_content
                assert current['session_id'] == state['session_id'] and current['revision'] == changed['revision']
                updated = await client.call_tool('gui_edit', {**args_for(current), 'patch': {'settings': {'output_basename': 'MCP attached'}}})
                assert not updated.is_error, updated
                stale = await client.call_tool('gui_history', {**args_for(current), 'action': 'undo'})
                assert stale.is_error
                deadline = time.monotonic() + 10
                while True:
                    ready = await client.call_tool('gui_inspect', {})
                    assert not ready.is_error
                    current = ready.structured_content
                    if current['viewer']['preview_ready']: break
                    assert time.monotonic() < deadline
                    await anyio.sleep(.05)
                captured = await client.call_tool('gui_capture', {**args_for(current, view=True), 'view': 'source'})
                assert not captured.is_error, captured
                assert any(item.type == 'image' for item in captured.content)
                assert 'png_base64' not in captured.structured_content
                return updated.structured_content
    updated = background(lambda: anyio.run(protocol))
    assert window.history.current.settings.output_basename == 'MCP attached'
    assert updated['revision'] == changed['revision'] + 1

    wait_preview(window)
    current = background(lambda: cli('gui-inspect'))
    viewer_patch = tmp_path / 'viewer.json'; viewer_patch.write_text('{"frame": 1}')
    background(lambda: cli('gui-viewer', '--session', current['session_id'],
                          '--expected-revision', str(current['revision']),
                          '--expected-view-revision', current['view_revision'], '--patch', str(viewer_patch)))
    wait_preview(window)
    current = background(lambda: cli('gui-inspect'))
    image = tmp_path / 'viewer.png'
    captured = background(lambda: cli('gui-capture', '--session', current['session_id'],
                          '--expected-revision', str(current['revision']), '--expected-view-revision', current['view_revision'],
                          '--view', 'source', '--destination', str(image)))
    assert image.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
    assert captured['destination'] == str(image) and 'png_base64' not in captured
