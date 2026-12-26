"""Middle-drag scrubbing of numeric fields; the widget check needs a display."""
import pytest

from timelapse_maker.spin_drag import PIXELS_PER_STEP, dragged_value

PX = PIXELS_PER_STEP


def drag(start, dx, step=1, digits=0, lower=-1000, upper=1000, **mods):
    return dragged_value(start, dx, step=step, digits=digits, lower=lower, upper=upper, **mods)


def test_plain_fine_coarse_and_negative():
    assert drag(10, 5 * PX) == 15
    assert drag(10, 5 * PX + PX - 1) == 15          # partial steps do not count
    assert drag(10, -5 * PX) == 5
    assert drag(10, -(PX - 1)) == 10                # truncates toward zero, no jump on press
    assert drag(1.0, 5 * PX, step=.1, digits=2, fine=True) == pytest.approx(1.05)
    assert drag(10, 5 * PX, coarse=True) == 60


def test_rounding_and_display_resolution():
    assert drag(.1, 3 * PX, step=.1, digits=1) == .4             # not 0.30000000000000004 + .1
    assert drag(0, 7 * PX, step=.05, digits=2) == .35
    assert drag(.35, -3 * PX, step=.05, digits=2) == .2
    assert drag(0, 3 * PX, step=.05, digits=2, fine=True) == .03  # fine stops at what the field shows
    assert drag(0, 3 * PX, step=0, digits=1) == .3


def test_clamps_both_ends():
    assert drag(5, 100 * PX, lower=0, upper=10) == 10
    assert drag(5, -100 * PX, lower=0, upper=10) == 0


@pytest.fixture
def gtk():
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    return Gtk


def test_gtk_drag_scrubs_only_spin_buttons(gtk):
    from timelapse_maker.spin_drag import install
    window, box = gtk.Window(), gtk.Box()
    spin, label = gtk.SpinButton.new_with_range(0, 100, 1), gtk.Label(label='x')
    box.append(label); box.append(spin); window.set_child(box)
    calls = []
    gesture = install(window, lambda: calls.append('begin'), lambda: calls.append('end'))
    assert gesture in list(window.observe_controllers())
    states = []
    gesture.set_state = states.append                # no real event sequence in a unit test
    text = spin.get_first_child()                    # the inner Gtk.Text a real pick lands on
    assert isinstance(text, gtk.Text)
    before = text.get_cursor()

    window.pick = lambda *_: label
    gesture.emit('drag-begin', 1.0, 1.0)
    gesture.emit('drag-update', 40.0, 0.0)
    gesture.emit('drag-end', 40.0, 0.0)
    assert states == [gtk.EventSequenceState.DENIED] and calls == [] and spin.get_value() == 0

    spin.set_value(20)
    window.pick = lambda *_: text
    gesture.emit('drag-begin', 1.0, 1.0)
    assert states[-1] == gtk.EventSequenceState.CLAIMED and calls == ['begin']
    assert text.get_cursor().get_name() == 'ew-resize'
    gesture.emit('drag-update', 3.0 * PX, 0.0)
    assert spin.get_value() == 23
    gesture.emit('drag-update', -100.0 * PX, 0.0)
    assert spin.get_value() == 0
    gesture.emit('cancel', None)
    gesture.emit('drag-end', 0.0, 0.0)               # end after cancel must not end twice
    assert calls == ['begin', 'end'] and text.get_cursor() == before


def test_cancelled_and_round_trip_gestures_preserve_limited_undo_and_redo():
    from timelapse_maker.operations import ConflictError, ProjectSession
    from timelapse_maker.project import Project

    a, b, c, d = (Project(output_folder=name) for name in ('a', 'b', 'c', 'd'))
    session = ProjectSession(a, max_history=2)
    session.commit(b)
    session.commit(c)
    session.begin_group()
    session.commit(d)  # temporary edit displaces A from the two-entry undo stack
    revision = session.revision
    with pytest.raises(ConflictError):
        session.cancel_group(expected_revision=revision - 1)
    assert session.current == d
    assert session.cancel_group(expected_revision=revision) == c and session.revision == revision + 1
    assert session.undo() == b
    for cancelled in (True, False):
        session.begin_group()
        for index in range(100):
            session.commit(Project(output_folder=f'frame-{index}'))
        if cancelled:
            assert session.cancel_group() == b
        else:
            session.commit(b)
            session.end_group()
        assert session.current == b
        assert session.history_target('redo') == c and session.history_target('undo') == a
    assert session.redo() == c and session.undo() == b and session.undo() == a
    assert not session.can_undo


