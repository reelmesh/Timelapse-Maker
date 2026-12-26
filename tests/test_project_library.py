"""Portable project defaults and inclusion-neutral organization."""
from dataclasses import replace
import json
from pathlib import Path
import shutil

import pytest

from timelapse_maker import project_library, tool_settings
from timelapse_maker.automation import AutomationService
from timelapse_maker.cli import main
from timelapse_maker.operations import ProjectSession, apply_edit, import_folder, scan_project
from timelapse_maker.project import Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.project_library import (ProjectTemplate, Recent, filter_rows, library_rows, list_templates,
                                              load_template, recent_projects, review_template, save_template,
                                              template_action, update_recent)
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from test_project_sources import saved_shoot, shoot


def test_annotations_are_independent_persisted_and_survive_relink(saved_shoot, tmp_path):
    session, root, path = saved_shoot
    original = session.current
    first = original.active_sequence
    labelled = apply_edit(session, {'notes': 'Dawn\nCamera 2', 'clip': 1, 'label': 'Sunrise', 'colour': 'orange'})
    assert session.undo() == original and session.redo() == labelled
    twin = apply_edit(session, {'duplicate_edit': 1}).active_sequence
    assert session.current.label_for(twin) == ('Sunrise', 'orange')
    apply_edit(session, {'clip': twin.instance_id, 'label': 'Vertical', 'colour': 'blue'})
    assert session.current.label_for(first) == ('Sunrise', 'orange')
    edited = session.current
    session.save()
    assert load_project(path) == edited and load_project(path).notes == 'Dawn\nCamera 2'
    new = tmp_path / 'archive'
    shutil.move(root, new)
    report = review_relink(edited, str(root), str(new))
    relocated = apply_relink(edited, report, {edited.clips[0].id: str(new)})
    assert relocated.label_for(replace(first, directory=str(new))) == ('Sunrise', 'orange')
    assert relocated.label_for(replace(twin, directory=str(new))) == ('Vertical', 'blue')
    replaced, _ = import_folder(edited, new, replace_existing=True)
    assert replaced.clip_labels == () and replaced.notes == edited.notes


@pytest.mark.parametrize('bad', [{'notes': 1}, {'notes': 'A' * 16001}, {'clip': 1, 'label': 'Bad\nname'},
                                 {'clip': 1, 'colour': 'unknown'}, {'label': 'No clip'}])
def test_bad_annotation_is_not_an_edit(saved_shoot, bad):
    session, _, _ = saved_shoot
    before = session.current
    with pytest.raises(ValueError):
        apply_edit(session, bad)
    assert session.current == before


def test_library_search_sort_and_offline_filter_keep_original_inclusion(saved_shoot):
    session, _, _ = saved_shoot
    first = session.current.active_sequence
    project = session.current.duplicate_edit(first)
    second = project.active_sequence
    project = project.with_label(first, 'Zulu', 'orange').with_label(second, 'Dawn', 'green').with_included(first, False)
    rows = list(library_rows(project, scan_project(project)))
    assert [row.ref for row in filter_rows(rows, order='label')] == [second, first]
    assert [row.ref for row in filter_rows(rows, 'zULu', 'orange')] == [first]
    assert [row.ref for row in filter_rows(rows, category='excluded')] == [first]
    assert [row.ref for row in filter_rows(rows, category='selected')] == [second]
    assert [row.ref for row in filter_rows(rows, search='Edit 2')] == [second]
    moved = project.move_sequence(second, -1)
    assert next(library_rows(moved, scan_project(moved))).edit_title == 'Edit 2 · Dawn · Green'
    assert all(row.offline and row.original_count == 5 for row in filter_rows(library_rows(project, []), category='offline'))
    assert project.selected_sequences == (second,) and project.display_order == (first, second)


