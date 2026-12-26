from pathlib import Path
from types import SimpleNamespace
import time

import pytest

from timelapse_maker.app import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk, MainWindow
from timelapse_maker.framing import drag_rect, hit_test
from timelapse_maker.project import Crop, SequenceRef, load_project


def wait_io(window):
    deadline = time.monotonic() + 10
    while (window._scan_active is not None or window._scan_pending or window._saving) and time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.01)
    assert window._scan_active is None and not window._scan_pending and not window._saving


def wait_preview(window, success=True):
    wait_io(window)
    deadline = time.monotonic() + 10
    while (window._still_runner or window._still_pending) and time.monotonic() < deadline:
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)
        time.sleep(.01)
    assert (window.preview_pixbuf is not None) == success, window.preview_label.get_label()
    assert window._still_runner is None


def confirm_import(window, framing=True):
    """Review sequences, then Open in Framing: other tabs stay blocked until a scan is confirmed."""
    window._confirm_import(); wait_preview(window)
    assert window.tabs['Sequences'].get_active()
    if framing:
        window._open_in_framing(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Framing'


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_prepared_playback_reuses_cache_preserves_crop_and_cleans_up(tmp_path, monkeypatch):
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for index, color in enumerate((0xff0000ff, 0x00ff00ff, 0x0000ffff)):
        image.fill(color); image.savev(str(source / f'A{index:03}.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.PreparedPlaybackTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    monkeypatch.setattr(window, '_scrub_cache_for', lambda path: None)  # the playback cache path (Deflicker exposure)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    def until(predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.002)
        assert predicate(), window.preview_label.get_label()
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window)
        confirm_import(window);window._preset_crop(1, 1)
        crop = window._crop_rect()
        window.play_button.set_active(True);window.play_button.set_active(False);window.play_button.set_active(True)
        until(lambda: window._playback_cache is not None)
        cache = window._playback_cache; seen = set(); end = time.monotonic() + .7
        while time.monotonic() < end:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            if window.preview_pixbuf and window._still_runner is None:
                seen.add(window._preview_index)
                assert window._preview_path == window._preview_frames[window._preview_index]
                assert window._preview_file_bytes == window._preview_path.stat().st_size
            time.sleep(.002)
        assert seen == {0, 1, 2}
        assert window._preview_size == (320, 200) and window._crop_rect() == crop
        window.play_button.set_active(False);wait_preview(window)
        until(lambda: window._texture_pixbuf is window.preview_pixbuf)
        displayed = tmp_path / 'display.png'
        assert window._preview_texture.save_to_png(str(displayed))
        assert GdkPixbuf.Pixbuf.new_from_file(str(displayed)).get_pixels()[:3] == window.preview_pixbuf.get_pixels()[:3]
        window.play_button.set_active(True)
        assert window._playback_cache is cache and not window._playback_building
        window._reset_project()
        until(lambda: cache.fd is None and window._playback_closing == 0)
        assert not window._playing and window._play_source is None
        assert not list((tmp_path / 'cache/playback').glob('session-*'))
    finally:
        window._stop_background_work(); window.destroy()


def test_crop_gestures_keep_the_rectangle_inside_the_source():
    bounds = (400, 300)
    rect = drag_rect("draw", None, (300, 200), (80, 40), bounds)
    assert rect == (80, 40, 220, 160)
    assert hit_test(rect, 75, 44, 8) == "wn"
    assert hit_test(rect, 150, 120, 8) == "move"
    assert drag_rect("move", rect, (150, 120), (800, 600), bounds) == (180, 140, 220, 160)
    assert drag_rect("wn", rect, (80, 40), (900, 800), bounds) == (298, 198, 2, 2)
    assert drag_rect("draw", None, (400, 300), (401, 301), bounds) == (398, 298, 2, 2)


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_native_import_crop_and_reopen(tmp_path: Path):
    root = tmp_path / "drawings"
    root.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x998877ff)
    for prefix in ("A", "B"):
        for n in range(1, 4):
            image.savev(str(root / f"{prefix}{n:03d}.png"), "png", [], [])
    app = Adw.Application(application_id="org.example.TimelapseTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = MainWindow(app)
    try:
        assert window._drop_folder(None, Gio.File.new_for_path(str(root)), 0, 0)
        wait_io(window)
        window._inspect_sample(0)  # Leave A out of the import; B becomes the active clip.
        assert window._included_indices() == [0, 1]  # Not committed before Review sequences.
        confirm_import(window)
        assert window._included_indices() == [1]
        assert window._checked_catalog.get_n_items() == 1
        assert window._checked_catalog.get_item(0).ref == window.active_ref
        assert window.active_ref == SequenceRef.of(window.sequences[1])
        assert window._catalog.get_item(1).ref == SequenceRef.of(window.sequences[1])
        window._preset_crop(1, 1)
        assert window._crop_rect() == (60, 0, 200, 200)
        window._pick_clip(0)
        assert not window.crop_enabled.get_active()
        window._pick_clip(1)
        wait_preview(window)
        assert window._crop_rect() == (60, 0, 200, 200)
        project_path = tmp_path / "drawings.tlmaker"
        file = Gio.File.new_for_path(str(project_path))
        window._project_saved(SimpleNamespace(save_finish=lambda _: file), None)
        wait_io(window)
        saved = load_project(project_path)
        assert saved.selected_sequences == (SequenceRef.of(window.sequences[1]),)
        assert saved.crops == ((saved.active_sequence, Crop(True, 60, 0, 200, 200, (1, 1))),)
        window._new_project()
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None)
        wait_preview(window)
        assert window._project_from_ui() == saved
        assert window._crop_rect() == (60, 0, 200, 200)
        assert window.tabs["Framing"].get_active()
        assert window.preview_pixbuf.get_width() == 320
        window.export_selection.unselect_item(1)
        window._save_project_file()
        wait_io(window)
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None)
        wait_preview(window, success=False)  # Nothing is included, so there is nothing to frame.
        assert window.export_selection.get_selection().is_empty()
        window._inspect_sample(1); confirm_import(window)
        assert window._crop_rect() == (60, 0, 200, 200)
        window._free_crop()
        window.crop_width.set_text("400")
        window._save_project_file()
        wait_io(window)
        assert load_project(project_path).settings_for(saved.active_sequence).crop_width == 200
        window._new_project()
        alert = window.get_visible_dialog()
        assert alert.get_heading() == "Save your changes?"
        alert.emit("response", "cancel")
        assert window.project_path == project_path
    finally:
        window._cancel_still_preview()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_managed_preview_keeps_original_crop_coordinates(tmp_path):
    np = pytest.importorskip('numpy')
    from test_native import _matrix_icc, _profiled_png
    source = tmp_path / 'source'; source.mkdir()
    _profiled_png(source / 'A001.png', np.full((1000, 1600, 3), 10000, dtype='uint16'), _matrix_icc())
    app = Adw.Application(application_id='org.example.TimelapseColorTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = MainWindow(app)
    window.present()
    try:
        assert window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        window.tabs['Framing'].set_active(True)
        wait_preview(window)
        assert window._preview_size == (1600, 1000)
        assert (window.preview_pixbuf.get_width(), window.preview_pixbuf.get_height()) == (1280, 800)
        expected = round((1.055 * (10000/65535) ** (1/2.4) - .055) * 255)
        assert abs(window.preview_pixbuf.get_pixels()[0] - expected) <= 1
        window._preset_crop(1, 1)
        assert window._crop_rect() == (300, 0, 1000, 1000)
        assert window._project_from_ui().settings_for(window.active_ref).crop_width == 1000
        _profiled_png(source / 'A001.png', np.full((32, 32, 3), 10000, dtype='uint16'), b'bad ICC')
        window._request_still_preview(source / 'A001.png')
        wait_preview(window, success=False)
        assert 'invalid embedded ICC profile' in window.preview_label.get_label()
        assert window._project_from_ui().settings_for(window.active_ref).crop_width == 1000
    finally:
        window._cancel_still_preview()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_managed_thumbnails_are_lazy_and_shared_with_filmstrip(tmp_path, monkeypatch):
    import threading
    from collections import Counter
    np = pytest.importorskip('numpy')
    from test_native import _matrix_icc, _profiled_png

    source = tmp_path / 'source'; source.mkdir()
    for index in range(1, 5):
        _profiled_png(source / f'A{index:03}.png', np.full((160, 256, 3), 10000, dtype='uint16'), _matrix_icc())
    bad = source / 'B001.png'
    _profiled_png(bad, np.full((20, 20, 3), 10000, dtype='uint16'), b'bad ICC')
    calls = []
    load = MainWindow._load_still
    def observed_load(window, path, runner, max_size, *args, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        calls.append((path, max_size))
        return load(window, path, runner, max_size, *args, **kwargs)
    monkeypatch.setattr(MainWindow, '_load_still', observed_load)
    app = Adw.Application(application_id='org.example.TimelapseThumbnailTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = MainWindow(app)
    def settle(paths):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            if paths <= window._thumbnail_cache.keys() and window._still_runner is None:
                return
            time.sleep(.01)
        pytest.fail(f'Thumbnails did not settle: {list(window._thumbnail_cache)}')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_io(window)
        # Building the cards does not read their photos. Only drawing requests thumbnails.
        assert not any(size == 220 for _, size in calls)
        window.present()
        samples = {source / 'A003.png', bad}
        settle(samples)
        pixbuf, error = window._thumbnail_cache[source / 'A003.png']
        assert error is None and (pixbuf.get_width(), pixbuf.get_height()) == (220, 138)
        expected = round((1.055 * (10000/65535) ** (1/2.4) - .055) * 255)
        assert abs(pixbuf.get_pixels()[0] - expected) <= 1
        assert window._thumbnail_cache[bad][0] is None
        assert 'invalid embedded ICC profile' in window._thumbnail_cache[bad][1]
        window._confirm_import()  # Sequences shows the active clip's filmstrip from the same cache.
        assert window.filmstrip.get_visible()
        settle(set(source.glob('*.png')))
        counts = Counter(path for path, size in calls if size == 220)
        assert counts == Counter({path: 1 for path in source.glob('*.png')})
        assert not list((window._preview_cache_root() / 'stills').glob('still-*'))
        assert window._preview_size == (256, 160)
    finally:
        window._stop_image_previews()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_thumbnail_grid_loads_after_scrolling(tmp_path):
    source = tmp_path / 'many'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 20)
    image.fill(0x998877ff)
    for index in range(40):
        image.savev(str(source / f'S{index:03}_001.png'), 'png', [], [])
    app = Adw.Application(application_id='org.example.TimelapseScrollTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = MainWindow(app)
    def settle(path, scroll=None):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if scroll is not None:
                # Responsive card heights settle as newly revealed rows are allocated.
                scroll.set_value(scroll.get_upper() - scroll.get_page_size())
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            if path in window._thumbnail_cache and not window._still_runner:
                return
            time.sleep(.01)
        pytest.fail(f'Thumbnail not loaded: {path}')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        window.present()
        settle(source / 'S000_001.png')
        last = source / 'S039_001.png'
        assert last not in window._thumbnail_cache
        adjustment = window.import_state.get_child_by_name('samples').get_vadjustment()
        assert adjustment.get_upper() > adjustment.get_page_size()
        settle(last, scroll=adjustment)
        assert window._thumbnail_cache[last][0] is not None
    finally:
        window._stop_image_previews()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_scan_coalesces_cancels_and_keeps_the_document_on_failure(tmp_path, monkeypatch):
    from dataclasses import replace
    import threading
    from timelapse_maker import app as module
    folders = [tmp_path / name for name in ('old', 'blocked', 'superseded', 'latest')]
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 20)
    image.fill(0x998877ff)
    for folder in folders:
        folder.mkdir()
        image.savev(str(folder / 'A001.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.TimelapseScanTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application)
    monkeypatch.setattr(window, '_confirm_source_change',
                        lambda request: window._request_scan(replace(request, replace_existing=True)))
    release, started = threading.Event(), threading.Event()
    scanned = []
    from timelapse_maker import operations
    original_scan = operations.scan_tree
    def delayed_scan(root, cancelled=None):
        assert threading.current_thread() is not threading.main_thread()
        scanned.append(root)
        if root == str(folders[1]):
            started.set()
            assert release.wait(5)
        return original_scan(root, cancelled)
    def request(folder):
        assert window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
    try:
        request(folders[0]); wait_preview(window)
        previous = window.history.current
        monkeypatch.setattr(operations, 'scan_tree', delayed_scan)
        request(folders[1]); assert started.wait(5)
        for _ in range(20): request(folders[2])
        request(folders[3])
        responsive = []
        GLib.idle_add(lambda: responsive.append(True) and False)
        while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
        assert responsive and scanned == [str(folders[1])]
        assert window.history.current == previous and window._scan_busy
        assert not window.lookup_action('save-project').get_enabled()
        release.set(); wait_io(window)
        assert scanned == [str(folders[1]), str(folders[3])]
        assert window._scanned_root == str(folders[3])
        current = window.history.current
        release.clear(); started.clear()
        request(folders[1]); assert started.wait(5)
        window._cancel_scan(); release.set(); wait_io(window)
        assert window.history.current == current
        request(tmp_path / 'missing'); wait_io(window)
        assert window.history.current == current and window._scanned_root == str(folders[3])
        with monkeypatch.context() as isolated:
            def unavailable(**_): raise RuntimeError('cannot start scan thread')
            isolated.setattr(module.threading, 'Thread', unavailable)
            request(folders[0]); wait_io(window)
        assert not window._scan_busy and window.history.current == current
        release.clear(); started.clear()
        request(folders[1]); assert started.wait(5)
        window._reset_project(); release.set(); wait_io(window)
        assert not window.sequences and window.history.current.input_folder == ''
    finally:
        release.set()
        window._stop_background_work()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_background_metadata_save_and_manual_relink_preserve_crops(tmp_path, monkeypatch):
    import threading
    from timelapse_maker import app as module
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x998877ff)
    image.savev(str(source / 'A001.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.TimelapseRelinkTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application)
    header_reads, stats = [], []
    get_info, stat = GdkPixbuf.Pixbuf.get_file_info, Path.stat
    def info(path):
        if str(path).startswith(str(tmp_path)):
            header_reads.append((path, threading.current_thread() is threading.main_thread()))
        return get_info(path)
    def checked_stat(path, *args, **kwargs):
        if str(path).startswith(str(tmp_path)):
            stats.append((path, threading.current_thread() is threading.main_thread()))
        return stat(path, *args, **kwargs)
    def missing(paths): window._missing_paths = paths
    monkeypatch.setattr(GdkPixbuf.Pixbuf, 'get_file_info', info)
    monkeypatch.setattr(Path, 'stat', checked_stat)
    monkeypatch.setattr(window, '_show_missing_paths', missing)
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window)
        window.tabs['Sequences'].set_active(True)
        assert window._preview_file_bytes is not None
        window.tabs['Timing'].set_active(True)
        window.tabs['Framing'].set_active(True)
        wait_preview(window)
        window._preset_crop(1, 1)
        path = tmp_path / 'saved.tlmaker'
        window._write_project(path); wait_io(window)
        saved = load_project(path)
        assert header_reads and stats
        moved = tmp_path / 'moved'
        source.rename(moved)
        file = Gio.File.new_for_path(str(path))
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None); wait_io(window)
        assert window.history.current == saved and window._missing_paths == [str(source)]
        assert not window.sequences
        folder = Gio.File.new_for_path(str(moved))
        window._replacement_folder_chosen(SimpleNamespace(select_folder_finish=lambda _: folder), None)
        wait_io(window)
        assert window._relink_dialog.choices
        window._relink_dialog.emit('response', 'apply'); window._relink_dialog.close()
        wait_preview(window)
        assert window._crop_rect() == (60, 0, 200, 200)
        assert window.active_ref.directory == str(moved) and not window._missing_paths
        recovered = window.history.current
        window._undo_project(); wait_preview(window, success=False)
        assert window.history.current == saved and window.history.can_redo
        window._redo_project(); wait_preview(window)
        assert window.history.current == recovered and window._crop_rect() == (60, 0, 200, 200)
        window._save_project_file(); wait_io(window)
        reopened = load_project(path)
        assert reopened.active_sequence.directory == str(moved)
        assert reopened.settings_for(reopened.active_sequence).crop_width == 200
        assert all(not on_main for _, on_main in header_reads + stats), [p for p, on_main in header_reads + stats if on_main]
    finally:
        window._stop_background_work()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_large_catalog_recycles_cards_and_preserves_inclusion(tmp_path, monkeypatch):
    import gc
    import json
    import os
    import weakref
    from timelapse_maker.app import Gtk

    source = tmp_path / 'catalog'; source.mkdir()
    photo = source / 'S00000_001.png'
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 20)
    image.fill(0x557799ff)
    image.savev(str(photo), 'png', [], [])
    count = 10_000
    for index in range(1, count):
        (source / f'S{index:05}_001.png').hardlink_to(photo)
    application = Adw.Application(application_id='org.example.TimelapseVirtualTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    live = weakref.WeakSet()
    original_setup, original_done = MainWindow._setup_card, MainWindow._scan_done
    commits = []
    def setup(window, factory, item, sequence_card):
        original_setup(window, factory, item, sequence_card)
        live.add(item.picture)
    def done(window, *args):
        started = time.monotonic()
        result = original_done(window, *args)
        commits.append(time.monotonic() - started)
        return result
    monkeypatch.setattr(MainWindow, '_setup_card', setup)
    monkeypatch.setattr(MainWindow, '_scan_done', done)
    window = MainWindow(application)
    peaks = []
    def settle():
        deadline = time.monotonic() + .12
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.005)
        gc.collect()
        peaks.append(len(live))
        assert len(window._bound_cards) < 400
        assert len(live) < 500  # GTK keeps a bounded prefetch pool, not one card per catalog item.
    try:
        window.present()
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_io(window); settle()
        assert len(window.sequences) == count
        assert len(window._included_indices()) == count
        initial = len(live)
        for position in (count - 1, count // 2, 0, count - 1):
            window.samples.scroll_to(position, Gtk.ListScrollFlags.NONE, None)
            settle()
        item = next(item for item in window._bound_cards if item.check is not None and item.get_position() == count - 1)
        assert item.title_label.get_label() == f'S{count - 1:05}_001.png'
        assert abs(item.picture.get_height() - item.picture.thumbnail_height) <= 1
        item.check.set_active(False)
        assert not window.import_selection.is_selected(count - 1)
        assert window.export_selection.is_selected(count - 1)  # Inclusion is committed by Review sequences.
        window._confirm_import(); settle()
        assert not window.export_selection.is_selected(count - 1)
        assert len(window.history.current.selected_sequences) == count - 1
        assert window._checked_catalog.get_n_items() == count - 1
        assert window.order_model.get_n_items() == count - 1  # the review lists only the chosen sequences
        window.sequence_list.scroll_to(count - 2, Gtk.ListScrollFlags.NONE, None); settle()
        window.order_selection.set_selected(count - 2)
        assert window.sequence_selection.get_selected() == count - 2
        assert window.active_ref == SequenceRef.of(window.sequences[count - 2])
        window.tabs['Import'].set_active(True)
        window.samples.scroll_to(0, Gtk.ListScrollFlags.NONE, None); settle()
        window.samples.scroll_to(count - 1, Gtk.ListScrollFlags.NONE, None); settle()
        item = next(item for item in window._bound_cards if item.check is not None and item.get_position() == count - 1)
        assert not item.check.get_active()
        item.check.set_active(True)
        assert window.import_selection.is_selected(count - 1)
        window._confirm_import(); settle()
        assert window.export_selection.is_selected(count - 1)
        window._open_in_framing(); settle()
        assert window.workspace.get_visible_child_name() == 'Framing'
        window.clip_picker.popup(); settle()
        window.clip_choices.scroll_to(count - 1, Gtk.ListScrollFlags.NONE, None); settle()
        labels = []
        def collect(widget):
            if isinstance(widget, Gtk.Label): labels.append(widget)
            child = widget.get_first_child()
            while child:
                collect(child)
                child = child.get_next_sibling()
        collect(window.clip_choices)
        assert len(labels) < 250
        assert any(f'S{count - 1:05}_001.png' in label.get_label() for label in labels)
        window.clip_choices.emit('activate', count - 1)
        assert window.active_ref == SequenceRef.of(window.sequences[-1])
        assert len(window._thumbnail_cache) <= 128
        # New project drops all catalog bindings and selection without waiting on stale thumbnails.
        metrics = {'sequences': count, 'initial_live_card_images': initial, 'peak_live_card_images': max(peaks),
                   'clip_picker_live_labels': len(labels), 'scan_ui_commit_seconds': max(commits),
                   'thumbnail_cache_entries': len(window._thumbnail_cache)}
        if os.environ.get('PTM_CATALOG_METRICS'):
            Path(os.environ['PTM_CATALOG_METRICS']).write_text(json.dumps(metrics, indent=2) + '\n')
        window._reset_project(); settle()
        assert not window._bound_cards and window._catalog.get_n_items() == 0
        assert window.export_selection.get_selection().is_empty()
    finally:
        window._stop_background_work()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_native_timing_playback_seek_edit_and_reopen(tmp_path, monkeypatch):
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 48)
    for i, color in enumerate((0xff0000ff, 0x00ff00ff, 0x0000ffff, 0xffffffff)):
        image.fill(color); image.savev(str(source / f'A{i:03}.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.NativeTimingTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    monkeypatch.setattr(window, '_scrub_cache_for', lambda path: None)  # the playback cache path (Deflicker exposure)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    def until(predicate):
        deadline = time.monotonic() + 10
        while not predicate() and time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.002)
        assert predicate(), window.preview_label.get_text()
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window); confirm_import(window)
        window.tabs['Timing'].set_active(True)
        window.retime_tool.set_active(True)
        window.retime_enabled.set_active(True); window.retime_speed.set_value(.5)
        wait_preview(window)
        assert window._preview_count() == 8
        assert window.preview_slider.get_adjustment().get_upper() == 7
        window.preview_slider.set_value(7); wait_preview(window)
        assert window._preview_path == source / 'A003.png'
        assert 'Output frame 8 of 8' in window.preview_label.get_text()
        seen = []
        present = window._present_playback_frame
        def track():
            present()
            seen.append((window._preview_index, window._preview_path))
        monkeypatch.setattr(window, '_present_playback_frame', track)
        window.play_button.set_active(True)
        until(lambda: len(seen) >= 10)
        cache = window._playback_cache
        assert all(path == source / f'A{index // 2:03}.png' for index, path in seen)
        assert [index for index, _ in seen[:8]] == list(range(8))
        window.retime_speed.set_value(2)
        assert not window._playing and window._play_ready is None
        wait_preview(window)
        assert window._preview_count() == 2 and window._playback_cache is cache
        assert cache.timing is window._preview_timing and cache.timing.speed == 2
        window._undo_project(); wait_preview(window)
        assert window._preview_count() == 8
        assert cache.timing is window._preview_timing and cache.timing.speed == .5
        window._redo_project(); wait_preview(window)
        assert window._preview_count() == 2
        assert cache.timing is window._preview_timing and cache.timing.speed == 2
        path = tmp_path / 'timing.tlmaker'
        window._write_project(path); wait_io(window)
        window._reset_project()
        window._project_opened(SimpleNamespace(open_finish=lambda _: Gio.File.new_for_path(str(path))), None)
        wait_preview(window)
        window.tabs['Timing'].set_active(True)
        assert window._preview_count() == 2
        assert window._source_preview_index(1) == 2
        window.tabs['Framing'].set_active(True); wait_preview(window)
        assert window._preview_count() == 2 and window._source_preview_index(1) == 2
        window.tabs['Sequences'].set_active(True); wait_preview(window)
        assert window._preview_count() == 4 and window._source_preview_index(3) == 3
        window._reset_project(); until(lambda: cache.fd is None)
        assert not list((tmp_path / 'cache/playback').glob('session-*'))
    finally:
        window._stop_background_work(); window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_trim_endpoints_per_clip_persistence_and_relink(tmp_path, monkeypatch):
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 48)
    for prefix in ('A', 'B'):
        for i, color in enumerate((0xff0000ff, 0x00ff00ff, 0x0000ffff, 0xffffffff)):
            image.fill(color); image.savev(str(source / f'{prefix}{i:03}.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.TrimTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    monkeypatch.setattr(window, '_scrub_cache_for', lambda path: None)  # the playback cache path (Deflicker exposure)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    def wait_trim():
        wait_preview(window)
        deadline = time.monotonic() + 10
        while (window.trim_editor._runner or window.trim_editor._pending) and time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.002)
        assert not window.trim_editor._runner and not window.trim_editor._pending
        assert all(p.get_paintable() for p in window.trim_editor.pictures)
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window); confirm_import(window)
        window.tabs['Timing'].set_active(True); wait_trim()
        trim = window.trim_editor
        assert trim.get_visible() and not window.viewer.get_visible()
        trim.first.set_value(2); trim.last.set_value(3); trim.hold_enabled.set_active(True); trim.hold.set_value(.125); wait_trim()
        assert trim._paths == (source / 'A001.png', source / 'A002.png')
        assert window._preview_timing.output_frames == 5
        assert '3 held frames' in trim.detail.get_text()
        window.retime_tool.set_active(True); window.play_button.set_active(True)
        deadline = time.monotonic() + 10
        while window._playback_cache is None and time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.002)
        cache = window._playback_cache
        assert cache is not None and cache.sequence.first_number == 1 and cache.sequence.frame_count == 2
        window.play_button.set_active(False); window.trim_tool.set_active(True); wait_trim()
        a = window.active_ref
        window._pick_clip(1); wait_trim()
        assert window._settings().trim_start == 0 and window._settings().hold_seconds == 0
        trim.first.set_value(4); wait_trim()
        b = window.active_ref
        assert window._preview_timing.trimmed_count == 1
        window._pick_clip(0); wait_trim()
        assert window._settings().trim_start == 1 and window._settings().trim_end == 2
        width = trim.timeline.get_width()
        trim._begin(None, width / 4 + 3, 30)
        trim._end(None, -width / 4, 0); wait_trim()
        assert window._settings().trim_start == 0
        window._undo_project(); wait_trim()
        assert window._settings().trim_start == 1
        trim._zoom(2); assert trim.zoom == 2
        trim._zoom(0); assert trim.zoom == 1
        path = tmp_path / 'trim.tlmaker'
        window._write_project(path); wait_io(window)
        saved = load_project(path)
        assert saved.settings_for(a).hold_seconds == pytest.approx(.125)
        assert saved.settings_for(b).trim_start == 3
        # Removing a clip from export does not discard its timing edits.
        window.export_selection.unselect_item(0)
        assert window.history.current.settings_for(a).trim_start == 1
        moved = tmp_path / 'moved'; source.rename(moved)
        monkeypatch.setattr(window, '_show_missing_paths', lambda paths: setattr(window, '_missing_paths', paths))
        window._project_opened(SimpleNamespace(open_finish=lambda _: Gio.File.new_for_path(str(path))), None); wait_io(window)
        assert window._missing_paths == [str(source)]
        window._replacement_folder_chosen(SimpleNamespace(select_folder_finish=lambda _: Gio.File.new_for_path(str(moved))), None)
        wait_io(window)
        assert window._relink_dialog.choices
        window._relink_dialog.emit('response', 'apply'); window._relink_dialog.close()
        wait_io(window)
        wait_preview(window); window.tabs['Timing'].set_active(True); wait_trim()
        assert window._settings().trim_start == 1 and window._settings().trim_end == 2
        assert trim._paths == (moved / 'A001.png', moved / 'A002.png')
        window._save_project_file(); wait_io(window)
        assert load_project(path).settings_for(window.active_ref).hold_seconds == pytest.approx(.125)
        # Cancelling rapidly superseded endpoint jobs must not resurrect them after reset.
        trim.first.set_value(1); trim.last.set_value(4); trim.first.set_value(3)
        window._reset_project()
        deadline = time.monotonic() + 10
        while trim._runner and time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.002)
        assert trim._pending is None and trim._paths is None
        assert all(p.get_paintable() is None for p in trim.pictures)
    finally:
        window._stop_background_work(); window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_retime_nodes_handles_history_and_project(tmp_path, monkeypatch):
    import math
    from timelapse_maker.retime import handle
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 48)
    image.fill(0x998877ff)
    for prefix in ('A', 'B'):
        for i in range(12): image.savev(str(source/f'{prefix}{i:03}.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.RetimeNodesTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path/'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window); confirm_import(window)
        window.tabs['Timing'].set_active(True); window.retime_tool.set_active(True); wait_preview(window)
        editor = window.retime_editor
        from test_relink_ui import settle
        settle()
        assert window.viewer.get_parent() is window.stage and window.viewer.get_mapped()
        assert window.preview_area.get_parent() is window.source_column
        assert editor.graph.get_mapped() and editor.graph.get_width() > 60
        editor._example(); wait_preview(window)
        assert len(editor.nodes) == 4 and editor.selected == 1
        editor.modes['linked'].set_active(True)
        point = editor._xy(*handle(editor.nodes, 1, 'out'))
        assert editor._hit(point[0]+9, point[1])[:2] == (1, 'out')
        before = editor.nodes
        editor._begin(None, *point); editor._move(None, 12, -15)
        assert window._settings().retime_nodes == before  # draft drag does not rebuild timing
        editor._end(None, 12, -15); wait_preview(window)
        after = editor.nodes
        assert after != before and after[1].in_slope == after[1].out_slope
        window._undo_project(); wait_preview(window)
        assert editor.nodes == before
        window._redo_project(); wait_preview(window)
        assert editor.nodes == after
        editor.modes['split'].set_active(True)
        before_in = editor.nodes[1].in_slope
        editor.handle_fields['out'][1].set_value(.75)
        assert editor.nodes[1].in_slope == before_in
        editor.frame.set_value(6); editor.speed.set_value(.6)
        assert editor.nodes[1].position == pytest.approx(5/11)
        assert editor.nodes[1].speed == pytest.approx(.6)
        editor._add(); assert len(editor.nodes) == 5
        editor._remove(); assert len(editor.nodes) == 4
        nodes = editor.nodes; a = window.active_ref
        window.retime_enabled.set_active(False)
        assert window._settings().retime_nodes == nodes
        assert window._preview_timing.output_frames == 12
        window.retime_enabled.set_active(True)
        window._pick_clip(1); wait_preview(window)
        assert not window._settings().retime_nodes
        window._pick_clip(0); wait_preview(window)
        assert editor.nodes == nodes
        path = tmp_path/'nodes.tlmaker'; window._write_project(path); wait_io(window)
        assert load_project(path).settings_for(a).retime_nodes == nodes
        moved = tmp_path/'moved'; source.rename(moved)
        monkeypatch.setattr(window, '_show_missing_paths', lambda paths: setattr(window, '_missing_paths', paths))
        window._project_opened(SimpleNamespace(open_finish=lambda _: Gio.File.new_for_path(str(path))), None); wait_io(window)
        window._replacement_folder_chosen(SimpleNamespace(select_folder_finish=lambda _: Gio.File.new_for_path(str(moved))), None)
        wait_io(window)
        assert window._relink_dialog.choices
        window._relink_dialog.emit('response', 'apply'); window._relink_dialog.close()
        wait_io(window)
        wait_preview(window)
        assert window._settings().retime_nodes == nodes
        window.tabs['Timing'].set_active(True); window.retime_tool.set_active(True); wait_preview(window)
        editor._legacy('ease_in'); wait_preview(window)
        assert window._settings().retime_nodes == editor.nodes and editor.add.get_sensitive()
        assert editor._preset_active('ease_in') and not editor._legacy_active()
        editor._example(); assert len(editor.nodes) == 4
    finally:
        window._stop_background_work(); window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
def test_deflicker_reference_graph_preview_playback_and_project(tmp_path, monkeypatch):
    from dataclasses import replace
    from timelapse_maker.framing import fit_image
    from timelapse_maker.runner import FFmpegRunner
    import threading
    source=tmp_path/'photos';source.mkdir()
    image=GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB,False,8,64,48)
    for prefix in ('A','B'):
        for i in range(9):
            v=80+(i%2)*35;image.fill((v<<24)|(v<<16)|(v<<8)|255)
            image.savev(str(source/f'{prefix}{i:03}.png'),'png',[],[])
    application=Adw.Application(application_id='org.example.DeflickerTest',flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window=MainWindow(application);window.present()
    monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    def until(predicate):
        deadline=time.monotonic()+15
        while not predicate() and time.monotonic()<deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.002)
        assert predicate(),window.deflicker_editor.status.get_text()
    editor=window.deflicker_editor
    def ready():
        until(lambda:editor.ready and not window._still_runner and not window._still_pending)
        assert window.preview_pixbuf is not None
    try:
        window._drop_folder(None,Gio.File.new_for_path(str(source)),0,0);wait_preview(window); confirm_import(window)
        window.tabs['Timing'].set_active(True);window.deflicker_tool.set_active(True);wait_preview(window)
        assert window.viewer.get_parent() is window.stage and window.viewer.get_mapped()
        assert window.filmstrip.get_parent() is window.viewer and not window.filmstrip.get_visible()
        # Every tool turns on with the same left-most "Apply <tool>" check button.
        for toggle,label in ((editor.enabled,'Apply deflicker'),(window.retime_enabled,'Apply retime'),
                             (window.pan_zoom_editor.enabled,'Apply camera move'),(window.warp_editor.enabled,'Apply warp'),
                             (window.straighten_editor.enabled,'Apply straighten')):
            assert isinstance(toggle,Gtk.CheckButton) and toggle.get_label()==label and toggle.has_css_class('tool-enable')
            assert toggle.get_parent().get_first_child() is toggle
        editor.enabled.set_active(True);ready()
        assert len(editor.graph_points)==9
        editor._graph_clicked(None,1,editor.graph.get_width()-16,0);ready()
        assert window._preview_index==8
        window.preview_slider.set_value(0);ready()
        editor.window.set_value(24);assert editor.window.get_value_as_int()==25
        samples=editor.session.analysis.samples
        source_pixel=window.preview_pixbuf.get_pixels()[0]
        editor.compare.set_active(True);ready()
        assert window.preview_pixbuf.get_pixels()[0]>source_pixel
        until(lambda: window.proof.status == 'Correction preview · Exposure')
        editor.strength.set_value(35);editor.window.set_value(5);ready()
        assert editor.session.analysis.samples==samples
        assert editor.session.curve_key[:3]==(.35,5,())
        editor._schedule(force=True);window._update_preview();ready()
        assert editor.session.analysis.samples!=samples
        samples=editor.session.analysis.samples
        editor.compare.set_active(False);ready()
        until(lambda: window.proof.status == 'Source · Tool input')
        ox,oy,scale=fit_image(window.preview_area.get_width(),window.preview_area.get_height(),64,48)
        editor._begin(None,ox+10*scale,oy+8*scale);editor._move(None,20*scale,16*scale)
        assert window._settings().deflicker_region is None
        editor._end(None,20*scale,16*scale);ready()
        assert window._settings().deflicker_region==(10,8,20,16)
        assert editor.session.analysis.samples!=samples and not samples.exists()
        region=window._settings().deflicker_region
        window._undo_project();ready();assert window._settings().deflicker_region is None
        window._redo_project();ready();assert window._settings().deflicker_region==region
        editor.fields[0].set_value(11);ready();assert window._settings().deflicker_region[0]==11
        editor._change(deflicker_region=None);ready()
        # Many edits while a job is active only expose the final result.
        for value in (60,20,90,45):editor.strength.set_value(value)
        ready();assert editor.session.curve_key[:3]==(.45,5,())
        editor.compare.set_active(True);ready()
        window.play_button.set_active(True);until(lambda:window._playback_cache is not None)
        cache=window._playback_cache
        assert cache.exposure is editor.session
        until(lambda:window._preview_index>1)
        window.play_button.set_active(False);ready()
        samples=editor.session.analysis.samples
        window.retime_tool.set_active(True);window.retime_enabled.set_active(True);window.retime_speed.set_value(2);ready()
        assert editor.session.analysis.samples==samples and window._playback_cache is cache
        window.deflicker_tool.set_active(True);editor.strength.set_value(80);ready()
        assert window._playback_cache is None
        a=window.active_ref;settings=window._settings()
        window._pick_clip(1);wait_preview(window);assert not window._settings().deflicker_enabled
        window._pick_clip(0);ready();assert window._settings().deflicker_strength==.8
        path=tmp_path/'deflicker.tlmaker';window._write_project(path);wait_io(window)
        assert load_project(path).settings_for(a)==settings
        window.export_selection.unselect_item(0)
        assert window.history.current.settings_for(a).deflicker_enabled
        assert window.history.current.settings_for(a) == settings
        assert window.preview_pixbuf is None and not window._playing
        window.export_selection.select_item(0, False); ready()
        assert window.history.current.settings_for(a) == settings
        # Export uses the saved settings, independently of the comparison checkbox.
        editor.compare.set_active(False);ready()
        messages=[];window.runner=FFmpegRunner()
        monkeypatch.setattr(window,'_render_finished',lambda message,result=None:messages.append(message))
        project=load_project(path)
        project=replace(project,settings=replace(project.settings,codec_id='ffv1_mkv'),selected_sequences=(a,))
        thread=threading.Thread(target=window._render_worker,args=([window.sequences[0]],tmp_path/'export',project))
        thread.start();until(lambda:bool(messages));thread.join(2)
        assert messages==['Render queue finished.']
        outputs=list((tmp_path/'export').glob('*.mkv'));assert len(outputs)==1
        from test_native import pixels
        assert pixels(outputs[0],64,48)[0].mean()>80*257  # Saved correction applies even with source comparison showing.
        assert not list((tmp_path/'cache/export-analysis').glob('deflicker-*'))
        moved=tmp_path/'moved';source.rename(moved)
        monkeypatch.setattr(window,'_show_missing_paths',lambda paths:setattr(window,'_missing_paths',paths))
        window._project_opened(SimpleNamespace(open_finish=lambda _:Gio.File.new_for_path(str(path))),None);wait_io(window)
        window._replacement_folder_chosen(SimpleNamespace(select_folder_finish=lambda _:Gio.File.new_for_path(str(moved))),None)
        wait_io(window)
        assert window._relink_dialog.choices
        window._relink_dialog.emit('response', 'apply'); window._relink_dialog.close()
        wait_io(window)
        wait_preview(window);window.tabs['Timing'].set_active(True);window.deflicker_tool.set_active(True);ready()
        assert window._settings()==settings
        editor.strength.set_value(15);window._reset_project()
        until(lambda:editor._runner is None)
        window._image_executor.submit(lambda:None).result(10)
        assert not editor.graph_points and editor.session.analysis is None
        assert not list((tmp_path/'cache/deflicker').glob('deflicker-*'))
    finally:
        window._stop_background_work();window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_export_preset_controls_and_project_reopen(tmp_path, monkeypatch):
    from dataclasses import replace
    from timelapse_maker import presets
    from timelapse_maker.app import Gtk
    from timelapse_maker.project import Project, Timing, save_project
    preset_root = tmp_path / 'presets'; preset_root.mkdir()
    monkeypatch.setattr(presets, 'preset_dir', lambda: preset_root)
    source = tmp_path / 'photos'; source.mkdir()
    destination = tmp_path / 'videos'; destination.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x998877ff)
    for prefix in ('A', 'B'):
        for index in range(3):
            image.savev(str(source / f'{prefix}{index:03}.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.ExportPresets', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window); confirm_import(window, framing=False)
        a, b = [SequenceRef.of(seq) for seq in window.sequences]
        project = Project(str(source), str(destination), replace(window.history.current.settings, output_basename='Moon'),
                          (a, b), ((a, Crop(True, 10, 10, 200, 100)),), a,
                          ((a, Timing(trim_start=1, trim_end=2)), (b, Timing(retime_enabled=True, retime_speed=2))))
        window.history.commit(project); window._apply_project(project)
        wait_preview(window)
        window.tabs['Export'].set_active(True)
        window._load_preset('ProRes master')
        assert window.codec_combo.get_active_id() == 'prores_mov'
        assert window.export_preset_label.get_label() == 'ProRes master'
        assert not window.remove_preset_button.get_visible()
        window.crf.set_value(18)
        assert window.export_preset_label.get_label() == 'ProRes master (modified)'
        window._edit_export_preset(); window.preset_entry.set_text('My master')
        window.save_preset_button.emit('clicked')
        saved_path = preset_root / 'My master.json'
        assert saved_path.is_file() and not window.preset_editor.get_visible()
        assert window.remove_preset_button.get_visible()
        window.crf.set_value(19)
        window._edit_export_preset()
        assert window.save_preset_button.get_label() == 'Update preset'
        window.save_preset_button.emit('clicked')
        assert presets.load_export_preset(saved_path.stem, saved_path.parent).crf == 19
        window._load_preset('MP4 for sharing')
        assert window.codec_combo.get_active_id() == 'h264_mp4'
        assert window.scale_combo.get_active_id() == '1080p'
        window._refresh_export_presets()
        rows = window.export_preset_popover.get_child().get_child()
        if isinstance(rows, Gtk.Viewport): rows = rows.get_child()
        child = rows.get_first_child()
        while not isinstance(child, Gtk.Button) or child.get_label() != 'My master':
            child = child.get_next_sibling()
            assert child is not None
        child.emit('clicked')
        expected = replace(project, settings=replace(project.settings, codec_id='prores_mov', crf=19))
        assert window._project_from_ui() == expected
        original = saved_path.read_text()
        window.remove_preset_button.emit('clicked')
        assert not saved_path.exists() and window.undo_preset_button.get_visible()
        assert window._project_from_ui() == expected
        window.undo_preset_button.emit('clicked')
        assert saved_path.read_text() == original and not window.undo_preset_button.get_visible()
        # Collisions are visible errors, including undo after another save used the name.
        window._load_preset('My master', saved_path)
        window.remove_preset_button.emit('clicked')
        presets.save_export_preset('My master', presets.EXPORT_BUILTINS['MP4 for sharing'])
        window.undo_preset_button.emit('clicked')
        assert presets.load_export_preset(saved_path.stem, saved_path.parent).codec_id == 'h264_mp4'
        assert window.undo_preset_button.get_visible()
        saved_path.unlink(); window.undo_preset_button.emit('clicked')
        save_project(window._project_from_ui(), tmp_path / 'project.tlmaker')
        window._apply_project(Project())
        window._apply_project(load_project(tmp_path / 'project.tlmaker'))
        wait_preview(window)
        assert window._project_from_ui() == expected
        window._load_preset('My master', saved_path)
        # Capture the real GTK layout, after allocation, for comparison with the approved study.
        until = time.monotonic() + .4
        while time.monotonic() < until:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.005)
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(window).snapshot(snapshot, window.get_width(), window.get_height())
        node = snapshot.to_node()
        assert node is not None
        assert window.planned_files.model.get_n_items() == 2
        assert len(window.planned_files.bound) == 2
        assert all('frames' in item.details.get_label() for item in window.planned_files.bound)
        assert window.get_renderer().render_texture(node, None).save_to_png(str(tmp_path / 'export-presets.png'))
    finally:
        window._stop_background_work(); window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
