"""Deflicker reference selection and navigation of measured warnings, without graph nodes."""
from gi.repository import Gtk

from .palette import AMBER, GUIDE, STAGE
from .reference_exposure import CLIPPED, HIGHLIGHTS, MOTION, UNRELIABLE


def _name(widget, text):
    widget.set_tooltip_text(text)
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])
    return widget


class ReferenceControls(Gtk.Expander):
    def __init__(self, editor):
        super().__init__(label='References & passes')
        self.editor = editor
        self.index = 0
        self._item_count = 0
        self.syncing = False
        self.marks = {}
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8)
        self.set_child(panel)
        row = Gtk.Box(spacing=6)
        self.choice = _name(Gtk.ComboBoxText(hexpand=True), 'Select reference area')
        self.choice.connect('changed', self._select)
        row.append(self.choice)
        self.add = _name(Gtk.Button(icon_name='list-add-symbolic'), 'Add reference area')
        self.add.connect('clicked', self._add)
        row.append(self.add)
        self.remove = _name(Gtk.Button(icon_name='list-remove-symbolic'), 'Remove selected additional area')
        self.remove.connect('clicked', self._remove)
        row.append(self.remove)
        panel.append(row)
        grid = Gtk.Grid(row_spacing=6, column_spacing=8)
        panel.append(grid)
        self.weight = Gtk.SpinButton.new_with_range(.01, 100, .1)
        self.weight.set_digits(2)
        self.weight.connect('value-changed', self._weight)
        self.passes = Gtk.SpinButton.new_with_range(1, 4, 1)
        self.passes.connect('value-changed', self._passes)
        for i, (label, spin) in enumerate((('Relative weight', self.weight), ('Max passes', self.passes))):
            spin.set_numeric(True)
            spin.set_width_chars(5)
            spin.add_css_class('compact-spin')
            grid.attach(Gtk.Label(label=label, xalign=0, mnemonic_widget=spin, wrap=True,
                                  max_width_chars=14, css_classes=['form-label']), 0, i, 1, 1)
            grid.attach(spin, 1, i, 1, 1)
        self.reject = Gtk.CheckButton(label='Ignore moving subjects')
        self.reject.connect('toggled', self._reject)
        panel.append(self.reject)
        panel.append(Gtk.Label(label='Give steady areas more weight. Extra passes stop when flicker stops improving.',
                               xalign=0, wrap=True, max_width_chars=32, css_classes=['dim-label']))
        self.next = Gtk.Button(label='Next flagged frame', visible=False, halign=Gtk.Align.START)
        self.next.connect('clicked', self._next)

    @property
    def region(self):
        settings = self.editor.settings
        if settings is None:
            return None
        return settings.deflicker_regions[self.index - 1][:4] if self.index else settings.deflicker_region

    def sync(self, settings, new_sequence):
        self.syncing = True
        try:
            items = settings.deflicker_regions
            self.index = 0 if new_sequence else min(self.index, len(items))
            if self._item_count != len(items) + 1:
                self.choice.remove_all()
                self._item_count = len(items) + 1
                for i in range(self._item_count):
                    self.choice.append_text(f'Area {i + 1}')
            self.choice.set_active(self.index)
            self.remove.set_sensitive(self.index > 0)
            self.add.set_sensitive(len(items) < 3)
            self.weight.set_value(items[self.index - 1][4] if self.index else settings.deflicker_weight)
            self.weight.set_sensitive(bool(items))
            self.passes.set_value(settings.deflicker_passes)
            self.reject.set_active(settings.deflicker_reject_motion)
        finally:
            self.syncing = False

    def _select(self, choice):
        if not self.syncing and choice.get_active() >= 0:
            self.index = choice.get_active()
            self.sync(self.editor.settings, False)
            self.editor.sync_region()
            self.editor.owner.preview_area.queue_draw()

    def _add(self, *_):
        size = self.editor.owner._preview_size
        items = self.editor.settings.deflicker_regions
        if not size or len(items) >= 3:
            return
        self.index = len(items) + 1
        width, height = (max(2, n // 4) for n in size)
        x, y = (size[0] - width) * self.index // 4, (size[1] - height) // 2
        self.editor._change(deflicker_regions=(*items, (x, y, width, height, 1.)))

    def _remove(self, *_):
        if self.index:
            i = self.index - 1
            self.index = i
            items = self.editor.settings.deflicker_regions
            self.editor._change(deflicker_regions=items[:i] + items[i + 1:])

    def _passes(self, spin):
        if not self.syncing:
            self.editor._change(deflicker_passes=spin.get_value_as_int())

    def _reject(self, toggle):
        if not self.syncing:
            self.editor._change(deflicker_reject_motion=toggle.get_active())

    def _weight(self, spin):
        if not self.syncing:
            if self.index:
                self.update_region(self.region, spin.get_value())
            else:
                self.editor._change(deflicker_weight=spin.get_value())

    def update_region(self, box, weight=None):
        if not self.index:
            self.editor._change(deflicker_region=box)
            return
        items = list(self.editor.settings.deflicker_regions)
        if box is None:
            box = (0, 0, *self.editor.owner._preview_size)
        items[self.index - 1] = (*box, items[self.index - 1][4] if weight is None else weight)
        self.editor._change(deflicker_regions=tuple(items))

    def draw(self, ctx, ox, oy, scale, selected):
        settings = self.editor.settings
        boxes = (settings.deflicker_region, *(item[:4] for item in settings.deflicker_regions))
        ctx.save()
        for i, box in enumerate(boxes):
            if i == self.index:
                box = selected
            if box is None:
                continue
            x, y, w, h = box
            left, top = ox + x * scale, oy + y * scale
            ctx.set_dash([] if i == self.index else [5, 4])
            ctx.set_line_width(1.5)
            ctx.set_source_rgb(*GUIDE)
            ctx.rectangle(left, top, w * scale, h * scale)
            ctx.stroke()
            if i == self.index:
                for px in (left, left + w * scale):
                    for py in (top, top + h * scale):
                        ctx.rectangle(px - 3, py - 3, 6, 6)
                ctx.fill()
            if len(boxes) > 1:
                ctx.rectangle(left + 3, top + 3, 19, 20)
                ctx.fill()
                ctx.set_source_rgb(*STAGE)
                ctx.set_font_size(14)
                ctx.move_to(left + 8, top + 18)
                ctx.show_text(str(i + 1))
        ctx.restore()

    def show_marks(self, marks):
        self.marks = dict(marks)
        self.next.set_visible(bool(marks))

    def warning(self, frame):
        flags = self.marks.get(frame, 0)
        return ' · '.join(text for flag, text in ((MOTION, 'Movement'), (UNRELIABLE, 'Check area'),
                              (CLIPPED, 'Clipped'), (HIGHLIGHTS, 'Clipping risk')) if flags & flag)

    def _next(self, *_):
        e = self.editor
        if not self.marks or not e._timing:
            return
        e.owner.play_button.set_active(False)
        start = e.settings.trim_start
        current = e.playhead if e.playhead is not None else -1
        # A speed ramp can quantize several source photos to one output tick.
        # Never describe an omitted photo as though it were visible in the viewer.
        for row in sorted(self.marks, key=lambda i: (start + i <= current, i)):
            source = start + row
            position = e._timing.kept_position(source)
            if position is None:
                continue
            tick = min(e._timing.moving_frames - 1, e._timing.source_tick(position))
            if e._timing.source_index(tick) == source:
                e.owner.preview_slider.set_value(tick)
                e.owner._toast(f'Frame {source + 1:,} · {self.warning(row)}')
                return
        e.owner._toast('The current trim or speed skips the flagged photos. Check them in Review photos.')

    def draw_marks(self, ctx, top):
        if not self.marks:
            return
        ctx.set_source_rgb(*AMBER)
        for frame in self.marks:
            x = self.editor._source_x(self.editor.settings.trim_start + frame)
            ctx.move_to(x - 4, top)
            ctx.line_to(x + 4, top)
            ctx.line_to(x, top + 6)
            ctx.close_path()
        ctx.fill()