def test_recent_projects_are_bounded_and_keep_thumbnails_without_reopening_originals(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    path = tmp_path / 'first.tlmaker'
    entry = Recent(path, 1, 3, b'\x11\x55\x77', 1, 1)
    update_recent(path, entry=entry)
    update_recent(path, entry=Recent(path, 2, 4))
    assert recent_projects() == [replace(entry, opened_ns=2, count=4)]
    for index in range(3, 25):
        path = tmp_path / f'{index}.tlmaker'
        update_recent(path, entry=Recent(path, index, 1))
    records = recent_projects()
    assert len(records) == 20 and records[0].path == path and records[-1].opened_ns == 5
    update_recent(path)
    assert path not in {row.path for row in recent_projects()}
    with pytest.raises(ValueError):
        Recent(path, 1, 3, b'x', 10, 10)


def test_template_omits_paths_and_blocks_pixel_corrections_on_another_shoot(saved_shoot, tmp_path, monkeypatch):
    session, root, _ = saved_shoot
    first = session.current.active_sequence
    other = shoot(tmp_path / 'new', 'B')
    other_ref = SequenceRef.of(other)
    target = capture_sources(Project(str(other.directory), selected_sequences=(other_ref,), active_sequence=other_ref), [other])
    source = apply_edit(session, {'clip': 1, 'crop': {'crop_enabled': True, 'crop_width': 100, 'crop_height': 50},
                                  'notes': 'Private', 'settings': {'output_fps': 30, 'output_basename': 'Secret'}})
    monkeypatch.setattr(project_library, 'inspect_file', lambda *_: {'width': 640, 'height': 480})
    monkeypatch.setattr(tool_settings, 'inspect_file', lambda *args, **kwargs: {'width': 800, 'height': 600})
    template = ProjectTemplate.capture(source, session.sequences, first)
    directory = tmp_path / 'templates'
    path = save_template('Sunrise', template, directory)
    assert all(item not in path.read_text() for item in (str(root), 'Private', 'Secret', 'overwrite', 'output_folder', 'clip_id'))
    assert list_templates(directory) == ['Sunrise']
    restored = load_template('Sunrise', directory)
    report, denied = review_template(target, [other], restored)
    assert not report['compatible'] and denied is None and 'dimensions' in report['issues'][0]['error']
    report, approved = review_template(target, [other], restored, delivery_only=True)
    assert report['compatible'] and approved.settings.output_fps == 30
    assert approved.known_refs() == target.known_refs() and approved.selected_sequences == (other_ref,)
    assert approved.crops == () and approved.settings.output_basename == ''
    with pytest.raises(FileExistsError):
        save_template('Sunrise', restored, directory)
    data = json.loads(path.read_text())
    data['settings']['output_folder'] = '/external'
    with pytest.raises(ValueError):
        ProjectTemplate.from_dict(data)


@pytest.fixture
def correction_template(saved_shoot, tmp_path, monkeypatch):
    session, _, _ = saved_shoot
    source = apply_edit(session, {'clip': 1, 'crop': {'crop_enabled': True, 'crop_width': 100, 'crop_height': 50}})
    monkeypatch.setattr(project_library, 'inspect_file', lambda *_: {'width': 640, 'height': 480})
    monkeypatch.setattr(tool_settings, 'inspect_file', lambda *args, **kwargs: {'width': 640, 'height': 480})
    template = ProjectTemplate.capture(source, session.sequences, source.active_sequence)
    shoot_b = shoot(tmp_path / 'different-shoot', 'B')
    original = SequenceRef.of(shoot_b)
    project = capture_sources(Project(str(shoot_b.directory), selected_sequences=(original,),
                                      active_sequence=original), [shoot_b])
    target = ProjectSession(project.duplicate_edit(original).with_included(original, False))
    target.set_catalog(scan_project(target.current))
    return target, template, shoot_b.directory


def test_template_corrections_apply_only_to_included_edit_of_another_shoot(correction_template, tmp_path):
    session, template, _ = correction_template
    initial = session.current
    first, duplicate = initial.display_order
    folder = tmp_path / 'library'
    save_template('Landscape', template, folder)
    report = template_action(session, 'review', 'Landscape', folder)['template']
    assert report['compatible'] and report['changes'] == [{'clip_id': duplicate.instance_id, 'tools': ['crop']}]
    template_action(session, 'apply', 'Landscape', folder, token=report['token'])
    edited = session.current
    assert edited.settings_for(first) == initial.settings_for(first)
    assert edited.settings_for(duplicate).crop_width == 100
    assert edited.selected_sequences == initial.selected_sequences == (duplicate,)
    assert edited.clips == initial.clips and session.undo() == initial


@pytest.mark.parametrize('delivery_only', [True, False])
def test_template_warns_only_for_a_different_effective_rate_on_an_included_edit(correction_template, delivery_only):
    session, template, _ = correction_template
    initial = session.current
    original, duplicate = initial.display_order
    default = template.settings.input_fps
    # The excluded original keeps its override. The duplicate inherits the template's default.
    project = replace(initial, settings=replace(initial.settings, input_fps=20),
                      timings=((original, Timing(input_fps=10)),))
    for override in (None, default, 12):
        edited = (project if override is None else replace(project, timings=project.timings + (
            (duplicate, Timing(input_fps=override, hold_seconds=1)),)))
        report, candidate = review_template(edited, session.sequences, template, delivery_only=delivery_only)
        assert report['compatible'] and candidate.settings.input_fps == default
        assert candidate.settings_for(duplicate).input_fps == (override or default)
        assert candidate.timings == edited.timings and candidate.settings_for(original).input_fps == 10
        if override == 12:
            issue, = report['issues']
            assert issue['clip_id'] == duplicate.instance_id and not issue['error']
            assert '12 fps' in issue['warning']
        else:
            assert report['issues'] == []


def test_template_groups_preserved_input_rates_for_many_edits(saved_shoot):
    session, _, _ = saved_shoot
    project = session.current
    ref = project.active_sequence
    template = ProjectTemplate.capture(project, session.sequences, ref)
    for _ in range(12):
        project = project.duplicate_edit(ref)
    project = replace(project, timings=tuple((item, Timing(input_fps=12 + i % 2))
                                              for i, item in enumerate(project.selected_sequences)))
    report, candidate = review_template(project, scan_project(project), template)
    assert candidate == project
    issue, = report['issues']
    assert '12 other included edits' in issue['warning'] and not issue['error']
    assert issue['clip_id'] == project.clips[0].id


def test_template_checks_target_files_again_before_applying(correction_template, tmp_path):
    session, template, root = correction_template
    initial = session.current
    folder = tmp_path / 'library'
    save_template('Studio', template, folder)
    report = template_action(session, 'review', 'Studio', folder)['template']
    # An equal-size rewrite outside the three sample hashes still invalidates approval.
    (root / 'B002.png').write_bytes(b'x' * 50)
    with pytest.raises(ValueError, match='Review'):
        template_action(session, 'apply', 'Studio', folder, token=report['token'])
    (root / 'B003.png').write_bytes(b'x' * 50)
    with pytest.raises(ValueError, match='original photos changed'):
        template_action(session, 'review', 'Studio', folder)
    assert template_action(session, 'review', 'Studio', folder, delivery_only=True)['template']['compatible']
    assert session.current == initial and not session.can_undo


def test_template_rejects_changes_during_geometry_check(correction_template, monkeypatch):
    session, template, root = correction_template
    def replace_photograph(*args, **kwargs):
        reviewed = tool_settings.review_transfer(*args, **kwargs)
        (root / 'B004.png').write_bytes(b'changed during review')
        return reviewed
    monkeypatch.setattr(project_library, 'review_transfer', replace_photograph)
    with pytest.raises(ValueError, match='photos changed while checking'):
        review_template(session.current, session.sequences, template)
    assert not session.can_undo


def test_template_review_and_apply_cli_and_automation(saved_shoot, tmp_path, capsys):
    session, _, source = saved_shoot
    library = tmp_path / 'settings'
    target = tmp_path / 'target.tlmaker'
    save_project(replace(session.current, settings=replace(session.current.settings, output_fps=30)), target)
    common = ['--name', 'First', '--directory', str(library), '--json']
    assert main(['template-save', str(source), *common]) == 0
    capsys.readouterr()
    assert main(['template-review', str(target), *common]) == 0
    review = json.loads(capsys.readouterr().out)['template']
    result = tmp_path / 'result.tlmaker'
    assert main(['template-apply', str(target), *common, '--token', review['token'], '--save-as', str(result)]) == 0
    assert load_project(target).settings.output_fps == 30 and load_project(result).settings.output_fps == 24
    server = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        state = server.project_open(target)
        assert server.template_list(str(library)) == {'templates': ['First']}
        args = dict(session_id=state['session_id'], expected_revision=state['revision'], name='First', directory=str(library))
        report = server.project_template(**args, action='review')
        with pytest.raises(ValueError, match='Review'):
            server.project_template(**args, action='apply', token='stale')
        assert server.project_template(**args, action='apply', token=report['template']['token'])['revision'] > state['revision']
    finally:
        server.close()


def test_templates_keep_custom_delivery_comments_and_paths_private(saved_shoot):
    session, root, _ = saved_shoot
    source = replace(session.current, settings=replace(session.current.settings, metadata_mode='custom',
                     metadata_comment=f'Personal details and the source path {root}'))
    template = ProjectTemplate.capture(source, session.sequences, source.active_sequence)
    payload = json.dumps(template.to_dict())
    assert str(root) not in payload and 'Personal details' not in payload
    assert 'metadata_comment' not in payload and 'metadata_mode' not in payload
