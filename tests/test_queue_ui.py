"""Desktop delivery requires two explicit actions and waits for preview release."""
import fcntl
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.app import Gdk
from timelapse_maker import queue_ui
from timelapse_maker.rendering import RenderResult
from test_relink_ui import window_for_test, settle
from test_persistent_queue import delivery, fake_renderer, saved_shoot, reviewed


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def desktop(delivery, monkeypatch):
    session, store = delivery
    window = window_for_test()
    window.history, window.project_path = session, session.file.path
    window.sequences, window.saved_project = session.sequences, session.current
    window._pending_crop_axis = lambda: None
    window._project_from_ui = lambda: session.current
    window._begin_queue_delivery = Mock(return_value=True)
    window._delivery_released = Mock(return_value=False)
    window._queue_progress = Mock(return_value=False)
    window._finish_queue_delivery = Mock(return_value=False)
    monkeypatch.setattr(queue_ui, 'QueueStore', lambda: store)
    monkeypatch.setattr(queue_ui, '_login_bus', Mock(return_value=object()))
    monkeypatch.setattr(queue_ui, '_power_support', lambda: ['Suspend', 'PowerOff'])
    monkeypatch.setattr(queue_ui, '_perform_power', Mock(side_effect=AssertionError('Power actions forbidden in tests')))
    window._append_log = lambda text: window.messages.append(text)
    window.messages = []
    try:
        yield window, store
    finally:
        queue_ui.close_queue(window)
        window.destroy()
        settle()


def test_review_replace_consent_and_release_are_independent(desktop, monkeypatch):
    window, store = desktop
    destination = Path(reviewed(window.history, store).summary()['jobs'][0]['paths'][0])
    destination.parent.mkdir()
    destination.write_bytes(b'old delivery')
    calls = fake_renderer(monkeypatch)
    dialog = queue_ui.enqueue(window, [window.history.current])
    settle()
    assert dialog.confirmation.get_default_response() == 'back'
    assert not dialog.confirmation.get_response_enabled('add')
    assert not calls and not store.inspect()['jobs']
    dialog.overwrite.set_active(True)
    dialog.full.set_active(True)
    alert = dialog.confirmation
    alert.emit('response', 'add')
    alert.force_close()
    settle()
    assert dialog.start.get_sensitive() and dialog.power.get_selected() == 0
    assert dialog.jobs[0]['settings']['verification'] == 'full'
    assert destination.read_bytes() == b'old delivery'
    dialog.start.emit('clicked')
    settle()
    assert window._delivery_released.called and not calls
    window._delivery_released.return_value = True
    settle()
    assert len(calls) == 1 and destination.read_bytes() == b'verified'
    message, success, result = window._finish_queue_delivery.call_args.args
    assert success and result == RenderResult(completed=(destination,), message=message)
    assert window._finish_queue_delivery.call_args.kwargs == {'open_folder': True}
    assert not getattr(window, '_queue_power', None)


def test_queue_start_error_has_no_publication_receipt(desktop):
    window, store = desktop
    run = window._queue_run = queue_ui.QueueRun(window, store.inspect()['revision'], '')
    run.done(None, 'Another delivery is running.')
    window._finish_queue_delivery.assert_called_once_with('Another delivery is running.', False)


def test_retained_photos_show_no_movie_rate_and_verify_every_image(desktop):
    from timelapse_maker.operations import apply_edit
    window, store = desktop
    apply_edit(window.history, {'variant': dict(action='duplicate', name='Retained')})
    apply_edit(window.history, {'variant': dict(action='configure', kind='photos', mode='retained')})
    store.enqueue(reviewed(window.history, store))
    dialog = queue_ui.present_queue(window)
    settle()
    summary = queue_ui._summary(dialog.jobs[0])
    assert 'retained photos' in summary and 'fps' not in summary
    assert 'Check every image and checksum' in dialog.details.get_label()


def test_linked_queue_controls_keep_master_ahead_of_its_proxy(desktop):
    from timelapse_maker.operations import apply_edit
    from timelapse_maker.variants import select
    window, store = desktop
    proxy = apply_edit(window.history, {'variant': {'action': 'proxy', 'name': 'For Resolve'}})
    master, _ = store.enqueue(store.review([proxy, select(proxy, 'master')], window.sequences))['jobs']
    store.enqueue(store.duplicate_review(master['id'], store.root.parent / 'copy'))
    dialog = queue_ui.present_queue(window)
    settle()
    assert 'Linked proxies · For Resolve' in dialog.details.get_label()
    assert not dialog.actions['down'].get_sensitive()
    assert not dialog.actions['remove'].get_sensitive()
    dialog.selection.set_selected(1)
    assert f"Linked master · {master['name']}" in dialog.details.get_label()
    assert not dialog.actions['up'].get_sensitive()
    assert dialog.actions['remove'].get_sensitive() and dialog.actions['down'].get_sensitive()
    dialog.actions['down'].emit('clicked')
    settle()
    assert dialog.selection.get_selected() == 2 and dialog.actions['up'].get_sensitive()
    dialog.selection.set_selected(0)
    assert dialog.actions['down'].get_sensitive() and not dialog.actions['remove'].get_sensitive()


