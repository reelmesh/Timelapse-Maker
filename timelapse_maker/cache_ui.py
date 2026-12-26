"""Project proxy usage, selected source ranges and cancellable portable proxy transfers."""
from concurrent.futures import CancelledError
from pathlib import Path
import threading
import time

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from .cache_storage import cache_drive_ready, cache_locations
from .preferences import runtime_values
from .proxy_bundle import export_proxy_bundle, import_proxy_bundle
from .scrub_cache import project_proxy_usage, proxy_budget, proxy_usage


def _size(amount):
    if amount < 1024:
        return f'{amount} B'
    if amount < 1024**2:
        return f'{amount / 1024:.1f} KiB'
    if amount < 1024**3:
        return f'{amount / 1024**2:.1f} MiB'
    return f'{amount / 1024**3:.1f} GiB'


def _label(text, style='dim-label'):
    return Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=[style], max_width_chars=66)


def _busy(window):
    return any(getattr(window, key, False) for key in ('_rendering', '_scan_busy', '_clearing_proxies',
                                                       '_cache_transfer', '_proxy_hold', '_closed'))


def present_cache(window):
    """Present a single project-scoped proxy manager with the active sequence first."""
    current = getattr(window, '_cache_dialog', None)
    if current is not None:
        current.present(window)
        return current
    if _busy(window):
        window._toast('Wait for the current operation to finish before managing proxies.')
        return None
    refs = [ref for ref in window.history.current.display_order if ref in window._sequence_indices]
    if not refs or window._choosing_sequences():
        window._toast('Open or review an online sequence to manage proxy media.')
        return None
    if window.active_ref in refs:
        refs.remove(window.active_ref)
        refs.insert(0, window.active_ref)
    window._cache_dialog = dialog = CacheDialog(window, refs)
    dialog.present(window)
    dialog.measure_usage()
    return dialog


def cancel_cache(window):
    """Shutdown and project replacement invalidate all late chooser and worker callbacks."""
    transfer = getattr(window, '_cache_transfer', None)
    if transfer is not None:
        transfer.set()
    dialog = getattr(window, '_cache_dialog', None)
    if dialog is not None:
        window._cache_dialog = None
        dialog.force_close()


