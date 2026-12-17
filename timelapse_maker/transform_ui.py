"""Transform Inspector body: Position, Zoom, Rotation, Flip and Zoom to fill for what is selected.

An uncut clip edits the clip's values; once a clip has pieces, edits go to the owner's chosen piece (the selected
one on the timeline, else the one under the playhead) as that piece's own values.

The editor never changes settings itself. It asks its owner (the window) to:

- ``owner._change_transform(preview=bool, **fields)`` with RenderSettings field names (``transform_enabled`` alone,
  or the full value set ``transform_position``, ``transform_zoom``, ``transform_rotation``,
  ``transform_flip_horizontal``, ``transform_flip_vertical``, ``transform_fill``);
- ``owner._change_transform_piece(index, values_or_None, preview=bool)`` with the operations patch keys
  (``x, y, zoom_x, zoom_y, rotation, flip_horizontal, flip_vertical, fill``); ``None`` resets that piece.

``preview=True`` is sent only while a viewer drag runs; ``drag_end`` repeats the last values with ``preview=False``,
so a whole drag is one undo step. The owner calls ``set_context`` again after every change it applies.
"""
from math import atan2, degrees, remainder

from gi.repository import Gtk

KEYS = ('x', 'y', 'zoom_x', 'zoom_y', 'rotation', 'flip_horizontal', 'flip_vertical', 'fill')
NEUTRAL = dict(zip(KEYS, (0., 0., 1., 1., 0., False, False, False)))
POSITION, ZOOM = 2., (.05, 20.)  # the model's limits: |x|, |y| ≤ 2 canvas widths/heights, zoom 0.05–20
SCROLL_STEP = 1.1


def clip_values(settings) -> dict:
    return dict(zip(KEYS, (*settings.transform_position, *settings.transform_zoom, settings.transform_rotation,
                           settings.transform_flip_horizontal, settings.transform_flip_vertical,
                           settings.transform_fill)))


def piece_values(settings, index) -> dict | None:
    """That piece's override, or None when it follows the clip."""
    return next((dict(zip(KEYS, entry[1:])) for entry in settings.transform_pieces if entry[0] == index), None)


def setting_fields(values) -> dict:
    v = values
    return {'transform_position': (v['x'], v['y']), 'transform_zoom': (v['zoom_x'], v['zoom_y']),
            'transform_rotation': v['rotation'], 'transform_flip_horizontal': v['flip_horizontal'],
            'transform_flip_vertical': v['flip_vertical'], 'transform_fill': v['fill']}


def _clamp(value, low, high):
    return max(low, min(high, value))


def drag_values(start, start_xy, current_xy, canvas, rotate=False) -> dict:
    """Values after a viewer drag. Points are canvas pixels from the canvas top-left.

    A move shifts Position by the pointer delta; a rotation turns by the change of the pointer's angle around the
    image centre at the drag start (canvas centre + Position), in the model's sign (clockwise on screen, y down)."""
    width, height = canvas
    values = dict(start)
    if rotate:
        cx, cy = width / 2 + start['x'] * width, height / 2 + start['y'] * height
        turn = degrees(atan2(current_xy[1] - cy, current_xy[0] - cx) - atan2(start_xy[1] - cy, start_xy[0] - cx))
        values['rotation'] = remainder(start['rotation'] + turn, 360)
    else:
        values['x'] = _clamp(start['x'] + (current_xy[0] - start_xy[0]) / width, -POSITION, POSITION)
        values['y'] = _clamp(start['y'] + (current_xy[1] - start_xy[1]) / height, -POSITION, POSITION)
    return values


def scrolled_values(values, steps) -> dict:
    """Ctrl+scroll: each step down zooms out by 10 %, each step up zooms in; X/Y keep their ratio."""
    factor = SCROLL_STEP ** -steps
    return {**values, 'zoom_x': _clamp(values['zoom_x'] * factor, *ZOOM),
            'zoom_y': _clamp(values['zoom_y'] * factor, *ZOOM)}


def _spin(low, high, step, digits, label):
    widget = Gtk.SpinButton.new_with_range(low, high, step)
    widget.set_digits(digits); widget.set_width_chars(5); widget.set_hexpand(True)
    widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
    child = widget.get_first_child()
    while child:  # the +/- buttons do not fit the Inspector column; keys and typing still work
        if isinstance(child, Gtk.Button): child.set_visible(False)
        child = child.get_next_sibling()
    return widget


