"""Review and control persistent deliveries without blocking the GTK thread."""
from __future__ import annotations

from concurrent.futures import CancelledError
from contextlib import ExitStack
from pathlib import Path
import threading
import time

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from .persistent_queue import QueueStore, RETRY, RUNNING, profile_text, verification_text
from .rendering import RenderResult
from .runner import FFmpegRunner
from .variants_ui import pending_output_issue


def _work(task, done):
    def run():
        try:
            result = task()
        except CancelledError:
            GLib.idle_add(done, None, 'Operation cancelled.')
        except Exception as error:
            GLib.idle_add(done, None, str(error))
        else:
            GLib.idle_add(done, result, None)
    threading.Thread(target=run, daemon=True, name='review-queue').start()


def _text(text, style='dim-label'):
    return Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=[style], max_width_chars=66)


def _rows(model, title, size):
    factory = Gtk.SignalListItemFactory()
    def setup(_factory, item):
        item.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE,
                                 margin_top=8, margin_bottom=8, margin_start=12, margin_end=12))
    def bind(_factory, item):
        text = item.get_item().get_string()
        item.get_child().set_label(text)
        item.get_child().set_tooltip_text(text)
    factory.connect('setup', setup)
    factory.connect('bind', bind)
    view = Gtk.ListView(model=model, factory=factory, css_classes=['boxed-list'])
    view.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return Gtk.ScrolledWindow(child=view, min_content_height=size, min_content_width=390,
                              hscrollbar_policy=Gtk.PolicyType.NEVER)


def present_queue(window, *, refresh=True):
    dialog = getattr(window, '_queue_dialog', None)
    if dialog is None:
        window._queue_dialog = dialog = DeliveryQueue(window)
    dialog.present(window)
    if refresh:
        dialog.refresh()
    return dialog


def enqueue(window, projects):
    """Review all enabled variants in one operation. Confirmation never starts delivery."""
    dialog = present_queue(window, refresh=False)
    catalog = window.sequences
    projects, sequences = tuple(projects), tuple(catalog)
    session, revision, path = window.history, window.history.revision, window.project_path
    def current():
        return (window.project_path == path and window.sequences is catalog
                and not (getattr(window, '_scan_busy', False) or getattr(window, '_saving', False)
                         or pending_output_issue(window)))
    dialog.review(lambda event: QueueStore().review(projects, sequences, project_path=path,
                  revision=revision, cancelled=event.is_set), session, revision, current=current)
    return dialog


def close_queue(window):
    run = getattr(window, '_queue_run', None)
    if run:
        run.runner.cancel()
    dialog = getattr(window, '_queue_dialog', None)
    if dialog:
        dialog.force_close()
    power = getattr(window, '_queue_power', None)
    if power:
        power.cancel()


def _summary(row):
    name = Path(row['document']).stem if row['document'] else 'Untitled'
    settings = row['settings']
    return (f"{row['state'].capitalize()} · {name} · {row['name']}\n"
            f"{profile_text(settings)} · {row['frames']:,} frames · "
            f"{len(row['completed']):,}/{len(row['paths']):,} outputs")


def _destinations(row):
    published = {entry['path'] for entry in row['completed']}
    pending = row['pending'] and row['pending']['path']
    replacements = set(row['overwrite'])
    for path in row['paths']:
        if path in published:
            label = 'Published'
        elif path == pending:
            label = 'Publication unconfirmed'
        else:
            label = 'Replace' if path in replacements else 'Planned'
        yield f'{label} · {path}'


