"""A separate review and explicit publication are required for project copies."""
from types import SimpleNamespace
from unittest.mock import Mock
import shutil
import threading

import pytest

from timelapse_maker import package_ui
from timelapse_maker.app import Gdk, MainWindow
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.package_ui import present_package
from test_project_sources import saved_shoot
from test_relink_ui import window_for_test, settle

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires GTK')


def test_review_changes_invalidate_copy_and_open_is_explicit(saved_shoot, tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic copies.')
    session, _, path = saved_shoot
    owner = window_for_test()
    owner.history, owner.sequences, owner.project_path = session, session.sequences, path
    owner._open_recent_project, owner._toast = Mock(), Mock()
    owner._finished_cache, owner._scrub_cache = Mock(paused=False), Mock(paused=True)
    owner._scrub_fill, owner._finished_fill = Mock(), Mock()
    dialog = present_package(owner)
    try:
        dialog.parent_folder = tmp_path
        dialog.name.set_text('A')
        dialog.review.emit('clicked')
        settle()
        assert dialog.copy.get_sensitive() and not (tmp_path / 'A').exists()
        owner._finished_cache.pause.assert_called_once_with()
        owner._finished_cache.resume.assert_called_once_with()
        owner._scrub_cache.resume.assert_not_called()
        owner._scrub_fill.assert_called_once_with()
        owner._finished_fill.assert_called_once_with()
        dialog.name.set_text('B')
        assert not dialog.copy.get_sensitive()
        dialog.review.emit('clicked')
        settle()
        dialog.copy.emit('clicked')
        settle()
        target = tmp_path / 'B/project.tlmaker'
        assert target.is_file() and dialog.open_copy.get_visible()
        assert owner._cache_transfer is None and (tmp_path / 'A').exists() is False
        owner._open_recent_project.assert_not_called()
        dialog.open_copy.emit('clicked')
        owner._open_recent_project.assert_called_once_with(target)
    finally:
        dialog.force_close()
        owner.destroy()
        settle()


def test_proxy_cleanup_blocks_copy_and_worker_launch_failure_releases_controls(saved_shoot, tmp_path, monkeypatch):
    session, _, path = saved_shoot
    owner = window_for_test()
    owner.history, owner.sequences, owner.project_path = session, session.sequences, path
    owner._finished_cache, owner._scrub_cache = Mock(paused=True), Mock(paused=False)
    owner._scrub_fill, owner._finished_fill, owner._toast = Mock(), Mock(), Mock()
    try:
        owner._clearing_proxies = True
        assert present_package(owner) is None
        owner._clearing_proxies = False
        dialog = present_package(owner)
        dialog.parent_folder = tmp_path
        dialog.name.set_text('Draft')
        owner._clearing_proxies = True
        dialog.review.emit('clicked')
        assert 'busy' in dialog.status.get_label()
        owner._scrub_cache.pause.assert_not_called()

        owner._clearing_proxies = False
        thread = Mock()
        thread.start.side_effect = RuntimeError('No worker available')
        worker = SimpleNamespace(Event=threading.Event, Thread=Mock(return_value=thread))
        monkeypatch.setattr(package_ui, 'threading', worker)
        dialog.review.emit('clicked')
        assert owner._cache_transfer is None and dialog.event is None
        assert dialog.get_can_close() and dialog.controls.get_sensitive() and dialog.review.get_sensitive()
        assert not dialog.cancel.get_visible() and not dialog.copy.get_sensitive()
        assert 'No worker available' in dialog.status.get_label()
        owner._scrub_cache.pause.assert_called_once_with()
        owner._scrub_cache.resume.assert_called_once_with()
        owner._finished_cache.resume.assert_not_called()
        owner._scrub_fill.assert_called_once_with()
        owner._finished_fill.assert_called_once_with()
        assert not (tmp_path / 'Draft').exists()
    finally:
        if getattr(owner, '_package_dialog', None):
            owner._package_dialog.force_close()
        owner.destroy()
        settle()


@pytest.mark.parametrize('kind', ['scrub', 'finished'])
def test_deferred_fill_respects_transfer_until_released(kind):
    owner = SimpleNamespace(_cache_transfer=threading.Event(), _rendering=False, _playing=False, _still_pending=None,
                            _scrub_cache=Mock(paused=True), _preview_path=None, _scrub_clips=lambda: ([], None),
                            _scrub_used=Mock(return_value=0), _refresh_cache_views=Mock(),
                            _finished_cache=Mock(paused=True), _finished_memo=(None, None, object()),
                            _background_blocked=lambda: None)
    manager = getattr(owner, f'_{kind}_cache')
    fill = getattr(MainWindow, f'_{kind}_fill')
    fill(owner)
    manager.resume.assert_not_called()
    manager.fill.assert_not_called()
    owner._cache_transfer = None
    fill(owner)
    manager.resume.assert_called_once_with()
    manager.fill.assert_called_once_with()


@pytest.mark.parametrize('cleanup', [MainWindow.remove_unused_proxy_media, MainWindow.clear_proxy_media])
def test_proxy_cleanup_cannot_interrupt_a_transfer(cleanup):
    transfer = threading.Event()
    owner = SimpleNamespace(_cache_transfer=transfer, _rendering=False, _clearing_proxies=False,
                            _scrub_cache=Mock())
    owner._check_proxy_cleanup = lambda: MainWindow._check_proxy_cleanup(owner)
    with pytest.raises(RuntimeError, match='transfer'):
        cleanup(owner)
    assert not owner._clearing_proxies and owner._cache_transfer is transfer and not transfer.is_set()
    owner._scrub_cache.cancel.assert_not_called()
