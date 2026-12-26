"""Metadata-only photo review and extension, including independent edits and stale input."""
from concurrent.futures import CancelledError
from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

from timelapse_maker import source_changes
from timelapse_maker.automation import AutomationService
from timelapse_maker.cli import main
from timelapse_maker.engine import find_sequences
from timelapse_maker.operations import ProjectSession, scan_project
from timelapse_maker.project import Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.relink import capture_sources
from timelapse_maker.source_changes import extend_sources, review_sources
from test_project_sources import shoot


@pytest.fixture
def recorded(tmp_path):
    photo = shoot(tmp_path / 'photos')
    ref = SequenceRef.of(photo)
    timing = Timing(hold_seconds=.5, trim_cuts=((1, 2),), ramp_nodes=((3, .5),))
    project = Project(str(photo.directory), selected_sequences=(ref,), active_sequence=ref,
                      markers=((ref, (2,)),), timings=((ref, timing),))
    return capture_sources(project, [photo])


def _append(project, count=2):
    folder = Path(project.input_folder)
    for number in range(6, 6 + count):
        (folder / f'A{number:03d}.png').write_bytes(bytes([number]) * 50)
    return folder


def test_extension_is_opt_in_for_all_instances_and_keeps_cuts_holds_and_nodes(recorded, tmp_path):
    first = recorded.active_sequence
    project = recorded.duplicate_edit(first)
    second = project.active_sequence
    project = replace(project, timings=((first, project.timings[0][1]), (second, Timing(trim_end=3))))
    session = ProjectSession(project)
    session.set_catalog(scan_project(project))
    assert review_sources(project)['clips'] == []
    _append(project)
    report = review_sources(project)
    row, = report['clips']
    assert row['status'] == 'append' and row['appended'] == 2
    automatic, fixed = row['effects']
    assert automatic['cuts'] == 1 and automatic['source_nodes'] == 1 and automatic['hold_frames'] == 12
    assert (automatic['output_frames'], automatic['new_output_frames']) == (16, 18)
    assert fixed['fixed_out'] and fixed['output_frames'] == fixed['new_output_frames'] == 4
    assert [row.frame_count for row in scan_project(project)] == [5, 5]
    edited = extend_sources(project, report, [row['clip_id']])
    assert edited.markers == project.markers and edited.timings == project.timings
    assert edited.clips[0].source is edited.clips[1].source
    assert edited.selected_sequences == (first, second)
    session.set_catalog(scan_project(edited), project=edited)
    assert [item.frame_count for item in session.sequences] == [7, 7]
    assert session.undo() == project and [item.frame_count for item in session.sequences] == [5, 5]
    assert session.redo() == edited and [item.frame_count for item in session.sequences] == [7, 7]
    path = tmp_path / 'extended.tlmaker'
    session.save(path)
    assert load_project(path) == edited and review_sources(load_project(path))['clips'] == []


def test_extension_reports_each_distinct_clock_and_groups_identical_outputs(recorded):
    from timelapse_maker.variants import edit_variant
    pair = edit_variant(recorded, dict(action='duplicate', name='Portrait'))
    faster = edit_variant(pair, dict(action='duplicate', name='48 fps'))
    faster = replace(faster, settings=replace(faster.settings, output_fps=48))
    stills = edit_variant(faster, dict(action='duplicate', name='Photos'))
    project = edit_variant(stills, dict(action='configure', kind='photos', format='png', mode='retained'))
    _append(project)
    review = review_sources(project)
    row, = review['clips']
    retained, standard, fast = row['effects']
    assert retained['outputs'] == ['Photos'] and retained['retained']
    assert (retained['output_frames'], retained['new_output_frames'], retained['hold_frames']) == (4, 6, 0)
    assert standard['outputs'] == ['Master', 'Portrait']
    assert (standard['output_frames'], standard['new_output_frames'], standard['hold_frames']) == (16, 18, 12)
    assert fast['outputs'] == ['48 fps']
    assert (fast['output_frames'], fast['new_output_frames'], fast['hold_frames']) == (32, 36, 24)
    extended = extend_sources(project, review, [row['clip_id']])
    assert extended.variants == project.variants and extended.active_variant == project.active_variant


def test_extension_end_hold_uses_actual_last_output_including_trailing_cuts_and_rate_conversion(recorded):
    duplicate = recorded.duplicate_edit(recorded.active_sequence)
    fixed = Timing(input_fps=48, hold_seconds=.5, trim_end=4, trim_cuts=((4, 5),))
    original, timing = recorded.timings[0]
    project = replace(duplicate, timings=((original, replace(timing, input_fps=48)),
                                          (duplicate.active_sequence, fixed)))
    _append(project)
    row, = review_sources(project)['clips']
    moving, stopped = row['effects']
    assert (moving['last_source'], moving['new_last_source']) == (4, 6)
    assert (moving['hold_source'], moving['new_hold_source']) == (3, 5)
    # Kept indices 0..3 at half speed in output ticks end on source index 2.
    assert stopped['fixed_out'] and stopped['hold_source'] == stopped['new_hold_source'] == 2
    assert stopped['hold_frames'] == moving['hold_frames'] == 12


