"""Clean-up tools in the real window: shortcuts, Inspector editors, Spots on the Source viewer, undo, persistence."""
import time

import pytest

from timelapse_maker.app import Gdk, Gio
from test_relink_ui import settle, window_for_test
from test_transform_gui import _photos
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def _open(window, tmp_path):
    window._drop_folder(None, Gio.File.new_for_path(str(_photos(tmp_path / 'clip'))), 0, 0); wait_preview(window)
    window._confirm_import(); settle(); wait_preview(window)
    window._page_buttons['Edit'].set_active(True); settle(); wait_preview(window)


def _widget_point(window, x, y):
    ox, oy, scale = window._source_map
    return ox + x * scale, oy + y * scale


def test_spots_tool_adds_moves_resizes_removes_and_undoes(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        _open(window, tmp_path)
        window._window_key(None, Gdk.KEY_h, 0, 0); settle(); wait_preview(window)
        assert window.framing_tool.get_active_id() == 'spots' and window.tool_rail.active == 'spots'
        assert 'spots' in window.inspector.expanded and hasattr(window, '_source_map')
        # A click on Source adds a spot at that source pixel and turns the tool on, as one undo step.
        wx, wy = _widget_point(window, 100, 50)
        window._crop_begin(None, wx, wy); window._crop_end(None, 0, 0); settle()
        settings = window._settings()
        assert settings.spots_enabled and len(settings.spots) == 1
        x, y, r = settings.spots[0]
        assert abs(x - 100) < 1.5 and abs(y - 50) < 1.5 and r == window.spots_editor.radius
        assert window.history.current.settings_for(window.active_ref).spots == settings.spots
        # The window's still preview now heals the spot through the renderer (and still loads).
        settle(); wait_preview(window)
        assert window._still_spots == settings.spots and window.preview_pixbuf is not None, window.preview_label.get_label()
        # Dragging the spot moves it; scrolling resizes the selected spot.
        scale = window._source_map[2]
        window._crop_begin(None, wx, wy); window._crop_update(None, 20 * scale, 0); window._crop_end(None, 20 * scale, 0); settle()
        assert abs(window._settings().spots[0][0] - 120) < 1.5
        window._cleanup_scroll(None, 0, -1); settle()
        assert window._settings().spots[0][2] > r
        # Delete removes it; Undo brings it back.
        window._window_key(None, Gdk.KEY_Delete, 0, 0); settle()
        assert window._settings().spots == ()
        window.activate_action('win.undo', None); settle(); wait_preview(window)
        assert len(window._settings().spots) == 1
    finally:
        window.destroy(); settle()


def test_time_cleanup_tools_and_stabilize_area_edit_the_clip(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        _open(window, tmp_path)
        # The ramp graph follows the playhead while hidden: current when first shown, without another seek.
        window.preview_slider.set_value(7); settle(); wait_preview(window)
        window._select_edit_tool('ramp'); settle()
        assert window.ramp_editor.playhead == window._source_preview_index(window._preview_index) - window._trim_start
        # E, G and Q open their Inspector rows on the Timing page; E shows the ramp graph in the curve panel.
        for key, tool in ((Gdk.KEY_e, 'ramp'), (Gdk.KEY_g, 'color_drift'), (Gdk.KEY_q, 'denoise')):
            window._window_key(None, key, 0, 0); settle()
            assert window.tool_rail.active == tool or window.inspector.active == tool
            assert tool in window.inspector.expanded
        window._window_key(None, Gdk.KEY_e, 0, 0); settle()
        assert window.curve_panel.get_visible() and window.curve_stack.get_visible_child_name() == 'ramp'
        # The editors' patches land on the clip.
        window.cleanup_editors['denoise'].enabled.set_active(True); settle()
        window.cleanup_editors['ramp'].enabled.set_active(True); settle()
        settings = window.history.current.settings_for(window.active_ref)
        assert settings.denoise_enabled and settings.ramp_enabled
        # Choosing Retime directly leaves the clean-up tool.
        window.retime_tool.emit('clicked'); settle()
        assert window.inspector.active == 'retime'
        # K: draw the Stabilize analysis area on Source.
        window._window_key(None, Gdk.KEY_k, 0, 0); settle(); wait_preview(window)
        assert window.framing_tool.get_active_id() == 'stabilize'
        scale = window._source_map[2]
        wx, wy = _widget_point(window, 40, 30)
        window._crop_begin(None, wx, wy); window._crop_update(None, 200 * scale, 120 * scale)
        window._crop_end(None, 200 * scale, 120 * scale); settle()
        region = window.history.current.settings_for(window.active_ref).stabilize_region
        assert region is not None and abs(region[2] - 200) <= 2 and abs(region[3] - 120) <= 2
        # Turning Stabilize on runs the motion analysis in the background and reports it.
        window.stabilize_editor.enabled.set_active(True); settle()
        deadline = time.monotonic() + 60
        while not window.stabilize_editor.status.get_text().startswith(('Ready', 'Analysis unavailable')):
            assert time.monotonic() < deadline, window.stabilize_editor.status.get_text()
            settle(); time.sleep(.05)
        assert window.stabilize_editor.status.get_text().startswith('Ready · largest shift'), window.stabilize_editor.status.get_text()
        settle(); wait_preview(window)
        # The Stabilize sub-timeline: camera motion in the curve panel, following and seeking the playhead.
        graph = window.stabilize_graph
        assert window.curve_panel.get_visible() and window.curve_stack.get_visible_child_name() == 'stabilize'
        assert window.curve_title.get_text() == 'Camera motion'
        assert graph.points and graph.points[0][0] == 0 and graph.zoom >= 1
        assert graph.playhead == window._source_preview_index(window._preview_index) - window._trim_start
        assert graph.readout().startswith(f'Frame {graph.first + graph.playhead + 1} · removes X ')
        assert graph.zoom_text().startswith(('Needs zoom ×', 'Motion too large', 'Fill limit ×'))
        last = graph.points[-1][0]
        graph._begin(None, graph.get_width() - 1, 40); settle(); wait_preview(window)
        assert graph.playhead == last and not window.play_button.get_active()
        graph._move(None, -(graph.get_width() - 1), 0); settle(); wait_preview(window)
        assert graph.playhead == 0
        graph._scrub = None
        # Isolating an axis gives it the whole graph; hiding the last shown axis shows the other instead.
        height = graph._lane_bounds[0][1] - graph._lane_bounds[0][0]
        graph.axis_buttons[1].set_active(False); settle()
        assert list(graph._lane_bounds) == [0] and graph._lane_bounds[0][1] - graph._lane_bounds[0][0] > 1.9 * height
        assert ' Y ' not in graph.readout()
        graph.axis_buttons[0].set_active(False); settle()
        assert graph.axis_buttons[1].get_active() and list(graph._lane_bounds) == [1]
        graph.axis_buttons[0].set_active(True); settle()
        # Nodes: N/Add node pins the kept path at the playhead on the shown axes, as one undo step.
        def clip(): return window.history.current.settings_for(window.active_ref)
        def wait_offsets():
            deadline = time.monotonic() + 30
            while window._stabilize_ready != window._stabilize_key:
                assert time.monotonic() < deadline; settle(); time.sleep(.02)
        window.preview_slider.set_value(10); settle(); wait_preview(window)
        frame = graph.first + graph.playhead
        zoom = graph.zoom
        graph._key(None, Gdk.KEY_n, 0, 0); settle()
        assert [n[:2] for n in clip().stabilize_nodes] == [(frame, 0), (frame, 1)]
        assert graph.points, 'a node edit keeps the curves on screen'
        wait_offsets(); settle()
        # Dragging the X node up raises the kept path there; the offsets (and the fill zoom) follow.
        x, y = graph._node_xy(frame, 0, clip().stabilize_nodes[0][2])
        graph._begin(None, x, y); assert graph.selected == (frame, 0)
        graph._move(None, 0, -40); graph._end(None, 0, -40); settle()
        nodes = clip().stabilize_nodes
        assert nodes[0][2] > 1 and nodes[1][2] == 0, nodes
        wait_offsets(); settle()
        assert graph.zoom > zoom or graph.correction_fraction < 1
        assert f'node X {nodes[0][2]:+.1f} px' in graph.readout()
        if graph.correction_fraction < 1:
            assert graph.zoom == clip().stabilize_zoom_limit and '% applied' in graph.readout()
        # Up nudges the selected node by a pixel; Delete removes it; undo brings it back.
        graph._key(None, Gdk.KEY_Up, 0, 0); settle()
        assert clip().stabilize_nodes[0][2] == round(nodes[0][2] + 1, 3)
        graph._key(None, Gdk.KEY_Delete, 0, 0); settle()
        assert [n[:2] for n in clip().stabilize_nodes] == [(frame, 1)] and graph.selected is None
        window.activate_action('win.undo', None); settle()
        assert len(clip().stabilize_nodes) == 2 and len(graph.nodes) == 2
        # Double-click on the Y lane adds a Y node there; Reset clears every node.
        low, high = graph._lane_bounds[1]
        graph._add(graph._index(graph.get_width() * .8), [graph._lane_at((low + high) / 2)]); settle()
        assert len(clip().stabilize_nodes) == 3 and clip().stabilize_nodes[-1][1] == 1
        window.stabilize_editor.emit_patch(**window.stabilize_editor.DEFAULTS); settle()
        assert clip().stabilize_nodes == () and graph.nodes == ()
        wait_offsets(); settle()
        # Turning it off clears the curves; another Framing tool hides the panel.
        window.stabilize_editor.enabled.set_active(False); settle()
        assert not graph.points and graph.message.startswith('Turn on Apply stabilize')
        window.framing_tool.set_active_id('crop'); settle()
        assert not window.curve_panel.get_visible()
    finally:
        window.destroy(); settle()
