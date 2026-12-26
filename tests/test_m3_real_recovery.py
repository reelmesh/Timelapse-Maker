"""Opt-in real-photo recovery across GTK, CLI and real stdio MCP.

Only copies beneath pytest's temporary directory are moved or changed. The primary
runs this test with PTM_REAL_PHOTOS mounted read-only in the guarded runtime.
"""
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip('mcp.server.lowlevel')
import anyio
from mcp import Client, StdioServerParameters
from mcp.types import ImageContent

from timelapse_maker.app import Gdk, Gio, _ScanRequest
from timelapse_maker.engine import find_sequences
from timelapse_maker.project import SequenceRef, load_project
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview
from test_m3_viewer import snapshot

pytestmark = pytest.mark.skipif(
    not os.environ.get('PTM_TEST_RENDERER') or not os.environ.get('PTM_REAL_PHOTOS')
    or Gdk.Display.get_default() is None,
    reason='requires opt-in real photos and the guarded native/GTK environment')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def test_real_photo_recovery_gui_cli_mcp_preserves_edits_and_pixels(tmp_path, monkeypatch):
    originals = next(sequence.frames[:3] for sequence in find_sequences(Path(os.environ['PTM_REAL_PHOTOS']))
                     if sequence.frame_count >= 3)
    original_hashes = {str(path): digest(path) for path in originals}
    source = tmp_path / 'photos'; source.mkdir()
    for path in originals:
        shutil.copy2(path, source / path.name)
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None); environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*arguments, success=True):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, arguments), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=45)
        assert (result.returncode == 0) == success, (result.returncode, result.stdout, result.stderr)
        return json.loads(result.stdout)

    cli_path = tmp_path / 'cli.tlmaker'
    command('create', cli_path, '--input', source, '--output', tmp_path / 'export-destination')
    patch_path = tmp_path / 'edits.json'
    patch_path.write_text(json.dumps({
        'clip': 1, 'view': 1, 'select': [], 'combine_sequences': True,
        'crop': {'crop_enabled': True, 'crop_x': 100, 'crop_y': 200, 'crop_width': 640, 'crop_height': 480},
        'timing': {'trim_start': 1, 'trim_end': 2, 'hold_seconds': .125},
    }))
    command('edit', cli_path, '--patch', patch_path)
    baseline = load_project(cli_path)
    baseline_bytes = cli_path.read_bytes()
    clip_id = baseline.clips[0].id
    old_ref = baseline.clips[0].reference
    assert baseline.clips[0].source is not None and baseline.selected_sequences == ()
    gui_path, mcp_path = tmp_path / 'gui.tlmaker', tmp_path / 'mcp.tlmaker'
    for path in (gui_path, mcp_path): path.write_bytes(baseline_bytes)
    before_png = tmp_path / 'before.png'
    region = [100, 200, 64, 48]
    before_metadata = command('frame-inspect', cli_path, '--clip', clip_id, '--source-index', 1)
    command('frame-preview', cli_path, '--clip', clip_id, '--source', '--region', *region,
            '--output', before_png, '--cache-dir', tmp_path / 'cli-cache')

    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'gui-cache')
    try:
        window._request_scan(_ScanRequest('open', path=gui_path)); wait_preview(window)
        assert window.history.current == baseline and window.saved_project == baseline
        assert window.tabs['Import'].get_active() and window.import_selection.get_selection().is_empty()
        assert not window.review.get_sensitive()
        window._preview_index = 1; window._update_preview(); wait_preview(window)
        gui_pixels = hashlib.sha256(window.preview_pixbuf.get_pixels()).hexdigest()
        assert window._preview_path.name == originals[1].name
        assert window._preview_metadata['width'] == before_metadata['width']

        candidates = tmp_path / 'candidates'; candidates.mkdir()
        moved = candidates / 'chosen'; source.rename(moved)
        duplicate, partial = candidates / 'duplicate', candidates / 'partial'
        shutil.copytree(moved, duplicate); partial.mkdir()
        for path in originals[:2]: shutil.copy2(moved / path.name, partial / path.name)
        choices = {clip_id: str(moved)}
        choices_path = tmp_path / 'choices.json'; choices_path.write_text(json.dumps(choices))
        review_path = tmp_path / 'review.json'
        review = command('relink-review', cli_path, '--old', source, '--candidate', candidates)
        assert review['clips'][0]['status'] == 'ambiguous'
        assert sorted(candidate['status'] for candidate in review['clips'][0]['candidates']) == ['complete', 'complete', 'partial']
        review_path.write_text(json.dumps(review))
        partial_choices = tmp_path / 'partial-choices.json'
        partial_choices.write_text(json.dumps({clip_id: str(partial)}))
        rejected = command('relink', cli_path, '--review', review_path, '--choices', partial_choices, success=False)
        assert 'complete' in rejected['error']['message'].lower() and cli_path.read_bytes() == baseline_bytes
        # A changed candidate invalidates the whole review, even if the chosen folder is unchanged.
        shutil.copy2(moved / originals[2].name, partial / originals[2].name)
        rejected = command('relink', cli_path, '--review', review_path, '--choices', choices_path, success=False)
        assert 'review' in rejected['error']['message'].lower() and cli_path.read_bytes() == baseline_bytes
        (partial / originals[2].name).unlink()
        review = command('relink-review', cli_path, '--old', source, '--candidate', candidates)
        review_path.write_text(json.dumps(review))
        offline = command('inspect', cli_path)
        assert not offline['clips'][0]['available'] and offline['clips'][0]['id'] == clip_id

        window._request_scan(_ScanRequest('open', path=gui_path)); wait_preview(window, success=False)
        assert window.history.current == baseline and not window.sequences
        dialog = window.get_visible_dialog()
        assert dialog.get_heading() == 'Locate missing photos'
        settle()
        snapshot(window, tmp_path / 'real-recovery-offline.png')
        dialog.emit('response', 'ok'); dialog.close(); settle()
        window._replacement_folder_chosen(SimpleNamespace(
            select_folder_finish=lambda _: Gio.File.new_for_path(str(candidates))), None)
        wait_io(window); settle()
        dialog = window._relink_dialog
        assert not dialog.choices and not dialog.get_response_enabled('apply')
        candidates_in_view = {candidate['directory']: item for item in dialog.bound
                              for _clip, candidate in [dialog.rows[item.row_index]] if candidate}
        assert not candidates_in_view[str(partial)].check.get_sensitive()
        candidates_in_view[str(moved)].check.set_active(True)
        assert dialog.choices == choices and dialog.get_response_enabled('apply')
        settle()
        snapshot(window, tmp_path / 'real-recovery-review.png')
        dialog.emit('response', 'apply'); dialog.close(); wait_preview(window)
        recovered = window.history.current
        new_ref = replace(old_ref, directory=str(moved))
        assert recovered.clips[0].id == clip_id and recovered.clips[0].source == baseline.clips[0].source
        assert recovered.settings_for(new_ref) == baseline.settings_for(old_ref)
        assert recovered.selected_sequences == () and recovered.active_sequence == new_ref
        assert recovered.combine_sequences == baseline.combine_sequences
        assert recovered.output_folder == baseline.output_folder and gui_path.read_bytes() == baseline_bytes
        window._preview_index = 1; window._update_preview(); wait_preview(window)
        assert hashlib.sha256(window.preview_pixbuf.get_pixels()).hexdigest() == gui_pixels
        assert window._preview_path == moved / originals[1].name
        window._undo_project(); wait_preview(window, success=False)
        assert window.history.current == baseline
        dialog = window.get_visible_dialog()
        if dialog is not None: dialog.emit('response', 'ok'); dialog.close(); settle()
        window._redo_project(); wait_preview(window)
        assert window.history.current == recovered
        window._save_project_file(); wait_io(window)
        assert load_project(gui_path) == recovered
        window._request_scan(_ScanRequest('open', path=gui_path)); wait_preview(window)
        assert window.history.current == window.saved_project == recovered
    finally:
        window._stop_background_work(); window.destroy(); settle()

    command('relink', cli_path, '--review', review_path, '--choices', choices_path)
    assert load_project(cli_path) == recovered
    after_png = tmp_path / 'cli-after.png'
    command('frame-preview', cli_path, '--clip', clip_id, '--source', '--region', *region,
            '--output', after_png, '--cache-dir', tmp_path / 'cli-cache')
    assert after_png.read_bytes() == before_png.read_bytes()
    after_metadata = command('frame-inspect', cli_path, '--clip', clip_id, '--source-index', 1)
    assert {key: value for key, value in after_metadata.items() if key != 'source_path'} == {
        key: value for key, value in before_metadata.items() if key != 'source_path'}

    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith('TIMELAPSE_') or key in {
                           'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                           'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    cache = tmp_path / 'mcp-cache'
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--write-root', str(tmp_path), '--cache-dir', str(cache)],
        cwd=str(repo), env=sdk_environment)
    mcp_png = tmp_path / 'mcp-after.png'

    async def check_mcp():
        with anyio.fail_after(75):
            async with Client(server, mode='auto', read_timeout_seconds=20) as client:
                async def call(name, **arguments):
                    response = await client.call_tool(name, arguments)
                    assert not response.is_error, response.structured_content
                    return response.structured_content
                opened = await call('project_open', path=str(mcp_path))
                assert not opened['clips'][0]['available'] and opened['clips'][0]['id'] == clip_id
                args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
                reviewed = await call('project_relink_review', **args, old_path=str(source), new_path=str(candidates))
                assert reviewed['review'] == review and mcp_path.read_bytes() == baseline_bytes
                applied = await call('project_relink', **args, review=review, choices=choices)
                stale = await client.call_tool('project_relink', {**args, 'review': review, 'choices': choices})
                assert stale.is_error
                args['expected_revision'] = applied['revision']
                undone = await call('project_history', **args, action='undo')
                assert not undone['clips'][0]['available']
                args['expected_revision'] = undone['revision']
                redone = await call('project_history', **args, action='redo')
                args['expected_revision'] = redone['revision']
                assert redone['clips'][0]['available'] and mcp_path.read_bytes() == baseline_bytes
                await call('project_save', **args)
                assert load_project(mcp_path) == recovered
                inspected = await call('frame_inspect', **args, clip_id=clip_id, source_index=1)
                assert inspected == {'revision': redone['revision'], **after_metadata}
                job = await call('frame_preview', **args, clip_id=clip_id, view='source', region=region)
                with anyio.fail_after(30):
                    while True:
                        response = await client.call_tool('job_status', {'job_id': job['id']})
                        assert not response.is_error, response.structured_content
                        state = response.structured_content
                        if state['state'] != 'running': break
                        await anyio.sleep(.02)
                assert state['state'] == 'succeeded', state
                image, = [item for item in response.content if isinstance(item, ImageContent)]
                mcp_png.write_bytes(base64.b64decode(image.data, validate=True))
                await call('project_close', session_id=opened['session_id'])
                reopened = await call('project_open', path=str(mcp_path))
                assert reopened['clips'][0]['id'] == clip_id and reopened['clips'][0]['available']
                await call('project_close', session_id=reopened['session_id'])

    anyio.run(check_mcp)
    assert mcp_png.read_bytes() == before_png.read_bytes()
    assert {str(path): digest(path) for path in originals} == original_hashes
    assert {str(path): digest(moved / path.name) for path in originals} == original_hashes
    assert not list(cache.iterdir()) and not list((tmp_path / 'cli-cache').iterdir())
    assert not list(tmp_path.rglob('.ptm-job-*'))
    evidence = {'originals': original_hashes, 'source_frames': 3, 'clip_id': clip_id,
                'source_format': before_metadata['format'], 'source_dimensions': [before_metadata['width'], before_metadata['height']],
                'recovered_projects_equal': True, 'gui_preview_pixels_equal': True,
                'cli_mcp_region_sha256': digest(before_png), 'region': region,
                'partial_rejected': True, 'ambiguous_explicit_choice': True, 'stale_review_rejected': True,
                'stale_mcp_revision_rejected': True, 'originals_unchanged': True}
    (tmp_path / 'real-recovery-evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
