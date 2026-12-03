"""Application preferences, independent of creative project settings."""
import os
from pathlib import Path
import threading

from gi.repository import Adw, Gdk, GLib, Gtk

from .export_ui import Choice
from .monitoring import get_cpu_usage, get_memory_usage
from .preferences import _validate, read_preferences, reset_preferences, update_preferences

ICONS = Path(__file__).with_name('icons')
TEMPLATE_PRESETS = {'{prefix} – {sequence}': '{prefix} – {sequence}', '{sequence}': '{sequence}',
                    '{prefix}_{sequence}_{codec}': '{prefix}_{sequence}_{codec}', 'legacy': 'Legacy (unique ID)'}
USAGE_ENTRY_LIMIT = 200_000


def home_path(value):
    if not value:
        return None
    home = str(Path.home())
    return '~' + value[len(home):] if value == home or value.startswith(home + os.sep) else value


def cache_usage(root, limit=USAGE_ENTRY_LIMIT):
    """Sum file sizes below root; bounded and best effort, so a huge or racing cache cannot stall."""
    total = seen = 0
    for folder, _, files in os.walk(root, onerror=lambda _: None):
        for name in files:
            seen += 1
            if seen > limit:
                return total
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def example_name(template, prefix='Studio drawing', sequence='P1290001', codec='h264'):
    if template == 'legacy':
        return f'{prefix.replace(" ", "_")}_src…_seq0001_{codec}_mp4_24in-24out_1080p.mp4'
    try:
        from .naming import render_name
    except ImportError:
        return template.replace('{prefix}', prefix).replace('{sequence}', sequence).replace('{codec}', codec) + '.mp4'
    return render_name(template, prefix=prefix, sequence=sequence, folder='Studio drawing', codec=codec,
                       fps='24fps', size='original') + '.mp4'


