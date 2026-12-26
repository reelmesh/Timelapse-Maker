"""M3 workspace transitions preserve edits on cancellation and failure."""
from types import MethodType, SimpleNamespace

import pytest

from test_app import Widget, settings_window
from timelapse_maker import app
from timelapse_maker.app import MainWindow
from timelapse_maker.operations import ProjectFile, ProjectSession
from timelapse_maker.project import Crop, Project, SequenceRef, Timing, load_project, save_project


class Dialog:
    def __init__(self, **kwargs):
        self.heading = kwargs['heading']
        self.responses = {}

    def add_response(self, name, text): self.responses[name] = text
    def set_default_response(self, response): self.default = response
    def set_close_response(self, response): self.close = response
    def set_response_appearance(self, *_): pass
    def connect(self, _signal, callback): self.respond = callback
    def present(self, window): window.dialog = self


@pytest.mark.parametrize('action', ['new', 'open', 'close'])
@pytest.mark.parametrize('response', ['cancel', 'discard', 'save'])
def test_dirty_workspace_actions_wait_for_user_choice(action, response, monkeypatch):
    monkeypatch.setattr(app.Adw, 'AlertDialog', Dialog)
    original = Project(output_folder='unsaved edits')
    proceeded, saves = [], []
    window = SimpleNamespace(
        history=ProjectSession(original), saved_project=Project(), project_path=None,
        _saving=False, _cancel_scan=lambda: None, _remember_window_state=lambda: None,
        _reset_project=lambda: proceeded.append('new'),
        _choose_project=lambda: proceeded.append('open'),
        _discard_and_close=lambda: proceeded.append('close'),
        _save_project_file=lambda **kwargs: saves.append(kwargs['after_save']),
    )
    window._guard_edits = MethodType(MainWindow._guard_edits, window)
    callback = {'new': MainWindow._new_project, 'open': MainWindow._open_project,
                'close': MainWindow._close_requested}[action]
    callback(window)
    dialog = window.dialog
    assert not proceeded and not saves
    assert dialog.heading == 'Save your changes?'
    assert dialog.default == 'save' and dialog.close == 'cancel'
    dialog.respond(dialog, response)
    assert proceeded == ([action] if response == 'discard' else [])
    assert len(saves) == (1 if response == 'save' else 0)
    assert window.history.current == original and window.saved_project == Project()
    # Save only hands off the continuation; a cancelled/failed Save As cannot run it.
    if saves:
        saves[0]()
        assert proceeded == [action]


def test_cancelled_project_choosers_leave_binding_and_edits_untouched(tmp_path):
    project = Project(output_folder='retain edits')
    history = ProjectSession(project)
    binding = ProjectFile(tmp_path / 'existing.tlmaker')
    requests, writes = [], []
    window = SimpleNamespace(history=history, saved_project=Project(), project_path=binding.path,
                             _project_file=binding, _request_scan=requests.append,
                             _write_project=lambda *args, **kwargs: writes.append((args, kwargs)))
    MainWindow._project_opened(window, SimpleNamespace(open_finish=lambda _: None), None)
    MainWindow._project_saved(window, SimpleNamespace(save_finish=lambda _: None), None,
                              after_save=lambda: pytest.fail('Cancelled save continued'))
    assert not requests and not writes
    assert window.history is history and history.current == project
    assert window._project_file is binding and window.project_path == binding.path


@pytest.mark.parametrize('stale', [False, True])
def test_failed_or_superseded_open_preserves_current_workspace(tmp_path, stale):
    old_path = tmp_path / 'old.tlmaker'
    current = Project(output_folder='edits remain')
    saved = Project(output_folder='previous save')
    history = ProjectSession(saved); history.commit(current)
    binding = ProjectFile(old_path)
    notices, starts, busy = [], [], []
    window = SimpleNamespace(history=history, saved_project=saved, project_path=old_path,
                             _project_file=binding, _scanned_root='current-source',
                             input_entry=Widget('pending-source'), _scan_generation=2,
                             _scan_active=object(), _toast=notices.append,
                             _set_scan_busy=busy.append, _start_scan=lambda: starts.append(True))
    request = app._ScanRequest('open', path=tmp_path / 'bad.tlmaker')
    MainWindow._scan_done(window, 1 if stale else 2, request, None, 'Invalid project JSON')
    assert window.history is history and history.current == current and history.can_undo
    assert window.saved_project == saved and window.project_path == old_path
    assert window._project_file is binding and starts == [True]
    assert len(notices) == (0 if stale else 1)
    assert busy == ([] if stale else [False])
    if not stale:
        assert window.input_entry.get_text() == 'current-source'


