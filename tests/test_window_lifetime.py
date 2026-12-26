"""Closing a window releases recurring sources, editors and their loaded images."""
import gc
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4
import weakref

import pytest

from timelapse_maker.app import Adw, Gdk, Gio, GLib, Gtk, MainWindow
from timelapse_maker.ui_scale import InterfaceScale, current_scale
from timelapse_maker.window_lifetime import own_controller, release_controllers
from test_m3_viewer import image_sequence
from test_proof_gui import editor
from test_relink_ui import settle, window_for_test
from test_workspace import confirm_import, wait_preview


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_detaching_editing_gestures_preserves_other_controllers():
    field = Gtk.Entry()
    existing = field.observe_controllers()
    external, ours = Gtk.EventControllerKey(), Gtk.EventControllerFocus()
    field.add_controller(external)
    original = list(existing)
    own_controller(field, ours)
    assert ours.get_widget() is field
    release_controllers(field)
    release_controllers(field)
    assert ours.get_widget() is None
    assert list(existing) == original and external.get_widget() is field


@pytest.mark.parametrize('first_closed', [0, 1])
def test_window_styles_release_their_own_provider_and_restore_display_dpi(tmp_path, first_closed):
    display = Gdk.Display.get_default()
    settings = Gtk.Settings.get_for_display(display)
    original, previous = settings.props.gtk_xft_dpi, current_scale()
    dpi = original if original > 0 else 96 * 1024
    stylesheet = tmp_path / 'fixture.css'
    stylesheet.write_text('.lifetime-fixture { min-height: 20px; }')
    styles = [InterfaceScale(display, stylesheet), InterfaceScale(display, stylesheet)]
    try:
        styles[0].apply(.75)
        assert settings.props.gtk_xft_dpi == round(dpi * .75)
        styles[1].apply(1.25)
        assert settings.props.gtk_xft_dpi == round(dpi * 1.25)
        styles[first_closed].close()
        survivor = styles[1-first_closed]
        assert settings.props.gtk_xft_dpi == round(dpi * survivor.scale)
        assert current_scale() == survivor.scale and survivor._provider is not None
        styles[first_closed].apply(.5)  # a late preference refresh cannot reinstall a provider
        assert styles[first_closed]._provider is None
    finally:
        for style in styles:
            style.close()
    assert settings.props.gtk_xft_dpi == original and current_scale() == previous


def _open_and_close(root, *, request):
    root.mkdir()
    folder = image_sequence(root)
    window = window_for_test(full=True)
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(window)
        confirm_import(window)
        window._set_crop((200, 200, 1200, 700))
        window._commit_project_from_ui()
        wait_preview(window)
        if request:
            window._rail_tool('straighten')
            settle()
            for name in ('commands', 'workspace-layout', 'settings-coordinates', 'library'):
                window.lookup_action(name).activate(None)
                settle()
                dialog = window.get_visible_dialog()
                assert dialog is not None, name
                reference = weakref.ref(dialog)
                dialog.force_close()
                del dialog
                _assert_released({name: reference})
            window._page_buttons['Deliver'].set_active(True)
            settle()
            wait_preview(window)
            assert window.workspace.get_visible_child_name() == 'Export'
        references = {name: weakref.ref(obj) for name, obj in (
            ('window', window), ('source', window.preview_area), ('result', window.output_area),
            ('timeline', window.timeline_editor), ('inspector', window.inspector))}
        context = GLib.MainContext.default()
        source = window._monitor_source
        assert source and context.find_source_by_id(source) is not None
        if request:
            window.saved_project = window.history.current
            window.close()
        else:
            # Destruction also occurs without an initial close-request during application exit.
            window.destroy()
        assert window._closed and window._monitor_source is None
        assert window.interface_scale._provider is None and window.preview_pixbuf is None
        assert context.find_source_by_id(source) is None
        assert window._update_monitoring() == GLib.SOURCE_REMOVE
        # A render already dispatched to its worker still owes the client one completion.
        completed = []
        window._export_completion = lambda data, error: completed.append((data, error))
        window._cancel_requested = True
        GLib.idle_add(window._render_finished, 'Export cancelled.')
        return references, completed
    finally:
        if not window._closed:
            window._stop_background_work()
            window.destroy()


