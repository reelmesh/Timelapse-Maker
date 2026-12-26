"""Review history, separate autosaves, earlier saves and protected snapshots."""
from __future__ import annotations

from datetime import datetime
import threading
import time

from gi.repository import Adw, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from .variants_ui import pending_output_issue
from .versions import (EMPTY_HISTORY, GROUP_LABELS, Version, VersionLimits, _matching_output, clear_recoveries,
                       compare_versions, list_versions, previous_recoveries, restore_parameters, store_version)


def _work(task, done, *, finish_on_exit=False):
    def run():
        try:
            result = task()
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError) as error:
            GLib.idle_add(done, None, str(error))
        else:
            GLib.idle_add(done, result, None)
    threading.Thread(target=run, daemon=not finish_on_exit, name='project-versions').start()


def _busy(owner):
    pending_crop = getattr(owner, '_pending_crop_axis', None)
    return (any(getattr(owner, name, False) for name in ('_closed', '_saving', '_scan_busy', '_rendering',
            '_cache_transfer', '_playing', '_playback_building', '_framing_transfer_busy', '_drag', '_cleanup_drag'))
            or owner.history._group is not None or pending_output_issue(owner)
            or pending_crop is not None and pending_crop() is not None
            or any(getattr(editor, 'pending', None) or getattr(editor, '_drag', None)
                   for editor in (getattr(owner, name, None) for name in (
                       'pan_zoom_editor', 'straighten_editor', 'transform_editor', 'warp_editor',
                       'lens_editor', 'trim_editor', 'retime_editor', 'deflicker_editor'))))


def _label(text, style='dim-label'):
    return Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     max_width_chars=62, css_classes=[style])


def _caption(entry):
    when = datetime.fromtimestamp(entry.created / 1e9).astimezone().strftime('%d %b %Y · %H:%M:%S')
    title = {'recovery': 'Recovery', 'snapshot': entry.label, 'backup': 'Previous save'}[entry.kind]
    if entry.kind == 'recovery':
        title += ' · ' + (entry.document.name if entry.document else 'Untitled')
    return title + '\n' + when


def _selection_help(current, saved, parameters):
    """Explain where the checked settings will apply before the user commits."""
    lines = []
    if current.variants or saved.variants:
        from .variants import active, rows
        output = active(current)
        previous = _matching_output(current, saved)
        framing = {'crop', 'pan_zoom', 'transform'}
        if output.parent:
            parent = next(item for item in rows(current) if item.id == output.parent)
            lines.append(f'“{output.name}” follows “{parent.name}”. Select “{parent.name}” to restore its framing.')
        elif previous is None:
            lines.append(f'This version has no matching output for “{output.name}”. Its framing stays unchanged.')
        elif framing.intersection(parameters):
            old_name = f' (saved as “{previous.name}”)' if previous.name != output.name else ''
            lines.append(f'Crop, Pan & Zoom and Transform apply only to “{output.name}”{old_name}.')
        if set(parameters) - framing:
            lines.append('Shared settings apply to this edit across all outputs.')
    if 'timing' in parameters:
        lines.append('Timing also restores exposure, colour, stabilization and clean-up together.')
    return '\n'.join(lines)


_FIELDS = {'input_folder': 'Source folder', 'output_folder': 'Output folder', 'settings': 'Project settings',
           'selected_sequences': 'Included sequences', 'active_sequence': 'Viewed sequence',
           'combine_sequences': 'Combined mode', 'clips': 'Source photos or edits',
           'sequence_order': 'Sequence order', 'crops': 'Crop', 'pan_zooms': 'Pan & Zoom', 'straightens': 'Straighten',
           'transforms': 'Transform', 'warps': 'Warp', 'lenses': 'Lens', 'timings': GROUP_LABELS['timing'],
           'markers': 'Markers', 'notes': 'Notes', 'clip_labels': 'Sequence labels and tags',
           'variants': 'Delivery outputs', 'active_variant': 'Selected output', 'review_decisions': 'Photo decisions'}


