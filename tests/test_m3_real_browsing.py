"""Opt-in real catalog acceptance; run through the resource-guarded M3 runner."""
from collections import OrderedDict, deque
import json
import os
from pathlib import Path
import time
import threading

import pytest

from benchmarks.engine.gui_catalog_benchmark import distribution, inventory
from timelapse_maker.app import Gdk, Gio, GLib, Gtk
from test_m3_viewer import snapshot
from test_relink_ui import settle, window_for_test

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS') or Gdk.Display.get_default() is None,
                                reason='requires opt-in real photos and guarded Wayland runtime')


def test_entire_real_catalog_browsing_and_stale_requests(tmp_path, monkeypatch):
    source = Path(os.environ['PTM_REAL_PHOTOS']).resolve()
    before = inventory(source)
    assert before['files'] == 11023
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    beats, commands, commits, ready = deque(maxlen=20000), [], [], []
    phase, stale, requests, paints, last = 'import', 0, 0, 0, time.monotonic()
    painted_paths = set()
    report = {'source': str(source), 'inventory_before': before, 'errors': []}
    def beat():
        nonlocal last
        now = time.monotonic(); beats.append((phase, now - last)); last = now
        return True
    heartbeat = GLib.timeout_add(16, beat)
    original_done, original_scan = window._still_preview_done, window._scan_done
    original_load, original_snapshot = window._load_still, window.preview_area._snapshot_func
    pixel_paths, pixel_lock = OrderedDict(), threading.Lock()
    def load(path, runner, max_size, exposure=None, **kwargs):
        result = original_load(path, runner, max_size, exposure, **kwargs)
        if max_size > 220 and result[0] is not None:  # viewer-sized stills (thumbnails are 220 px)
            with pixel_lock:
                pixel_paths[id(result[0])] = path
                while len(pixel_paths) > 32: pixel_paths.popitem(last=False)
        return result
    def painted(area, capture, width, height):
        nonlocal paints
        original_snapshot(area, capture, width, height)
        if window.preview_pixbuf is not None and window._viewer_enabled():
            paints += 1
            with pixel_lock: decoded_path = pixel_paths.get(id(window._texture_pixbuf))
            loading = window._still_pending or window._still_runner or getattr(window, '_scrub_waiting', None)
            if decoded_path != window._preview_path and not (loading and decoded_path is not None):
                # The previous frame may stay on screen while the next one loads; anything else is stale.
                report['errors'].append('Painted texture did not match the current source request')
            else:
                painted_paths.add(decoded_path)
    monkeypatch.setattr(window, '_load_still', load)
    original_scrub = window._show_scrub_frame
    def scrub_frame(path):
        before = window.preview_pixbuf
        shown = original_scrub(path)
        if shown and window.preview_pixbuf is not before:
            with pixel_lock: pixel_paths[id(window.preview_pixbuf)] = path
        return shown
    monkeypatch.setattr(window, '_show_scrub_frame', scrub_frame)
    window.preview_area._snapshot_func = painted
    def done(generation, pixbuf, size, error, *details):
        nonlocal stale
        obsolete = generation != window._still_generation
        previous = (window.preview_pixbuf, window._preview_size, window._preview_metadata)
        result = original_done(generation, pixbuf, size, error, *details)
        if obsolete:
            stale += 1
            if (window.preview_pixbuf, window._preview_size, window._preview_metadata) != previous:
                report['errors'].append('Stale completion replaced current preview state')
        elif error:
            report['errors'].append(str(error))
        return result
    def scan(*args):
        started = time.monotonic(); result = original_scan(*args)
        commits.append(time.monotonic() - started)
        return result
    monkeypatch.setattr(window, '_still_preview_done', done)
    monkeypatch.setattr(window, '_scan_done', scan)
    def pump(seconds=0):
        end = time.monotonic() + seconds
        while True:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            if time.monotonic() >= end: return
            time.sleep(.002)
    def wait(predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline: pump(.005)
        assert predicate(), (phase, window.preview_label.get_text(), report['errors'], str(window._preview_path),
                             window._still_pending, window._still_runner, getattr(window, '_scrub_waiting', None), len(painted_paths))
    def frame(index):
        nonlocal requests
        begin = time.monotonic(); window.preview_slider.set_value(index)
        commands.append(time.monotonic() - begin); requests += 1
    def displayed(sequence, index):
        path = sequence.frames[index]
        return (window._preview_path == window._shown_path == path and window.preview_pixbuf is not None
                and window._still_pending is None and window._still_runner is None)
    started = time.monotonic()
    try:
        # The superseded scan must never publish into the replacement workspace.
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        window._reset_project()
        wait(lambda: window._scan_active is None)
        assert not window.sequences and not window.history.current.clips
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        wait(lambda: not window._scan_busy)
        report['import_seconds'] = time.monotonic() - started
        assert len(window.sequences) == 19 and sum(s.frame_count for s in window.sequences) == 11023
        assert len(window.history.current.clips) == 19
        phase = 'catalog-scroll'
        for index in range(19):
            window.samples.scroll_to(index, Gtk.ListScrollFlags.NONE, None); pump(.025)
        window._confirm_import(); pump(.05)  # Review sequences: Sequences opens only after the import is confirmed
        window.tabs['Sequences'].set_active(True)
        phase = 'settled-previews'
        for number, sequence in enumerate(window.sequences):
            window._pick_clip(number)
            window.sequence_list.scroll_to(number, Gtk.ListScrollFlags.NONE, None)
            for index in sorted({0, sequence.frame_count // 2, sequence.frame_count - 1}):
                frame(index); wait(lambda: displayed(sequence, index) and sequence.frames[index] in painted_paths
                                   and window._preview_file_bytes is not None)
                assert window._preview_size == (4592, 2584)
                assert window._preview_file_bytes == sequence.frames[index].stat().st_size
                assert window._preview_metadata and window._preview_metadata['width'] == 4592
                ready.append({'sequence': number, 'source_index': index, 'path': str(sequence.frames[index])})
        # Requests cover every original index; cancellation intentionally coalesces intermediate decoding.
        phase = 'all-frame-rapid-scrub'
        for number, sequence in enumerate(window.sequences):
            window._pick_clip(number)
            for index in range(sequence.frame_count):
                frame(index)
                if index % 16 == 0: pump(.002)
            wait(lambda: displayed(sequence, sequence.frame_count - 1))
        assert stale > 0 and paints > 0
        assert len(window._thumbnail_cache) <= 128
        assert not report['errors']
        phase = 'real-layouts'
        selected = next(i for i, s in enumerate(window.sequences) if s.frame_count == 115)
        window._pick_clip(selected); sequence = window.sequences[selected]
        frame(sequence.frame_count // 2); wait(lambda: displayed(sequence, sequence.frame_count // 2))
        for label, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if label == 'maximized': window.maximize()
            for tab, filename in [('Sequences', 'inspector'), ('Framing', 'framing')]:
                if tab == 'Framing':
                    window._open_in_framing()
                else:
                    window.tabs[tab].set_active(True)
                settle()
                assert window.workspace.get_visible_child_name() == tab
                if tab == 'Framing' and label == 'normal': window._preset_crop(16, 9); settle()
                if label != 'maximized': assert window.get_height() <= height
                snapshot(window, tmp_path / f'real-{filename}-{label}.png')
                if tab == 'Sequences':
                    adjustment = window.details_scroll.get_vadjustment()
                    adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size()); settle()
                    snapshot(window, tmp_path / f'real-details-{label}.png')
                    adjustment.set_value(0)
        phase = 'reset'
        window._reset_project()
        wait(lambda: window._still_runner is None and window._detail_runner is None and window._scan_active is None)
        assert window.preview_pixbuf is None and not window._thumbnail_cache and not window._detail_tiles
    finally:
        GLib.source_remove(heartbeat)
        window._stop_background_work(); window.destroy(); pump(.2)
        report.update(seconds=time.monotonic()-started, inventory_after=inventory(source),
                      slider_submissions=requests, checked_source_paints=paints, unique_painted_sources=len(painted_paths), settled_checks=ready, stale_results_discarded=stale,
                      heartbeat_by_phase={name: distribution([v for stage,v in beats if stage == name]) for name in {stage for stage,_ in beats}},
                      command_latency=distribution(commands), catalog_commit_latency=distribution(commits))
        (tmp_path / 'real-browsing-report.json').write_text(json.dumps(report, indent=2))
    assert report['inventory_after'] == before
    assert not report['errors'], report['errors']
    assert {Path(row['path']) for row in ready} <= painted_paths
    # The proposed warm-interaction target is measured separately from decoder wait time.
    assert distribution(commands)['p99_ms'] < 100
    assert max(v for stage,v in beats if stage != 'real-layouts') < .5, report['heartbeat_by_phase']


def test_real_photo_detail_playback_and_saved_workspace(tmp_path, monkeypatch):
    from timelapse_maker.app import _ScanRequest
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.project import load_project
    from test_m3_viewer import until
    from test_workspace import wait_io, wait_preview
    original = next(s for s in find_sequences(Path(os.environ['PTM_REAL_PHOTOS'])) if s.frame_count == 115)
    before = [(p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns) for p in original.frames]
    source = tmp_path / 'photos'; source.mkdir()
    for path in original.frames: (source / path.name).symlink_to(path)
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    report = {'source_frames': 115, 'linked_originals_read_only': True}
    started = time.monotonic()
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)  # Edit opens only after Review sequences
        window.tabs['Framing'].set_active(True); settle()
        window._set_crop((100, 200, 640, 480)); window._commit_project_from_ui()
        project, revision = window.history.current, window.history.revision
        window.play_button.set_active(True)
        until(lambda: window._proxy_play and not window._proxy_waiting, seconds=60)  # plays from proxy media
        seen = set()
        def advanced():
            if window.preview_pixbuf is not None: seen.add(window._preview_index)
            return len(seen) >= 12
        until(advanced, seconds=15)
        window.play_button.set_active(False); wait_preview(window)
        report['distinct_playback_frames'] = len(seen)
        assert window.history.current == project and window.history.revision == revision
        # Imports auto-apply a lens profile, so later stages show a corrected (tile-less) source; 1:1 tiles
        # are inspected on the Lens stage, as in test_m3_session.
        window.framing_tool.set_active_id('lens'); settle(); wait_preview(window)
        window._viewer_zoom(window.preview_area, 'actual')
        until(lambda: bool(window._detail_tiles) and window._detail_runner is None, seconds=30)
        report['detail_tiles'] = [rect for rect,_texture in window._detail_tiles]
        assert len(window._detail_tiles) <= 4 and not window._detail_error
        assert window._viewer_geometry(window.preview_area, window.preview_area.get_width(),
                                       window.preview_area.get_height(), *window._preview_size)[2] == 1
        settle()
        row = window.source_view_controls
        capture = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(row).snapshot(capture, row.get_width(), row.get_height())
        node = capture.to_node()
        assert node is not None, 'Source viewer controls disappeared after 1:1 inspection'
        assert window.get_renderer().render_texture(node, None).save_to_png(str(tmp_path / 'real-source-controls.png'))
        snapshot(window, tmp_path / 'real-source-detail.png')
        window._viewer_pan_begin(window.preview_area); window._viewer_pan(window.preview_area, 60, -40)
        window._queue_detail()
        until(lambda: bool(window._detail_tiles) and window._detail_runner is None, seconds=30)
        window._viewer_zoom(window.preview_area, 'fit')
        assert window.history.current == project and window.history.revision == revision
        path = tmp_path / 'workspace.tlmaker'
        window._write_project(path); wait_io(window)
        assert load_project(path) == project
        assert window._playback_cache is None  # Play read proxies
        window._reset_project()
        until(lambda: not window._playback_closing)
        window._request_scan(_ScanRequest('open', path=path)); wait_preview(window)
        assert window.history.current == window.saved_project == project
        assert window._crop_rect() == (100, 200, 640, 480)
        assert not window._playing and all(view.scale == 0 for view in window._viewports.values())
        report['saved_reopened_equal'] = True
    finally:
        window._stop_background_work(); window.destroy(); settle()
    assert before == [(p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns) for p in original.frames]
    report.update(seconds=time.monotonic()-started, original_inventory_unchanged=True)
    (tmp_path / 'real-playback-workspace.json').write_text(json.dumps(report, indent=2))
