"""Scrubbing reads viewer-sized frames from the background scrub cache instead of decoding; guarded runtime."""
import os
from pathlib import Path
import time

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio
from test_relink_ui import settle, window_for_test
from test_workspace import wait_preview
from test_source_change_ui import studio


def _until(predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        settle()
    return predicate()


def _scrub_all(window, count):
    """Scrub frame by frame; returns per-step times. Every step must be a cache hit (no decode queued)."""
    times = []
    for index in list(range(count)) + list(reversed(range(count))):
        started = time.perf_counter()
        window.preview_slider.set_value(index)
        times.append(time.perf_counter() - started)
        assert window._still_pending is None and window._still_runner is None, index
        assert window.preview_pixbuf is not None
    return times


def _open(window, folder, tmp_path, monkeypatch):
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
    window._confirm_import(); settle(); wait_preview(window)
    window._page_buttons['Media'].set_active(True); settle(); wait_preview(window)


def test_policy_change_retires_preview_workers_without_losing_a_pending_seek(tmp_path, monkeypatch):
    from timelapse_maker import app
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'photos'
    folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for index in range(4):
        image.fill((40 + 50 * index) << 24 | 0x4080ff)
        image.savev(str(folder / f'S{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    try:
        _open(window, folder, tmp_path, monkeypatch)
        assert _until(lambda: window._scrub_cache and window._scrub_cache.ready(window.active_ref, 0, 3))
        manager, original = window._scrub_cache, window.history.current
        late = []
        window._prefetched.clear()
        def defer(ref, index, done, **kwargs):
            late.append(done)
            return True
        monkeypatch.setattr(manager, 'request_frame', defer)
        window.preview_slider.set_value(3)
        target = folder / 'S003.png'
        assert late and window._scrub_waiting == target

        values = {**window._runtime, 'resource-profile': 'custom', 'worker-threads': 1}
        monkeypatch.setattr(app, 'read_preferences', lambda settings: {'values': dict(values)})
        window._refresh_preferences()
        assert window._scrub_cache is not manager and not window.play_button.get_active()
        late[0](None)
        assert _until(lambda: window._shown_path == target and window.preview_pixbuf is not None
                      and not window._scrub_waiting and not window._still_runner)
        assert abs(window.preview_pixbuf.get_pixels()[0] - 190) <= 3
        assert window._preview_index == 3 and window.history.current == original
        for key, value in (('worker-priority', 'low'), ('worker-memory-mib', 4096), ('worker-vram-mib', 64),
                           ('processing-backend', 'cpu')):
            assert _until(lambda: window._scrub_cache is not None)
            old = window._scrub_cache
            values[key] = value
            window._refresh_preferences()
            assert window._scrub_cache is not old and window.history.current == original
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def test_scrubbing_reads_the_background_cache(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for index in range(30):
        image.fill((index * 8) << 24 | 0x4080ff); image.savev(str(folder / f'S{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    try:
        _open(window, folder, tmp_path, monkeypatch)
        def filled():
            window._start_still_preview()
            cache = window._scrub_cache
            return cache is not None and cache.frame(cache.active, 0) is not None and cache.frame(cache.active, 29) is not None
        assert _until(filled)
        cache = window._scrub_cache
        assert any(p.is_dir() and not p.name.startswith('scrub-') for p in (tmp_path / 'proxies').iterdir())
        summaries = []
        original = window._refresh_edit_summaries
        monkeypatch.setattr(window, '_refresh_edit_summaries', lambda settings=None: (summaries.append(1), original(settings))[1])
        times = _scrub_all(window, 30)
        assert max(times) < 0.25 and sorted(times)[len(times) // 2] < 0.05, times
        # Scrub steps take the light path: the full update (Inspector summaries etc.) runs once afterwards.
        assert len(summaries) <= 2, len(summaries)
        assert window._full_preview_source is not None
        _until(lambda: window._full_preview_source is None, 2)
        assert summaries
        # Frames next to the playhead are prepared in the background.
        window.preview_slider.set_value(10); window.preview_slider.set_value(11)
        assert _until(lambda: any(key[2] == 12 for key in window._prefetched), 3)
        window.preview_slider.set_value(12)
        assert not any(key[2] == 12 for key in window._prefetched)  # used, not decoded again
        # The frame shown is the frame asked for (red channel encodes the index).
        window.preview_slider.set_value(17); settle()
        assert window.preview_pixbuf.get_pixels()[0] == 17 * 8
        assert window._preview_size == (320, 200)
        # Play reads the proxies: no separate playback cache, and frames advance.
        window.preview_slider.set_value(0); settle()
        window.play_button.set_active(True)
        assert _until(lambda: window._preview_index >= 5, 5)
        assert window._playback_cache is None and window._proxy_play
        window.play_button.set_active(False); settle()
    finally:
        window._stop_background_work(); window.destroy(); settle()
    # Proxies persist; only the scratch folder for raw decodes goes away.
    names = [p.name for p in (tmp_path / 'proxies').iterdir()]
    assert names and not any(name.startswith('scrub-') for name in names)
    # A new window reuses them at once: nothing is rebuilt.
    window = window_for_test(full=True)
    try:
        built = []
        import timelapse_maker.scrub_cache as scrub
        original = scrub._prepare_chunk
        monkeypatch.setattr(scrub, '_prepare_chunk', lambda *a, **k: (built.append(a[1]), original(*a, **k))[1])
        _open(window, folder, tmp_path, monkeypatch)
        def reused():
            window._start_still_preview()
            cache = window._scrub_cache
            return cache is not None and cache.status(cache.active).state == 'cached'
        assert _until(reused, 20)
        assert not built, built
        assert window.cache_status.get_visible() is False
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_real_photo_scrubbing_uses_reduced_jpeg_decode(tmp_path, monkeypatch, capsys):
    root = os.environ.get('PTM_REAL_PHOTOS')
    if not root or Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland and local photos')
    folder = tmp_path / 'real'; folder.mkdir()
    for source in sorted(Path(root).glob('P125*.JPG'))[:18]:
        (folder / source.name).symlink_to(source)  # originals stay read-only
    window = window_for_test(full=True)
    window.set_default_size(1920, 1000)
    try:
        _open(window, folder, tmp_path, monkeypatch)
        def filled():
            window._start_still_preview()
            cache = window._scrub_cache
            return cache is not None and cache.frame(cache.active, 0) is not None and cache.frame(cache.active, 17) is not None
        assert _until(filled, 60)
        cache = window._scrub_cache
        clip = cache.clip(cache.active)
        assert clip.decode_scale > 1, clip.plan
        times = _scrub_all(window, 18)
        with capsys.disabled():
            print(f'\nproxy plan {clip.plan[0]}px at 1/{clip.decode_scale}: '
                  f'median {sorted(times)[len(times) // 2] * 1000:.1f} ms, max {max(times) * 1000:.1f} ms per step')
        assert sorted(times)[len(times) // 2] < 0.05, times
        assert window._preview_size == (4592, 2584)
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_every_exported_clip_is_cached_and_progress_shows_only_while_caching(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'clips'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for prefix in ('A', 'B', 'C'):
        for index in range(30):
            image.fill(0x40608000 | index); image.savev(str(folder / f'{prefix}{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    seen_status = []
    original = window._refresh_cache_views
    def views():
        original(); seen_status.append(window.cache_status.get_visible())
    monkeypatch.setattr(window, '_refresh_cache_views', views)
    try:
        monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        window.import_selection.select_all(); window._confirm_import(); settle(); wait_preview(window)
        window._open_in_framing(); settle(); wait_preview(window)
        def all_cached():
            window._start_still_preview()
            manager = window._scrub_cache
            return manager is not None and len(manager.clips) == 3 and manager.progress()[0] == 90
        assert _until(all_cached, 60), window._scrub_cache and window._scrub_cache.progress()
        assert True in seen_status                                 # the label showed while caching
        settle()
        assert not window.cache_status.get_visible()               # and hides once everything is cached
        # Another clip of the export scrubs from its cache at once.
        editor = window.timeline_editor
        second = editor.timeline.spans[1]
        editor.seek(second.start_frame + 5); settle()
        assert window._still_pending is None and window._still_runner is None and window.preview_pixbuf is not None
        assert window._scrub_cache.clip(second.reference).cached(5)
    finally:
        window._stop_background_work(); window.destroy(); settle()



def test_play_falls_back_when_proxies_cannot_be_built_and_clear_removes_them(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for index in range(40):
        image.fill(0x203040ff); image.savev(str(folder / f'S{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    try:
        # Review can finish the entire proxy pass during _open. Install the one-byte budget first.
        monkeypatch.setattr(window, '_proxy_settings', lambda: ('medium', 1))
        _open(window, folder, tmp_path, monkeypatch)
        def over():
            window._start_still_preview()
            cache = window._scrub_cache
            return cache is not None and cache.status(cache.active).state == 'over_budget'
        assert _until(over, 20)
        window.play_button.set_active(True)
        assert _until(lambda: window._playback_cache is not None and not window._proxy_play, 20)
        start = window._preview_index
        assert _until(lambda: window._preview_index != start, 10)
        window.play_button.set_active(False); settle()
        # With a normal budget the proxies build; Clear proxies then removes them, including the shown clip's.
        monkeypatch.setattr(window, '_proxy_settings', lambda: ('medium', 20 * 1024**3))
        def cached():
            window._start_still_preview()
            cache = window._scrub_cache
            return cache is not None and cache.status(cache.active).state == 'cached'
        assert _until(cached, 30)
        left = []
        original = window._proxies_cleared
        def cleared(message):  # before the shown clip starts rebuilding (it is on screen, so it is built again)
            left.extend(p for p in (tmp_path / 'proxies').iterdir() if p.is_dir() and not p.name.startswith('scrub-'))
            return original(message)
        monkeypatch.setattr(window, '_proxies_cleared', cleared)
        window.clear_proxy_media()
        assert _until(lambda: not window._clearing_proxies, 20)
        assert not left, left
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_no_proxies_are_built_while_choosing_sequences(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for prefix in ('A', 'B'):
        for index in range(30):
            image.fill(0x40608000 | index); image.savev(str(folder / f'{prefix}{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    built = []
    import timelapse_maker.scrub_cache as scrub
    original = scrub._prepare_chunk
    monkeypatch.setattr(scrub, '_prepare_chunk', lambda *a, **k: (built.append(a[1]), original(*a, **k))[1])
    try:
        monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        window.import_selection.select_all(); window._inspect_sample(1); settle(); wait_preview(window)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline: window._start_still_preview(); settle()
        assert not built and not window.cache_status.get_visible()   # browsing the folder builds nothing
        window._confirm_import(); settle(); wait_preview(window)      # Review: building starts
        assert _until(lambda: (window._start_still_preview(), bool(built))[1], 20)
        # Going back to change the selection pauses building again.
        window.tabs['Import'].set_active(True); settle()
        window._start_still_preview(); settle()
        assert window._scrub_cache is None or window._scrub_cache.paused
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_review_page_builds_on_its_own_without_any_other_action(tmp_path, monkeypatch):
    """After confirming the import, checking files and building proceed with no clicks (no Play, no scrubbing)."""
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for prefix in ('A', 'B', 'C'):
        for index in range(30):
            image.fill(0x40608000 | index); image.savev(str(folder / f'{prefix}{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    try:
        monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        window.import_selection.select_all(); window._confirm_import(); settle()
        def states():
            manager = window._scrub_cache
            return [manager.status(ref).state for ref, _ in window._scrub_clips()[0]] if manager else []
        assert _until(lambda: states() and all(state == 'cached' for state in states()), 30), (
            states(), window._still_pending, window._still_runner, getattr(window, '_detail_timeout', None),
            getattr(window, '_detail_runner', None), len(window._thumbnail_pending), window._thumbnail_active)
    finally:
        window._stop_background_work(); window.destroy(); settle()


@pytest.mark.parametrize("fail_one", [False, True])
def test_large_export_rolls_through_a_bounded_window(tmp_path, monkeypatch, fail_one):
    """More exported sequences than the window: the builder tracks at most a window's worth, and all finish."""
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 40)
    for n in range(12):
        image.fill(0x40608000 | n)
        for index in range(2): image.savev(str(folder / f'Q{n:02}_{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    monkeypatch.setattr(window, 'PROXY_WINDOW', 4)
    if fail_one:
        from timelapse_maker import scrub_cache
        prepare = scrub_cache._prepare_chunk
        def fail_one_take(sequence, *args, **kwargs):
            if sequence.prefix == 'Q02_':
                raise ValueError('Simulated proxy failure')
            return prepare(sequence, *args, **kwargs)
        monkeypatch.setattr(scrub_cache, '_prepare_chunk', fail_one_take)
    sizes = []
    try:
        monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        window.import_selection.select_all(); window._confirm_import(); settle()
        exported = window._proxy_export()[0]
        assert len(exported) == 12
        def all_done():
            manager = window._scrub_cache
            if manager is not None: sizes.append(len(manager.clips))
            return manager is not None and len(window._proxy_export()[2].keys() | {
                r for r in manager.clips if manager.status(r).state == 'cached'}) == 12
        assert _until(all_done, 60), repr((window._proxy_cursor, window._scrub_cache.complete, window._scrub_cache.paused,
                                      window._scrub_cache.busy, window._still_pending, getattr(window, '_fill_retry', None),
                                      [(r.prefix, window._scrub_cache.status(r), window._scrub_cache.clips[r].error, window._scrub_cache.clips[r].failed) for r in window._scrub_cache.clips], window._scrub_cache.order, window._scrub_cache.active))
        assert max(sizes) <= 5  # the window plus the shown clip
        assert window._proxy_badge(exported[0][0])[3] == 'cached'
        flagged = next(ref for ref, seq in exported if seq.prefix == 'Q02_')
        assert window._scrub_cache.clip(flagged) is None
        assert window._proxy_badge(flagged)[3] == ('failed' if fail_one else 'cached')
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_opening_a_project_without_proxies_asks_and_builds_when_viewed(tmp_path, monkeypatch):
    """Missing proxies on open hold building until the user chooses; Build when viewed builds only the shown clip."""
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    from timelapse_maker.app import _ScanRequest
    from test_workspace import wait_io
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for prefix in ('A', 'B'):
        for index in range(30):
            image.fill(0x40608000 | index); image.savev(str(folder / f'{prefix}{index:03}.png'), 'png', [], [])
    proxies = lambda: [p for p in (tmp_path / 'proxies').iterdir() if p.is_dir() and not p.name.startswith('scrub-')]
    window = window_for_test(full=True)
    try:
        monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        window.import_selection.select_all(); window._confirm_import(); settle(); wait_preview(window)
        project_path = tmp_path / 'study.tlmaker'
        window._write_project(project_path); wait_io(window)
        # Proxies present: opening is quiet and nothing is asked.
        assert _until(lambda: (window._start_still_preview(), len(proxies()) == 2 and window._scrub_cache.complete)[1], 30)
        window._request_scan(_ScanRequest('open', path=project_path)); wait_preview(window)
        assert _until(lambda: window._proxy_check is None and not window._proxy_hold, 10)
        assert getattr(window, '_proxy_dialog', None) is None and not window._proxy_on_demand
        # Proxies removed since: opening holds building and asks.
        window.clear_proxy_media(); assert _until(lambda: not window._clearing_proxies, 20)
        window._discard_scrub_cache(); settle()
        for p in proxies(): __import__('shutil').rmtree(p)   # the shown clip may have started rebuilding
        window._request_scan(_ScanRequest('open', path=project_path)); wait_preview(window)
        assert _until(lambda: getattr(window, '_proxy_dialog', None) is not None, 10)
        assert 'missing for 2 of 2 sequences' in window._proxy_dialog.get_body()
        for _ in range(20): window._start_still_preview(); settle()
        assert not proxies() and window._proxy_hold                  # nothing built while the dialog waits
        window._proxy_dialog.force_close(); settle()                 # closing = Build when viewed
        assert window._proxy_on_demand and not window._proxy_hold
        assert _until(lambda: (window._start_still_preview(), len(proxies()) == 1
                               and window._scrub_cache is not None and window._scrub_cache.complete)[1], 30)
        settle(); window._refresh_cache_views()
        assert window.cache_status.get_visible() and window.cache_label.get_label() == 'Proxies built when viewed'
        assert window.proxy_build_all.get_visible() and len(window._scrub_cache.clips) == 1
        other = next(ref for ref, _ in window._proxy_export()[0] if ref != window._scrub_cache.active)
        assert window._proxy_badge(other)[0] == 'Built when viewed'
        window.proxy_build_all.emit('clicked')                       # Build all: the rest follows
        assert _until(lambda: (window._start_still_preview(), len(proxies()) == 2 and window._scrub_cache.complete)[1], 30)
        assert not window._proxy_on_demand and not window.proxy_build_all.get_visible()
        # Remove unused keeps this project's proxies.
        stray = tmp_path / 'proxies' / ('f' * 32); stray.mkdir(); (stray / 'meta.json').write_text('{}')
        (stray / '.lock').touch()  # only cache-owned directories with a lease file can be evicted
        window.remove_unused_proxy_media(); assert _until(lambda: not window._clearing_proxies, 20)
        assert not stray.exists() and len(proxies()) == 2
        # A remembered choice skips the dialog.
        from timelapse_maker.preferences import update_preferences
        update_preferences({'proxy-on-open': 'build'}, settings=window.settings_store)
        try:
            window._discard_scrub_cache(); settle()
            for p in proxies(): __import__('shutil').rmtree(p)
            window._request_scan(_ScanRequest('open', path=project_path)); wait_preview(window)
            assert _until(lambda: window._proxy_check is None and not window._proxy_hold, 10)
            assert getattr(window, '_proxy_dialog', None) is None and not window._proxy_on_demand
        finally:
            update_preferences({'proxy-on-open': 'ask'}, settings=window.settings_store)
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_cache_worker_start_failure_releases_busy_flags_and_held_preview(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from timelapse_maker import app
    if Gdk.Display.get_default() is None:
        pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    try:
        settle()
        monkeypatch.setattr(window, '_proxy_roots', lambda: (tmp_path / 'proxies',))
        monkeypatch.setattr(window, '_render_roots', lambda: (tmp_path / 'effects',))
        monkeypatch.setattr(window, '_proxy_export', lambda: ([(None, object())], {None: 0}, set()))
        monkeypatch.setattr(window, '_finished_executor', None, raising=False)
        manager = Mock()
        window._scrub_cache = manager
        window._proxy_hold = True
        monkeypatch.setattr(window, '_resume_proxies', Mock(return_value=False))
        start = app.threading.Thread.start

        def failed(worker):
            if worker.name in ('proxy-clear', 'proxy-check', 'proxy-remove', 'render-cache-clear'):
                raise RuntimeError('No thread available')
            return start(worker)

        monkeypatch.setattr(app.threading.Thread, 'start', failed)
        for action in (window.remove_unused_proxy_media, window.clear_proxy_media, window.clear_render_cache):
            with pytest.raises(RuntimeError, match='No thread'):
                action()
            assert not getattr(window, '_clearing_proxies', False)
            assert not getattr(window, '_clearing_renders', False)
        assert _until(lambda: manager.close.called)
        window._check_proxies_on_open()
        assert window._proxy_check is None and not window._proxy_hold
        assert _until(lambda: window._resume_proxies.called)
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def test_low_power_limits_automatic_proxies_but_honours_build_all_and_manual_ranges(studio, monkeypatch):
    from timelapse_maker import resources
    window, _, _ = studio
    assert len(window._scrub_clips()[0]) == 2
    monkeypatch.setitem(window._runtime, 'resource-profile', 'low-power')
    window._update_proxy_power()
    clips, active = window._scrub_clips()
    assert [ref for ref, seq in clips] == [active]
    other = next(ref for ref in window._sequence_indices if ref != active)
    window._manual_proxy = other
    assert [ref for ref, seq in window._scrub_clips()[0]] == [active, other]
    window._manual_proxy = None
    monkeypatch.setitem(window._runtime, 'resource-profile', 'auto')
    monkeypatch.setattr(resources, 'on_battery', lambda: False)
    window._update_proxy_power()
    assert not window._proxy_on_demand
    monkeypatch.setattr(resources, 'on_battery', lambda: True)
    window._update_proxy_power()
    window._refresh_cache_views()
    assert window._proxy_on_demand and window.proxy_build_all.get_visible()
    window.proxy_build_all.emit('clicked')
    window._update_proxy_power()
    assert not window._proxy_on_demand and len(window._scrub_clips()[0]) == 2
