"""GUI-owned scope ceilings and fail-safe bridge startup (no display/rendering)."""
import json
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import threading

import pytest

from timelapse_maker.access import FileScope
from timelapse_maker import gui_bridge as bridge


@pytest.fixture
def roots():
    with tempfile.TemporaryDirectory(prefix='ptm-scope-') as directory:
        root = Path(directory)
        for name in ('read', 'write', 'outside', 'write/narrow'):
            (root / name).mkdir()
        yield root


@pytest.mark.parametrize('attack', ['parent', 'outside_read', 'read_as_write', 'symlink'])
def test_server_rejects_client_expansion_before_scheduling(roots, attack):
    callbacks = []
    ceiling = FileScope([roots / 'read'], [roots / 'write'])
    server = bridge.GuiServer(roots / 'socket', None, callbacks.append, scope=ceiling).start()
    reads, writes = [], [roots / 'write']
    if attack == 'parent':
        writes = [roots]
    elif attack == 'outside_read':
        reads = [roots / 'outside']
    elif attack == 'read_as_write':
        writes = [roots / 'read']
    else:
        link = roots / 'write' / 'escape'
        link.symlink_to(roots / 'outside', target_is_directory=True)
        writes = [link]
    try:
        with pytest.raises(PermissionError, match='outside the configured'):
            bridge.gui_request(server.path, 'inspect', {}, FileScope(reads, writes))
        assert not callbacks
    finally:
        server.close()


def test_server_preserves_narrow_scope_and_write_implies_read(roots):
    requests = []
    server = bridge.GuiServer(roots / 'socket', lambda request: requests.append(request) or {},
                              lambda callback: callback(),
                              scope=FileScope([roots / 'read'], [roots / 'write'])).start()
    narrow = roots / 'write' / 'narrow'
    try:
        bridge.gui_request(server.path, 'inspect', {}, FileScope([roots / 'read'], [narrow]))
        assert requests[0]['write_roots'] == [str(narrow)]
        assert requests[0]['read_roots'] == [str(roots / 'read'), str(narrow)]
    finally:
        server.close()


@pytest.mark.parametrize('invalid', [None, 'not json', '{}', '[1]', '[]', '["relative"]'])
def test_environment_requires_explicit_valid_roots(monkeypatch, invalid):
    monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
    if invalid is None:
        monkeypatch.delenv('TIMELAPSE_GUI_WRITE_ROOTS', raising=False)
    else:
        monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', invalid)
    with pytest.raises(ValueError):
        bridge.scope_from_environment()


def test_environment_read_roots_required_and_startup_scope_is_fixed(roots, monkeypatch):
    monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(roots / 'write')]))
    monkeypatch.delenv('TIMELAPSE_GUI_READ_ROOTS', raising=False)
    with pytest.raises(ValueError, match='TIMELAPSE_GUI_READ_ROOTS'):
        bridge.scope_from_environment()
    monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
    scope = bridge.scope_from_environment()
    monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(roots)]))
    assert scope.read_roots == scope.write_roots == (roots / 'write',)


@pytest.mark.parametrize('job', ['queue', 'other', 'outside', 'photo_staging', 'immediate'])
def test_gui_cancel_targets_only_a_reviewed_immediate_export_with_write_access(roots, job):
    from timelapse_maker.gui_control import GuiControl
    from timelapse_maker.operations import ProjectSession
    session = ProjectSession()
    calls = []
    progress = SimpleNamespace(get_fraction=lambda: 0, get_text=lambda: '')
    review = SimpleNamespace(paths=(roots / ('outside' if job == 'outside' else 'write') / 'movie.mov',))
    if job == 'photo_staging':
        review.location = SimpleNamespace(directory=roots / 'outside')
    window = SimpleNamespace(history=session, sequences=(), project_path=None, _rendering=True,
                             _project_from_ui=lambda: session.current,
                             _export_snapshot=None if job == 'other' else session.current,
                             _export_review=None if job in {'queue', 'other'} else review,
                             _cancel=lambda: calls.append('cancel'), progress=progress, current_progress=progress)
    control = GuiControl(window)
    request = dict(action='export', read_roots=[], write_roots=[roots / 'write'],
                   arguments=dict(action='cancel', overwrite=False, session_id=session.session_id,
                                  expected_revision=session.revision))
    if job in {'queue', 'other'}:
        with pytest.raises(ValueError, match='immediate GUI export'):
            control(request)
    elif job == 'immediate':
        assert control(request)['state'] == 'running'
        assert calls == ['cancel'] and control.operation_paths == [('write', review.paths[0])]
        return
    else:
        with pytest.raises(PermissionError):
            control(request)
    assert not calls and control.operation is None and not hasattr(window, '_export_completion')


