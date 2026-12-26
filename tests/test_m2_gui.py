"""M2 gesture and queued-export boundaries, without opening a display."""
from dataclasses import replace
from types import SimpleNamespace

from test_app import MainWindow, Widget, app, settings_window
from timelapse_maker.engine import Sequence
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import Crop, Project, SequenceRef


def test_crop_drag_commits_once_after_all_widget_signals(tmp_path):
    sequence = Sequence(tmp_path, 'A', '.png', 1, 3, (tmp_path / 'A001.png',))
    ref = SequenceRef.of(sequence)
    original = Project(input_folder=str(tmp_path), selected_sequences=(ref,), active_sequence=ref)
    window = settings_window()
    MainWindow._apply_render_settings(window, original.settings)
    window.history = ProjectSession(original)
    window._settings = lambda: MainWindow._settings(window)
    window._project_from_ui = lambda: MainWindow._project_from_ui(window)
    window._commit_project_from_ui = lambda: MainWindow._commit_project_from_ui(window)
    window._preview_sequence = lambda: sequence
    window._update_viewer_cursor = lambda: None
    window._sequence_indices = {ref: 0}
    window._catalog = SimpleNamespace(get_item=lambda _: SimpleNamespace(ref=ref))
    window._included_indices = lambda: [0]
    window.active_ref = ref
    window._scanned_root = str(tmp_path)
    window.output_entry = Widget('')
    window._applying_project = False
    window._refresh_control_sensitivity = window._refresh_document_state = window._redraw_viewers = lambda: None
    window._toast = lambda text: (_ for _ in ()).throw(AssertionError(text))
    window._deflicker_visible = lambda: False
    window._cleanup_viewer_tool = lambda: None
    hidden = SimpleNamespace(visible=lambda: False, finish_entry=lambda: True)
    window.pan_zoom_editor = window.straighten_editor = window.warp_editor = window.lens_editor = hidden
    window._finish_crop_entry = lambda: MainWindow._finish_crop_entry(window)
    window._pending_crop_axis = lambda: None
    window._draw_crop = False
    window.tabs = {'Framing': Widget(True)}
    window.framing_tool = Widget('crop')
    window.sequences = [sequence]
    window.preview_pixbuf = object()
    window._preview_size = (40, 24)
    window._viewer_geometry = lambda area, width, height, iw, ih: (0, 0, 1)
    window.preview_area = SimpleNamespace(get_width=lambda: 40, get_height=lambda: 24, grab_focus=lambda: True)
    window.play_button = Widget(True)
    window._crop_rect = lambda: MainWindow._crop_rect(window)
    window._set_crop = lambda rect: MainWindow._set_crop(window, rect)
    window._crop_update = lambda *args: MainWindow._crop_update(window, *args)

    class SignallingWidget(Widget):
        def set_value(self, value):
            self.value = value
            window._commit_project_from_ui()
        set_text = set_active = set_value

    for name in ('crop_x', 'crop_y', 'crop_width', 'crop_height', 'crop_enabled'):
        setattr(window, name, SignallingWidget(getattr(window, name).value))
    MainWindow._crop_begin(window, None, 4, 4)
    assert not window.play_button.get_active()
    for delta in ((6, 4), (10, 6), (12, 8)):
        MainWindow._crop_update(window, None, *delta)
        assert window.history.current == original and window.history.revision == 0
    MainWindow._crop_end(window, None, 12, 8)
    edited = window.history.current
    assert window.history.revision == 1
    assert Crop.of(edited.settings_for(ref)) == Crop(True, 4, 4, 12, 8)
    assert window.history.undo() == original and not window.history.can_undo
    assert window.history.redo() == edited


def test_queued_gui_export_keeps_project_order_and_destination_after_edits(tmp_path, monkeypatch):
    a = Sequence(tmp_path, 'A', '.png', 1, 3, (tmp_path / 'A001.png',))
    b = replace(a, prefix='B', frames=(tmp_path / 'B001.png',))
    ar, br = SequenceRef.of(a), SequenceRef.of(b)
    output = tmp_path / 'original'
    original = Project(output_folder=str(output), selected_sequences=(br, ar), combine_sequences=True)
    session = ProjectSession(original)
    session.set_catalog([a, b])
    callbacks, starts = [], []
    window = SimpleNamespace(
        _rendering=False, sequences=[a, b], _included_indices=lambda: [0, 1],
        output_entry=Widget(str(output)), _project_from_ui=lambda: session.current,
        render_button=Widget(), play_button=Widget(True), progress=Widget(),
        _render_worker=lambda *_: None, _clear_playback=lambda: None,
        _playback_building=False, _still_runner=None, _playback_closing=1, _discard_scrub_cache=lambda: None,
        _toast=lambda text: (_ for _ in ()).throw(AssertionError(text)),
    )
    window._start_queued_export = lambda: MainWindow._start_queued_export(window)
    monkeypatch.setattr(app.GLib, 'timeout_add', lambda _, callback: callbacks.append(callback))
    monkeypatch.setattr(app.threading, 'Thread', lambda **kwargs: SimpleNamespace(start=lambda: starts.append(kwargs)))
    MainWindow._render_selected(window)
    assert len(callbacks) == 1 and callbacks[0]() is True and not starts
    apply_edit(session, {'select': [1], 'combine_sequences': False,
                         'output_folder': str(tmp_path / 'later'),
                         'clip': 1, 'timing': {'hold_seconds': 1}})
    window.output_entry.set_text(str(tmp_path / 'later'))
    window.sequences.reverse()
    window._playback_closing = 0
    assert callbacks[0]() is False
    selected, destination, captured, overwrite, catalog = starts[0]['args']
    assert selected == [b, a] and destination == output
    assert set(catalog) >= {a, b}  # names are planned against every scanned sequence, like CLI/MCP
    assert captured == original and captured != session.current and overwrite is False
    assert window._pending_export is None


def test_running_automation_export_keeps_snapshot_after_session_edit(tmp_path, monkeypatch):
    import threading
    from test_jobs import finish
    from timelapse_maker import jobs
    from timelapse_maker.automation import AutomationService
    from timelapse_maker.rendering import RenderResult

    photos = tmp_path / 'photos'; photos.mkdir()
    (photos / 'A001.png').write_bytes(b'catalog-only fixture')
    entered, release = threading.Event(), threading.Event()
    captured = []
    def render(project, sequences, output, *args, **kwargs):
        entered.set()
        assert release.wait(3)
        captured.append((project, sequences, output))
        return RenderResult(())
    monkeypatch.setattr(jobs, 'render_project', render)
    service = AutomationService([], [tmp_path], tmp_path / 'cache')
    try:
        opened = service.project_create(str(photos), str(tmp_path / 'original'))
        session = service.sessions[opened['session_id']]
        original, catalog = session.current, tuple(session.sequences)
        job = service.render_start(session.session_id, session.revision)
        assert entered.wait(3)
        service.project_edit(session.session_id, session.revision,
                             {'select': [], 'clip': 1, 'timing': {'hold_seconds': 2},
                              'output_folder': str(tmp_path / 'later')})
        release.set()
        assert finish(service.jobs, job)['state'] == 'succeeded'
        assert captured == [(original, catalog, tmp_path / 'original')]
        assert session.current != original and session.current.selected_sequences == ()
    finally:
        release.set()
        service.close()
    assert not list((tmp_path / 'cache').iterdir())
