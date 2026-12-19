"""Colour drift in the real window: its graph keeps working across node edits, scrubs, and its row shows the pass."""
import pytest

from timelapse_maker.app import Gdk, Gio, GdkPixbuf, GLib
from test_m3_viewer import until
from test_relink_ui import settle, window_for_test
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def _drifting(folder, count=24):
    """Grey frames whose white balance flickers warm/cool around a slow drift."""
    folder.mkdir()
    for index in range(count):
        tint = 18 * (1 if index % 2 else -1) + index
        pixel = bytes((max(0, min(255, 128 + tint)), 128, max(0, min(255, 128 - tint))))
        image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(pixel * 320 * 200), GdkPixbuf.Colorspace.RGB, False, 8,
                                                320, 200, 960)
        image.savev(str(folder / f'C{index:03}.png'), 'png', [], [])
    return folder


def test_color_drift_graph_survives_node_edits_scrubs_and_shows_the_pass(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    seen = []
    try:
        window.set_default_size(1600, 1000); window.present()
        window._drop_folder(None, Gio.File.new_for_path(str(_drifting(tmp_path / 'clip'))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        editor = window.cleanup_editors['color_drift']
        set_progress = editor.set_progress
        monkeypatch.setattr(editor, 'set_progress', lambda f, t='': (seen.append(t), set_progress(f, t)))
        window._change_cleanup({'color_drift_enabled': True}); settle()
        window._select_edit_tool('color_drift'); settle()
        until(lambda: editor.points, seconds=60)
        assert any(text.startswith('Analysing colour balance') for text in seen)   # the row followed the pass
        assert len(editor.points[0]) == 6 and editor._editable()
        # A node edit rewrites the curve: the graph keeps its points and stays editable meanwhile and after.
        until(lambda: editor.playhead is not None)
        editor.add_at_playhead(); settle()
        assert window._settings().color_drift_nodes and editor.points and editor._editable()
        until(lambda: window.deflicker_editor.ready, seconds=60); settle()
        assert editor.points and editor._editable() and editor.add_button.get_sensitive()
        # The graphs moved out of the Inspector take pointer input (an inherited insensitive state ignored it all).
        for panel in (editor.graph, editor.add_button, window.ramp_editor.graph, window.retime_editor.graph):
            assert panel.is_sensitive(), panel
        # Scrubbing: a press and drag on the graph moves the viewer.
        editor.graph.get_width = lambda: 800
        before = window.preview_slider.get_value()
        editor._begin(None, 700, 60); editor._move(None, 0, 0); editor._end(None, 0, 0)
        assert window.preview_slider.get_value() != before
    finally:
        window._stop_background_work(); window.destroy(); settle()
