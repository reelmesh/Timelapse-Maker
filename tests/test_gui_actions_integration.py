"""Guarded GUI file/playback/export actions over the existing local bridge."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from test_gui_session_integration import live, args_for
from test_native import native_binary
from test_relink_ui import settle
from test_workspace import wait_preview


def file_args(state, action, path=None, **kwargs):
    return {**args_for(state), 'action': action, 'path': str(path) if path else None,
            'overwrite': False, 'discard': False, 'review': None, 'choices': None, **kwargs}


def finished(call, operation):
    deadline = time.monotonic() + 25
    while operation['state'] == 'running':
        assert time.monotonic() < deadline
        operation = call('operation', {'operation_id': operation['id']})
    return operation


def test_gui_files_save_new_open_import_and_conflicts(live, tmp_path):
    from timelapse_maker.project import load_project
    window, endpoint, call, background = live
    path = tmp_path / 'saved.tlmaker'
    initial = call()
    with pytest.raises(ValueError, match='unsaved'):
        call('file', file_args(initial, 'new'))
    saved = finished(call, call('file', file_args(initial, 'save', path)))
    assert saved['state'] == 'succeeded', saved
    original = load_project(path)
    assert window.project_path == path and window.saved_project == window.history.current
    new = finished(call, call('file', file_args(call(), 'new')))
    assert new['state'] == 'succeeded' and window.history.session_id != initial['session_id']
    opened = finished(call, call('file', file_args(call(), 'open', path)))
    assert opened['state'] == 'succeeded', opened
    wait_preview(window)
    assert window.history.current == original
    # Snapshot conflicts preserve the current GUI binding and external contents.
    path.write_text('external writer changed this file')
    failed = finished(call, call('file', file_args(call(), 'save')))
    assert failed['state'] == 'failed' and 'changed on disk' in failed['result']['message']
    assert path.read_text() == 'external writer changed this file'
    assert window.project_path == path
    denied = tmp_path / 'denied.tlmaker'; denied.write_text('unrelated')
    with pytest.raises(FileExistsError):
        call('file', file_args(call(), 'save', denied))
    assert denied.read_text() == 'unrelated'
    scope_bad = tmp_path / 'outside-project.tlmaker'
    from timelapse_maker.project import save_project
    save_project(replace(original, input_folder='/outside-gui-scope'), scope_bad)
    before = window.history.current
    bad = finished(call, call('file', file_args(call(), 'open', scope_bad)))
    assert bad['state'] == 'failed' and 'outside' in bad['result']['message']
    assert window.history.current == before and window.project_path == path
    alternate = tmp_path / 'other-photos'; alternate.mkdir()
    for photo in (tmp_path / 'photos').glob('*.png'): shutil.copyfile(photo, alternate / photo.name)
    with pytest.raises(ValueError, match='discard=true'):
        call('file', file_args(call(), 'import', alternate))
    assert window.history.current == before and window.project_path == path
    imported = finished(call, call('file', file_args(call(), 'import', alternate, discard=True)))
    assert imported['state'] == 'succeeded', imported
    assert window.history.current.input_folder == str(alternate)
    assert window.project_path == path and call()['dirty']


def test_gui_verified_relink_and_stale_file_completion(live, tmp_path, monkeypatch):
    window, endpoint, call, background = live
    source = tmp_path / 'photos'; replacement = tmp_path / 'replacement'
    shutil.copytree(source, replacement)
    reviewed = finished(call, call('file', file_args(call(), 'relink_review', replacement, review={'old_path': str(source)})))
    assert reviewed['state'] == 'succeeded', reviewed
    report = reviewed['result']
    choices = {clip['clip_id']: next(candidate['directory'] for candidate in clip['candidates'] if candidate['status'] == 'complete')
               for clip in report['clips']}
    previous = window.history.current
    applied = finished(call, call('file', file_args(call(), 'relink', review=report, choices=choices)))
    assert applied['state'] == 'succeeded', applied
    assert window.history.current.input_folder == str(replacement)
    assert window.history.undo() == previous
    window._apply_project(previous); wait_preview(window)
    # A human edit before a worker result applies must win.
    from threading import Event
    from timelapse_maker import app
    entered, release = Event(), Event()
    original_scan = app.scan_project
    def delayed(*args, **kwargs):
        entered.set(); assert release.wait(5)
        return original_scan(*args, **kwargs)
    monkeypatch.setattr(app, 'scan_project', delayed)
    saved = tmp_path / 'open.tlmaker'
    from timelapse_maker.project import save_project
    save_project(previous, saved)
    operation = call('file', file_args(call(), 'open', saved, discard=True))
    assert entered.wait(1)
    changed = replace(window.history.current, settings=replace(window.history.current.settings, output_basename='human'))
    window.history.commit(changed)
    release.set()
    operation = finished(call, operation)
    assert operation['state'] == 'failed' and window.history.current == changed


@pytest.mark.parametrize('format,mode', [('tiff', 'retained'), ('apng', 'ticks')])
def test_live_export_uses_active_photo_output_and_never_merges(native_binary, live, tmp_path, format, mode):
    window, _, call, _ = live
    target = tmp_path / 'Pictures'
    call('edit', {**args_for(call()), 'patch': {'output_folder': str(target)}})
    call('edit', {**args_for(call()), 'patch': {
        'variant': dict(action='configure', kind='photos', format=format, mode=mode)}})
    wait_preview(window)
    result = finished(call, call('export', {**args_for(call()), 'action': 'start', 'overwrite': False}))
    assert result['state'] == 'succeeded', result
    assert list(map(Path, result['result']['completed'])) == [target]
    manifest = json.loads((target / 'manifest.json').read_text())
    assert (manifest['format'], manifest['mode'], manifest['count']) == (format, mode, 4)
    assert manifest['files'] == (2 if format == 'apng' else 4)
    assert not window._playing
    with pytest.raises(ValueError, match='new folder'):
        call('export', {**args_for(call()), 'action': 'start', 'overwrite': True})


def test_gui_playback_export_cancel_and_native_outputs(live, tmp_path):
    window, endpoint, call, background = live
    output = tmp_path / 'outputs'; output.mkdir()
    call('edit', {**args_for(call()), 'patch': {'output_folder': str(output), 'settings': {'codec_id': 'ffv1_mkv'}}})
    wait_preview(window); settle()
    playing = call('playback', {**args_for(call()), 'action': 'start'})
    assert window.play_button.get_active()
    stopped = call('playback', {**args_for(call()), 'action': 'stop'})
    assert not stopped['viewer']['playing'] and not window.play_button.get_active()
    # Export admission must stop/release playback and never resume it.
    wait_preview(window)
    call('playback', {**args_for(call()), 'action': 'start'})
    operation = call('export', {**args_for(call()), 'action': 'start', 'overwrite': False})
    assert operation['state'] == 'running' and not window.play_button.get_active()
    operation = finished(call, operation)
    assert operation['state'] == 'succeeded', operation
    paths = list(map(Path, operation['result']['completed']))
    assert len(paths) == 2 and all(path.is_file() for path in paths)
    for path in paths:
        probe = subprocess.run(['ffprobe','-v','error','-count_frames','-show_entries','stream=nb_read_frames', '-of','json',str(path)],
                               capture_output=True, text=True, timeout=10, check=True)
        assert int(json.loads(probe.stdout)['streams'][0]['nb_read_frames']) == 2
    assert not window._playing
    with pytest.raises(FileExistsError):
        call('export', {**args_for(call()), 'action': 'start', 'overwrite': False})
    call('edit', {**args_for(call()), 'patch': {'combine_sequences': True}})
    combined = finished(call, call('export', {**args_for(call()), 'action': 'start', 'overwrite': False}))
    assert combined['state'] == 'succeeded', combined
    combined_path, = map(Path, combined['result']['completed'])
    probe = subprocess.run(['ffprobe','-v','error','-count_frames','-show_entries','stream=nb_read_frames', '-of','json',str(combined_path)],
                           capture_output=True, text=True, timeout=10, check=True)
    assert int(json.loads(probe.stdout)['streams'][0]['nb_read_frames']) == 4
    paths.append(combined_path)
    before = {path: path.read_bytes() for path in paths}
    # Hold admission on an existing cleanup condition, then exercise queued cancellation.
    window._playback_closing += 1
    try:
        operation = call('export', {**args_for(call()), 'action': 'start', 'overwrite': True})
        cancelled = call('export', {**args_for(call()), 'action': 'cancel', 'overwrite': False})
        assert cancelled['state'] == 'cancelled', cancelled
    finally:
        window._playback_closing -= 1
    assert all(path.read_bytes() == data for path, data in before.items())
    assert not window._playing and not window._rendering
    # Cancellation also reaches an export started by the human's GUI action.
    window._playback_closing += 1
    try:
        window._render_selected(overwrite=True)
        cancelled = call('export', {**args_for(call()), 'action': 'cancel', 'overwrite': False})
        assert cancelled['state'] == 'cancelled'
    finally:
        window._playback_closing -= 1
    assert all(path.read_bytes() == data for path, data in before.items())


def test_cli_and_real_mcp_file_and_operation_tools(live, tmp_path):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio, os
    from mcp import Client, StdioServerParameters
    window, endpoint, call, background = live
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ); env.pop('DISPLAY', None); env.pop('WAYLAND_DISPLAY', None)
    state = call(); path = tmp_path / 'cli.tlmaker'
    def cli_save():
        result = subprocess.run([sys.executable,'-m','timelapse_maker','gui-file','--action','save', '--path',str(path),
            '--session',state['session_id'],'--expected-revision',str(state['revision']), '--socket',endpoint,
            '--write-root',str(tmp_path),'--json'], cwd=repo, env=env, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)
    saved = finished(call, background(cli_save))
    assert saved['state'] == 'succeeded' and path.is_file()
    server = StdioServerParameters(command=sys.executable,cwd=str(repo),env=env,args=['-m','timelapse_maker','mcp',
        '--gui-socket',endpoint,'--write-root',str(tmp_path),'--cache-dir',str(tmp_path/'mcp-cache')])
    async def protocol():
        with anyio.fail_after(20):
            async with Client(server,mode='auto',read_timeout_seconds=10) as client:
                listed = {tool.name for tool in (await client.list_tools()).tools}
                assert {'gui_file','gui_playback','gui_export','gui_operation'} <= listed
                inspected = await client.call_tool('gui_inspect',{})
                args = args_for(inspected.structured_content)
                new = await client.call_tool('gui_file',{**args,'action':'new'})
                assert not new.is_error, new
                polled = await client.call_tool('gui_operation',{'operation_id':new.structured_content['id']})
                assert not polled.is_error and polled.structured_content['state']=='succeeded'
                stale = await client.call_tool('gui_file',{**args,'action':'open','path':str(path)})
                assert stale.is_error
    background(lambda:anyio.run(protocol))
    assert window.project_path is None


def test_operation_scope_follows_opened_offline_project(live, tmp_path):
    from timelapse_maker.access import FileScope
    from timelapse_maker.project import Project, save_project
    window, endpoint, call, background = live
    finished(call, call('file', file_args(call(), 'new', discard=True)))
    records = tmp_path / 'records'; records.mkdir()
    path = records / 'offline.tlmaker'
    save_project(Project(input_folder=str(tmp_path / 'offline-source')), path)
    opened = finished(call, call('file', file_args(call(), 'open', path)))
    assert opened['state'] == 'succeeded', opened
    with pytest.raises(PermissionError, match='outside') as denied:
        call('operation', {'operation_id': opened['id']}, alternate_scope=FileScope([], [records]))
    assert 'offline-source' not in str(denied.value)
