"""Review a portable Resolve folder without changing the project's Deliver settings."""
from pathlib import Path
import threading

from gi.repository import Adw, Gio, GLib, Gtk

from .window_lifetime import release_dialog
from .queue_ui import _work
from .resolve_handoff import EDITIONS, FORMATS, PROFILES, movie_label, publish_handoff, review_handoff
from .review_ui import _choice, _label
from .runner import FFmpegRunner


def present(owner, *_):
    if owner._rendering or owner._scan_busy or owner._saving or not owner._finish_crop_entry():
        return
    if not getattr(owner, '_resolve_dialog', None):
        owner.play_button.set_active(False)
        owner._resolve_dialog = ResolveDialog(owner)
    owner._resolve_dialog.present(owner)
    return owner._resolve_dialog


class ResolveDialog(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title='DaVinci Resolve handoff', content_width=556, content_height=570)
        self.owner = owner
        self.plan = self.event = None
        self.chooser = Gio.Cancellable()
        self.connect('closed', self.dismiss)
        self.connect_after('closed', release_dialog)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.pages = Gtk.Stack()
        view.set_content(self.pages)
        self.setup = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20,
                             margin_end=20, margin_top=12, margin_bottom=10)
        self.pages.add_named(Gtk.ScrolledWindow(child=self.setup, hscrollbar_policy=Gtk.PolicyType.NEVER), 'setup')
        self.report = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=20,
                              margin_end=20, margin_top=12, margin_bottom=12)
        self.report_scroll = Gtk.ScrolledWindow(child=self.report, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.pages.add_named(self.report_scroll, 'report')
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        self.setup.append(grid)
        self.edition = _choice('Edition', ['Resolve Free on Linux', 'Resolve Studio'])
        self.profile = _choice('MOV master', ['ProRes 422 HQ', 'DNxHR HQX'])
        for i, (name, field) in enumerate((('Edition', self.edition), ('MOV master', self.profile))):
            field.set_hexpand(True)
            grid.attach(Gtk.Label(label=name, xalign=0, mnemonic_widget=field), 0, i, 1, 1)
            grid.attach(field, 1, i, 1, 1)
        self.setup.append(_label('Keep the original resolution or your custom canvas. Use a UHD timeline in Free '
                                 'and reframe from the master.'))
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.setup.append(options)
        self.proxies = Gtk.CheckButton(active=True)
        self.profile.connect('notify::selected', self.profile_changed)
        self.profile_changed()
        self.photos = Gtk.CheckButton(label='Include corrected photographs as 16-bit PNGs')
        self.full = Gtk.CheckButton(label='Decode every movie frame during verification')
        for widget in (self.proxies, self.photos, self.full):
            options.append(widget)
        formats = Gtk.Box(spacing=16)
        formats.append(Gtk.Label(label='Trial assembly', hexpand=True, xalign=0))
        self.formats = {key: Gtk.CheckButton(label=key.upper(), active=True) for key in FORMATS}
        for widget in self.formats.values():
            formats.append(widget)
        self.setup.append(formats)
        self.setup.append(_label('Includes a manifest, a marker list and import instructions. Move the folder as a unit.'))
        destination = Gtk.Box(spacing=8)
        text = owner.output_entry.get_text().strip()
        self.parent = Path(text).expanduser() if text else None
        self.folder = _label(str(self.parent) if self.parent else 'Choose a parent folder')
        self.folder.set_hexpand(True)
        destination.append(self.folder)
        choose = Gtk.Button(label='Choose…', valign=Gtk.Align.CENTER)
        choose.connect('clicked', lambda *_: Gtk.FileDialog(title='Choose a parent folder').select_folder(
            owner, self.chooser, self.chosen))
        destination.append(choose)
        self.setup.append(destination)
        self.name = Gtk.Entry(placeholder_text='New folder name', text='Resolve handoff')
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['New folder name'])
        self.name.connect('activate', self.review)
        self.setup.append(self.name)
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=20,
                         margin_end=20, margin_top=8, margin_bottom=14)
        view.add_bottom_bar(footer)
        self.note = _label('')
        self.note.set_visible(False)
        footer.append(self.note)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        footer.append(actions)
        self.stop = Gtk.Button(label='Cancel check', visible=False)
        self.stop.connect('clicked', self.cancel_check)
        self.back = Gtk.Button(label='Change settings', visible=False)
        self.back.connect('clicked', lambda *_: self.reset())
        self.inspect = Gtk.Button(label='Review handoff', css_classes=['suggested-action'])
        self.inspect.connect('clicked', self.review)
        self.create = Gtk.Button(label='Create folder', css_classes=['suggested-action'], visible=False)
        self.create.connect('clicked', self.start)
        for button in (self.stop, self.back, self.inspect, self.create):
            actions.append(button)

    def profile_changed(self, *_):
        label = 'ProRes Proxy' if not self.profile.get_selected() else 'DNxHR LB'
        self.proxies.set_label(f'Create matching {label} files for editing')

    def chosen(self, dialog, result):
        try:
            file = dialog.select_folder_finish(result)
            if not self.chooser.is_cancelled() and file and file.get_path():
                self.parent = Path(file.get_path())
                self.folder.set_label(str(self.parent))
                self.reset()
        except GLib.Error as error:
            if not self.chooser.is_cancelled() and not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.reset(str(error))

    def cancel_check(self, *_):
        if self.event:
            self.event.set()
        self.reset()

    def dismiss(self, *_):
        self.chooser.cancel()
        if self.event:
            self.event.set()
        self.owner._resolve_dialog = None

    def reset(self, message=''):
        self.event = self.plan = None
        self.setup.set_sensitive(True)
        self.inspect.set_sensitive(True)
        self.inspect.set_visible(True)
        self.stop.set_visible(False)
        self.create.set_visible(False)
        self.back.set_visible(False)
        self.pages.set_visible_child_name('setup')
        self.note.set_label(message)
        self.note.set_visible(bool(message))

    def review(self, *_):
        if self.event or self.plan:
            return
        name = self.name.get_text().strip()
        if not self.parent or not self.parent.is_absolute() or name in ('', '.', '..') or '/' in name or '\\' in name:
            self.reset('Choose a parent folder and enter a new folder name.')
            return
        owner = self.owner
        self.session = owner.history
        self.revision = self.session.revision
        self.path = owner.project_path
        try:
            self.project = owner._project_from_ui()
        except (ValueError, TypeError) as error:
            self.reset(str(error))
            return
        self.catalog = owner.sequences
        destination = self.parent / name
        event = self.event = threading.Event()
        options = dict(edition=EDITIONS[self.edition.get_selected()], profile=tuple(PROFILES)[self.profile.get_selected()],
                       proxies=self.proxies.get_active(), photos=self.photos.get_active(),
                       full_verification=self.full.get_active(), revision=self.revision, project_path=self.path,
                       formats=tuple(k for k, v in self.formats.items() if v.get_active()), cancelled=event.is_set)
        self.setup.set_sensitive(False)
        self.stop.set_visible(True)
        self.inspect.set_sensitive(False)
        self.note.set_label('Checking the selected clips, photographs and destination…')
        self.note.set_visible(True)
        project, catalog = self.project, tuple(self.catalog)
        _work(lambda: review_handoff(project, catalog, destination, **options),
              lambda plan, error: self.reviewed(event, plan, error))

    def current(self):
        owner = self.owner
        try:
            return (owner.history is self.session and owner.history.revision == self.revision
                    and owner.project_path == self.path and owner.sequences is self.catalog
                    and not (owner._scan_busy or owner._rendering or owner._saving)
                    and owner._project_from_ui() == self.project)
        except (ValueError, TypeError):
            return False

    def reviewed(self, event, plan, error):
        if event is not self.event or event.is_set():
            return False
        self.reset(error or '')
        if error:
            return False
        if not self.current():
            self.reset('The project changed. Review it again.')
            return False
        self.plan = plan
        self.pages.set_visible_child_name('report')
        self.inspect.set_visible(False)
        self.back.set_visible(True)
        self.create.set_visible(True)
        while child := self.report.get_first_child():
            self.report.remove(child)
        summary = plan.summary()
        clock = f"{summary['rate']} fps · {summary['timecode']}"
        lines = [movie_label(summary)]
        if summary['proxies']:
            lines.append(movie_label(summary, proxy=True))
        photos = f" · {summary['photos']:,} PNGs" if summary['photos'] else ''
        lines += [f"{summary['clips']} clips · {summary['frames']:,} frames · {clock}",
                  f"{summary['markers']:,} markers{photos} · {', '.join(k.upper() for k in summary['formats']) or 'Manifest only'}",
                  f"About {GLib.format_size(summary['estimated_bytes'])} · {summary['verification'].capitalize()} verification"]
        for i, line in enumerate(lines):
            self.report.append(_label(line, 'heading' if not i else 'numeric'))
        path = _label(str(plan.destination))
        path.set_selectable(True)
        self.report.append(path)
        self.report.append(Gtk.Separator())
        self.report.append(_label('Before importing into Resolve', 'heading'))
        for warning in summary['warnings']:
            self.report.append(_label(warning))
        self.report_scroll.get_vadjustment().set_value(0)
        return False

    def start(self, *_):
        if not self.plan or not self.current():
            self.reset('The project changed. Review it again.')
            return
        self.runner = FFmpegRunner()
        if not self.owner._begin_queue_delivery(self.runner):
            self.reset('Finish the current operation before creating the folder.')
            return
        self.close()
        GLib.timeout_add(40, self.ready)

    def ready(self):
        if self.owner._closed or self.runner._cancelled.is_set():
            return self.done(None, 'Handoff cancelled before delivery.')
        try:
            if not self.owner._delivery_released():
                return True
            _work(lambda: publish_handoff(self.plan, self.runner,
                  status=lambda *args: GLib.idle_add(self.owner._queue_progress, *args),
                  log=lambda text: GLib.idle_add(self.owner._append_log, text)), self.done)
        except Exception as error:
            return self.done(None, str(error))
        return False

    def done(self, result, error):
        if self.owner._closed or self.owner.runner is not self.runner:
            return False
        if result and result.success:
            self.owner.progress.set_fraction(1.)
        self.owner._render_finished(error or result.message, result)
        if result and result.success and self.plan.edition == 'studio':
            from .resolve_import_ui import present_import
            toast = Adw.Toast(title='Ready for Resolve Studio', button_label='Review import…')
            toast.connect('button-clicked', lambda *_: present_import(self.owner, self.plan.destination, edition='studio'))
            self.owner.toast_overlay.add_toast(toast)
        return False
