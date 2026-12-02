"""Lens profile discovery and partial edits share existing CLI/MCP operations."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker import automation, cli
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import Crop, PanZoom, Straighten, Timing, Warp, load_project
from test_metadata import chunk, png, tiff
from test_pan_zoom_adapters import MOVE, workspace
from test_straighten_adapters import ALIGN
from test_warp_adapters import MESH
from timelapse_maker.project import PROJECT_VERSION


MANUAL = {'lens_profile': None, 'lens_manual_enabled': True, 'lens_manual_amount': .11,
          'lens_distortion_strength': 1., 'lens_vignetting_enabled': True, 'lens_vignetting_strength': 1.,
          'lens_tca_enabled': True, 'lens_tca_strength': 1., 'lens_auto_scale': False}


def lens_values(settings):
    from timelapse_maker.project import Lens
    return json.loads(json.dumps(asdict(Lens.of(settings))))


def matching_png():
    tags = [(271, 2, 'Panasonic'), (272, 2, 'DMC-G7'),
            (42036, 2, 'Lumix G 14mm f/2.5 Asph.'), (37386, 5, (14, 1))]
    return png(chunk(b'eXIf', tiff(tags)))


@pytest.fixture
def profile_workspace(tmp_path, capsys):
    source = tmp_path / 'read'; source.mkdir()
    writable = tmp_path / 'write'; writable.mkdir()
    for prefix in ('A', 'B'):
        for index in range(2):
            (source / f'{prefix}{index:03}.png').write_bytes(matching_png())
    path = writable / 'project.tlmaker'
    assert cli.main(['create', str(path), '--input', str(source), '--json']) == 0
    opened = json.loads(capsys.readouterr().out); identifier = opened['clips'][0]['id']
    return source, writable, path, identifier


def test_manual_lens_edit_preserves_all_other_clip_operations(workspace):
    source, _, path, identifier, edit = workspace
    originals = {p.name: p.read_bytes() for p in source.iterdir()}
    edit({'clip': identifier, 'pan_zoom': MOVE, 'straighten': ALIGN, 'warp': MESH})
    before = load_project(path); ref = before.clips[0].reference
    edit({'clip': identifier, 'lens': MANUAL})
    edited = load_project(path)
    assert lens_values(edited.settings_for(ref)) == MANUAL
    assert json.loads(path.read_text())['version'] == PROJECT_VERSION
    assert edited.clips == before.clips and edited.selected_sequences == before.selected_sequences
    for model in (Crop, Timing, PanZoom, Straighten, Warp):
        assert model.of(edited.settings_for(ref)) == model.of(before.settings_for(ref))
    assert not edited.settings_for(before.clips[1].reference).lens_manual_enabled
    edit({'clip': identifier, 'lens': {'lens_manual_enabled': False}})
    assert lens_values(load_project(path).settings_for(ref)) == {**MANUAL, 'lens_manual_enabled': False}
    edit({'clip': identifier, 'lens': {'lens_manual_enabled': True}})
    assert lens_values(load_project(path).settings_for(ref)) == MANUAL
    assert {p.name: p.read_bytes() for p in source.iterdir()} == originals


@pytest.mark.parametrize('bad', [
    {'lens_manual_enabled': 1}, {'lens_manual_amount': True}, {'lens_manual_amount': '0.1'},
    {'lens_manual_amount': -.2501}, {'lens_manual_amount': .2501},
    {'lens_manual_amount': float('nan')}, {'lens_manual_amount': float('inf')},
    {'lens_manual_amount': 10**400}, {'lens_profile': 'guessed-profile'},
    {'lens_profile': True}, {'lens_profile': []}, {'lens_profile': {}}, {'unknown': True},
])
def test_invalid_lens_patch_rolls_back_all_changes(workspace, bad):
    _, _, path, identifier, edit = workspace
    edit({'clip': identifier, 'lens': MANUAL})
    before = path.read_bytes()
    result = edit({'clip': identifier, 'output_folder': '/uncommitted-output', 'lens': bad}, success=False)
    assert 'error' in result and path.read_bytes() == before


def test_cli_and_service_profile_discovery_manual_independence_and_offline_history(profile_workspace, capsys):
    from timelapse_maker.lens import lens_choices
    from timelapse_maker.metadata import inspect_file

    source, writable, path, identifier = profile_workspace
    metadata = inspect_file(source / 'A000.png')
    expected = json.loads(json.dumps([asdict(profile) for profile in lens_choices(metadata, (640, 480))]))
    assert expected and expected[0]['lens'] == 'Lumix G 14mm f/2.5 Asph.'
    assert cli.main(['frame-inspect', str(path), '--clip', identifier, '--json']) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected['lens_profiles'] == expected and not inspected['lens_profile_unavailable_reason']
    assert inspected['camera_make'] == 'Panasonic' and inspected['focal_length_mm'] == 14
    originals = {p.name: p.read_bytes() for p in source.iterdir()}; saved = path.read_bytes()
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path)); sid = opened['session_id']
        discovered = service.frame_inspect(sid, opened['revision'], identifier)
        assert json.loads(json.dumps(discovered['lens_profiles'])) == expected
        assert service.project_inspect(sid) == opened
        profile = json.loads(json.dumps(expected[0]))
        changed = service.project_edit(sid, opened['revision'], {'clip': identifier, 'lens': {**MANUAL, 'lens_profile': profile}})
        profile['coefficients'][0] += .01  # Caller-owned snapshots must not mutate the immutable session.
        assert service.project_inspect(sid) == changed
        with pytest.raises(ConflictError):
            service.project_edit(sid, opened['revision'], {'clip': identifier, 'lens': {'lens_profile': None}})
        with pytest.raises(PermissionError):
            service.project_edit(sid, changed['revision'], {'clip': identifier, 'lens': {'lens_profile': None},
                'output_folder': str(writable.parent / 'outside')})
        assert service.project_inspect(sid) == changed
        disabled = service.project_edit(sid, changed['revision'], {'clip': identifier, 'lens': {'lens_manual_enabled': False}})
        target = writable / 'selected.tlmaker'
        service.project_save(sid, disabled['revision'], str(target))
        current = load_project(target); ref = current.clips[0].reference
        assert lens_values(current.settings_for(ref)) == {**MANUAL, 'lens_manual_enabled': False, 'lens_profile': expected[0]}
        cleared = service.project_edit(sid, disabled['revision'], {'clip': identifier, 'lens': {'lens_profile': None}})
        undone = service.project_history(sid, cleared['revision'], 'undo')
        assert undone['project'] == disabled['project']
        redone = service.project_history(sid, undone['revision'], 'redo')
        assert redone['project'] == cleared['project']
        assert {p.name: p.read_bytes() for p in source.iterdir()} == originals
        for photo in source.iterdir(): photo.unlink()
        offline = service.project_scan(sid, redone['revision'])
        assert all(not clip['available'] for clip in offline['clips'])
        retained = service.project_edit(sid, offline['revision'], {'clip': identifier, 'lens': {'lens_profile': expected[0]}})
        assert retained['project']['clips'] == opened['project']['clips']
        with pytest.raises(ValueError, match='offline'):
            service.frame_inspect(sid, retained['revision'], identifier)
        assert path.read_bytes() == saved and 'lens' in service.capabilities()
    finally:
        service.close()


def test_missing_metadata_does_not_guess_profile_or_change_project(workspace, capsys):
    source, writable, path, identifier, _ = workspace
    before = path.read_bytes()
    assert cli.main(['frame-inspect', str(path), '--clip', identifier, '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['lens_profiles'] == [] and result['lens_profile_unavailable_reason']
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path))
        result = service.frame_inspect(opened['session_id'], opened['revision'], identifier)
        assert result['lens_profiles'] == [] and result['lens_profile_unavailable_reason']
        assert service.project_inspect(opened['session_id']) == opened
        service.project_edit(opened['session_id'], opened['revision'], {'clip': identifier, 'lens': MANUAL})
        assert path.read_bytes() == before
    finally:
        service.close()


@pytest.mark.parametrize('change', [
    {'camera': True}, {'lens': ''}, {'focal': False}, {'focal': float('nan')},
    {'crop_factor': 0}, {'aspect_ratio': True}, {'size': [True, 480]},
    {'model': 'unknown'}, {'coefficients': [0, 0]},
    {'coefficients': [0, float('inf'), 0]}, {'coefficients': [0, 10**400, 0]},
    {'source': 'no-provenance'}, {'unknown': True},
])
def test_invalid_profile_snapshot_is_atomic(profile_workspace, change):
    from timelapse_maker.lens import lens_choices
    from timelapse_maker.metadata import inspect_file

    source, writable, path, identifier = profile_workspace
    profile = json.loads(json.dumps(asdict(lens_choices(inspect_file(source / 'A000.png'), (640, 480))[0])))
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path)); sid = opened['session_id']
        before = path.read_bytes()
        with pytest.raises(ValueError):
            service.project_edit(sid, opened['revision'], {'clip': identifier,
                'output_folder': str(writable / 'not-committed'), 'lens': {'lens_profile': {**profile, **change}}})
        assert service.project_inspect(sid) == opened and path.read_bytes() == before
    finally:
        service.close()


@pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires the primary guarded SDK queue')
def test_standalone_lens_mcp_discovery_edit_history_and_cli_parity(profile_workspace):
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client, StdioServerParameters

    source, writable, path, identifier = profile_workspace
    original = path.read_bytes(); photos = {p.name: p.read_bytes() for p in source.iterdir()}
    repo = Path(__file__).resolve().parents[1]
    environment = {key: value for key, value in os.environ.items() if key.startswith('TIMELAPSE_') or key in {
        'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))
    cache = writable / 'mcp-cache'; target = writable / 'mcp.tlmaker'
    server = StdioServerParameters(command=sys.executable, args=['-m', 'timelapse_maker', 'mcp',
        '--read-root', str(source), '--write-root', str(writable), '--cache-dir', str(cache)], cwd=str(repo), env=environment)
    final_patch = {'lens_manual_enabled': False}

    async def check():
        with anyio.fail_after(35):
            async with Client(server, mode='auto', read_timeout_seconds=5) as client:
                async def call(tool_name, **arguments):
                    reply = await client.call_tool(tool_name, arguments)
                    assert not reply.is_error, reply.structured_content
                    return reply.structured_content
                listed = await client.list_tools()
                schema = next(t for t in listed.tools if t.name == 'project_edit').input_schema
                assert schema['additionalProperties'] is False and 'lens' in schema['properties']['patch']['description']
                capabilities = await call('capabilities')
                assert capabilities['project_schema'] == PROJECT_VERSION and 'lens' in capabilities
                opened = await call('project_open', path=str(path)); sid = opened['session_id']
                args = {'session_id': sid, 'expected_revision': opened['revision']}
                inspected = await call('frame_inspect', **args, clip_id=identifier)
                assert inspected['lens_profiles'] and not inspected['lens_profile_unavailable_reason']
                assert await call('project_inspect', session_id=sid) == opened
                selected = {**MANUAL, 'lens_profile': inspected['lens_profiles'][0]}
                changed = await call('project_edit', **args, patch={'clip': identifier, 'lens': selected})
                stale = await client.call_tool('project_edit', {**args, 'patch': {'clip': identifier, 'lens': final_patch}})
                assert stale.is_error
                for invalid in ({'lens_manual_enabled': 1}, {'lens_profile': {'model': 'guessed'}}):
                    reply = await client.call_tool('project_edit', {'session_id': sid, 'expected_revision': changed['revision'],
                        'patch': {'clip': identifier, 'lens': invalid}})
                    assert reply.is_error
                assert await call('project_inspect', session_id=sid) == changed
                undone = await call('project_history', session_id=sid, expected_revision=changed['revision'], action='undo')
                assert undone['project'] == opened['project']
                redone = await call('project_history', session_id=sid, expected_revision=undone['revision'], action='redo')
                assert redone['project'] == changed['project']
                final = await call('project_edit', session_id=sid, expected_revision=redone['revision'],
                                   patch={'clip': identifier, 'lens': final_patch})
                denied = await client.call_tool('project_save', {'session_id': sid, 'expected_revision': final['revision'],
                                                                 'path': str(source / 'denied.tlmaker')})
                assert denied.is_error and not (source / 'denied.tlmaker').exists()
                await call('project_save', session_id=sid, expected_revision=final['revision'], path=str(target))
                await call('project_close', session_id=sid)
                reopened = await call('project_open', path=str(target))
                assert reopened['project'] == final['project']
                await call('project_close', session_id=reopened['session_id'])
                return selected
    selected = anyio.run(check)
    cli_path = writable / 'cli.tlmaker'; cli_path.write_bytes(original)
    patch_path = writable / 'lens.json'
    for patch in (selected, final_patch):
        patch_path.write_text(json.dumps({'clip': identifier, 'lens': patch}))
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', 'edit', str(cli_path), '--patch', str(patch_path), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
    assert load_project(cli_path) == load_project(target)
    assert path.read_bytes() == original and {p.name: p.read_bytes() for p in source.iterdir()} == photos
    assert not list(cache.iterdir())


def test_unavailable_catalog_preserves_frame_metadata_and_manual_edits(profile_workspace, monkeypatch, capsys):
    from timelapse_maker import lens

    source, writable, path, identifier = profile_workspace
    before = path.read_bytes()
    def unavailable():
        raise FileNotFoundError('calibration catalog unavailable')
    monkeypatch.setattr(lens, '_database', unavailable)
    assert cli.main(['frame-inspect', str(path), '--clip', identifier, '--json']) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected['camera_make'] == 'Panasonic' and inspected['focal_length_mm'] == 14
    assert inspected['lens_profiles'] == [] and 'catalog is unavailable' in inspected['lens_profile_unavailable_reason']
    service = automation.AutomationService([source], [writable], writable / 'cache')
    try:
        opened = service.project_open(str(path)); sid = opened['session_id']
        inspected = service.frame_inspect(sid, opened['revision'], identifier)
        assert inspected['lens_profiles'] == [] and 'catalog is unavailable' in inspected['lens_profile_unavailable_reason']
        assert service.project_inspect(sid) == opened
        changed = service.project_edit(sid, opened['revision'], {'clip': identifier, 'lens': MANUAL})
        assert changed['revision'] == opened['revision'] + 1 and path.read_bytes() == before
    finally:
        service.close()
