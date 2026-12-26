"""Source-photo identity through automatic review, navigation and one-step approval."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker import review_analysis, review_ui
from timelapse_maker.app import Gdk, MainWindow
from timelapse_maker.engine import TimingMap
from timelapse_maker.frame_review import analyze, candidate
from timelapse_maker.operations import ProjectSession, scan_project
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.relink import capture_sources
from timelapse_maker.runner import FFmpegRunner
from test_frame_review import decide, duplicates, review, sample, saved_shoot
from test_frame_review_ui import _only_duplicates, _settle, desktop
from test_project_sources import shoot


def _auto(tmp_path, duplicate, *, reference=None, hold=0, output=24):
    root = tmp_path / 'take'
    sequence = shoot(root)
    sequence.frames[duplicate].write_bytes(sequence.frames[0].read_bytes())
    ref = SequenceRef.of(sequence)
    project = Project(input_folder=str(root), active_sequence=ref, selected_sequences=(ref,))
    project = replace(project, settings=replace(project.settings, hold_seconds=hold, output_fps=output))
    project = capture_sources(project, [sequence])
    report = analyze(project, [sequence], project.clips[0].id, runner=FFmpegRunner(), preferences={},
                     rules=['duplicate'], workflow='artwork' if reference is not None else 'landscape',
                     policy='automatic', automatic_rules=['duplicate'], exclude_duplicates=True, reference=reference)
    updated = candidate(project, [sequence], report, automatic=True)
    return updated, TimingMap(project.settings, 5), TimingMap(updated.settings_for(ref), 5)


@pytest.mark.parametrize(('duplicate', 'output'), [(4, 24), (1, 12)])
def test_automatic_duplicate_review_preserves_the_picture_under_the_end_hold(tmp_path, duplicate, output):
    # At 12 fps the earlier duplicate changes which source quantizes to the last output frame.
    project, before, after = _auto(tmp_path, duplicate, hold=2, output=output)
    assert before.hold_frames == after.hold_frames == 2 * output
    assert before.source_index(before.output_frames - 1) == after.source_index(after.output_frames - 1) == 4
    assert project.markers_for(project.active_sequence) == (duplicate,)
    assert project.review_decisions[0].action == 'mark'


def test_safe_duplicate_can_still_be_cut_before_a_hold(tmp_path):
    project, before, after = _auto(tmp_path, 1, hold=2)
    assert before.output_frames == after.output_frames + 1
    assert after.source_index(after.output_frames - 1) == 4
    assert project.review_decisions[0].action == 'exclude'


def test_automatic_artwork_review_marks_a_duplicate_comparison_photo(tmp_path):
    project, before, after = _auto(tmp_path, 3, reference=3)
    assert after.output_frames == before.output_frames
    assert project.markers_for(project.active_sequence) == (3,)
    assert project.review_decisions[0].action == 'mark'


@pytest.mark.parametrize('count', [5, 18])
@pytest.mark.parametrize(('point', 'rule'), [(30, 'dust'), (249, 'hot_pixel')])
def test_persistent_spot_opens_a_photo_with_the_actual_defect(count, point, rule):
    affected = sample(point=point)
    photos = [affected] * count
    photos[count // 2] = sample()
    finding, = review_analysis._spots(photos, lambda: False)
    assert finding.rule == rule
    assert photos[finding.source_index] is affected
    assert abs(finding.source_index - count // 2) == 1


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_activating_a_finding_uses_the_activated_row_not_the_previous_selection(desktop):
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    assert dialog.selection.get_selected() == 0
    dialog.listview.emit('activate', 1)
    desktop._review_frame.assert_called_once_with(desktop.history.current.active_sequence, 3)
    assert dialog.selection.get_selected() == 1
    match = next(button for button in dialog.photos if button.get_tooltip_text() == 'A001.png')
    match.emit('clicked')
    desktop._review_frame.assert_called_with(desktop.history.current.active_sequence, 0)
    dialog.action.set_selected(dialog._actions.index('exclude'))
    assert set(dialog.choices) == {3}


def test_approval_preserves_transient_duplicate_and_does_not_confuse_output_ticks_with_sources(duplicates):
    session, _, _ = duplicates
    original = session.current.active_sequence
    before = replace(session.current.duplicate_edit(original), active_sequence=original)
    duplicate = before.selected_sequences[1]
    session = ProjectSession(before)
    session.set_catalog(scan_project(before))
    report = analyze(before, session.sequences, session.clip_id(duplicate), runner=FFmpegRunner(),
                     preferences={}, rules=['duplicate'])
    proposal = candidate(before, session.sequences, report, [dict(source_index=3, action='exclude')])
    # Show original selected source 3. Since then the user has returned to Edit at output tick 3.
    owner = SimpleNamespace(history=session, active_ref=duplicate, _preview_index=3,
                            _preview_timing=TimingMap(before.settings_for(duplicate), 5),
                            _scan_busy=False, _rendering=False, _finish_crop_entry=lambda: True,
                            _apply_project=Mock(), _review_frame=Mock())
    owner._apply_review_project = lambda project: MainWindow._apply_review_project(owner, project)
    dialog = SimpleNamespace(owner=owner, session=session, report=report, choices={3: 'exclude'},
                             current_clip=next(c for c in before.clips if c.id == report.clip_id),
                             _ready=lambda: True, _last_navigation=3)
    assert review_ui.ReviewWindow._commit(dialog, proposal)
    owner._apply_project.assert_called_once_with(proposal.at_selection(duplicate))
    owner._review_frame.assert_not_called()
    assert session.current == proposal and session.current.active_sequence == original
    assert session.current.settings_for(duplicate).trim_cuts == ((3, 4),)
    assert session.undo() == before and not session.can_undo
    assert session.redo() == proposal


@pytest.mark.parametrize('already_cut', [False, True])
def test_review_can_restore_the_original_of_a_replaced_photo_and_undo(duplicates, already_cut):
    session, _, _ = duplicates
    ref = session.current.active_sequence
    other, chosen = (1, 'previous', 0, 0), (3, 'previous', 2, 2)
    settings = replace(session.current.settings, gap_repairs=(other, chosen),
                       trim_cuts=((3, 4),) if already_cut else ())
    before = replace(session.current, settings=settings)
    session.commit(before)
    if not already_cut:
        excluded = decide(session, review(session), {'source_index': 3, 'action': 'exclude'})
        assert excluded.settings_for(ref).gap_repairs == (other,)
        assert excluded.settings_for(ref).trim_cuts == ((3, 4),)
        assert session.undo() == before and session.redo() == excluded
    previous = session.current
    restored = decide(session, review(session), {'source_index': 3, 'action': 'restore'})
    assert restored.settings_for(ref).gap_repairs == (other,)
    assert not restored.settings_for(ref).trim_cuts
    assert TimingMap(restored.settings_for(ref), 5).source_index(3) == 3
    assert session.undo() == previous


def test_review_cannot_discard_a_neighbours_replacement_to_exclude_its_source(duplicates):
    session, _, _ = duplicates
    settings = replace(session.current.settings, gap_repairs=((2, 'next', 3, 3),))
    before = replace(session.current, settings=settings)
    session.commit(before)
    with pytest.raises(ValueError, match='neighbour across a cut'):
        decide(session, review(session), {'source_index': 3, 'action': 'exclude'})
    assert session.current == before


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_replacement_removal_is_explicit_and_can_be_declined(desktop):
    session = desktop.history
    settings = replace(session.current.settings, gap_repairs=((3, 'previous', 2, 2),))
    before = replace(session.current, settings=settings)
    session.commit(before)
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    dialog.selection.set_selected(1)
    dialog.action.set_selected(dialog._actions.index('exclude'))
    dialog.apply.emit('clicked')
    _settle(dialog)
    alert = dialog.confirmation
    assert alert and 'Remove the existing replacement' in alert.get_body()
    alert.emit('response', 'back')
    alert.force_close()
    _settle(dialog)
    assert session.current == before
    desktop._apply_review_project.assert_not_called()
