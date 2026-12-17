"""Guarded local-storage acceptance; rename simulates offline media, not unmounting."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip('mcp.server.lowlevel')
import anyio
from mcp import Client, StdioServerParameters

from timelapse_maker.app import Gdk, Gio, _ScanRequest
from timelapse_maker.engine import find_sequences
from timelapse_maker.project import load_project
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(
    not os.environ.get('PTM_TEST_RENDERER') or not os.environ.get('PTM_REAL_PHOTOS')
    or Gdk.Display.get_default() is None,
    reason='requires opt-in real photos and the guarded native/GTK environment')


def project_data(project):
    return json.loads(json.dumps(asdict(project)))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextmanager
def denied_writes(folder):
    """Exercise real EACCES on our temporary project folder; restore permissions even on failure."""
    mode = stat.S_IMODE(folder.stat().st_mode)
    folder.chmod(0o500)
    try:
        with pytest.raises(PermissionError):
            (folder/'permission-probe').write_bytes(b'')
        yield
    finally:
        folder.chmod(mode)


def dismiss_offline(window):
    dialog = window.get_visible_dialog()
    assert dialog is not None and dialog.get_heading() == 'Locate missing photos'
    dialog.emit('response', 'ok'); dialog.close(); settle()


def test_local_storage_unicode_offline_denied_saves_and_split_recovery(tmp_path, monkeypatch):
    assert os.geteuid() != 0, 'Permission-denial acceptance must run as an ordinary user.'
    originals = next(sequence.frames[:2] for sequence in find_sequences(Path(os.environ['PTM_REAL_PHOTOS']))
                     if sequence.frame_count >= 2)
    original_hashes = {str(path): digest(path) for path in originals}
    source = tmp_path/'Fotografias São João 雲'; source.mkdir()
    copied_hashes = {}
    for prefix in ('Fotografia A', 'Sessão B'):
        for index, path in enumerate(originals):
            copy = source/f'{prefix}{index:03}{path.suffix}'
            shutil.copy2(path, copy); copied_hashes[copy.name] = digest(copy)
    projects = tmp_path/'Projetos edição 雲'; projects.mkdir()
    cli_path, gui_path, mcp_path = (projects/f'{name} sessão.tlmaker' for name in ('cli', 'gui', 'mcp'))
    offline_folder = tmp_path/'Indisponível temporário'
    changed_output = tmp_path/'Vídeos finais 雲'
    missing_parent = tmp_path/'Destino inexistente'/'projeto.tlmaker'
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None); environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*arguments, success=True):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, arguments), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=45)
        assert (result.returncode == 0) == success, (result.returncode, result.stdout, result.stderr)
        return json.loads(result.stdout)

    command('create', cli_path, '--input', source)
    patch = tmp_path/'edição inicial.json'
    patch.write_text(json.dumps({'clip': 1, 'view': 1, 'select': [2, 1],
        'crop': {'crop_enabled': True, 'crop_x': 100, 'crop_y': 200, 'crop_width': 640, 'crop_height': 480},
        'timing': {'trim_start': 0, 'trim_end': 1, 'hold_seconds': .125}}))
    command('edit', cli_path, '--patch', patch)
    baseline = load_project(cli_path); baseline_bytes = cli_path.read_bytes()
    for path in (gui_path, mcp_path): path.write_bytes(baseline_bytes)
    clip_ids = [clip.id for clip in baseline.clips]
    metadata_before = command('frame-inspect', cli_path, '--clip', clip_ids[0], '--source-index', 1)
    assert 'Fotografias São João 雲' in metadata_before['source_path']

    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path/'gui-cache')
    notices = []; monkeypatch.setattr(window, '_toast', notices.append)
    try:
        window._request_scan(_ScanRequest('open', path=gui_path)); wait_preview(window)
        window.output_entry.set_text(str(changed_output)); edited = window.history.current
        assert edited != baseline and window.saved_project == baseline
        source.rename(offline_folder)
        window._request_scan(_ScanRequest('apply', project=edited)); wait_preview(window, success=False)
        assert window.history.current == edited and window.saved_project == baseline and not window.sequences
        dismiss_offline(window)
        inspected = command('inspect', cli_path)
        assert all(not clip['available'] for clip in inspected['clips']) and cli_path.read_bytes() == baseline_bytes
        offline_folder.rename(source)
        window._request_scan(_ScanRequest('apply', project=edited)); wait_preview(window)
        assert window.history.current == edited and len(window.sequences) == 2
        assert window._preview_path.parent == source
        binding = window._project_file
        window._write_project(missing_parent); wait_io(window)
        assert not missing_parent.parent.exists() and gui_path.read_bytes() == baseline_bytes
        assert window.project_path == gui_path and window._project_file is binding
        assert window.history.current == edited and window.saved_project == baseline
        with denied_writes(projects):
            window._save_project_file(); wait_io(window)
        assert gui_path.read_bytes() == baseline_bytes and window._project_file is binding
        assert window.history.current == edited and window.saved_project == baseline
        assert any('Could not save project' in notice for notice in notices)
        window._save_project_file(); wait_io(window)
        assert load_project(gui_path) == window.saved_project == edited
    finally:
        if offline_folder.exists(): offline_folder.rename(source)
        window._stop_background_work(); window.destroy(); settle()

    output_patch = tmp_path/'destino.json'; output_patch.write_text(json.dumps({'output_folder': str(changed_output)}))
    with denied_writes(projects):
        failure = command('edit', cli_path, '--patch', output_patch, success=False)
    assert failure['error']['type'] == 'PermissionError' and cli_path.read_bytes() == baseline_bytes
    command('create', missing_parent, success=False)
    assert not missing_parent.parent.exists() and cli_path.read_bytes() == baseline_bytes
    command('edit', cli_path, '--patch', output_patch)
    assert load_project(cli_path) == edited

    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith('TIMELAPSE_') or key in {
                           'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                           'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    cache = tmp_path/'mcp-cache'
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--write-root', str(tmp_path), '--cache-dir', str(cache)],
        cwd=str(repo), env=sdk_environment)
    evidence = {'storage_kind': 'local filesystem only', 'offline_method': 'temporary folder rename (simulation)',
                'permission_method': 'actual directory chmod 0500 with EACCES probe', 'uid': os.geteuid(),
                'original_hashes': original_hashes, 'copied_frames': len(copied_hashes)}

    async def check_mcp_and_recovery():
        with anyio.fail_after(150):
            async with Client(server, mode='auto', read_timeout_seconds=20) as client:
                async def call(name, **arguments):
                    response = await client.call_tool(name, arguments)
                    assert not response.is_error, response.structured_content
                    return response.structured_content
                opened = await call('project_open', path=str(mcp_path))
                args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
                changed = await call('project_edit', **args, patch={'output_folder': str(changed_output)})
                args['expected_revision'] = changed['revision']
                assert changed['project'] == project_data(edited)
                source.rename(offline_folder)
                try:
                    unavailable = await call('project_scan', **args)
                    assert unavailable['project'] == changed['project'] and all(not item['available'] for item in unavailable['clips'])
                    args['expected_revision'] = unavailable['revision']
                    missing = await client.call_tool('frame_inspect', {**args, 'clip_id': clip_ids[0]})
                    assert missing.is_error
                finally:
                    offline_folder.rename(source)
                restored = await call('project_scan', **args)
                args['expected_revision'] = restored['revision']
                assert restored['project'] == changed['project'] and all(item['available'] for item in restored['clips'])
                assert mcp_path.read_bytes() == baseline_bytes
                missing = await client.call_tool('project_save', {**args, 'path': str(missing_parent)})
                assert missing.is_error and not missing_parent.parent.exists()
                with denied_writes(projects):
                    denied = await client.call_tool('project_save', args)
                assert denied.is_error and mcp_path.read_bytes() == baseline_bytes
                retained = await call('project_inspect', session_id=opened['session_id'])
                assert retained['project'] == changed['project'] and retained['revision'] == args['expected_revision']
                assert retained['path'] == str(mcp_path)
                await call('project_save', **args)
                assert load_project(mcp_path) == edited
                metadata = await call('frame_inspect', **args, clip_id=clip_ids[0], source_index=1)
                assert {key: value for key, value in metadata.items() if key != 'revision'} == metadata_before

                # Distribute the copied clips into independent named folders; never move originals.
                replacement = tmp_path/'Arquivo recuperado 雲'; replacement.mkdir()
                choices = {}
                for index, clip in enumerate(edited.clips):
                    directory = replacement/f'Câmara {index + 1} sessão'; directory.mkdir()
                    for filename, _size in clip.source.frames:
                        (source/filename).rename(directory/filename)
                    choices[clip.id] = str(directory)
                source.rmdir()
                review = command('relink-review', cli_path, '--old', source, '--candidate', replacement)
                assert all(row['status'] == 'complete' for row in review['clips'])
                review_path = tmp_path/'revisão.json'; review_path.write_text(json.dumps(review))
                choices_path = tmp_path/'escolhas.json'; choices_path.write_text(json.dumps(choices))

                window = window_for_test(full=True)
                monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path/'gui-recovery-cache')
                try:
                    window._request_scan(_ScanRequest('open', path=gui_path)); wait_preview(window, success=False)
                    dismiss_offline(window)
                    window._replacement_folder_chosen(SimpleNamespace(
                        select_folder_finish=lambda _: Gio.File.new_for_path(str(replacement))), None)
                    wait_io(window); settle()
                    dialog = window._relink_dialog
                    assert dialog.choices == choices and dialog.get_response_enabled('apply')
                    dialog.emit('response', 'apply'); dialog.close(); wait_preview(window)
                    recovered = window.history.current
                    assert recovered.input_folder == '' and len(window.sequences) == 2
                    assert [clip.id for clip in recovered.clips] == clip_ids
                    assert [ref.prefix for ref in recovered.selected_sequences] == [ref.prefix for ref in edited.selected_sequences]
                    assert recovered.output_folder == edited.output_folder and not recovered.combine_sequences
                    for before, after in zip(edited.clips, recovered.clips):
                        assert recovered.settings_for(after.reference) == edited.settings_for(before.reference)
                    window._save_project_file(); wait_io(window)
                    window._request_scan(_ScanRequest('open', path=gui_path)); wait_preview(window)
                    assert window.history.current == window.saved_project == recovered
                finally:
                    window._stop_background_work(); window.destroy(); settle()
                command('relink', cli_path, '--review', review_path, '--choices', choices_path)
                assert load_project(cli_path) == recovered
                reviewed = await call('project_relink_review', **args, old_path=str(source), new_path=str(replacement))
                assert reviewed['review'] == review
                applied = await call('project_relink', **args, review=review, choices=choices)
                args['expected_revision'] = applied['revision']
                assert applied['project'] == project_data(recovered)
                await call('project_save', **args)
                await call('project_close', session_id=opened['session_id'])
                reopened = await call('project_open', path=str(mcp_path))
                assert reopened['project'] == project_data(recovered) and all(item['available'] for item in reopened['clips'])
                await call('project_close', session_id=reopened['session_id'])
                assert load_project(mcp_path) == load_project(gui_path) == load_project(cli_path)
                for directory in choices.values():
                    for photo in Path(directory).iterdir(): assert digest(photo) == copied_hashes[photo.name]
                evidence.update(failed_saves_preserved_state=['GUI', 'CLI', 'MCP'],
                                restored_without_relink=['GUI', 'MCP'], split_recovery_equal=['GUI', 'CLI', 'MCP'],
                                stable_clip_ids=clip_ids, final_input_root=recovered.input_folder,
                                unicode_paths_and_names=True)

    anyio.run(check_mcp_and_recovery)
    assert {str(path): digest(path) for path in originals} == original_hashes
    assert not list(cache.iterdir()) and not list(tmp_path.rglob('.ptm-job-*'))
    assert not list(projects.glob('*.tmp')) and not list(projects.glob('.*.tmp'))
    evidence['originals_unchanged'] = True
    (tmp_path/'storage-evidence.json').write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + '\n')
