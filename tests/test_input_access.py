"""Focus, invalid drafts and keyboard alternatives. No media or native worker required."""
import pytest

from timelapse_maker.spin_drag import Gdk, Gtk, NumberControls, starts_typing
from test_shortcut_bindings import editor


CTRL = Gdk.ModifierType.CONTROL_MASK
SHIFT = Gdk.ModifierType.SHIFT_MASK
DISPLAY = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_nonprinting_keys_do_not_begin_a_text_edit():
    for key in (Gdk.KEY_Escape, Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
        assert not starts_typing(key, 0)
    for key, state in ((Gdk.KEY_1, 0), (Gdk.KEY_KP_1, 0), (Gdk.KEY_period, 0), (Gdk.KEY_BackSpace, 0),
                       (Gdk.KEY_Delete, 0), (Gdk.KEY_v, CTRL), (Gdk.KEY_x, CTRL), (Gdk.KEY_Insert, SHIFT)):
        assert starts_typing(key, state)
    assert not starts_typing(Gdk.KEY_z, CTRL)
    assert not starts_typing(Gdk.KEY_3, Gdk.ModifierType.ALT_MASK)


def test_first_digit_and_clipboard_input_win_over_rebound_commands(editor, monkeypatch):
    w, controls, keys = editor, editor._number_controls, editor._shortcuts
    keys.bindings = keys.bindings.rebind('commands', ('9', '<Primary>v', '<Primary>x', '<Shift>Insert'))
    calls = []
    monkeypatch.setattr(keys, 'activate', lambda name, *_: calls.append(name) or True)
    for field in (w.input_fps, w.crop_width):
        monkeypatch.setattr(w, 'get_focus', lambda: field.get_first_child())
        assert keys.context()[0] == 'number'
        for key in (Gdk.KEY_Escape, Gdk.KEY_Return, Gdk.KEY_Tab):
            assert not controls._key(None, key, 0, 0)
            assert controls.active is None
        for key, state in ((Gdk.KEY_9, 0), (Gdk.KEY_v, CTRL), (Gdk.KEY_x, CTRL), (Gdk.KEY_Insert, SHIFT)):
            assert not keys._priority(None, key, 0, state)
            assert not controls._key(None, key, 0, state)
            assert controls.active.owner == 'typing'
            assert not w._window_key(None, key, 0, state)
            controls._finish()
    assert not calls
    assert keys._priority(None, Gdk.KEY_z, 0, CTRL) and calls == ['undo']
    monkeypatch.setattr(w, 'get_focus', lambda: None)
    assert w._window_key(None, Gdk.KEY_9, 0, 0) and calls[-1] == 'commands'


def _wheel(widget):
    return next(c for c in widget.observe_controllers() if isinstance(c, Gtk.EventControllerScroll)
                and c.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE)


@DISPLAY
def test_scroll_and_drag_cannot_clamp_an_invalid_integer_entry(monkeypatch):
    w = Gtk.Window()
    entry = Gtk.Entry()
    w.set_child(entry)
    controls = NumberControls(w)
    controls.bind(entry, 'Output width', entry=(2, 32768, 1, 0))
    wheel, drag = _wheel(entry), controls.primary
    activated, states = [], []
    entry.connect('activate', lambda widget: activated.append(widget.get_text()))
    monkeypatch.setattr(w, 'get_focus', lambda: entry.get_first_child())
    monkeypatch.setattr(w, 'pick', lambda *_: entry)
    monkeypatch.setattr(drag, 'set_state', states.append)
    monkeypatch.setattr(wheel, 'get_current_event_state', lambda: Gdk.ModifierType(0))
    try:
        for draft in ('', '1', '32769', '2.5', '4e2', 'NaN'):
            entry.set_text(draft)
            assert not wheel.emit('scroll', 0., -1.)
            drag.emit('drag-begin', 0., 0.)
            drag.emit('drag-update', 20., 0.)
            drag.emit('drag-end', 20., 0.)
            assert states[-1] == Gtk.EventSequenceState.DENIED and entry.get_text() == draft
            assert not activated
        entry.set_text('320')
        assert wheel.emit('scroll', 0., -1.) and activated == ['321']
    finally:
        w.destroy()


@DISPLAY
def test_slider_popup_keeps_focus_and_reports_invalid_values(monkeypatch, recwarn):
    from test_relink_ui import settle
    w = Gtk.Window(default_width=320, default_height=150)
    slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0., 100., 1.)
    slider.set_value(40)
    w.set_child(slider)
    controls = NumberControls(w)
    controls.bind(slider, 'Strength percent', 50, digits=0)
    try:
        w.present()
        settle()
        controls._type(slider)
        settle()
        popup = slider.get_last_child()
        assert isinstance(popup, Gtk.Popover) and popup.get_mapped()
        entry = popup.get_child().get_first_child()
        assert isinstance(entry, Gtk.Entry)
        monkeypatch.setattr(w, 'get_focus', lambda: entry.get_first_child())
        assert not _wheel(slider).emit('scroll', 0., -1.)
        announcements = []
        if hasattr(entry, 'announce'):
            monkeypatch.setattr(entry, 'announce', lambda text, _priority: announcements.append(text))
        entry.set_text('101')
        entry.emit('activate')
        assert slider.get_value() == 40 and entry.has_css_class('error')
        assert not any('g_value_get_int' in str(warning.message) for warning in recwarn)
        assert 'Value unchanged' in entry.get_tooltip_text() and '0 and 100' in entry.get_tooltip_text()
        if hasattr(entry, 'announce'):
            assert announcements == [entry.get_tooltip_text()]
        entry.set_text('52')
        assert not entry.has_css_class('error') and 'unchanged' not in entry.get_tooltip_text()
        entry.emit('activate')
        settle()
        assert slider.get_value() == 52 and not popup.get_mapped()
    finally:
        w.destroy()
        settle()