class DeliveryQueue(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title='Delivery queue', content_width=660, content_height=640)
        self.owner = owner
        self.jobs, self.revision = [], None
        self._last_busy = self._owner_busy()
        self._closed = False
        self._event = self._refreshing = self.confirmation = None
        self._chooser = Gio.Cancellable()
        self.connect('closed', self._dismissed)
        self.connect_after('closed', release_dialog)
        self._timer = GLib.timeout_add_seconds(1, self._tick)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                       margin_top=8, margin_bottom=18, margin_start=20, margin_end=20)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.info = _text('Reading the queue…', 'heading')
        self.status = _text('')
        body.append(self.info)
        body.append(self.status)
        self.selection = Gtk.SingleSelection(autoselect=False, can_unselect=True)
        self.selection.connect('notify::selected', self._state)
        body.append(_rows(self.selection, 'Deliveries and history', 228))
        bar = Gtk.Box(spacing=6)
        self.actions = {}
        for action, label in (('up', 'Up'), ('down', 'Down'), ('duplicate', 'Duplicate…'), ('pause', 'Pause'),
                              ('resume', 'Resume'), ('cancel', 'Cancel job'), ('remove', 'Remove…')):
            if action == 'pause':
                body.append(bar)
                bar = Gtk.Box(spacing=6)
            button = Gtk.Button(label=label, sensitive=False)
            button.connect('clicked', self._action, action)
            self.actions[action] = button
            bar.append(button)
        body.append(bar)
        self.message = _text('')
        self.details = _text('')
        self.details.set_selectable(True)
        body.append(self.message)
        body.append(Gtk.ScrolledWindow(child=self.details, propagate_natural_height=True, max_content_height=88,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.foot = Gtk.Box(spacing=8)
        self.support = ['']
        self.power = Gtk.DropDown.new_from_strings(['Keep computer on'])
        self.power.update_property([Gtk.AccessibleProperty.LABEL], ['After this run'])
        self.power.set_sensitive(False)
        self.power.set_tooltip_text('Checking available power actions.')
        self.foot.append(self.power)
        self.foot.append(Gtk.Box(hexpand=True))
        self.refresh_button = Gtk.Button(label='Refresh')
        self.refresh_button.connect('clicked', lambda *_: self.refresh())
        self.foot.append(self.refresh_button)
        self.start = Gtk.Button(label='Run queue', css_classes=['suggested-action'], sensitive=False)
        self.start.connect('clicked', self._start)
        self.foot.append(self.start)
        body.append(self.foot)
        _work(_power_support, self._power_loaded)

    def _power_loaded(self, options, error):
        if self._closed:
            return
        if not options:
            self.power.set_tooltip_text('Power actions are unavailable in this desktop session.')
            return
        self.support.extend(options)
        labels = ['Keep computer on'] + ['Suspend after this run' if key == 'Suspend' else 'Shut down after this run'
                                         for key in options]
        self.power.set_model(Gtk.StringList.new(labels))
        self.power.set_tooltip_text('Applies to this run only. A 30-second countdown lets you cancel.')
        self._state()

    def _dismissed(self, *_):
        self._closed = True
        self._chooser.cancel()
        if self._event:
            self._event.set()
        if self.confirmation:
            self.confirmation.force_close()
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = None
        if self.owner._queue_dialog is self:
            self.owner._queue_dialog = None

    def _tick(self):
        if self._closed:
            return False
        if getattr(self.owner, '_queue_run', None) or any(row['state'] in RUNNING for row in self.jobs):
            self.refresh()
        elif self._owner_busy() != self._last_busy:
            self._state()
        return True

    def _owner_busy(self):
        return any(getattr(self.owner, key, False) for key in
                   ('_rendering', '_scan_busy', '_saving', '_cache_transfer', '_closed'))

    def _current(self):
        index = self.selection.get_selected()
        return self.jobs[index] if index < len(self.jobs) else None

    def _state(self, *_):
        row = self._current()
        index = self.selection.get_selected()
        waiting = sum(item['state'] == 'queued' for item in self.jobs)
        running = bool(getattr(self.owner, '_queue_run', None)) or any(item['state'] in RUNNING for item in self.jobs)
        self._last_busy = self._owner_busy()
        busy = running or self._event is not None or self._last_busy
        self.start.set_sensitive(not busy and bool(waiting))
        self.power.set_sensitive(not busy and len(self.support) > 1)
        self.info.set_label(f"{waiting} waiting · {sum(item['state'] == 'completed' for item in self.jobs)} completed"
                            if self.jobs else 'No deliveries yet. Add an output from Deliver.')
        allowed = {}
        if not row:
            self.message.set_label('')
            self.details.set_label('')
        else:
            settings = row['settings']
            unit = 'images/s' if settings.get('mode') == 'retained' else 'frames/s'
            elapsed = f" · {row['seconds']:.1f} s" if row['seconds'] else ''
            speed = f" · {row['fps']:.1f} {unit}" if row['fps'] else ''
            message = f"{row['request'].capitalize()} requested…" if row['request'] else row['message']
            self.message.set_label(f"{message}{elapsed}{speed}")
            master = next((item for item in self.jobs if item['id'] in row['dependencies']), None)
            proxies = [item for item in self.jobs if row['id'] in item['dependencies']]
            link = ''
            if master:
                link = f"Linked master · {master['name']} · {master['state']}"
            elif proxies:
                link = 'Linked proxies · ' + ', '.join(item['name'] for item in proxies)
            self.details.set_label('\n'.join(filter(None, [link, profile_text(settings), verification_text(settings),
                                                        *settings.get('advice', ()), *_destinations(row)])))
            if not self._event and not row['request']:
                state = row['state']
                allowed = {
                    'up': not running and index > 0 and self.jobs[index - 1] is not master,
                    'down': not running and index + 1 < len(self.jobs)
                            and row['id'] not in self.jobs[index + 1]['dependencies'],
                    'pause': state in RUNNING or state == 'queued',
                    'resume': state in RETRY and not running,
                    'cancel': state in RUNNING or state in ('queued', 'paused'),
                    'duplicate': not busy,
                    'remove': not running and not proxies,
                }
        for key, button in self.actions.items():
            button.set_sensitive(allowed.get(key, False))

    def _show(self, result, error):
        if self._closed:
            return
        if error:
            self.status.set_label(error)
            self._state()
            return
        old = self._current()
        self.jobs, self.revision = result['jobs'], result['revision']
        self.selection.set_model(Gtk.StringList.new([_summary(item) for item in self.jobs]))
        if self.jobs:
            index = next((i for i, item in enumerate(self.jobs) if old and item['id'] == old['id']), 0)
            self.selection.set_selected(index)
        self._state()

    def refresh(self):
        if self._closed or self._event or self._refreshing:
            return
        marker = self._refreshing = object()
        def show(result, error):
            if not self._closed and self._refreshing is marker:
                self._refreshing = None
                if error or self.revision != result['revision']:
                    self._show(result, error)
                else:
                    self._state()
        _work(lambda: QueueStore().inspect(), show)

    def review(self, task, session, revision, *, current=None):
        if self._closed or self._event:
            return
        self._refreshing = None
        event = self._event = threading.Event()
        self.status.set_label('Checking photos and destinations…')
        self._state()
        def done(batch, error):
            if self._closed or event is not self._event:
                return
            self._event = None
            if (error or self.owner.history is not session or session.revision != revision
                    or current and not current()):
                self.status.set_label(error or 'The project changed. Review these outputs again.')
                self.refresh()
                return
            self.status.set_label('')
            self._confirm(batch, session, revision, current=current)
        _work(lambda: task(event), done)

    def _confirm(self, batch, session, revision, *, current=None):
        jobs = batch.summary()['jobs']
        paths = [path for job in jobs for path in job['paths']]
        existing = {path for job in jobs for path in job['existing']}
        alert = self.confirmation = Adw.AlertDialog(heading='Add to delivery queue?',
            body=f'{len(jobs)} deliveries · {len(paths)} outputs · {len(existing)} replacements. '
                 'Saved settings and photo lists stay fixed. Run the queue when ready.')
        alert.set_prefer_wide_layout(True)
        alert.add_response('back', 'Cancel')
        alert.add_response('add', 'Add to queue')
        alert.set_close_response('back')
        alert.set_default_response('back')
        alert.set_response_appearance('add', Adw.ResponseAppearance.SUGGESTED)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        rows = []
        for job in jobs:
            settings = job['settings']
            rows.append(f"{job['variant']['name']} · {job['frames']:,} frames\n{profile_text(settings)}")
            if settings['mode'] != 'video':
                rows.append(verification_text(settings))
            rows.extend(settings['advice'])
            rows.extend(('Replace · ' if path in existing else 'New · ') + path for path in job['paths'])
        model = Gtk.StringList.new(rows)
        box.append(_rows(Gtk.NoSelection.new(model), 'Reviewed destinations', 150))
        full = self.full = Gtk.CheckButton(label='Fully decode each movie before publication')
        full.set_active(any(job['full_verification'] for job in jobs))
        full.set_visible(any(job['variant']['kind'] == 'video' for job in jobs))
        box.append(full)
        allow = self.overwrite = Gtk.CheckButton(label='Allow replacing only the existing files listed above')
        allow.set_visible(bool(existing))
        allow.connect('toggled', lambda *_: alert.set_response_enabled('add', allow.get_active()))
        alert.set_response_enabled('add', not existing)
        box.append(allow)
        alert.set_extra_child(box)
        def response(_alert, choice):
            self.confirmation = None
            if self._closed:
                return
            if choice != 'add' or existing and not allow.get_active():
                self.refresh()
                return
            if self.owner.history is not session or session.revision != revision or current and not current():
                self.status.set_label('The project changed. Review these outputs again.')
                self.refresh()
                return
            overwrite, verify = allow.get_active(), full.get_active()
            self._mutate(lambda: QueueStore().enqueue(batch.with_verification(verify), overwrite=overwrite))
        alert.connect('response', response)
        alert.present(self.owner)

    def _mutate(self, task):
        if self._event:
            return
        self._event = threading.Event()
        self._refreshing = None
        self.status.set_label('')
        self._state()
        def done(result, error):
            self._event = None
            self._show(result, error)
            if error:
                self.refresh()
        _work(task, done)

    def _action(self, _button, action):
        row = self._current()
        if not row:
            return
        identifier, revision = row['id'], self.revision
        if action == 'duplicate':
            chooser = Gtk.FileDialog(title='Choose a new folder for the duplicate')
            if row['kind'] == 'photos':
                chooser.set_initial_name('Corrected photos')
                chooser.save(self.owner, self._chooser, self._duplicate, identifier)
            else:
                chooser.select_folder(self.owner, self._chooser, self._duplicate, identifier)
            return
        if action == 'remove':
            dialog = Adw.AlertDialog(heading='Remove this delivery?', body='Files already delivered stay on disk.')
            dialog.add_response('back', 'Cancel')
            dialog.add_response('remove', 'Remove')
            dialog.set_default_response('back')
            dialog.set_close_response('back')
            dialog.set_response_appearance('remove', Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.connect('response', lambda _, response: self._mutate(
                lambda: QueueStore().change('remove', identifier, expected_revision=revision))
                if response == 'remove' and not self._closed else None)
            dialog.present(self.owner)
            return
        position = None
        if action in ('up', 'down'):
            position = self.selection.get_selected() + (1 if action == 'down' else -1)
            action = 'move'
        if row['state'] in RUNNING:
            revision = None  # phase transitions are expected. The action targets this job ID only.
        self._mutate(lambda: QueueStore().change(action, identifier, expected_revision=revision, index=position))

    def _duplicate(self, chooser, result, identifier):
        if self._closed:
            return
        try:
            row = next(item for item in self.jobs if item['id'] == identifier)
            file = chooser.save_finish(result) if row['kind'] == 'photos' else chooser.select_folder_finish(result)
            if file and file.get_path():
                path = Path(file.get_path())
                self.review(lambda event: QueueStore().duplicate_review(identifier, path, cancelled=event.is_set),
                            self.owner.history, self.owner.history.revision)
        except (GLib.Error, StopIteration):
            self.refresh()

    def _start(self, *_):
        if self._event or getattr(self.owner, '_queue_run', None):
            return
        if getattr(self.owner, '_scan_busy', False) or getattr(self.owner, '_saving', False):
            self.status.set_label('Wait for the project scan or save to finish.')
            return
        countdown = getattr(self.owner, '_queue_power', None)
        if countdown:
            countdown.cancel()
        action = self.support[self.power.get_selected()]
        self.power.set_selected(0)
        run = QueueRun(self.owner, self.revision, action)
        if not self.owner._begin_queue_delivery(run.runner):
            self.status.set_label('Wait for the current operation to finish.')
            return
        self.owner._queue_run = run
        self.status.set_label('Waiting for preview resources…')
        self._state()
        GLib.timeout_add(50, run.ready)


class QueueRun:
    def __init__(self, owner, revision, power):
        self.owner, self.revision, self.power = owner, revision, power
        self.runner = FFmpegRunner()
        self.session = owner.history
        self.start_revision = self.session.revision
        self._progress_time = 0

    def ready(self):
        if getattr(self.owner, '_closed', False) or self.runner._cancelled.is_set():
            return self.done(None, 'Queue cancelled before delivery.')
        try:
            if not self.owner._delivery_released():
                return True
            def deliver():
                self.store = QueueStore()
                return self.store.run(self.runner, expected_revision=self.revision, status=self.progress, log=self.log)
            _work(deliver, self.done)
        except Exception as error:
            return self.done(None, str(error))
        return False

    def log(self, text):
        if hasattr(self.owner, '_append_log'):
            GLib.idle_add(self.owner._append_log, str(text)[:2048])

    def progress(self, phase, index, count, name, frame=0, total=None):
        now = time.monotonic()
        if not frame or frame == total or now - self._progress_time > .12:
            self._progress_time = now
            GLib.idle_add(self.owner._queue_progress, phase, index, count, name, frame, total)

    def done(self, result, error):
        owner = self.owner
        if getattr(owner, '_queue_run', None) is not self:
            return False
        owner._queue_run = None
        if getattr(owner, '_closed', False):
            return False
        if result is None:
            success, message = False, error or 'Delivery stopped before a result was available.'
            owner._finish_queue_delivery(message, success)
        else:
            success, message = result['success'], result['message']
            completed = tuple(Path(path) for path in result['completed'])
            if not success and completed:
                owner._append_log('\n'.join(f"Published · {path}" for path in completed))
            receipt = RenderResult(completed=completed, cancelled=result['cancelled'], message=message, success=success)
            # Keep the cancellable countdown in front when a power action was requested.
            owner._finish_queue_delivery(message, success, receipt, open_folder=not self.power)
        dialog = getattr(owner, '_queue_dialog', None)
        if dialog:
            dialog.status.set_label(message)
            dialog.refresh()
        application = owner.get_application()
        if application and not owner.is_active() and application.get_is_registered():
            notice = Gio.Notification.new('Delivery complete' if success else 'Delivery stopped')
            notice.set_body(message)
            application.send_notification('delivery-queue', notice)
        if self.power and success and not self.runner._cancelled.is_set():
            self.completed_revision = result.get('queue_revision')
            _countdown(self)
        return False


_LOGIN = ('org.freedesktop.login1', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager')


def _login_bus():
    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def _power_support():
    """Only offer actions the desktop allows without interactive authorization."""
    bus = _login_bus()
    supported = []
    for action in ('Suspend', 'PowerOff'):
        try:
            answer = bus.call_sync(*_LOGIN, 'Can' + action, None, GLib.VariantType.new('(s)'),
                                   Gio.DBusCallFlags.NONE, 1500, None)
        except GLib.Error:
            continue
        if answer.unpack() == ('yes',):
            supported.append(action)
    return supported


def _idle(run, *, final=False):
    owner = run.owner
    if (run.runner._cancelled.is_set() or run.session is not owner.history
            or run.start_revision != owner.history.revision or owner.saved_project != owner.history.current
            or owner.history._group is not None
            or any(getattr(owner, name, False) for name in ('_rendering', '_queue_run', '_scan_busy', '_saving',
                    '_playing', '_cache_transfer', '_closed', '_pending_export', '_full_preview_source',
                    '_resolve_import', '_drag', '_framing_transfer_busy', '_playback_building', '_playback_pending'))):
        return False
    if any(getattr(getattr(owner, name, None), key, None) for key in ('pending', '_drag') for name in
           ('pan_zoom_editor', 'straighten_editor', 'warp_editor', 'lens_editor',
            'trim_editor', 'retime_editor', 'deflicker_editor')):
        return False
    dialog = getattr(owner, '_queue_dialog', None)
    countdown = getattr(owner, '_queue_power', None)
    if (getattr(dialog, '_event', None) or getattr(dialog, 'confirmation', None)
            or owner.get_visible_dialog() not in (None, dialog, getattr(countdown, 'alert', None))):
        return False
    changes = getattr(owner, 'source_changes', None)
    if getattr(changes, '_pending', None) or getattr(changes, '_timer', None):
        return False
    # Delivery completion can schedule automatic preview work. Allow that work
    # to settle during the countdown, then decline power if it is still active.
    if final and (any(getattr(owner, name, False) for name in
                      ('_stabilize_runner', '_still_runner', '_still_pending', '_detail_runner', '_detail_timeout',
                       '_recipe_future', '_finished_pending', '_playback_closing', '_scrub_closing',
                       '_scan_active', '_scan_pending'))
                  or getattr(getattr(owner, '_scrub_cache', None), 'busy', False)
                  or getattr(getattr(owner, '_finished_cache', None), 'busy', False)
                  or getattr(getattr(owner, 'proof', None), 'runner', None)
                  or getattr(getattr(owner, 'deflicker_editor', None), '_runner', None)
                  or getattr(getattr(owner, 'versions', None), '_pending', None)):
        return False
    app = owner.get_application()
    if not app or any(other is not owner for other in app.get_windows()):
        return False
    try:
        return (not pending_output_issue(owner) and owner._pending_crop_axis() is None
                and owner._project_from_ui() == owner.history.current)
    except Exception:
        return False


def _power_ready(action, revision, store=None):
    if type(revision) is not int or action not in _power_support():
        return False
    with (store or QueueStore()).completed_guard(revision) as ready:
        return ready


def _power_request(run):
    """Acquire on a worker. GTK releases the locks even if the user cancelled meanwhile."""
    from .rendering import _export_lock
    if run.power not in _power_support():
        return None
    bus = _login_bus()
    with ExitStack() as locks:
        if (locks.enter_context(run.store.completed_guard(run.completed_revision))
                and locks.enter_context(_export_lock())):
            return bus, locks.pop_all()
    return None


def _perform_power(bus, action, done):
    """Dispatch from GTK immediately after the final idle check. Never request elevation."""
    def finished(connection, result):
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            done(None, str(error))
    bus.call(*_LOGIN, action, GLib.Variant('(b)', (False,)), None, Gio.DBusCallFlags.NONE, 3000, None, finished)


def _countdown(run):
    if not _idle(run):
        run.log('Power action skipped. The project changed or another task is active.')
        return
    def ready(available, error):
        if available and not error and _idle(run) and not getattr(run.owner, '_queue_power', None):
            run.owner._queue_power = _PowerCountdown(run)
        elif not getattr(run.owner, '_closed', False):
            run.log('Power action skipped. ' + (error or 'The queue changed or another task is active.'))
    _work(lambda: _power_ready(run.power, run.completed_revision, run.store), ready)


class _PowerCountdown:
    """A fresh opt-in is required for every run. Losing idle state cancels it."""
    def __init__(self, run):
        self.run = run
        self.remaining = 30
        action = 'Shutting down' if run.power == 'PowerOff' else 'Suspending'
        self.alert = Adw.AlertDialog(heading=action + ' after delivery')
        self.alert.add_response('cancel', 'Keep computer on')
        self.alert.set_default_response('cancel')
        self.alert.set_close_response('cancel')
        self.alert.connect('response', lambda *_: self.cancel())
        self.alert.set_body('Delivery finished. Power action in 30 seconds.')
        self.alert.present(run.owner)
        self.timer = GLib.timeout_add_seconds(1, self._tick)

    def cancel(self):
        if self.run.owner._queue_power is self:
            self.run.owner._queue_power = None
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = None
            self.alert.force_close()

    def _tick(self):
        self.remaining -= 1
        if self.remaining and _idle(self.run):
            self.alert.set_body(f'Delivery finished. Power action in {self.remaining} seconds.')
            return True
        self.timer = None
        if not self.remaining and self.run.owner._queue_power is self and _idle(self.run):
            self.alert.set_body('Checking for unfinished deliveries…')
            _work(lambda: _power_request(self.run), self._ready)
        else:
            self._finished(None, 'The project changed or another task is active.')
            self.cancel()
        return False

    def _ready(self, request, error):
        try:
            if self.run.owner._queue_power is not self:
                return
            if request is None or not _idle(self.run, final=True):
                return self._finished(None, error or 'Another task is active or the action is unavailable.')
            _perform_power(request[0], self.run.power, self._finished)
        finally:
            if request is not None:
                request[1].close()
            self.cancel()

    def _finished(self, _result, error):
        owner = self.run.owner
        if error and not getattr(owner, '_closed', False):
            self.run.log('Power action skipped. ' + error)