def test_gui_photo_operation_keeps_staging_scope_for_poll_and_cancel(roots, monkeypatch):
    from timelapse_maker.gui_control import GuiControl
    from timelapse_maker.operations import ProjectSession

    session = ProjectSession()
    parent = roots / 'write'
    target = parent / 'photos'
    review = SimpleNamespace(paths=(target,), location=SimpleNamespace(directory=parent))
    monkeypatch.setattr('timelapse_maker.variants.active', lambda _: SimpleNamespace(kind='photos'))
    monkeypatch.setattr('timelapse_maker.photo_export.review_photo_output', lambda *args, **kwargs: review)
    calls = []
    progress = SimpleNamespace(get_fraction=lambda: 0, get_text=lambda: '')
    window = SimpleNamespace(history=session, sequences=(), project_path=None, _rendering=True,
                             _project_from_ui=lambda: session.current,
                             _export_snapshot=session.current, _export_review=review,
                             _render_selected=lambda **kwargs: calls.append('start'),
                             _cancel=lambda: calls.append('cancel'), progress=progress, current_progress=progress)
    control = GuiControl(window)
    status = control._export(dict(action='start', overwrite=False), FileScope([], [parent]))
    target.mkdir()  # Publication can precede the GUI receiving completion.
    cancel = dict(action='export', arguments=dict(action='cancel', overwrite=False,
                  session_id=session.session_id, expected_revision=session.revision))
    poll = dict(action='operation', arguments=dict(operation_id=status['id']))
    for request in (poll, cancel):
        with pytest.raises(PermissionError, match='operation is outside'):
            control(dict(request, read_roots=[], write_roots=[target]))
    assert calls == ['start']
    assert control(dict(cancel, read_roots=[], write_roots=[parent]))['id'] == status['id']
    assert calls == ['start', 'cancel']


def test_gui_export_can_stop_playback_but_cannot_interrupt_a_pending_transfer():
    from timelapse_maker.gui_control import GuiControl

    window = SimpleNamespace(_scan_busy=False, _saving=False, _rendering=False, _playing=True,
                             _playback_building=False, _drag=None, _pending_crop_axis=lambda: None)
    control = GuiControl(window)
    assert control._busy() and not control._busy(allow_playback=True)
    window._framing_transfer_busy = True
    assert control._busy(allow_playback=True)


@pytest.mark.parametrize('gesture', ['number', 'transform', 'cleanup'])
def test_gui_edits_wait_until_pending_interactions_end(gesture):
    from timelapse_maker.gui_control import GuiControl
    from timelapse_maker.operations import ProjectSession

    window = SimpleNamespace(history=ProjectSession(), _drag=None, _pending_crop_axis=lambda: None)
    control = GuiControl(window)
    assert not control._unfinished()
    if gesture == 'number':
        window.history.begin_group()
    elif gesture == 'transform':
        window.transform_editor = SimpleNamespace(_drag=object())
    else:
        window._cleanup_drag = object()
    assert control._unfinished()


@pytest.mark.parametrize('entry', ['size', 'timecode'])
def test_pending_delivery_values_leave_inspect_and_cancel_but_block_mutations(roots, entry):
    from timelapse_maker.gui_control import GuiControl
    from timelapse_maker.operations import ProjectSession
    session = ProjectSession()
    calls = []
    progress = SimpleNamespace(get_fraction=lambda: 0, get_text=lambda: '')
    window = SimpleNamespace(history=session, sequences=(), project_path=None,
                             _project_from_ui=lambda: pytest.fail('A pending pair cannot form a project'),
                             _scan_busy=False, _saving=False, _rendering=False, _playing=False,
                             _playback_building=False, timeline_editor=SimpleNamespace(_resume=None),
                             outputs=object(), progress=progress, current_progress=progress,
                             _cancel=lambda: calls.append('cancel'))
    if entry == 'size':
        window.scale_combo = SimpleNamespace(get_active_id=lambda: 'custom')
        window.custom_width = SimpleNamespace(get_text=lambda: '480')
        window.custom_height = SimpleNamespace(get_text=lambda: '')
    else:
        window.delivery_clock = SimpleNamespace(code=SimpleNamespace(get_text=lambda: '01:00'), value='')
    control = GuiControl(window)
    control.inspect = lambda: {'busy': control._busy()}
    def request(operation, **arguments):
        if operation != 'inspect':
            arguments.update(session_id=session.session_id, expected_revision=session.revision)
        return control(dict(action=operation, arguments=arguments, read_roots=[], write_roots=[roots / 'write']))
    assert request('inspect')['busy']
    with pytest.raises(RuntimeError, match='unfinished edits'):
        request('edit', patch={'variant': {'action': 'duplicate', 'name': 'Portrait'}})
    window._rendering = True
    window._export_snapshot = session.current
    window._export_review = SimpleNamespace(paths=(roots / 'write' / 'output.mov',))
    assert request('export', action='cancel', overwrite=False)['state'] == 'running'
    assert calls == ['cancel']


