"""Transform Inspector editor against a light stand-in owner; pure maths and summaries need no display."""
from dataclasses import replace
from math import isclose
from types import SimpleNamespace

import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.inspector_ui import summaries
from timelapse_maker.timeline import edit_kinds, overridden_pieces
from timelapse_maker.transform_ui import NEUTRAL, clip_values, drag_values, piece_values, scrolled_values

CANVAS = (4000, 3000)
OVERRIDE = (1, .1, -.2, 1.5, 1.5, 12., True, False, True)


def test_drag_move_and_rotate_maths():
    start = dict(NEUTRAL)
    moved = drag_values(start, (100, 100), (500, -200), CANVAS)
    assert isclose(moved['x'], .1) and isclose(moved['y'], -.1) and moved['rotation'] == 0
    far = drag_values(start, (0, 0), (10 ** 6, 0), CANVAS)
    assert far['x'] == 2  # clamped to the model's limit
    # From right of the centre to below it: a quarter turn clockwise on screen (y down) is +90°.
    turned = drag_values(start, (3000, 1500), (2000, 2500), CANVAS, rotate=True)
    assert isclose(turned['rotation'], 90) and turned['x'] == 0
    # Around the moved centre (canvas centre + Position), and wrapped into ±180°.
    offset = drag_values({**start, 'x': .25, 'rotation': 170}, (4000, 1500), (3000, 2500), CANVAS, rotate=True)
    assert isclose(offset['rotation'], -100)


def test_scroll_zoom_keeps_ratio_and_limits():
    values = {**NEUTRAL, 'zoom_x': 2., 'zoom_y': 1.}
    out = scrolled_values(values, -1)
    assert isclose(out['zoom_x'], 2.2) and isclose(out['zoom_y'], 1.1)
    assert scrolled_values(values, 100)['zoom_y'] == .05


def test_values_from_settings():
    settings = RenderSettings(transform_enabled=True, transform_position=(.1, .2), transform_zoom=(2., 3.),
                              transform_rotation=5., transform_fill=True, transform_pieces=(OVERRIDE,))
    assert clip_values(settings) == dict(x=.1, y=.2, zoom_x=2., zoom_y=3., rotation=5., flip_horizontal=False,
                                         flip_vertical=False, fill=True)
    assert piece_values(settings, 1)['rotation'] == 12 and piece_values(settings, 0) is None


def test_edit_kinds_and_summary():
    assert 'transform' not in edit_kinds(RenderSettings(transform_enabled=True))   # neutral is not an edit
    assert 'transform' not in edit_kinds(RenderSettings(transform_rotation=3.))    # off
    assert 'transform' not in edit_kinds(RenderSettings(transform_enabled=True, transform_fill=True))
    on = RenderSettings(transform_enabled=True, transform_rotation=-3.5, transform_zoom=(1.2, 1.2),
                        transform_position=(.1, 0), transform_flip_horizontal=True)
    assert 'transform' in edit_kinds(on)
    assert summaries(on, 100)['transform'] == 'Moved · 1.20× · −3.5° · flip H'
    pieces = RenderSettings(transform_enabled=True, transform_pieces=(OVERRIDE,))
    assert 'transform' in edit_kinds(pieces) and summaries(pieces, 100)['transform'] == '1 piece'
    assert overridden_pieces(pieces) == {1} and overridden_pieces(replace(pieces, transform_enabled=False)) == set()
    assert summaries(RenderSettings(transform_enabled=True, transform_zoom=(2, 1)), 100)['transform'] == '2.00 × 1.00'
    # Level no longer reports flips; its angle comes from the horizon.
    assert summaries(RenderSettings(straighten_enabled=True, straighten_angle=2.), 100)['straighten'] == '2.0°'


@pytest.fixture
def gtk():
    import gi
    gi.require_version('Gtk', '4.0'); gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    return Gtk


def editor(gtk, pieces=3, piece=0, **values):
    """Owner records calls and applies them to the settings, then re-syncs the editor like the window."""
    from timelapse_maker.transform_ui import KEYS, TransformEditor
    o = SimpleNamespace(calls=[], settings=RenderSettings(transform_enabled=True, **values))

    def change(preview=False, **fields):
        o.calls.append(('clip', fields, preview)); o.settings = replace(o.settings, **fields); resync()

    def change_piece(index, values, preview=False):
        o.calls.append(('piece', index, values, preview))
        kept = tuple(p for p in o.settings.transform_pieces if p[0] != index)
        if values is not None: kept = tuple(sorted((*kept, (index, *(values[k] for k in KEYS)))))
        o.settings = replace(o.settings, transform_pieces=kept); resync()

    def resync(): e.set_context(None, o.settings, CANVAS, e.piece, pieces)
    o._change_transform, o._change_transform_piece = change, change_piece
    e = TransformEditor(o); e.set_context(None, o.settings, CANVAS, piece, pieces)
    return e, o


