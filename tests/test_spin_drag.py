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
