"""Review detected photo changes. Watch mode only announces stable batches."""
from concurrent.futures import CancelledError
from pathlib import Path
import threading

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .source_changes import review_sources
from .variants_ui import pending_output_issue


_QUIET_MS = 2000
_CHECK_SOURCES = 'Check sources…'
_STALE = 'The project changed. Check sources again.'


class ProjectView:
    """The document and available edits seen by a source or template review."""
    def __init__(self, owner):
        self.session = owner.history
        self.project = self.session.current
        self.revision = getattr(self.session, 'revision', None)
        self.binding = getattr(owner, '_project_file', None)
        self.fingerprint = getattr(self.binding, 'fingerprint', None)
        self.sequences = tuple(getattr(owner, 'sequences', ()))

    def current(self, owner):
        return (not getattr(owner, '_closed', False)
                and owner.history is self.session and self.session.current is self.project
                and getattr(self.session, 'revision', None) == self.revision
                and getattr(owner, '_project_file', None) is self.binding
                and getattr(self.binding, 'fingerprint', None) == self.fingerprint
                and self.sequences == tuple(getattr(owner, 'sequences', ())))


def project_busy(owner):
    pending_crop = getattr(owner, '_pending_crop_axis', None)
    return (any(getattr(owner, key, False) for key in ('_scan_busy', '_saving', '_rendering',
            '_cache_transfer', '_playing', '_playback_building', '_closed', '_framing_transfer_busy',
            '_drag', '_cleanup_drag'))
            or getattr(owner.history, '_group', None) is not None or pending_output_issue(owner)
            or pending_crop is not None and pending_crop() is not None
            or any(getattr(editor, 'pending', None) or getattr(editor, '_drag', None)
                   for editor in (getattr(owner, name, None) for name in (
                       'pan_zoom_editor', 'straighten_editor', 'transform_editor', 'warp_editor',
                       'lens_editor', 'trim_editor', 'retime_editor', 'deflicker_editor'))))


def _details(row):
    if row['status'] == 'unverified':
        return 'No recorded photos. Locate and verify this source first.'
    if row['status'] == 'offline':
        return 'Originals offline. Locate the folder before extending.'
    if row['status'] == 'pending':
        return 'An appended file is empty. Wait for the camera to finish writing.'
    parts = []
    for key, label in (('missing', 'missing'), ('changed', 'changed')):
        names = row[key]
        if names:
            parts.append(f"{len(names):,} {label} · " + ', '.join(names[:3]) + ('…' if len(names) > 3 else ''))
    if row['appended']:
        parts.append(f"{row['appended']:,} appended · {row['count']:,} → {row['count'] + row['appended']:,} photos")
    if row['gaps']:
        gaps = [str(a) if a == b else f'{a}–{b}' for a, b in row['gaps'][:4]]
        parts.append('Missing numbers · ' + ', '.join(gaps) + ('…' if len(row['gaps']) > 4 else ''))
    return '\n'.join(parts)


def _effect(effect):
    unit = 'retained photos' if effect.get('retained') else 'output frames'
    text = [f"{effect['output_frames']:,} → {effect['new_output_frames']:,} {unit}"]
    if outputs := effect.get('outputs'):
        text.append(', '.join(outputs))
    if effect['fixed_out']:
        text.append('Fixed Out stays in place')
    if effect['hold_frames']:
        old, new = effect['hold_source'] + 1, effect['new_hold_source'] + 1
        target = f'photo {old:,} → {new:,}' if old != new else f'photo {old:,}'
        text.append(f"End hold · {effect['hold_frames']:,} frames · {target}")
    if effect['cuts'] or effect['splits'] or effect['source_nodes']:
        text.append(f"{effect['cuts']} cuts, {effect['splits']} splits and {effect['source_nodes']} source nodes stay in place")
    if (effect['retime_nodes'] or effect['animated']) and not effect['fixed_out'] and not effect.get('retained'):
        text.append('Motion and speed curves span the longer duration')
    return '\n'.join(text)


