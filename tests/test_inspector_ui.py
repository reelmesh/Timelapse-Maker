"""Edit page tool rail and Inspector: summaries are display-free; widget checks need a display."""
import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.inspector_ui import FRAME_TOOLS, TIME_TOOLS, TOOLS, summaries, shortcut_for
from timelapse_maker.timeline import EDIT_KINDS


def test_tools_table():
    from timelapse_maker.inspector_ui import WORKFLOW_GROUPS
    assert [group for group, _ in WORKFLOW_GROUPS] == [
        'Timing', 'Exposure & Colour', 'Optics & Geometry', 'Framing & Movement', 'Cleanup']
    assert [t[0] for t in TOOLS] == ['trim', 'retime', 'deflicker', 'ramp', 'color_drift', 'lens',
                                     'straighten', 'warp', 'stabilize', 'transform', 'crop', 'pan_zoom', 'denoise', 'spots']
    assert set(FRAME_TOOLS) | set(TIME_TOOLS) == set(EDIT_KINDS)
    assert shortcut_for('pan_zoom') == 'Z' and shortcut_for('deflicker') == 'D'
    assert [shortcut_for(t) for t in ('ramp', 'color_drift', 'denoise', 'spots', 'stabilize')] == list('EGQHK')
    assert len({tool[4] for tool in TOOLS}) == len(TOOLS)  # one key per tool


def test_summaries_default_settings():
    result = summaries(RenderSettings(), 1000)
    assert set(result) == set(EDIT_KINDS)
    assert result.pop('trim') == 'Full clip'
    assert set(result.values()) == {'Off'}


def test_summaries_edited_settings():
    settings = RenderSettings(
        crop_enabled=True, crop_x=1024, crop_y=162, crop_width=2540, crop_height=2260,
        straighten_enabled=True, straighten_angle=-1.6,
        pan_zoom_enabled=True, pan_zoom_start=(0, 0, 400, 300), pan_zoom_end=(100, 100, 200, 150),
        warp_enabled=True, warp_points=((.25, .25, .01, 0), (.5, .5, 0, .01), (.75, .75, .01, .01)),
        lens_manual_enabled=True, lens_manual_amount=-.12,
        trim_start=12, trim_end=987, hold_seconds=1.0,
        retime_enabled=True, retime_speed=1.5,
        deflicker_enabled=True)
    result = summaries(settings, 1000)
    assert result == {
        'crop': '2540 × 2260 at 1024, 162',
        'straighten': '−1.6°',
        'transform': 'Off',
        'pan_zoom': 'Ease in-out',
        'warp': '4 × 4 mesh · 3 points',
        'lens': 'Manual −12 %',
        'trim': 'Frames 13–988 · hold 1 s',
        'retime': '1.5×',
        'deflicker': 'Strength 70 % · 25 frames',
        'ramp': 'Off', 'color_drift': 'Off', 'spots': 'Off', 'stabilize': 'Off', 'denoise': 'Off',
    }
    assert summaries(RenderSettings(retime_enabled=True, retime_preset='ease_in'), None)['retime'] == 'Ease In'
    assert summaries(RenderSettings(trim_end=500), 1000)['trim'] == 'Frames 1–501'
    cleanup = summaries(RenderSettings(
        ramp_enabled=True, color_drift_enabled=True, color_drift_strength=.5, spots_enabled=True,
        spots=((10., 20., 4.),), stabilize_enabled=True, stabilize_smoothing=45, stabilize_fill=False,
        denoise_enabled=True, denoise_frames=5), None)
    assert {k: cleanup[k] for k in ('ramp', 'color_drift', 'spots', 'stabilize', 'denoise')} == {
        'ramp': '31 frames', 'color_drift': 'Strength 50 % · 25 frames', 'spots': '1 spot',
        'stabilize': 'Smooth · 45 frames', 'denoise': '5 frames · strength 50 %'}
    assert summaries(RenderSettings(stabilize_enabled=True), None)['stabilize'] == 'Lock · zoom to fill'


@pytest.fixture
def gtk():
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    return Gtk


def test_rail_selection_semantics(gtk):
    from timelapse_maker.inspector_ui import ToolRail
    calls = []
    rail = ToolRail(calls.append)
    assert rail.active == 'crop' and calls == []
    rail.set_active('warp')
    assert rail.active == 'warp' and calls == []
    rail.buttons['retime'].set_active(True)  # as a user click
    assert rail.active == 'retime' and calls == ['retime']
    assert sum(b.get_active() for b in rail.buttons.values()) == 1
    assert list(rail.buttons) == [row[0] for row in TOOLS]
    assert 'blade' not in rail.buttons
    assert rail.buttons['crop'].get_tooltip_text().startswith('Crop: drag on the Source image')
    rail.show_tools({'trim', 'crop'})
    rail.set_active('lens')
    assert rail.active == 'lens' and not rail.buttons['lens'].get_visible()
    assert [key for key, button in rail.buttons.items() if button.get_visible()] == ['trim', 'crop']
    assert rail.buttons['trim'].has_css_class('fam-time') and rail.buttons['crop'].has_css_class('fam-frame')