def test_new_clears_external_catalog_even_when_input_root_is_empty(tmp_path):
    ref = SequenceRef(str(tmp_path / 'external'), 'A', '.png', 1, 3)
    previous = Project(selected_sequences=(ref,), active_sequence=ref,
                       crops=((ref, Crop(True, 0, 0, 20, 20)),))
    requests = []
    window = SimpleNamespace(
        _saving=False, _scanned_root='', _applying_project=False,
        history=ProjectSession(previous), saved_project=previous,
        project_path=tmp_path / 'project.tlmaker', _project_file=object(),
        _missing_paths=['missing'], sequences=[object()], active_ref=ref,
        input_entry=Widget(), output_entry=Widget(), tabs={'Import': Widget(False)}, crop_preset_editor=Widget(),
        source_changes=SimpleNamespace(changed=lambda: None), versions=SimpleNamespace(open=lambda: None),
        _cancel_scan=lambda: None, _apply_render_settings=lambda _: None,
        _update_preview=lambda: None, _refresh_control_sensitivity=lambda: None,
        _refresh_document_state=lambda: None, _request_scan=requests.append, _toast=lambda _: None,
    )
    def populate(root, sequences):
        window._scanned_root = root
        window.sequences = list(sequences)
    window._populate_sequences = populate
    window._restore_selection = lambda project: setattr(window, 'active_ref', project.active_sequence)
    window._apply_project = MethodType(MainWindow._apply_project, window)
    MainWindow._reset_project(window)
    assert window.history.current == window.saved_project == Project()
    assert window.sequences == [] and window.active_ref is None
    assert window.project_path is window._project_file is None
    assert window._missing_paths == [] and not requests and window.tabs['Import'].get_active()


def test_excluding_every_clip_does_not_disable_viewing():
    window = settings_window()
    window.sequences = [object()]
    window.export_selection = SimpleNamespace(get_selection=lambda: SimpleNamespace(get_size=lambda: 0))
    window.clip_picker = Widget()
    window.selection_summary = Widget()
    window.preview_pixbuf = object()
    window.crop_presets = Widget()
    window.tabs = {'Sequences': Widget(True)}  # the picker browses the whole catalog on the Sequences page
    MainWindow._refresh_control_sensitivity(window)
    assert window.clip_picker.sensitive
    assert window.selection_summary.get_text() == '0 in export · Change selection… to add or remove'
    window.sequences = []
    MainWindow._refresh_control_sensitivity(window)
    assert not window.clip_picker.sensitive


@pytest.mark.skipif(app.Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_live_offline_save_as_failure_reopen_and_dirty_new(tmp_path, monkeypatch):
    """No decoding: run with the primary's guarded GTK queue."""
    from uuid import uuid4
    from test_workspace import wait_io
    from test_relink_ui import settle

    source = tmp_path / 'unmounted' / 'photos'
    ref = SequenceRef(str(source), 'A', '.png', 1, 3)
    project = Project(input_folder=str(source), selected_sequences=(ref,), active_sequence=ref,
                      crops=((ref, Crop(True, 2, 4, 80, 60)),),
                      timings=((ref, Timing(trim_start=2, trim_end=10, hold_seconds=.25)),))
    path = tmp_path / 'offline.tlmaker'; save_project(project, path)
    application = app.Adw.Application(application_id='org.example.M3Recovery.t' + uuid4().hex,
                                       flags=app.Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    notices = []
    monkeypatch.setattr(window, '_toast', notices.append)
    try:
        window._request_scan(app._ScanRequest('open', path=path)); wait_io(window)
        assert window.history.current == window.saved_project == project
        assert window._project_from_ui() == project and not window.sequences
        dialog = window.get_visible_dialog()
        assert dialog.get_heading() == 'Locate missing photos'
        dialog.emit('response', 'ok'); dialog.close(); settle()
        window.output_entry.set_text(str(tmp_path / 'new-output'))
        edited = window.history.current
        assert edited != project and edited.crops == project.crops and edited.timings == project.timings
        original_binding = window._project_file
        with monkeypatch.context() as failure:
            def fail_save(*_args, **_kwargs): raise OSError('Simulated disk full')
            failure.setattr(ProjectFile, 'save', fail_save)
            window._write_project(tmp_path / 'failed.tlmaker'); wait_io(window)
        assert window.project_path == path and window._project_file is original_binding
        assert window.saved_project == project and window.history.current == edited
        assert not (tmp_path / 'failed.tlmaker').exists() and 'disk full' in notices[-1]
        copy = tmp_path / 'copy.tlmaker'
        window._write_project(copy); wait_io(window)
        assert window.project_path == copy and load_project(copy) == edited
        assert load_project(path) == project and window.saved_project == edited
        window._reset_project()
        window._request_scan(app._ScanRequest('open', path=copy)); wait_io(window)
        assert window.history.current == edited and window._project_from_ui() == edited
        dialog = window.get_visible_dialog(); dialog.emit('response', 'ok'); dialog.close(); settle()
        window.output_entry.set_text(str(tmp_path / 'last-edit'))
        retained = window.history.current
        window._new_project()
        dialog = window.get_visible_dialog()
        assert dialog.get_heading() == 'Save your changes?'
        dialog.emit('response', 'cancel'); dialog.close(); settle()
        assert window.history.current == retained
        window._new_project()
        dialog = window.get_visible_dialog(); dialog.emit('response', 'discard'); dialog.close(); settle()
        assert window.history.current == Project() and not window.sequences
        assert window.project_path is None and window.saved_project == Project()
    finally:
        window._stop_background_work(); window.destroy()
