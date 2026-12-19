"""Colour drift nodes: validation, project format 24, the curve, the graph data and the editor (docs/CLEANUP_TOOLS.md)."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from timelapse_maker.deflicker import (CHANNELS, GAIN3, HEADER, curve_key, ev_anchors, read_color_graph, write_curve)
from timelapse_maker.engine import RenderSettings, Sequence, render_settings_from_dict
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, load_project, save_project


def write_file(path, magic, record, rows):
    with open(path, 'wb') as f:
        f.write(HEADER.pack(magic, len(rows), record.size))
        for row in rows: f.write(record.pack(*row))
    return path


def rows_of(path):
    data = Path(path).read_bytes()
    return list(GAIN3.iter_unpack(data[HEADER.size:]))


@pytest.mark.parametrize('bad', [[[1]], [[-1, 1]], [[True, 1]], [[1, float('nan')]], [[1, 2.5]], [[1, '1']],
                                 [[1, 1], [1, 2]], [[4, 1], [1, 2]], [[i, 1] for i in range(1001)], 5])
def test_invalid_color_drift_nodes_are_rejected(bad):
    with pytest.raises(ValueError, match='Colour drift'):
        render_settings_from_dict({'color_drift_nodes': bad})


def test_color_drift_nodes_round_trip_and_format_23_loads_without_them(tmp_path):
    assert PROJECT_VERSION == 24
    root = tmp_path / 'a'; root.mkdir()
    frames = tuple(root / f'A{i:03}.png' for i in range(4))
    for frame in frames: frame.touch()
    ref = SequenceRef.of(Sequence(root, 'A', '.png', 0, 3, frames))
    session = ProjectSession(Project(selected_sequences=(ref,)).with_clips((ref,)))
    session.set_catalog((Sequence(root, 'A', '.png', 0, 3, frames),))
    apply_edit(session, {'clip': session.clip_id(ref),
                         'timing': {'color_drift_enabled': True, 'color_drift_nodes': [[1, -2], [3, .25]]}})
    settings = session.current.settings_for(ref)
    assert settings.color_drift_nodes == ((1, -2), (3, .25))
    path = tmp_path / 'job.tlmaker'
    save_project(session.current, path)
    assert load_project(path).settings_for(ref) == settings
    payload = json.loads(path.read_text())
    payload['version'] = 23
    for item in payload['timings']: item['timing'].pop('color_drift_nodes')
    payload['settings'].pop('color_drift_nodes')
    path.write_text(json.dumps(payload))
    assert load_project(path).settings_for(ref).color_drift_nodes == ()


def test_color_nodes_shift_the_balance_after_the_fit_and_leave_cut_rows_neutral(tmp_path):
    anchors = ev_anchors(((7, 1.),), 2, 11)                               # row 5 of source 2..12
    expected = [i / 5 if i <= 5 else (10 - i) / 5 for i in range(11)]
    channels = write_file(tmp_path / 'rgb', b'PTMRGB01', CHANNELS,
                          [(-6 + (.1 if i % 2 else -.1), -6., -6.2, 1) for i in range(11)])
    write_curve(tmp_path / 'plain', 11, channels=channels, color=(5, 1), cuts=((4, 6),))
    write_curve(tmp_path / 'nodes', 11, channels=channels, color=(5, 1), cuts=((4, 6),), color_nodes=anchors)
    for i, (a, b) in enumerate(zip(rows_of(tmp_path / 'plain'), rows_of(tmp_path / 'nodes'))):
        if 4 <= i < 6: assert b == (0, 0, 0); continue
        assert b[0] - a[0] == pytest.approx(expected[i] / 2) and b[2] - a[2] == pytest.approx(-expected[i] / 2)
        assert b[1] == a[1]                                               # brightness is untouched
    # Without Colour drift the nodes do nothing: a plain exposure curve.
    write_curve(tmp_path / 'off', 11, ramp=[0.] * 11, color_nodes=anchors)
    assert (tmp_path / 'off').read_bytes()[:8] == b'PTMEXPO1'
    # The graph shows red − blue, and the corrected trend without the nodes, so a drag can add them live.
    plain = read_color_graph(channels, tmp_path / 'plain')
    noded = read_color_graph(channels, tmp_path / 'nodes', anchors)
    assert plain[3][1] == pytest.approx(.1 + .2) and [p[2] for p in noded] == pytest.approx([p[2] for p in plain])
    assert noded[4][2] == noded[4][1]                                     # cut rows read as uncorrected
    assert plain[3][4] == (-5.9, -6., -6.2) and plain[4][5] == plain[4][4]   # each frame's RGB as measured and exported


def test_curve_key_changes_with_color_drift_nodes():
    assert curve_key(RenderSettings()) != curve_key(RenderSettings(color_drift_nodes=((3, .5),)))


@pytest.fixture
def gtk():
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:
        pytest.skip('requires a display')
    return Gtk


def test_color_drift_graph_nodes_add_drag_nudge_delete_reset(gtk):
    import cairo
    from gi.repository import Gdk
    from timelapse_maker.color_drift_ui import ColorDriftEditor
    from timelapse_maker.engine import TimingMap
    settings = RenderSettings(color_drift_enabled=True, trim_cuts=((40, 60),))
    seq = Sequence(Path('/nonexistent'), 'f', '.jpg', 1, 4, tuple(Path(f'/nonexistent/f{i:04}.jpg') for i in range(101)))
    timing = TimingMap(settings, seq.frame_count)
    o = SimpleNamespace(play_button=gtk.ToggleButton(active=True), _preview_timing=timing,
                        preview_slider=gtk.Scale.new_with_range(gtk.Orientation.HORIZONTAL, 0, timing.output_frames - 1, 1))
    patches = []
    editor = ColorDriftEditor(lambda patch: (patches.append(patch), editor.sync(replace(editor.settings, **patch))), o)
    editor.graph.get_width = lambda: 432; editor.graph.get_height = lambda: 200
    draw = lambda: editor._draw(None, cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 432, 200)), 432, 200)
    editor.sync(settings); editor.set_points((i, .1 + i / 1000, .1, 1., (-6 + i / 2000, -6., -6 - i / 2000), (-6., -6., -6.)) for i in range(0, 101, 10))
    assert editor.graph.get_parent() is editor.graph_panel and editor.graph_panel.get_parent() is editor
    draw()                                                                 # lays out the scale
    editor._add(30)
    assert patches[-1] == {'color_drift_nodes': ((30, 0.),)} and editor.selected == 30
    x, y = editor._node_xy(30, 0.)
    assert x == pytest.approx(16 + 5 * 30)
    editor._begin(None, x, y); editor._move(None, 0, -20); editor._end(None, 0, -20)   # one undo step per drag
    delta = editor.settings.color_drift_nodes[0][1]
    assert len(patches) == 2 and delta > 0
    editor._key(None, Gdk.KEY_Up, 0, 0)
    assert editor.settings.color_drift_nodes == ((30, round(delta + .05, 3)),)
    editor.set_playhead(30); assert editor.readout().endswith(f'node {delta + .05:+.2f}'); draw()
    assert editor.delete_button.get_sensitive()
    editor.delete_button.emit('clicked')
    assert editor.settings.color_drift_nodes == () and not editor.delete_button.get_sensitive()
    editor.add_button.emit('clicked'); assert editor.settings.color_drift_nodes[0][0] == 30   # at the playhead
    editor.reset.emit('clicked'); assert editor.settings.color_drift_nodes == ()
    editor.sync(replace(editor.settings, color_drift_enabled=False)); editor.add_at_playhead()
    assert editor.settings.color_drift_nodes == () and not editor.add_button.get_sensitive()


def test_color_drift_graph_scrubs_before_the_analysis(gtk):
    import cairo
    from timelapse_maker.color_drift_ui import ColorDriftEditor
    from timelapse_maker.engine import TimingMap
    settings = RenderSettings(color_drift_enabled=True)
    timing = TimingMap(settings, 101)
    o = SimpleNamespace(play_button=gtk.ToggleButton(active=True), _preview_timing=timing,
                        preview_slider=gtk.Scale.new_with_range(gtk.Orientation.HORIZONTAL, 0, timing.output_frames - 1, 1))
    editor = ColorDriftEditor(lambda patch: None, o)
    editor.graph.get_width = lambda: 432
    editor.sync(settings); editor.set_playhead(0)
    editor._draw(None, cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 432, 200)), 432, 200)   # empty state
    assert not editor.points and not editor._editable()
    editor._begin(None, 16 + 400 / 2, 60); editor._end(None, 0, 0)
    assert o.preview_slider.get_value() == pytest.approx(50, abs=1) and not o.play_button.get_active()
