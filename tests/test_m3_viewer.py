"""Actual M3 inspector/viewer acceptance; run only in the guarded GTK queue."""
import time

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, GLib, Gtk
from test_relink_ui import require_drawn, settle, window_for_test
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')


def image_sequence(tmp_path):
    source = tmp_path / 'photos'; source.mkdir()
    width, height = 1800, 1200
    # One-pixel stripes disappear in the reduced preview; original-size tiles must recover them.
    row = b'\x00\x00\x00\xff\xff\xff' * (width // 2)
    image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(row * height), GdkPixbuf.Colorspace.RGB,
                                           False, 8, width, height, width * 3)
    image.savev(str(source / 'A001.png'), 'png', [], [])
    return source


def until(predicate, seconds=15):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
        time.sleep(.005)
    assert predicate()


def labels(widget):
    if isinstance(widget, Gtk.Label): yield widget.get_text()
    child = widget.get_first_child()
    while child:
        yield from labels(child)
        child = child.get_next_sibling()


def snapshot(window, path, *, scale=1):
    deadline = time.monotonic() + 2
    while True:
        capture = Gtk.Snapshot()
        if scale != 1:
            capture.scale(scale, scale)
        Gtk.WidgetPaintable.new(window).snapshot(capture, window.get_width(), window.get_height())
        node = capture.to_node()
        if node is not None: break
        if time.monotonic() >= deadline: require_drawn(window)  # a hidden window never allocates: say so
        assert time.monotonic() < deadline, 'Window did not finish allocating for capture'
        window.queue_draw(); settle()
    texture = window.get_renderer().render_texture(node, None)
    assert texture.save_to_png(str(path))
    return texture.get_width(), texture.get_height()


