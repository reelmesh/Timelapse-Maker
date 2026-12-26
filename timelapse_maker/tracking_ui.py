"""Advanced Stabilize controls and source-pixel overlays. Drag drafts never start tracking."""
from math import dist

from gi.repository import Gtk

from .palette import AMBER, CURVE, GUIDE, SELECTION, STAGE
from .subject_tracking import reference_frame


MODELS = ('translation', 'similarity', 'perspective')


def _label(text=''):
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=32, css_classes=['dim-label'])


def _button(text, callback):
    button = Gtk.Button(label=text, hexpand=True)
    button.connect('clicked', lambda *_: callback())
    return button


def _row(*widgets):
    row = Gtk.Box(spacing=6)
    for widget in widgets:
        row.append(widget)
    return row


class TrackingControls(Gtk.Box):
    def __init__(self, editor, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False)
        self.editor, self.owner = editor, owner
        self.key = self.pending = self.draft = None
        self.summary = {}
        self.target = 'main'
        self.syncing = False
        self.help = _label()
        self.append(self.help)
        self.reference = _label()
        self.append(self.reference)
        self.use = _button('Use current', self._use_frame)
        self.clear = _button('Clear', lambda: editor.emit_patch(stabilize_reference=None))
        self.clear.update_property([Gtk.AccessibleProperty.LABEL], ['Clear tracking reference'])
        self.append(_row(self.use, self.clear))
        self.go_to_reference = _button('Go to reference', lambda: self._seek(reference_frame(self.editor.settings)))
        self.append(self.go_to_reference)
        self.select = Gtk.ComboBoxText(hexpand=True)
        self.select.update_property([Gtk.AccessibleProperty.LABEL], ['Tracking area to draw'])
        self.select.connect('changed', self._select)
        self.remove = _button('Remove', self._remove)
        self.append(_row(self.select, self.remove))
        self.add = _button('Add area', lambda: self._add('area'))
        self.exclude = _button('Exclude', lambda: self._add('mask'))
        self.append(_row(self.add, self.exclude))
        self.tip = _label()
        self.append(self.tip)
        self.limit = Gtk.SpinButton.new_with_range(1., 2., .01)
        self.limit.set_digits(2)
        self.limit.set_width_chars(4)
        self.limit.set_halign(Gtk.Align.START)
        self.limit.update_property([Gtk.AccessibleProperty.LABEL], ['Maximum Stabilize fill zoom'])
        self.limit.set_tooltip_text('Maximum zoom to hide moving edges. A lower limit keeps more of the photo and may leave some movement.')
        self.limit.connect('value-changed', self._limit)

        self.canvas = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.propose = _button('Use detected corners', lambda: self._corners(self.summary.get('proposed_corners', ())))
        self.manual = _button('Use area', self._manual)
        self.clear_canvas = _button('Clear', lambda: self._corners(()))
        self.clear_canvas.update_property([Gtk.AccessibleProperty.LABEL], ['Clear canvas rectification'])
        self.canvas.append(self.propose)
        self.canvas.append(_row(self.manual, self.clear_canvas))
        self.canvas_hint = _label()
        self.canvas.append(self.canvas_hint)
        self.corner = Gtk.DropDown.new_from_strings(['Top left', 'Top right', 'Bottom right', 'Bottom left'])
        self.corner.connect('notify::selected', lambda *_: self._sync_corner())
        self.corner.update_property([Gtk.AccessibleProperty.LABEL], ['Canvas corner'])
        self.canvas.append(self.corner)
        self.coords = []
        fields = Gtk.Box(homogeneous=True, spacing=6)
        for axis in ('X', 'Y'):
            spin = Gtk.SpinButton.new_with_range(0, 32768, .5)
            spin.set_digits(1)
            spin.set_width_chars(5)
            spin.set_hexpand(True)
            spin.add_css_class('compact-spin')
            spin.update_property([Gtk.AccessibleProperty.LABEL], [f'Canvas corner {axis} in source pixels'])
            spin.connect('value-changed', self._move_corner)
            self.coords.append(spin)
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            column.append(_label(axis))
            column.append(spin)
            fields.append(column)
        self.fields = fields
        self.canvas.append(fields)
        self.append(self.canvas)
        self.result = _label()
        self.append(self.result)
        self.next = _button('Next uncertain track', self._next)
        self.append(self.next)

    def sync(self, settings):
        key = (self.owner.history.session_id if self.owner else None,
               self.owner.active_ref if self.owner else None, settings.stabilize_model)
        if key != self.key:
            self.key, self.pending, self.target, self.draft = key, None, 'main', None
            self.summary = {}
        # The fill budget belongs to every model, including translation.
        self.limit.set_sensitive(settings.stabilize_fill)
        self.syncing = True
        self.limit.set_value(settings.stabilize_zoom_limit)
        self.syncing = False
        self.set_visible(settings.stabilize_model != 'translation')
        if not self.get_visible():
            return
        plane = settings.stabilize_model == 'perspective'
        self.help.set_label('Track a flat surface with detail across the frame. Use Rotation & scale if depth changes.'
                            if plane else 'Track still detail across the image to correct position, rotation and zoom.')
        self.canvas.set_visible(plane)
        self.reference.set_label('Reference photo ' + str(reference_frame(settings)+1) +
                                 (' · First kept' if settings.stabilize_reference is None else ''))
        self.use.set_sensitive(bool(self.owner))
        self.go_to_reference.set_sensitive(bool(self.owner))
        self.clear.set_sensitive(settings.stabilize_reference is not None)
        self._selection()
        self._sync_corner()
        self.report(self.summary)

    def _limit(self, spin):
        if not self.syncing:
            self.editor.emit_patch(stabilize_zoom_limit=round(spin.get_value(), 2))

    def _source(self):
        if self.owner:
            try:
                return self.owner._source_preview_index(self.owner._preview_index)
            except ValueError:
                return None  # The timing edit has yet to position the playhead.

    def _use_frame(self):
        index = self._source()
        if index is not None:
            self.editor.emit_patch(stabilize_reference=index)

    def _add(self, mode):
        self.target = self.pending = mode
        self._selection()
        self.owner.preview_area.queue_draw()

    def _selection(self):
        settings = self.editor.settings
        items = [('main', 'Main area')]
        for kind, group in (('area', settings.stabilize_regions), ('mask', settings.stabilize_exclusions)):
            items.extend((f'{kind}{i}', f'Area {i+2}' if kind == 'area' else f'Exclude {i+1}') for i in range(len(group)))
        if self.pending:
            items.append((self.pending, 'New area' if self.pending == 'area' else 'New exclusion'))
        self.syncing = True
        if self.target not in dict(items):
            self.target = 'main'
        if items != getattr(self, '_items', []):
            self._items = items
            self.select.remove_all()
            for key, title in items:
                self.select.append(key, title)
        self.select.set_active_id(self.target)
        self.syncing = False
        self.add.set_sensitive(self.owner is not None and len(settings.stabilize_regions)<3)
        self.exclude.set_sensitive(self.owner is not None and len(settings.stabilize_exclusions)<4)
        self.remove.set_sensitive(self.target != 'main')
        self.remove.set_label('Cancel' if self.pending else 'Remove')
        self.tip.set_label('Draw the area to ignore on Source.' if self.target.startswith('mask')
                           else 'Drag on Source to set this tracking area.')

    def _select(self, combo):
        if self.syncing or not combo.get_active_id():
            return
        self.target = combo.get_active_id()
        if self.target != self.pending:
            self.pending = None
        self._selection()
        if self.owner:
            self.owner.preview_area.queue_draw()

    def _remove(self):
        if self.target == 'main':
            return
        old, self.target = self.target, 'main'
        if self.pending:
            self.pending = None
            self._selection()
            return
        field = 'stabilize_exclusions' if old.startswith('mask') else 'stabilize_regions'
        group = getattr(self.editor.settings, field)
        index = int(old[4:])
        self.editor.emit_patch(**{field: group[:index]+group[index+1:]})

    def _manual(self):
        if not self.owner or not getattr(self.owner, '_preview_size', None):
            return
        w, h = self.owner._preview_size
        left, top, width, height = self.editor.settings.stabilize_region or (w//10, h//10, w-2*(w//10), h-2*(h//10))
        self._corners(((left, top), (left+width, top), (left+width, top+height), (left, top+height)))

    def _corners(self, positions):
        self.editor.emit_patch(stabilize_corners=positions)

    def _sync_corner(self):
        settings = self.editor.settings
        if settings is None:
            return
        corners = settings.stabilize_corners
        self.clear_canvas.set_sensitive(bool(corners))
        self.fields.set_visible(bool(corners))
        self.corner.set_visible(bool(corners))
        self.syncing = True
        if corners:
            size = getattr(self.owner, '_preview_size', None)
            for i, spin in enumerate(self.coords):
                spin.set_range(0, size[i] if size else 32768)
                spin.set_value(corners[self.corner.get_selected()][i])
        self.syncing = False

    def _move_corner(self, *_):
        if self.syncing or self.editor.settings is None:
            return
        values = list(self.editor.settings.stabilize_corners)
        if values:
            values[self.corner.get_selected()] = tuple(round(spin.get_value(), 1) for spin in self.coords)
            self._corners(tuple(values))

    def report(self, summary):
        self.summary = summary
        self.next.set_visible(bool(summary.get('unreliable_spans')))
        self.propose.set_sensitive(bool(summary.get('proposed_corners')))
        if getattr(self.editor.settings, 'stabilize_corners', ()):
            self.canvas_hint.set_label('Drag a corner on the reference photo or set its coordinates below.')
        elif summary.get('proposed_corners'):
            self.canvas_hint.set_label('The dashed outline shows a proposed canvas. Check it before applying.')
        else:
            self.canvas_hint.set_label('Use area starts with the main rectangle. Adjust its corners on the reference photo.')
        text = ''
        if summary.get('model') in ('similarity', 'perspective'):
            text = (f"Crop cost {100*summary['area_loss']:.1f}% of the frame · "
                    f"Largest fit error {summary['max_fit_rms']:.2f} px RMS")
            if summary['correction_fraction'] < .9999:
                required = summary.get('required_zoom')
                need = (f'Full correction needs ×{required:.3f}.' if required else
                        'Full correction would leave an exposed edge.')
                text += (f"\nThe limit keeps {100*summary['correction_fraction']:.0f}% of the correction. "
                         f"Motion remains. {need}")
            if summary['unreliable_frames']:
                text += '\nUncertain frames hold the previous track, or stay unchanged until one is found.'
        self.result.set_label(text)
        self.result.set_visible(bool(text))

    def _next(self):
        spans = self.summary.get('unreliable_spans')
        source = self._source()
        if source is None or not spans:
            return
        first = self.editor.settings.trim_start
        target = next((a for a, _ in spans if first + a > source), spans[0][0])
        self._seek(first+target)

    def _seek(self, source):
        timing = self.owner._preview_timing
        if not timing:
            return
        position = timing.kept_position(source)
        if position is None:
            self.owner._toast('That photo is trimmed out. Choose a retained photo or clear the reference.')
            return
        tick = min(timing.moving_frames-1, timing.source_tick(position))
        if timing.source_index(tick) != source:
            self.owner._toast('The current speed skips this photo. Slow down or choose a visible reference.')
            return
        self.owner.play_button.set_active(False)
        self.owner.preview_slider.set_value(tick)

    def begin(self, px, py, scale):
        self.draft = None
        self.origin = self._gesture_key()
        settings = self.editor.settings
        if not self.pending and settings.stabilize_model == 'perspective' and self._source() == reference_frame(settings):
            for i, point in enumerate(settings.stabilize_corners):
                if dist(point, (px, py))*scale <= 10:
                    self.corner.set_selected(i)
                    return 'corner', i
        return self.target, None

    def update(self, token, px, py, qx, qy):
        if self.editor.settings is None or self.origin != self._gesture_key():
            self.draft = None
            return
        target, index = token
        if target == 'corner':
            values = list(self.editor.settings.stabilize_corners)
            if index < len(values):
                values[index] = (round(qx, 1), round(qy, 1))
                self.draft = target, tuple(values)
        else:
            x, right = sorted((round(px), round(qx)))
            y, bottom = sorted((round(py), round(qy)))
            self.draft = (target, (x, y, right-x, bottom-y)) if min(right-x,bottom-y) >= 16 else None

    def _gesture_key(self):
        return (self.owner.history.session_id, self.owner.history.revision, self.owner.active_ref, self._source(),
                self.target, self.pending)

    def finish(self):
        draft, self.draft = self.draft, None
        if not draft or self.editor.settings is None or self.origin != self._gesture_key():
            return
        key, value = draft
        if key == 'corner':
            self._corners(value)
        elif key == 'main':
            self.editor.emit_patch(stabilize_region=value)
        else:
            field = 'stabilize_exclusions' if key.startswith('mask') else 'stabilize_regions'
            boxes = list(getattr(self.editor.settings, field))
            if key == self.pending:
                self.pending, self.target = None, f'{key}{len(boxes)}'
                boxes.append(value)
            elif key[4:]:
                boxes[int(key[4:])] = value
            self.editor.emit_patch(**{field: tuple(boxes)})

    def draw(self, ctx, settings, x0, y0, scale, size):
        w, h = size
        boxes = {'main': settings.stabilize_region or (w//10, h//10, w-2*(w//10), h-2*(h//10))}
        boxes.update((f'area{i}', box) for i, box in enumerate(settings.stabilize_regions))
        boxes.update((f'mask{i}', box) for i, box in enumerate(settings.stabilize_exclusions))
        corners = settings.stabilize_corners
        if self.draft:
            key, value = self.draft
            if key == 'corner':
                corners = value
            else:
                boxes[key] = value
        ctx.save()
        for key, (x, y, width, height) in boxes.items():
            mask = key.startswith('mask')
            ctx.set_line_width(2.5 if key == self.target else 1.5)
            ctx.set_dash([] if key == self.target else [6, 4])
            ctx.rectangle(x0+x*scale, y0+y*scale, width*scale, height*scale)
            if mask:
                ctx.set_source_rgba(*AMBER, .18)
                ctx.fill_preserve()
            ctx.set_source_rgb(*(AMBER if mask else SELECTION if key == self.target else GUIDE))
            ctx.stroke()
        proposed = self.summary.get('proposed_corners', ())
        if settings.stabilize_model == 'perspective' and (corners or proposed) and self._source() == reference_frame(settings):
            ctx.set_dash([] if corners else [4, 4])
            ctx.set_source_rgb(*CURVE)
            ctx.set_line_width(2)
            points = tuple((x0+x*scale, y0+y*scale) for x, y in (corners or proposed))
            for i, p in enumerate(points):
                (ctx.line_to if i else ctx.move_to)(*p)
            ctx.close_path()
            ctx.stroke()
            if corners:
                for i, (x, y) in enumerate(points):
                    ctx.arc(x, y, 7 if i == self.corner.get_selected() else 5, 0, 6.2832)
                    ctx.set_source_rgb(*CURVE)
                    ctx.fill_preserve()
                    ctx.set_source_rgb(*STAGE)
                    ctx.stroke()
        ctx.restore()
