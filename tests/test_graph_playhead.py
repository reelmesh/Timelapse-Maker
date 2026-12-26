"""Interactive playheads in the Retime curve and Deflicker brightness graphs, against a light stand-in owner."""
from pathlib import Path
from types import SimpleNamespace

import pytest

W, H = 460, 200  # Retime plot: x = 44 + 400·position; Deflicker plot (W=432): x = 16 + 400·fraction


@pytest.fixture
def gtk():
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    return Gtk


def sequence(count=101):
    from timelapse_maker.engine import Sequence
    return Sequence(Path('/nonexistent'), 'f', '.jpg', 1, 4, tuple(Path(f'/nonexistent/f{i:04}.jpg') for i in range(count)))


def owner(Gtk, settings, seq):
    """Only what the editors touch: shared Retime controls, Play, the preview slider and timing hooks."""
    from timelapse_maker.engine import TimingMap
    timing = TimingMap(settings, seq.frame_count)
    o = SimpleNamespace(retime_enabled=Gtk.CheckButton(), retime_speed=Gtk.SpinButton.new_with_range(.1, 8, .1),
                        input_fps=Gtk.SpinButton.new_with_range(.1, 120, 1), play_button=Gtk.ToggleButton(active=True),
                        preview_slider=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, timing.output_frames-1, 1),
                        _preview_timing=timing, applied=[], _preview_size=None, _toast=print,
                        tabs={'Timing': SimpleNamespace(get_active=lambda: False)}, _deflicker_visible=lambda: False)
    o._set_timing_settings = o.applied.append
    o._settings = lambda: settings
    return o


def sized(editor, width):
    editor.graph.get_width = lambda: width; editor.graph.get_height = lambda: H
    return editor


def retime(Gtk, nodes=None, **values):
    from timelapse_maker.engine import RenderSettings
    from timelapse_maker.retime import RetimeNode
    from timelapse_maker.retime_ui import RetimeEditor
    settings = RenderSettings(retime_enabled=True, retime_nodes=nodes or (RetimeNode(0), RetimeNode(1)), **values)
    seq = sequence(); o = owner(Gtk, settings, seq)
    editor = sized(RetimeEditor(o), W); editor.set_context(seq, settings)
    return editor, o


def deflicker(Gtk, **values):
    from timelapse_maker.engine import RenderSettings
    from timelapse_maker.deflicker_ui import DeflickerEditor
    settings = RenderSettings(**values); seq = sequence(); o = owner(Gtk, settings, seq)
    editor = sized(DeflickerEditor(o), 432); editor.set_context(seq, settings)
    return editor, o


def tick(o, kept):
    timing = o._preview_timing
    return min(timing.moving_frames-1, timing.source_tick(kept))


def draws(editor, draw):
    import cairo
    draw(None, cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, editor.graph.get_width(), H)),
         editor.graph.get_width(), H)


def test_retime_playhead_maps_source_to_kept_curve_position(gtk):
    editor, _ = retime(gtk)
    editor.update_playhead(50)
    assert editor._playhead_x() == pytest.approx(244)
    editor, _ = retime(gtk, trim_cuts=((10, 20),))   # 91 kept frames, span 90
    editor.update_playhead(50)
    assert editor._playhead_position() == pytest.approx(40/90)
    editor.update_playhead(15)                       # cut frame: the next kept frame's position
    assert editor._playhead_position() == pytest.approx(10/90)
    draws(editor, editor._draw)


def test_retime_press_and_drag_on_empty_area_scrubs(gtk):
    editor, o = retime(gtk)
    editor._begin(None, 44+400*.25, 150)
    assert not o.play_button.get_active()
    assert o.preview_slider.get_value() == tick(o, 25)
    editor._move(None, 40, 0)
    assert o.preview_slider.get_value() == tick(o, 35)
    editor._end(None, 40, 0)
    assert editor._drag is None and o.applied == []   # scrubbing never edits the curve


def test_retime_grabbing_the_playhead_does_not_jump(gtk):
    editor, o = retime(gtk)
    editor.update_playhead(50); o.preview_slider.set_value(0)
    editor._begin(None, 244+5, 5)                    # within GRAB of the line, on the pentagon
    assert o.preview_slider.get_value() == tick(o, 50)


def test_nearest_speed_handle_and_node_win_when_hit_areas_overlap(gtk):
    from timelapse_maker.retime import RetimeNode, handle
    nodes = (RetimeNode(0), RetimeNode(.48), RetimeNode(.5, 1, 'linked'), RetimeNode(.52), RetimeNode(1))
    editor, _ = retime(gtk, nodes)
    editor.selected = 2
    for side in ('in', 'out'):
        point = editor._xy(*handle(nodes, 2, side))
        assert editor._hit(*point)[:2] == (2, side)
    for index in (1, 2, 3):
        centre = editor._xy(nodes[index].position, 0)
        assert editor._hit(*centre)[:2] == (index, None)


