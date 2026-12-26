"""Optional, separately consented Studio import after a successful file handoff."""
from concurrent.futures import CancelledError
from pathlib import Path
import threading

from gi.repository import Adw, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from . import resolve_scripting as scripting


def present_import(window, folder, *, edition='free'):
    if getattr(window, '_resolve_import', None):
        return window._resolve_import
    window._resolve_import = dialog = ImportDialog(window, Path(folder), edition)
    dialog.present(window)
    return dialog


def _text(value):
    return Gtk.Label(label=value, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=58, xalign=0)


class ImportDialog(Adw.Dialog):
    def __init__(self, owner, folder, edition):
        super().__init__(title='Import into Resolve Studio', content_width=510, content_height=485)
        self.owner, self.folder, self.edition = owner, folder, edition
        self.plan = self.event = None
        self.connect('closed', self._dismissed)
        self.connect_after('closed', release_dialog)
        self.connect('close-attempt', self._stop)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_top=10, margin_bottom=18, margin_start=20, margin_end=20)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        title = _text(str(folder))
        title.set_selectable(True)
        body.append(title)
        # Inspect the installation only. No library is loaded or project queried until Review is pressed.
        support = scripting.capability(edition=edition, local_permission=True)
        if not support['available']:
            body.append(_text(support['reason']))
            body.append(_text('Your handoff folder is ready. Import the files in Masters manually.'))
            return
        body.append(_text('Open the desired project in Resolve Studio and select an empty bin. Review checks '
                          'the master files and reads the project and bin names. Your project stays open.'))
        self.permission = Gtk.CheckButton(label='Allow local contact with Resolve Studio for this import')
        self.permission.connect('toggled', self._invalidate)
        body.append(self.permission)
        self.review = Gtk.Button(label='Review import', sensitive=False, halign=Gtk.Align.START)
        self.review.connect('clicked', lambda *_: self._start(False))
        body.append(self.review)
        self.status = _text('Check that local scripting is allowed in Resolve Studio.')
        body.append(self.status)
        self.paths = Gtk.StringList.new([])
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', lambda _, row: row.set_child(Gtk.Label(xalign=0, selectable=True)))
        factory.connect('bind', lambda _, row: row.get_child().set_label(row.get_item().get_string()))
        files = Gtk.ListView(model=Gtk.NoSelection(model=self.paths), factory=factory)
        files.update_property([Gtk.AccessibleProperty.LABEL], ['Reviewed master movies'])
        self.files = Gtk.ScrolledWindow(child=files, min_content_height=100, visible=False)
        body.append(self.files)
        self.confirm = Gtk.Button(label='Import reviewed masters', visible=False, css_classes=['suggested-action'],
                                  halign=Gtk.Align.END)
        self.confirm.connect('clicked', lambda *_: self._start(True))
        body.append(self.confirm)

    def _dismissed(self, *_):
        self._stop()
        self.owner._resolve_import = None

    def _stop(self, *_):
        if self.event:
            self.event.set()
            self.status.set_label('Stopping checks. If Resolve has started importing, wait for the bin result.')

    def _invalidate(self, *_):
        self.plan = None
        self.confirm.set_visible(False)
        self.files.set_visible(False)
        self.review.set_sensitive(self.permission.get_active() and self.event is None)
        self.status.set_label('Review the destination and file list before importing.')

    def _start(self, importing):
        if self.event or not self.permission.get_active() or importing and not self.plan:
            return
        if any(getattr(self.owner, key, False) for key in ('_closed', '_rendering', '_scan_busy', '_saving',
                                                         '_cache_transfer', '_queue_power')):
            self.status.set_label('Finish the current task before contacting Resolve Studio.')
            return
        event = self.event = threading.Event()
        plan, self.plan = self.plan, None
        self.set_can_close(False)
        self.permission.set_sensitive(False)
        self.review.set_sensitive(False)
        self.confirm.set_visible(False)
        self.files.set_visible(False)
        self.status.set_label('Rechecking the destination and importing…' if importing else 'Checking master files…')
        def work():
            result = error = None
            try:
                if importing:
                    result = scripting.import_masters(plan, token=plan.token, local_permission=True, confirmed=True,
                                                      cancelled=event.is_set)
                else:
                    result = scripting.review_import(self.folder, edition=self.edition, local_permission=True,
                                                     cancelled=event.is_set)
            except CancelledError:
                error = 'Checks stopped before import.'
            except Exception as failure:
                error = str(failure)
            GLib.idle_add(self._finished, event, result, error, importing)
        threading.Thread(target=work, daemon=True, name='studio-import').start()

    def _finished(self, event, result, error, importing):
        if (event is not self.event or getattr(self.owner, '_closed', False)
                or getattr(self.owner, '_resolve_import', None) is not self):
            return False
        self.event = None
        self.set_can_close(True)
        if importing and not error:
            self.status.set_label(result['message'] + ' Check the bin and link proxies in Resolve if needed.')
            return False
        self.permission.set_sensitive(True)
        self.review.set_sensitive(self.permission.get_active())
        if error or event.is_set():
            self.status.set_label(error or 'Review cancelled.')
            return False
        self.plan = result
        data = result.summary()
        self.status.set_label(f"Studio {data['version']} · {data['project']} · {data['bin']}\n"
                              f"{len(data['masters']):,} master movies. Proxy links and timelines stay unchanged.")
        self.paths.splice(0, self.paths.get_n_items(), data['masters'])
        self.files.set_visible(True)
        self.confirm.set_visible(True)
        return False
