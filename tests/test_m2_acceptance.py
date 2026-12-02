"""M2 state acceptance across GUI callbacks, CLI edits and the MCP service.

These scan-only fixtures never invoke a decoder or create a media job.
"""
from dataclasses import asdict, replace
import json
from types import SimpleNamespace

import pytest

from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit, scan_project
from timelapse_maker.project import Crop, Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.retime import RetimeNode
from timelapse_maker.relink import capture_sources


@pytest.fixture
def workspace(tmp_path):
    photos = tmp_path / 'photos'
    for prefix in ('A', 'B'):
        folder = photos / prefix
        folder.mkdir(parents=True)
        for index in range(6):
            (folder / f'{prefix}{index:03}.png').write_bytes(b'scan-only fixture; never decoded')
    first, second = (SequenceRef(str(photos / prefix), prefix, '.png', 0, 3) for prefix in ('A', 'B'))
    offline = SequenceRef(str(tmp_path / 'offline'), 'C', '.png', 0, 3)
    base = Project(input_folder=str(photos), output_folder=str(tmp_path / 'exports'),
                   selected_sequences=(first, second), active_sequence=first,
                   crops=((offline, Crop(True, 2, 4, 20, 30)),),
                   timings=((offline, Timing(hold_seconds=1.25, deflicker_enabled=True)),))
    base = capture_sources(base, scan_project(base))
    source = tmp_path / 'base.tlmaker'
    save_project(base, source)
    service = AutomationService([tmp_path], [tmp_path], tmp_path / 'cache')
    try:
        yield base, source, service
    finally:
        service.close()
    assert not list((tmp_path / 'cache').iterdir())


def complete_patch(project):
    return {
        'clip': project.clips[0].id, 'view': project.clips[0].id,
        'settings': {'output_fps': 30, 'codec_id': 'ffv1_mkv'},
        'crop': {'crop_enabled': True, 'crop_x': 3, 'crop_y': 5, 'crop_width': 20, 'crop_height': 16},
        'timing': {'input_fps': 12, 'trim_start': 1, 'trim_end': 4, 'hold_seconds': .5,
                   'retime_enabled': True, 'retime_speed': 1.5,
                   'retime_nodes': [asdict(RetimeNode(0, 1, 'straight')),
                                    asdict(RetimeNode(1, 2, 'split', in_slope=.25))],
                   'deflicker_enabled': True, 'deflicker_strength': .4,
                   'deflicker_window': 3, 'deflicker_region': [4, 6, 12, 10]},
    }