@pytest.mark.parametrize('failure', ['missing_roots', 'malformed_roots', 'stale', 'live', 'permissions'])
def test_window_survives_bridge_startup_failure(roots, monkeypatch, failure):
    from timelapse_maker.app import MainWindow
    notices = []
    window = SimpleNamespace(_toast=notices.append)
    endpoint = roots / 'socket'
    monkeypatch.setenv('TIMELAPSE_GUI_SOCKET', str(endpoint))
    monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '[]')
    monkeypatch.setenv('TIMELAPSE_GUI_WRITE_ROOTS', json.dumps([str(roots / 'write')]))
    listener = None
    original = None
    if failure == 'missing_roots':
        monkeypatch.delenv('TIMELAPSE_GUI_WRITE_ROOTS')
    elif failure == 'malformed_roots':
        monkeypatch.setenv('TIMELAPSE_GUI_READ_ROOTS', '{}')
    elif failure in ('stale', 'live'):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(endpoint))
        if failure == 'live':
            listener.listen(1)
        else:
            listener.close()
        original = endpoint.stat().st_ino
    else:
        roots.chmod(0o755)
    try:
        MainWindow._start_gui_bridge(window)
        assert window._gui_server is None
        assert len(notices) == 1 and 'automation is unavailable' in notices[0]
        if original is not None:
            assert endpoint.stat().st_ino == original
        else:
            assert not endpoint.exists()
    finally:
        roots.chmod(0o700)
        if listener is not None:
            listener.close()


@pytest.mark.parametrize('active', [False, True])
def test_cancelled_pending_scan_completes_once_and_unblocks_bridge(active):
    from timelapse_maker.app import MainWindow, _ScanRequest
    from timelapse_maker.gui_control import GuiControl
    from timelapse_maker.project import Project
    window = SimpleNamespace(_scan_generation=1, _scan_pending=None,
        _scan_active=threading.Event() if active else None, _scan_busy=True,
        _scanned_root='', input_entry=SimpleNamespace(set_text=lambda value: None),
        _saving=False, _rendering=False, _playing=False, _playback_building=False,
        timeline_editor=SimpleNamespace(_resume=None))
    window._set_scan_busy = lambda value: setattr(window, '_scan_busy', value)
    control = GuiControl(window)
    control._unfinished = lambda: False
    complete = control._begin('import', Project())
    completed = []
    def completion(result, error):
        completed.append((result, error))
        complete(result, error)
    window._scan_pending = (1, _ScanRequest('import', completion=completion))
    assert control._busy()
    MainWindow._cancel_scan(window)
    MainWindow._cancel_scan(window)
    assert len(completed) == 1 and 'cancelled' in completed[0][1]
    assert control.operation['state'] == 'cancelled' and not control._busy()
    assert window._scan_pending is None
    if active:
        assert window._scan_active.is_set()


def test_active_scan_completion_remains_with_worker():
    from timelapse_maker.app import MainWindow, _ScanRequest
    completed = []
    window = SimpleNamespace(_scan_generation=1, _scan_pending=None,
        _scan_active=threading.Event(), _scanned_root='',
        input_entry=SimpleNamespace(set_text=lambda value: None),
        _set_scan_busy=lambda value: None, _start_scan=lambda: None)
    request = _ScanRequest('import', completion=lambda *args: completed.append(args))
    MainWindow._cancel_scan(window)
    assert not completed and window._scan_active.is_set()
    MainWindow._scan_done(window, 1, request, None, None)
    assert len(completed) == 1 and 'cancelled' in completed[0][1]
    assert window._scan_active is None


def test_save_as_durability_error_retains_binding_without_marking_saved(tmp_path, monkeypatch):
    from types import MethodType
    import timelapse_maker.app as app
    from timelapse_maker._storage import PublishedFileError
    from timelapse_maker.project import Project
    saved = Project()
    current = Project(input_folder=str(tmp_path))
    notices, completed, after = [], [], []
    window = SimpleNamespace(project_path=None, _project_file=None, saved_project=saved,
        _saving=True, _toast=notices.append, _refresh_document_state=lambda: None,
        _guard_edits=after.append)
    window._project_write_done = MethodType(app.MainWindow._project_write_done, window)
    def save(*args, **kwargs):
        raise PublishedFileError('Published; directory sync failed, crash durability is uncertain.')
    binding = SimpleNamespace(save=save)
    monkeypatch.setattr(app.GLib, 'idle_add', lambda callback, *args: callback(*args))
    monkeypatch.setattr(app, '_validate_source_crops', lambda *args: None)
    path = tmp_path / 'new.tlmaker'
    app.MainWindow._save_project_worker(window, path, current, [], lambda: None,
        binding, False, completion=lambda *args: completed.append(args))
    assert window.project_path == path and window._project_file is binding
    assert window.saved_project is saved and not window._saving and not after
    assert 'durability is uncertain' in notices[0]
    assert completed[0][1] and 'Published' in completed[0][1]