def test_primary_drag_escape_and_double_click_do_not_fight_text_selection(gtk):
    from gi.repository import Gdk
    from timelapse_maker.spin_drag import NumberControls

    window, box = gtk.Window(), gtk.Box()
    spin = gtk.SpinButton.new_with_range(0, 100, 1)
    spin.set_value(10)
    label = gtk.Label(label='Angle', mnemonic_widget=spin)
    box.append(label)
    box.append(spin)
    window.set_child(box)
    controls = NumberControls(window)
    controls.bind(spin, 'Angle in degrees', 5)
    drag = controls.primary
    states = []
    drag.set_state = controls.click.set_state = states.append
    window.pick = lambda *_: spin.get_first_child()
    window.get_focus = lambda: spin.get_first_child()
    drag.emit('drag-begin', 0., 0.)
    drag.emit('drag-update', 6. * PX, 0.)
    assert spin.get_value() == 16
    assert controls.keys.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
    drag.emit('drag-update', 12. * PX, 0.)
    drag.emit('drag-end', 12. * PX, 0.)
    assert spin.get_value() == 10 and controls.active is None
    controls.click.emit('pressed', 2, 1., 1.)
    assert controls.active.owner == 'typing'
    drag.emit('drag-begin', 0., 0.)
    assert states[-1] == gtk.EventSequenceState.DENIED
    drag.emit('drag-update', 20. * PX, 0.)
    assert spin.get_value() == 10
    spin.set_text('1030')
    controls.keys.emit('key-pressed', Gdk.KEY_Return, 0, Gdk.ModifierType(0))
    assert spin.get_value() == 10  # out-of-range entry never applies a clamped edit
    for key, modifier in ((Gdk.KEY_v, Gdk.ModifierType.CONTROL_MASK),
                          (Gdk.KEY_x, Gdk.ModifierType.CONTROL_MASK),
                          (Gdk.KEY_Insert, Gdk.ModifierType.SHIFT_MASK)):
        text = spin.get_text()
        assert not controls.keys.emit('key-pressed', key, 0, modifier)
        assert controls.active.owner == 'typing'
        spin.set_text('invalid')
        assert controls.keys.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
        assert spin.get_text() == text and spin.get_value() == 10
    window.pick = lambda *_: label
    controls.click.emit('pressed', 2, 1., 1.)
    assert spin.get_value() == 5
    window.destroy()


def test_scroll_changes_only_the_focused_field(gtk):
    from gi.repository import Gdk
    from timelapse_maker.spin_drag import NumberControls

    window = gtk.Window()
    field = gtk.SpinButton.new_with_range(0, 100, .1)
    field.set_digits(2)
    window.set_child(field)
    controls = NumberControls(window)
    controls.bind(field, 'Angle', 0)
    wheel, = [c for c in field.observe_controllers() if isinstance(c, gtk.EventControllerScroll)
              and c.get_propagation_phase() == gtk.PropagationPhase.CAPTURE]
    window.get_focus = lambda: None
    assert not wheel.emit('scroll', 0., -1.) and field.get_value() == 0
    window.get_focus = lambda: field.get_first_child()
    wheel.get_current_event_state = lambda: Gdk.ModifierType.SHIFT_MASK
    assert wheel.emit('scroll', 0., -1.) and field.get_value() == pytest.approx(.01)
    wheel.get_current_event_state = lambda: Gdk.ModifierType.CONTROL_MASK
    assert wheel.emit('scroll', 0., -1.) and field.get_value() == pytest.approx(1.01)
    window.destroy()


def test_one_slider_gesture_is_one_session_edit_even_after_100_updates(gtk):
    from types import SimpleNamespace
    from timelapse_maker.operations import ProjectSession
    from timelapse_maker.project import Project
    from timelapse_maker.spin_drag import NumberControls

    window = gtk.Window()
    window.history = ProjectSession(Project(output_folder='0'))
    slider = gtk.Scale.new_with_range(gtk.Orientation.HORIZONTAL, 0, 100, 1)
    slider.connect('value-changed', lambda w: window.history.commit(Project(output_folder=f'{w.get_value():g}')))
    window.set_child(slider)
    controls = NumberControls(window, editor=True)
    controls.bind(slider, 'Strength percent', 50, digits=0)
    drag, = [c for c in slider.observe_controllers() if isinstance(c, gtk.GestureDrag)
             and c.get_propagation_phase() == gtk.PropagationPhase.CAPTURE]
    drag.set_state = lambda *_: None
    slider.get_range_rect = lambda: SimpleNamespace(x=0, width=420)
    slider.get_slider_range = lambda: (0, 20)
    drag.emit('drag-begin', 10., 0.)
    for index in range(1, 101):
        drag.emit('drag-update', 4. * index, 0.)
    drag.emit('drag-end', 400., 0.)
    session = window.history
    assert session.revision == 100 and session.current.output_folder == '100'
    assert session.undo().output_folder == '0' and not session.can_undo
    assert session.redo().output_folder == '100'
    # A late cancel after opening another project cannot restore controls from the old session.
    window._apply_project = lambda *_: pytest.fail('restored a stale interaction')
    drag.emit('drag-begin', 10., 0.)
    window.history = ProjectSession(Project(output_folder='new'))
    drag.emit('drag-update', -40., 0.)
    drag.emit('cancel', None)
    assert window.history.current.output_folder == 'new' and not window.history.can_undo
    window.destroy()


def test_editor_binds_crop_and_correction_controls_but_leaves_navigation_alone(gtk):
    from gi.repository import Gdk
    from test_relink_ui import window_for_test
    window = window_for_test(full=True)
    try:
        controls = window._number_controls
        assert window.preview_slider not in controls.fields
        assert window.sample_size not in controls.fields
        assert window.output_entry not in controls.fields
        assert window.crop_width in controls.fields
        assert window.warp_editor.sliders['influence'] in controls.fields
        assert window.deflicker_editor.strength in controls.fields
        assert window.transform_editor.fields['x'] in controls.fields
        initial = window.history.current
        controls._type(window.warp_editor.counts['rows'])
        window.warp_editor.counts['rows'].set_text('invalid')
        assert window.warp_editor.pending
        assert controls.keys.emit('key-pressed', Gdk.KEY_Escape, 0, Gdk.ModifierType(0))
        assert not window.warp_editor.pending and window.history.current == initial
    finally:
        window._stop_background_work()
        window.destroy()
