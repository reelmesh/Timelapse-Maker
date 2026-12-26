"""Desktop review never changes an edit while reviewing or through stale approvals."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio
from timelapse_maker import review_ui, review_analysis
from timelapse_maker.frame_review import ReviewDecision
from test_frame_review import duplicates, sample, saved_shoot
from test_m3_viewer import until
from test_relink_ui import window_for_test, settle
from test_workspace import confirm_import, wait_preview


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def desktop(duplicates, tmp_path, monkeypatch):
    session, _, _ = duplicates
    window = window_for_test()
    window.history = session
    window.sequences = session.sequences
    window._review_frame = Mock(return_value=True)
    window._finish_review = Mock()
    window._begin_review = Mock(return_value=True)
    window._delivery_released = Mock(return_value=True)
    window._preview_cache_root = lambda: tmp_path / 'cache'
    window._apply_review_project = Mock(side_effect=lambda project: session.commit(project) or True)
    monkeypatch.setattr(review_ui, 'read_preferences', lambda **_: {'values': {
        'review-policy': 'suggest', 'review-automatic-rules': 'duplicate', 'review-exclude-duplicates': False}})
    monkeypatch.setattr(review_analysis, '_sample', lambda path, *_: sample(120 + 8 * int(path.stem[1:])))
    try:
        yield window
    finally:
        review_ui.close(window)
        window.destroy()
        settle()


def _only_duplicates(dialog):
    for key, widget in dialog.rules.items():
        widget.set_active(key == 'duplicate')


def _settle(dialog):
    for _ in range(8):
        settle()
        if dialog._runner is None and dialog._checking is None:
            break
    assert not dialog._runner and not dialog._checking, dialog.status.get_label()


def _respond(dialog, response):
    alert = dialog.confirmation
    assert alert and alert.get_default_response() == 'back'
    alert.emit('response', response)
    alert.force_close()
    _settle(dialog)


@pytest.mark.parametrize('stale', [True, False])
def test_review_waits_for_playback_allows_navigation_and_requires_current_approval(desktop, stale):
    window = desktop
    initial = window.history.current
    dialog = review_ui.present(window)
    _only_duplicates(dialog)
    assert dialog.mode == 'suggest' and not dialog._runner
    window._delivery_released.return_value = False
    dialog.start.emit('clicked')
    settle()
    assert dialog._runner and not dialog.report and window._delivery_released.called
    window._delivery_released.return_value = True
    _settle(dialog)
    assert len(dialog.report.findings) == 2, dialog.status.get_label()
    assert window._finish_review.called and not window._apply_review_project.called
    dialog.selection.set_selected(1)
    dialog.goto.emit('clicked')
    window._review_frame.assert_called_with(initial.active_sequence, 3)
    dialog.action.set_selected(dialog._actions.index('exclude'))
    dialog.note.set_text('A repeated file')
    dialog.features['lock'].set_active(True)
    assert dialog.apply.get_sensitive()
    dialog.apply.emit('clicked')
    _settle(dialog)
    alert = dialog.confirmation
    assert alert.get_default_response() == 'back'
    assert 'Lock the camera' in alert.get_body() and 'Enable Stabilize' in alert.get_body()
    assert 'Pace by visible progress' not in alert.get_body()
    assert window.history.current == initial
    if stale:
        window.history.commit(replace(initial, notes='changed elsewhere'))
    alert.emit('response', 'apply')
    alert.force_close()
    _settle(dialog)
    if stale:
        window._apply_review_project.assert_not_called()
        assert 'changed' in dialog.status.get_label()
    else:
        edited = window.history.current
        settings = edited.settings_for(initial.active_sequence)
        assert settings.trim_cuts == ((3, 4),) and settings.stabilize_enabled
        assert edited.review_decisions[0].note == 'A repeated file'
        window._apply_review_project.assert_called_once()
        assert window.history.undo() == initial


def test_workflow_does_not_activate_automatic_changes_and_report_only_disables_edits(desktop):
    dialog = review_ui.present(desktop)
    dialog.policy.set_selected(2)
    dialog.workflow.set_selected(1)
    assert dialog.policy.get_selected() == 0
    dialog.policy.set_selected(1)
    dialog.start.emit('clicked')
    _settle(dialog)
    assert dialog.photos.get_first_child()
    assert not dialog.action.get_sensitive() and not dialog.apply.get_sensitive()
    assert not dialog.preset.get_sensitive()
    desktop._apply_review_project.assert_not_called()


def test_explicit_automatic_rules_mark_once_and_cancel_releases_window(desktop):
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.policy.set_selected(2)
    dialog.start.emit('clicked')
    _settle(dialog)
    desktop._apply_review_project.assert_called_once()
    edited = desktop.history.current
    assert edited.markers_for(edited.active_sequence) == (1, 3, 4)
    desktop._delivery_released.return_value = False
    dialog.start.emit('clicked')
    dialog.stop.emit('clicked')
    _settle(dialog)
    assert desktop._finish_review.call_count == 2
    assert desktop.history.current == edited


@pytest.mark.parametrize('change', ['rebound', 'offline', 'pending', 'dragging'])
def test_stale_report_cannot_navigate_or_apply_to_a_different_edit(desktop, change):
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    dialog.action.set_selected(dialog._actions.index('exclude'))
    if change == 'rebound':
        desktop._project_file = object()
    elif change == 'offline':
        desktop.sequences = ()
    elif change == 'pending':
        desktop.straighten_editor = SimpleNamespace(pending={'angle': '-'})
    else:
        desktop.transform_editor = SimpleNamespace(_drag=object())
    dialog.goto.emit('clicked')
    dialog.apply.emit('clicked')
    _settle(dialog)
    desktop._review_frame.assert_not_called()
    desktop._apply_review_project.assert_not_called()
    assert not dialog.confirmation and 'changed' in dialog.status.get_label()


@pytest.mark.parametrize('when', ['before', 'during'])
def test_review_does_not_apply_automatic_rules_after_preferences_change(desktop, monkeypatch, when):
    values = {'review-policy': 'automatic', 'review-automatic-rules': 'duplicate', 'review-exclude-duplicates': False}
    monkeypatch.setattr(review_ui, 'read_preferences', lambda **_: {'values': values})
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    assert dialog.mode == 'automatic'
    if when == 'before':
        values['review-exclude-duplicates'] = True
        dialog.start.emit('clicked')
        desktop._begin_review.assert_not_called()
    else:
        desktop._delivery_released.return_value = False
        dialog.start.emit('clicked')
        assert dialog._runner
        values['review-policy'] = 'report'
        desktop._delivery_released.return_value = True
        _settle(dialog)
        desktop._finish_review.assert_called_once()
    assert dialog.mode == ('report' if when == 'during' else 'suggest')
    assert not dialog.report and 'changed' in dialog.status.get_label()
    desktop._apply_review_project.assert_not_called()


def test_note_stays_with_one_correction_and_changed_batch_requires_new_approval(desktop, monkeypatch):
    monkeypatch.setattr(review_analysis, '_sample',
                        lambda path, *_: sample(65, tint=25) if path.name == 'A003.png' else sample())
    dialog = review_ui.present(desktop)
    for key, check in dialog.rules.items():
        check.set_active(key in ('exposure', 'colour'))
    dialog.start.emit('clicked')
    _settle(dialog)
    rows = {item.rule: i for i, item in enumerate(dialog.report.findings)}
    dialog.selection.set_selected(rows['exposure'])
    dialog.action.set_selected(dialog._actions.index('keyframe'))
    dialog.note.set_text('Sky')
    dialog.selection.set_selected(rows['colour'])
    assert not dialog.note.get_sensitive() and not dialog._actions[dialog.action.get_selected()]
    assert 'replaces' in dialog.reason.get_label()
    assert dialog.choices == {2: dict(source_index=2, rule='exposure', action='keyframe', note='Sky')}
    for rule in ['colour', 'exposure'] * 10 + ['colour']:
        dialog.selection.set_selected(rows[rule])
        model = dialog.action.get_model()
        dialog.action.set_selected(dialog._actions.index('keyframe'))
        assert dialog.action.get_model() is model
        assert 'replaces' not in dialog.reason.get_label()
        assert dialog.choices[2]['rule'] == rule and not dialog.choices[2]['note']
    dialog.apply.emit('clicked')
    _settle(dialog)
    alert = dialog.confirmation
    dialog.note.set_text('Changed while open')
    alert.emit('response', 'apply')
    alert.force_close()
    _settle(dialog)
    desktop._apply_review_project.assert_not_called()
    assert 'changed' in dialog.status.get_label() and not desktop.history.can_undo


def test_pending_review_protects_notes_and_workflow_choices_until_discard(desktop):
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    report = dialog.report
    dialog.action.set_selected(dialog._actions.index('keep'))
    dialog.note.set_text('Repeat deliberately')
    assert not dialog.inputs.get_sensitive() and not dialog.start.get_visible()
    assert dialog.discard.get_visible()
    dialog.start.emit('clicked')
    assert dialog.report is report and desktop._begin_review.call_count == 1
    # A model update can notify even though setup is insensitive.
    dialog.policy.set_selected(1)
    dialog.apply.emit('clicked')
    assert not dialog._checking and not dialog.confirmation and dialog.report is report
    dialog.policy.set_selected(0)
    dialog.close()
    _respond(dialog, 'back')
    assert desktop._review_dialog is dialog and dialog.choices[1]['note'] == 'Repeat deliberately'

    dialog.discard.emit('clicked')
    dialog.note.set_text('Reconsidered')
    _respond(dialog, 'discard')
    assert dialog.choices[1]['note'] == 'Reconsidered' and 'changed' in dialog.status.get_label()
    dialog.discard.emit('clicked')
    _respond(dialog, 'discard')
    assert not dialog.choices and not dialog.apply.get_sensitive()
    assert dialog.inputs.get_sensitive() and dialog.start.get_visible() and dialog.report is report

    dialog.features['lock'].set_active(True)
    assert dialog.discard.get_visible() and not dialog.inputs.get_sensitive()
    dialog.close()
    _respond(dialog, 'discard')
    assert desktop._review_dialog is None and not desktop.history.can_undo


def test_close_during_final_check_cancels_apply_but_can_keep_draft(desktop, monkeypatch):
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    dialog.action.set_selected(dialog._actions.index('exclude'))
    dialog.apply.emit('clicked')
    _settle(dialog)
    worker = Mock()
    monkeypatch.setattr(review_ui, '_work', worker)
    alert = dialog.confirmation
    alert.emit('response', 'apply')
    alert.force_close()
    assert dialog._checking and not dialog._checking.is_set()
    dialog.close()
    assert dialog._checking.is_set()
    worker.call_args.args[1](None, None)
    _respond(dialog, 'back')
    assert dialog.apply.get_sensitive() and dialog.choices[1]['action'] == 'exclude'
    desktop._apply_review_project.assert_not_called()


def test_presenting_after_catalog_change_keeps_pending_work_until_discard(desktop):
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    dialog.action.set_selected(dialog._actions.index('exclude'))
    catalog, desktop.sequences = desktop.sequences, ()
    assert review_ui.present(desktop) is dialog
    assert dialog.choices and 'changed' in dialog.status.get_label()
    dialog.apply.emit('clicked')
    assert not dialog.confirmation and not dialog._checking
    dialog.discard.emit('clicked')
    _respond(dialog, 'discard')
    assert not dialog.report and not dialog.choices and 'relink' in dialog.status.get_label()
    desktop.sequences = catalog
    dialog.start.emit('clicked')
    _settle(dialog)
    assert dialog.report and not dialog.choices and not desktop.history.can_undo


def test_replacing_saved_notes_warns_for_other_rules_and_undo_restores_them(desktop):
    initial = desktop.history.current
    previous = tuple(ReviewDecision(initial.clips[0].id, i, ('exposure',), 'keep', 'Retain the sky')
                     for i in (1, 3))
    saved = replace(initial, review_decisions=previous)
    desktop.history.commit(saved)
    dialog = review_ui.present(desktop)
    _only_duplicates(dialog)
    dialog.start.emit('clicked')
    _settle(dialog)
    for row in (0, 1):
        dialog.selection.set_selected(row)
        assert 'Saved decision' in dialog.reason.get_label() and 'note' in dialog.reason.get_label()
        assert not dialog.note.get_text()
        dialog.action.set_selected(dialog._actions.index('keep'))
        dialog.apply.emit('clicked')
        _settle(dialog)
        body = dialog.confirmation.get_body()
        if not row:
            assert 'saved decision note for photo 2' in body
            _respond(dialog, 'back')
            assert desktop.history.current == saved
        else:
            assert '2 saved decision notes' in body
            _respond(dialog, 'apply')
    decisions = desktop.history.current.review_decisions
    assert len(decisions) == 2 and all(not choice.note and choice.rules == ('duplicate',) for choice in decisions)
    assert desktop.history.undo() == saved


def test_review_real_duplicate_inspects_excluded_original_and_undoes_only_its_edit(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    root = tmp_path / 'photos'
    root.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for number, colour in enumerate((0xff0000ff, 0x00ff00ff, 0x00ff00ff, 0x0000ffff), 1):
        image.fill(colour)
        image.savev(str(root / f'A{number:03}.png'), 'png', [], [])
    (root / 'A003.png').write_bytes((root / 'A002.png').read_bytes())
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(root)), 0, 0)
        wait_preview(window)
        confirm_import(window, framing=False)
        window.lookup_action('duplicate-edit').activate(None)
        wait_preview(window)
        original, duplicate = window.history.current.selected_sequences
        window.sequence_selection.set_selected(window._sequence_indices[original])
        wait_preview(window)
        initial, revision = window.history.current, window.history.revision
        dialog = review_ui.present(window)
        _only_duplicates(dialog)
        dialog.policy.set_selected(0)
        dialog.clip.set_selected(1)
        dialog.start.emit('clicked')
        until(lambda: dialog._runner is None)
        assert dialog.report and dialog.report.clip_id == window.history.clip_id(duplicate), dialog.status.get_label()
        dialog.goto.emit('clicked')
        wait_preview(window)
        assert window.active_ref == duplicate and window._preview_index == 2
        assert window._preview_path == root / 'A003.png' == window._shown_path
        assert window.history.current == initial and window.history.revision == revision
        dialog.action.set_selected(dialog._actions.index('exclude'))
        assert window._close_requested()
        window._discard_and_close()
        window._new_project()
        assert 'pending review' in dialog.status.get_label()
        assert not window._closed and window.history.current == initial and dialog._has_pending()
        dialog.apply.emit('clicked')
        until(lambda: dialog._checking is None)
        alert = dialog.confirmation
        assert alert and 'Edit 2' in alert.get_body(), dialog.status.get_label()
        alert.emit('response', 'apply')
        alert.force_close()
        until(lambda: dialog._checking is None)
        wait_preview(window)
        edited = window.history.current
        assert edited.settings_for(duplicate).trim_cuts == ((2, 3),), dialog.status.get_label()
        assert not edited.settings_for(original).trim_cuts
        decision, = edited.review_decisions
        assert decision.clip_id == window.history.clip_id(duplicate)
        assert window.history.revision == revision + 1
        assert window.active_ref == duplicate and window._preview_index == 2
        assert window._shown_path == root / 'A003.png'
        window._undo_project()
        assert window.history.current == initial
        dialog.goto.emit('clicked')
        assert 'changed' in dialog.status.get_label()
        window._redo_project()
        assert window.history.current == edited
        assert {path.name: path.read_bytes() for path in root.iterdir()} == before
    finally:
        review_ui.close(window)
        window._stop_background_work()
        window.destroy()
        settle()
