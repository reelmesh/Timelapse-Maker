"""Numeric interactions shared by the editor's fields and sliders."""
from dataclasses import dataclass
from math import isfinite
from typing import Callable, Optional
from weakref import ref

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gtk  # noqa: E402

PIXELS_PER_STEP = 4
_CAPTURE = Gtk.PropagationPhase.CAPTURE
_HINT = ("Drag to adjust. Shift for fine steps, Ctrl for coarse. Double-click to type. "
         "Shift+F10 opens actions. Escape cancels.")


def dragged_value(start: float, dx: float, *, step: float, digits: int, lower: float, upper: float,
                  fine: bool = False, coarse: bool = False) -> float:
    """Value after dragging dx pixels from `start`: one step per PIXELS_PER_STEP px, Shift x0.1, Ctrl x10."""
    increment = step * (0.1 if fine else 1) * (10 if coarse else 1)
    increment = max(increment, 10.0 ** -digits)  # never finer than the field can display
    value = round(start + int(dx / PIXELS_PER_STEP) * increment, digits)
    return min(max(value, lower), upper)


@dataclass(frozen=True)
class Field:
    name: str
    default: object = None  # number or callable(window) for source-dependent defaults
    entry: tuple | None = None  # lower, upper, step, digits for plain numeric Gtk.Entry
    digits: int | None = None  # explicit slider precision when the value is rendered in a separate widget

    def bounds(self, widget):
        if self.entry is not None:
            return self.entry
        adj = widget.get_adjustment()
        digits = widget.get_digits() if self.digits is None else self.digits
        return adj.get_lower(), adj.get_upper() - adj.get_page_size(), adj.get_step_increment(), digits


@dataclass
class _Action:
    widget: Gtk.Widget
    owner: object
    start: float | None
    session: object
    clip: object
    target: Gtk.Widget | None = None
    cursor: object = None
    travel: float | None = None
    anchor: float | None = None
    text: str | None = None


def starts_typing(key, state):
    """Reserve input for the field even before its first text change is delivered."""
    ctrl = state & Gdk.ModifierType.CONTROL_MASK
    if key in (Gdk.KEY_BackSpace, Gdk.KEY_Delete):
        return True
    if ctrl and key in (Gdk.KEY_v, Gdk.KEY_V, Gdk.KEY_x, Gdk.KEY_X):
        return True
    if key == Gdk.KEY_Insert and state & Gdk.ModifierType.SHIFT_MASK:
        return True
    # GDK also translates Return, Escape and Tab to nonzero Unicode control codes.
    modifiers = Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK
    return not (ctrl or state & modifiers) and chr(Gdk.keyval_to_unicode(key)).isprintable()


def _value(widget):
    if not isinstance(widget, Gtk.Entry):
        return widget.get_value()
    try:
        value = float(widget.get_text())
    except ValueError:
        return None
    return value if isfinite(value) else None


def _write(widget, value, digits):
    if isinstance(widget, Gtk.Entry):
        widget.set_text(f'{value:.{digits}f}')
        widget.emit('activate')  # use the tool's normal validation and linked-dimension handling
    else:
        widget.set_value(value)


def _modifiers(controller):
    state = controller.get_current_event_state()
    return bool(state & Gdk.ModifierType.SHIFT_MASK), bool(state & Gdk.ModifierType.CONTROL_MASK)