class ProjectVersions:
    """One recovery writer per window. Serialise cleanup behind any in-flight autosave."""
    def __init__(self, owner):
        self.owner = owner
        self.dialog = self.prompt = self._pending = self._last = self._document = self._session = None
        self._closed = False
        self._generation = 0
        self._previous = []
        self._restored = None
        self._retiring = {}
        self._autosave_source = None
        self._write_lock = threading.Lock()
        self._timer = GLib.timeout_add_seconds(15, self._tick)
        self._stamp = time.monotonic()

    def limits(self):
        return VersionLimits.read(getattr(self.owner, 'settings_store', None))

    def open(self):
        self._retire_if_clean()
        self._dismiss()
        self._generation += 1
        self._previous, self._restored = [], None
        self._pending = self._last = self._autosave_source = None
        self._stamp = time.monotonic()
        session = self.owner.history
        binding = getattr(self.owner, '_project_file', None)
        self._session = session.session_id
        self._document = binding.path if binding else None
        if binding and binding.history != EMPTY_HISTORY:
            if self.owner.saved_project.clips == session.current.clips:
                session.restore_history(binding.history)
            else:
                self.owner._toast('The source list changed. Saved undo history was left out.')
            binding.history = EMPTY_HISTORY
        generation, document = self._generation, self._document
        retiring = tuple(self._retiring.values())
        def found(entries, error):
            if self._closed or generation != self._generation or session is not self.owner.history:
                return
            if error:
                self.owner._toast(f'Could not check recovery copies. {error}')
                return
            entries = [entry for entry in entries if not any(retired(entry) for retired in retiring)]
            if entries:
                self._previous = entries
                self.prompt = alert = Adw.AlertDialog(heading='Recovery copies available',
                    body='Review work from an earlier session. Opening the list keeps your current project unchanged.')
                alert.add_response('later', 'Later')
                alert.add_response('review', 'Review versions')
                alert.set_close_response('later')
                alert.set_default_response('later')
                alert.set_response_appearance('review', Adw.ResponseAppearance.SUGGESTED)
                def respond(_dialog, response):
                    self.prompt = None
                    if response == 'review' and generation == self._generation and not self._closed:
                        self.present()
                alert.connect('response', respond)
                alert.present(self.owner)
        _work(lambda: previous_recoveries(document, session.session_id), found)

    def _tick(self):
        if self._closed:
            return False
        limits = self.limits()
        if limits.minutes and time.monotonic() - self._stamp >= limits.minutes * 60:
            self.autosave(limits)
        return True

    def autosave(self, limits=None):
        if self._closed or any(getattr(self.owner, key, False) for key in ('_closed', '_saving', '_scan_busy')):
            return
        session = self.owner.history
        project = session.current
        if project == self.owner.saved_project:
            self._retire_if_clean()
            return
        if self._pending is not None or session._group is not None or project is self._last:
            return
        binding = getattr(self.owner, '_project_file', None)
        document = binding.path if binding else None
        base = binding.fingerprint if binding else None
        limits = limits or self.limits()
        generation = self._generation
        self._document, self._session = document, session.session_id
        self._autosave_source = (session, self.owner.saved_project)
        self._stamp = time.monotonic()
        marker = self._pending = []
        def save():
            with self._write_lock:
                if generation == self._generation:
                    entry = store_version(project, document, kind='recovery', session=session.session_id,
                                          base=base, limits=limits)
                    marker.append(entry)
                    return entry
        def done(entry, error):
            if marker is not self._pending:
                return
            self._pending = None
            if self._closed or generation != self._generation or session is not self.owner.history:
                return
            if error:
                self.owner._toast(f'Could not make a recovery copy. Your last save is unchanged. {error}')
            elif entry:
                self._last = project
                self._retire_if_clean()
        _work(save, done)

    def _retire_if_clean(self):
        # Undo can return to the saved revision without a Save or Discard action.
        # On Open the owner already points to the next document, so use the captured session.
        if self._autosave_source is not None:
            session, saved = self._autosave_source
            if session._group is None and session.current == saved:
                self._clear([(self._document, self._session, time.time_ns())])

    def _clear(self, entries, *, restored=None):
        self._generation += 1
        pending = self._pending if entries else None
        self._pending = self._last = self._autosave_source = None
        if not entries and restored is None:
            return
        # Opening the next project may discover a just-retired copy before
        # cleanup finishes. Suppress only our own sessions or the exact restored file.
        token = object()
        sessions = {(document, session) for document, session, _ in entries}
        self._retiring[token] = lambda entry: ((entry.document, entry.session) in sessions
                                              or restored is not None and restored.identifier == entry.identifier)
        def clear():
            if not self._write_lock.acquire(timeout=3):
                raise ValueError('The recovery writer is still busy. The previous copies are safe.')
            try:
                if pending:
                    # The prior writer may have published after the Save or Discard timestamp.
                    entry, = pending
                    entries.append((entry.document, entry.session, entry.created))
                for document, session, through in entries:
                    if session:
                        clear_recoveries(document, session, through=through, wait=False)
                if restored:
                    clear_recoveries(restored.document, restored.session, identifier=restored.identifier, wait=False)
            finally:
                self._write_lock.release()
        def done(_result, error):
            self._retiring.pop(token, None)
            if error and not self._closed:
                self.owner._toast(f'Could not retire a previous recovery copy. {error}')
        # A final Save or Discard can immediately close the last window.
        # Let this local cleanup finish so it cannot leave a stale recovery prompt.
        _work(clear, done, finish_on_exit=True)

    def restored(self, recovery=None):
        # A later Save may follow Undo or a different edit. Only the exact
        # accepted project is evidence that this recovery was saved.
        self._restored = (recovery, self.owner.history.current)

    def saved(self):
        if self._restored:
            recovery, accepted = self._restored
            self._restored = None
            # A different document may have been open before Restore and Save
            # As. Its previous autosaves are independent of this new copy.
            if accepted != self.owner.saved_project:
                recovery = None
            if recovery:
                self._previous = [row for row in self._previous if row.identifier != recovery.identifier]
            self._clear([], restored=recovery)
        else:
            self._clear([(self._document, self._session, time.time_ns())])
        self._document, self._session = self.owner._project_file.path, self.owner.history.session_id
        self._stamp = time.monotonic()

    def discard(self):
        self._clear([(self._document, self._session, time.time_ns())])
        self._dismiss()

    def _dismiss(self):
        for dialog in (self.dialog, self.prompt):
            if dialog is not None:
                dialog.force_close()
        self.dialog = self.prompt = None

    def close(self):
        self._closed = True
        self._retire_if_clean()
        self._dismiss()
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None

    def present(self, *_):
        if self._closed:
            return
        if self.dialog is not None:
            self.dialog.present(self.owner)
            return self.dialog
        if _busy(self.owner):
            self.owner._toast('Finish the current operation before reviewing project versions.')
            return
        self.dialog = dialog = VersionDialog(self)
        dialog.present(self.owner)
        dialog.refresh()
        return dialog