def _assert_released(references):
    # A decode already on its worker thread may still have a final GLib callback queued.
    deadline = monotonic() + 4
    while True:
        settle()
        gc.collect()
        live = [name for name, reference in references.items() if reference() is not None]
        if not live or monotonic() >= deadline:
            break
    assert not live, live


def test_shutdown_before_first_presentation(monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    app = Adw.Application(application_id='org.example.UnmappedWindow.t' + uuid4().hex,
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = MainWindow(app)
    assert not window.get_realized()
    references = {'window': weakref.ref(window), 'source': weakref.ref(window.preview_area)}
    window._stop_background_work()
    window._stop_background_work()
    window.destroy()
    del window
    _assert_released(references)


def test_closed_windows_release_monitor_and_editor_tree(monkeypatch, tmp_path):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    for mode in ('request', 'destroy'):
        references, completed = _open_and_close(tmp_path / mode, request=mode == 'request')
        _assert_released(references)
        assert completed == [({'success': False, 'cancelled': True, 'message': 'Export cancelled.'}, None)]


def test_transient_windows_and_output_editor_can_be_reopened(editor):
    for action, attribute in (('review-frames', '_review_dialog'), ('preferences', '_preferences_window'),
                              ('outputs', None)):
        for _ in range(2):
            editor.lookup_action(action).activate(None)
            settle()
            form = getattr(editor, attribute) if attribute else editor.outputs.dialog
            assert form is not None and form.get_mapped()
            ref = weakref.ref(form)
            form.close()
            del form
            _assert_released({action: ref})
            assert (getattr(editor, attribute) if attribute else editor.outputs.dialog) is None


def test_closing_delivery_review_discards_late_callbacks(editor, monkeypatch, tmp_path):
    from timelapse_maker import queue_ui, video_ui

    pending = []
    with monkeypatch.context() as patch:
        # Hold queue reads and the optional desktop capabilities check until after dismissal.
        patch.setattr(queue_ui, '_work', lambda task, done: pending.append(done))
        queue = queue_ui.present_queue(editor)
        queue.review(lambda _: None, editor.history, editor.history.revision)
        settle()
        queue_ref, event = weakref.ref(queue), queue._event
        queue.force_close()
        del queue
        settle()
        assert event.is_set() and editor._queue_dialog is None
        while pending:
            GLib.idle_add(pending.pop(), None, 'Read cancelled')
        _assert_released({'queue': queue_ref})

    editor.tabs['Export'].set_active(True)
    settle()
    editor.lookup_action('convert-video').activate(None)
    video = editor._video_dialog
    settle()
    video.source.set_text('pending.mkv')
    with monkeypatch.context() as patch:
        patch.setattr(editor, '_submit_image_work', pending.append)
        video.check(inspect=True)
    assert len(pending) == 1
    video_ref, popup_ref = weakref.ref(video), weakref.ref(video.dialog)
    video.dialog.force_close()
    settle()
    assert video.closed and video.chooser.is_cancelled() and video.runner._cancelled.is_set()
    assert editor._video_dialog is None
    note = video.note
    original = note.get_text()
    del video

    def cancelled(_path, *, runner):
        raise ValueError('Late result')

    monkeypatch.setattr(video_ui, 'inspect_video', cancelled)
    pending.pop()()
    _assert_released({'inspection': video_ref, 'popup': popup_ref})
    assert note.get_text() == original

    # A worker may still be waiting for playback to drain after accepting its plan.
    # A late folder result must not reset that plan on the closed handoff dialog.
    editor._resolve_handoff()
    handoff = editor._resolve_dialog
    settle()
    handoff.plan = plan = object()
    handoff.force_close()
    settle()
    assert handoff.chooser.is_cancelled() and editor._resolve_dialog is None
    chooser = SimpleNamespace(select_folder_finish=lambda _result: Gio.File.new_for_path(str(tmp_path)))
    handoff.chosen(chooser, None)
    assert handoff.plan is plan
    ref = weakref.ref(handoff)
    del handoff
    _assert_released({'handoff': ref})
