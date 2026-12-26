"""GTK photo review requires explicit choices even under folder monitoring."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker import source_changes_ui
from test_relink_ui import window_for_test, settle
from test_source_changes import recorded, _append

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


def _checks(parent):
    child = parent.get_first_child()
    while child:
        if isinstance(child, Gtk.CheckButton):
            yield child
        yield from _checks(child)
        child = child.get_next_sibling()


@pytest.mark.parametrize('stale', [False, 'project', 'undo', 'save_as', 'catalog', 'pending'])
def test_photo_changes_never_append_without_explicit_current_review(recorded, stale):
    _append(recorded)
    window = window_for_test()
    window.history = SimpleNamespace(current=recorded, revision=2)
    window._toast, window._extend_sources = Mock(), Mock()
    widget = source_changes_ui.SourceChanges(window)
    try:
        assert widget.button.get_label() == 'Check sources…'
        widget.changed()
        assert widget.button.get_label() == 'Check sources…'
        widget.review()
        settle()
        assert widget.button.get_label() == 'Check sources…'
        dialog = widget.dialog
        assert dialog.get_default_response() == 'cancel'
        assert not dialog.get_response_enabled('extend')
        next(_checks(dialog.view)).set_active(True)
        assert dialog.get_response_enabled('extend')
        if stale == 'project':
            window.history.current = replace(recorded, markers=())
        elif stale == 'undo':
            window.history.revision += 2
        elif stale == 'save_as':
            window._project_file = object()
        elif stale == 'catalog':
            window.sequences = (object(),)
        elif stale == 'pending':
            window.pan_zoom_editor = SimpleNamespace(pending={'width': ''})
        dialog.emit('response', 'extend')
        if stale:
            window._extend_sources.assert_not_called()
            assert window._toast.call_args.args[0] == 'The project changed. Check sources again.'
        else:
            report, ids = window._extend_sources.call_args.args
            assert ids == [recorded.clips[0].id]
            assert report['clips'][0]['appended'] == 2
    finally:
        widget.close()
        window.destroy()
        settle()


def test_extension_shows_duplicate_labels_and_rejecting_closes_the_approval(recorded):
    duplicate = recorded.duplicate_edit(recorded.active_sequence)
    project = duplicate.with_label(duplicate.active_sequence, 'Vertical', 'orange')
    _append(project)
    window = window_for_test()
    window.history = SimpleNamespace(current=project)
    window._toast, window._extend_sources = Mock(), Mock()
    widget = source_changes_ui.SourceChanges(window)
    try:
        widget.review()
        settle()
        dialog = widget.dialog
        first, second = dialog.rows[0]['effects']
        assert dialog.titles[first['clip_id']] == 'Edit 1'
        assert dialog.titles[second['clip_id']] == 'Edit 2 · Vertical · Orange'
        assert 'photo 5 → 7' in source_changes_ui._effect(second)
        next(_checks(dialog.view)).set_active(True)
        dialog.emit('response', 'cancel')
        dialog.emit('response', 'extend')
        window._extend_sources.assert_not_called()
        assert window.history.current is project
    finally:
        widget.close()
        window.destroy()
        settle()


def test_watch_waits_for_stable_reviews_and_never_extends_automatically(monkeypatch, recorded):
    _append(recorded)
    window = window_for_test()
    window.history = SimpleNamespace(current=recorded)
    window._toast, window._extend_sources = Mock(), Mock()
    widget = source_changes_ui.SourceChanges(window)
    monkeypatch.setattr(source_changes_ui, '_QUIET_MS', 20)
    review = Mock(wraps=source_changes_ui.review_sources)
    monkeypatch.setattr(source_changes_ui, 'review_sources', review)
    try:
        widget.watch.set_active(True)
        settle()
        assert review.call_count >= 2
        assert widget.button.get_label() == 'Review changes (1)…'
        notifications = window._toast.call_count
        window.history.current = replace(recorded, notes='New drawing')
        widget._schedule()
        settle()
        assert window._toast.call_count == notifications
        window._extend_sources.assert_not_called()
        widget.watch.set_active(False)
        assert widget.button.get_label() == 'Check sources…'
        assert not widget._monitors and not widget._timer
    finally:
        widget.close()
        window.destroy()
        settle()
