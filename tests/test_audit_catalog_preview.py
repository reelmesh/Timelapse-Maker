"""Catalog lookup bounds and shared preview selection, without media decoding."""
from dataclasses import replace

import pytest

from timelapse_maker import operations
from timelapse_maker.engine import Sequence
from timelapse_maker.operations import ProjectFile, ProjectSession, apply_edit, preview_target, scan_project
from timelapse_maker.project import Crop, Project, SequenceRef, Timing
from test_timeline import project_for, sequence


@pytest.mark.parametrize('action', ['edit', 'save', 'scan'])
def test_catalog_builds_lookup_maps_once_per_validation(tmp_path, monkeypatch, action):
    catalog = tuple(Sequence(tmp_path, f'C{i}_', '.png', 0, 3,
                             (tmp_path / f'C{i}_000.png', tmp_path / f'C{i}_001.png'))
                    for i in range(1000))
    refs = tuple(map(SequenceRef.of, catalog))
    project = Project(input_folder=str(tmp_path), selected_sequences=refs,
                      timings=tuple((ref, Timing(trim_start=1)) for ref in refs))
    session = ProjectSession(project)
    session.sequences = catalog
    counts = dict(maps=0, refs=0)
    original_maps, original_refs = Project.override_maps, Project.known_refs
    def maps(self):
        counts['maps'] += 1
        return original_maps(self)
    def known(self):
        counts['refs'] += 1
        return original_refs(self)
    monkeypatch.setattr(Project, 'override_maps', maps)
    monkeypatch.setattr(Project, 'known_refs', known)
    monkeypatch.setattr(operations, 'scan_tree', lambda *_: list(catalog))
    monkeypatch.setattr(ProjectFile, 'save', lambda *_args, **_kwargs: None)
    if action == 'edit':
        apply_edit(session, {'settings': {'output_fps': 30},
                             'select': [clip.id for clip in reversed(project.clips)]})
        assert session.current.selected_sequences == tuple(reversed(refs))
    elif action == 'save':
        session.save(tmp_path / 'project.tlmaker')
    else:
        assert scan_project(project) == list(catalog)
    assert counts['maps'] == 1
    assert counts['refs'] <= 6


def test_lookup_maps_preserve_override_order_and_do_not_cross_snapshots():
    a = sequence('A', 4)
    ref = SequenceRef.of(a)
    project = Project(crops=((ref, Crop(True, 2, 3, 20, 30)),),
                      timings=((ref, Timing(trim_start=1)),))
    mapped = project.settings_for(ref, overrides=project.override_maps())
    assert mapped == project.settings_for(ref)
    assert (mapped.crop_x, mapped.crop_y, mapped.crop_width, mapped.trim_start) == (2, 3, 20, 1)
    changed = replace(project, timings=((ref, Timing(trim_start=2)),))
    assert changed.settings_for(ref, overrides=changed.override_maps()).trim_start == 2
    assert project.settings_for(ref).trim_start == 1


@pytest.mark.parametrize('action', ['edit', 'save', 'scan'])
def test_invalid_online_timing_still_rejected_and_offline_timing_retained(tmp_path, monkeypatch, action):
    a = sequence('A', 4)
    ar = SequenceRef.of(a)
    offline = replace(ar, prefix='Offline')
    project = Project(input_folder=str(tmp_path), selected_sequences=(ar, offline),
                      timings=((offline, Timing(trim_start=99)),))
    session = ProjectSession(project)
    session.sequences = (a,)
    apply_edit(session, {'settings': {'output_fps': 30}})
    assert session.current.settings_for(offline).trim_start == 99
    bad = replace(session.current, timings=(*project.timings, (ar, Timing(trim_start=99))))
    session = ProjectSession(bad)
    session.sequences = (a,)
    monkeypatch.setattr(operations, 'scan_tree', lambda *_: [a])
    monkeypatch.setattr(operations, 'find_sequences', lambda *_: [])
    with pytest.raises(ValueError):
        if action == 'edit':
            apply_edit(session, {'settings': {'output_fps': 25}})
        elif action == 'save':
            session.save(tmp_path / 'invalid.tlmaker')
        else:
            scan_project(bad)
    assert session.current == bad and session.revision == 0
    assert not (tmp_path / 'invalid.tlmaker').exists()


def test_preview_target_reordered_boundaries_holds_and_excluded_clip():
    a, b = sequence('A', 10), sequence('B', 7)
    project = project_for(a, b)
    session = ProjectSession(project)
    session.sequences = (a, b)
    for tick, expected, local, source, hold in ((0, b, 0, 1, False), (8, b, 8, 3, True),
                                              (9, a, 0, 2, False), (13, a, 4, 6, True)):
        selected, frame, position = preview_target(session, timeline=True, output_frame=tick)
        assert selected == expected and frame == local
        assert position == {'output_frame': tick, 'output_frames': 14,
                            'clip_id': session.clip_id(SequenceRef.of(expected)),
                            'local_frame': local, 'source_index': source, 'hold': hold}
    session.select((SequenceRef.of(b),))
    assert preview_target(session, clip_id=session.clip_id(SequenceRef.of(a)), output_frame=2) == (a, 2, None)
    session.sequences = (b,)
    with pytest.raises(ValueError, match='offline'):
        preview_target(session, clip_id=session.clip_id(SequenceRef.of(a)))


@pytest.mark.parametrize('arguments', [{}, {'timeline': True, 'clip_id': 'id'}, {'timeline': 1},
                                       {'timeline': True, 'output_frame': -1}, {'clip_id': 'missing'}])
def test_preview_target_rejects_invalid_selection(arguments):
    a, b = sequence('A', 10), sequence('B', 7)
    session = ProjectSession(project_for(a, b))
    session.sequences = (a, b)
    with pytest.raises(ValueError):
        preview_target(session, **arguments)
