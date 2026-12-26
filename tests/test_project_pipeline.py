"""One shoot across actual GTK, CLI and stdio MCP. Use the guarded GUI queue."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip('gi')
pytest.importorskip('mcp.server.lowlevel')
import anyio
import mcp
from mcp import Client, StdioServerParameters

from timelapse_maker import _storage, app
from timelapse_maker.app import Gdk, GdkPixbuf, Gio, _ScanRequest
from timelapse_maker.project import load_project
from timelapse_maker.versions import list_versions
from test_m3_viewer import snapshot, until
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview


@contextmanager
def _studio():
    window = window_for_test(full=True)
    try:
        yield window
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def _screen(window, name):
    if folder := os.environ.get('PTM_PROJECT_SCREENSHOTS'):
        settle()
        snapshot(window, Path(folder) / (name + '.png'))


def _photos(folder, prefix, indices):
    folder.mkdir(exist_ok=True)
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for index in indices:
        image.fill((0x115580ff if prefix == 'A' else 0x662220ff) + 0x11000000 * index)
        image.savev(str(folder / f'{prefix}{index:03d}.png'), 'png', [], [])


def _hashes(*folders):
    return {f.name: hashlib.sha256(f.read_bytes()).digest() for root in folders for f in root.rglob('*.png')}


def _interrupted_edit(first, second, path, monkeypatch):
    with _studio() as w:
        w._drop_folder(None, Gio.File.new_for_path(str(first)), 0, 0)
        wait_preview(w)
        w.review.emit('clicked')
        w.lookup_action('duplicate-edit').activate(None)
        wait_preview(w)
        original, duplicate = w.history.current.selected_sequences
        assert duplicate.source_ref == original and duplicate.instance_id
        w._drop_folder(None, Gio.File.new_for_path(str(second)), 0, 0)
        settle()
        prompt = w.get_visible_dialog()
        assert prompt.get_default_response() == 'cancel' and prompt.has_response('add')
        prompt.emit('response', 'add')
        prompt.force_close()
        wait_preview(w)
        w.review.emit('clicked')
        last = w.history.current.selected_sequences[-1]
        w._move_sequence(last, -1)
        w.sequence_selection.set_selected(w._sequence_indices[duplicate])
        wait_preview(w)
        w._write_project(path)
        wait_io(w)
        saved = load_project(path)
        assert saved == w.saved_project and not saved.combine_sequences
        assert saved.selected_sequences == (original, last, duplicate)
        order = [w.history.clip_id(ref) for ref in saved.selected_sequences]
        before = path.read_bytes()
        w.preview_slider.set_value(1)
        wait_preview(w)
        assert w._toggle_marker()
        assert w.history.current.markers_for(duplicate) == (1,)
        assert not w.history.current.markers_for(original)
        w.versions.autosave()
        until(lambda: w.versions._pending is None)
        recovery, = [v for v in list_versions(path, recovery=True) if v.kind == 'recovery']
        assert recovery.read() == w.history.current

        # Interrupt only the project rename, after writing and syncing the new bytes.
        publish = _storage.publish_file
        staged = []
        def interrupt(temporary, destination, **kwargs):
            if destination == path:
                staged.append(Path(temporary))
                raise InterruptedError('Interrupted before project publication')
            return publish(temporary, destination, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(_storage, 'publish_file', interrupt)
            w.lookup_action('save-project').activate(None)
            wait_io(w)
        assert len(staged) == 1 and not staged[0].exists()
        assert path.read_bytes() == before and w.saved_project == saved != w.history.current
        return recovery, order


def _recover_offline(path, copy, recovery, monkeypatch):
    with _studio() as w:
        w._request_scan(_ScanRequest('open', path=path))
        wait_io(w)
        until(lambda: w.versions.prompt is not None)
        w.versions.prompt.force_close()  # Later. The recovery stays available from History.
        settle()
        missing = w.get_visible_dialog()
        assert missing.get_default_response() == 'ok'
        missing.force_close()
        w.tabs['Import'].set_active(True)
        settle()
        offline = w.history.current.selected_sequences[1]
        assert w.offline_clips.rows == ((offline, True),)
        assert [s.frame_count for s in w.sequences] == [4, 4]
        _screen(w, 'media-offline')
        w.lookup_action('versions').activate(None)
        dialog = w.versions.dialog
        until(lambda: recovery in dialog.items)
        dialog.selection.set_selected(dialog.items.index(recovery))
        until(dialog.restore.get_sensitive)
        assert 'Save As' in dialog.restore.get_label()
        _screen(w, 'recovery-conflict')

        # Supply only the file portal's choice. Keep the dialog, restore, disk write and cleanup real.
        target = Gio.File.new_for_path(str(copy))
        chooser = SimpleNamespace(save_finish=lambda _: target)
        monkeypatch.setattr(app.Gtk.FileDialog, 'save', lambda _dialog, _parent, _cancel, reply: reply(chooser, None))
        dialog.restore.emit('clicked')
        until(lambda: w.project_path == copy and not w._saving)
        until(lambda: not recovery.path.exists())
        assert w.saved_project == load_project(copy)
        assert w.saved_project.notes == '' and w.saved_project.markers_for(w.saved_project.selected_sequences[2]) == (1,)
        assert w.offline_clips.rows == ((offline, True),)


async def _resume(server, copy, review, old_folder, new_folder, order):
    first, other, duplicate = order
    with anyio.fail_after(45):
        async with Client(server, mode='auto', read_timeout_seconds=15) as client:
            async def call(tool, state=None, **args):
                if state:
                    args.update(session_id=state['session_id'], expected_revision=state['revision'])
                result = await client.call_tool(tool, args)
                assert not result.is_error, result
                return result.structured_content

            opened = await call('project_open', path=str(copy))
            rows = {r['id']: r for r in opened['clips']}
            assert rows[duplicate]['source_id'] == first and rows[duplicate]['markers'] == [1]
            assert rows[first]['markers'] == [] and rows[first]['frame_count'] == rows[duplicate]['frame_count'] == 4
            assert not rows[other]['available'] and rows[other]['selected']
            assert (await call('project_sources_review', opened))['review'] == review
            extended = await call('project_extend_sources', opened, review=review, clip_ids=[first])
            assert {r['id']: r['frame_count'] for r in extended['clips']} == {first: 6, other: None, duplicate: 6}
            receipt = await call('project_relink_review', extended, old_path=str(old_folder), new_path=str(new_folder))
            linked = await call('project_relink', extended, review=receipt['review'], choices={other: str(new_folder)})
            assert all(row['available'] for row in linked['clips'])
            previous = await call('project_history', linked, action='undo')
            assert previous['clips'] == extended['clips']
            linked = await call('project_history', previous, action='redo')
            await call('project_version', linked, action='snapshot', name='Reconnected')
            edited = await call('project_edit', linked, patch={
                'combine_sequences': True, 'clip': duplicate, 'timing': {'trim_end': 2}})
            await call('project_save', edited)
            await call('project_close', session_id=edited['session_id'])
            reopened = await call('project_open', path=str(copy))
            timeline = await call('timeline_inspect', reopened, output_frame=9)
            assert [s['clip_id'] for s in timeline['spans']] == order
            assert [s['moving_frames'] for s in timeline['spans']] == [6, 3, 3]
            assert timeline['position']['clip_id'] == duplicate and timeline['position']['source_index'] == 0
            # Persist the redo stack for an independent terminal process.
            undone = await call('project_history', reopened, action='undo')
            assert not undone['project']['combine_sequences']
            await call('project_save', undone)
            return timeline


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')
def test_project_pipeline(tmp_path, monkeypatch):
    if shutil.disk_usage(tmp_path).free < _storage.OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Keep the output reserve free during synthetic packaging.')
    monkeypatch.setenv('GSETTINGS_BACKEND', 'memory')
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.delenv('TIMELAPSE_GUI_SOCKET', raising=False)
    installed = Path(app.__file__).resolve().is_relative_to('/app')
    # Source and installed jobs both run in the sandbox. Only the installed job
    # selects the /app worker and removes the checkout from the Python path.
    if installed or os.environ.get('PTM_TEST_RENDERER', '').startswith('/app/'):
        assert installed and Path(mcp.__file__).resolve().is_relative_to('/app')
    command = ['/app/bin/timelapse-maker'] if installed else [sys.executable, '-m', 'timelapse_maker']
    cwd = tmp_path if installed else Path(app.__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if k not in ('DISPLAY', 'WAYLAND_DISPLAY')}
    if installed:
        env.pop('PYTHONPATH', None)
    def cli(*arguments):
        result = subprocess.run([*command, *map(str, arguments), '--json'], cwd=cwd, env=env,
                                text=True, capture_output=True, timeout=20)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)

    first, second = tmp_path / 'dawn', tmp_path / 'night'
    path, copy = tmp_path / 'shoot.tlmaker', tmp_path / 'recovered.tlmaker'
    _photos(first, 'A', range(4))
    _photos(second, 'B', range(3))
    originals = _hashes(first, second)
    recovery, order = _interrupted_edit(first, second, path, monkeypatch)
    assert _hashes(first, second) == originals
    patch = tmp_path / 'notes.json'
    patch.write_text(json.dumps({'notes': 'Another editor saved this version'}))
    cli('edit', path, '--patch', patch)
    competing = path.read_bytes()
    _photos(first, 'A', range(4, 6))
    originals.update({name: digest for name, digest in _hashes(first).items() if name not in originals})
    moved = second.rename(tmp_path / 'archive')
    _recover_offline(path, copy, recovery, monkeypatch)
    report = cli('review-sources', copy)
    changes = {r['clip_id']: r for r in report['clips']}
    assert changes[order[0]]['appended'] == 2 and changes[order[1]]['status'] == 'offline'
    server = StdioServerParameters(command=command[0], args=[*command[1:], 'mcp', '--write-root', str(tmp_path),
        '--cache-dir', str(tmp_path / 'jobs')], env=env, cwd=str(cwd))
    timeline = anyio.run(_resume, server, copy, report, second, moved, order)
    history = cli('versions', copy)
    assert history['redo'] == 1 and any(v['label'] == 'Reconnected' for v in history['versions'])
    cli('redo', copy)
    clock = cli('timeline-inspect', copy, '--output-frame', 9)
    assert all(clock[key] == timeline[key] for key in clock)
    assert path.read_bytes() == competing and _hashes(first, moved) == originals

    destination = tmp_path / 'Transfer'
    plan = cli('package', copy, '--destination', destination)
    assert plan['unique_photos'] == 9
    cli('package', copy, '--destination', destination, '--token', plan['token'])
    portable = destination.rename(tmp_path / 'Other drive') / Path(plan['project_path']).name
    first = first.rename(tmp_path / 'disconnected A')
    moved = moved.rename(tmp_path / 'disconnected B')
    assert len(list(portable.parent.rglob('*.png'))) == 9
    assert _hashes(portable.parent) == _hashes(first, moved) == originals
    with _studio() as w:
        w._request_scan(_ScanRequest('open', path=portable))
        wait_preview(w)
        project = w.history.current
        assert [w.history.clip_id(ref) for ref in project.selected_sequences] == order
        assert not w.offline_clips.rows
        sequences = project.ordered_sequences(w.sequences)
        assert sequences[0].frames is sequences[2].frames
        assert all(frame.is_relative_to(portable.parent) for s in sequences for frame in s.frames)
        assert project.markers_for(project.selected_sequences[-1]) == (1,)
