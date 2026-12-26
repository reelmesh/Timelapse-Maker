"""Actual Pan & Zoom GTK acceptance; execute only in the guarded GUI/media queue."""
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, Gio, GLib
from timelapse_maker.engine import TimingMap, find_sequences
from timelapse_maker.framing import drag_rect
from timelapse_maker.pan_zoom import pan_zoom_canvas, pan_zoom_rect
from timelapse_maker.project import PanZoom, load_project
from test_m3_viewer import image_sequence, labels, snapshot, until
from test_relink_ui import require_drawn, settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded Wayland/GTK runtime')


def _source_point(window, x, y):
    area = window.preview_area
    # The Pan & Zoom Source viewer shows the preceding stage, i.e. the crop domain.
    ox, oy, scale = window._framing_source_geometry(area, area.get_width(), area.get_height())
    return ox + x * scale, oy + y * scale, scale


def _model(window):
    return PanZoom.of(window.history.current.settings_for(window.active_ref))


def _open(window, source):
    window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
    wait_preview(window)
    window._confirm_import(); window._open_in_framing()
    window.framing_tool.set_active_id('pan_zoom')
    settle()
    assert window.pan_zoom_editor.get_mapped()


def test_start_end_gestures_numeric_controls_history_and_reopen(tmp_path, monkeypatch):
    source = image_sequence(tmp_path)
    for name in ('A002.png', 'A003.png', 'B001.png'):
        shutil.copyfile(source / 'A001.png', source / name)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    report = {'source_kind': 'synthetic', 'gestures': [], 'errors': []}
    try:
        _open(window, source)
        window._set_crop((300, 300, 640, 480)); window._commit_project_from_ui()
        editor = window.pan_zoom_editor
        editor.enabled.set_active(True); wait_preview(window)
        initial = _model(window)
        assert initial.pan_zoom_enabled and initial.pan_zoom_start == (300, 300, 640, 480)
        assert initial.pan_zoom_end == (364, 348, 512, 384)
        assert {'Apply camera move', 'Position', 'Size', 'Zoom ×'} <= set(labels(editor))
        assert editor.format.get_label() == 'Format · 4:3'
        before, revision = window.history.current, window.history.revision
        # Labels select the endpoint without creating an edit or dragging the other overlapping box.
        for name in ('end', 'start'):
            rect = getattr(initial, 'pan_zoom_' + name)
            sx, sy, scale = _source_point(window, rect[0], rect[1])
            window._crop_begin(None, sx + (15 if name == 'start' else max(15, rect[2]*scale-41)), sy + 15)
            window._crop_end(None, 0, 0)
            wait_preview(window)
            assert editor.selected == name
            assert window.history.current == before and window.history.revision == revision
        # The End interior wins when selected; the outer Start-only interior selects Start.
        editor.ends['end'].set_active(True); wait_preview(window)
        ex, ey, ew, eh = initial.pan_zoom_end
        sx, sy, _ = _source_point(window, ex + ew // 2, ey + eh // 2)
        window._crop_begin(None, sx, sy); window._crop_end(None, 0, 0)
        assert editor.selected == 'end'; wait_preview(window)
        sx, sy, _ = _source_point(window, 320, 600)
        window._crop_begin(None, sx, sy); window._crop_end(None, 0, 0)
        assert editor.selected == 'start' and window.history.current == before; wait_preview(window)
        for view in ('fit', 'actual'):
            editor.ends['end'].set_active(True); wait_preview(window)
            window._viewer_zoom(window.preview_area, view); settle()
            original, revision = window.history.current, window.history.revision
            rect = editor.rect(); domain = editor.domain()
            end = rect[0] + rect[2], rect[1] + rect[3]
            sx, sy, scale = _source_point(window, *end)
            window._crop_begin(None, sx, sy)
            window._crop_update(None, 45 * scale, 20 * scale)
            assert window.history.current == original
            window._crop_end(None, 45 * scale, 20 * scale)
            local_rect = rect[0] - domain[0], rect[1] - domain[1], *rect[2:]
            local_start = end[0] - domain[0], end[1] - domain[1]
            x, y, w, h = drag_rect('es', local_rect, local_start,
                                  (local_start[0] + 45, local_start[1] + 20), domain[2:], (4, 3))
            assert editor.rect() == (x + domain[0], y + domain[1], w, h)
            assert window.history.revision == revision + 1
            report['gestures'].append({'view': view, 'rect': editor.rect(), 'undo_steps': 1})
            window._undo_project(); wait_preview(window); assert window.history.current == original
        window._viewer_zoom(window.preview_area, 'fit'); settle()
        editor.ends['end'].set_active(True); wait_preview(window)
        editor.fields['width'].set_value(500)
        assert editor.rect()[2:] == (500, 375)
        editor.fields['x'].set_value(370)
        assert editor.rect()[0] == 370
        editor.zoom.set_value(2)
        assert editor.rect()[2:] == (320, 240)
        editor.motion.set_active_id('linear')
        assert _model(window).pan_zoom_motion == 'linear'
        unswapped, revision = _model(window), window.history.revision
        crop = window._crop_rect()
        editor.swap.emit('clicked'); wait_preview(window)
        assert _model(window).pan_zoom_start == unswapped.pan_zoom_end
        assert _model(window).pan_zoom_end == unswapped.pan_zoom_start
        assert window.history.revision == revision + 1 and window._crop_rect() == crop
        assert pan_zoom_canvas(window._settings(), window._preview_size) == (640, 480)
        window._undo_project(); wait_preview(window); assert _model(window) == unswapped
        editor.enabled.set_active(False); wait_preview(window)
        assert _model(window) == replace(unswapped, pan_zoom_enabled=False)
        editor.enabled.set_active(True); wait_preview(window)
        assert _model(window) == unswapped
        editor.reset.emit('clicked')
        assert _model(window) == replace(initial, pan_zoom_motion='linear')
        window._undo_project(); wait_preview(window); assert _model(window) == unswapped
        first = window.active_ref
        window._pick_clip(1); wait_preview(window)
        assert _model(window) == PanZoom() and not editor.enabled.get_active()
        window._pick_clip(0); wait_preview(window)
        assert window.active_ref == first and _model(window) == unswapped
        path = tmp_path / 'move.tlmaker'; file = Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _: file), None); wait_io(window)
        saved = load_project(path)
        window._reset_project()
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None); wait_preview(window)
        window.tabs['Framing'].set_active(True); window.framing_tool.set_active_id('pan_zoom'); settle()
        assert window.history.current == saved and _model(window) == unswapped
        report.update({'saved_schema': json.loads(path.read_text())['version'], 'saved_move': asdict(unswapped),
                       'clip_id': window.history.clip_id(first)})
        editor.ends['end'].set_active(True); wait_preview(window)
        editor.fields['width'].set_text('400')
        assert editor.pending and window.lookup_action('save-project').get_enabled()
        editor.sync()
        assert editor.fields['width'].get_text() == '400'
        window._save_project_file(); wait_io(window)
        assert load_project(path).settings_for(first).pan_zoom_end[2:] == (400, 300)
        # A whole number is valid input in every numeric locale (see the decimal-separator case below).
        editor.zoom.set_text('2'); assert editor.pending == {'zoom': '2'}
        window._save_project_file(); wait_io(window)
        assert load_project(path).settings_for(first).pan_zoom_end[2:] == (320, 240)
        previous = path.read_bytes()
        editor.fields['width'].set_text('broken')
        window._save_project_file(); wait_io(window)
        assert path.read_bytes() == previous and not editor.pending
        editor.fields['width'].set_text('400')
        window._pick_clip(1); wait_preview(window)
        assert window.history.current.settings_for(first).pan_zoom_end[2:] == (400, 300)
        window._pick_clip(0); wait_preview(window)
        window._rendering = True; editor.sync()
        assert not editor.play.get_sensitive()
        window._rendering = False; editor.sync()
        snapshot(window, tmp_path / 'pan-zoom-edited.png')
    finally:
        window._stop_background_work(); window.destroy(); settle()
        (tmp_path / 'pan-zoom-gui.json').write_text(json.dumps(report, indent=2))


