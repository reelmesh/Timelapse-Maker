"""Named outputs in Edit and Deliver. Every change uses the same semantic edit as automation."""
from gi.repository import Adw, Gtk, Pango

from .window_lifetime import own_controller, release_dialog
from . import variants
from .engine import BROADCAST_RATES, CODECS
from .export_ui import Choice
from .native import ANIMATION_FORMATS, PHOTO_OUTPUTS
from .operations import apply_edit


def _button(parent, text, click, **kwargs):
    button = Gtk.Button(label=text, **kwargs)
    button.connect('clicked', lambda *_: click())
    parent.append(button)
    return button


def _label(parent, text, **kwargs):
    label = Gtk.Label(label=text, wrap=True, xalign=0, **kwargs)
    parent.append(label)
    return label


def custom_size_error(window):
    if not hasattr(window, 'scale_combo') or window.scale_combo.get_active_id() != 'custom':
        return None
    pair = [entry.get_text().strip() for entry in (window.custom_width, window.custom_height)]
    try:
        if not any(pair) or all(text.isdecimal() and int(text) >= 2 for text in pair):
            return None
    except ValueError:
        pass
    return "Enter a custom width and height of at least 2 pixels, or leave both blank."


def pending_output_issue(window):
    clock = getattr(window, 'delivery_clock', None)
    if clock and clock.code.get_text().strip() != clock.value:
        return "Apply or clear the pending start timecode first."
    return custom_size_error(window)


class DeliveryClock(Gtk.Box):
    """Preserve the exact rate separately from the decimal spin control."""
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.owner = owner
        self.rate = Choice({'': 'Decimal or whole fps', **{
            k: f'{v:.3f} fps · {k}' for k, v in BROADCAST_RATES.items()}})
        self.rate.set_active_id('')
        self.rate.connect('changed', self._change_rate)
        self.append(self.rate)
        self.code = Gtk.Entry(placeholder_text="HH:MM:SS:FF", max_length=11, hexpand=True, width_chars=12)
        self.code.connect('activate', lambda *_: self._commit())
        row = self.code_row = Gtk.Box(spacing=8)
        self.code_label = _label(row, 'MOV start', mnemonic_widget=self.code)
        row.append(self.code)
        _button(row, 'Apply', self._commit)
        self.append(row)
        self.value = ''
        focus = Gtk.EventControllerFocus()
        focus.connect('leave', lambda *_: self._commit())
        own_controller(self.code, focus)

    def set_output(self, *, photos, mov):
        # A MOV copied to a tick-based photo output retains its start only in
        # the folder manifest. Keep that value visible and editable if present.
        self.code_row.set_visible(bool(self.value) or (mov and not photos))
        self.code_label.set_label('Manifest start' if photos else 'MOV start')
        self.code.set_tooltip_text(
            'Only the manifest stores this start. Clear it to omit the timecode.' if photos else
            'Optional MOV timecode. For drop-frame use HH:MM:SS;FF at 29.97 or 59.94 broadcast fps.')

    def sync(self, settings):
        self.rate.set_active_id(settings.rate)
        self.owner.output_fps.set_sensitive(not settings.rate)
        self.value = settings.timecode
        self.code.set_text(self.value)

    def _commit(self):
        if not self.owner._applying_project and self.code.get_text().strip() != self.value:
            self.value = self.code.get_text().strip()
            self.owner._commit_project_from_ui()

    def _change_rate(self, *_):
        w = self.owner
        if w._applying_project:
            return
        rate = self.rate.get_active_id()
        w.output_fps.set_sensitive(not rate)
        if rate:
            w._applying_project = True
            try:
                w.output_fps.set_value(BROADCAST_RATES[rate])
            finally:
                w._applying_project = False
        self.owner._commit_project_from_ui()