@pytest.mark.parametrize("combined", [False, True])
def test_delivery_render_success_cancel_failure_and_bounded_logs(tmp_path, monkeypatch, combined):
    from timelapse_maker.app import Gtk
    from timelapse_maker.rendering import planned_outputs
    source = tmp_path/'photos'; source.mkdir()
    destination = tmp_path/'output'; destination.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x678a53ff)
    for prefix in ('A', 'B'):
        for index in range(6): image.savev(str(source/f'{prefix}{index:03}.png'), 'png', [], [])
    application=Adw.Application(application_id=f'org.example.DeliveryLifecycle{int(combined)}',flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window=MainWindow(application);window.present()
    def until(predicate):
        deadline=time.monotonic()+20
        while not predicate() and time.monotonic()<deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.01)
        assert predicate(), window.progress.get_text()
    try:
        window._drop_folder(None,Gio.File.new_for_path(str(source)),0,0);wait_preview(window)
        window.import_selection.select_all();confirm_import(window,framing=False)
        window.output_entry.set_text(str(destination))
        if combined:
            window.sequence_mode.set_active_id('combined')
            refs=window.history.current.selected_sequences
            window._move_sequence(refs[1],-1)
            assert window.history.current.selected_sequences==refs[::-1]
            window._undo_project()
            assert window.history.current.selected_sequences==refs
            window._redo_project()
            project_file=tmp_path/'combined.tlmaker'
            window._write_project(project_file);wait_io(window)
            from timelapse_maker.app import _ScanRequest
            window._request_scan(_ScanRequest('open',path=project_file));wait_preview(window)
            assert window.sequence_mode.get_active_id()=='combined'
            assert window.history.current.selected_sequences==refs[::-1]
            window.tabs['Sequences'].set_active(True)
            assert window.order_model.get_item(0).ref==refs[1]
            stem=lambda ref: window.sequences[window._sequence_indices[ref]].frames[0].stem
            def first_row():
                # The ordered list is shown inline on Sequences: number, picture, labels, move up, move down.
                child=window.sequence_list.get_first_child()
                while child is not None:
                    card=getattr(child.get_first_child(),'card',None)
                    if card is not None and card.get_first_child().get_label()=='1': return card
                    child=child.get_next_sibling()
            def shows_first(ref):
                row=first_row()
                if row is None: return False
                number=row.get_first_child(); text=number.get_next_sibling().get_next_sibling(); up=row.get_last_child().get_prev_sibling()  # move-up sits before move-down, after the columns
                return text.get_first_child().get_label()==stem(ref) and not up.get_sensitive()
            until(lambda: shows_first(refs[1]))
            window._move_sequence(refs[1],1)
            assert window.history.current.selected_sequences == refs
            assert window.order_model.get_item(0).ref == refs[0]
            until(lambda: shows_first(refs[0]))
            assert window.order_model.get_item(0).ref==refs[0]
            window._move_sequence(refs[1],-1)
            assert window.order_model.get_item(0).ref==refs[1]
        window.tabs['Export'].set_active(True)
        window._load_preset('ProRes master')
        until(lambda: len(window.planned_files.cache)==(1 if combined else 2))
        assert window.format_choice.get_active_id()=='mov'
        assert not window.crf.get_sensitive()
        window.format_choice.set_active_id('mp4')
        assert window.codec_combo.get_active_id()=='h264_mp4' and window.crf.get_sensitive()
        window.scale_combo.set_active_id('custom')
        window.custom_width.set_text('640')
        window.custom_width.set_text('640')
        assert not window.render_button.get_sensitive() and window.planned_files.model.get_n_items()==0
        assert window.export_issue.get_visible()
        window.custom_height.set_text('360')
        assert window.render_button.get_sensitive() and window.planned_files.model.get_n_items()==(1 if combined else 2)
        window._load_preset('ProRes master')
        snapshot=window._project_from_ui()
        assert not window.export_cancel.get_sensitive()
        paths=list(planned_outputs(snapshot,window.sequences,destination))
        assert len(paths)==(1 if combined else 2)
        window._render_selected()
        assert not window.delivery_settings.get_sensitive() and not window.play_button.get_sensitive()
        until(lambda: not window._rendering)
        assert window.progress.get_text()=='Render queue finished.'
        assert window.progress.get_fraction()==1 and all(p.stat().st_size>0 for p in paths)
        assert window.delivery_settings.get_sensitive() and not window.export_cancel.get_sensitive()
        assert not window.play_button.get_active() and window.play_button.get_sensitive()
        before=[p.read_bytes() for p in paths]
        window._render_selected(overwrite=True);window._cancel()
        assert not window._rendering and 'cancelled' in window.progress.get_text()
        assert [p.read_bytes() for p in paths]==before
        source.joinpath('A000.png').unlink()
        window._render_selected(overwrite=True);until(lambda:not window._rendering)
        assert 'failed' in window.progress.get_text().lower()
        log=window.log.get_buffer()
        assert window.log_details.get_expanded() and window.log_scroll.get_visible()
        assert window.progress.get_text() in log.get_text(log.get_start_iter(),log.get_end_iter(),False)
        assert [p.read_bytes() for p in paths]==before
        window._append_log('line\n'*3000)
        assert window.log.get_buffer().get_line_count()<=2000
        assert window.delivery_settings.get_sensitive() and window.play_button.get_sensitive()
    finally:
        window._stop_background_work();window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_export_overwrite_confirmation_at_window_sizes(tmp_path):
    from gi.repository import Gtk
    from timelapse_maker.rendering import planned_outputs
    source = tmp_path / "photos"; source.mkdir()
    output = tmp_path / "output"; output.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x6688aaff)
    image.savev(str(source / "A001.png"), "png", [], [])
    application = Adw.Application(application_id="org.example.OverwriteReview", flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    def settle():
        deadline = time.monotonic() + .3
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.01)
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
        window.output_entry.set_text(str(output))
        window.tabs['Export'].set_active(True)
        path, = planned_outputs(window._project_from_ui(), window.sequences, output)
        path.write_bytes(b'completed export')
        for label, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if label == 'maximized': window.maximize()
            settle()
            window._render_selected(); settle()
            dialog = window.get_visible_dialog()
            assert dialog.get_heading() == "Replace existing exports?"
            assert dialog.get_default_response() == 'cancel'
            assert not window._rendering and window._pending_export is None
            for _attempt in range(20):  # a maximize can leave a frame undrawn for a moment: wait for one
                snapshot = Gtk.Snapshot()
                Gtk.WidgetPaintable.new(window).snapshot(snapshot, window.get_width(), window.get_height())
                node = snapshot.to_node()
                if node is not None: break
                settle()
            texture = window.get_renderer().render_texture(node, None)
            assert texture.save_to_png(str(tmp_path / f'overwrite-{label}.png'))
            dialog.emit('response', 'cancel'); dialog.close(); settle()
            assert path.read_bytes() == b'completed export' and not window._rendering
    finally:
        window._stop_background_work(); window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_persisted_clip_identity_survives_live_history_and_reopen(tmp_path, monkeypatch):
    from timelapse_maker.app import _ScanRequest
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 32)
    image.fill(0x507090ff)
    image.savev(str(source / 'A001.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.IdentityHistoryTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    window.present()
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window)
        original = window.history.current
        image.savev(str(source / 'B001.png'), 'png', [], [])
        window._request_scan(_ScanRequest('import', root=str(source), project=window._project_from_ui()))
        wait_preview(window)
        discovered = window.history.current
        assert len(discovered.clips) == 2
        assert discovered.clips[0] == original.clips[0]
        window._undo_project(); wait_preview(window)
        assert window.history.current == original and window.history.can_redo
        assert window._project_from_ui().clips == original.clips
        assert len(window.sequences) == 1
        window._redo_project(); wait_preview(window)
        assert window.history.current == discovered
        assert window._project_from_ui().clips == discovered.clips
        assert len(window.sequences) == 2
        path = tmp_path / 'identity.tlmaker'
        window._write_project(path); wait_io(window)
        saved = load_project(path)
        assert saved.clips == discovered.clips
        window._reset_project()
        window._request_scan(_ScanRequest('open', path=path))
        wait_preview(window)
        assert window.history.current.clips == saved.clips
        assert window._project_from_ui().clips == saved.clips
        assert not window.history.can_undo
    finally:
        window._stop_background_work()
        window.destroy()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason="requires a GTK display")
