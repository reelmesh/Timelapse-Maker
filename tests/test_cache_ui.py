"""GTK proxy management with synthetic storage and no decoder or renderer."""
from concurrent.futures import CancelledError
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker import cache_ui
from timelapse_maker.engine import Sequence
from timelapse_maker.project import Project, SequenceRef
from timelapse_maker.relink import capture_sources
from test_relink_ui import settle, window_for_test


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


@pytest.fixture
def proxy_window(tmp_path, monkeypatch):
    window = window_for_test()
    photos = []
    for prefix, count in (('A', 25), ('B', 48)):
        frames = tuple(tmp_path / f'{prefix}{i:03}.jpg' for i in range(count))
        for frame in frames:
            frame.write_bytes(b'photo')
        photos.append(Sequence(tmp_path, prefix, '.jpg', 0, 3, frames))
    refs = tuple(map(SequenceRef.of, photos))
    project = capture_sources(Project(selected_sequences=refs), photos)
    window.history = SimpleNamespace(current=project)
    window.sequences, window.active_ref = photos, refs[1]
    window._sequence_indices = {ref: i for i, ref in enumerate(refs)}
    window._proxy_root = lambda: tmp_path / 'proxies'
    window._proxy_done = dict.fromkeys(refs)
    window._choosing_sequences = lambda: False
    window._toast = Mock()
    window._resume_proxies = Mock()
    window._finished_fill = Mock()
    window.play_button = Gtk.ToggleButton(active=True)
    def usage(roots, sequences, quality):
        assert threading.current_thread() is not threading.main_thread()
        assert sequences == photos[::-1] and quality == 'medium'
        return 4096, (3072, 1024)
    monkeypatch.setattr(cache_ui, 'runtime_values', lambda: {'proxy-quality': 'medium'})
    monkeypatch.setattr(cache_ui, 'project_proxy_usage', usage)
    try:
        yield window
    finally:
        cache_ui.cancel_cache(window)
        settle()
        window.destroy()
        settle()


def test_usage_active_sequence_first_and_inclusive_range_without_history_changes(proxy_window):
    window = proxy_window
    before = window.history.current
    dialog = cache_ui.present_cache(window)
    settle()
    assert dialog.ref == window.active_ref
    assert '3.0 KiB' in dialog.usage.get_label() and '4.0 KiB' in dialog.usage.get_label()
    assert dialog.first.get_value_as_int() == 1 and dialog.last.get_value_as_int() == 48
    dialog.choice.set_selected(1)
    assert '1.0 KiB' in dialog.usage.get_label() and dialog.last.get_value_as_int() == 25
    assert not window._resume_proxies.called
    dialog.first.set_value(10)
    dialog.last.set_value(3)
    dialog.build.emit('clicked')
    assert not window._resume_proxies.called
    dialog.last.set_value(20)
    dialog.build.emit('clicked')
    assert window._proxy_ranges == {dialog.ref: (9, 19)} and window._manual_proxy == dialog.ref
    assert dialog.ref not in window._proxy_done and window._resume_proxies.call_count == 1
    window._paused_builds = {'scrub'}
    dialog.whole.emit('clicked')
    assert not window._proxy_ranges and window.history.current is before
    assert 'Resume Source proxies' in dialog.status.get_label() and window._paused_builds == {'scrub'}


