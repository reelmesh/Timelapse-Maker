"""Shared framing paste through existing guarded edit adapters."""
from dataclasses import asdict
import json
from types import SimpleNamespace

import pytest
from timelapse_maker import cli, framing_transfer
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit
from timelapse_maker.project import load_project
from test_framing_transfer import workspace
from test_cli import project
from test_automation import environment, images


def patch(source=1, targets=None, tools=None):
    return {'framing_transfer': {'source': source, 'targets': [2, 3] if targets is None else targets,
                                'tools': ['crop'] if tools is None else tools}}


@pytest.mark.parametrize('selector', ['index', 'id', 'reference'])
def test_transfer_is_one_revision_and_undo(workspace, selector):
    project, refs, sequences, _ = workspace
    session = ProjectSession(project.with_clips(refs))
    session.sequences = sequences
    before = session.current
    choices = refs if selector == 'reference' else [session.clip_id(ref) for ref in refs] if selector == 'id' else [1, 2, 3]
    if selector == 'reference': choices = [asdict(ref) for ref in choices]
    apply_edit(session, patch(choices[0], list(choices[1:])), expected_revision=0)
    assert session.revision == 1
    assert session.current.timings == before.timings
    assert session.current.selected_sequences == before.selected_sequences
    assert dict(session.current.crops) == {ref: dict(before.crops)[refs[0]] for ref in refs}
    with pytest.raises(ConflictError):
        apply_edit(session, patch(), expected_revision=0)
    assert session.revision == 1
    session.undo()
    assert session.current == before


@pytest.mark.parametrize('bad', [
    {'framing_transfer': {}}, patch(targets=[]), patch(targets=[2, 2]),
    patch(targets='2'), patch(tools='crop'), patch(tools=['crop', 'crop']),
    patch(tools=['unknown']), patch(tools=[{}]), {**patch(), 'view': 2},
])
def test_bad_transfer_keeps_entire_project(workspace, bad):
    project, refs, sequences, _ = workspace
    session = ProjectSession(project.with_clips(refs)); session.sequences = sequences
    before = session.current
    with pytest.raises(ValueError): apply_edit(session, bad, expected_revision=0)
    assert session.current is before and session.revision == 0


def test_geometry_failure_keeps_all_targets(workspace):
    project, refs, sequences, metadata = workspace
    session = ProjectSession(project.with_clips(refs)); session.sequences = sequences
    metadata[sequences[-1].frames[0]] = {'width': 800, 'height': 600}
    before = session.current
    with pytest.raises(ValueError, match='matching source dimensions'):
        apply_edit(session, patch(), expected_revision=0)
    assert session.current is before and session.revision == 0


def test_cli_transfer_saves_and_bad_transfer_keeps_file(project, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(framing_transfer, 'inspect_file', lambda *_: {'width': 640, 'height': 480})
    edit = tmp_path / 'edit.json'
    edit.write_text(json.dumps({'clip': 1, 'crop': {'crop_enabled': True, 'crop_width': 320, 'crop_height': 240}}))
    assert cli.main(['edit', str(project), '--patch', str(edit), '--json']) == 0
    edit.write_text(json.dumps(patch(targets=[2])))
    assert cli.main(['edit', str(project), '--patch', str(edit), '--json']) == 0
    saved = load_project(project)
    a, b = saved.selected_sequences
    assert saved.settings_for(a).crop_width == saved.settings_for(b).crop_width == 320
    previous = project.read_bytes()
    edit.write_text(json.dumps(patch(targets=[1])))
    assert cli.main(['edit', str(project), '--patch', str(edit), '--json']) == 1
    assert project.read_bytes() == previous


def test_service_transfer_rechecks_file_scope(environment, monkeypatch):
    service, read, write, outside = environment
    a = images(read / 'photos', 'A'); images(a.directory, 'B')
    state = service.project_create(input_folder=str(a.directory), output_folder=str(write))
    session = service.sessions[state['session_id']]
    monkeypatch.setattr(framing_transfer, 'inspect_file', lambda *_: {'width': 640, 'height': 480})
    service.project_edit(session.session_id, session.revision,
        {'clip': 1, 'crop': {'crop_enabled': True, 'crop_width': 320, 'crop_height': 240}})
    before = session.revision
    service.call('project_edit', {'session_id': session.session_id, 'expected_revision': before, 'patch': patch(targets=[2])})
    assert session.revision == before + 1
    original = session.current
    foreign = outside / 'foreign.png'; foreign.write_bytes(b'outside')
    a.frames[0].unlink(); a.frames[0].symlink_to(foreign)
    with pytest.raises(PermissionError):
        service.project_edit(session.session_id, session.revision, patch(targets=[2]))
    assert session.current is original


def test_gui_edit_waits_for_interactive_paste():
    from timelapse_maker.gui_control import GuiControl
    control = GuiControl(SimpleNamespace(_framing_transfer_busy=True))
    assert control._busy()