def test_retime_node_drag_snaps_to_playhead(gtk):
    from timelapse_maker.retime import RetimeNode
    editor, o = retime(gtk, (RetimeNode(0), RetimeNode(.2), RetimeNode(1)))
    editor.update_playhead(50)
    x, y = editor._xy(.2, 0)
    editor._begin(None, x, y); assert editor.selected == 1
    editor._move(None, 244-4-x, 0)
    assert editor._snapped and editor.nodes[1].position == pytest.approx(.5)
    draws(editor, editor._draw)
    editor._end(None, 244-4-x, 0)
    assert not editor._snapped and o.applied[-1].retime_nodes[1].position == pytest.approx(.5)


def test_retime_add_node_at_playhead_keeps_curve_speed(gtk):
    editor, o = retime(gtk)
    editor.update_playhead(30)
    editor._add()
    nodes = o.applied[-1].retime_nodes
    assert [n.position for n in nodes] == pytest.approx([0, .3, 1]) and nodes[1].speed == pytest.approx(1)


def test_retime_readout(gtk):
    editor, _ = retime(gtk)
    assert editor.readout() == ''
    editor.update_playhead(50)
    assert editor.readout() == 'Frame 51 · 1.00×'


def test_keyboard_steps_the_preview(gtk):
    from gi.repository import Gdk
    from timelapse_maker.retime_ui import step_slider
    editor, o = retime(gtk)
    assert editor.graph.get_focusable()
    upper = o.preview_slider.get_adjustment().get_upper()
    assert step_slider(o, Gdk.KEY_Right, 0) and o.preview_slider.get_value() == 1
    assert step_slider(o, Gdk.KEY_Right, Gdk.ModifierType.SHIFT_MASK) and o.preview_slider.get_value() == 11
    assert step_slider(o, Gdk.KEY_Left, 0) and o.preview_slider.get_value() == 10
    assert step_slider(o, Gdk.KEY_End, 0) and o.preview_slider.get_value() == upper
    assert step_slider(o, Gdk.KEY_Right, 0) and o.preview_slider.get_value() == upper
    assert step_slider(o, Gdk.KEY_Home, 0) and o.preview_slider.get_value() == 0
    assert step_slider(o, Gdk.KEY_Left, Gdk.ModifierType.SHIFT_MASK) and o.preview_slider.get_value() == 0
    assert not step_slider(o, Gdk.KEY_a, 0) and not o.play_button.get_active()


def test_deflicker_playhead_on_cut_frame_draws_at_source_position(gtk):
    editor, _ = deflicker(gtk, trim_cuts=((40, 60),))
    editor.update_playhead(50)
    assert editor._source_x(50) == pytest.approx(216) and editor._near_playhead(220)
    assert editor.graph.get_focusable()
    draws(editor, editor._draw_graph)


def test_deflicker_press_and_drag_scrub_skipping_cut_frames(gtk):
    editor, o = deflicker(gtk, trim_cuts=((40, 60),))
    editor._graph_begin(None, 216, 50)               # source 50 is cut: next kept frame (kept index 40)
    assert not o.play_button.get_active() and o.preview_slider.get_value() == tick(o, 40)
    editor._graph_move(None, 80, 0)                  # kept axis (81 frames, 5 px each): kept index 56
    assert o.preview_slider.get_value() == tick(o, 56)
    editor._graph_end(None, 80, 0)
    assert editor._scrub is None


def test_deflicker_readout_and_marks(gtk):
    editor, _ = deflicker(gtk, deflicker_enabled=True)
    editor.graph_points = tuple((i, 1+i/100, 1+i/100+.1, 1.0) for i in range(0, 101, 10))
    editor.update_playhead(52)
    assert editor.readout() == 'Frame 53 · 1.50 EV · +0.10 EV'
    draws(editor, editor._draw_graph)
    from dataclasses import replace
    editor.settings = replace(editor.settings, deflicker_enabled=False)
    assert editor.readout() == 'Frame 53 · 1.50 EV'


def alpha_at(widget, draw, width, x, y):
    import cairo
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, H)
    draw(None, cairo.Context(surface), width, H); surface.flush()
    return surface.get_data()[y * surface.get_stride() + x * 4 + 3]


