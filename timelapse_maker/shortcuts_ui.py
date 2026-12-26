"""Search and run commands or customize their shared keyboard bindings."""
from pathlib import Path

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from .shortcut_bindings import Bindings, COMMANDS, accelerator
from .window_lifetime import own_controller, release_dialog


# Match the photographer's vocabulary even where a compact rail title hides a subtool.
_TERMS = {
    'tool-trim': 'holds in out split roll ripple duration',
    'tool-retime': 'speed curve playback frame rate',
    'tool-straighten': 'perspective horizon rotate straighten',
    'tool-color-drift': 'color white balance warmth tint match reference',
    'tool-deflicker': 'brightness flicker reference areas',
    'tool-lens': 'distortion vignetting chromatic aberration fringing',
    'tool-stabilize': 'stabilise tracking movement shake camera motion',
    'tool-transform': 'rotation translate flip position',
    'tool-warp': 'mesh grid anchor',
    'tool-spots': 'dust hot pixels heal',
    'settings-coordinates': 'exact numeric handles points pixels',
    'settings-scopes': 'histogram waveform parade clipping',
    'pacing': 'temporal effects pacing',
    'review-frames': 'gap repairs missing frames',
    'bridge-takes': 'bridge sequences',
}


class ShortcutDialog(Adw.Dialog):
    def __init__(self, owner, *, palette=False, context=None):
        super().__init__(title='Find a command' if palette else 'Keyboard shortcuts',
                         content_width=590, content_height=530 if palette else 620)
        self.owner, self.controller, self.palette = owner, owner._shortcuts, palette
        self.context = context or self.controller.context()
        self.session = owner.history
        self.rows, self.labels = {}, {}
        self.recording = self.request = None
        self.chooser = Gio.Cancellable()
        self.connect('closed', self._closed)

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=16, margin_end=16,
                       margin_top=6, margin_bottom=16)
        toolbar.set_content(body)
        self.set_child(toolbar)
        self.search = Gtk.SearchEntry(placeholder_text='Search commands or shortcuts')
        self.search.update_property([Gtk.AccessibleProperty.LABEL], ['Search commands or shortcuts'])
        self.search.connect('changed', self._filter)
        self.search.connect('activate', lambda *_: self._activate(self.listing, self.listing.get_selected_row()))
        body.append(self.search)
        self.listing = Gtk.ListBox(css_classes=['boxed-list'], selection_mode=Gtk.SelectionMode.SINGLE)
        self.listing.connect('row-activated', self._activate)
        self.listing.set_placeholder(Gtk.Label(label='No matching commands', margin_top=24, margin_bottom=24))
        body.append(Gtk.ScrolledWindow(child=self.listing, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=58, css_classes=['dim-label'])
        body.append(self.status)
        if not palette:
            buttons = Adw.WrapBox(child_spacing=6, line_spacing=6)
            for title, action in (('Unassign', lambda: self._set_key(())),
                                  ('Reset key', lambda: self._set_key(None)),
                                  ('Restore defaults', self._restore),
                                  ('Import…', lambda: self._choose(True)),
                                  ('Export…', lambda: self._choose(False))):
                button = Gtk.Button(label=title)
                button.connect('clicked', lambda _b, run=action: run())
                buttons.append(button)
            body.append(buttons)

        for name, command in COMMANDS.items():
            if palette and name == 'commands':
                continue
            row = Gtk.ListBoxRow()
            row.command = name
            box = Gtk.Box(spacing=12, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            text.append(Gtk.Label(label=command.label, wrap=True, xalign=0))
            reason = self.controller.unavailable(name, self.context) if palette else ''
            subtitle = reason or command.section
            text.append(Gtk.Label(label=subtitle, wrap=True, xalign=0, css_classes=['dim-label']))
            box.append(text)
            keys = Gtk.Label(css_classes=['numeric'], max_width_chars=24, ellipsize=Pango.EllipsizeMode.END)
            box.append(keys)
            row.set_child(box)
            row.set_sensitive(not reason)
            row.update_property([Gtk.AccessibleProperty.DESCRIPTION], [subtitle])
            self.rows[name], self.labels[name] = row, keys
            self.listing.append(row)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self._key)
        own_controller(self, keys)
        self.set_focus(self.search)
        self._refresh(self.controller.notice)

    def _refresh(self, message=''):
        for name, row in self.rows.items():
            command = COMMANDS[name]
            shortcut = self.controller.bindings.describe(name) or 'Unassigned'
            self.labels[name].set_label(shortcut)
            self.labels[name].set_tooltip_text(shortcut)
            row.update_property([Gtk.AccessibleProperty.LABEL], [f'{command.section}, {command.label}, {shortcut}'])
        self._filter()
        self.status.set_label(message or ('Select a command or press Enter to run it.' if self.palette else
                                          'Select a command and press a new shortcut. Escape cancels.'))

    def _filter(self, *_):
        words = self.search.get_text().casefold().split()
        first = None
        for name, row in self.rows.items():
            command = COMMANDS[name]
            text = f'{command.section} {command.label} {self.labels[name].get_label()} {_TERMS.get(name, "")}'.casefold()
            visible = all(word in text for word in words)
            row.set_visible(visible)
            if visible and row.get_sensitive() and first is None:
                first = row
        if first is None:
            self.listing.unselect_all()
        else:
            self.listing.select_row(first)

    def _activate(self, _list, row):
        if row is None or not row.get_sensitive() or not row.get_visible():
            return
        if self.palette:
            self.request = row.command
            self.close()
        else:
            self.recording = row.command
            self.status.set_label(f'Press a shortcut for {COMMANDS[row.command].label}. Escape cancels.')

    def _closed(self, *_):
        self.chooser.cancel()
        release_dialog(self)
        if self.request and self.owner.history is self.session and not getattr(self.owner, '_closed', False):
            self.controller.activate(self.request, self.context)
        self.request = self.recording = None

    def _key(self, _controller, key, _code, state):
        if self.recording:
            if key == Gdk.KEY_Escape:
                self.recording = None
                self.status.set_label('Shortcut unchanged.')
                return True
            try:
                self._set_key((accelerator(key, state),))
            except ValueError as exc:
                self.status.set_label(str(exc))
            return True
        if key in (Gdk.KEY_Up, Gdk.KEY_Down):
            choices = [row for row in self.rows.values() if row.get_visible() and row.get_sensitive()]
            if choices:
                selected = self.listing.get_selected_row()
                index = choices.index(selected) if selected in choices else 0
                row = choices[(index + (1 if key == Gdk.KEY_Down else -1)) % len(choices)]
                self.listing.select_row(row)
                row.grab_focus()
            return True
        return False

    def _set_key(self, keys):
        row = self.listing.get_selected_row()
        name = self.recording or (row.command if row else None)
        if not name:
            return
        try:
            keys = COMMANDS[name].defaults if keys is None else keys
            self.controller.change(self.controller.bindings.rebind(name, keys))
        except (ValueError, OSError) as exc:
            self.status.set_label(str(exc))
            return
        self.recording = None
        self._refresh(f'{COMMANDS[name].label} updated.')
        if self.rows[name].get_visible():
            self.listing.select_row(self.rows[name])

    def _restore(self):
        try:
            self.controller.change(self.controller.defaults)
        except OSError as exc:
            self.status.set_label(str(exc))
            return
        self.recording = None
        self._refresh('Default shortcuts restored.')

    def _choose(self, importing):
        self.recording = None
        dialog = Gtk.FileDialog(title='Import keyboard shortcuts' if importing else 'Export keyboard shortcuts')
        filters = Gio.ListStore.new(Gtk.FileFilter)
        file_filter = Gtk.FileFilter()
        file_filter.set_name('Keyboard shortcuts (.json)')
        file_filter.add_pattern('*.json')
        filters.append(file_filter)
        dialog.set_filters(filters)

        def selected(chooser, result):
            try:
                item = chooser.open_finish(result) if importing else chooser.save_finish(result)
                if self.chooser.is_cancelled() or item is None:
                    return
                if not item.get_path():
                    raise ValueError('Choose a local .json file.')
                path = Path(item.get_path())
                if importing:
                    self.controller.change(Bindings.load(path))
                    self._refresh(f'Imported shortcuts from {path.name}.')
                else:
                    self.controller.bindings.save(path)
                    self.status.set_label(f'Exported shortcuts to {path.name}.')
            except GLib.Error as exc:
                if not exc.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.status.set_label(exc.message)
            except (OSError, ValueError) as exc:
                self.status.set_label(str(exc))

        if importing:
            dialog.open(self.owner, self.chooser, selected)
        else:
            dialog.set_initial_name('Timelapse Maker shortcuts.json')
            dialog.save(self.owner, self.chooser, selected)


def build_shortcuts_window(parent):
    return ShortcutDialog(parent)


def build_command_palette(parent, context=None):
    return ShortcutDialog(parent, palette=True, context=context)