def cli_edit(path, patch, capsys):
    patch_path = path.with_suffix('.edit.json')
    patch_path.write_text(json.dumps(patch))
    assert cli.main(['edit', str(path), '--patch', str(patch_path), '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert 'error' not in result
    return load_project(path)


def mcp_edit(service, session_id, patch):
    revision = service.sessions[session_id].revision
    return service.call('project_edit', {'session_id': session_id, 'expected_revision': revision, 'patch': patch})


def gui_snapshot(session, settings, known, checked, active, combined):
    pytest.importorskip('gi')
    from timelapse_maker.app import MainWindow
    from test_app import Widget, settings_window

    window = settings_window()
    MainWindow._apply_render_settings(window, settings)
    window._settings = lambda: MainWindow._settings(window)
    window.history = session
    window._sequence_indices = {ref: index for index, ref in enumerate(known)}
    window._catalog = SimpleNamespace(get_item=lambda index: SimpleNamespace(ref=known[index]))
    window._included_indices = lambda: [index for index, ref in enumerate(known) if ref in checked]
    window.active_ref = active
    window._scanned_root = session.current.input_folder
    window.output_entry = Widget(session.current.output_folder)
    window.sequence_mode = Widget('combined' if combined else 'separate')
    return MainWindow._project_from_ui(window)


def test_complete_edit_state_matches_gui_cli_mcp_through_offline_reopen(workspace, tmp_path, capsys):
    base, source, service = workspace
    first, second = base.selected_sequences
    offline = base.clips[2].reference
    gui = ProjectSession.open(source)
    gui.set_catalog(scan_project(base))
    cli_path = tmp_path / 'cli.tlmaker'
    save_project(base, cli_path)
    opened = service.call('project_open', {'path': str(source)})
    session_id = opened['session_id']
    mcp = service.sessions[session_id]
    patch = complete_patch(base)
    effective = replace(base.settings, **patch['settings'], **patch['crop'],
                        **{**patch['timing'], 'retime_nodes': tuple(RetimeNode(**node) for node in patch['timing']['retime_nodes']),
                           'deflicker_region': tuple(patch['timing']['deflicker_region'])})
    gui.commit(gui_snapshot(gui, effective, (first, second), (first, second), first, False))
    mcp_edit(service, session_id, patch)
    assert cli_edit(cli_path, patch, capsys) == mcp.current == gui.current
    edited = gui.current
    assert edited.settings_for(first) == effective
    assert edited.settings_for(second) == edited.settings
    assert edited.settings_for(offline).deflicker_enabled
    assert gui.revision == mcp.revision == 1

    # A multi-field edit is one history step, including curve and correction settings.
    gui.undo()
    service.call('project_history', {'session_id': session_id, 'expected_revision': 1, 'action': 'undo'})
    assert gui.current == mcp.current == base
    assert not gui.can_undo and not mcp.can_undo
    gui.redo()
    service.call('project_history', {'session_id': session_id, 'expected_revision': 2, 'action': 'redo'})
    assert gui.current == mcp.current == edited

    # Sequences owns ordering; switching combined mode must not rewrite clip edits.
    gui.commit(replace(gui.current.move_sequence(second, -1), combine_sequences=True))
    patch = {'select': [base.clips[1].id, base.clips[0].id], 'combine_sequences': True}
    mcp_edit(service, session_id, patch)
    assert cli_edit(cli_path, patch, capsys) == mcp.current == gui.current
    assert gui.current.settings_for(first) == effective

    # Deselection and then a missing source keep the complete clip and its identity.
    gui.commit(gui_snapshot(gui, effective, (first, second), (second,), first, False))
    patch = {'select': [base.clips[1].id], 'combine_sequences': False}
    mcp_edit(service, session_id, patch)
    assert cli_edit(cli_path, patch, capsys) == mcp.current == gui.current
    (tmp_path / 'photos' / 'A').rename(tmp_path / 'unavailable-A')
    gui.set_catalog(scan_project(gui.current))
    service.call('project_scan', {'session_id': session_id, 'expected_revision': mcp.revision})
    gui.commit(gui_snapshot(gui, gui.current.settings_for(second), (second,), (second,), second, False))
    mcp_edit(service, session_id, {'view': base.clips[1].id})
    assert cli_edit(cli_path, {'view': base.clips[1].id}, capsys) == mcp.current == gui.current
    assert gui.current.clips == base.clips
    assert gui.current.settings_for(first) == effective
    assert not next(clip for clip in mcp.inspect()['clips'] if clip['id'] == base.clips[0].id)['available']

    gui_path, mcp_path = tmp_path / 'gui.tlmaker', tmp_path / 'mcp.tlmaker'
    gui.save(gui_path)
    service.call('project_save', {'session_id': session_id, 'expected_revision': mcp.revision, 'path': str(mcp_path)})
    assert load_project(gui_path) == load_project(cli_path) == load_project(mcp_path) == gui.current
    reopened = service.call('project_open', {'path': str(mcp_path)})
    assert service.sessions[reopened['session_id']].current == gui.current
    assert not service.jobs._jobs


def test_cli_write_conflicts_with_open_gui_and_mcp_without_losing_local_edits(workspace, capsys):
    base, source, service = workspace
    gui = ProjectSession.open(source)
    opened = service.call('project_open', {'path': str(source)})
    session_id = opened['session_id']
    mcp = service.sessions[session_id]
    patch = complete_patch(base)
    apply_edit(gui, patch)
    mcp_edit(service, session_id, patch)
    local = gui.current
    assert local == mcp.current
    winner = cli_edit(source, {'settings': {'output_fps': 48}}, capsys)
    saved_bytes = source.read_bytes()
    with pytest.raises(ConflictError):
        gui.save(expected_revision=gui.revision)
    with pytest.raises(ConflictError):
        service.call('project_save', {'session_id': session_id, 'expected_revision': mcp.revision})
    assert source.read_bytes() == saved_bytes and load_project(source) == winner
    assert gui.current == mcp.current == local
    assert gui.revision == mcp.revision == 1
    assert gui.can_undo and mcp.can_undo


def test_late_invalid_field_rolls_back_complete_cli_and_mcp_edit(workspace, tmp_path, capsys):
    base, source, service = workspace
    opened = service.call('project_open', {'path': str(source)})
    session_id = opened['session_id']
    mcp = service.sessions[session_id]
    patch = complete_patch(base)
    # Selection is checked after all settings/crop/timing candidates have been built.
    patch['select'] = [base.clips[0].id, base.clips[0].id]
    original = source.read_bytes()
    edit_path = tmp_path / 'invalid.json'
    edit_path.write_text(json.dumps(patch))
    assert cli.main(['edit', str(source), '--patch', str(edit_path), '--json']) == 1
    assert 'error' in json.loads(capsys.readouterr().out)
    with pytest.raises(ValueError, match='duplicates'):
        mcp_edit(service, session_id, patch)
    assert source.read_bytes() == original
    assert mcp.current == base and mcp.revision == 0
    assert not mcp.can_undo and not mcp.can_redo
