"""Stabilize source overlays, one undo per drag and background placement on guarded Wayland."""
import random

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, GLib
from test_cleanup_gui import _widget_point
from test_m3_viewer import snapshot, until
from test_proof_gui import editor
from test_relink_ui import settle, window_for_test
from test_workspace import wait_preview, confirm_import


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def _drag(w, x, y, dx, dy):
    wait_preview(w)
    scale = w._source_map[2]
    revision = w.history.revision
    w._crop_begin(None, *_widget_point(w, x, y))
    for i in range(1, 21):
        w._crop_update(None, dx * scale * i/20, dy * scale * i/20)
    assert w.history.revision == revision and w.stabilize_editor.tracking.draft
    w._crop_end(None, dx * scale, dy * scale)
    settle()
    assert w.history.revision == revision + 1


def test_reference_regions_exclusions_and_canvas_are_editable_in_source(editor, tmp_path):
    w, tool = editor, editor.stabilize_editor
    assert w._select_edit_tool('stabilize')
    settle()
    panel = tool.tracking
    assert not panel.get_visible()
    assert panel.limit.get_parent() == tool.form and panel.limit.is_sensitive()
    panel.limit.set_value(1.07)
    assert w._settings().stabilize_zoom_limit == 1.07
    tool.fill.set_active(False)
    assert not panel.limit.is_sensitive()
    tool.fill.set_active(True)
    tool.model.set_selected(2)
    settle()
    assert panel.get_visible() and panel.canvas.get_visible()
    assert panel.limit.is_sensitive() and panel.limit.get_value() == 1.07
    panel.use.emit('clicked')
    assert w._settings().stabilize_reference == 3 and '4' in panel.reference.get_text()
    _drag(w, 200, 150, 1000, 750)
    assert w._settings().stabilize_region == (200, 150, 1000, 750)
    panel.add.emit('clicked')
    _drag(w, 60, 200, 100, 400)
    assert w._settings().stabilize_regions == ((60, 200, 100, 400),)
    assert panel.select.get_active_id() == 'area0'
    panel.exclude.emit('clicked')
    panel.remove.emit('clicked')  # cancel an undrawn exclusion
    assert panel.pending is None and not w._settings().stabilize_exclusions
    panel.exclude.emit('clicked')
    _drag(w, 500, 300, 240, 150)
    assert w._settings().stabilize_exclusions == ((500, 300, 240, 150),)
    panel.remove.emit('clicked')
    assert not w._settings().stabilize_exclusions
    w._undo_project()
    settle()
    assert w._settings().stabilize_exclusions == ((500, 300, 240, 150),)
    panel.manual.emit('clicked')
    initial = w._settings().stabilize_corners
    assert initial == ((200, 150), (1200, 150), (1200, 900), (200, 900))
    _drag(w, 200, 150, 23, 12)
    assert w._settings().stabilize_corners == ((223, 162), *initial[1:])
    panel.corner.set_selected(1)
    panel.coords[0].set_value(1185)
    assert w._settings().stabilize_corners[1] == (1185, 150)
    w.timeline_editor.seek(0)
    wait_preview(w)
    assert panel.begin(223, 162, 1.)[0] != 'corner'
    panel.go_to_reference.emit('clicked')
    wait_preview(w)
    assert w._preview_index == 3
    # A revision made while a pointer gesture is live must win over the stale draft.
    token = panel.begin(223, 162, 1.)
    assert token == ('corner', 0)
    panel.update(token, 223, 162, 60, 60)
    panel.limit.set_value(1.09)
    panel.finish()
    assert w._settings().stabilize_corners[0] == (223, 162)
    assert w._settings().stabilize_zoom_limit == 1.09 and not w._settings().stabilize_enabled
    settle()
    snapshot(w, tmp_path / 'tracking-canvas.png')
    tool.reset.emit('clicked')
    assert w._settings().stabilize_model == 'translation' and not panel.get_visible()
    assert w._settings().stabilize_reference is None and not w._settings().stabilize_corners


def test_native_rotation_scale_analysis_reports_crop_and_reuses_tracks(tmp_path, monkeypatch):
    folder = tmp_path / 'still'
    folder.mkdir()
    pixels = random.Random(58).randbytes(320*200*3)
    image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(pixels), GdkPixbuf.Colorspace.RGB, False, 8, 320, 200, 960)
    for i in range(4):
        image.savev(str(folder / f'F{i:03}.png'), 'png', [], [])
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    w = window_for_test(full=True)
    monkeypatch.setattr(w, '_preview_cache_root', lambda: tmp_path / 'cache')
    tool = w.stabilize_editor

    def ready():
        until(lambda: tool.status.get_text().startswith(('Ready', 'Analysis unavailable')), 30)
        assert w._stabilize_ready is not None, tool.status.get_text()
        assert len(w._stabilize_placement(w._settings())) == 9

    try:
        w._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(w)
        confirm_import(w)
        assert w._select_edit_tool('stabilize')
        tool.model.set_selected(1)
        tool.enabled.set_active(True)
        ready()
        assert w.stabilize_graph.points and 'Crop cost' in tool.tracking.result.get_text()
        analysis = w._stabilize_session.analysis
        tool.tracking.limit.set_value(1.11)
        ready()
        assert w._stabilize_session.analysis is analysis
        wait_preview(w)
        settle()
        snapshot(w, tmp_path / 'tracking-ready.png')
    finally:
        w._stop_background_work()
        w.destroy()
        settle()