def _label(text, widget=None):
    """Inspector form label: dim 96 px column, wraps instead of widening the column."""
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=12, width_request=96,
                     mnemonic_widget=widget, css_classes=['form-label'])


class TransformEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['inspector-form'])
        self.owner = owner
        self.settings = None
        self.canvas = (1, 1)
        self.piece, self.piece_count = 0, 1
        self.scope = 'clip'
        self._syncing = False
        self._drag = self._last = None
        self.enabled = Gtk.CheckButton(label='Apply transform', css_classes=['tool-enable'])
        self.enabled.connect('toggled', lambda w: self._syncing or owner._change_transform(
            preview=False, transform_enabled=w.get_active()))
        self.append(self.enabled)
        form = Gtk.Grid(row_spacing=6, column_spacing=8)

        self.target = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label', 'transform-target'])
        form.attach(self.target, 0, 0, 2, 1)  # what the values below apply to; follows the timeline selection

        self.fields = {}
        rows = (('Position', (('x', 'X', 'Position X in canvas pixels'), ('y', 'Y', 'Position Y in canvas pixels')), 1, 0),
                ('Zoom', (('zoom_x', 'X', 'Zoom X'), ('zoom_y', 'Y', 'Zoom Y')), .01, 3))
        for row, (title, pair, step, digits) in enumerate(rows, 1):
            box = Gtk.Box(spacing=6)
            for key, short, label in pair:
                low, high = (-1, 1) if key in ('x', 'y') else ZOOM  # position limits follow the canvas (sync)
                widget = _spin(low, high, step, digits, label)
                widget.connect('value-changed', lambda w, k=key: self._field(k, w.get_value()))
                box.append(Gtk.Label(label=short, tooltip_text=label, css_classes=['dim-label']))
                box.append(widget)
                self.fields[key] = widget
            if title == 'Zoom':
                self.link = Gtk.ToggleButton(icon_name='insert-link-symbolic', active=True,
                                             tooltip_text='Link Zoom X and Y')
                self.link.update_property([Gtk.AccessibleProperty.LABEL], ['Link Zoom X and Y'])
                box.append(self.link)
            form.attach(_label(title), 0, row, 1, 1); form.attach(box, 1, row, 1, 1)

        self.fields['rotation'] = rotation = _spin(-360, 360, .01, 2, 'Rotation in degrees')
        rotation.set_hexpand(False)
        rotation.connect('value-changed', lambda w: self._field('rotation', w.get_value()))
        form.attach(_label('Rotation °', rotation), 0, 3, 1, 1); form.attach(rotation, 1, 3, 1, 1)
        rotation.set_halign(Gtk.Align.START)

        box = Gtk.Box(spacing=6)
        self.flips = {}
        for key, icon, label in (('flip_horizontal', 'object-flip-horizontal-symbolic', 'Flip horizontally'),
                                 ('flip_vertical', 'object-flip-vertical-symbolic', 'Flip vertically')):
            button = Gtk.ToggleButton(icon_name=icon, tooltip_text=label)
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            button.connect('toggled', lambda b, k=key: self._field(k, b.get_active()))
            box.append(button); self.flips[key] = button
        form.attach(_label('Flip'), 0, 4, 1, 1); form.attach(box, 1, 4, 1, 1)

        self.fill = Gtk.CheckButton(label='Zoom to fill',
                                    tooltip_text='Zoom just enough to hide the black corners a rotation opens')
        self.fill.connect('toggled', lambda w: self._field('fill', w.get_active()))
        form.attach(self.fill, 1, 5, 1, 1)
        self.reset = Gtk.Button(label='Reset', halign=Gtk.Align.START)
        self.reset.connect('clicked', lambda *_: self.reset_scope())
        form.attach(self.reset, 1, 6, 1, 1)
        self.append(form)
        self.notice = Gtk.Label(label='Drag the Result image to move it, Shift+drag to rotate, Ctrl+scroll to zoom.',
                                wrap=True, xalign=0, max_width_chars=34)
        self.append(self.notice)
        self.sync()

    # Context and values

    def set_context(self, sequence, settings, canvas_size, piece_index, piece_count):
        """Called by the owner whenever settings or the playhead's piece change."""
        self.sequence, self.settings = sequence, settings
        self.canvas = (max(1, canvas_size[0]), max(1, canvas_size[1])) if canvas_size else (1, 1)
        self.piece, self.piece_count = piece_index, max(1, piece_count)
        self.scope = 'piece' if self.piece_count > 1 else 'clip'
        self.sync()

    def values(self) -> dict:
        """The values of the current scope; a piece without an override starts from the clip's."""
        if self.settings is None: return dict(NEUTRAL)
        own = piece_values(self.settings, self.piece) if self.scope == 'piece' else None
        return own or clip_values(self.settings)

    def _write(self, values, preview=False):
        if self.scope == 'piece':
            self.owner._change_transform_piece(self.piece, values, preview=preview)
        else:
            self.owner._change_transform(preview=preview, **setting_fields(values))

    def _field(self, key, value):
        if self._syncing or not self._active(): return
        values = self.values()
        if key in ('x', 'y'):
            value /= self.canvas[0 if key == 'x' else 1]
        values[key] = value
        if key in ('zoom_x', 'zoom_y') and self.link.get_active():
            values['zoom_x'] = values['zoom_y'] = value
        self._write(values)

    def reset_scope(self):
        if not self._active(): return
        if self.scope == 'piece': self.owner._change_transform_piece(self.piece, None, preview=False)
        else: self._write(dict(NEUTRAL))

    # Viewer gestures (the owner converts pointer positions to canvas pixels, origin at the canvas top-left)

    def _active(self):
        return (self.settings is not None and self.settings.transform_enabled
                and (self.scope == 'clip' or self.piece is not None))

    def drag_begin(self):
        self._drag = self.values() if self._active() else None
        self._last = None

    def drag_update(self, start_xy, current_xy, rotate=False):
        """Move by the pointer delta, or with ``rotate`` (Shift) turn around the image centre; previews only."""
        if self._drag is None: return
        self._last = drag_values(self._drag, start_xy, current_xy, self.canvas, rotate)
        self._write(self._last, preview=True)

    def drag_end(self):
        """Commit the drag as one change; a click without motion changes nothing."""
        if self._drag is not None and self._last is not None:
            self._write(self._last)
        self._drag = self._last = None

    def scroll_zoom(self, steps):
        """Ctrl+scroll on the Result viewer; ``steps`` > 0 scrolls down (zoom out). Returns True when handled."""
        if not self._active() or not steps: return False
        self._write(scrolled_values(self.values(), steps))
        return True

    # Widgets

    def sync(self):
        self._syncing = True
        try:
            available = self.settings is not None
            enabled = available and self.settings.transform_enabled
            values = self.values()
            self.enabled.set_active(enabled); self.enabled.set_sensitive(available)
            if self.scope == 'clip': self.target.set_label('Whole clip')
            elif self.piece is None: self.target.set_label('The playhead is on a removed frame')
            else: self.target.set_label(f'Piece {self.piece + 1} of {self.piece_count}' +
                                        ('' if piece_values(self.settings, self.piece) else " · uses the clip's values"))
            width, height = self.canvas
            for key, size in (('x', width), ('y', height)):
                self.fields[key].set_range(-POSITION * size, POSITION * size)
                self.fields[key].set_value(round(values[key] * size))
            for key in ('zoom_x', 'zoom_y', 'rotation'):
                self.fields[key].set_value(values[key])
            for key, button in self.flips.items():
                button.set_active(values[key])
            self.fill.set_active(values['fill'])
            piece = self.scope == 'piece'
            self.reset.set_tooltip_text("Use the clip's values for this piece" if piece else 'Reset the whole clip')
            self.reset.update_property([Gtk.AccessibleProperty.LABEL],
                                       ['Reset this piece' if piece else 'Reset the whole clip'])
            editable = enabled and (self.scope == 'clip' or self.piece is not None)
            for widget in (*self.fields.values(), self.link, *self.flips.values(), self.fill, self.reset):
                widget.set_sensitive(editable)
        finally:
            self._syncing = False
