"""Review and publish a new project folder, with cancellable copy and read-back verification."""
from concurrent.futures import CancelledError
from pathlib import Path
import threading
import time

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from .cache_storage import cache_locations
from .package import publish_package, review_package
from .preferences import runtime_values


def _text(value):
    return Gtk.Label(label=value, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=58, xalign=0)


def present_package(window):
    if getattr(window, '_package_dialog', None):
        return window._package_dialog
    if (not window.history.current.clips or getattr(window, '_cache_transfer', None)
            or getattr(window, '_clearing_proxies', False)):
        window._toast('Open a recorded sequence and finish any transfer or proxy cleanup first.')
        return
    window._package_dialog = dialog = PackageDialog(window)
    dialog.present(window)
    return dialog


class PackageDialog(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title='Collect project media', content_width=520, content_height=535)
        self.owner, self.session, self.project = owner, owner.history, owner.history.current
        self.sequences = tuple(owner.sequences)
        self.parent_folder = self.plan = self.target = self.event = None
        self._closed = False
        self._chooser = Gio.Cancellable()
        self.connect('closed', self._dismissed)
        self.connect_after('closed', release_dialog)
        self.connect('close-attempt', self._cancel)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_top=10, margin_bottom=18, margin_start=20, margin_end=20)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.append(self.controls)
        self.mode = Gtk.DropDown.new_from_strings(['Portable package', 'Consolidated copy'])
        self.mode.update_property([Gtk.AccessibleProperty.LABEL], ['Project copy type'])
        self.mode.connect('notify::selected', self._invalidate)
        self.detail = _text('')
        self.proxies = Gtk.CheckButton(label='Include complete proxies at the current quality')
        self.proxies.connect('toggled', self._invalidate)
        self.choose = Gtk.Button(label='Choose parent folder…')
        self.choose.connect('clicked', lambda *_: Gtk.FileDialog(title='Choose a parent folder').select_folder(
            self.owner, self._chooser, self._chosen))
        self.folder = _text('No destination selected.')
        self.folder.set_selectable(True)
        self.name = Gtk.Entry(placeholder_text='New folder name')
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['New folder name'])
        self.name.set_text(getattr(owner, 'project_path', None).stem if getattr(owner, 'project_path', None) else 'Timelapse')
        self.name.connect('changed', self._invalidate)
        self.review = Gtk.Button(label='Check media and space', sensitive=False)
        self.review.connect('clicked', lambda *_: self._start(False))
        for widget in (self.mode, self.detail, self.proxies, self.choose, self.folder, self.name, self.review):
            self.controls.append(widget)
        self.status = _text('')
        self.progress = Gtk.ProgressBar(visible=False)
        self.progress.update_property([Gtk.AccessibleProperty.LABEL], ['Copy progress'])
        body.append(self.status)
        body.append(self.progress)
        footer = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.cancel = Gtk.Button(label='Cancel', visible=False)
        self.cancel.connect('clicked', self._cancel)
        self.copy = Gtk.Button(label='Copy and verify', sensitive=False, css_classes=['suggested-action'])
        self.copy.connect('clicked', lambda *_: self._start(True))
        self.open_copy = Gtk.Button(label='Open copy', visible=False, css_classes=['suggested-action'])
        self.open_copy.connect('clicked', self._open)
        for button in (self.cancel, self.copy, self.open_copy):
            footer.append(button)
        body.append(footer)
        self._invalidate()

    def _chosen(self, dialog, result):
        try:
            file = dialog.select_folder_finish(result)
            if not self._closed and file and file.get_path():
                self.parent_folder = Path(file.get_path())
                self.folder.set_label(str(self.parent_folder))
                self._invalidate()
        except GLib.Error as error:
            if not self._closed and not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self.status.set_label(str(error))

    def _invalidate(self, *_):
        self.plan = None
        portable = self.mode.get_selected() == 0
        self.detail.set_label(('Move this folder as a unit. Open project.tlmaker from its new location and save edits as a new project.'
                               if portable else 'Create an editable copy using fixed paths to the new media folder.')
                              + ' All recorded photos, including excluded sequences, are copied once. Originals stay in place.')
        self.copy.set_sensitive(False)
        name = self.name.get_text().strip()
        self.review.set_sensitive(self.parent_folder is not None and name not in ('', '.', '..')
                                  and '/' not in name and '\\' not in name)
        self.status.set_label('')

    def _current(self):
        return not self._closed and not getattr(self.owner, '_closed', False) and (
            self.owner.history is self.session and self.session.current is self.project)

    def _dismissed(self, *_):
        self._closed = True
        self._chooser.cancel()
        if self.event:
            self.event.set()
        if self.owner._package_dialog is self:
            self.owner._package_dialog = None

    def _cancel(self, *_):
        if self.event:
            self.cancel.set_sensitive(False)
            self.status.set_label('Cancelling…')
            self.event.set()

    def _open(self, *_):
        if self.target and self._current():
            self.force_close()
            self.owner._open_recent_project(self.target)

    def _progress(self, event, stage, index, total):
        if self.event is event and not event.is_set() and self._current():
            self.status.set_label(f'{stage} · {index:,} of {total:,}')
            self.progress.set_fraction(index / max(1, total))
        return False

    def _start(self, publishing):
        owner = self.owner
        if not self._current() or any(getattr(owner, key, False) for key in
                                      ('_scan_busy', '_saving', '_rendering', '_cache_transfer',
                                       '_clearing_proxies', '_playing')):
            self.status.set_label('The project is busy or changed. Reopen this dialog when it is ready.')
            return
        if publishing and not self.plan:
            return
        plan = self.plan
        destination = self.parent_folder / self.name.get_text().strip()
        portable = self.mode.get_selected() == 0
        values = runtime_values()
        roots = cache_locations(owner._proxy_root(), values) if self.proxies.get_active() else ()
        quality = values.get('proxy-quality', 'medium')
        event = self.event = owner._cache_transfer = threading.Event()
        self.set_can_close(False)
        self.controls.set_sensitive(False)
        self.cancel.set_visible(True)
        self.cancel.set_sensitive(True)
        self.copy.set_sensitive(False)
        self.progress.set_visible(publishing)
        self.progress.set_fraction(0)
        self.status.set_label('Preparing to copy…' if publishing else 'Checking the originals and available space…')
        paused = [manager for manager in (getattr(owner, '_scrub_cache', None), getattr(owner, '_finished_cache', None))
                  if manager is not None and not manager.paused]
        for manager in paused:
            manager.pause()
        def work():
            last = 0
            def progress(stage, index, total):
                nonlocal last
                now = time.monotonic()
                if now - last >= .15 or index == total:
                    GLib.idle_add(self._progress, event, stage, index, total)
                    last = now
            try:
                if publishing:
                    result = publish_package(plan, cancelled=event.is_set, progress=progress)
                else:
                    result = review_package(self.project, self.sequences, destination, portable=portable,
                                            proxy_roots=roots, quality=quality, cancelled=event.is_set)
            except CancelledError:
                GLib.idle_add(self._done, event, paused, None, 'Transfer cancelled. Originals are unchanged.')
            except Exception as error:
                GLib.idle_add(self._done, event, paused, None, f'Could not complete the transfer. {error}')
            else:
                GLib.idle_add(self._done, event, paused, result, None)
        try:
            threading.Thread(target=work, daemon=False, name='package-project').start()
        except RuntimeError as error:
            self._done(event, paused, None, f'Could not start transfer. {error}')

    def _done(self, event, paused, result, error):
        owner = self.owner
        if getattr(owner, '_cache_transfer', None) is event:
            owner._cache_transfer = None
        self.event = None
        self.set_can_close(True)
        if not self._current():
            self.force_close()
        else:
            self.progress.set_visible(False)
            self.cancel.set_visible(False)
            self.plan = None
            self.controls.set_sensitive(True)
            if error:
                self.status.set_label(error)
            elif isinstance(result, Path):
                self.target = result
                detail = ' Import the bundles from Proxies through Proxy media.' if self.proxies.get_active() else ''
                self.status.set_label(f'Copy verified. Open {result}.{detail}')
                self.controls.set_sensitive(False)
                self.copy.set_visible(False)
                self.open_copy.set_visible(True)
            else:
                self.plan = result
                self.status.set_label(f'{result.unique_photos:,} original files · {len(result.bundles):,} proxy bundles · '
                                      f'{result.required / 1024**2:,.1f} MiB required plus a 5 GiB reserve.')
                self.copy.set_sensitive(True)
        if not getattr(owner, '_closed', False) and not getattr(owner, '_cache_transfer', None):
            for manager in paused:
                if manager in (getattr(owner, '_scrub_cache', None), getattr(owner, '_finished_cache', None)):
                    manager.resume()
            owner._scrub_fill()
            owner._finished_fill()
        return False
