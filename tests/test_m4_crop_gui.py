"""Ratio/preset acceptance on the actual GTK surface, in the guarded queue."""
import time
import hashlib
import os
from pathlib import Path
import shutil
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker import crop_presets
from timelapse_maker.app import Gdk, Gio, Gtk
from timelapse_maker.framing import drag_rect
from timelapse_maker.project import Crop, load_project
from timelapse_maker.operations import ProjectSession, apply_edit
from test_m3_viewer import image_sequence, labels, snapshot
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK display')


def _open(window, source):
    window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
    window._confirm_import(); window._open_in_framing(); wait_preview(window)


def test_locked_numeric_gestures_history_clip_switch_and_reopen(tmp_path, monkeypatch):
    source = image_sequence(tmp_path)
    shutil.copyfile(source / 'A001.png', source / 'B001.png')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        large = replace(window._settings(), crop_x=20000, crop_y=21000, crop_width=100, crop_height=100,
                        crop_enabled=True, crop_ratio=(1, 1))
        window._applying_project = True
        window._apply_render_settings(large)
        assert window._settings() == large
        window._applying_project = False
        window._reset_project()
        _open(window, source)
        window._preset_crop(16, 9)
        assert window._crop_ratio == (16, 9) and window.crop_lock.get_active()
        before = window.history.current
        window.crop_width.set_text('101')
        assert window.history.current == before
        window.crop_width.emit('activate')
        assert window._crop_rect()[2:] == (101, 57)
        assert window.history.revision > 0
        window._undo_project()
        assert window.history.current == before
        window._set_crop((300, 300, 640, 360)); window._commit_project_from_ui()
        window.crop_width.set_text('broken'); window.crop_width.emit('activate')
        assert window._crop_rect() == (300, 300, 640, 360)
        window.crop_width.set_text('641'); window.crop_width.emit('activate')
        rounded, revision = window.history.current, window.history.revision
        assert window._crop_rect()[2:] == (641, 361)
        window._crop_numeric('height')
        assert window.history.current == rounded and window.history.revision == revision
        window._undo_project()
        for view in ('fit', 'actual'):
            area = window.preview_area
            window._viewer_zoom(area, view)
            if view == 'actual':
                window._viewer_pan_begin(area); window._viewer_pan(area, 70, 35)
            original, revision = window.history.current, window.history.revision
            rect = window._crop_rect()
            ox, oy, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), *window._preview_size)
            start = rect[0] + rect[2], rect[1] + rect[3]
            window._crop_begin(None, ox + start[0] * scale, oy + start[1] * scale)
            window._crop_update(None, 45 * scale, 20 * scale)
            assert window.history.current == original
            window._crop_end(None, 45 * scale, 20 * scale)
            assert window._crop_rect() == drag_rect('es', rect, start, (start[0] + 45, start[1] + 20), window._preview_size, (16, 9))
            assert window.history.revision == revision + 1
            window._undo_project(); assert window.history.current == original
        window._viewer_zoom(area, 'fit')
        ox, oy, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), *window._preview_size)
        window.crop_width.set_text('641')
        window._crop_begin(None, ox + 500 * scale, oy + 500 * scale)
        assert window.history.current.settings_for(window.active_ref).crop_width == 641
        window._crop_end(None, 20 * scale, 10 * scale)
        window._undo_project()
        assert window._crop_rect() == (300, 300, 641, 361)
        window._undo_project()
        window.crop_enabled.set_active(False)
        bypass = Crop.of(window.history.current.settings_for(window.active_ref))
        window._crop_numeric('width')  # A focus-leave after bypass must not enable it again.
        assert Crop.of(window.history.current.settings_for(window.active_ref)) == bypass
        assert not bypass.crop_enabled and bypass.crop_ratio == (16, 9)
        window.crop_enabled.set_active(True)
        window.crop_lock.set_active(False)
        assert window._crop_ratio is None and window._crop_rect() == (300, 300, 640, 360)
        window.crop_lock.set_active(True)
        first = window.active_ref
        window._pick_clip(1); wait_preview(window)
        assert window._crop_ratio is None and window._crop_rect() is None
        window._pick_clip(0); wait_preview(window)
        assert window.active_ref == first and window._crop_ratio == (16, 9)
        path = tmp_path / 'framing.tlmaker'; file = Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _: file), None); wait_io(window)
        saved = load_project(path)
        window._reset_project()
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None); wait_preview(window)
        assert window.history.current == saved and window._crop_ratio == (16, 9)
        window.crop_width.set_text('800')
        assert window.lookup_action('save-project').get_enabled()
        window._save_project_file(); wait_io(window)
        assert load_project(path).settings_for(first).crop_width == 800
        before = path.read_bytes()
        # An out-of-source width is covered by test_out_of_source_locked_width_matches_shared_operation.
        window.crop_width.set_text('unfinished')
        window._save_project_file(); wait_io(window)
        assert path.read_bytes() == before
        window._viewer_zoom(window.preview_area, 'fit'); settle()
        window._begin_draw_crop()
        area = window.preview_area
        ox, oy, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), *window._preview_size)
        window._crop_begin(None, ox + 500 * scale, oy + 500 * scale)
        window._crop_end(None, 320 * scale, 180 * scale)
        assert window._crop_rect() == (500, 500, 320, 180)
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_real_photo_saved_presets_and_three_size_layout(tmp_path, monkeypatch):
    if not os.environ.get('PTM_REAL_PHOTOS'): pytest.skip('requires opt-in local originals')
    original = next(Path(os.environ['PTM_REAL_PHOTOS']).rglob('P1290001.JPG'))
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    source = tmp_path / 'photo'; source.mkdir()
    shutil.copyfile(original, source / original.name)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        _open(window, source)
        window._preset_crop(9, 16); settle()
        expected = Crop.of(window.history.current.settings_for(window.active_ref))
        assert expected.crop_enabled and expected.crop_ratio == (9, 16)
        window.save_crop_button.emit('clicked')
        assert window.crop_preset_editor.get_visible()
        notices = []
        original_toast = window._toast
        monkeypatch.setattr(window, '_toast', lambda message: (notices.append(message), original_toast(message)))
        window.crop_preset_name.set_text('Studio portrait'); window.save_crop_named.emit('clicked')
        assert 'Saved Studio portrait.' in notices, notices
        assert crop_presets.load_crop_preset('Studio portrait') == expected
        window._preset_crop(1, 1); window._apply_crop_preset('Studio portrait')
        assert Crop.of(window.history.current.settings_for(window.active_ref)) == expected
        before, revision = window.history.current, window.history.revision
        window._remove_crop_preset('Studio portrait')
        assert window.history.current == before and window.history.revision == revision
        assert window.undo_crop_removal.get_visible() and not crop_presets.list_crop_presets()
        window.undo_crop_removal.emit('clicked')
        assert crop_presets.load_crop_preset('Studio portrait') == expected
        window._remove_crop_preset('Studio portrait')
        replacement = Crop(True, 0, 0, 100, 100, (1, 1))
        crop_presets.save_crop_preset('Studio portrait', replacement)
        window.undo_crop_removal.emit('clicked')
        assert crop_presets.load_crop_preset('Studio portrait') == replacement
        assert window._removed_crop_preset is not None  # Conflict keeps the undo receipt.
        crop_presets.remove_crop_preset('Studio portrait'); window.undo_crop_removal.emit('clicked')
        window._apply_crop_preset('Studio portrait')
        for name, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if name == 'maximized': window.maximize()
            settle()
            if name != 'maximized': assert window.get_height() <= height
            for widget in (window.crop_presets, window.crop_lock, window.save_crop_button, window.source_view_controls):
                valid, bounds = widget.compute_bounds(window)
                assert valid and bounds.get_x() >= 0 and bounds.get_y() >= 0
                assert bounds.get_x() + bounds.get_width() <= window.get_width()
                assert bounds.get_y() + bounds.get_height() <= window.get_height()
            assert window.preview_area.get_height() > 100 and window.output_area.get_width() > 100
            snapshot(window, tmp_path / f'crop-{name}.png')
            window._edit_crop_preset(); settle()
            snapshot(window, tmp_path / f'crop-save-{name}.png')
            assert window.save_crop_named.get_label() == 'Update preset'
            window.crop_preset_editor.set_visible(False)
            window.crop_preset_popover.popup(); settle()
            assert {'Built-in', 'Saved', 'Studio portrait', 'Free crop'} <= set(labels(window.crop_preset_popover))
            snapshot(window, tmp_path / f'crop-menu-{name}.png')
            assert window.crop_preset_popover.get_mapped()
            snapshot(window.crop_preset_popover, tmp_path / f'crop-menu-panel-{name}.png')
            def check_labels(widget):
                if isinstance(widget, Gtk.Label) and widget.get_text() in {*crop_presets.CROP_BUILTINS, 'Studio portrait'}:
                    assert not widget.get_layout().is_ellipsized(), widget.get_text()
                child = widget.get_first_child()
                while child:
                    check_labels(child); child = child.get_next_sibling()
            check_labels(window.crop_preset_popover)
            window.crop_preset_popover.popdown()
        assert window.history.current == before
        long_name = 'Wide name ' + 'W' * 54
        crop_presets.save_crop_preset(long_name, expected)
        window.unmaximize(); window.set_default_size(1180, 760)
        # Wait for the compositor to apply the restore; a busy preview (e.g. lens correction) can delay it.
        deadline = time.monotonic() + 5
        while window.is_maximized() and time.monotonic() < deadline: settle()
        window._apply_crop_preset(long_name); settle()
        assert window.get_width() <= 1180
        window.crop_preset_popover.popup(); settle()
        assert window.get_width() <= 1180
        window.crop_preset_popover.popdown()
        assert hashlib.sha256(original.read_bytes()).hexdigest() == digest
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_out_of_source_locked_width_matches_shared_operation(tmp_path, monkeypatch):
    source = image_sequence(tmp_path)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        _open(window, source)
        window._preset_crop(16, 9); window._set_crop((300, 300, 800, 450)); window._commit_project_from_ui()
        assert window._crop_ratio == (16, 9)
        first = window.active_ref
        path = tmp_path / 'framing.tlmaker'; file = Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _: file), None); wait_io(window)
        before = path.read_bytes()
        semantic = ProjectSession(window.history.current)
        apply_edit(semantic, {'clip': semantic.clip_id(first), 'crop': {'crop_width': 2000}})
        window.crop_width.set_text('2000'); window.crop_width.emit('activate')
        assert window.history.current == semantic.current
        assert window._crop_rect() is None
        window._save_project_file(); wait_io(window)
        assert path.read_bytes() == before
        window._undo_project()
        assert Crop.of(window.history.current.settings_for(first)).crop_width == 800
    finally:
        window._stop_background_work(); window.destroy(); settle()
