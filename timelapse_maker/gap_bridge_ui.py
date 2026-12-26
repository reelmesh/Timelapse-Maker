"""Join two original numbered takes after a read-only review."""
from pathlib import Path
import threading
from time import monotonic

from gi.repository import Adw, Gio, GLib, Gtk

from .window_lifetime import release_dialog
from .cache_ui import _size
from .gap_bridge import METHODS, bridge_pairs, review_bridge
from .queue_ui import _work
from .review_ui import _choice, _label


def present(owner):
    if owner._scan_busy or owner._rendering or owner._saving or not owner._finish_crop_entry():
        return
    if not getattr(owner, '_bridge_dialog', None):
        pairs = bridge_pairs(owner.history.current, owner.sequences)
        if not pairs:
            owner._toast('Join takes needs two available sequences with a gap in the same folder.')
            return
        owner.play_button.set_active(False)
        owner._bridge_dialog = JoinTakes(owner, pairs)
    owner._bridge_dialog.present(owner)
    return owner._bridge_dialog


class JoinTakes(Adw.Dialog):
    def __init__(self, owner, pairs):
        super().__init__(title='Join takes', content_width=510, content_height=530)
        self.owner, self.pairs = owner, pairs
        self.plan = self.event = self.parent = None
        self.writing = False
        self.chooser = Gio.Cancellable()
        self.connect('closed', self.dismiss)
        self.connect_after('closed', release_dialog)
        self.connect('close-attempt', self.cancel)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20,
                      margin_end=20, margin_top=10, margin_bottom=10)
        view.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        box.append(_label('Create one new sequence from both sets of originals. '
                          'Existing edits stay with their takes.'))
        self.fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(self.fields)
        self.pair = _choice('Gap between takes', [f'{p.last_name}  →  {p.next_name}  ·  {p.missing:,} missing'
                                                    for p in pairs])
        self.fields.append(self.pair)
        self.source = _label()
        self.fields.append(self.source)
        self.folders = {clip.id: Path(clip.reference.directory) for clip in owner.history.current.clips}
        self.method = _choice('Missing photographs', [
            'Skip missing numbers', 'Repeat the previous photo', 'Repeat the next photo', 'Blend at the centre'])
        self.fields.append(self.method)
        self.pair.connect('notify::selected', self.select_gap)
        self.select_gap()
        choose = Gtk.Button(label='Choose parent folder…', halign=Gtk.Align.START)
        choose.connect('clicked', lambda *_: Gtk.FileDialog(title='Choose a parent outside the originals').select_folder(
            owner, self.chooser, self.chosen))
        self.fields.append(choose)
        self.folder = _label('Choose a location outside the original photo folders.')
        self.fields.append(self.folder)
        self.name = Gtk.Entry(placeholder_text='New folder name', text='Joined take')
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['New folder name'])
        self.name.connect('activate', self.review)
        self.fields.append(self.name)
        self.summary = _label('', 'heading')
        self.summary.set_visible(False)
        box.append(self.summary)
        self.explanation = _label()
        self.explanation.set_visible(False)
        box.append(self.explanation)
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=20, margin_end=20,
                         margin_top=6, margin_bottom=16)
        view.add_bottom_bar(footer)
        self.note = _label()
        self.progress = Gtk.ProgressBar(visible=False, show_text=True)
        footer.append(self.note)
        footer.append(self.progress)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        footer.append(actions)
        self.stop = Gtk.Button(label='Cancel', visible=False)
        self.stop.connect('clicked', self.cancel)
        self.back = Gtk.Button(label='Change settings', visible=False)
        self.back.connect('clicked', lambda *_: self.reset())
        self.inspect = Gtk.Button(label='Review copies', css_classes=['suggested-action'])
        self.inspect.connect('clicked', self.review)
        self.create = Gtk.Button(label='Join takes', css_classes=['suggested-action'], visible=False)
        self.create.connect('clicked', self.start)
        for button in (self.stop, self.back, self.inspect, self.create):
            actions.append(button)
        self.reset()

    def select_gap(self, *_):
        pair = self.pairs[self.pair.get_selected()]
        self.source.set_label(str(self.folders[pair.left_id]))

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

    def dismiss(self, *_):
        self.chooser.cancel()
        if self.event:
            self.event.set()
        if self.owner._bridge_dialog is self:
            self.owner._bridge_dialog = None

    def cancel(self, *_):
        if self.writing:
            self.stop.set_sensitive(False)
            self.note.set_label('Stopping after the current copy…')
            self.note.set_visible(True)
            self.owner._cancel_scan()
        elif self.event:
            self.event.set()
            self.reset('Check cancelled. No copies were made.')

    def reset(self, message=''):
        self.event = self.plan = None
        self.writing = False
        self.set_can_close(True)
        self.fields.set_sensitive(True)
        self.fields.set_visible(True)
        self.inspect.set_visible(True)
        self.stop.set_sensitive(True)
        self.note.set_label(message)
        self.note.set_visible(bool(message))
        for widget in (self.stop, self.summary, self.explanation, self.create, self.back, self.progress):
            widget.set_visible(False)

    def review(self, *_):
        if self.event or self.plan or self.writing:
            return
        name = self.name.get_text().strip()
        if not self.parent or not self.parent.is_absolute() or name in ('', '.', '..') or '/' in name or '\\' in name:
            self.reset('Choose a parent folder and enter a new folder name.')
            return
        pair = self.pairs[self.pair.get_selected()]
        method, destination = METHODS[self.method.get_selected()], self.parent / name
        self.session = self.owner.history
        self.revision = self.session.revision
        project, sequences = self.session.current, tuple(self.owner.sequences)
        event = self.event = threading.Event()
        self.fields.set_sensitive(False)
        self.inspect.set_visible(False)
        self.stop.set_visible(True)
        self.note.set_label('Checking photos and available space…')
        self.note.set_visible(True)

        def reviewed(plan, error):
            if event is not self.event or event.is_set() or self.owner._closed:
                return
            self.event = None
            if error or self.stale():
                self.reset(error or 'The project changed. Review the gap again.')
                return
            self.plan = plan
            self.fields.set_visible(False)
            self.summary.set_label(f'{plan.frames:,} photos  ·  {_size(plan.required_bytes)} required')
            self.explanation.set_label(
                f'{pair.last_name}  →  {pair.next_name}  ·  {pair.missing:,} missing\n{self.folders[pair.left_id]}\n\n'
                f'{plan.explanation}\n\nCopy to {plan.destination}\n\n'
                'The folder includes a file list in bridge.json. The take stays out of delivery until you select it. '
                'Undo removes it from the project and keeps the copies on disk.')
            self.stop.set_visible(False)
            self.note.set_visible(False)
            for widget in (self.summary, self.explanation, self.back, self.create):
                widget.set_visible(True)
        try:
            _work(lambda: review_bridge(project, sequences, pair.left_id, pair.right_id, destination,
                                        method=method, cancelled=event.is_set), reviewed)
        except RuntimeError as error:
            self.reset(str(error))

    def stale(self):
        return self.owner.history is not self.session or self.session.revision != self.revision

    def start(self, *_):
        if not self.plan or self.writing:
            return
        if self.stale():
            self.reset('The project changed. Review the gap again.')
            return
        self.writing = True
        self.set_can_close(False)
        self.back.set_visible(False)
        self.create.set_visible(False)
        self.stop.set_visible(True)
        self.progress.set_fraction(0)
        self.progress.set_text('Preparing copies…')
        self.progress.set_visible(True)
        last = 0

        def progress(n, total):
            nonlocal last
            if n == total or monotonic() - last >= .12:
                last = monotonic()
                GLib.idle_add(self.update_progress, n, total)

        def done(summary, error):
            if self.owner._closed:
                return
            if error:
                self.reset(error)
            else:
                self.force_close()
        self.owner._publish_bridge(self.plan, progress, done)

    def update_progress(self, n, total):
        if self.writing and not self.owner._closed:
            self.progress.set_fraction(n / total)
            self.progress.set_text(f'Verified {n:,} of {total:,} photos')
        return False