@pytest.mark.parametrize('checkpoint_error', [False, True])
def test_partial_delivery_distinguishes_published_pending_and_planned(desktop, monkeypatch, checkpoint_error):
    from timelapse_maker.operations import apply_edit
    window, store = desktop
    apply_edit(window.history, {'duplicate_edit': 1})
    row, = store.enqueue(reviewed(window.history, store))['jobs']
    first, second = row['paths']
    fake_renderer(monkeypatch, hook=lambda index, runner: runner.cancel())
    if checkpoint_error:
        write = store._write
        def fail_checkpoint(index):
            if index['jobs'][0]['completed']:
                raise OSError('checkpoint write failed')
            write(index)
        monkeypatch.setattr(store, '_write', fail_checkpoint)
    run = window._queue_run = queue_ui.QueueRun(window, store.inspect()['revision'], '')
    run.done(store.run(run.runner), None)
    assert f'Published · {first}' in window.messages
    message, success, result = window._finish_queue_delivery.call_args.args
    assert not success and result == RenderResult(completed=(Path(first),), success=False,
                                                 cancelled=not checkpoint_error, message=message)
    assert Path(first).is_file() and not Path(second).exists()
    dialog = queue_ui.present_queue(window)
    settle()
    details = dialog.details.get_label().splitlines()
    receipt = 'Publication unconfirmed' if checkpoint_error else 'Published'
    assert f'{receipt} · {first}' in details and f'Planned · {second}' in details
    assert dialog.actions['resume'].get_sensitive()
    assert '0.0 frames/s' not in dialog.message.get_label()


def test_power_is_per_run_and_cancellable_after_success(desktop, monkeypatch):
    window, store = desktop
    store.enqueue(reviewed(window.history, store))
    fake_renderer(monkeypatch)
    dialog = queue_ui.present_queue(window)
    settle()
    assert dialog.power.get_selected() == 0
    window._delivery_released.return_value = True
    dialog.power.set_selected(1)
    dialog.start.emit('clicked')
    for _ in range(8):
        settle()
        if getattr(window, '_queue_power', None) or window.messages:
            break
    assert dialog.power.get_selected() == 0
    assert getattr(window, '_queue_power', None), (dialog.status.get_label(), window.messages)
    assert window._finish_queue_delivery.call_args.kwargs == {'open_folder': False}
    countdown = window._queue_power
    assert countdown.alert.get_default_response() == 'cancel'
    window.saved_project = None
    for _ in range(8):
        settle()
        if window._queue_power is None:
            break
    assert window._queue_power is None
    queue_ui._perform_power.assert_not_called()


@pytest.mark.parametrize('action', ['pause', 'cancel'])
def test_late_external_stop_preserves_success_and_disarms_power(desktop, monkeypatch, action):
    from timelapse_maker import persistent_queue
    window, store = desktop
    row, = store.enqueue(reviewed(window.history, store))['jobs']
    # Make the final index write responsible for observing an external stop.
    monkeypatch.setattr(persistent_queue._Delivery, '_monitor', lambda job: job.stop.wait())
    fake_renderer(monkeypatch, hook=lambda *_: store.change(action, row['id']))
    countdown = Mock()
    monkeypatch.setattr(queue_ui, '_countdown', countdown)
    run = window._queue_run = queue_ui.QueueRun(window, store.inspect()['revision'], 'PowerOff')
    run.store = store
    result = store.run(run.runner)
    assert result['success'] and result['completed'] == row['paths']
    run.done(result, None)
    message, success, receipt = window._finish_queue_delivery.call_args.args
    assert success and receipt == RenderResult(completed=tuple(map(Path, row['paths'])), message=message)
    assert window._finish_queue_delivery.call_args.kwargs == {'open_folder': False}
    countdown.assert_not_called()
    queue_ui._perform_power.assert_not_called()


@pytest.mark.parametrize("change", ["revision", "document", "catalog", "pending"])
def test_stale_review_does_not_create_queue_entries(desktop, change, tmp_path):
    window, store = desktop
    dialog = queue_ui.enqueue(window, [window.history.current])
    settle()
    if change == 'revision':
        window.history.undo()
    elif change == 'document':
        window.project_path = tmp_path / 'save-as.tlmaker'
    elif change == 'catalog':
        window.sequences = list(window.sequences)
    else:
        window._scan_busy = True
    alert = dialog.confirmation
    alert.emit('response', 'add')
    alert.force_close()
    settle()
    assert not store.inspect()['jobs'] and 'changed' in dialog.status.get_label()


@pytest.mark.parametrize("flag", ["_scan_busy", "_saving"])
def test_queue_run_waits_for_the_open_project_to_settle(desktop, flag):
    window, store = desktop
    store.enqueue(reviewed(window.history, store))
    dialog = queue_ui.present_queue(window)
    settle()
    setattr(window, flag, True)
    dialog.start.emit('clicked')
    assert 'scan or save' in dialog.status.get_label()
    window._begin_queue_delivery.assert_not_called()
    assert not getattr(window, '_queue_run', None)
    assert dialog._tick()
    assert not dialog.start.get_sensitive() and not dialog.actions['duplicate'].get_sensitive()
    setattr(window, flag, False)
    assert dialog._tick()
    assert dialog.start.get_sensitive() and dialog.actions['duplicate'].get_sensitive()