class CacheDialog(Adw.Dialog):
    def __init__(self, owner, refs):
        super().__init__(title='Proxy media', content_width=530, content_height=552)
        self.owner, self.refs = owner, refs
        self.project, self.catalog = owner.history.current, owner.sequences
        self.sequences = [self.catalog[owner._sequence_indices[ref]] for ref in refs]
        self.sources = {clip.reference: clip.source for clip in self.project.clips}
        values = runtime_values()
        self.quality = values.get('proxy-quality', 'medium')
        self.cap = values.get('proxy-disk-gib', 0)
        self.roots = cache_locations(owner._proxy_root(), values)
        self._usage_request = self._usage = None
        self._chooser = Gio.Cancellable()
        self.connect('closed', self._closed)
        self.connect_after('closed', release_dialog)
        self.connect('close-attempt', lambda *_: self._cancel())
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                       margin_top=12, margin_bottom=20, margin_start=22, margin_end=22)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

        self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        body.append(self.controls)
        usage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.controls.append(usage)
        usage.append(_label(f'Sequence · {self.quality.capitalize()} quality', 'heading'))
        choices = [f'{i + 1}. {sequence.directory.name[:20]} / {sequence.frames[0].name[:28]} · '
                   f'{sequence.frame_count:,} photos'
                   for i, sequence in enumerate(self.sequences)]
        self.choice = Gtk.DropDown.new_from_strings(choices)
        self.choice.set_enable_search(len(choices) > 8)
        self.choice.update_property([Gtk.AccessibleProperty.LABEL], ['Sequence for proxy storage and transfer'])
        self.choice.connect('notify::selected', self._select)
        row = Gtk.Box(spacing=8)
        self.choice.set_hexpand(True)
        row.append(self.choice)
        self.refresh = Gtk.Button(icon_name='view-refresh-symbolic', tooltip_text='Refresh storage usage')
        self.refresh.connect('clicked', lambda *_: self.measure_usage())
        row.append(self.refresh)
        usage.append(row)
        self.usage = _label('Checking storage…', 'numeric')
        usage.append(self.usage)
        self.drive_status = _label('A cache folder is unavailable. New proxies use the next available folder.')
        self.drive_status.set_visible(False)
        usage.append(self.drive_status)
        usage.append(_label('The project total counts shared proxies once.'))

        span = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.controls.append(span)
        span.append(_label('Source frames', 'heading'))
        spin_row = Gtk.Box(spacing=12)
        span.append(spin_row)
        self.first, self.last = [Gtk.SpinButton.new_with_range(1, 2, 1) for _ in range(2)]
        for label, spin in (('From', self.first), ('Through', self.last)):
            spin.set_numeric(True)
            spin.set_hexpand(True)
            spin.update_property([Gtk.AccessibleProperty.LABEL], [f'{label} source frame'])
            spin_row.append(Gtk.Label(label=label))
            spin_row.append(spin)
        span.append(_label('Both endpoints are included. Nearby frames may share the same proxy file.'))
        actions = Gtk.Box(spacing=8, homogeneous=True)
        span.append(actions)
        self.build = Gtk.Button(label='Build range', css_classes=['suggested-action'])
        self.whole = Gtk.Button(label='Build whole sequence')
        self.build.connect('clicked', lambda *_: self._build(False))
        self.whole.connect('clicked', lambda *_: self._build(True))
        actions.append(self.build)
        actions.append(self.whole)

        bundles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.controls.append(bundles)
        bundles.append(_label('Portable proxies', 'heading'))
        self.help = _label('')
        bundles.append(self.help)
        transfers = Gtk.Box(spacing=8, homogeneous=True)
        bundles.append(transfers)
        self.load, self.save = Gtk.Button(label='Import bundle…'), Gtk.Button(label='Export bundle…')
        self.load.connect('clicked', lambda *_: self._choose(True))
        self.save.connect('clicked', lambda *_: self._choose(False))
        transfers.append(self.load)
        transfers.append(self.save)
        feedback = Gtk.Box(spacing=10)
        body.append(feedback)
        self.spinner = Gtk.Spinner(visible=False)
        self.status = _label('', 'heading')
        self.status.set_hexpand(True)
        self.cancel = Gtk.Button(label='Cancel transfer', visible=False)
        self.cancel.connect('clicked', lambda *_: self._cancel())
        for widget in (self.spinner, self.status, self.cancel):
            feedback.append(widget)
        self._select()

    def _closed(self, *_):
        self._chooser.cancel()
        if getattr(self.owner, '_cache_dialog', None) is self:
            self.owner._cache_dialog = None

    def _current(self):
        return (getattr(self.owner, '_cache_dialog', None) is self and not getattr(self.owner, '_closed', False)
                and self.owner.history.current is self.project and self.owner.sequences is self.catalog)

    def _select(self, *_):
        index = self.choice.get_selected()
        self.ref = self.refs[index]
        self.sequence = self.sequences[index]
        self.choice.set_tooltip_text(str(self.sequence.frames[0]))
        count = self.sequence.frame_count
        first, last = getattr(self.owner, '_proxy_ranges', {}).get(self.ref, (0, count - 1))
        for spin, value in ((self.first, first + 1), (self.last, last + 1)):
            spin.set_range(1, count)
            spin.set_value(value)
        verified = self.sources.get(self.ref) is not None
        self.load.set_sensitive(verified)
        self.save.set_sensitive(verified)
        self.help.set_label('Bundles contain a whole sequence. Each transfer checks every original photo. '
                            'Exports always use the originals.' if verified else
                            'Record this sequence’s original photos before transferring a proxy bundle.')
        self.status.set_label('')
        self._show_usage()

    def measure_usage(self):
        token = self._usage_request = object()
        self.refresh.set_sensitive(False)
        self.usage.set_label('Checking storage…')
        def measure():
            unavailable = any(not cache_drive_ready(root) for root in self.roots[:-1])
            try:
                usage = project_proxy_usage(self.roots, self.sequences, self.quality)
            except (OSError, ValueError):
                usage = None
            GLib.idle_add(self._measured, token, usage, unavailable)
        try:
            threading.Thread(target=measure, name='proxy-usage', daemon=True).start()
        except RuntimeError:
            self._measured(token, None, self.drive_status.get_visible())

    def _measured(self, token, usage, unavailable):
        if self._current() and token is self._usage_request:
            self._usage = usage
            self.drive_status.set_visible(unavailable)
            self.refresh.set_sensitive(True)
            self._show_usage()
        return False

    def _show_usage(self):
        if self._usage is not None:
            total, values = self._usage
            self.usage.set_label(f'This sequence  {_size(values[self.choice.get_selected()])}   ·   '
                                 f'Project  {_size(total)}')
        elif self._usage_request is not None and self.refresh.get_sensitive():
            self.usage.set_label('Storage usage unavailable.')

    def _can_start(self):
        if not self._current() or _busy(self.owner):
            self.status.set_label('The project or its availability changed. Reopen Proxy media.')
            return False
        values = runtime_values()
        if (self.quality != values.get('proxy-quality', 'medium')
                or self.cap != values.get('proxy-disk-gib', 0)
                or self.roots != cache_locations(self.owner._proxy_root(), values)):
            self.status.set_label('Storage preferences changed. Reopen Proxy media.')
            return False
        return True

    def _build(self, whole):
        if not self._can_start():
            return
        first, last = self.first.get_value_as_int(), self.last.get_value_as_int()
        if not whole and last < first:
            self.status.set_label('The last frame must be at or after the first frame.')
            self.last.grab_focus()
            return
        owner = self.owner
        ranges = owner._proxy_ranges = dict(getattr(owner, '_proxy_ranges', {}))
        if whole:
            ranges.pop(self.ref, None)
            self.first.set_value(1)
            self.last.set_value(self.sequence.frame_count)
        else:
            ranges[self.ref] = first - 1, last - 1
        owner._manual_proxy = self.ref
        getattr(owner, '_proxy_done', {}).pop(self.ref, None)
        owner._proxy_cursor = 0
        manager = getattr(owner, '_scrub_cache', None)
        if manager is not None and manager.clip(self.ref) is not None:
            manager.set_range(self.ref, *ranges.get(self.ref, ()))
            manager.retry_failed(self.ref)
        owner._resume_proxies()
        message = 'Queued the whole sequence.' if whole else f'Queued frames {first:,}–{last:,}.'
        if 'scrub' in getattr(owner, '_paused_builds', ()):
            message += ' Resume Source proxies in Background tasks to start building.'
        self.status.set_label(message)

    def _choose(self, importing):
        if not self._can_start():
            return
        dialog = Gtk.FileDialog(title='Import proxy bundle' if importing else 'Export proxy bundle')
        filters = Gio.ListStore.new(Gtk.FileFilter)
        file_filter = Gtk.FileFilter()
        file_filter.set_name('Timelapse Maker proxy bundles')
        file_filter.add_pattern('*.ptmproxies')
        filters.append(file_filter)
        dialog.set_filters(filters)
        ref = self.ref
        def chosen(chooser, result):
            try:
                item = chooser.open_finish(result) if importing else chooser.save_finish(result)
                if item and item.get_path() and self._current() and self.ref == ref:
                    self._transfer(Path(item.get_path()), importing)
            except GLib.Error as error:
                if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self.status.set_label(error.message)
        if importing:
            dialog.open(self.owner, self._chooser, chosen)
        else:
            dialog.set_initial_name(self.sequence.frames[0].stem + '.ptmproxies')
            dialog.save(self.owner, self._chooser, chosen)

    def _working(self, active):
        self.controls.set_sensitive(not active)
        self.set_can_close(not active)
        self.spinner.set_visible(active)
        self.spinner.set_spinning(active)
        self.cancel.set_sensitive(active)
        self.cancel.set_visible(active)

    def _cancel(self):
        event = getattr(self.owner, '_cache_transfer', None)
        if event is not None:
            event.set()
            self.cancel.set_sensitive(False)
            self.status.set_label('Cancelling transfer…')

    def _progress(self, event, stage, count, total):
        if self._current() and getattr(self.owner, '_cache_transfer', None) is event and not event.is_set():
            self.status.set_label(f'{stage} · {count:,} of {total:,}')
        return False

    def _transfer(self, path, importing):
        if not self._can_start():
            return
        owner, sequence, source = self.owner, self.sequence, self.sources.get(self.ref)
        event = owner._cache_transfer = threading.Event()
        owner._clearing_proxies = True
        owner.play_button.set_active(False)
        if hasattr(owner, '_prefetched'):
            owner._prefetched.clear()
        manager, owner._scrub_cache = getattr(owner, '_scrub_cache', None), None
        if manager is not None:
            manager.cancel()
        # A detached manager cannot deliver a pending frame. Decode it from the original.
        waiting, owner._scrub_waiting = getattr(owner, '_scrub_waiting', None), None
        if waiting is not None and waiting == owner._preview_path and owner._still_pending is None:
            owner._still_pending = owner._still_generation, waiting
            owner._start_still_preview()
        if hasattr(owner, 'cache_status'):
            owner.cache_status.set_visible(False)
        self._working(True)
        self.status.set_label('Verifying original photos for import…' if importing else
                              'Verifying original photos for export…')
        def work():
            updated = 0
            def progress(stage, count, total):
                nonlocal updated
                now = time.monotonic()
                if count == total or now - updated >= .15:
                    updated = now
                    GLib.idle_add(self._progress, event, stage, count, total)
            try:
                if manager is not None:
                    manager.close()
                args = self.roots, sequence, self.quality, path
                options = dict(source=source, cancelled=event.is_set, progress=progress)
                if importing:
                    budget = proxy_budget(self.roots, proxy_usage(self.roots), self.cap)
                    size = import_proxy_bundle(*args, budget=budget, **options)
                    message = f'Import complete · {_size(size)}'
                else:
                    size = export_proxy_bundle(*args, **options)
                    message = f'Export complete · {_size(size)}'
            except CancelledError:
                message = 'Transfer cancelled.'
            except Exception as error:
                message = f'Transfer failed. {error}'
            GLib.idle_add(self._finished, event, message)
        try:
            threading.Thread(target=work, name='proxy-transfer', daemon=False).start()
        except RuntimeError as error:
            if manager is not None:
                owner._close_proxy_store(manager)
            self._finished(event, f'Could not start proxy transfer. {error}')

    def _finished(self, event, message):
        owner = self.owner
        if getattr(owner, '_cache_transfer', None) is not event:
            return False
        owner._cache_transfer = None
        owner._clearing_proxies = False
        if getattr(owner, '_closed', False):
            return False
        owner._proxy_ready_refs, owner._proxy_done, owner._proxy_cursor = set(), {}, 0
        if self._current():
            self._working(False)
            self.status.set_label(message)
            self.measure_usage()
        elif getattr(owner, '_cache_dialog', None) is self:
            self._working(False)
            self.close()
        else:
            owner._toast(message)
        owner._resume_proxies()
        owner._finished_fill()
        return False
