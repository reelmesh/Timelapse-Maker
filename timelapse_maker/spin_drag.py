"""Middle-click-drag on any Gtk.SpinButton scrubs its value, like Blender/Resolve number fields."""
from typing import Callable, Optional

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gtk  # noqa: E402

PIXELS_PER_STEP = 4


def dragged_value(start: float, dx: float, *, step: float, digits: int, lower: float, upper: float,
                  fine: bool = False, coarse: bool = False) -> float:
    """Value after dragging dx pixels from `start`: one step per PIXELS_PER_STEP px, Shift x0.1, Ctrl x10."""
    increment = step * (0.1 if fine else 1) * (10 if coarse else 1)
    increment = max(increment, 10.0 ** -digits)  # never finer than the field can display
    value = round(start + int(dx / PIXELS_PER_STEP) * increment, digits)
    return min(max(value, lower), upper)


def install(window: Gtk.Window, on_begin: Optional[Callable[[], None]] = None,
            on_end: Optional[Callable[[], None]] = None) -> Gtk.GestureDrag:
    """One window-level middle-button drag that scrubs whichever SpinButton is under the pointer."""
    drag = Gtk.GestureDrag(button=Gdk.BUTTON_MIDDLE, propagation_phase=Gtk.PropagationPhase.CAPTURE)
    active = {}

    def begin(gesture, x, y):
        target = window.pick(x, y, Gtk.PickFlags.DEFAULT)
        spin = target
        while spin is not None and not isinstance(spin, Gtk.SpinButton):
            spin = spin.get_parent()
        if spin is None or not (spin.is_sensitive() and spin.get_visible()):
            gesture.set_state(Gtk.EventSequenceState.DENIED)  # leave other middle-click uses alone
            return
        # Claiming in the capture phase stops the inner Gtk.Text from pasting the primary selection.
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        # The cursor goes on the picked widget: the inner Gtk.Text's own text cursor hides its ancestors'.
        active.update(spin=spin, start=spin.get_value(), target=target, cursor=target.get_cursor())
        target.set_cursor_from_name('ew-resize')
        if on_begin: on_begin()

    def update(gesture, dx, _dy):
        if not active: return
        spin, adj = active['spin'], active['spin'].get_adjustment()
        state = gesture.get_current_event_state()
        spin.set_value(dragged_value(
            active['start'], dx, step=adj.get_step_increment(), digits=spin.get_digits(),
            lower=adj.get_lower(), upper=adj.get_upper() - adj.get_page_size(),
            fine=bool(state & Gdk.ModifierType.SHIFT_MASK), coarse=bool(state & Gdk.ModifierType.CONTROL_MASK)))

    def finish(*_args):
        if not active: return  # drag-end follows cancel; on_end must run once
        active['target'].set_cursor(active['cursor'])
        active.clear()
        if on_end: on_end()

    drag.connect('drag-begin', begin)
    drag.connect('drag-update', update)
    drag.connect('drag-end', finish)
    drag.connect('cancel', finish)
    window.add_controller(drag)
    return drag