class NumberControls:
    """Only registered numeric fields intercept input. Viewer and graph gestures stay local."""

    def __init__(self, window, on_begin=None, on_end=None, *, editor=False):
        self.window = ref(window)
        self.on_begin, self.on_end, self.editor = on_begin, on_end, editor
        self.active = None
        self.fields, self.labels, self.readouts = {}, {}, {}
        self.middle = self._drag(window, Gdk.BUTTON_MIDDLE)
        self.primary = self._drag(window, Gdk.BUTTON_PRIMARY)
        self.click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY, propagation_phase=_CAPTURE)
        self.click.connect('pressed', self._click)
        window.add_controller(self.click)
        self.click.group(self.primary)
        menu = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY, propagation_phase=_CAPTURE)
        menu.connect('pressed', self._menu)
        window.add_controller(menu)
        self.keys = Gtk.EventControllerKey(propagation_phase=_CAPTURE)
        self.keys.connect('key-pressed', self._key)
        window.add_controller(self.keys)
        window.connect('unrealize', self.close)

    def bind(self, widget, name, default=None, *, entry=None, digits=None, readout=None):
        """Bind an existing widget and expose its parameter name and units to assistive technology."""
        self.fields[widget] = Field(name, default, entry, digits)
        if isinstance(widget, Gtk.SpinButton):
            widget.set_update_policy(Gtk.SpinButtonUpdatePolicy.IF_VALID)
        # Native ranges and spins also scroll without focus. Disable their scroll controller,
        # leaving unfocused wheel events available to the Inspector's scrolled window.
        for controller in list(widget.observe_controllers()):
            if isinstance(controller, Gtk.EventControllerScroll):
                controller.set_propagation_phase(Gtk.PropagationPhase.NONE)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL |
                                         Gtk.EventControllerScrollFlags.DISCRETE, propagation_phase=_CAPTURE)
        wheel.connect('scroll', self._scroll)
        widget.add_controller(wheel)
        if isinstance(widget, Gtk.Scale):
            self._drag(widget, Gdk.BUTTON_PRIMARY)
        else:
            focus = Gtk.EventControllerFocus()
            focus.connect_after('leave', self._leave)
            widget.add_controller(focus)
        tip = widget.get_tooltip_text() or name
        widget.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                               [name, tip + '. ' + _HINT])
        widget.set_has_tooltip(True)
        widget.connect('query-tooltip', self._tooltip, tip)
        if readout is not None:
            self.readouts[readout] = widget
            readout.set_tooltip_text(name + '. ' + _HINT)
        if default is not None:
            labels = list(widget.list_mnemonic_labels())
            previous = widget.get_prev_sibling()
            if isinstance(previous, Gtk.Label) and previous.get_mnemonic_widget() in (None, widget):
                labels.append(previous)
            for label in labels:
                self.label(label, widget)

    def label(self, label, *widgets):
        """A paired parameter label resets the pair in one undo step."""
        if label is not None:
            self.labels[label] = widgets
            label.set_tooltip_text('Double-click to reset ' + ', '.join(self.fields[w].name for w in widgets) + '.')

    def _tooltip(self, widget, _x, _y, _keyboard, tooltip, tip):
        value = self._adjustable_value(widget)
        text = f'{tip} · {value:g}' if value is not None else tip
        if not widget.is_sensitive():
            text += ' · Unavailable'
        tooltip.set_text(text + '\n' + _HINT)
        return True

    def _drag(self, widget, button):
        drag = Gtk.GestureDrag(button=button, propagation_phase=_CAPTURE)
        drag.connect('drag-begin', self._begin)
        drag.connect('drag-update', self._update)
        drag.connect('drag-end', self._end)
        drag.connect('cancel', self._cancel)
        widget.add_controller(drag)
        return drag

    def _field(self, target):
        while target is not None:
            if target in self.fields or (not self.editor and isinstance(target, Gtk.SpinButton)):
                return target
            if target in self.readouts:
                return self.readouts[target]
            if isinstance(target, (Gtk.Button, Gtk.Entry, Gtk.Popover)):
                return None  # keep spin arrows, unregistered entries and popup controls independent
            target = target.get_parent()
        return None

    def _start(self, widget, owner, target=None):
        self._finish()
        window = self.window()
        if window is None:
            return
        session = window.history if self.editor else None
        self.active = _Action(widget, owner, _value(widget), session, getattr(window, 'active_ref', None), target)
        if owner == 'typing' and isinstance(widget, (Gtk.SpinButton, Gtk.Entry)):
            self.active.text = widget.get_text()
        if target is not None:
            self.active.cursor = target.get_cursor()
            target.set_cursor_from_name('ew-resize')
        if session is not None:
            session.begin_group()
        if self.on_begin:
            self.on_begin()

    def _current(self, action):
        window = self.window()
        return (window is not None and (not self.editor or window.history is action.session)
                and getattr(window, 'active_ref', None) == action.clip)

    def _finish(self, *, cancel=False):
        action, self.active = self.active, None
        if action is None:
            return
        if action.target is not None:
            action.target.set_cursor(action.cursor)
        if not self._current(action):
            # The editor may have opened another document while this gesture owned a grab.
            if action.session is not None:
                action.session.end_group()
            return
        if cancel:
            if action.session is not None:
                restored = action.session.cancel_group()
                self.window()._apply_project(restored)  # clears unfinished entries as well as linked values
            elif action.start is not None and _value(action.widget) != action.start:
                _write(action.widget, action.start, self._field_info(action.widget).bounds(action.widget)[3])
            elif action.text is not None:
                # Spin text can be invalid while its adjustment still holds the old value.
                action.widget.set_text(action.text)
        elif action.session is not None:
            action.session.end_group()
        if self.on_end:
            self.on_end()

    def _field_info(self, widget):
        return self.fields.get(widget, Field("Value"))

    def _adjustable_value(self, widget):
        """A wheel step or drag must not turn a rejected entry into a clamped edit."""
        value = _value(widget)
        bounds = self._field_info(widget).entry
        if value is not None and bounds is not None:
            lower, upper, _, digits = bounds
            if not lower <= value <= upper or (not digits and not widget.get_text().strip().isdecimal()):
                return None
        return value

    def _begin(self, gesture, x, y):
        window = self.window()
        if isinstance(gesture.get_widget(), Gtk.Scale):
            # These coordinates already belong to the slider. A slider value readout,
            # by contrast, uses the window gesture's relative number scrub.
            widget = target = gesture.get_widget()
        else:
            target = window.pick(x, y, Gtk.PickFlags.DEFAULT)
            if gesture is self.primary and target in self.labels:
                # The grouped click recognizer still needs the sequence for a second press.
                return
            widget = self._field(target)
            if isinstance(widget, Gtk.Scale) and gesture is self.primary and target not in self.readouts:
                widget = None
        typing = self.active and self.active.owner == 'typing' and self.active.widget is widget
        if (widget is None or not (widget.is_sensitive() and widget.get_visible()) or self._adjustable_value(widget) is None
                or (typing and gesture is self.primary)):
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if gesture is not self.middle:
            widget.grab_focus()
            if isinstance(widget, (Gtk.SpinButton, Gtk.Entry)):
                widget.select_region(0, -1)
        self._start(widget, gesture, target)
        if isinstance(gesture.get_widget(), Gtk.Scale):
            self._position_slider(widget, x)

    def _position_slider(self, widget, x):
        """Use the actual GTK thumb and trough, including value labels, in either reading direction."""
        trough = widget.get_range_rect()
        start, end = widget.get_slider_range()
        thumb = end - start
        span = max(1, trough.width - thumb)
        reverse = widget.get_inverted() ^ (widget.get_flippable() and widget.get_direction() == Gtk.TextDirection.RTL)
        action = self.active
        action.travel = -span if reverse else span
        if not start <= x <= end:
            lower, upper, _, digits = self.fields[widget].bounds(widget)
            position = min(1., max(0., (x - trough.x - thumb / 2) / span))
            widget.set_value(round(lower + (1 - position if reverse else position) * (upper - lower), digits))
        action.anchor = widget.get_value()

    def _update(self, gesture, dx, _dy):
        action = self.active
        if action is None or gesture is not action.owner or not self._current(action):
            return
        widget = action.widget
        lower, upper, step, digits = self._field_info(widget).bounds(widget)
        fine, coarse = _modifiers(gesture)
        if action.travel is not None:
            delta = dx * (upper - lower) / action.travel * (.1 if fine else 1.) * (10 if coarse else 1.)
            value = min(upper, max(lower, round(action.anchor + delta, digits)))
        else:
            value = dragged_value(action.start, dx, step=step, digits=digits, lower=lower, upper=upper,
                                  fine=fine, coarse=coarse)
        if _value(widget) != value:
            _write(widget, value, digits)

    def _end(self, gesture, *_):
        if self.active and self.active.owner is gesture:
            self._finish()

    def _cancel(self, gesture, *_):
        if self.active and self.active.owner is gesture:
            self._finish(cancel=True)

    def _leave(self, controller):
        if self.active and self.active.owner == 'typing' and self.active.widget is controller.get_widget():
            self._finish()

    def _scroll(self, controller, _dx, dy):
        widget = controller.get_widget()
        # A value popover is parented to its slider, but has its own focused entry.
        if not dy or not widget.is_sensitive() or self._field(self.window().get_focus()) is not widget:
            return False
        if self.active:
            return True
        value = self._adjustable_value(widget)
        if value is None:
            return False
        lower, upper, step, digits = self.fields[widget].bounds(widget)
        fine, coarse = _modifiers(controller)
        _write(widget, dragged_value(value, -dy * PIXELS_PER_STEP, step=step, digits=digits,
                                     lower=lower, upper=upper, fine=fine, coarse=coarse), digits)
        return True

    def _reset(self, widgets):
        window = self.window()
        widgets = [w for w in widgets if w.is_sensitive() and self.fields[w].default is not None]
        if not widgets:
            return
        self._start(widgets[0], 'reset')
        try:
            for widget in widgets:
                info = self.fields[widget]
                value = info.default(window) if callable(info.default) else info.default
                if value is not None:
                    _write(widget, value, info.bounds(widget)[3])
        finally:
            self._finish()

    def _click(self, gesture, presses, x, y):
        if presses != 2:
            return
        target = self.window().pick(x, y, Gtk.PickFlags.DEFAULT)
        if target in self.labels:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._reset(self.labels[target])
        elif (widget := self._field(target)) is not None and widget.is_sensitive():
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._type(widget)

    def _type(self, widget):
        self._finish()
        if isinstance(widget, Gtk.Scale):
            self._popover(widget, typing=True)
        else:
            widget.grab_focus()
            widget.select_region(0, -1)
            self._start(widget, 'typing')

    def _key(self, _controller, key, _code, state):
        if key == Gdk.KEY_Escape and self.active:
            self._finish(cancel=True)
            return True
        widget = self._field(self.window().get_focus())
        if widget not in self.fields:
            return False
        if key == Gdk.KEY_Menu or (key == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK):
            self._popover(widget)
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if isinstance(widget, Gtk.Scale):
                self._type(widget)
                return True
            if self.active and self.active.owner == 'typing':
                if isinstance(widget, Gtk.SpinButton):
                    widget.update()
                else:
                    widget.emit('activate')
                self._finish()
                return True
        if self.active is None and isinstance(widget, (Gtk.SpinButton, Gtk.Entry)) and starts_typing(key, state):
            # Keyboard entry also enables ordinary pointer selection and the native text menu.
            self._start(widget, 'typing')
        return False

    def _menu(self, gesture, _presses, x, y):
        target = self.window().pick(x, y, Gtk.PickFlags.DEFAULT)
        widget = self._field(target)
        if widget not in self.fields or not widget.is_sensitive() or (self.active and self.active.owner == 'typing'):
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._popover(widget)

    def _popover(self, widget, typing=False):
        window = self.window()
        session, clip = getattr(window, 'history', None), getattr(window, 'active_ref', None)

        def current():
            return (widget.is_sensitive() and window is not None and not getattr(window, '_closed', False)
                    and getattr(window, 'history', None) is session and getattr(window, 'active_ref', None) == clip)

        popover = Gtk.Popover()
        popover.set_parent(widget)
        popover.connect('closed', lambda menu: menu.unparent())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        popover.set_child(box)
        info = self.fields[widget]
        if typing:
            lower, upper, _, digits = info.bounds(widget)
            entry = Gtk.Entry(text=f'{widget.get_value():.{digits}f}', width_chars=8)
            prompt = f'Enter a value between {lower:g} and {upper:g}.'
            entry.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [info.name, prompt])
            entry.set_tooltip_text(prompt)

            def clear_error(field):
                if field.has_css_class('error'):
                    field.remove_css_class('error')
                    field.reset_state(Gtk.AccessibleState.INVALID)
                    field.set_tooltip_text(prompt)

            def apply(*_):
                if not current():
                    popover.popdown()
                    return
                try:
                    value = float(entry.get_text())
                    if isfinite(value) and lower <= value <= upper:
                        widget.set_value(round(value, digits))
                        popover.popdown()
                        return
                except ValueError:
                    pass
                entry.add_css_class('error')
                entry.update_state([Gtk.AccessibleState.INVALID], [int(Gtk.AccessibleInvalidState.TRUE)])
                message = 'Value unchanged. ' + prompt
                entry.set_tooltip_text(message)
                entry.select_region(0, -1)
                if hasattr(entry, 'announce'):
                    entry.announce(message, Gtk.AccessibleAnnouncementPriority.MEDIUM)
            entry.connect('changed', clear_error)
            entry.connect('activate', apply)
            box.append(entry)
            popover.popup()
            entry.grab_focus()
            entry.select_region(0, -1)
            return
        for title, action in (('Type a value…', self._type), ('Reset parameter', lambda w: self._reset([w]))):
            if title.startswith('Reset') and info.default is None:
                continue
            button = Gtk.Button(label=title)
            button.connect('clicked', lambda _button, action=action: (popover.popdown(), current() and action(widget)))
            box.append(button)
        popover.popup()

    def close(self, *_):
        self._finish()
        self.fields.clear()
        self.labels.clear()
        self.readouts.clear()


def install(window: Gtk.Window, on_begin: Optional[Callable[[], None]] = None,
            on_end: Optional[Callable[[], None]] = None) -> Gtk.GestureDrag:
    """Install dynamic spin-button scrubbing, retaining the original middle gesture API."""
    return NumberControls(window, on_begin, on_end).middle


def install_editor(window):
    """Use the current document's shared history, even after opening another project."""
    from .numeric_fields import bind_editor
    controls = NumberControls(window, editor=True)
    bind_editor(controls, window)
    return controls
