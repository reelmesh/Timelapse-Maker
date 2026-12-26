"""Sequence organization and recent-project navigation on the GTK surface."""
from dataclasses import replace
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker import project_library, project_library_ui, tool_settings
from timelapse_maker.app import Gdk, GdkPixbuf
from timelapse_maker.operations import apply_edit
from timelapse_maker.project import TAG_COLOURS, Timing
from timelapse_maker.project_library import FILTERS, ProjectTemplate, recent_projects, save_template
from timelapse_maker.project_library_ui import present_library, remember_project
from test_project_sources import saved_shoot
from test_relink_ui import window_for_test, settle

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def owner(tmp_path, monkeypatch, saved_shoot):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    session, _, _ = saved_shoot
    window = window_for_test()
    window.history, window._project_file = session, session.file
    window.sequences, window.active_ref = session.sequences, session.current.active_sequence
    window._apply_project, window._toast, window._open_recent_project = Mock(), Mock(), Mock()
    window._restore_project_version = Mock()
    try:
        yield window
    finally:
        if getattr(window, '_library_dialog', None):
            window._library_dialog.force_close()
        window.destroy()
        settle()


def test_notes_filter_and_textual_tag_are_one_edit(owner):
    before = owner.history.current
    dialog = present_library(owner)
    settle()
    assert dialog._selected.ref == owner.active_ref
    dialog.label.set_text('Skyline')
    dialog.colour.set_selected(TAG_COLOURS.index('blue'))
    dialog.notes.get_buffer().set_text('Keep the clouds')
    assert dialog.dirty and dialog.apply.get_sensitive()
    dialog.category.set_selected(tuple(FILTERS).index('blue'))
    assert len(dialog.shown) == 1 and 'Skyline' in dialog.shown[0].title
    assert owner.history.current == before
    dialog.apply.emit('clicked')
    settle()
    assert owner.history.current.notes == 'Keep the clouds'
    assert owner.history.current.label_for(owner.active_ref) == ('Skyline', 'blue')
    assert 'Blue' in dialog.shown[0].title
    dialog.category.set_selected(tuple(FILTERS).index('excluded'))
    assert dialog.shown == []
    assert owner.history.current.selected_sequences == before.selected_sequences
    assert owner.history.undo() == before


def test_remember_uses_already_shown_pixels_and_reopens_through_guard(owner):
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 24, 12)
    image.fill(0x112233ff)
    owner.preview_pixbuf = image
    owner._preview_sequence = lambda: owner.sequences[0]
    owner._shown_path = owner.sequences[0].frames[0]
    remember_project(owner)
    settle()
    item, = recent_projects()
    assert item.pixels[:3] == b'\x11\x22\x33'
    dialog = present_library(owner)
    settle()
    row = dialog.recent_list.get_first_child()
    assert row.recent == item.path
    assert row.get_first_child().get_paintable() is not None
    dialog._open_recent(None, item.path)
    owner._open_recent_project.assert_called_once_with(item.path)


def test_forget_outlives_pending_thumbnail_and_closed_dialog(owner, monkeypatch):
    path = owner._project_file.path
    project_library.update_recent(path, entry=project_library.Recent(path, 1, 1))
    owner._preview_sequence = lambda: owner.sequences[0]
    owner._shown_path = owner.sequences[0].frames[0]
    owner.preview_pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 24, 12)
    owner.preview_pixbuf.fill(0x112233ff)
    dialog = present_library(owner)
    settle()
    assert dialog.recent_list.get_first_child().recent == path
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    writes = []
    thumbnail = project_library_ui._thumbnail

    def held(image):
        started.set()
        release.wait(5)
        return thumbnail(image)

    def record(path, *, entry=None):
        project_library.update_recent(path, entry=entry)
        writes.append((entry is None, threading.current_thread()))
        if len(writes) == 2:
            finished.set()

    monkeypatch.setattr(project_library_ui, '_thumbnail', held)
    monkeypatch.setattr(project_library_ui, 'update_recent', record)
    try:
        remember_project(owner)
        assert started.wait(3)
        dialog._forget(None, path)
        dialog.force_close()
        settle()
    finally:
        release.set()
    assert finished.wait(3)
    settle()
    assert [forgotten for forgotten, _ in writes] == [False, True]
    assert all(worker is not threading.main_thread() for _, worker in writes)
    assert not recent_projects() and path.is_file()
    remember_project(owner)
    settle()
    assert [item.path for item in recent_projects()] == [path]


def test_save_and_review_template_then_restore_as_new_project(owner):
    dialog = present_library(owner)
    settle()
    dialog.stack.set_visible_child_name('templates')
    dialog.name.set_text('Default shoot')
    dialog.save.emit('clicked')
    settle()
    assert dialog.review.get_sensitive()
    assert not dialog.use.get_sensitive()
    dialog.review.emit('clicked')
    settle()
    assert dialog.use.get_sensitive()
    dialog.use.emit('clicked')
    settle()
    owner._restore_project_version.assert_called_once()
    request = owner._restore_project_version.call_args
    assert request.args == (owner.history.current,) and request.kwargs['save_as']
    assert request.kwargs['template'](owner.sequences, lambda: False) == owner.history.current


