"""Scan/hash-only verified recovery through CLI and MCP; no media decoding."""
from dataclasses import replace
import json
from pathlib import Path
import shutil

import pytest

from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import Project, SequenceRef, load_project, save_project


def photos(root):
    root.mkdir()
    for index in range(5):
        (root / f'A{index:03}.png').write_bytes(bytes((index,)) * (10 + index))
    return root


def command(capsys, *args, code=0):
    assert cli.main([*map(str, args), '--json']) == code
    return json.loads(capsys.readouterr().out)


def test_cli_review_and_apply_preserve_edits_and_require_fresh_choices(tmp_path, capsys):
    source = photos(tmp_path / 'photos')
    project_path = tmp_path / 'project.tlmaker'
    command(capsys, 'create', project_path, '--input', source)
    patch = tmp_path / 'edit.json'
    patch.write_text(json.dumps({'clip': 1, 'timing': {'trim_start': 1, 'trim_end': 3, 'hold_seconds': .5},
                                'crop': {'crop_enabled': True, 'crop_width': 12, 'crop_height': 8}}))
    command(capsys, 'edit', project_path, '--patch', patch)
    before = load_project(project_path)
    assert before.clips[0].source is not None
    original_bytes = project_path.read_bytes()
    target = tmp_path / 'moved'; source.rename(target)
    review = command(capsys, 'relink-review', project_path, '--old', source, '--candidate', target)
    assert project_path.read_bytes() == original_bytes
    assert review['clips'][0]['status'] == 'complete'
    report_path = tmp_path / 'review.json'; report_path.write_text(json.dumps(review))
    choices_path = tmp_path / 'choices.json'
    choices_path.write_text(json.dumps({before.clips[0].id: str(target)}))
    result = command(capsys, 'relink', project_path, '--review', report_path, '--choices', choices_path)
    after = load_project(project_path)
    ref = replace(before.clips[0].reference, directory=str(target))
    assert result['clips'][0]['available']
    assert after.clips[0].id == before.clips[0].id and after.clips[0].source == before.clips[0].source
    assert after.settings_for(ref) == before.settings_for(before.clips[0].reference)
    saved_bytes = project_path.read_bytes()
    command(capsys, 'relink', project_path, '--review', report_path, '--choices', choices_path, code=1)
    assert project_path.read_bytes() == saved_bytes


def test_mcp_review_checks_revision_and_rechecks_media_before_one_undo_step(tmp_path):
    source = photos(tmp_path / 'photos')
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_create(str(source))
        session = service.sessions[opened['session_id']]
        path = tmp_path / 'project.tlmaker'
        service.project_save(session.session_id, session.revision, str(path))
        saved_bytes = path.read_bytes()
        target = tmp_path / 'moved'; source.rename(target)
        before = session.current
        args = {'session_id': session.session_id, 'expected_revision': session.revision}
        report = service.project_relink_review(**args, old_path=str(source), new_path=str(target))
        assert report['revision'] == session.revision and session.current == before
        choices = {before.clips[0].id: str(target)}
        service.project_edit(**args, patch={'settings': {'output_fps': 30}})
        with pytest.raises(ConflictError):
            service.project_relink(**args, review=report['review'], choices=choices)
        args['expected_revision'] = session.revision
        report = service.project_relink_review(**args, old_path=str(source), new_path=str(target))
        altered = target / 'A000.png'; original = altered.read_bytes()
        altered.write_bytes(b'x' * len(original))
        current, revision, catalog = session.current, session.revision, session.sequences
        with pytest.raises(ValueError):
            service.project_relink(**args, review=report['review'], choices=choices)
        assert (session.current, session.revision, session.sequences) == (current, revision, catalog)
        altered.write_bytes(original)
        report = service.project_relink_review(**args, old_path=str(source), new_path=str(target))
        result = service.project_relink(**args, review=report['review'], choices=choices)
        assert result['revision'] == revision + 1
        assert session.resolve_clip(before.clips[0].id).directory == str(target)
        assert path.read_bytes() == saved_bytes  # Applying is not saving in an editor session.
        assert session.undo(expected_revision=session.revision) == current
        assert session.redo(expected_revision=session.revision).clips[0].reference.directory == str(target)
    finally:
        service.close()


