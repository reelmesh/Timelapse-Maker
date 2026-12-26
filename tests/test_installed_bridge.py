"""Targeted installed-payload gate; opt in only inside the guarded Flatpak."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'), reason='installed qualification only')


def test_installed_sdk_gui_and_external_cli(tmp_path, monkeypatch):
    import anyio
    import mcp
    from mcp import Client, StdioServerParameters
    import timelapse_maker.app as app
    from timelapse_maker import native
    from timelapse_maker._storage import atomic_write_bytes
    from test_relink_ui import settle, window_for_test
    from test_gui_session_integration import args_for

    assert Path(app.__file__).resolve().is_relative_to('/app/')
    assert Path(mcp.__file__).resolve().is_relative_to('/app/')
    assert native.native_executable() == Path('/app/bin/timelapse-render')
    assert not os.environ.get('GSETTINGS_SCHEMA_DIR') and os.environ['GSETTINGS_BACKEND'] == 'keyfile'
    assert app.Gdk.Display.get_default() is not None
    endpoint = Path(os.environ['PTM_INSTALLED_SOCKET'])
    marker = Path(os.environ['PTM_INSTALLED_CHECK'])
    assert endpoint.is_absolute() and marker.is_absolute()
    assert not marker.exists() and not marker.with_suffix('.checked').exists()
    monkeypatch.setenv('TIMELAPSE_GUI_SOCKET', str(endpoint))
    monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
    monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(tmp_path)]))
    env = {k: v for k, v in os.environ.items() if k not in ('PYTHONPATH', 'TIMELAPSE_GUI_SOCKET')}
    assert 'PYTHONPATH' not in env
    source = tmp_path / 'photos'; source.mkdir()
    from gi.repository import GdkPixbuf
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 96, 64)
    pixbuf.fill(0x5577AAFF)
    for prefix in ('A', 'B'):
        for i in range(2):
            pixbuf.savev(str(source / f'{prefix}{i:03}.png'), 'png', [], [])
    originals = {path.name: path.read_bytes() for path in source.iterdir()}
    saved = tmp_path / 'installed.tlmaker'
    shadow = tmp_path / 'timelapse_maker'; shadow.mkdir()
    (shadow / '__init__.py').write_text("raise RuntimeError('working directory shadowed installed app')")
    launch = subprocess.run(['/app/bin/timelapse-maker', 'delivery-profiles', '--json'],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert launch.returncode == 0, launch.stderr
    assert any(row['id'] == 'h265_10bit_mp4' for row in json.loads(launch.stdout)['profiles'])
    camera, lens = 'Panasonic DMC-G7', 'Lumix G 14mm f/2.5 Asph.'
    catalog = subprocess.run(['/app/bin/timelapse-maker', 'lens-catalog', '--camera', camera, '--json'],
                             env=env, cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert catalog.returncode == 0, catalog.stderr
    assert lens in json.loads(catalog.stdout)['lenses']

    async def workflow():
        params = StdioServerParameters(command='/app/bin/timelapse-maker', args=[
            'mcp', '--read-root', str(tmp_path), '--write-root', str(tmp_path),
            '--cache-dir', str(tmp_path / 'cache'), '--gui-socket', str(endpoint)], env=env, cwd='/tmp')
        async with Client(params, mode='auto', read_timeout_seconds=15) as client:
            async def call(name, **args):
                result = await client.call_tool(name, args)
                assert not result.is_error, (name, result)
                return result.structured_content
            async def file(action, path):
                state = await call('gui_inspect')
                op = await call('gui_file', **args_for(state), action=action, path=str(path))
                with anyio.fail_after(20):
                    while op['state'] == 'running':
                        await anyio.sleep(.02)
                        op = await call('gui_operation', operation_id=op['id'])
                assert op['state'] == 'succeeded', op
            await file('import', source)
            state = await call('gui_inspect')
            assert len(state['project']['clips']) == 2
            source_id, target_id = [clip['id'] for clip in state['project']['clips']]
            edited = await call('gui_edit', **args_for(state), patch={
                'settings': {'codec_id': 'h265_10bit_mp4'}, 'select': [source_id, target_id],
                'clip': source_id, 'crop': {'crop_enabled': True, 'crop_width': 48, 'crop_height': 32}})
            stale = await client.call_tool('gui_edit', {**args_for(state), 'patch': {'settings': {'crf': 18}}})
            assert stale.is_error
            transfer = {'framing_transfer': {'source': source_id, 'targets': [target_id], 'tools': ['crop']}}
            copied = await call('gui_edit', **args_for(edited), patch=transfer)
            assert copied['revision'] == edited['revision'] + 1
            crops = copied['project']['project']['crops']
            assert len(crops) == 2
            assert all(value['crop_enabled'] and value['crop_width'] == 48 and value['crop_height'] == 32
                       for _reference, value in crops)
            stale = await client.call_tool('gui_edit', {**args_for(edited), 'patch': transfer})
            assert stale.is_error
            undone = await call('gui_history', **args_for(copied), action='undo')
            assert len(undone['project']['project']['crops']) == 1
            edited = await call('gui_history', **args_for(undone), action='redo')
            assert edited['project']['project']['crops'] == crops
            await file('save', saved)
            state = await call('gui_inspect')
            assert not state['dirty'] and state['revision'] == edited['revision']

            def check_saved(snapshot):
                clips = snapshot['clips']
                assert [clip['id'] for clip in clips] == [source_id, target_id]
                assert all(clip['selected'] and clip['available'] and clip['frame_count'] == 2 for clip in clips)
                project = snapshot['project']
                assert project['settings']['codec_id'] == 'h265_10bit_mp4'
                assert project['selected_sequences'] == [clip['reference'] for clip in clips]
                assert project['crops'] == crops

            check_saved(state['project'])
            discovered = await call('lens_catalog', camera=camera)
            assert discovered == json.loads(catalog.stdout)
            opened = await call('project_open', path=str(saved))
            check_saved(opened)
            inspected = await call('frame_inspect', session_id=opened['session_id'],
                expected_revision=opened['revision'], clip_id=source_id,
                lens_selection={'camera': camera, 'lens': lens, 'focal': 14})
            chosen = inspected['selected_lens_profile']
            assert chosen['camera'] == camera and chosen['lens'] == lens
            assert chosen['selection'] == 'manual' and chosen['geometry'] == 'center_crop'
            assert chosen['size'] == [96, 64]
            assert inspected['revision'] == opened['revision']
            await call('project_close', session_id=opened['session_id'])
            # A missing directory would fail inside the client, before the GUI gets the request.
            unrelated = tmp_path / 'unrelated'
            unrelated.mkdir()
            def gui_inspect(root):
                return subprocess.run(['/app/bin/timelapse-maker', 'gui-inspect', '--socket', str(endpoint),
                    '--write-root', str(root), '--json'], env=env, cwd=tmp_path, capture_output=True,
                    text=True, timeout=10)
            denied = gui_inspect(unrelated)
            assert denied.returncode == 1 and json.loads(denied.stdout)['error']['type'] == 'PermissionError'
            installed = gui_inspect(tmp_path)
            assert installed.returncode == 0, installed.stderr
            attached = json.loads(installed.stdout)
            assert attached['session_id'] == state['session_id'] and attached['revision'] == state['revision']
            check_saved(attached['project'])
            # The harness also connects from outside the sandbox with a separate host client.
            manifest = {'socket': str(endpoint), 'root': str(tmp_path), 'session_id': state['session_id']}
            atomic_write_bytes(marker, json.dumps(manifest).encode(), overwrite=False)
            with anyio.fail_after(30):
                while not marker.with_suffix('.checked').exists():
                    await anyio.sleep(.05)
            external = json.loads(marker.with_suffix('.checked').read_text())
            assert external['session_id'] == state['session_id']
            assert external['revision'] == state['revision'] and not external['dirty']
            assert external['project']['path'] == str(saved)
            check_saved(external['project'])
            headless = subprocess.run(['/app/bin/timelapse-maker', 'inspect', str(saved), '--json'], env=env, cwd='/tmp', capture_output=True, text=True, timeout=10)
            assert headless.returncode == 0, headless.stderr
            check_saved(json.loads(headless.stdout))
    window = window_for_test(full=True)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(anyio.run, workflow)
            deadline = time.monotonic() + 65
            while not future.done():
                assert time.monotonic() < deadline
                settle()
            future.result()
    finally:
        window._stop_background_work(); window.destroy(); settle()
    assert not endpoint.exists()
    assert {path.name: path.read_bytes() for path in source.iterdir()} == originals