def test_watch_ignores_empty_appends_and_project_only_edits_and_cannot_approve(recorded):
    last = _append(recorded) / 'A007.png'
    last.write_bytes(b'')
    assert not review_sources(recorded, for_watch=True)['clips']
    assert review_sources(recorded)['clips'][0]['status'] == 'pending'
    last.write_bytes(b'new photograph')
    notice = review_sources(recorded, for_watch=True)
    row, = notice['clips']
    assert row['status'] == 'append' and row['appended'] == 2
    assert notice == review_sources(replace(recorded, notes='Finished drawing'), for_watch=True)
    with pytest.raises(ValueError, match='stale'):
        extend_sources(recorded, notice, [row['clip_id']])
    assert review_sources(recorded)['clips'][0]['effects']


@pytest.mark.parametrize('bad', ['deleted', 'size', 'sample', 'empty', 'gap'])
def test_review_does_not_authorize_replacement_or_incomplete_writes(recorded, bad):
    folder = _append(recorded)
    if bad == 'deleted':
        (folder / 'A002.png').unlink()
    elif bad == 'size':
        (folder / 'A002.png').write_bytes(b'changed')
    elif bad == 'sample':
        (folder / 'A003.png').write_bytes(b'x' * 50)
    elif bad == 'empty':
        (folder / 'A006.png').write_bytes(b'')
    elif bad == 'gap':
        (folder / 'A006.png').unlink()
    report = review_sources(recorded)
    row, = report['clips']
    assert row['status'] == {'empty': 'pending', 'gap': 'gap'}.get(bad, 'changed')
    if bad == 'gap':
        assert row['gaps'] == [(6, 6)]
    if bad == 'sample':
        assert row['changed'] == ['A003.png']
    with pytest.raises(ValueError, match='contiguous'):
        extend_sources(recorded, report, [row['clip_id']])
    assert len(recorded.clips[0].source.frames) == 5


def test_extension_stops_at_an_existing_clip_boundary_even_when_gap_is_filled(tmp_path):
    for number in (1, 2, 4, 5):
        (tmp_path / f'A{number:03d}.png').write_bytes(b'photo')
    catalog = find_sequences(tmp_path)
    project = capture_sources(Project(str(tmp_path), selected_sequences=tuple(map(SequenceRef.of, catalog))), catalog)
    gap, = review_sources(project)['clips']
    assert gap['gaps'] == [(3, 3)]
    (tmp_path / 'A003.png').write_bytes(b'missing')
    review = review_sources(project)
    change, = review['clips']
    assert change['appended'] == 1
    extended = extend_sources(project, review, [change['clip_id']])
    assert [len(clip.source.frames) for clip in extended.clips] == [3, 2]
    assert [row.frame_count for row in scan_project(extended)] == [3, 2]


def test_stale_review_changed_while_applying_cancel_and_scope_rejection(recorded, monkeypatch):
    folder = _append(recorded)
    review = review_sources(recorded)
    ids = [recorded.clips[0].id]
    with pytest.raises(CancelledError):
        extend_sources(recorded, review, ids, lambda: True)
    def reject(path):
        if Path(path).name == 'A007.png':
            raise PermissionError('outside roots')
    with pytest.raises(PermissionError):
        review_sources(recorded, check_path=reject)
    with pytest.raises(ValueError, match='stale'):
        extend_sources(recorded.with_markers(recorded.active_sequence, (3,)), review, ids)
    last = folder / 'A007.png'
    stamp = last.stat()
    last.write_bytes(b'x' * 50)
    os.utime(last, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    with pytest.raises(ValueError, match='stale'):
        extend_sources(recorded, review, ids)
    current = review_sources(recorded)
    def race(*args):
        candidate = capture_sources(*args)
        last.write_bytes(b'late change')
        return candidate
    monkeypatch.setattr(source_changes, 'capture_sources', race)
    with pytest.raises(ValueError, match='during extension'):
        extend_sources(recorded, current, ids)
    assert len(recorded.clips[0].source.frames) == 5


def test_automation_and_cli_use_the_same_source_review_without_mutating_the_open_project(recorded, tmp_path, capsys):
    path = tmp_path / 'recorded.tlmaker'
    save_project(recorded, path)
    _append(recorded)
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_open(str(path))
        sid, revision = opened['session_id'], opened['revision']
        review = service.project_sources_review(sid, revision)['review']
        clip = review['clips'][0]['clip_id']
        assert main(['review-sources', str(path), '--json']) == 0
        assert json.loads(capsys.readouterr().out)['token'] == review['token']
        applied = service.project_extend_sources(sid, revision, review, [clip])
        assert applied['clips'][0]['frame_count'] == 7 and applied['revision'] == revision + 1
        assert service.project_history(sid, applied['revision'], 'undo')['clips'] == opened['clips']
        assert load_project(path) == recorded
        receipt = tmp_path / 'review.json'
        receipt.write_text(json.dumps(review))
        assert main(['extend-sources', str(path), '--json', '--review', str(receipt), '--clip', clip]) == 0
        assert json.loads(capsys.readouterr().out)['clips'][0]['frame_count'] == 7
        assert service.project_inspect(sid)['clips'][0]['frame_count'] == 5
    finally:
        service.close()
