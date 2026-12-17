"""One real desktop-to-delivery workflow; run only in the guarded native queue."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

pytest.importorskip('mcp.server.lowlevel')
pytest.importorskip('gi')
import anyio
from mcp import Client, StdioServerParameters

from timelapse_maker.engine import TimingMap
from timelapse_maker.project import load_project
from test_combined import clips
from test_gui_session_integration import args_for
from test_native import native_binary, pixels
from test_relink_ui import Gdk, settle, window_for_test

pytestmark = pytest.mark.skipif(
    not os.environ.get('PTM_TEST_RENDERER') or Gdk.Display.get_default() is None,
    reason='requires guarded native worker and real GTK display')


@pytest.fixture
def desktop(tmp_path, monkeypatch, native_binary):
    # Start empty: import itself is part of the real MCP acceptance path.
    with tempfile.TemporaryDirectory(prefix='ptm-m6-') as private:
        endpoint = str(Path(private) / 'desktop.sock')
        monkeypatch.setenv('TIMELAPSE_GUI_SOCKET', endpoint)
        monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
        monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(tmp_path)]))
        monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
        window = window_for_test(full=True)
        pool = ThreadPoolExecutor(max_workers=1)

        def background(callback):
            future = pool.submit(callback)
            deadline = time.monotonic() + 85
            while not future.done():
                assert time.monotonic() < deadline, 'M6 desktop workflow timed out'
                settle()
            return future.result()

        try:
            yield window, endpoint, background
        finally:
            window._stop_background_work(); window.destroy(); settle()
            pool.shutdown(wait=True)
        assert not Path(endpoint).exists()


def test_real_gui_mcp_import_edit_reopen_relink_and_three_adapter_rgb16_export(
        desktop, clips, tmp_path):
    np = pytest.importorskip('numpy')
    window, endpoint, background = desktop
    repo = Path(__file__).resolve().parents[1]
    source = clips[0].directory
    replacement = tmp_path / 'replacement'
    shutil.copytree(source, replacement)
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest()
              for sequence in clips for path in sequence.frames}
    saved_path = tmp_path / 'workflow.tlmaker'
    gui_output = tmp_path / 'gui-output'
    gui_output.mkdir()
    env = dict(os.environ)
    for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'TIMELAPSE_GUI_SOCKET'):
        env.pop(name, None)
    env['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), env.get('PYTHONPATH'))))
    sdk_env = {key: value for key, value in env.items()
               if key.startswith('TIMELAPSE_') or key in {
                   'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                   'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME', 'DBUS_SESSION_BUS_ADDRESS'}}

    def server(label, attached=False):
        args = ['-m', 'timelapse_maker', 'mcp', '--read-root', str(tmp_path),
                '--write-root', str(tmp_path), '--cache-dir', str(tmp_path / f'{label}-cache')]
        if attached:
            args += ['--gui-socket', endpoint]
        return StdioServerParameters(command=sys.executable, cwd=str(repo), env=sdk_env, args=args)

    async def call(client, name, **arguments):
        result = await client.call_tool(name, arguments)
        assert not result.is_error, (name, result)
        return result.structured_content

    async def attached_workflow():
        with anyio.fail_after(70):
            async with Client(server('attached', True), mode='auto', read_timeout_seconds=15) as client:
                async def current():
                    return await call(client, 'gui_inspect')

                async def operation(tool, **arguments):
                    state = await current()
                    result = await call(client, tool, **args_for(state), **arguments)
                    with anyio.fail_after(25):
                        while result['state'] == 'running':
                            await anyio.sleep(.02)
                            result = await call(client, 'gui_operation', operation_id=result['id'])
                    assert result['state'] == 'succeeded', result
                    return result['result']

                await operation('gui_file', action='import', path=str(source))
                imported = await current()
                ids = [clip['id'] for clip in imported['project']['clips']]
                assert len(ids) == 2
                assert all(clip['frame_count'] == 9 for clip in imported['project']['clips'])
                expected_edits = {}
                for index, identifier in enumerate(ids):
                    state = await current()
                    patch = {
                        'clip': identifier,
                        'crop': {'crop_enabled': True, 'crop_x': 2 + index * 6,
                                 'crop_y': 4 + index * 2, 'crop_width': 80, 'crop_height': 48},
                        'timing': {'trim_start': 1 + index, 'trim_end': 7 + index,
                                   'retime_enabled': True, 'retime_speed': 2 if index == 0 else .5,
                                   'hold_seconds': .25, 'deflicker_enabled': True,
                                   'deflicker_window': 5 if index == 0 else 3,
                                   'deflicker_strength': .5 if index == 0 else 1},
                    }
                    expected_edits[identifier] = {**patch['crop'], **patch['timing']}
                    await call(client, 'gui_edit', **args_for(state), patch=patch)
                state = await current()
                edited = await call(client, 'gui_edit', **args_for(state), patch={
                    'select': list(reversed(ids)), 'combine_sequences': True,
                    'output_folder': str(gui_output),
                    'settings': {'codec_id': 'ffv1_mkv', 'input_fps': 24, 'output_fps': 24}})
                await operation('gui_file', action='save', path=str(saved_path))
                original = load_project(saved_path)
                assert edited['project']['project'] == json.loads(json.dumps(asdict(original)))
                for clip in original.clips:
                    settings = asdict(original.settings_for(clip.reference))
                    assert all(settings[key] == value for key, value in expected_edits[clip.id].items())
                await operation('gui_file', action='new')
                await operation('gui_file', action='open', path=str(saved_path))
                reopened = await current()
                assert reopened['session_id'] != imported['session_id']
                assert reopened['project']['path'] == str(saved_path) and not reopened['dirty']
                assert reopened['project']['project'] == edited['project']['project']

                report = await operation('gui_file', action='relink_review',
                                         path=str(replacement), review={'old_path': str(source)})
                choices = {clip['clip_id']: next(candidate['directory'] for candidate in clip['candidates']
                           if candidate['status'] == 'complete') for clip in report['clips']}
                assert set(choices) == set(ids)
                await operation('gui_file', action='relink', review=report, choices=choices)
                await operation('gui_file', action='save')
                recovered = load_project(saved_path)
                assert recovered.input_folder == str(replacement)
                assert [clip.id for clip in recovered.clips] == ids
                assert [ref.prefix for ref in recovered.selected_sequences] == ['B', 'A']
                assert recovered.combine_sequences
                for old, new in zip(original.clips, recovered.clips):
                    assert new.reference.directory == str(replacement)
                    assert recovered.settings_for(new.reference) == original.settings_for(old.reference)
                await operation('gui_file', action='new')
                await operation('gui_file', action='open', path=str(saved_path))
                reopened = await current()
                assert reopened['project']['project'] == json.loads(json.dumps(asdict(recovered)))
                assert reopened['project']['path'] == str(saved_path) and not reopened['dirty']
                assert all(clip['available'] for clip in reopened['project']['clips'])
                exported = await operation('gui_export', action='start')
                assert exported['success'] and not exported['cancelled']
                return recovered, exported['completed']

    saved, gui_paths = background(lambda: anyio.run(attached_workflow))
    assert window.history.current == window.saved_project == saved
    assert window.project_path == saved_path and not window._playing and not window._rendering
    saved_bytes = saved_path.read_bytes()

    def cli_render():
        result = subprocess.run([
            sys.executable, '-m', 'timelapse_maker', 'render', str(saved_path),
            '--output', str(tmp_path / 'cli-output'), '--cache-dir', str(tmp_path / 'cli-cache'), '--json'],
            env=env, cwd=repo, capture_output=True, text=True, timeout=25)
        assert result.returncode == 0, result.stdout + result.stderr
        rendered = json.loads(result.stdout)
        assert rendered['success'] and not rendered['cancelled']
        return rendered['completed']

    cli_paths = background(cli_render)

    async def headless_render():
        with anyio.fail_after(30):
            async with Client(server('headless'), mode='auto', read_timeout_seconds=15) as client:
                opened = await call(client, 'project_open', path=str(saved_path))
                assert opened['project'] == json.loads(json.dumps(asdict(saved)))
                job = await call(client, 'render_start', **args_for(opened),
                                 output_folder=str(tmp_path / 'mcp-output'))
                while job['state'] == 'running':
                    await anyio.sleep(.02)
                    job = await call(client, 'job_status', job_id=job['id'])
                assert job['state'] == 'succeeded', job
                assert job['result']['success'] and not job['result']['cancelled']
                return job['result']['completed']

    mcp_paths = background(lambda: anyio.run(headless_render))
    assert len(gui_paths) == len(cli_paths) == len(mcp_paths) == 1
    decoded = background(lambda: [pixels(path, 80, 48) for path in (gui_paths + cli_paths + mcp_paths)])
    timing = [TimingMap(saved.settings_for(ref), 9) for ref in saved.selected_sequences]
    assert len(decoded[0]) == sum(item.output_frames for item in timing)
    assert all(np.array_equal(decoded[0], frames) for frames in decoded[1:])
    assert np.any(decoded[0] % 256), 'Decoded export must retain more than eight bits'
    boundary = 0
    for item in timing:
        end = boundary + item.output_frames
        assert item.hold_frames == 6
        assert np.all(decoded[0][end - item.hold_frames:end] == decoded[0][end - item.hold_frames - 1])
        boundary = end
    assert not np.array_equal(decoded[0][0], decoded[0][timing[0].output_frames])
    assert saved_path.read_bytes() == saved_bytes and load_project(saved_path) == saved
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in hashes} == hashes
    assert not list(tmp_path.rglob('.ptm-job-*'))