def test_pixel_fields_and_linked_zoom(gtk):
    e, o = editor(gtk, pieces=1, transform_position=(.25, -.5))
    assert e.fields['x'].get_value() == 1000 and e.fields['y'].get_value() == -1500
    assert e.fields['x'].get_adjustment().get_upper() == 8000   # ±2 canvas widths
    e.fields['x'].set_value(400)
    assert o.settings.transform_position == (.1, -.5) and o.calls[-1][2] is False
    e.fields['zoom_x'].set_value(1.5)
    assert o.settings.transform_zoom == (1.5, 1.5) and e.fields['zoom_y'].get_value() == 1.5
    e.link.set_active(False); e.fields['zoom_y'].set_value(2)
    assert o.settings.transform_zoom == (1.5, 2)
    e.fields['rotation'].set_value(-7.25); e.flips['flip_vertical'].set_active(True); e.fill.set_active(True)
    assert (o.settings.transform_rotation, o.settings.transform_flip_vertical, o.settings.transform_fill) == (-7.25, True, True)
    e.enabled.set_active(False)
    assert o.calls[-1] == ('clip', {'transform_enabled': False}, False) and not e.fields['x'].get_sensitive()


def test_cut_clip_edits_the_selected_piece_and_reset(gtk):
    e, o = editor(gtk, piece=1, transform_rotation=4.)
    assert e.scope == 'piece' and e.target.get_label() == "Piece 2 of 3 · uses the clip's values"
    e.fields['zoom_x'].set_value(2)          # the first edit copies the clip's values into the override
    kind, index, values, _ = o.calls[-1]
    assert (kind, index) == ('piece', 1) and values['rotation'] == 4 and values['zoom_y'] == 2
    assert o.settings.transform_zoom == (1, 1) and piece_values(o.settings, 1)['zoom_x'] == 2
    assert e.target.get_label() == 'Piece 2 of 3'
    e.fields['rotation'].set_value(9)        # later edits keep the override's own values
    assert piece_values(o.settings, 1)['zoom_x'] == 2 and piece_values(o.settings, 1)['rotation'] == 9
    e.reset.emit('clicked')
    assert o.calls[-1] == ('piece', 1, None, False) and o.settings.transform_pieces == ()


def test_uncut_clip_edits_the_clip_and_removed_frame_locks(gtk):
    e, o = editor(gtk, pieces=1)
    assert e.scope == 'clip' and e.target.get_label() == 'Whole clip'
    e.fields['rotation'].set_value(3); e.reset.emit('clicked')
    assert clip_values(o.settings) == NEUTRAL and o.settings.transform_enabled
    e, o = editor(gtk, transform_pieces=(OVERRIDE,))
    e.set_context(None, o.settings, CANVAS, 1, 3)   # the selected piece has its own values
    assert e.scope == 'piece' and e.fields['rotation'].get_value() == 12
    e.set_context(None, o.settings, CANVAS, None, 3)   # the playhead is on a removed frame: nothing to edit
    count = len(o.calls)
    assert not e.fields['x'].get_sensitive() and 'removed' in e.target.get_label()
    e.drag_begin(); e.drag_update((0, 0), (5, 5)); e.drag_end()
    assert len(o.calls) == count


def test_viewer_drag_is_one_step_and_scroll_zooms(gtk):
    e, o = editor(gtk, pieces=1)
    e.drag_begin(); e.drag_update((0, 0), (400, 300), False); e.drag_update((0, 0), (800, 600), False)
    assert [c[2] for c in o.calls] == [True, True]
    e.drag_end()
    assert o.calls[-1][2] is False and o.settings.transform_position == (.2, .2) and len(o.calls) == 3
    e.drag_begin(); e.drag_end()                     # a click changes nothing
    assert len(o.calls) == 3
    # Shift+drag turns around the image centre, which the drag above moved by (.2, .2) of the canvas.
    cx, cy = CANVAS[0] * .7, CANVAS[1] * .7
    e.drag_begin(); e.drag_update((cx + 1000, cy), (cx, cy + 1000), True); e.drag_end()
    assert isclose(o.settings.transform_rotation, 90)
    assert e.scroll_zoom(-1) and isclose(o.settings.transform_zoom[0], 1.1)
    o.settings = replace(o.settings, transform_enabled=False); e.set_context(None, o.settings, CANVAS, 0, 1)
    count = len(o.calls); e.drag_begin(); e.drag_update((0, 0), (5, 5), False); e.drag_end()
    assert not e.scroll_zoom(1) and len(o.calls) == count   # off: gestures do nothing


def test_level_angle_is_read_only(gtk):
    from timelapse_maker.project import Straighten
    from timelapse_maker.straighten import horizon_angle
    from timelapse_maker.straighten_ui import StraightenEditor
    owner = SimpleNamespace(_straighten=Straighten(True, straighten_angle=horizon_angle((0, 10, 1000, 36.186)), straighten_horizon=(0, 10, 1000, 36.186)),
                            preview_pixbuf=object(), active_ref='ref', _redraw_viewers=lambda: None)
    level = StraightenEditor(owner); level.sync()
    assert isinstance(level.angle, gtk.Label) and level.angle.get_label() == '−1.50°'
    assert not hasattr(level, 'flips') and not hasattr(level, 'rotation')