def test_rail_applied_dots(gtk):
    from timelapse_maker.inspector_ui import ToolRail
    rail = ToolRail(lambda _t: None)
    rail.set_applied({'crop', 'deflicker'})
    assert {k for k, dot in rail._dots.items() if dot.get_visible()} == {'crop', 'deflicker'}
    rail.set_applied(())
    assert not any(dot.get_visible() for dot in rail._dots.values())


def test_inspector_bodies_and_independent_rows(gtk):
    from timelapse_maker.inspector_ui import Inspector
    calls = []
    inspector = Inspector(calls.append)
    assert list(inspector.rows) == [tool[0] for tool in TOOLS]
    old_parent = gtk.Box()
    body = gtk.Label(label='crop editor')
    old_parent.append(body)
    inspector.set_body('crop', body)
    assert body.get_parent() is inspector.body_slot('crop') and old_parent.get_first_child() is None
    replacement = gtk.Label()
    inspector.set_body('crop', replacement)
    assert body.get_parent() is None and replacement.get_parent() is inspector.body_slot('crop')
    assert inspector.take_body('crop') is replacement and replacement.get_parent() is None
    assert inspector.take_body('crop') is None

    toggles = []
    inspector.on_toggle = lambda kind, opened: toggles.append((kind, opened))
    inspector.set_active('warp')
    assert inspector.expanded == ('warp',) and calls == [] and toggles == [('warp', True)]
    inspector.rows['trim'].header.emit('clicked')               # a second row opens; the first stays open
    assert calls == ['trim'] and inspector.active == 'trim' and inspector.expanded == ('trim', 'warp')
    assert inspector.rows['trim'].has_css_class('active') and not inspector.rows['warp'].has_css_class('active')
    inspector.rows['warp'].header.emit('clicked')               # clicking an open header closes it
    assert inspector.expanded == ('trim',) and calls == ['trim'] and toggles[-1] == ('warp', False)
    assert not inspector.rows['warp'].has_css_class('expanded')
    inspector.rows['trim'].header.emit('clicked')               # closing the active row leaves nothing open
    assert inspector.expanded == () and inspector.active == 'trim'
    inspector.set_active('trim')                                # re-syncing the same tool keeps it closed
    assert inspector.expanded == ()
    inspector.open('trim'); assert inspector.expanded == ('trim',)   # the rail opens it explicitly
    inspector.set_active('crop'); assert inspector.expanded == ('trim', 'crop')   # a new tool's row opens

    inspector.set_summaries({'crop': '10 × 10 at 0, 0'}, {'crop'})
    assert inspector.rows['crop'].summary.get_label() == '10 × 10 at 0, 0'
    assert inspector.rows['crop'].dot.get_visible() and not inspector.rows['lens'].dot.get_visible()
    inspector.set_clip('P1270764', '999 frames', None)
    assert inspector.clip_name.get_label() == 'P1270764' and not inspector.thumbnail.get_visible()


def test_bind_switch_mirrors_enable_checkbox(gtk):
    from timelapse_maker.inspector_ui import Inspector
    Gtk = gtk if hasattr(gtk, 'CheckButton') else __import__('gi.repository.Gtk', fromlist=['Gtk'])
    inspector = Inspector(lambda _tool: None)
    check = Gtk.CheckButton(label='Apply crop')
    switch = inspector.bind_switch('crop', check)
    assert not check.get_visible() and not switch.get_active()
    switch.set_active(True)
    assert check.get_active()
    check.set_active(False)
    assert not switch.get_active()
    check.set_sensitive(False)
    assert not switch.get_sensitive()


def test_row_switch_then_reset_at_the_far_right(gtk):
    from timelapse_maker.inspector_ui import Inspector
    Gtk = gtk if hasattr(gtk, 'CheckButton') else __import__('gi.repository.Gtk', fromlist=['Gtk'])
    inspector = Inspector(lambda _tool: None)
    resets = []
    inspector.on_reset = resets.append
    switch = inspector.bind_switch('crop', Gtk.CheckButton(label='Apply crop'))
    row = inspector.rows['crop']
    order = []
    child = row.top.get_first_child()
    while child is not None:
        order.append(child); child = child.get_next_sibling()
    assert order == [row.header, switch, row.reset]
    assert [inspector.rows['trim'].top.get_first_child(), inspector.rows['trim'].top.get_last_child()] == \
        [inspector.rows['trim'].header, inspector.rows['trim'].reset]   # no switch: Reset still ends the row
    assert row.reset.get_tooltip_text() == 'Reset Crop'
    row.reset.emit('clicked')
    assert resets == ['crop']


def test_summaries_neutral_but_enabled():
    from dataclasses import replace
    result = summaries(replace(RenderSettings(), straighten_enabled=True, stabilize_enabled=False), 100)
    assert result['straighten'] == 'On · no change' and result['stabilize'] == 'Off'