class Outputs:
    def __init__(self, window):
        self.window = window
        self.button = Gtk.MenuButton(css_classes=['flat'], visible=False,
                                     valign=Gtk.Align.CENTER, always_show_arrow=True)
        self.caption = Gtk.Label(max_width_chars=24, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.button.set_child(self.caption)
        self.menu = Gtk.Popover()
        self.button.set_popover(self.menu)
        self._visible_handler = self.menu.connect('notify::visible', lambda *_: self._populate() if self.menu.get_visible() else None)
        self.dialog = None

    def close(self):
        if self._visible_handler:
            self.menu.disconnect(self._visible_handler)
            self._visible_handler = None
            self.menu.set_child(None)

    def sync(self):
        w = self.window
        if not hasattr(w, 'workspace'):
            return
        page = w.workspace.get_visible_child_name()
        visible = page in ('Framing', 'Timing', 'Export')
        self.button.set_visible(visible)
        if not visible:
            return
        v = variants.active(w.history.current)
        framing = page == 'Framing' and w.framing_tool.get_active_id() in ('crop', 'pan_zoom', 'transform')
        suffix = ('Linked' if v.parent else 'Photos' if v.kind == 'photos' else 'Video') if page == 'Export' else (
            ('Linked' if v.parent else 'Framing') if framing else 'Shared')
        self.caption.set_label(f"{v.name} · {suffix}")
        self.button.set_tooltip_text(f"Switch outputs · {v.name}\n" + (
            "Detach this proxy to change its framing." if v.parent else
            "Crop, Pan/Zoom and Transform affect this output. Light, corrections and timing are shared."))
        self.button.set_sensitive(not (w._scan_busy or w._saving))

    def _populate(self):
        p = self.window.history.current
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6, margin_bottom=6,
                      margin_start=6, margin_end=6)
        for v in variants.rows(p):
            label = ('✓  ' if v.id == p.active_variant else '') + v.name
            button = _button(box, label, lambda key=v.id: self.change('select', id=key), css_classes=['flat'])
            button.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            button.get_child().set_max_width_chars(32)
        box.append(Gtk.Separator())
        _button(box, 'Manage outputs…', self.present, css_classes=['flat'])
        self.menu.set_child(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                             propagate_natural_height=True, max_content_height=440))

    def _ready(self):
        w = self.window
        if w._scan_busy or w._saving or not w._finish_crop_entry():
            return False
        if message := pending_output_issue(w):
            self._report(message)
            return False
        return True

    def _report(self, message):
        if self.dialog:
            self.error.set_label(message)
            self.error.set_visible(True)
        else:
            self.window._toast(message)

    def change(self, action, **data):
        w = self.window
        self.menu.popdown()
        if not self._ready():
            return False
        try:
            project = apply_edit(w.history, {'variant': dict(action=action, **data)})
        except ValueError as error:
            self._report(str(error))
            return False
        w.proof.invalidate()
        w._apply_project(project)
        if self.dialog:
            self._refresh()
        return True

    def _compare(self, key):
        w = self.window
        if not self._ready():
            return
        if w._view_mode == 'reference':
            if not w._set_reference(): return
        else:
            w.view_modes['reference'].set_active(True)
            if not w._reference_active(): return
        if self.change('select', id=key):
            self.dialog.close()

    def enqueue(self):
        w = self.window
        if w._rendering or not self._ready():
            return
        try:
            p = w._project_from_ui()
            batch = [variants.select(p, v.id) for v in variants.rows(p) if v.enabled]
        except ValueError as error:
            self._report(str(error))
            return
        if not batch:
            self._report("Select one or more outputs to queue.")
            return
        from .queue_ui import enqueue
        if self.dialog:
            self.dialog.close()
        enqueue(w, batch)

    def present(self, *_):
        self.menu.popdown()
        if self.dialog or not self._ready():
            return
        dialog = self.dialog = Adw.Dialog(title='Outputs', content_width=560, content_height=640)
        dialog.connect('closed', self._closed)
        dialog.connect_after('closed', release_dialog)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        view.set_content(self.scroll)
        dialog.set_child(view)
        self._refresh()
        dialog.present(self.window)

    def _closed(self, *_):
        self.dialog = None

    def _refresh(self):
        w = self.window
        p = w.history.current
        chosen, outputs = variants.active(p), variants.rows(p)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18, margin_end=18,
                      margin_top=8, margin_bottom=18)
        self.scroll.set_child(box)
        _label(box, "Choose an output to edit. Tick the versions to queue together. "
                    "Timing, light and cleanup are shared. Each independent output has its own framing.")
        names = {v.id: v.name for v in outputs}
        for v in outputs:
            row = Gtk.Box(spacing=6)
            box.append(row)
            check = Gtk.CheckButton(active=v.enabled)
            check.update_property([Gtk.AccessibleProperty.LABEL], [f"Include {v.name} in queue"])
            check.connect('toggled', lambda b, key=v.id: self.change('configure', id=key, enabled=b.get_active()))
            row.append(check)
            selected = chosen.id == v.id
            button = _button(row, v.name, lambda key=v.id: self.change('select', id=key), hexpand=True,
                             css_classes=['suggested-action'] if selected else [])
            button.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            if not selected and w.tabs['Framing'].get_active() and w._preview_sequence():
                _button(row, "Compare", lambda key=v.id: self._compare(key))
            if not selected:
                _button(row, "Preview", lambda key=v.id: self._preview(key))
            settings = dict(v.state.options) if v.state else vars(p.settings)
            folder = v.state.output_folder if v.state else p.output_folder
            label = PHOTO_OUTPUTS[v.format].label if v.kind == 'photos' else CODECS[settings['codec_id']].label
            if v.parent:
                label += ' · Linked to ' + names[v.parent]
            line = _label(box, label + '  /  ' + (folder or "Choose destination in Deliver"),
                          css_classes=['dim-label'], selectable=True)
            line.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.append(Gtk.Separator())
        row = Gtk.Box(spacing=8)
        box.append(row)
        self.name = Gtk.Entry(hexpand=True, max_length=64, placeholder_text='New output name', width_chars=14)
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['New output name'])
        row.append(self.name)
        for key, title in [('rename', 'Rename'), ('duplicate', 'Duplicate'), ('proxy', 'Add proxy')]:
            if key != 'proxy' or not chosen.parent and chosen.kind == 'video':
                _button(row, title, lambda act=key: self.change(act, name=self.name.get_text().strip()))
        row = Gtk.Box(spacing=6)
        box.append(row)
        index = outputs.index(chosen)
        for offset, title in [(-1, 'Move up'), (1, 'Move down')]:
            _button(row, title, lambda n=index+offset: self.change('move', index=n),
                    sensitive=0 <= index+offset < len(outputs))
        if chosen.parent:
            _button(row, 'Detach proxy', lambda: self.change('detach'))
        else:
            _button(row, 'Reset framing', lambda: self.change('reset'))
        _button(row, 'Remove', lambda: self.change('remove'), sensitive=len(outputs) > 1)
        if not chosen.parent and not any(v.parent == chosen.id for v in outputs):
            row = Gtk.Box(spacing=8)
            box.append(row)
            def choice(field, options):
                selector = Choice(options)
                selector.set_active_id(getattr(chosen, field))
                def changed(button):
                    value = button.get_active_id()
                    changes = {field: value}
                    if field == 'format' and value in ANIMATION_FORMATS:
                        changes['mode'] = 'ticks'
                    self.change('configure', **changes)
                selector.connect('changed', changed)
                row.append(selector)
                return selector
            choice('kind', {'video': 'Video', 'photos': 'Photos or animation'})
            if chosen.kind == 'photos':
                from .photo_export import requires_ticks
                if chosen.format not in ANIMATION_FORMATS:
                    choice('mode', {'ticks': 'Output ticks', 'retained': 'Retained photos'})
                row = box
                choice('format', {key: codec.label for key, codec in PHOTO_OUTPUTS.items()})
                _label(box, 'Choose a new folder in Deliver. Output ticks include retiming and holds. '
                            'Choosing an animation switches to output ticks.')
                if chosen.mode == 'retained' and any(requires_ticks(p.settings_for(ref)) for ref in p.selected_sequences):
                    _label(box, 'Animated framing, per-piece Transform, temporal effects and photo replacements '
                                'need output ticks. Keep the current edits and selection by switching modes.')
                    _button(box, 'Use output ticks', lambda: self.change('configure', mode='ticks'))
        self.error = _label(box, '', css_classes=['error'], visible=False)
        row = Gtk.Box(spacing=10)
        box.append(row)
        _button(row, 'Preview in Deliver', lambda: self._preview(chosen.id), hexpand=True)
        _button(row, 'Review queue…', self.enqueue, sensitive=any(v.enabled for v in outputs) and not w._rendering)

    def _preview(self, key):
        if self.change('select', id=key):
            self.dialog.close()
            self.window.tabs['Export'].set_active(True)