def test_trim_cuts_are_one_line_on_the_kept_axis_of_every_graph(gtk):
    # Cut source 40..59 of 101: 81 kept frames, the cut is one Amber line between kept frames 39 and 40.
    from timelapse_maker.ramp_ui import RampEditor
    from timelapse_maker.stabilize_graph import StabilizeGraph
    editor, o = deflicker(gtk, trim_cuts=((40, 60),))
    editor.graph_points = tuple((i, 1+i/100, 1+i/100, 1.0) for i in range(0, 101, 10))
    assert editor._source_x(60) == pytest.approx(216) and editor._source_x(50) == editor._source_x(60)
    assert alpha_at(editor, editor._draw_graph, 432, 213, 40) > 100      # 16 + 5·39.5
    assert alpha_at(editor, editor._draw_graph, 432, 240, 40) == 0       # kept frames are not dimmed
    ramp = RampEditor(lambda patch: None, o); ramp.sync(editor.settings)
    ramp.set_points((i, 1+i/100, 1+i/100) for i in range(0, 101, 10))
    assert alpha_at(ramp, ramp._draw, 432, 213, 40) > 100
    assert alpha_at(ramp, ramp._draw, 432, 240, 40) == 0
    graph = StabilizeGraph(o); graph.get_width = lambda: 428; graph.get_height = lambda: H
    graph.set_data([(i, 0., 0., 0., 0., True) for i in range(0, 101, 10)], first=0, count=101)
    assert graph._index(28 + 4.8 * 40) == 60                             # kept frame 40 is source 60
    assert alpha_at(graph, graph._draw, 428, 217, 30) > 100              # 28 + 4.8·39.5
    assert alpha_at(graph, graph._draw, 428, 240, 30) == 0
    retime_editor, _ = retime(gtk, trim_cuts=((40, 60),))
    assert alpha_at(retime_editor, retime_editor._draw, W, 241, 100) > alpha_at(retime_editor, retime_editor._draw, W, 144, 100)


def test_exposure_ramp_nodes_add_drag_nudge_delete_and_seek(gtk):
    from dataclasses import replace
    from timelapse_maker.engine import RenderSettings
    from timelapse_maker.ramp_ui import RampEditor
    from gi.repository import Gdk
    settings = RenderSettings(ramp_enabled=True, trim_cuts=((40, 60),)); o = owner(gtk, settings, sequence())
    patches = []
    ramp = RampEditor(lambda patch: (patches.append(patch), ramp.sync(replace(ramp.settings, **patch))), o)
    ramp.graph.get_width = lambda: 432; ramp.graph.get_height = lambda: H
    ramp.sync(settings); ramp.set_points((i, 1+i/100, 1+i/100) for i in range(0, 101, 10))
    alpha_at(ramp, ramp._draw, 432, 0, 0)                                # lays out the EV scale
    ramp._add(30)                                                        # starts on the ramp: nothing jumps
    assert patches[-1] == {'ramp_nodes': ((30, 0.),)} and ramp.selected == 30
    x, y = ramp._node_xy(30, 0.)
    assert x == pytest.approx(16 + 5*30)
    ramp._begin(None, x, y)                                              # picks the node and shows its frame
    assert o.preview_slider.get_value() == tick(o, 30)
    ramp._move(None, 0, -20); ramp._end(None, 0, -20)                    # one undo step per drag
    delta = ramp.settings.ramp_nodes[0][1]
    assert len(patches) == 2 and delta == pytest.approx(20 / ramp._scale, abs=1e-3) and delta > 0
    ramp._key(None, Gdk.KEY_Up, 0, 0)
    assert ramp.settings.ramp_nodes == ((30, round(delta + .1, 3)),)
    ramp.set_playhead(30); assert ramp.readout().endswith(f'node {delta + .1:+.2f} EV')
    x, y = ramp._node_xy(30, ramp.settings.ramp_nodes[0][1]); ramp._begin(None, x, y)
    ramp._move(None, 0, -150); first = ramp._draft
    alpha_at(ramp, ramp._draw, 432, 0, 0); ramp._move(None, 0, -150)      # a redraw mid-drag does not rescale
    assert ramp._draft == first and abs(first[0][1]) < 4
    ramp._end(None, 0, -150)
    assert ramp.graph.get_parent() is ramp.graph_panel and ramp.graph_panel.get_parent() is ramp
    assert ramp.add_button.get_sensitive() and ramp.delete_button.get_sensitive()   # toolbar over the graph
    ramp.delete_button.emit('clicked')
    assert ramp.settings.ramp_nodes == () and ramp.selected is None and not ramp.delete_button.get_sensitive()
    ramp.add_button.emit('clicked'); assert ramp.settings.ramp_nodes[0][0] == 30   # at the playhead
    ramp._key(None, Gdk.KEY_Delete, 0, 0)
    assert ramp.settings.ramp_nodes == () and ramp.selected is None
    ramp._begin(None, 16 + 5*50, 60); ramp._end(None, 0, 0)              # empty area seeks: kept frame 50
    assert o.preview_slider.get_value() == tick(o, 50)
    ramp.emit_patch(**RampEditor.DEFAULTS); assert ramp.settings.ramp_nodes == ()
    ramp.sync(replace(ramp.settings, ramp_enabled=False)); ramp.add_at_playhead()   # off: nodes are not edited
    assert ramp.settings.ramp_nodes == () and not ramp._editable()
    assert not ramp.add_button.get_sensitive() and not ramp.delete_button.get_sensitive()