class PreferencesWindow(Adw.Window):
    def __init__(self, owner):
        super().__init__(title='Preferences', transient_for=owner, modal=True,
                         default_width=820, default_height=640)
        self.owner = owner
        self.controls = {}
        self._syncing = False
        self._open = True
        self._template_dirty = False
        escape = Gtk.ShortcutController()
        escape.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string('Escape'),
                                         action=Gtk.CallbackAction.new(lambda *_: self.close() or True)))
        self.add_controller(escape)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        view = Adw.ToolbarView(content=root, extend_content_to_top_edge=True)
        view.add_top_bar(Adw.HeaderBar(show_title=False, css_classes=['flat']))
        self.set_content(view)
        heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                          margin_start=24, margin_end=56, margin_top=20, margin_bottom=16)
        heading.append(Gtk.Label(label='Preferences', xalign=0, css_classes=['title-1']))
        heading.append(Gtk.Label(label='Applies across projects on this device.', xalign=0, css_classes=['dim-label']))
        root.append(heading)
        root.append(Gtk.Separator())

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                       margin_start=24, margin_end=24, margin_top=12, margin_bottom=16)
        root.append(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True))
        pair = Gtk.Box(spacing=24, homogeneous=True)
        body.append(pair)
        fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        pair.append(fields)

        def row(title, subtitle, control, extra=None):
            line = Gtk.Box(spacing=12, css_classes=['prefs-row'])
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            labels.append(Gtk.Label(label=title, xalign=0, css_classes=['heading']))
            labels.append(Gtk.Label(label=subtitle, xalign=0, wrap=True, css_classes=['dim-label']))
            if extra is not None: labels.append(extra)
            line.append(labels)
            control.set_valign(Gtk.Align.CENTER)
            line.append(control); fields.append(line)

        def switch(key, title):
            control = Gtk.Switch(css_classes=['deflicker-switch'])
            control.update_property([Gtk.AccessibleProperty.LABEL], [title])
            control.connect('notify::active', lambda w, _, k=key: self.change(k, w.get_active()))
            self.controls[key] = control
            return control

        self._icons_button = Gtk.ToggleButton(label='Icons')
        labels_button = Gtk.ToggleButton(label='Labels', group=self._icons_button)
        labels_button.connect('toggled', lambda w: self.change('toolbar-labels', w.get_active()))
        self.controls['toolbar-labels'] = labels_button
        segmented = Gtk.Box(css_classes=['linked', 'segmented'])
        segmented.update_property([Gtk.AccessibleProperty.LABEL], ['Toolbar controls'])
        segmented.append(self._icons_button); segmented.append(labels_button)
        row('Toolbar controls', 'Project, Save, and Preferences.', segmented)
        for key, title, subtitle in (
            ('restore-last-folders', 'Remember last folders', 'Start a new session in the last import and export folders.'),
            ('show-canvas-overlay', 'Show frame information', 'Overlay dimensions and frame rate on the viewer.'),
            ('show-hardware-meters', 'Show hardware meters', 'CPU, memory, and GPU usage when available.'),
        ):
            row(title, subtitle, switch(key, title))
        guides = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for key, title in (('guide-thirds', 'Rule of thirds'), ('guide-safe-area', 'Safe area')):
            check = Gtk.CheckButton(label=title)
            check.connect('toggled', lambda w, k=key: self.change(k, w.get_active()))
            self.controls[key] = check; guides.append(check)
        row('Overlay guides', 'Default guides on the Output preview.', guides)
        row('Open folder after export', 'Show the finished files when an export completes.',
            switch('open-folder-after-export', 'Open folder after export'))
        row('Detect lens profiles', 'Apply a matching lens profile when importing photos.',
            switch('lens-auto-apply', 'Detect lens profiles'))

        self.template = Gtk.Entry(width_chars=14, css_classes=['monospace'])
        self.template.update_property([Gtk.AccessibleProperty.LABEL], ['Export file name template'])
        self.template.connect('changed', self._template_changed)
        self.template.connect('activate', lambda *_: self._commit_template())
        focus = Gtk.EventControllerFocus()
        focus.connect('leave', lambda *_: self._commit_template())
        self.template.add_controller(focus)
        presets = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._presets = Gtk.MenuButton(icon_name='pan-down-symbolic', tooltip_text='File name presets',
                                       popover=Gtk.Popover(child=presets))
        for value, label in TEMPLATE_PRESETS.items():
            button = Gtk.Button(label=label, css_classes=['flat'])
            button.connect('clicked', lambda _, v=value: (self._presets.popdown(), self.template.set_text(v),
                                                          self._commit_template()))
            presets.append(button)
        template_box = Gtk.Box(css_classes=['linked'])
        template_box.append(self.template); template_box.append(self._presets)
        self.template_example = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label', 'monospace'])
        row('Export file names', 'Fields: {prefix}, {sequence}, {folder}, {codec}, {fps}, {size}.', template_box, self.template_example)

        preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12)
        preview.append(Gtk.Label(label='Preview', xalign=0, css_classes=['heading']))
        toolbar = Gtk.Box(spacing=6, halign=Gtk.Align.END, css_classes=['toolbar-preview'])
        toolbar.update_property([Gtk.AccessibleProperty.LABEL], ['Toolbar preview'])
        self._toolbar_preview = []
        for name, label in (('project', 'Project'), ('save', 'Save'), ('preferences', 'Preferences')):
            image = Gtk.Image.new_from_file(str(ICONS / f'{name}.svg')); image.set_pixel_size(20)
            button = Gtk.Button(child=image, can_focus=False, can_target=False, css_classes=['flat'])
            self._toolbar_preview.append((button, image, label)); toolbar.append(button)
        toolbar.append(Gtk.Button(label='Export', can_focus=False, can_target=False, css_classes=['suggested-action']))
        # The preview may clip rather than widen the window when labels are long.
        preview.append(Gtk.ScrolledWindow(child=toolbar, hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                          vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True))
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN,
                                   height_request=170, css_classes=['trim-preview'])
        if owner.preview_pixbuf is not None:
            self.picture.set_paintable(Gdk.Texture.new_for_pixbuf(owner.preview_pixbuf))
        self.preview_frame = Gtk.Overlay(child=self.picture)
        self.frame_info = Gtk.Label(halign=Gtk.Align.END, valign=Gtk.Align.END,
                                    margin_end=8, margin_bottom=8, css_classes=['monospace', 'numeric'])
        self.preview_frame.add_overlay(self.frame_info)
        preview.append(self.preview_frame)
        self.meters = Gtk.Label(xalign=0, css_classes=['dim-label', 'monospace', 'numeric'])
        preview.append(self.meters)
        self.folders_title = Gtk.Label(label='Startup folders', xalign=0, margin_top=8, css_classes=['dim-label'])
        preview.append(self.folders_title)
        self.folders = Gtk.Grid(column_spacing=16, row_spacing=4)
        self.folder_labels = {}
        for index, (title, key) in enumerate((('Import', 'last-input-folder'), ('Export', 'last-output-folder'))):
            self.folders.attach(Gtk.Label(label=title, xalign=0), 0, index, 1, 1)
            value = Gtk.Label(xalign=0, hexpand=True, ellipsize=2, selectable=True)
            self.folders.attach(value, 1, index, 1, 1); self.folder_labels[key] = value
        preview.append(self.folders); pair.append(preview)

        resources = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=10)
        backend = Choice({'cpu':'CPU', 'auto':'Automatic', 'cuda':'NVIDIA CUDA', 'hip':'AMD HIP (unqualified)'})
        backend.connect('changed', lambda w: self.change('processing-backend', w.get_active_id()))
        cache = Gtk.SpinButton.new_with_range(128, 5120, 128)
        cache.set_numeric(True)
        cache.connect('value-changed', lambda w: self.change('preview-cache-mib', w.get_value_as_int()))
        cache_box = Gtk.Box(spacing=8)
        cache_box.append(cache); cache_box.append(Gtk.Label(label='MiB', css_classes=['dim-label']))
        for key, label, control, widget in (('processing-backend', 'Processing backend', backend, backend),
                                            ('preview-cache-mib', 'Preview disk cache', cache, cache_box)):
            line = Gtk.Box(spacing=12)
            line.append(Gtk.Label(label=label, xalign=0, hexpand=True, mnemonic_widget=control))
            line.append(widget); resources.append(line); self.controls[key] = control
        usage = Gtk.Box(spacing=12)
        self.cache_usage = Gtk.Label(xalign=0, hexpand=True, css_classes=['dim-label', 'numeric'])
        self.clear_cache = Gtk.Button(label='Clear cache', sensitive=hasattr(owner, 'clear_preview_cache'))
        self.clear_cache.connect('clicked', self._clear_cache)
        usage.append(self.cache_usage); usage.append(self.clear_cache); resources.append(usage)
        note = 'Applies to new jobs and playback sessions. Existing memory and disk safeguards stay in force. With Automatic or NVIDIA CUDA, Lens, Straighten and Warp exports run on the GPU; Pan & Zoom alone and previews stay on the CPU. GPU processing requires a compatible installation.'
        if os.environ.get('TIMELAPSE_BACKEND'):
            note += f" This session overrides the backend with {os.environ['TIMELAPSE_BACKEND']}."
        resources.append(Gtk.Label(label=note, wrap=True, xalign=0, css_classes=['dim-label']))
        self.resources = Gtk.Expander(label='Processing and preview cache', child=resources)
        self.resources.connect('notify::expanded', lambda w, _: w.get_expanded() and self._refresh_usage())
        body.append(self.resources)
        self.error = Gtk.Label(xalign=0, wrap=True, css_classes=['error'])
        body.append(self.error)

        root.append(Gtk.Separator())
        footer = Gtk.Box(spacing=12, css_classes=['prefs-footer'])
        reset = Gtk.Button(label='Reset to defaults', hexpand=True, halign=Gtk.Align.START)
        reset.connect('clicked', self._confirm_reset)
        done = Gtk.Button(label='Done', css_classes=['suggested-action'])
        done.connect('clicked', lambda *_: self.close())
        footer.append(reset); footer.append(done); root.append(footer)

        self.sync()
        self._update_meters()
        self._meter_source = GLib.timeout_add_seconds(2, self._update_meters)
        self._handler = owner.settings_store.connect('changed', lambda *_: self.sync()) if owner.settings_store else None
        self.connect('close-request', self._closed)

    def _closed(self, *_):
        self._commit_template()  # Escape or the close button must not drop an edited name template
        self._open = False
        if self._meter_source:
            GLib.source_remove(self._meter_source)
            self._meter_source = 0
        if self._handler is not None:
            self.owner.settings_store.disconnect(self._handler)
            self._handler = None
        self.owner._preferences_window = None
        return False

    def change(self, key, value):
        if self._syncing: return
        try:
            update_preferences({key:value}, expected_revision=self._snapshot['revision'],
                               settings=self.owner.settings_store)
            self.error.set_label('')
        except (OSError, ValueError, RuntimeError) as error:
            self.error.set_label(str(error))
        self.sync()

    def _template_problem(self, text):
        try:
            _validate({'export-name-template': text})
        except ValueError as error:
            return str(error)
        return None

    def _template_changed(self, entry):
        text = entry.get_text()
        if not self._syncing:
            self._template_dirty = text != self._snapshot['values']['export-name-template']
        problem = self._template_problem(text)
        self.template_example.set_label(problem or example_name(text, self._example_prefix()))
        self.template_example.set_css_classes(['error'] if problem else ['dim-label', 'monospace'])

    def _example_prefix(self):
        entry = getattr(self.owner, 'basename_entry', None)
        return (entry.get_text().strip() if entry is not None else '') or 'Studio drawing'

    def _commit_template(self):
        text = self.template.get_text()
        if not self._template_dirty or self._template_problem(text):
            return  # invalid text stays visible with its error and is never saved
        self._template_dirty = False
        self.change('export-name-template', text)

    def _confirm_reset(self, *_):
        dialog = Adw.AlertDialog(heading='Reset preferences?',
                                 body='Restore every preference to its default. Remembered folders are kept.')
        dialog.add_response('cancel', 'Cancel'); dialog.add_response('reset', 'Reset')
        dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel'); dialog.set_close_response('cancel')
        dialog.connect('response', lambda _, response: response == 'reset' and self._reset())
        dialog.present(self)

    def _reset(self):
        try:
            reset_preferences(settings=self.owner.settings_store, expected_revision=self._snapshot['revision'])
            self.error.set_label('')
            self._template_dirty = False
        except (OSError, ValueError, RuntimeError) as error:
            self.error.set_label(str(error))
        self.sync()

    def _update_meters(self):
        parts = [f'{name} {value:.0f}%' for name, value in (('CPU', get_cpu_usage()), ('RAM', get_memory_usage()))
                 if value is not None]
        self.meters.set_label(' · '.join(parts))
        self.meters.set_visible(bool(parts) and self._snapshot['values']['show-hardware-meters'])
        return GLib.SOURCE_CONTINUE

    def _refresh_usage(self):
        self.cache_usage.set_label('Measuring…')
        root = self.owner._preview_cache_root()

        def done(size):
            if self._open:
                self.cache_usage.set_label(f'Using {GLib.format_size_full(size, GLib.FormatSizeFlags.IEC_UNITS)}')
            return GLib.SOURCE_REMOVE
        threading.Thread(target=lambda: GLib.idle_add(done, cache_usage(root)), daemon=True,
                         name='preferences-cache-usage').start()

    def _clear_cache(self, *_):
        try:
            self.owner.clear_preview_cache()
            self.error.set_label('')
        except (OSError, RuntimeError) as error:
            self.error.set_label(f'Could not clear the cache: {error}')
        self._refresh_usage()

    def sync(self):
        self._snapshot = read_preferences(settings=self.owner.settings_store)
        values = self._snapshot['values']
        self._syncing = True
        try:
            for key, widget in self.controls.items():
                if key == 'toolbar-labels': (widget if values[key] else self._icons_button).set_active(True)
                elif isinstance(widget, (Gtk.Switch, Gtk.CheckButton)): widget.set_active(values[key])
                elif isinstance(widget, Gtk.SpinButton): widget.set_value(values[key])
                else: widget.set_active_id(values[key])
            if not self._template_dirty:
                self.template.set_text(values['export-name-template'])
        finally: self._syncing = False
        self._template_changed(self.template)
        for button, image, label in self._toolbar_preview:
            if values['toolbar-labels']: button.set_label(label)
            elif button.get_child() is not image: button.set_child(image)
        size = self.owner._preview_size
        self.frame_info.set_label(f'{size[0]} × {size[1]} · {self.owner.output_fps.get_value():g} fps' if size else 'Open a sequence to preview')
        self.frame_info.set_visible(values['show-canvas-overlay'])
        self.meters.set_visible(bool(self.meters.get_label()) and values['show-hardware-meters'])
        restore = values['restore-last-folders']
        self.folders_title.set_label('Startup folders' if restore else 'Start with empty folders.')
        self.folders.set_visible(restore)
        for key, label in self.folder_labels.items():
            path = home_path(values[key])
            label.set_label(path or 'Not set')
            label.set_tooltip_text(values[key] or None)
            label.set_css_classes([] if path else ['dim-label'])