def test_real_photo_output_clock_playback_hold_and_three_size_layout(tmp_path, monkeypatch):
    root = os.environ.get('PTM_REAL_PHOTOS')
    if not root: pytest.skip('requires opt-in read-only local photo source')
    sequence = next(sequence for sequence in find_sequences(Path(root)) if sequence.frame_count >= 3)
    originals = sequence.frames[:3]
    hashes = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in originals}
    source = tmp_path / 'copied photos'; source.mkdir()
    for path in originals:
        shutil.copyfile(path, source / path.name)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    report = {'source_kind': 'three copied real photos', 'original_hashes': hashes, 'layout_images': [], 'errors': []}
    try:
        _open(window, source)
        editor = window.pan_zoom_editor
        editor.enabled.set_active(True); wait_preview(window)
        # Unequal input/output rates expose accidentally using source cadence for output motion.
        window._set_timing_settings(replace(window._settings(), input_fps=1., output_fps=12., hold_seconds=.5))
        wait_preview(window)
        timing = TimingMap(window._settings(), 3)
        assert timing.moving_frames == 36 and timing.hold_frames == 6 and window._preview_count() == 42
        editor.ends['end'].set_active(True); wait_preview(window)
        assert window._preview_index == 35 and window._output_rect() == _model(window).pan_zoom_end
        for frame in (36, 41):
            window._preview_index = frame; window._update_preview(); wait_preview(window)
            assert window._output_rect() == _model(window).pan_zoom_end
            assert window._preview_path == window._preview_frames[timing.source_index(frame)]
        before, revision = window.history.current, window.history.revision
        require_drawn(window)  # playback below advances on frame-clock ticks
        editor.play.emit('clicked')
        until(lambda: window._proxy_play and not window._proxy_waiting, seconds=30)  # plays from proxy media
        seen, shapes = set(), set()
        started = time.monotonic()
        def advanced():
            if window.preview_pixbuf is not None:
                seen.add(window._preview_index)
                rect = window._output_rect()
                shapes.add(rect)
                assert rect == pan_zoom_rect(window._settings(), window._preview_index, timing.moving_frames)
                assert window._preview_path == window._preview_frames[timing.source_index(window._preview_index)]
            return len(seen) >= 10 and len(shapes) >= 8
        try: until(advanced, seconds=3)
        except AssertionError: require_drawn(window); raise
        report['playback'] = {'distinct_output_ticks': len(seen), 'distinct_rectangles': len(shapes),
                              'elapsed_seconds': time.monotonic() - started, 'input_fps': 1, 'output_fps': 12}
        editor.play.emit('clicked'); wait_preview(window)
        assert not window._playing and editor.play.get_label() == 'Play move'
        assert window.history.current == before and window.history.revision == revision
        assert window._preview_timing == timing
        for name, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if name == 'maximized': window.maximize()
            editor.ends['start'].set_active(True); settle()
            if name != 'maximized':
                assert window.get_width() <= width and window.get_height() <= height
            for widget in (window.inspector.rows['pan_zoom'].switch, *editor.ends.values(), editor.swap, editor.motion, editor.format,
                           *editor.fields.values(), editor.zoom, editor.play, editor.reset, window.source_view_controls):
                valid, bounds = widget.compute_bounds(window)
                assert widget.get_mapped() and valid
                assert bounds.get_x() >= 0 and bounds.get_y() >= 0
                assert bounds.get_x() + bounds.get_width() <= window.get_width()
                assert bounds.get_y() + bounds.get_height() <= window.get_height()
            assert window.preview_area.get_height() > 100 and window.output_area.get_width() > 100
            image = tmp_path / f'pan-zoom-{name}.png'; snapshot(window, image)
            report['layout_images'].append(str(image))
        assert window.history.current == before
        assert {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in originals} == hashes
        report.update({'moving_frames': timing.moving_frames, 'hold_frames': timing.hold_frames,
                       'move': asdict(_model(window)), 'originals_unchanged': True})
    finally:
        window._stop_background_work(); window.destroy(); settle()
        (tmp_path / 'pan-zoom-real-gui.json').write_text(json.dumps(report, indent=2))


@pytest.mark.parametrize("separator", [".", ","])
def test_typed_decimal_zoom_uses_the_locale_separator(tmp_path, monkeypatch, separator):
    source = image_sequence(tmp_path)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        _open(window, source)
        editor = window.pan_zoom_editor
        editor.enabled.set_active(True); wait_preview(window)
        editor.ends['end'].set_active(True); wait_preview(window)
        # The app formats with LC_NUMERIC=C. People also paste decimal commas.
        editor.zoom.set_value(2.5)
        typed = editor.zoom.get_text().replace(',', '.').replace('.', separator)
        editor.zoom.set_value(1); editor.zoom.set_text(typed)
        editor.zoom.update()
        assert editor.finish_entry()
        assert _model(window).pan_zoom_end[2] == 720  # 1800 / 2.5
    finally:
        window._stop_background_work(); window.destroy(); settle()