def test_relink_keeps_review_confirmation(tmp_path, monkeypatch):
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 32)
    image.fill(0x507090ff)
    for prefix in ('A', 'B'): image.savev(str(source / f'{prefix}001.png'), 'png', [], [])
    application = Adw.Application(application_id='org.example.RelinkReviewTest', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application); window.present()
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    monkeypatch.setattr(window, '_show_missing_paths', lambda paths: setattr(window, '_missing_paths', paths))
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window); confirm_import(window)
        path = tmp_path / 'relink.tlmaker'; window._write_project(path); wait_io(window)
        moved = tmp_path / 'moved'; source.rename(moved)
        window._project_opened(SimpleNamespace(open_finish=lambda _: Gio.File.new_for_path(str(path))), None); wait_io(window)
        assert window._missing_paths == [str(source)]
        window._replacement_folder_chosen(SimpleNamespace(select_folder_finish=lambda _: Gio.File.new_for_path(str(moved))), None)
        wait_io(window)
        window._relink_dialog.emit('response', 'apply'); window._relink_dialog.close(); wait_io(window)
        assert window.active_ref.directory == str(moved)
        # The saved project was already reviewed; relinking only replaces its paths.
        window.tabs['Timing'].set_active(True)
        assert window.tabs['Timing'].get_active() and window.workspace.get_visible_child_name() == 'Timing'
    finally:
        window._stop_background_work(); window.destroy()