def test_mcp_review_refuses_candidate_symlink_escape_without_changing_session(tmp_path):
    allowed = tmp_path / 'allowed'; allowed.mkdir()
    outside = tmp_path / 'outside'; outside.mkdir()
    source = photos(allowed / 'photos')
    service = AutomationService([], [allowed], allowed / 'cache')
    try:
        opened = service.project_create(str(source))
        session = service.sessions[opened['session_id']]
        target = allowed / 'candidate'; shutil.copytree(source, target)
        escaped = outside / 'A000.png'; escaped.write_bytes((target / escaped.name).read_bytes())
        (target / escaped.name).unlink(); (target / escaped.name).symlink_to(escaped)
        before = service.project_inspect(session.session_id)
        with pytest.raises(PermissionError):
            service.project_relink_review(session.session_id, session.revision, str(source), str(target))
        assert service.project_inspect(session.session_id) == before
    finally:
        service.close()


def test_unverified_project_reports_without_rewriting_and_cannot_apply(tmp_path, capsys):
    target = photos(tmp_path / 'candidate')
    ref = SequenceRef(str(tmp_path / 'missing'), 'A', '.png', 0, 3)
    project = Project(selected_sequences=(ref,))
    path = tmp_path / 'legacy.tlmaker'; save_project(project, path)
    before = path.read_bytes()
    report = command(capsys, 'relink-review', path, '--old', ref.directory, '--candidate', target)
    assert report['clips'][0]['status'] == 'unverified'
    review = tmp_path / 'review.json'; review.write_text(json.dumps(report))
    choices = tmp_path / 'choices.json'; choices.write_text(json.dumps({project.clips[0].id: str(target)}))
    command(capsys, 'relink', path, '--review', review, '--choices', choices, code=1)
    assert path.read_bytes() == before


def test_mcp_relink_schema_requires_review_and_string_choices():
    pytest.importorskip('pydantic')
    from pydantic import ValidationError
    from timelapse_maker.mcp_server import argument_models
    model = argument_models()[0]['project_relink']
    with pytest.raises(ValidationError):
        model.model_validate({'session_id': 'session', 'expected_revision': 0, 'old_path': '/old', 'new_path': '/new'})
    with pytest.raises(ValidationError):
        model.model_validate({'session_id': 'session', 'expected_revision': 0, 'review': {}, 'choices': {'id': True}})


def test_mcp_save_size_limit_preserves_files_and_binding(tmp_path, monkeypatch):
    from timelapse_maker import automation
    from timelapse_maker.project import serialized_project_text

    source = photos(tmp_path / 'photos')
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_create(str(source))
        session = service.sessions[opened['session_id']]
        original = tmp_path / 'original.tlmaker'
        service.project_save(session.session_id, session.revision, str(original))
        old_bytes, binding = original.read_bytes(), session.file
        service.project_edit(session.session_id, session.revision,
                             {'settings': {'output_basename': 'café'}})
        current, revision = session.current, session.revision
        encoded = serialized_project_text(current).encode('utf-8')
        monkeypatch.setattr(automation, 'MAX_PROJECT_BYTES', len(encoded) - 1)
        for target in (original, tmp_path / 'new.tlmaker'):
            with pytest.raises(ValueError, match='project limit'):
                service.project_save(session.session_id, session.revision, str(target))
        assert original.read_bytes() == old_bytes and not (tmp_path / 'new.tlmaker').exists()
        assert session.file is binding and session.current == current and session.revision == revision
        assert session.can_undo
        monkeypatch.setattr(automation, 'MAX_PROJECT_BYTES', len(encoded))
        service.project_save(session.session_id, session.revision)
        assert original.read_bytes() == encoded
    finally:
        service.close()
