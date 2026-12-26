"""A shared graph viewport, independent of an edit's source/keep/output mapping."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk
from timelapse_maker.engine import RenderSettings, TimingMap
from timelapse_maker.graph_views import GraphViewport, GraphViews
from timelapse_maker.retime_ui import frame_labels, handle_position, handle_source, kept_at, kept_x
from test_m3_viewer import snapshot, until
from test_proof_gui import editor
from test_relink_ui import settle
from test_workspace import wait_preview


def test_zoom_maps_back_to_original_photos_across_cuts_without_a_per_photo_table():
    clock = TimingMap(RenderSettings(trim_start=5, trim_end=130, trim_cuts=((10, 15), (30, 50))), 150)
    view = GraphViewport(clock)
    owner = SimpleNamespace(graph_views=SimpleNamespace(view=view))
    assert view.last == 100 and len(view.offsets) == 3
    view.zoom(4, .2)
    assert (view.first, view.span) == (15, 25)
    for source in range(150):
        assert view.kept(source) == clock.kept_position(source)
    assert view.before(40) == 20 and view.kept(40) is None
    assert kept_x(clock, 50, 20, 420, owner) == pytest.approx(100.)
    assert clock.kept_source(kept_at(clock, 100, 20, 420, owner)) == 50
    assert kept_at(clock, 0, 20, 420, owner) == 15
    assert kept_at(clock, 430, 20, 420, owner) == 40
    view.move(300)
    assert view.first == 75
    view.reveal(4)
    assert view.first == 0
    view.fit()
    assert view.span == 100
    long = GraphViewport(TimingMap(RenderSettings(), 2_000_000))
    assert len(long.offsets) == 1
    long.zoom(2_000_000, 1)
    assert long.span == 1 and long.first == 1_999_998


@pytest.mark.parametrize('rate,previous,following', [(48, 0, 4), (12, 1, 3)])
def test_overview_arrows_step_displayed_photos_across_skips_and_repeats(rate, previous, following):
    clock = TimingMap(RenderSettings(input_fps=rate, output_fps=24, hold_seconds=1), 5)
    ticks = []
    owner = SimpleNamespace(_preview_timing=clock, play_button=SimpleNamespace(set_active=lambda _: None),
                            preview_slider=SimpleNamespace(set_value=ticks.append))
    panel = SimpleNamespace(view=GraphViewport(clock), playhead=2, owner=owner)
    for key in (Gdk.KEY_Left, Gdk.KEY_Right):
        assert GraphViews._overview_key(panel, None, key, 0, 0)
    assert [clock.source_index(tick) for tick in ticks] == [previous, following]


def test_axis_labels_do_not_repeat_or_rename_retained_photos():
    clock = TimingMap(RenderSettings(trim_cuts=((1, 2),), hold_seconds=2), 3)
    assert list(frame_labels(clock, intervals=5)) == [(0., 1), (1., 3)]
    one = TimingMap(RenderSettings(trim_start=2), 3)
    assert list(frame_labels(one)) == [(0., 3)]
    clock = TimingMap(RenderSettings(trim_start=2, trim_cuts=((3, 5), (7, 9))), 15)
    for i in range(101):
        assert handle_position(clock, handle_source(clock, i/100)) == pytest.approx(i/100)
    view = GraphViewport(clock)
    view.zoom(4, 0)
    assert list(frame_labels(clock, SimpleNamespace(graph_views=SimpleNamespace(view=view)))) == [
        (0., 3), (.5, 6), (1., 7)]


wayland = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


@wayland
def test_stabilize_curve_node_and_overview_follow_fill_limit_without_changing_node_units(editor, tmp_path):
    w, graph = editor, editor.stabilize_graph
    assert w._select_edit_tool('stabilize')
    settle()
    wait_preview(w)
    graph.set_data(((0, 0., 0., 0., 0., True), (3, 10., -4., 1., 0., True), (4, 12., -8., 2., 0., True)),
                   zoom=1.05, count=5, correction_fraction=.25)
    graph.set_nodes(((3, 0, 1.),))
    graph.selected = (3, 0)
    graph.set_playhead(3)
    settle()
    kept_x, kept_y = graph.kept_path(graph.points)
    assert kept_x[1] == 8 and kept_y[1] == -3
    assert graph._node_kept(0, 3, 1.) == 8
    assert graph._node_kept(0, 1, 0.) == pytest.approx((10-.25*9)/3)
    assert dict(w.graph_views._series(4))[3] == pytest.approx(5**.5)
    assert graph.zoom_text() == 'Fill limit ×1.05'
    assert graph.readout() == 'Frame 4 · removes X +2.0 Y -1.0 px · 25% applied · node X +1.0 px'
    assert graph._hit(*graph._node_xy(3, 0, 1.)) == (3, 0)
    snapshot(w, tmp_path / 'stabilize-capped-curve.png')
    graph.set_data(graph.points, correction_fraction=0.)
    assert graph.kept_path(graph.points)[0][1] == 10 and '0% applied' in graph.readout()
    graph.set_data(graph.points)
    assert graph.kept_path(graph.points)[0][1] == 2 and '% applied' not in graph.readout()


@wayland
def test_graph_header_zoom_pan_and_playhead_are_shared_without_editing(editor, tmp_path):
    w, views = editor, editor.graph_views
    assert w._select_edit_tool('retime')
    w._set_timing_settings(replace(w._settings(), input_fps=24, output_fps=24, trim_cuts=((1, 2),), hold_seconds=.5))
    w.timeline_editor.seek(2)
    settle()
    wait_preview(w)
    w.retime_editor.graph.grab_focus()
    before = w.history.current, w.history.revision, w._preview_timing.output_frames
    # A001–A005 with A002 removed leave four retained photos, indexed 0–3.
    assert w._preview_timing.kept_ranges == ((0, 1), (2, 5))
    assert views.view.last == 3 and views.playhead == 2
    assert w._window_key(None, Gdk.KEY_plus, 0, 0)
    assert (views.view.first, views.view.span) == (1, 2)
    timing = w._preview_timing
    assert list(frame_labels(timing, w)) == [(0., 3), (.5, 4), (1., 5)]
    # All five tools map the same visible endpoints even though the panels use different insets.
    for tool, graph in zip(views.LANES, views.graphs):
        assert w._select_edit_tool(tool)
        settle()
        wait_preview(w)
        assert (views.view.first, views.view.span) == (1, 2)
        if tool == 'retime':
            assert w.retime_editor._value(44, 60)[0] == pytest.approx(1/3)
            assert w.retime_editor._xy(1., 0)[0] == pytest.approx(graph.get_width()-16)
        elif tool == 'stabilize':
            assert w.stabilize_graph._index(28) == 2 and w.stabilize_graph._index(graph.get_width()-16) == 4
        elif tool == 'deflicker':
            assert w.deflicker_editor._source_x(2) == 16
        else:
            assert w.cleanup_editors[tool]._row(16) == 2
            assert w.cleanup_editors[tool]._x(4) == pytest.approx(graph.get_width()-16)
    drag = SimpleNamespace(get_widget=lambda: w.stabilize_graph)
    views._begin(drag, 50, 30)
    views._move(drag, w.stabilize_graph.get_width(), 0)
    assert views.view.first == 0
    assert w._shortcuts._priority(None, Gdk.KEY_Escape, 0, 0)
    views._end(drag, w.stabilize_graph.get_width(), 0)
    assert views.view.first == 1
    views._begin(drag, 50, 30)
    views._end(drag, w.stabilize_graph.get_width(), 0)
    assert views.view.first == 0
    views._seek(0)
    assert views.view.first == 0 and w._preview_index == 0
    w.timeline_editor.seek(timing.output_frames-1)
    settle()
    assert views.playhead == 3 and views.view.first == 1
    w._select_edit_tool('retime')
    settle()
    wait_preview(w)
    views.button.popup()
    until(lambda: views.overview.get_mapped())
    settle()
    snapshot(views.popover, tmp_path / 'graph-overview.png')
    assert 'photos 3–5' in views.range_label.get_text()
    assert views._overview_key(None, Gdk.KEY_Down, 0, 0) and views.row == 1
    assert views._overview_key(None, Gdk.KEY_Left, 0, 0) and views.playhead == 2
    assert views._overview_key(None, Gdk.KEY_Up, 0, 0)
    assert views._overview_key(None, Gdk.KEY_Return, 0, 0)
    settle()
    w.retime_editor.graph.grab_focus()
    assert w._window_key(None, Gdk.KEY_f, 0, 0)
    assert (views.view.first, views.view.span) == (0, 3)
    assert (w.history.current, w.history.revision, w._preview_timing.output_frames) == before


@wayland
def test_graph_keyboard_navigation_skips_cut_nodes_and_nudges_with_one_undo(editor):
    w, views = editor, editor.graph_views
    w._select_edit_tool('retime')
    w._set_timing_settings(replace(w._settings(), trim_cuts=((1, 2),)))
    settle()
    graph = w.retime_editor
    graph.graph.grab_focus()
    original = w.history.current
    initial = graph.nodes
    graph._begin(None, *graph._xy(0., 0.))
    for i in range(1, 21):
        graph._move(None, 0, i)
    assert graph.nodes != initial and w.history.current == original
    assert w._window_key(None, Gdk.KEY_Escape, 0, 0)
    graph._end(None, 0, 20)
    assert graph.nodes == initial and w.history.current == original
    assert w._window_key(None, Gdk.KEY_bracketright, 0, 0)
    assert graph.selected == 1 and w.history.current == original
    assert w._window_key(None, Gdk.KEY_n, 0, 0)
    assert graph.selected == 1 and graph.nodes == initial and w.history.current == original
    assert w._window_key(None, Gdk.KEY_Up, 0, 0)
    assert w._settings().retime_nodes[1].speed == pytest.approx(1.05)
    w._undo_project()
    assert w.history.current == original
    w._select_edit_tool('stabilize')
    settle()
    motion = w.stabilize_graph
    motion.set_data([(0, 0., 0., 0., 0., True), (5, 0., 0., 0., 0., True)])
    motion.set_nodes(((0, 0, 0.), (1, 0, 0.), (2, 0, 0.), (2, 1, 0.)))
    motion.selected = (0, 0)
    views.navigate(motion, 1)
    assert motion.selected == (2, 0)
    views.navigate(motion, 1)
    assert motion.selected == (2, 1)
    assert w.history.current == original
