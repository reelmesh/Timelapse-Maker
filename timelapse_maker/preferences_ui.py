"""Application preferences, independent of creative project settings."""
import os
from pathlib import Path

from gi.repository import Gdk, Gtk

from .export_ui import Choice
from .preferences import read_preferences, update_preferences


class PreferencesWindow(Gtk.Window):
    def __init__(self, owner):
        super().__init__(title='Preferences', transient_for=owner, modal=True,
                         default_width=820, default_height=640)
        self.owner = owner
        self.controls = {}
        self._syncing = False
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                       margin_start=24, margin_end=24, margin_top=20, margin_bottom=20)
        self.set_child(root)
        root.append(Gtk.Label(label='Preferences', xalign=0, css_classes=['title-1']))
        root.append(Gtk.Label(label='Applies across projects on this device.', xalign=0,
                              css_classes=['dim-label']))
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        root.append(Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True))
        pair = Gtk.Box(spacing=24, homogeneous=True)
        body.append(pair)
        fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        pair.append(fields)
        for key, title, subtitle in (
            ('toolbar-labels', 'Toolbar labels', 'Show names for Project, Save and Preferences.'),
            ('restore-last-folders', 'Remember last folders', 'Restore import and export folders on startup.'),
            ('show-canvas-overlay', 'Show frame information', 'Show FPS and dimensions in the Timing preview.'),
            ('show-hardware-meters', 'Show hardware meters', 'Show CPU, memory and GPU usage when available.'),
        ):
            row = Gtk.Box(spacing=12)
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
            labels.append(Gtk.Label(label=title, xalign=0, css_classes=['heading']))
            labels.append(Gtk.Label(label=subtitle, xalign=0, wrap=True, css_classes=['dim-label']))
            row.append(labels)
            control = Gtk.Switch(valign=Gtk.Align.CENTER, css_classes=["deflicker-switch"])
            control.update_property([Gtk.AccessibleProperty.LABEL], [title])
            control.connect('notify::active', lambda w, _, k=key: self.change(k, w.get_active()))
            self.controls[key] = control
            row.append(control); fields.append(row)
        preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        preview.append(Gtk.Label(label='Preview', xalign=0, css_classes=['heading']))
        self.toolbar_preview = Gtk.Label(xalign=1)
        preview.append(self.toolbar_preview)
        self.picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN,
                                   height_request=170, css_classes=['trim-preview'])
        if owner.preview_pixbuf is not None:
            self.picture.set_paintable(Gdk.Texture.new_for_pixbuf(owner.preview_pixbuf))
        self.preview_frame = Gtk.Overlay(child=self.picture)
        self.frame_info = Gtk.Label(halign=Gtk.Align.END, valign=Gtk.Align.END,
                                   margin_end=8, margin_bottom=8, css_classes=['monospace'])
        self.preview_frame.add_overlay(self.frame_info)
        preview.append(self.preview_frame)
        self.meters = Gtk.Label(label='Sample meters · CPU 28% · RAM 4.1 GiB', xalign=0,
                                css_classes=['dim-label', 'monospace'])
        preview.append(self.meters)
        self.folders = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label'])
        preview.append(self.folders); pair.append(preview)
        resources = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=10)
        backend = Choice({'cpu':'CPU', 'auto':'Automatic', 'cuda':'NVIDIA CUDA', 'hip':'AMD HIP (unqualified)'})
        backend.connect('changed', lambda w: self.change('processing-backend', w.get_active_id()))
        cache = Gtk.SpinButton.new_with_range(128, 5120, 128)
        cache.set_numeric(True)
        cache.connect('value-changed', lambda w: self.change('preview-cache-mib', w.get_value_as_int()))
        for key, label, control in (('processing-backend', 'Processing backend', backend),
                                    ('preview-cache-mib', 'Preview disk cache · MiB', cache)):
            row = Gtk.Box(spacing=12)
            row.append(Gtk.Label(label=label, xalign=0, hexpand=True, mnemonic_widget=control))
            row.append(control); resources.append(row); self.controls[key] = control
        note = 'Applies to new jobs and playback sessions. Existing memory and disk safeguards stay in force. CPU is required for Lens, Straighten, Warp and Pan & Zoom; GPU processing requires a compatible installation.'
        if os.environ.get('TIMELAPSE_BACKEND'):
            note += f" This session overrides the backend with {os.environ['TIMELAPSE_BACKEND']}."
        resources.append(Gtk.Label(label=note, wrap=True, xalign=0, css_classes=['dim-label']))
        self.resources = Gtk.Expander(label='Processing and preview cache', child=resources)
        body.append(self.resources)
        self.error = Gtk.Label(xalign=0, wrap=True, css_classes=['error'])
        body.append(self.error)
        done = Gtk.Button(label='Done', halign=Gtk.Align.END, css_classes=['suggested-action'])
        done.connect('clicked', lambda *_: self.close()); root.append(done)
        self.sync()
        self._handler = owner.settings_store.connect('changed', lambda *_: self.sync()) if owner.settings_store else None
        self.connect('close-request', self._closed)

    def _closed(self, *_):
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

    def sync(self):
        self._snapshot = read_preferences(settings=self.owner.settings_store)
        values = self._snapshot['values']
        self._syncing = True
        try:
            for key, widget in self.controls.items():
                if isinstance(widget, Gtk.Switch): widget.set_active(values[key])
                elif isinstance(widget, Gtk.SpinButton): widget.set_value(values[key])
                else: widget.set_active_id(values[key])
        finally: self._syncing = False
        self.toolbar_preview.set_label('Project     Save     Preferences     Export' if values['toolbar-labels']
                                       else '▱       ▣       ⚙       Export')
        size = self.owner._preview_size
        self.frame_info.set_label(f'{size[0]} × {size[1]} · {self.owner.output_fps.get_value():g} fps' if size else 'Open a sequence to preview')
        self.frame_info.set_visible(values['show-canvas-overlay'])
        self.meters.set_visible(values['show-hardware-meters'])
        folders = '\n'.join(f'{title}   {Path(values[key]).name or "Not set"}' for title,key in
                            (('Import','last-input-folder'), ('Export','last-output-folder')))
        self.folders.set_label(folders if values['restore-last-folders'] else 'Start with empty folders.')
