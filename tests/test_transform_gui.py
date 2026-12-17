"""Transform in the real window: rail tool, Inspector fields, Result-viewer drag, per-piece overrides, undo."""
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, Gio
from timelapse_maker.inspector_ui import transform_summary
from test_relink_ui import settle, window_for_test
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def _photos(folder, count=12):
    from timelapse_maker.app import GdkPixbuf, GLib
    folder.mkdir()
    # Left half red, right half blue: a horizontal move or flip changes the colour at a fixed point.
    row = bytes((230, 30, 30)) * 160 + bytes((30, 30, 230)) * 160
    image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(row * 200), GdkPixbuf.Colorspace.RGB, False, 8, 320, 200, 960)
    for index in range(count):
        image.savev(str(folder / f'T{index:03}.png'), 'png', [], [])
    return folder


def _sample(window, x, y):
    """Colour of the Result viewer at canvas pixel (x, y)."""
    from timelapse_maker.app import GdkPixbuf, Gtk
    area = window.output_area
    capture = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(area).snapshot(capture, area.get_width(), area.get_height())
    node = capture.to_node(); assert node is not None
    texture = window.get_renderer().render_texture(node, None)
    path = window._test_capture_path
    assert texture.save_to_png(str(path))
    pixels = GdkPixbuf.Pixbuf.new_from_file(str(path))
    ox, oy, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), 320, 200)
    px, py = round(ox + x * scale), round(oy + y * scale)
    offset = py * pixels.get_rowstride() + px * pixels.get_n_channels()
    return tuple(pixels.get_pixels()[offset:offset + 3])


def test_transform_tool_fields_drag_pieces_and_undo(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    window._test_capture_path = tmp_path / 'capture.png'
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_photos(tmp_path / 'clip'))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._page_buttons['Edit'].set_active(True); settle(); wait_preview(window)
        # X selects Transform on the rail, opens its row and arms the Result viewer (move cursor).
        window._window_key(None, Gdk.KEY_x, 0, 0); settle()
        editor = window.transform_editor
        assert window.framing_tool.get_active_id() == 'transform' and window.tool_rail.active == 'transform'
        assert 'transform' in window.inspector.expanded
        assert window.output_area.get_cursor().get_name() == 'move'
        red = _sample(window, 60, 100)
        assert red[0] > 180 and red[2] < 80
        # Flip H in the Inspector: the left of the Result shows the blue half.
        editor.enabled.set_active(True); settle()
        assert window._settings().transform_enabled
        editor.flips['flip_horizontal'].set_active(True); settle()
        blue = _sample(window, 60, 100)
        assert blue[2] > 180 and blue[0] < 80
        editor.flips['flip_horizontal'].set_active(False); settle()
        # Position in canvas pixels: 100 px right leaves black on the left edge.
        editor.fields['x'].set_value(100); settle()
        assert window.inspector.rows['transform'].summary.get_text() == transform_summary(window._settings()) != 'Off'
        assert window._settings().transform_position == pytest.approx((100 / 320, 0))
        black = _sample(window, 30, 100)
        assert max(black) < 40
        # A Result-viewer drag is one undo step and moves by the pointer travel in canvas pixels.
        revision = window.history.revision
        area = window.output_area
        ox, oy, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), 320, 200)
        start = (ox + 160 * scale, oy + 100 * scale)
        gesture = SimpleNamespace(get_start_point=lambda: (True, *start), get_current_event_state=lambda: 0)
        window._transform_drag(gesture, *start, 'begin')
        for step in (10, 20, 40):
            window._transform_drag(gesture, -step * scale, 0, 'update')
        assert window.history.revision == revision   # previews only while dragging
        window._transform_drag(gesture, -40 * scale, 0, 'end'); settle()
        assert window.history.revision == revision + 1
        assert window._settings().transform_position[0] == pytest.approx(60 / 320, abs=1e-3)
        # Ctrl+scroll zooms; without Ctrl the scroll is left alone.
        scroll = SimpleNamespace(get_current_event_state=lambda: Gdk.ModifierType.CONTROL_MASK)
        assert window._transform_scroll(scroll, 0, -1)
        assert window._settings().transform_zoom[0] == pytest.approx(1.1)
        assert not window._transform_scroll(SimpleNamespace(get_current_event_state=lambda: 0), 0, -1)
        # Cut the clip; the second piece gets its own Rotation and the first keeps the clip values.
        window.timeline_editor.seek(6); settle(); wait_preview(window)
        window._window_key(None, Gdk.KEY_b, 0, Gdk.ModifierType.CONTROL_MASK); settle(); wait_preview(window)
        window.timeline_editor.seek(8); settle(); wait_preview(window)
        window._redraw_viewers(); settle()
        assert editor.piece == 1 and editor.piece_count == 2 and editor.scope == 'piece'   # cut: edits go to the piece
        editor.fields['rotation'].set_value(12); settle()
        settings = window._settings()
        assert [entry[0] for entry in settings.transform_pieces] == [1]
        assert settings.transform_pieces[0][5] == pytest.approx(12) and settings.transform_rotation == 0
        from timelapse_maker.timeline import overridden_pieces
        assert overridden_pieces(settings) == {1}
        # Back on the first piece the editor shows the clip's values; Reset on the piece drops its override.
        window.timeline_editor.seek(2); settle(); wait_preview(window); window._redraw_viewers(); settle()
        assert editor.piece == 0 and editor.fields['rotation'].get_value() == 0
        # Selecting piece 2 on the timeline makes it the edited piece even with the playhead on piece 1.
        window.timeline_editor.selected = (window.active_ref, 6); window._redraw_viewers(); settle()
        assert editor.piece == 1 and editor.fields['rotation'].get_value() == pytest.approx(12)
        editor.reset_scope(); settle()
        assert window._settings().transform_pieces == ()
        window._undo_project(); settle()
        assert [entry[0] for entry in window._settings().transform_pieces] == [1]
        # Level no longer offers a manual angle or flips.
        assert not hasattr(window.straighten_editor, 'flips')
    finally:
        window._stop_background_work(); window.destroy(); settle()