def test_palette_and_graph_keys_share_disabled_reasons(editor, monkeypatch):
    from timelapse_maker.shortcuts_ui import build_command_palette
    from test_relink_ui import settle
    w, graph = editor, editor.ramp_editor
    keys = w._shortcuts
    monkeypatch.setattr(w.workspace, 'get_visible_child_name', lambda: 'Timing')
    monkeypatch.setattr(w, 'get_focus', lambda: graph.graph)
    monkeypatch.setattr(graph, '_editable', lambda: False)
    notices = []
    monkeypatch.setattr(w, '_toast', notices.append)
    context = keys.context()
    reason = keys.unavailable('graph-add', context)
    assert 'Exposure ramp' in reason
    assert w._window_key(None, Gdk.KEY_n, 0, 0) and notices == [reason]
    dialog = build_command_palette(w, context)
    dialog.present(w)
    try:
        settle()
        assert not dialog.rows['graph-add'].get_sensitive()
    finally:
        dialog.force_close()
        settle()
    monkeypatch.setattr(graph, '_editable', lambda: True)
    assert not keys.unavailable('graph-add', context)
    assert 'Select a node' in keys.unavailable('graph-delete', context)
    assert 'Select a node' in keys.unavailable('graph-up', context)
    assert 'Analyze' in keys.unavailable('graph-add', ('graph', w.stabilize_graph))
    assert 'no editable nodes' in keys.unavailable('graph-add', ('graph', w.deflicker_editor))


def test_marker_action_and_rebound_pan_key_reach_accessibility_properties(editor, monkeypatch):
    w, controller = editor, editor._shortcuts
    marker, area = w.timeline_editor.marker_button, w.output_area
    details = {}
    for widget in (marker, area):
        monkeypatch.setattr(widget, 'update_property',
                            lambda props, values, target=widget: details.update({target: dict(zip(props, values))}))
    marker.add_css_class('on-marker')
    controller.marker_hint(w.timeline_editor)
    assert details[marker][Gtk.AccessibleProperty.LABEL] == 'Remove marker'
    assert details[marker][Gtk.AccessibleProperty.DESCRIPTION] == marker.get_tooltip_text()
    controller.bindings = controller.bindings.rebind('pan-left', ('F12',))
    controller.viewer_hint(area, force=True)
    assert 'F12' in details[area][Gtk.AccessibleProperty.DESCRIPTION]