class PhotoReview(Adw.AlertDialog):
    def __init__(self, report, apply, *, titles=None):
        super().__init__(heading='Review photo changes',
                         body='Checks filenames, sizes and sampled content. Extending a source updates every edit of it.')
        self.rows, self.selected = report['clips'], set()
        self.titles = titles or {}
        self.set_prefer_wide_layout(True)
        self.add_response('cancel', 'Keep current frames')
        self.add_response('extend', 'Extend selected')
        self.set_default_response('cancel')
        self.set_close_response('cancel')
        self.set_response_enabled('extend', False)
        self.set_response_appearance('extend', Adw.ResponseAppearance.SUGGESTED)
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._setup)
        factory.connect('bind', self._bind)
        model = Gtk.StringList.new([row['clip_id'] for row in self.rows])
        self.view = Gtk.ListView(model=Gtk.NoSelection.new(model), factory=factory, css_classes=['boxed-list'])
        self.set_extra_child(Gtk.ScrolledWindow(child=self.view, min_content_width=470,
                             hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=120,
                             max_content_height=335, propagate_natural_height=True))
        responded = False
        def response(_dialog, choice):
            nonlocal responded
            if responded:
                return
            responded = True
            if choice == 'extend' and self.selected:
                apply(report, [row['clip_id'] for row in self.rows if row['clip_id'] in self.selected])
        self.connect('response', response)

    def _setup(self, _factory, item):
        row = Gtk.Box(spacing=10, margin_top=10, margin_bottom=10, margin_start=10, margin_end=10)
        item.check = Gtk.CheckButton(valign=Gtk.Align.START)
        row.append(item.check)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        item.title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=['heading'])
        item.details = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=58)
        item.choice = Gtk.DropDown()
        item.effect = Gtk.Label(xalign=0, wrap=True, max_width_chars=58, css_classes=['dim-label'])
        for widget in (item.title, item.details, item.choice, item.effect):
            content.append(widget)
        row.append(content)
        item.set_child(row)
        item.check.connect('toggled', lambda *_: self._toggle(item))
        item.choice.connect('notify::selected', lambda *_: self._preview(item))

    def _bind(self, _factory, item):
        data = self.rows[item.get_position()]
        ref = data['reference']
        filename = f"{ref['prefix']}{ref['first_number']:0{ref['digits']}d}{ref['suffix']}"
        item.title.set_label(f"{Path(ref['directory']).name} / {filename}")
        item.title.set_tooltip_text(str(Path(ref['directory']) / filename))
        item.details.set_label(_details(data))
        item.check.set_sensitive(data['status'] == 'append')
        item.check.update_property([Gtk.AccessibleProperty.LABEL], [f'Extend {item.title.get_label()}'])
        item.check.set_active(data['clip_id'] in self.selected)
        effects = data['effects']
        item.choice.set_visible(len(effects) > 1)
        item.choice.update_property([Gtk.AccessibleProperty.LABEL], [f'Preview affected edits of {filename}'])
        titles = []
        for effect in effects:
            title = self.titles.get(effect['clip_id'], f"Edit {effect['clip_id'][:8]}")
            if outputs := effect.get('outputs'):
                title += ' · ' + (outputs[0] if len(outputs[0]) < 22 else outputs[0][:20] + '…')
                if len(outputs) > 1:
                    title += f' +{len(outputs)-1}'
            titles.append(title)
        item.choice.set_model(Gtk.StringList.new(titles))
        if effects:
            item.choice.set_selected(0)
        item.effect.set_visible(bool(effects))
        self._preview(item)

    def _toggle(self, item):
        if item.get_item() is None:
            return
        data = self.rows[item.get_position()]
        if item.check.get_active() and data['status'] == 'append':
            self.selected.add(data['clip_id'])
        else:
            self.selected.discard(data['clip_id'])
        self.set_response_enabled('extend', bool(self.selected))

    def _preview(self, item):
        if item.get_item() is not None:
            effects = self.rows[item.get_position()]['effects']
            index = item.choice.get_selected()
            item.effect.set_label(_effect(effects[index]) if index < len(effects) else '')