def test_template_review_distinguishes_default_input_rate_from_preserved_edit(owner):
    initial = owner.history.current
    save_template('Landscape', ProjectTemplate.capture(initial, owner.sequences, owner.active_ref))
    owner.history.commit(replace(initial, timings=((owner.active_ref, Timing(input_fps=12, hold_seconds=1)),)))
    dialog = present_library(owner)
    settle()
    dialog.delivery_only.set_active(True)
    dialog.review.emit('clicked')
    settle()
    message = dialog.review_info.get_text()
    assert '24 fps default input' in message and 'keeps an input rate of 12 fps' in message
    assert dialog.use.get_sensitive()
    dialog.use.emit('clicked')
    settle()
    restored, = owner._restore_project_version.call_args.args
    assert restored.settings_for(owner.active_ref).input_fps == 12


def test_template_rechecks_photos_after_save_as_chooser(owner, monkeypatch):
    monkeypatch.setattr(project_library, 'inspect_file', lambda *_: {'width': 640, 'height': 480})
    monkeypatch.setattr(tool_settings, 'inspect_file', lambda *args, **kwargs: {'width': 640, 'height': 480})
    initial = owner.history.current
    source = apply_edit(owner.history, {'clip': 1, 'crop': {
        'crop_enabled': True, 'crop_width': 100, 'crop_height': 50}})
    save_template('Portrait', ProjectTemplate.capture(source, owner.sequences, owner.active_ref))
    assert owner.history.undo() == initial
    dialog = present_library(owner)
    settle()
    dialog.review.emit('clicked')
    settle()
    assert dialog.use.get_sensitive(), dialog.review_info.get_text()
    dialog.use.emit('clicked')
    settle()
    request = owner._restore_project_version.call_args
    check = request.kwargs['template']
    assert check(owner.sequences, lambda: False) == request.args[0]
    with pytest.raises(ValueError, match='changed'):
        check((), lambda: False)
    frame = owner.sequences[0].frames[1]
    replacement = frame.with_suffix('.tmp')
    replacement.write_bytes(b'x' * frame.stat().st_size)
    replacement.replace(frame)
    with pytest.raises(ValueError, match='changed'):
        check(owner.sequences, lambda: False)
    assert owner.history.current == initial


@pytest.mark.parametrize('change', ['undo', 'save_as', 'catalog', 'template', 'pending'])
def test_template_refuses_outdated_approval_without_closing_or_overwriting_edits(owner, change):
    initial = owner.history.current
    path = save_template('Landscape', ProjectTemplate.capture(initial, owner.sequences, owner.active_ref))
    dialog = present_library(owner)
    settle()
    dialog.stack.set_visible_child_name('templates')
    dialog.review.emit('clicked')
    settle()
    assert dialog.use.get_sensitive()
    if change == 'undo':
        owner.history.commit(replace(initial, notes='Sky'))
        assert owner.history.undo() == initial
    elif change == 'save_as':
        owner._project_file = object()
    elif change == 'catalog':
        owner.sequences = ()
    elif change == 'pending':
        owner.lens_editor = SimpleNamespace(pending={'amount': '-'})
    else:
        contents = json.loads(path.read_text())
        contents['settings']['output_fps'] = 30
        path.write_text(json.dumps(contents))
    dialog.use.emit('clicked')
    settle()
    owner._restore_project_version.assert_not_called()
    assert owner.history.current == initial and not dialog._closed
    if change == 'template':
        assert 'changed' in dialog.review_info.get_text() and not dialog.use.get_sensitive()
        dialog.review.emit('clicked')
        settle()
        assert '30 fps output' in dialog.review_info.get_text()
        dialog.use.emit('clicked')
        settle()
        candidate, = owner._restore_project_version.call_args.args
        assert candidate.settings.output_fps == 30
    else:
        assert dialog.notice.get_visible()


def test_library_keeps_label_drafts_when_rebound_or_an_editor_is_pending(owner):
    initial = owner.history.current
    dialog = present_library(owner)
    settle()
    dialog.label.set_text('Draft')
    owner.transform_editor = SimpleNamespace(_drag=object())
    dialog.apply.emit('clicked')
    assert dialog.dirty and owner.history.current == initial and dialog.label.get_text() == 'Draft'
    owner.transform_editor._drag = None
    owner._project_file = object()
    dialog.apply.emit('clicked')
    assert dialog.dirty and owner.history.current == initial and dialog.label.get_text() == 'Draft'
    owner._apply_project.assert_not_called()