def test_transfer_cancels_without_resuming_playback_and_recovers_for_success(proxy_window, tmp_path, monkeypatch):
    window = proxy_window
    dialog = cache_ui.present_cache(window)
    settle()
    def wait_for_cancel(*args, cancelled, progress, **kwargs):
        progress('Verifying original photos', 4, 48)
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if cancelled():
                raise CancelledError()
            time.sleep(.005)
        raise RuntimeError('No cancellation received')
    monkeypatch.setattr(cache_ui, 'export_proxy_bundle', wait_for_cancel)
    dialog._transfer(tmp_path / 'transfer.ptmproxies', False)
    settle()
    assert window._clearing_proxies and not dialog.controls.get_sensitive() and not window.play_button.get_active()
    assert '4 of 48' in dialog.status.get_label()
    dialog.cancel.emit('clicked')
    settle()
    assert window._cache_transfer is None and not window._clearing_proxies
    assert 'cancelled' in dialog.status.get_label() and dialog.controls.get_sensitive()
    monkeypatch.setattr(cache_ui, 'export_proxy_bundle', lambda *args, **kwargs: 4096)
    dialog._transfer(tmp_path / 'transfer.ptmproxies', False)
    settle()
    assert 'Export complete' in dialog.status.get_label() and '4.0 KiB' in dialog.status.get_label()
    assert not window.play_button.get_active() and window._resume_proxies.call_count == 2
    assert window._finished_fill.call_count == 2


def test_project_change_invalidates_dialog_and_late_build(proxy_window):
    window = proxy_window
    dialog = cache_ui.present_cache(window)
    window.history.current = Project()
    dialog.build.emit('clicked')
    assert not window._resume_proxies.called
    cache_ui.cancel_cache(window)
    settle()
    assert window._cache_dialog is None


@pytest.mark.parametrize('waiting, pending', [(17, False), (16, False), (17, True)])
def test_transfer_replaces_only_the_current_outstanding_proxy_read(proxy_window, tmp_path, monkeypatch,
                                                                   waiting, pending):
    window = proxy_window
    dialog = cache_ui.present_cache(window)
    frames = dialog.sequence.frames
    window._scrub_cache = manager = Mock()
    window._scrub_waiting = frames[waiting]
    window._preview_path = frames[17]
    window._still_generation = 42
    window._still_pending = queued = (42, frames[17]) if pending else None
    window._start_still_preview = Mock()
    monkeypatch.setattr(cache_ui, 'export_proxy_bundle', lambda *args, **kwargs: 4096)
    dialog._transfer(tmp_path / 'transfer.ptmproxies', False)
    assert window._scrub_cache is None and window._scrub_waiting is None
    if waiting == 17 and not pending:
        window._start_still_preview.assert_called_once_with()
        assert window._still_pending == (42, frames[17])
    else:
        window._start_still_preview.assert_not_called()
        assert window._still_pending is queued
    settle()
    manager.cancel.assert_called_once_with()
    manager.close.assert_called_once_with()
    assert 'Export complete' in dialog.status.get_label()


def test_transfer_launch_failure_releases_store_and_keeps_refresh_available(proxy_window, tmp_path, monkeypatch):
    window = proxy_window
    dialog = cache_ui.present_cache(window)
    settle()
    window._scrub_cache = manager = Mock()
    window._close_proxy_store = Mock()
    thread = Mock()
    thread.start.side_effect = RuntimeError('No worker available')
    worker = SimpleNamespace(Event=threading.Event, Thread=Mock(return_value=thread))
    monkeypatch.setattr(cache_ui, 'threading', worker)
    dialog._transfer(tmp_path / 'transfer.ptmproxies', False)
    window._close_proxy_store.assert_called_once_with(manager)
    assert window._cache_transfer is None and not window._clearing_proxies
    assert dialog.get_can_close() and dialog.controls.get_sensitive() and not dialog.spinner.get_visible()
    assert 'No worker available' in dialog.status.get_label()
    assert dialog.refresh.get_sensitive() and 'unavailable' in dialog.usage.get_label()
    window._resume_proxies.assert_called_once_with()
    window._finished_fill.assert_called_once_with()


def test_late_proxy_chooser_respects_package_transfer(proxy_window, tmp_path):
    window = proxy_window
    dialog = cache_ui.present_cache(window)
    window._cache_transfer = transfer = threading.Event()
    dialog._transfer(tmp_path / 'transfer.ptmproxies', False)
    assert window._cache_transfer is transfer and not transfer.is_set()
    assert window.play_button.get_active() and 'Reopen' in dialog.status.get_label()