class SourceChanges(Gtk.Box):
    """Watch only the current project's recorded folders. Never edit from a filesystem notification."""
    def __init__(self, window):
        super().__init__(spacing=6)
        self.owner = window
        self.button = Gtk.Button(label=_CHECK_SOURCES, tooltip_text='Check for changed, missing and appended photos')
        self.watch = Gtk.ToggleButton(label='Watch folders', tooltip_text='Notify me when new photos have settled')
        self.append(self.button)
        self.append(self.watch)
        self.button.connect('clicked', lambda *_: self.review())
        self.watch.connect('toggled', lambda *_: self.changed())
        self._monitors = []
        self._timer = self._pending = self._registration = self._last = self.dialog = None
        self._approval = None
        self._closed = False

    def _stop(self):
        self._approval = None
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None
        if self._pending:
            self._pending.set()
            self._pending = None
        if self._registration:
            self._registration.cancel()
            self._registration = None
        for monitor in self._monitors:
            monitor.cancel()
        self._monitors.clear()
        if self.dialog is not None:
            self.dialog.force_close()
            self.dialog = None

    def close(self):
        self._closed = True
        self._stop()

    def changed(self):
        self._stop()
        if self._closed:
            return
        clips = self.owner.history.current.clips
        self.set_sensitive(bool(clips))
        self.button.set_sensitive(True)
        self.button.set_label(_CHECK_SOURCES)
        self._last = None
        if not clips or not self.watch.get_active():
            return
        folders = {clip.reference.directory for clip in clips}
        cancel = self._registration = Gio.Cancellable()
        def register():
            monitors = []
            for path in sorted(folders):
                if cancel.is_cancelled():
                    break
                try:
                    folder = Gio.File.new_for_path(path)
                    monitors.append(folder.monitor_directory(Gio.FileMonitorFlags.NONE, cancel))
                except GLib.Error:
                    continue
            GLib.idle_add(self._registered, cancel, monitors, len(folders))
        threading.Thread(target=register, name='watch-photos', daemon=True).start()

    def _registered(self, cancel, monitors, count):
        if cancel is not self._registration or self._closed:
            for monitor in monitors:
                monitor.cancel()
            return False
        self._monitors = monitors
        if len(monitors) < count:
            self.owner._toast(f'Watching {len(monitors)} of {count} folders. Check the others manually.')
        for monitor in monitors:
            monitor.connect('changed', lambda *_: self._schedule())
        self._schedule()
        return False

    def _schedule(self, baseline=None):
        if self._closed or not self.watch.get_active():
            return
        if self._timer:
            GLib.source_remove(self._timer)
        def check():
            self._timer = None
            if self._pending or self.dialog or project_busy(self.owner):
                self._schedule()
            else:
                self._start(False, baseline)
            return False
        self._timer = GLib.timeout_add(_QUIET_MS, check)

    def review(self):
        if self._closed or self.dialog:
            return
        if project_busy(self.owner):
            self.owner._toast('Finish the current operation or edit before checking sources.')
            return
        self.button.set_sensitive(False)
        self.button.set_label('Checking photos…')
        self._start(True)

    def _start(self, manual, baseline=None):
        if self._pending:
            self._pending.set()
        view = ProjectView(self.owner)
        event = self._pending = threading.Event()
        def work():
            error, report, titles = None, None, {}
            try:
                report = review_sources(view.project, event.is_set, for_watch=not manual)
                if manual and report['clips']:
                    from .project_library import library_rows
                    titles = {row.clip_id: row.edit_title for row in library_rows(view.project, view.sequences)}
            except CancelledError:
                return
            except (OSError, ValueError, OverflowError) as failure:
                error = str(failure)
            GLib.idle_add(self._checked, view, event, manual, baseline, report, error, titles)
        threading.Thread(target=work, name='check-sources', daemon=True).start()

    def _checked(self, view, event, manual, baseline, report, error, titles):
        if self._closed or event is not self._pending or event.is_set():
            return False
        self._pending = None
        if manual:
            self.button.set_sensitive(True)
            self.button.set_label(_CHECK_SOURCES)
        elif self._timer:
            # A new filesystem event arrived while the worker was checking.
            return False
        if not view.current(self.owner) or project_busy(self.owner):
            if manual:
                self.owner._toast(_STALE)
            else:
                self._schedule()
            return False
        if not manual:
            token = ('error', error) if error else report['token']
            if token != baseline:
                self._schedule(token)
            elif token != self._last:
                self._last = token
                count = 0 if error else len(report['clips'])
                self.button.set_label(f'Review changes ({count})…' if count else _CHECK_SOURCES)
                if error:
                    self.owner._toast(f'Could not check photos. {error}')
                elif count:
                    self.owner._toast('Photos changed. Review them before extending a sequence.')
        elif error:
            self.owner._toast(f'Could not check photos. {error}')
        elif not report['clips']:
            self.owner._toast('The recorded photo boundaries still match.')
        else:
            def apply(approved, clip_ids):
                if self._closed or self._approval is not event:
                    return
                self._approval = None
                if view.current(self.owner) and not project_busy(self.owner):
                    self.owner._extend_sources(approved, clip_ids)
                else:
                    self.owner._toast(_STALE)
            def closed(closing):
                if self.dialog is closing:
                    self.dialog = None
            self._approval = event
            self.dialog = dialog = PhotoReview(report, apply, titles=titles)
            dialog.connect('closed', closed)
            dialog.present(self.owner)
        return False