def test_inspector_and_viewer_layout_normal_compact_maximized(tmp_path, monkeypatch):
    from timelapse_maker import app
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    source = image_sequence(tmp_path)
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        assert window.tabs['Sequences'].get_active()
        assert window._preview_metadata['format'] == 'PNG'
        assert window.detail_values[0].get_text() == 'PNG'
        window.export_selection.unselect_all()
        assert window.clip_picker.get_sensitive()
        assert window.clip_choices.get_model().get_n_items() == len(window.sequences)
        window.clip_choices.emit('activate', 0)
        assert not window.history.current.selected_sequences
        assert window.detail_values[2].get_text() == '1800 × 1200 px'
        assert {'Bit depth', 'Transparency'} <= set(labels(window.metadata_grid))
        assert 'Camera' not in set(labels(window.metadata_grid))
        # Optional fields exercise the approved inspector's densest real shape.
        metadata = dict(window._preview_metadata, camera='Studio camera', lens='50 mm lens',
                        captured_at='2026:11:28 09:30:00', exposure_time='0.008 s', aperture='5.6',
                        iso=100, focal_length='50 mm', icc_profile='sRGB', orientation=1)
        # Feed the optional fields through both still and proxy metadata readers.
        # A late proxy read can legitimately replace a manually filled grid.
        monkeypatch.setattr(app, 'inspect_file', lambda *_args, **_kwargs: dict(metadata))
        window._request_still_preview(window._preview_path)
        for name, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if name == 'maximized': window.maximize()
            window.tabs['Sequences'].set_active(True); wait_preview(window)
            until(lambda: window._preview_metadata == metadata and window._preview_file_bytes is not None
                  and window._shown_path == window._preview_path)
            settle()
            if name != 'maximized':
                assert window.get_height() <= height, (name, window.get_height())
            assert {'Camera', 'Lens', 'Captured', 'ICC profile'} <= set(labels(window.metadata_grid))
            # Display-only formatting; the raw metadata stays unchanged for CLI/MCP.
            assert {'2026-11-28 09:30:00', '1/125 s', 'f/5.6'} <= set(labels(window.metadata_grid))
            assert window._preview_metadata == metadata
            assert window.source_view_controls.get_mapped()
            valid, bounds = window.source_view_controls.compute_bounds(window)
            assert valid and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= window.get_height()
            valid, bounds = window.details_scroll.compute_bounds(window)
            assert valid and bounds.get_y() >= 0 and bounds.get_y() + bounds.get_height() <= window.get_height()
            snapshot(window, tmp_path / f'inspector-{name}.png')
            adjustment = window.details_scroll.get_vadjustment()
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size()); settle()
            snapshot(window, tmp_path / f'inspector-details-{name}.png')
            adjustment.set_value(0)
            window.export_selection.select_item(0, False)
            window.tabs['Framing'].set_active(True); wait_preview(window); settle()
            assert window.history.current.selected_sequences == (window.active_ref,)
            if name == 'normal':
                window._preset_crop(4, 5); settle()
            assert window.output_area.get_mapped() and window.source_view_controls.get_mapped()
            assert window.preview_area.get_width() > 0 and window.output_area.get_width() > 0
            if name != 'maximized': assert window.get_height() <= height
            snapshot(window, tmp_path / f'viewer-{name}.png')
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_source_actual_pixels_pan_and_fit_preserve_crop_and_history(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    source = image_sequence(tmp_path)
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
        window._confirm_import(); wait_preview(window)
        # A single included clip enters Framing directly, without the setup page.
        window.tabs['Framing'].set_active(True); settle(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Framing'
        window._set_crop((300, 200, 800, 600)); window._commit_project_from_ui()
        original, revision = window.history.current, window.history.revision
        assert window.preview_pixbuf.get_width() < window._preview_size[0]
        area = window.preview_area
        window._viewer_zoom(area, 'actual')
        until(lambda: bool(window._detail_tiles) and window._detail_runner is None)
        assert window._viewer_geometry(area, area.get_width(), area.get_height(), *window._preview_size)[2] == 1
        for index, ((x, y, width, height), texture) in enumerate(window._detail_tiles):
            assert 2 <= width <= 1152 and 2 <= height <= 1152
            tile = tmp_path / f'detail-{index}.png'
            assert texture.save_to_png(str(tile))
            decoded = GdkPixbuf.Pixbuf.new_from_file(str(tile))
            assert (decoded.get_width(), decoded.get_height()) == (width, height)
            values = decoded.get_pixels()
            channels, stride = decoded.get_n_channels(), decoded.get_rowstride()
            for column in range(min(20, width)):
                value = values[(height // 2) * stride + column * channels]
                assert value >= 254 if (x + column) % 2 else value <= 1
        assert 1 <= len(window._detail_tiles) <= 4
        window._viewer_pan_begin(area); window._viewer_pan(area, 70, 35)
        window._queue_detail()
        until(lambda: bool(window._detail_tiles) and window._detail_runner is None)
        window._viewer_zoom(window.output_area, 2)
        assert window.history.current == original and window.history.revision == revision
        assert window._crop_rect() == (300, 200, 800, 600)
        assert window._viewer_key(area, Gdk.KEY_f)
        assert window._viewports[area].scale == 0
        assert not window._detail_tiles
        assert window.history.current == original and window.history.revision == revision
        # Crop dragging at the fitted transform still writes original source coordinates, once.
        ox, oy, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), *window._preview_size)
        window._crop_begin(None, ox + 700 * scale, oy + 500 * scale)
        window._crop_end(None, 20 * scale, -10 * scale)
        assert window._crop_rect() == (320, 190, 800, 600)
        assert window.history.revision == revision + 1
        window._undo_project()
        assert window.history.current == original and window._crop_rect() == (300, 200, 800, 600)
        window._viewer_zoom(area, 'actual')
        window._reset_project()
        until(lambda: window._detail_runner is None)
        assert not window._detail_tiles and window._detail_key is None
        assert not window._detail_timeout and not list((tmp_path / 'cache/stills').glob('detail-*'))
    finally:
        window._stop_background_work(); window.destroy(); settle()