class VersionDialog(Adw.Dialog):
    def __init__(self, manager):
        super().__init__(title='History and versions', content_width=580, content_height=640)
        self.manager, self.owner = manager, manager.owner
        self.session = self.owner.history
        self.current = self.session.current
        self.revision = self.session.revision
        binding = self.binding = getattr(self.owner, '_project_file', None)
        self.document = binding.path if binding else None
        self.base = binding.fingerprint if binding else None
        ref = getattr(self.owner, 'active_ref', None) or self.current.active_sequence
        self.clip_id = next((clip.id for clip in self.current.clips if clip.reference == ref), None)
        self.items, self.labels, self.checks = [], [], {}
        self._request = self._loaded = None
        self.connect('closed', self._closed)
        self.connect_after('closed', release_dialog)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_top=10, margin_bottom=18, margin_start=20, margin_end=20)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        box = Gtk.Box(spacing=8)
        self.name = Gtk.Entry(placeholder_text='Name this snapshot', max_length=100, hexpand=True)
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['Snapshot name'])
        self.snapshot = Gtk.Button(label='Save snapshot', sensitive=False)
        self.snapshot.connect('clicked', self._snapshot)
        self.name.connect('changed', lambda entry: self.snapshot.set_sensitive(bool(entry.get_text().strip())))
        box.append(self.name)
        box.append(self.snapshot)
        body.append(box)
        body.append(_label('Named snapshots stay protected. Earlier saves and undo steps follow your storage preferences.'))
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._setup)
        factory.connect('bind', lambda _factory, item: item.get_child().set_label(item.get_item().get_string()))
        self.selection = Gtk.SingleSelection(autoselect=False, can_unselect=True)
        self.selection.connect('notify::selected', self._compare)
        self.listing = Gtk.ListView(model=self.selection, factory=factory, css_classes=['boxed-list'])
        self.listing.update_property([Gtk.AccessibleProperty.LABEL], ['Project history and versions'])
        body.append(Gtk.ScrolledWindow(child=self.listing, min_content_height=180, max_content_height=250,
                                       propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.set_focus(self.listing)
        self.info = _label('Reading versions…', 'heading')
        self.details = _label('')
        body.append(self.info)
        body.append(self.details)
        self.groups = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        body.append(self.groups)
        footer = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.selective = Gtk.Button(label='Restore selected', sensitive=False)
        self.restore = Gtk.Button(label='Restore as new edit', sensitive=False)
        self.selective.connect('clicked', lambda *_: self._apply(True))
        self.restore.connect('clicked', lambda *_: self._apply(False))
        footer.append(self.selective)
        footer.append(self.restore)
        body.append(footer)

    @staticmethod
    def _setup(_factory, item):
        item.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, margin_start=12, margin_end=12,
                                 margin_top=7, margin_bottom=7))

    def _closed(self, *_):
        if self.manager.dialog is self:
            self.manager.dialog = None
        self._request = None

    def _valid(self):
        return (not self.manager._closed and self.manager.dialog is self and self.owner.history is self.session
                and getattr(self.owner, '_project_file', None) is self.binding
                and (self.binding is None or self.binding.fingerprint == self.base)
                and self.session.revision == self.revision and self.session.current is self.current)

    def _reset(self, text):
        self._loaded = None
        self.info.set_label(text)
        self.details.set_label('')
        self.restore.set_sensitive(False)
        self.selective.set_sensitive(False)
        self.checks.clear()
        while self.groups.get_first_child():
            self.groups.remove(self.groups.get_first_child())

    def refresh(self):
        self._reset('Reading versions…')
        marker = self._request = object()
        previous = self.manager._previous
        retiring = tuple(self.manager._retiring.values())
        available = []
        def read():
            # A different window may have saved or discarded the recovery
            # since the startup prompt. Probe the paths off the GTK thread.
            available.extend(entry for entry in previous if entry.path.is_file() and not entry.path.is_symlink())
            return list_versions(self.document, recovery=True)
        def loaded(rows, error):
            if marker is not self._request or not self._valid():
                return
            self.items, self.labels = [], []
            stored = {entry.identifier: entry for entry in available}
            for entry in rows or ():
                stored[entry.identifier] = entry
            for entry in sorted(stored.values(), key=lambda row: row.created, reverse=True):
                if any(retired(entry) for retired in retiring):
                    continue
                self.items.append(entry)
                self.labels.append(_caption(entry))
            for direction, stack in zip(('Undo', 'Redo'), self.session.history_snapshot()):
                for count, item in enumerate(reversed(stack), 1):
                    self.items.append(item)
                    self.labels.append(f'{direction} {count} step{"s" if count != 1 else ""} · {len(item.selected_sequences)} included')
            self.selection.set_model(Gtk.StringList.new(self.labels))
            self._reset('Select a version to compare.' if self.items else 'No earlier versions yet.')
            if error:
                self.details.set_label(f'Could not read the version archive. {error}')
        _work(read, loaded)

    def _snapshot(self, *_):
        if not self._valid() or _busy(self.owner):
            self._reset('Reopen history after the project has settled.')
            return
        self.snapshot.set_sensitive(False)
        # A keyboard-activated save can leave GtkText focused inside the entry.
        # Keep the widget focusable while freezing just the text during the write.
        self.name.set_editable(False)
        label, limits = self.name.get_text(), self.manager.limits()
        def saved(entry, error):
            if not self._valid():
                return
            self.name.set_editable(True)
            if error:
                self.snapshot.set_sensitive(True)
                self.details.set_label(f'Could not save snapshot. {error}')
            else:
                self.name.set_text('')
                self.refresh()
        def write():
            if self.binding:
                self.binding._check_location()
            return store_version(self.current, self.document, kind='snapshot', label=label, limits=limits,
                                 session=self.session.session_id, base=self.base)
        _work(write, saved)

    def _compare(self, *_):
        self._reset('Comparing versions…')
        marker = self._request = object()
        index = self.selection.get_selected()
        if index >= len(self.items):
            self._reset('Select a version to compare.')
            return
        entry = self.items[index]
        def compare():
            version = isinstance(entry, Version)
            target = entry.read() if version else entry
            changed = compare_versions(self.current, target, self.clip_id)
            return target, changed, version and entry.needs_save_as(self.document, self.base)
        def ready(result, error):
            if marker is not self._request or not self._valid():
                return
            if error:
                self._reset(f'Could not read this version. {error}')
                return
            target, changes, save_as = result
            self._loaded = (entry, target, save_as)
            differences = [_FIELDS.get(key, key.replace('_', ' ').capitalize()) for key in changes['changed']]
            self.info.set_label(f"{changes['included']:,} of {changes['clips']:,} included · "
                                + ('Changes' if differences else 'Matches current project'))
            detail = ', '.join(differences)
            if save_as:
                detail += '\nThe saved file changed or is unavailable. Restore to a new file to keep both versions.'
            self.details.set_label(detail.strip())
            self.restore.set_label('Restore and Save As…' if save_as else 'Restore as new edit')
            self.restore.set_sensitive(bool(differences))
            if changes['parameters']:
                self.groups.append(_label('Restore just these settings on the current sequence', 'heading'))
            if differences and self.clip_id:
                hint = _selection_help(self.current, target, changes['parameters'])
                if hint:
                    self.groups.append(_label(hint))
            for name in changes['parameters']:
                self.checks[name] = check = Gtk.CheckButton(label=GROUP_LABELS[name])
                check.connect('toggled', lambda *_: self.selective.set_sensitive(
                    any(button.get_active() for button in self.checks.values())))
                self.groups.append(check)
        _work(compare, ready)

    def _apply(self, selective):
        if not self._loaded or not self._valid() or _busy(self.owner):
            self._reset('The project changed. Reopen history to compare again.')
            return
        entry, target, save_as = self._loaded
        parameters = [name for name, check in self.checks.items() if check.get_active()]
        marker = self._request = object()
        self.selective.set_sensitive(False)
        self.restore.set_sensitive(False)
        def prepare():
            if isinstance(entry, Version):
                entry.read()  # recheck the selected file and saved revision immediately before applying
                if entry.needs_save_as(self.document, self.base) and not save_as:
                    raise ValueError('The project changed on disk. Select the version again to use Save As.')
            return restore_parameters(self.current, target, self.clip_id, parameters) if selective else target
        def apply(project, error):
            if marker is not self._request:
                return
            if error:
                self._reset(error)
                return
            if not self._valid() or _busy(self.owner):
                self._reset('The project changed. Reopen history to compare again.')
                return
            recovery = entry if isinstance(entry, Version) and entry.kind == 'recovery' and not selective else None
            self.force_close()
            self.owner._restore_project_version(project, save_as=save_as, recovery=recovery)
        _work(prepare, apply)