def test_power_requires_unchanged_queue_no_edits_and_released_preview(desktop, monkeypatch):
    window, store = desktop
    store.enqueue(reviewed(window.history, store))
    fake_renderer(monkeypatch)
    run = queue_ui.QueueRun(window, store.inspect()['revision'], 'Suspend')
    result = store.run(run.runner)
    assert result['success']
    revision = result['queue_revision']
    assert queue_ui._power_ready('Suspend', revision)
    assert queue_ui._idle(run, final=True)
    window.source_changes = SimpleNamespace(_timer=1)
    assert not queue_ui._idle(run)
    window.source_changes = SimpleNamespace(_pending=object())
    assert not queue_ui._idle(run)
    window.source_changes = None
    with store._worker() as active:
        assert active and not queue_ui._power_ready('Suspend', revision)
    window._finished_cache = SimpleNamespace(busy=True)
    assert queue_ui._idle(run) and not queue_ui._idle(run, final=True)
    window._finished_cache = None
    window.history.begin_group()
    assert not queue_ui._idle(run)
    window.history.end_group()
    for field in ('_still_runner', '_still_pending', '_detail_timeout', '_recipe_future', '_finished_pending'):
        setattr(window, field, object())
        assert queue_ui._idle(run) and not queue_ui._idle(run, final=True), field
        setattr(window, field, None)
    row = store.inspect()['jobs'][0]
    store.change('move', row['id'], index=0, expected_revision=revision)
    assert not queue_ui._power_ready('Suspend', revision)
    queue_ui._perform_power.assert_not_called()


@pytest.mark.parametrize('outcome', ['dispatch', 'cancel', 'edit', 'queue_changed', 'export_busy',
                                     'unfinished_size', 'unfinished_timecode'])
def test_final_power_dispatch_holds_queue_and_worker_locks(desktop, monkeypatch, tmp_path, outcome):
    """Only a fake bus and a simulated action are permitted, even on the dispatch path."""
    from timelapse_maker import rendering
    window, store = desktop
    export_lock = tmp_path / 'test-export.lock'
    monkeypatch.setattr(rendering, '_export_lock_path', lambda: export_lock)
    store.enqueue(reviewed(window.history, store))
    fake_renderer(monkeypatch)
    run = queue_ui.QueueRun(window, store.inspect()['revision'], 'Suspend')
    run.store = store
    result = store.run(run.runner)
    assert result['success']
    run.completed_revision = result['queue_revision']
    assert queue_ui._power_ready(run.power, run.completed_revision)
    countdown = window._queue_power = queue_ui._PowerCountdown(run)
    paths = (store.root, store.root / '.worker', export_lock)
    def check_locks(*_):
        for path in paths:
            fd = os.open(path, os.O_RDONLY)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
    simulated = Mock(side_effect=check_locks)
    monkeypatch.setattr(queue_ui, '_perform_power', simulated)
    if outcome == 'queue_changed':
        before = store.inspect()
        store.change('move', before['jobs'][0]['id'], index=0, expected_revision=before['revision'])
    if outcome == 'export_busy':
        with rendering._export_lock() as acquired:
            assert acquired
            request = queue_ui._power_request(run)
    else:
        request = queue_ui._power_request(run)
    assert (request is None) == (outcome in ('queue_changed', 'export_busy'))
    if outcome == 'cancel':
        countdown.cancel()
    if outcome == 'edit':
        window.saved_project = None
    if outcome == 'unfinished_size':
        window.scale_combo = SimpleNamespace(get_active_id=lambda: 'custom')
        window.custom_width = SimpleNamespace(get_text=lambda: '1080')
        window.custom_height = SimpleNamespace(get_text=lambda: '')
        assert not queue_ui._idle(run)
    if outcome == 'unfinished_timecode':
        window.delivery_clock = SimpleNamespace(code=SimpleNamespace(get_text=lambda: '01:00'), value='')
        assert not queue_ui._idle(run)
    countdown._ready(request, None)
    assert window._queue_power is None
    if outcome == 'dispatch':
        simulated.assert_called_once_with(queue_ui._login_bus.return_value, 'Suspend', countdown._finished)
    else:
        simulated.assert_not_called()
    # A cancelled or stale GTK callback must also release every lease.
    for path in paths:
        if path.exists():
            fd = os.open(path, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)


def test_power_cannot_use_an_unavailable_machine_lock(tmp_path, monkeypatch):
    from timelapse_maker import rendering
    blocked = tmp_path / 'not-a-folder'
    blocked.touch()
    monkeypatch.setattr(rendering, '_export_lock_path', lambda: blocked / 'lock')
    with rendering._export_lock() as acquired:
        assert not acquired
