"""Application preferences, independent of creative project settings."""
import os
from pathlib import Path
import threading

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .window_lifetime import own_controller, release_dialog
from .export_ui import Choice, ChoiceButtons
from .monitoring import get_cpu_usage, get_memory_usage
from .preferences import _validate, read_preferences, reset_preferences, update_preferences
from .resources import PROFILE_LABELS, PROFILE_NOTES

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


def open_folder(parent, path, callback):
    Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(parent, None, callback)


def proxy_size(size):
    """Proxy sizes in the budget's unit (GB = GiB); small stores in MB so they never read as 0.0 GB."""
    return f'{size / 2**30:.1f} GB' if size >= 2**30 else f'{size / 2**20:.0f} MB'


def gigabytes(size):
    """Bytes as GB (= GiB) with one decimal, dropping a trailing .0: 38.4, 50."""
    return f'{size / 2**30:.1f}'.removesuffix('.0')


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
        own_controller(self, escape)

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

        def row(title, subtitle, control, extra=None, parent=fields):
            line = Gtk.Box(spacing=12, css_classes=['prefs-row'])
            labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
            labels.append(Gtk.Label(label=title, xalign=0, css_classes=['heading']))
            labels.append(Gtk.Label(label=subtitle, xalign=0, wrap=True, css_classes=['dim-label']))
            if extra is not None: labels.append(extra)
            line.append(labels)
            control.set_valign(Gtk.Align.CENTER)
            line.append(control); parent.append(line)

        self._auto = {}  # budget key -> its Automatic switch; the key stores 0 for Automatic

        def budget(key, name, subtitle, parent, show, refresh, *, bounds=(1, 2000, 1), seed=20, unit='GB'):
            auto = Gtk.Switch(css_classes=['deflicker-switch'])
            auto.update_property([Gtk.AccessibleProperty.LABEL], [f'Automatic {name.lower()}'])
            spin = Gtk.SpinButton.new_with_range(*bounds)
            spin.set_numeric(True)
            spin.set_value(seed)
            spin.update_property([Gtk.AccessibleProperty.LABEL], [name])
            spin.connect('value-changed', lambda w: self._syncing or (self.change(key, w.get_value_as_int()), show()))
            auto.connect('notify::active', lambda w, _: self._syncing or (
                self.change(key, 0 if w.get_active() else spin.get_value_as_int()),
                refresh()))  # remeasure the automatic allowance before applying the new cap
            label = Gtk.Label(xalign=0, css_classes=['dim-label', 'numeric'])
            box = Gtk.Box(spacing=8)
            for widget in (Gtk.Label(label='Automatic', css_classes=['dim-label']), auto, spin,
                           Gtk.Label(label=unit, css_classes=['dim-label'])):
                box.append(widget)
            row(name, subtitle, box, label, parent)
            self.controls[key] = spin; self._auto[key] = auto
            return auto, label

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
        own_controller(self.template, focus)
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

        fields.append(Gtk.Label(label='Appearance', xalign=0, margin_top=12, css_classes=['heading']))
        scale = Gtk.SpinButton.new_with_range(50, 200, 5)
        scale.set_numeric(True)
        scale.update_property([Gtk.AccessibleProperty.LABEL], ['Interface scale'])
        scale.connect('value-changed', lambda w: self.change('interface-scale', w.get_value_as_int() / 100))
        self.controls['interface-scale'] = scale
        scale_box = Gtk.Box(spacing=8)
        scale_box.append(scale); scale_box.append(Gtk.Label(label='%', css_classes=['dim-label']))
        row('Interface scale', 'Match your system display scaling; smaller fits more workspace.', scale_box)
        icons = ChoiceButtons({'color': 'Color', 'mono': 'Monochrome'})
        icons.update_property([Gtk.AccessibleProperty.LABEL], ['Icons'])
        icons.connect('changed', lambda w: self.change('icon-style', w.get_active_id()))
        self.controls['icon-style'] = icons
        row('Icons', 'Color tints tool and page icons by family.', icons)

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

        storage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        storage.append(Gtk.Label(label='Storage', xalign=0, css_classes=['title-4']))
        storage.append(Gtk.Label(label='Project recovery', xalign=0, margin_top=12, css_classes=['heading']))
        for key, label, detail, minimum, maximum in (
                ('autosave-minutes', 'Autosave interval', 'Minutes between separate recovery copies. Set to 0 to turn off.', 0, 120),
                ('backup-count', 'Previous saves', 'Keep this many earlier saves beside each project. Set to 0 to turn off.', 0, 100),
                ('backup-mib', 'Version storage', 'MiB per project for each archive. Named snapshots stay protected.', 16, 4096),
                ('history-count', 'Saved history', 'Undo and redo steps kept after closing. Set to 0 for this session only.', 0, 100)):
            spin = Gtk.SpinButton.new_with_range(minimum, maximum, 1)
            spin.set_numeric(True)
            spin.update_property([Gtk.AccessibleProperty.LABEL], [label])
            spin.connect('value-changed', lambda w, name=key: self.change(name, w.get_value_as_int()))
            self.controls[key] = spin
            row(label, detail, spin, parent=storage)
        storage.append(Gtk.Label(label='Cache', xalign=0, margin_top=12, css_classes=['heading']))
        self.cache_folders = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6)
        self.add_cache_folder = Gtk.Button(label='Add folder…')
        self.add_cache_folder.connect('clicked', lambda *_: Gtk.FileDialog(title='Choose cache folder').select_folder(
            self, None, self._cache_folder_chosen))
        row('Cache locations', 'Try these folders in order, then use local storage. Removing a location keeps its files.',
            self.add_cache_folder, self.cache_folders, storage)
        idle = Gtk.SpinButton.new_with_range(0, 3650, 1)
        idle.set_numeric(True)
        idle.update_property([Gtk.AccessibleProperty.LABEL], ['Days before unused cache entries expire'])
        idle.connect('value-changed', lambda w: self.change('cache-idle-days', w.get_value_as_int()))
        self.controls['cache-idle-days'] = idle
        row('Expire unused caches', 'Days since last use. Set to 0 to turn off expiry.', idle, parent=storage)
        storage.append(Gtk.Label(label='Proxy media', xalign=0, margin_top=12, css_classes=['heading']))
        usage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=4,
                        visible=hasattr(owner, 'proxy_media_summary'))
        self.proxy_usage = Gtk.Label(xalign=0, css_classes=['dim-label', 'numeric'])
        self.proxy_level = Gtk.LevelBar(min_value=0, max_value=1, width_request=280, halign=Gtk.Align.START)
        self.proxy_level.update_property([Gtk.AccessibleProperty.LABEL], ['Proxy disk budget used'])
        usage.append(self.proxy_usage); usage.append(self.proxy_level)
        buttons = Gtk.Box(spacing=6)
        self.open_proxies = Gtk.Button(label='Open folder')
        self.open_proxies.connect('clicked', self._open_proxy_folder)
        self.remove_proxies = Gtk.Button(label='Remove unused',
                                         tooltip_text="Keeps the open project's proxies and removes the rest.")
        self.remove_proxies.connect('clicked', lambda *_: self._proxy_operation(
            'remove_unused_proxy_media', 'Removing…', 'Could not remove unused proxies'))
        self.clear_proxies = Gtk.Button(label='Clear all…', css_classes=['destructive-action'])
        self.clear_proxies.connect('clicked', self._confirm_clear_proxies)
        self._proxy_buttons = ((self.open_proxies, 'proxy_media_folder'), (self.remove_proxies, 'remove_unused_proxy_media'),
                               (self.clear_proxies, 'clear_proxy_media'))
        for button, name in self._proxy_buttons:
            button.set_sensitive(hasattr(owner, name)); buttons.append(button)
        row('Stored proxies', 'Viewer-sized copies used for scrubbing and playback.', buttons, usage, storage)
        quality = Choice({'low': 'Low', 'medium': 'Medium', 'high': 'High'})
        quality.set_properties(hexpand=False, width_request=200)  # a row control, not a full-width field
        quality.update_property([Gtk.AccessibleProperty.LABEL], ['Proxy quality'])
        quality.connect('changed', lambda w: self.change('proxy-quality', w.get_active_id()))
        row('Proxy quality', 'Higher quality uses more disk space.', quality, parent=storage)
        self.proxy_auto, self.proxy_budget_label = budget(
            'proxy-disk-gib', 'Proxy disk budget', 'Space proxies may use on this device.', storage,
            lambda: self._proxy_summary is not None and self._show_proxy_usage(), self._refresh_proxy_usage)
        on_open = Choice({'ask': 'Ask', 'build': 'Build now', 'viewed': 'Build when viewed'})
        on_open.set_properties(hexpand=False, width_request=200)
        on_open.update_property([Gtk.AccessibleProperty.LABEL], ['When proxies are missing'])
        on_open.connect('changed', lambda w: self.change('proxy-on-open', w.get_active_id()))
        row('When proxies are missing', 'On opening a project whose proxies were removed.', on_open, parent=storage)
        self.controls.update({'proxy-quality': quality, 'proxy-on-open': on_open})

        renders = hasattr(owner, 'render_cache_summary')
        storage.append(Gtk.Label(label='Rendered effects', xalign=0, margin_top=12, css_classes=['heading'],
                                 visible=renders))
        render_usage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=4)
        self.render_usage = Gtk.Label(xalign=0, css_classes=['dim-label', 'numeric'])
        self.render_level = Gtk.LevelBar(min_value=0, max_value=1, width_request=280, halign=Gtk.Align.START)
        self.render_level.update_property([Gtk.AccessibleProperty.LABEL], ['Render cache budget used'])
        render_usage.append(self.render_usage); render_usage.append(self.render_level)
        render_buttons = Gtk.Box(spacing=6)
        self.open_renders = Gtk.Button(label='Open folder')
        self.open_renders.connect('clicked', self._open_render_folder)
        self.clear_renders = Gtk.Button(label='Clear…', css_classes=['destructive-action'])
        self.clear_renders.connect('clicked', self._confirm_clear_renders)
        self._render_buttons = ((self.open_renders, 'render_cache_folder'), (self.clear_renders, 'clear_render_cache'))
        for button, _ in self._render_buttons:
            render_buttons.append(button)
        render_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=renders)
        row('Stored renders', 'Finished frames used for smooth scrubbing with effects.', render_buttons,
            render_usage, render_rows)
        self.render_auto, self.render_budget_label = budget(
            'render-cache-gib', 'Render cache budget', 'Space rendered frames may use on this device.', render_rows,
            lambda: self._render_summary is not None and self._show_render_usage(), self._refresh_render_usage)
        storage.append(render_rows)

        storage.append(Gtk.Label(label='Working files', xalign=0, margin_top=12, css_classes=['heading']))
        cache = Gtk.SpinButton.new_with_range(128, 5120, 128)
        cache.set_numeric(True)
        cache.update_property([Gtk.AccessibleProperty.LABEL], ['Preview disk cache'])
        cache.connect('value-changed', lambda w: self.change('preview-cache-mib', w.get_value_as_int()))
        self.controls['preview-cache-mib'] = cache
        cache_box = Gtk.Box(spacing=8)
        cache_box.append(cache); cache_box.append(Gtk.Label(label='MiB', css_classes=['dim-label']))
        self.clear_cache = Gtk.Button(label='Clear cache', sensitive=hasattr(owner, 'clear_preview_cache'))
        self.clear_cache.connect('clicked', self._clear_cache)
        cache_box.append(self.clear_cache)
        self.cache_usage = Gtk.Label(xalign=0, css_classes=['dim-label', 'numeric'])
        row('Preview disk cache', 'Stills and analysis used while editing; rebuilt automatically.',
            cache_box, self.cache_usage, storage)
        body.append(storage)

        from .frame_review import RULES
        review = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12)
        review.append(Gtk.Label(label='Photo review', xalign=0, css_classes=['title-4']))
        mode = Choice({'suggest': 'Ask for approval', 'report': 'Report only', 'automatic': 'Automatic'})
        mode.set_properties(hexpand=False, width_request=220)
        mode.update_property([Gtk.AccessibleProperty.LABEL], ['When reviewing a sequence'])
        mode.connect('changed', lambda w: self.change('review-policy', w.get_active_id()))
        self.controls['review-policy'] = mode
        row('When reviewing a sequence', 'Automatic marks strong findings from selected rules when you start a review.',
            mode, parent=review)
        self.review_rules = {}
        self.review_options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        checks = Gtk.Grid(column_homogeneous=True, column_spacing=16, row_spacing=6)
        for i, (rule, title) in enumerate(RULES.items()):
            control = Gtk.CheckButton(label=title)
            self.review_rules[rule] = control
            control.connect('toggled', lambda *_: self.change('review-automatic-rules',
                            ','.join(key for key, check in self.review_rules.items() if check.get_active())))
            checks.attach(control, i % 2, i // 2, 1, 1)
        self.review_options.append(checks)
        row('Exclude exact duplicates', 'Shorten the clip by cutting later identical takes. Originals stay on disk.',
            switch('review-exclude-duplicates', 'Exclude exact duplicates'), parent=self.review_options)
        review.append(self.review_options)
        body.append(review)

        performance = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12)
        performance.append(Gtk.Label(label='Performance', xalign=0, css_classes=['title-4']))
        def profile_choice(key, title, choices, note, parent, extra=None):
            control = Choice(choices)
            control.set_properties(hexpand=False, width_request=220)
            control.update_property([Gtk.AccessibleProperty.LABEL], [title])
            control.connect('changed', lambda w: self._syncing or (
                self.change(key, w.get_active_id()), self._refresh_performance()))
            self.controls[key] = control
            row(title, note, control, extra, parent)

        self.profile_note = Gtk.Label(xalign=0, wrap=True, margin_top=4)
        profile_choice('resource-profile', 'Resource profile', PROFILE_LABELS,
                       'Applies to new workers. Safety limits always take precedence.', performance, self.profile_note)
        profile_choice('delivery-mode', 'During delivery',
                       {'exclusive': 'Exclusive', 'background': 'Background', 'adaptive': 'Adaptive'},
                       'Background reserves CPU for editing. Adaptive also yields during interaction or memory pressure. '
                       'Playback stays stopped in every mode. Changes apply to the next run.', performance)
        self.custom_profile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for key, name, description, bounds, seed, unit in (
            ('worker-threads', 'CPU threads', 'Maximum threads per native processing stage.', (1, 8, 1), 4, ''),
            ('worker-memory-mib', 'Worker memory', 'Lower limits can disable GPU work.', (4096, 1048576, 256), 4096, 'MiB'),
            ('worker-vram-mib', 'Video memory', 'Shared with other applications.', (1, 1048576, 128), 1024, 'MiB'),
        ):
            budget(key, name, description, self.custom_profile, self._queue_profile_refresh,
                   self._queue_profile_refresh, bounds=bounds, seed=seed, unit=unit)
        profile_choice('worker-priority', 'Worker priority', {'normal': 'Normal', 'low': 'Lower'},
                       'Background effects always yield to active work.', self.custom_profile)
        performance.append(self.custom_profile)
        backend = Choice({'auto': 'Automatic', 'cpu': 'CPU', 'cuda': 'NVIDIA (CUDA)', 'hip': 'AMD HIP (untested)'})
        backend.set_properties(hexpand=False, width_request=200)
        backend.update_property([Gtk.AccessibleProperty.LABEL], ['Processing device'])
        backend.connect('changed', lambda w: self._syncing or (self.change('processing-backend', w.get_active_id()),
                                                               self._refresh_performance()))
        self.controls['processing-backend'] = backend
        note = ('Automatic uses the NVIDIA card for previews and exports when it passes the hardware check and the GPU '
                'safety limit is in force; otherwise the CPU. Applies to new jobs.')
        if os.environ.get('TIMELAPSE_BACKEND'):
            note += f" This session overrides the backend with {os.environ['TIMELAPSE_BACKEND']}."
        measured = hasattr(owner, 'performance_summary')
        device = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=4, visible=measured)
        self.device_status = Gtk.Label(xalign=0, wrap=True)
        self.device_reasons = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label'])
        self.support_tag = Gtk.Label(halign=Gtk.Align.START, css_classes=['badge'])
        for widget in (self.device_status, self.device_reasons, self.support_tag):
            device.append(widget)
        row('Processing device', note, backend, device, performance)
        self.performance_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False)
        self.profile_status = Gtk.Grid(column_spacing=16, row_spacing=4, margin_top=8)
        self.profile_details = Gtk.Expander(label='Effective limits and hardware roles', child=self.profile_status,
                                            margin_top=8, margin_bottom=8)
        self.performance_rows.append(self.profile_details)
        self.memory_text = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label', 'numeric'])
        self.memory_note = Gtk.Label(label='No GPU memory safety limit is in force', xalign=0, wrap=True,
                                     css_classes=['dim-label'])
        memory = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        memory.append(self.memory_text); memory.append(self.memory_note)
        row('Memory', 'The most the app may use; nothing is reserved up front.', Gtk.Box(), memory,
            self.performance_rows)
        self.hardware_text = Gtk.Label(xalign=0, wrap=True, selectable=True, css_classes=['dim-label', 'numeric'])
        self.limit_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)  # hidden for owners without containment
        self.limit_detail = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label'])
        self.limit_status = Gtk.Label(xalign=0, wrap=True, selectable=True, visible=False)
        limit_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        limit_text.append(self.limit_detail); limit_text.append(self.limit_status)
        self.enable_limit = Gtk.Button(label='Enable…')
        self.enable_limit.update_property([Gtk.AccessibleProperty.LABEL], ['Enable the GPU safety limit'])
        self.enable_limit.connect('clicked', self._confirm_gpu_limit)
        row('GPU safety limit', 'A kernel memory limit for this app; GPU work needs it.', self.enable_limit,
            limit_text, self.limit_row)
        self.performance_rows.append(self.limit_row)
        row('Hardware', 'Detected on this device.', Gtk.Box(), self.hardware_text, self.performance_rows)
        row('Render on battery', 'Background rendering of effects normally pauses on battery to save power.',
            switch('render-on-battery', 'Render effects on battery'), parent=performance)
        performance.append(self.performance_rows)
        self.benchmark = Gtk.Button(label='Measure copy speed')
        self.benchmark.connect('clicked', self._benchmark)
        self.benchmark_status = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label', 'numeric'])
        row('CPU frame copy', 'Measures 21 synthetic 1080p RGB copies in memory. Excludes decoding and display.',
            self.benchmark, self.benchmark_status, performance)
        self.copy_report = Gtk.Button(label='Copy diagnostic report', sensitive=hasattr(owner, 'diagnose_report'))
        self.copy_report.update_property([Gtk.AccessibleProperty.LABEL], ['Copy diagnostic report'])
        self.copy_report.connect('clicked', self._copy_report)
        self.report_status = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label'])
        row('Diagnostic report', 'Hardware, drivers and budgets, with user names and paths removed.',
            self.copy_report, self.report_status, performance)
        body.append(performance)
        self.error = Gtk.Label(xalign=0, wrap=True, css_classes=['error'])
        body.append(self.error)

        root.append(Gtk.Separator())
        footer = Gtk.Box(spacing=12, css_classes=['prefs-footer'])
        reset = Gtk.Button(label='Reset to defaults', hexpand=True, halign=Gtk.Align.START)
        reset.connect('clicked', self._confirm_reset)
        done = Gtk.Button(label='Done', css_classes=['suggested-action'])
        done.connect('clicked', lambda *_: self.close())
        footer.append(reset); footer.append(done); root.append(footer)

        self._usage_generation = 0
        self._proxy_summary = self._proxy_budget = None
        self._proxy_generation = 0
        self._render_summary = None
        self._render_generation = 0
        self._performance_generation = 0
        self._profile_refresh = None
        self._cache_paths = None
        self.sync()
        self._refresh_proxy_usage()
        self._refresh_render_usage()
        self._refresh_performance()
        if hasattr(owner, '_preview_cache_root'):
            self._refresh_usage()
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
        if self._profile_refresh is not None:
            GLib.source_remove(self._profile_refresh)
            self._profile_refresh = None
        if self._handler is not None:
            self.owner.settings_store.disconnect(self._handler)
            self._handler = None
        self.owner._preferences_window = None
        GLib.idle_add(release_dialog, self)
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
        if key == 'cache-roots':
            self._refresh_proxy_usage()
            self._refresh_render_usage()

    def _available(self, key):
        settings = self.owner.settings_store
        return settings is not None and settings.props.settings_schema.has_key(key) and settings.is_writable(key)

    def _cache_folder_chosen(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        if not self._open or not folder:
            return
        path = folder.get_path()
        if not path or len(path.splitlines()) != 1 or path.strip() != path:
            self.error.set_label('Choose a local folder with a single-line path.')
            return
        if path not in self._cache_paths:
            self.change('cache-roots', '\n'.join((*self._cache_paths, path)))

    def _change_cache_folder(self, index, offset):
        paths = list(self._cache_paths)
        path = paths.pop(index)
        if offset:
            paths.insert(index + offset, path)
        self.change('cache-roots', '\n'.join(paths))

    def _show_cache_folders(self, value):
        from .cache_storage import parse_cache_roots
        try:
            paths = tuple(map(str, parse_cache_roots(value)))
        except ValueError as error:
            paths = ()
            self.error.set_label(str(error))
        writable = self._available('cache-roots')
        self.add_cache_folder.set_sensitive(writable and len(paths) < 8)
        if paths == self._cache_paths:
            return
        self._cache_paths = paths
        while (item := self.cache_folders.get_first_child()) is not None:
            self.cache_folders.remove(item)
        for index, path in enumerate(paths):
            box = Gtk.Box(spacing=4)
            box.append(Gtk.Label(label=home_path(path), xalign=0, hexpand=True, ellipsize=2, tooltip_text=path))
            for step, icon, name in ((-1, 'go-up', 'Move up'), (1, 'go-down', 'Move down'), (0, 'list-remove', 'Remove')):
                button = Gtk.Button(icon_name=f'{icon}-symbolic', css_classes=['flat'], tooltip_text=name,
                                    sensitive=writable and 0 <= index + step < len(paths))
                button.update_property([Gtk.AccessibleProperty.LABEL], [f'{name} {home_path(path)}'])
                button.connect('clicked', lambda _, i=index, offset=step: self._change_cache_folder(i, offset))
                box.append(button)
            self.cache_folders.append(box)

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
        self._refresh_performance()
        self._refresh_proxy_usage()
        self._refresh_render_usage()

    def _update_meters(self):
        parts = [f'{name} {value:.0f}%' for name, value in (('CPU', get_cpu_usage()), ('RAM', get_memory_usage()),
                                                           ('GPU', getattr(self.owner, '_gpu_value', None)))
                 if value is not None]
        self.meters.set_label(' · '.join(parts))
        self.meters.set_visible(bool(parts) and self._snapshot['values']['show-hardware-meters'])
        return GLib.SOURCE_CONTINUE

    def _probe(self, name, measure, done):
        """Complete on GTK even when a worker cannot start. A closed window ignores late results."""
        def finish(result, error=None):
            if self._open:
                done(result, error)
            return GLib.SOURCE_REMOVE

        def work():
            try:
                # Even skipped work returns its last window reference to GTK.
                result = measure() if self._open else None
            except Exception as error:
                GLib.idle_add(finish, None, error)
            else:
                GLib.idle_add(finish, result)

        if self._open:
            try:
                threading.Thread(target=work, daemon=True, name=f'preferences-{name}').start()
            except (RuntimeError, OSError, MemoryError) as error:
                finish(None, error)

    def _refresh_usage(self):
        self._usage_generation += 1
        generation = self._usage_generation
        self.cache_usage.set_label('Measuring…')
        root = self.owner._preview_cache_root()

        def done(size, error):
            if generation != self._usage_generation:
                return
            if error is not None:
                self.cache_usage.set_label('Could not measure preview cache')
            else:
                self.cache_usage.set_label(f'Using {GLib.format_size_full(size, GLib.FormatSizeFlags.IEC_UNITS)}')
        self._probe('cache-usage', lambda: cache_usage(root), done)

    def _clear_cache(self, *_):
        try:
            self.owner.clear_preview_cache()
            self.error.set_label('')
        except (OSError, RuntimeError) as error:
            self.error.set_label(f'Could not clear the cache: {error}')
        self._refresh_usage()

    def _refresh_proxy_usage(self):
        """Measure proxies; the owner also calls this when an asynchronous remove or clear finishes."""
        self._proxy_generation += 1
        generation = self._proxy_generation
        for button, name in self._proxy_buttons:
            button.set_sensitive(hasattr(self.owner, name))
        if not hasattr(self.owner, 'proxy_media_summary'):
            return
        self.proxy_usage.set_label('Measuring…')

        def done(result, error):
            # A newer refresh or a started remove/clear makes this measurement stale.
            if generation == self._proxy_generation:
                self._proxy_summary, self._proxy_budget = result if error is None else (None, None)
                self._show_proxy_usage()

        def measure():
            try:
                summary = self.owner.proxy_media_summary()
            except OSError:
                summary = None
            try:  # automatic allowance in bytes or None for owners without a measurement
                budget = self.owner.proxy_budget() if hasattr(self.owner, 'proxy_budget') else None
            except OSError:
                budget = None
            return summary, budget
        # A large proxy tree must not stall the dialog; the owner's measurement is a file walk.
        self._probe('proxy-usage', measure, done)

    def _show_proxy_usage(self):
        self._show_budget('proxy-disk-gib', self.proxy_budget_label, self._proxy_budget)
        if self._proxy_summary is None:
            self.proxy_usage.set_label('Could not measure proxies'); self.proxy_level.set_value(0)
            return
        size, folders = self._proxy_summary
        budget = self._effective_budget('proxy-disk-gib', self._proxy_budget)
        sequences = f'{folders} sequence{"" if folders == 1 else "s"}'
        if budget is not None:
            used = f'{size / 2**30:.1f}' if size >= 2**30 else proxy_size(size)
            self.proxy_usage.set_label(f'{used} of {gigabytes(budget)} GB · {sequences}')
        else:  # Automatic with an owner that cannot report its budget
            self.proxy_usage.set_label(f'{proxy_size(size)} · {sequences}')
        self.proxy_level.set_value(min(size / budget, 1) if budget else 0)

    def _proxy_operation(self, name, busy, failure):
        self._proxy_generation += 1  # ignore a measurement still running from before
        self._proxy_summary = None
        self.proxy_usage.set_label(busy)
        for button, _ in self._proxy_buttons:
            button.set_sensitive(False)
        try:
            getattr(self.owner, name)()
            self.error.set_label('')
        except (OSError, RuntimeError) as error:
            self.error.set_label(f'{failure}: {error}')
            self._refresh_proxy_usage()

    def _confirm_clear_proxies(self, *_):
        size = '' if self._proxy_summary is None else f' ({proxy_size(self._proxy_summary[0])})'
        dialog = Adw.AlertDialog(heading='Clear all proxies?',
                                 body=f'Every stored proxy{size} is removed. They rebuild when sequences are '
                                      'viewed again, which takes time.')
        dialog.add_response('cancel', 'Cancel'); dialog.add_response('clear', 'Clear')
        dialog.set_response_appearance('clear', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel'); dialog.set_close_response('cancel')
        dialog.connect('response', self._clear_proxies_response)
        self._clear_dialog = dialog  # tests answer it directly
        dialog.present(self)

    def _clear_proxies_response(self, _dialog, response):
        if response == 'clear':
            self._proxy_operation('clear_proxy_media', 'Clearing…', 'Could not clear proxies')

    def _refresh_render_usage(self):
        """Measure rendered frames off the GTK thread; the owner's summary is a file walk and statvfs."""
        self._render_generation += 1
        generation = self._render_generation
        for button, name in self._render_buttons:
            button.set_sensitive(hasattr(self.owner, name))
        if not hasattr(self.owner, 'render_cache_summary'):
            return
        self.render_usage.set_label('Measuring…')

        def done(summary, _error):
            if generation == self._render_generation:
                self._render_summary = summary
                self._show_render_usage()
        self._probe('render-usage', self.owner.render_cache_summary, done)

    def _show_render_usage(self):
        self._show_render_budget()
        if self._render_summary is None:
            self.render_usage.set_label('Could not measure rendered frames'); self.render_level.set_value(0)
            return
        used, budget = self._render_summary
        budget = self._effective_budget('render-cache-gib', budget)
        used_text = f'{used / 2**30:.1f}' if used >= 2**30 else proxy_size(used)
        self.render_usage.set_label(f'{used_text} of {gigabytes(budget)} GB')
        self.render_level.set_value(min(used / budget, 1) if budget > 0 else 0)

    def _show_render_budget(self):
        self._show_budget('render-cache-gib', self.render_budget_label,
                          None if self._render_summary is None else self._render_summary[1])

    def _effective_budget(self, key, automatic):
        """Manual budgets can only lower the measured allowance after reserves."""
        if self._auto[key].get_active():
            return automatic
        requested = self.controls[key].get_value_as_int() * 2**30
        return requested if automatic is None else min(automatic, requested)

    def _show_budget(self, key, label, budget):
        if not self._auto[key].get_active():
            limited = budget is not None and self.controls[key].get_value_as_int() * 2**30 > budget
            label.set_label(f'Available after reserves · {gigabytes(budget)} GB' if limited else '')
            return
        if budget is None:
            label.set_label('Automatic')
            return
        label.set_label(f'Automatic · currently {gigabytes(budget)} GB')
        # Turning Automatic off starts the manual cap at today's automatic value, not at a surprise 1 GB.
        syncing, self._syncing = self._syncing, True
        try:
            self.controls[key].set_value(min(max(round(budget / 2**30), 1), 2000))
        finally:
            self._syncing = syncing

    def _confirm_clear_renders(self, *_):
        size = '' if self._render_summary is None else f' ({proxy_size(self._render_summary[0])})'
        dialog = Adw.AlertDialog(heading='Clear rendered effects?',
                                 body=f'Every rendered frame{size} is removed. They render again in the '
                                      'background when you scrub, which takes time.')
        dialog.add_response('cancel', 'Cancel'); dialog.add_response('clear', 'Clear')
        dialog.set_response_appearance('clear', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel'); dialog.set_close_response('cancel')
        dialog.connect('response', self._clear_renders_response)
        self._clear_renders_dialog = dialog  # tests answer it directly
        dialog.present(self)

    def _clear_renders_response(self, _dialog, response):
        if response != 'clear':
            return
        self._render_generation += 1  # ignore a measurement still running from before
        self._render_summary = None
        self.render_usage.set_label('Clearing…')
        for button, _ in self._render_buttons:
            button.set_sensitive(False)
        try:
            self.owner.clear_render_cache()
            self.error.set_label('')
        except (OSError, RuntimeError) as error:
            self.error.set_label(f'Could not clear rendered effects: {error}')
        self._refresh_render_usage()

    def _queue_profile_refresh(self):
        if self._profile_refresh is not None:
            GLib.source_remove(self._profile_refresh)
        def update():
            self._profile_refresh = None
            self._refresh_performance()
            return GLib.SOURCE_REMOVE
        self._profile_refresh = GLib.timeout_add(200, update)

    def _benchmark(self, *_):
        if not self._open or not self.benchmark.get_sensitive():
            return
        if getattr(self.owner, '_playing', False) or getattr(self.owner, '_rendering', False):
            self.benchmark_status.set_label('Stop playback or wait for the export to finish.')
            return
        self.benchmark.set_sensitive(False)
        self.benchmark_status.set_label('Measuring…')

        def done(result, error):
            self.benchmark.set_sensitive(True)
            if error is not None:
                message = f'Could not measure frame copies. {error}'
            else:
                message = f"Median {result['median_ms']:.2f} ms · 95th percentile {result['p95_ms']:.2f} ms"
            self.benchmark_status.set_label(message)

        def measure():
            from .hardware import frame_copy_benchmark
            return frame_copy_benchmark()
        self._probe('frame-copy', measure, done)

    def _refresh_performance(self):
        """Probe hardware off the GTK thread; the owner's summary can take seconds."""
        if not hasattr(self.owner, 'performance_summary'):
            return
        self._performance_generation += 1
        generation = self._performance_generation
        self.device_status.set_label('Checking hardware…')
        for widget in (self.device_reasons, self.support_tag, self.performance_rows):
            widget.set_visible(False)

        def done(summary, error):
            if generation == self._performance_generation:
                self._show_performance(summary, error)
        self._probe('performance', self.owner.performance_summary, done)

    def _show_performance(self, summary, error):
        if error is not None:
            self.device_status.set_label(f'Could not check hardware: {error}')
            return
        gpus = summary['gpus']
        if summary['compute'] == 'cuda':
            name = next((gpu['name'] for gpu in gpus if 'nvidia' in (gpu['vendor'] or '').lower()), 'the NVIDIA GPU')
            status = f'Using {name} for effects'
        else:
            status = 'Using the CPU for effects'
        if summary['present']:
            status += f" · display on {summary['present']}"
        self.device_status.set_label(status)
        self.device_reasons.set_label('\n'.join(summary['reasons']))
        self.device_reasons.set_visible(bool(summary['reasons']))
        self.support_tag.set_label(summary['support']); self.support_tag.set_visible(True)
        budgets = summary['budgets']
        self.memory_text.set_label(f"Up to {proxy_size(budgets['ceiling'])} for editing · "
                                   f"{proxy_size(budgets['reserve'])} kept free for other apps · "
                                   f"frame cache up to {proxy_size(budgets['frame_cache'])}")
        containment = summary.get('containment')  # absent for older owners
        self.memory_note.set_visible(not budgets['contained'] and containment is None)  # the limit row says it
        self.limit_row.set_visible(containment is not None)
        self.limit_detail.set_label(summary.get('containment_detail', ''))
        self.enable_limit.set_visible(containment == 'installable')
        lines = [summary['cpu'], f"{proxy_size(summary['ram_total'])} memory"]
        lines += [f"{gpu['name']} · {proxy_size(gpu['vram_total'])} video memory" if gpu['vram_total'] else gpu['name']
                  for gpu in gpus]
        self.hardware_text.set_label('\n'.join(lines))
        details = summary.get('profile', {})
        while (item := self.profile_status.get_first_child()) is not None:
            self.profile_status.remove(item)
        for index, (key, value) in enumerate(details.items()):
            self.profile_status.attach(Gtk.Label(label=key, xalign=0, css_classes=['dim-label']), 0, index, 1, 1)
            self.profile_status.attach(Gtk.Label(label=str(value), xalign=0, wrap=True, selectable=True,
                                                 css_classes=['numeric']), 1, index, 1, 1)
        self.profile_details.set_visible(bool(details))
        self.performance_rows.set_visible(True)

    def _confirm_gpu_limit(self, *_):
        dialog = Adw.AlertDialog(
            heading='Enable the GPU safety limit?',
            body='Timelapse Maker will add a systemd setting for this app only: it may use at most half of this '
                 'computer\'s memory, never swap, and is closed as a whole if it goes over. Other apps are not '
                 'affected. It applies the next time you log in. You can remove it later by deleting the file.')
        dialog.add_response('cancel', 'Cancel'); dialog.add_response('enable', 'Enable')
        dialog.set_response_appearance('enable', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel'); dialog.set_close_response('cancel')
        dialog.connect('response', self._gpu_limit_response)
        self._limit_dialog = dialog  # tests answer it directly
        dialog.present(self)

    def _gpu_limit_response(self, _dialog, response):
        if response != 'enable':
            return
        try:
            message = f'Installed at {self.owner.enable_gpu_limit()}. Log out and back in to use the NVIDIA card.'
        except FileExistsError as error:
            message = (f'A different limit file already exists at {home_path(str(error.filename or error))}; '
                       'review it by hand.')
        except OSError as error:
            message = f'Could not install: {error}'
        self.limit_status.set_label(message); self.limit_status.set_visible(bool(message))
        self._refresh_performance()

    def _copy_report(self, *_):
        if not self._open or not self.copy_report.get_sensitive():
            return
        self.copy_report.set_sensitive(False)
        self.report_status.set_label('Preparing report…')

        def done(report, error):
            self.copy_report.set_sensitive(True)
            if error is not None:
                self.report_status.set_label(f'Could not prepare the report: {error}')
            else:
                self.get_clipboard().set(report)
                self.report_status.set_label('Report copied — attach it to a GitHub issue')
        self._probe('diagnose', self.owner.diagnose_report, done)

    def _open_proxy_folder(self, *_):
        self._open_owner_folder('proxy_media_folder', 'proxy folder')

    def _open_render_folder(self, *_):
        self._open_owner_folder('render_cache_folder', 'render cache folder')

    def _open_owner_folder(self, name, what):
        try:
            path = getattr(self.owner, name)()
        except OSError as error:
            self.error.set_label(f'Could not open the {what}: {error}')
            return
        open_folder(self, path, lambda launcher, result: self._folder_opened(launcher, result, what))

    def _folder_opened(self, launcher, result, what):
        try:
            launcher.launch_finish(result)
        except GLib.Error as error:
            if self._open:
                self.error.set_label(f'Could not open the {what}: {error.message}')

    def _scale_explicit(self):
        store = getattr(self.owner, 'settings_store', None)
        try:
            return (store is None or not store.props.settings_schema.has_key('interface-scale')
                    or store.get_user_value('interface-scale') is not None)
        except (AttributeError, TypeError, ValueError):
            return True

    def sync(self):
        self._snapshot = read_preferences(settings=self.owner.settings_store)
        values = self._snapshot['values']
        self._syncing = True
        try:
            for key, widget in self.controls.items():
                if key == 'toolbar-labels': (widget if values[key] else self._icons_button).set_active(True)
                elif isinstance(widget, (Gtk.Switch, Gtk.CheckButton)): widget.set_active(values[key])
                elif key == 'interface-scale':
                    # Without a stored value the app fits the monitor; show the scale actually in use.
                    shown = values[key] if self._scale_explicit() else getattr(getattr(self.owner, 'interface_scale', None), 'scale', values[key])
                    widget.set_value(round(shown * 100))
                elif key in self._auto:  # 0 is Automatic, shown by the switch; the spin keeps its seed
                    self._auto[key].set_active(values[key] == 0); widget.set_sensitive(values[key] != 0)
                    if values[key]: widget.set_value(values[key])
                elif isinstance(widget, Gtk.SpinButton): widget.set_value(values[key])
                else: widget.set_active_id(values[key])
            if not self._template_dirty:
                self.template.set_text(values['export-name-template'])
            automatic = set(values['review-automatic-rules'].split(','))
            for rule, check in self.review_rules.items():
                check.set_active(rule in automatic)
                check.set_sensitive(self._available('review-automatic-rules'))
            self.review_options.set_visible(values['review-policy'] == 'automatic')
            self.controls['review-exclude-duplicates'].set_sensitive(
                'duplicate' in automatic and self._available('review-exclude-duplicates'))
            self.controls['review-policy'].set_sensitive(self._available('review-policy'))
        finally: self._syncing = False
        self._show_cache_folders(values['cache-roots'])
        for key in ('cache-idle-days', 'autosave-minutes', 'backup-count', 'backup-mib', 'history-count'):
            self.controls[key].set_sensitive(self._available(key))
        selected = values['resource-profile']
        available = self._available('resource-profile')
        self.controls['resource-profile'].set_sensitive(available)
        self.controls['delivery-mode'].set_sensitive(self._available('delivery-mode'))
        self.profile_note.set_label(PROFILE_NOTES[selected] if available else
                                    'This settings store does not support changing the resource profile.')
        self.custom_profile.set_visible(selected == 'custom')
        self.custom_profile.set_sensitive(available and all(self._available(key) for key in
            ('worker-threads', 'worker-memory-mib', 'worker-vram-mib', 'worker-priority')))
        self._show_render_budget()
        self._show_budget('proxy-disk-gib', self.proxy_budget_label, self._proxy_budget)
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
