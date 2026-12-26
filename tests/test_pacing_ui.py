"""A reviewed timing change is atomic, undoable and persisted per edit."""
from threading import current_thread, main_thread
from time import monotonic

import pytest

from test_source_change_ui import studio
from test_relink_ui import settle
from test_workspace import wait_io
from test_m3_viewer import snapshot
from timelapse_maker import frame_review, pacing_ui
from timelapse_maker.project import load_project
from timelapse_maker.pacing_ui import MODES, METHODS


def wait_review(dialog):
    before = monotonic()
    while dialog.runner and monotonic() - before < 8:
        settle()
    assert dialog.runner is None, dialog.status.get_text()
    settle()


def test_plan_and_undo_apply_on_selected_clip(studio, tmp_path):
    window, _, path = studio
    original = window.history.current
    window.lookup_action('pacing').activate(None)
    dialog = window._pacing_dialog
    assert not dialog.apply.get_sensitive()
    dialog.mode.set_selected(tuple(MODES).index('repair'))
    dialog.method.set_selected(tuple(METHODS).index('blend'))
    dialog.frame.set_value(2)
    dialog.effects['median'][0].set_active(True)
    dialog.inspect.emit('clicked')
    wait_review(dialog)
    assert '1 replaced' in dialog.status.get_text()
    assert dialog.apply.get_sensitive() and window.history.current == original
    snapshot(window, tmp_path / 'pacing.png')
    dialog.apply.emit('clicked')
    wait_review(dialog)
    current = window.history.current
    settings = current.settings_for(window.active_ref)
    assert settings.gap_repairs == ((1, 'blend', 0, 2),) and settings.temporal_effects == (('median', 3, .5),)
    assert window._settings().gap_repairs == settings.gap_repairs
    assert not window._pacing_dialog
    window._write_project(path)
    wait_io(window)
    assert load_project(path) == current
    window._undo_project()
    assert window.history.current == original


@pytest.mark.parametrize('method', ['blend', 'skip', None])
def test_pacing_rechecks_source_identity_off_gtk_before_applying(studio, tmp_path, monkeypatch, method):
    window, _, _ = studio
    before, revision = window.history.current, window.history.revision
    frame = window._preview_sequence().frames[1]
    original = frame.read_bytes()
    context = frame_review._context
    def checked(*args, **kwargs):
        assert current_thread() is not main_thread()
        return context(*args, **kwargs)
    monkeypatch.setattr(frame_review, '_context', checked)
    window.lookup_action('pacing').activate(None)
    dialog = window._pacing_dialog
    try:
        if method:
            dialog.mode.set_selected(tuple(MODES).index('repair'))
            dialog.method.set_selected(tuple(METHODS).index(method))
            dialog.frame.set_value(2)
        else:
            dialog.effects['median'][0].set_active(True)
        dialog.inspect.emit('clicked')
        wait_review(dialog)
        assert dialog.apply.get_sensitive()

        # A same-size replacement after the proposal must invalidate the review.
        replacement = tmp_path / 'replacement.png'
        replacement.write_bytes(original)
        replacement.replace(frame)
        dialog.apply.emit('clicked')
        wait_review(dialog)
        assert 'photos changed' in dialog.status.get_text()
        assert not dialog.apply.get_sensitive() and dialog.proposal is None

        # Even a new review must reject a mismatched recorded sample.
        frame.write_bytes(b'x' * len(original))
        dialog.inspect.emit('clicked')
        wait_review(dialog)
        assert 'original photos changed' in dialog.status.get_text()
        assert not dialog.apply.get_sensitive() and dialog.proposal is None
        assert window.history.current == before and window.history.revision == revision
    finally:
        frame.write_bytes(original)
        dialog.close()
        settle()


def test_cancelling_pacing_recheck_wins_over_a_late_success(studio, monkeypatch):
    window, _, _ = studio
    before = window.history.current
    window.lookup_action('pacing').activate(None)
    dialog = window._pacing_dialog
    try:
        dialog.effects['median'][0].set_active(True)
        dialog.inspect.emit('clicked')
        wait_review(dialog)
        assert dialog.apply.get_sensitive()
        pending = []
        monkeypatch.setattr(pacing_ui, '_work', lambda verify, done: pending.append(done))
        dialog.apply.emit('clicked')
        assert dialog.stop.get_visible()
        dialog.stop.emit('clicked')
        pending.pop()(None, None)
        assert 'Cancelled' in dialog.status.get_text()
        assert not dialog.runner and not dialog.apply.get_sensitive()
        assert window.history.current == before
    finally:
        dialog.close()
        settle()


def test_recheck_blocks_invalid_holds_and_stale_timing(studio):
    window, _, _ = studio
    window.lookup_action('pacing').activate(None)
    dialog = window._pacing_dialog
    dialog.fit.set_active(True)
    dialog.seconds.set_value(.001)
    dialog.inspect.emit('clicked')
    wait_review(dialog)
    assert 'hold' in dialog.status.get_text() and not dialog.apply.get_sensitive()
    dialog.seconds.set_value(.25)
    dialog.inspect.emit('clicked')
    wait_review(dialog)
    assert dialog.apply.get_sensitive()
    before = window.history.current.with_markers(window.active_ref, (0,))
    window.history.commit(before)
    dialog.apply.emit('clicked')
    assert window.history.current == before and 'changed' in dialog.status.get_text()
    dialog.close()
    settle()


def test_show_original_on_another_clip_blocks_pacing_preview_and_apply(studio):
    window, _, _ = studio
    before, revision = window.history.current, window.history.revision
    first = window.active_ref
    other = next(clip.reference for clip in before.clips if clip.reference != first)
    window.lookup_action('pacing').activate(None)
    dialog = window._pacing_dialog
    dialog.effects['median'][0].set_active(True)
    try:
        # Photo review is a separate window. Show original changes the viewer,
        # even while the Pacing dialog is open, without committing a project.
        assert window._review_frame(other, 1)
        assert window.active_ref == other and window.history.revision == revision
        dialog.inspect.emit('clicked')
        assert not dialog.runner and not dialog.proposal and not dialog.apply.get_sensitive()
        assert 'changed' in dialog.status.get_text()

        assert window._review_frame(first, 1)
        dialog.inspect.emit('clicked')
        wait_review(dialog)
        assert dialog.apply.get_sensitive()
        assert dialog.proposal.settings_for(first).temporal_effects == (('median', 3, .5),)
        assert not dialog.proposal.settings_for(other).temporal_effects

        assert window._review_frame(other, 1)
        dialog.apply.emit('clicked')
        assert 'changed' in dialog.status.get_text()
        assert window.history.current == before and window.history.revision == revision
        assert window.active_ref == other
    finally:
        dialog.close()
        settle()


def test_compact_delivery_offers_queue_and_preserves_title(studio, tmp_path):
    window, _, _ = studio
    window.set_default_size(1024, 720)
    window.tabs['Export'].set_active(True)
    settle()
    assert window.enqueue_button.get_mapped()
    assert not window.brand_label.get_visible()
    assert window.window_title.get_width() > 84
    snapshot(window, tmp_path / 'delivery-actions.png')
