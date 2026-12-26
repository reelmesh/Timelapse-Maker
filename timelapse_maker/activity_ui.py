"""An expandable view of existing preview, analysis, cache and delivery jobs."""
from gi.repository import Adw, GLib, Gtk

from .window_lifetime import release_dialog
from .inspector_ui import TOOLS
from .timeline import edit_kinds


JOBS = {'proof': 'Viewer', 'scrub': 'Source proxies', 'finished': 'Processed frames',
        'exposure': 'Exposure and colour', 'motion': 'Camera motion', 'delivery': 'Delivery'}


def _effects(settings):
    enabled = edit_kinds(settings)
    return [label for key, label, *_ in TOOLS if key in enabled]


def details(proof):
    w = proof.window
    target = proof.key
    requested = w.history.current.settings_for(w.active_ref)
    enabled = _effects(requested)
    sequence = w._preview_sequence()
    text = [w._edit_name(sequence) if sequence else '', proof.status]
    if proof.detail != proof.status:
        text.append(proof.detail)
    if target:
        included = _effects(target[4])
        omitted = [name for name in enabled if name not in included]
        if included:
            text.append(("Applied · " if proof.images else "Requested · ") + ', '.join(included))
        if omitted:
            text.append("Outside this stage · " + ', '.join(omitted))
    elif enabled:
        text.append("Enabled · " + ', '.join(enabled))
    photo = proof.photo or (w._preview_path.name if w._preview_path else None)
    if photo and photo not in proof.detail:
        frame = "Output frame" if w._preview_timing else "Photo"
        text.append(f"{photo} · {frame} {w._preview_index + 1:,}")
    return '\n'.join(filter(None, text))


def cache_status(manager, status, paused, reason):
    if paused:
        state = 'Paused by you'
    elif status.state == 'partial':
        state = 'Selected range ready'
    elif status.state == 'cached':
        state = 'Ready'
    elif manager.paused:
        state = 'Waiting · ' + (reason or 'foreground task')
    else:
        state = 'Building' if manager.busy else 'Waiting'
    rate = manager.rate()
    remaining = status.total - status.done
    eta = f' · about {max(1, round(remaining / rate)):,} s left' if (
        rate > 0 and status.done >= 24 and remaining > 0 and state == 'Building'
        and status.state == 'caching' and manager.clip(manager.active).requested is None) else ''
    return f'{state} · {status.done:,} of {status.total:,} frames{eta}'


class Activity(Adw.Dialog):
    def __init__(self, window):
        super().__init__(title='Background tasks', content_width=476, content_height=570)
        self.w = window
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_start=16,
                      margin_end=16, margin_bottom=16)
        view.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.rows = {}
        self._targets = {}
        for key, label in JOBS.items():
            row = Gtk.Box(spacing=8)
            row.append(Gtk.Label(label=label, xalign=0, hexpand=True, css_classes=['heading']))
            action = Gtk.Button(label='Cancel')
            action.connect('clicked', lambda _b, item=key: self.activate_job(item))
            row.append(action)
            box.append(row)
            info = Gtk.Label(xalign=0, wrap=True, selectable=True, max_width_chars=48)
            box.append(info)
            self.rows[key] = info, action
            box.append(Gtk.Separator())
        self.diagnostic = Gtk.Label(xalign=0, selectable=True, wrap=True)
        box.append(Gtk.Expander(label='Preview diagnostics', child=self.diagnostic))
        self.update()
        self.timer = GLib.timeout_add(350, self.update)
        self.connect('closed', self._closed)
        self.connect_after('closed', release_dialog)

    def _closed(self, *_):
        self._targets.clear()
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def activate_job(self, key):
        w = self.w
        # A click can arrive after this job finished and before the next 350 ms poll.
        button = self.rows[key][1]
        action, target = button.get_label(), self._targets.get(key)
        if w._closed or not button.get_sensitive() or target is None:
            return
        self.update(activating=True)
        if (not button.get_sensitive() or button.get_label() != action
                or self._targets[key] != target):
            return
        if key == 'proof' or key == 'finished' and target[0] is w.proof:
            if action == 'Cancel':
                w.proof.cancel()
            else:
                w.proof.retry()
        elif key in ('scrub', 'finished'):
            manager, ref, *_ = target
            if action == 'Pause':
                w._paused_builds.add(key)
                manager.pause()
            elif action == 'Resume' or manager.retry_failed(ref):
                w._paused_builds.discard(key)
                (w._scrub_fill if key == 'scrub' else w._finished_fill)()
        elif key == 'delivery':
            w._cancel()
        elif action == 'Cancel':
            target[0].cancel()
        elif key == 'exposure':
            w.deflicker_editor._schedule(force=True)
        else:
            try:
                w._restart_stabilize()
            except ValueError as error:
                w._toast(str(error))
        self.update(activating=True)

    def update(self, *, activating=False):
        w = self.w
        if w._closed:
            self.timer = None
            return False
        def display(key, target, text, sensitive, button='Cancel', reason=''):
            label, action = self.rows[key]
            # Keep the displayed operation stable from press through release.
            if not activating and action.get_state_flags() & Gtk.StateFlags.ACTIVE:
                return
            self._targets[key] = target
            title = f"{button} " + ("preview" if key == 'proof' else JOBS[key].lower())
            hint = text if sensitive else reason or f"No {JOBS[key].lower()} task is running."
            tooltip = title if sensitive else hint
            if (label.get_text() == text and action.get_label() == button
                    and action.get_sensitive() == bool(sensitive) and action.get_tooltip_text() == tooltip):
                return
            label.set_label(text)
            action.set_label(button)
            action.set_sensitive(bool(sensitive))
            action.set_tooltip_text(tooltip)
            action.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, hint])
        p = w.proof
        reason = p.retry_reason()
        preview = p, p.generation, w._still_generation
        display('proof', preview, details(p),
                p.cancelable or not reason, 'Cancel' if p.cancelable else 'Retry', reason)
        blocked = ('Wait for delivery to finish.' if w._rendering else
                   'Pause playback to retry.' if w._playing else
                   'Wait for the scan to finish.' if w._scan_busy else '')
        sequence = w._preview_sequence()
        for key in ('scrub', 'finished'):
            manager = getattr(w, '_' + key + '_cache', None)
            paused = key in w._paused_builds
            if key == 'finished' and not paused:
                # The previous recipe's manager can still be paused behind the new one.
                title = w._edit_name(sequence) + '\n' if sequence else ''
                if getattr(w, '_finished_pending', None) is not None:
                    display(key, None, title + 'Preparing processed frames…', False, 'Pause',
                            'Wait for preparation to finish.')
                    continue
                error = getattr(w, '_finished_error', None)
                if error or getattr(w, '_finished_failed', False):
                    error = error or 'Could not open the preview cache.'
                    display(key, (*preview, getattr(w, '_finished_memo', None)),
                            title + error + '\nCheck the source and storage, then retry the viewer.',
                            not (blocked or reason), 'Retry', blocked or reason)
                    continue
            ref = manager.active if manager else None
            clip = manager.clip(ref) if manager else None
            target = manager, ref, clip, clip.requested if clip else None
            if not clip:
                text = 'Paused by you' if paused else 'Idle'
                display(key, target, text, paused and not w._rendering,
                        'Resume' if paused else 'Pause', blocked if w._rendering else '')
                continue
            status = manager.status(ref)
            title = w._edit_name(clip.sequence) + '\n'
            if status.state == 'failed' and not paused:
                remedy = ('Check the source files and refresh the sequence.' if clip.error else
                          'Check the drive, then retry the failed frames.')
                wait = blocked or ('Wait for background work to resume.' if manager.paused else '')
                display(key, target, title + 'Could not build frames. ' + remedy,
                        not clip.error and not wait, 'Retry', remedy if clip.error else wait)
            elif status.state == 'over_budget' and not paused:
                remedy = 'Insufficient cache space. Choose a smaller range or change the storage budget.'
                display(key, target, title + remedy, False, 'Pause', remedy)
            else:
                pause = w.BACKGROUND_PAUSES.get(getattr(w, '_finished_blocked', None)) if key == 'finished' else None
                text = cache_status(manager, status, paused, pause)
                display(key, target, title + text, not w._rendering and (paused or not manager.complete),
                        'Resume' if paused else 'Pause', blocked if w._rendering else '')
        for key, editor, runner in (('exposure', w.deflicker_editor, w.deflicker_editor._runner),
                                    ('motion', w.stabilize_editor, getattr(w, '_stabilize_runner', None))):
            request = editor._wanted if key == 'exposure' else getattr(w, '_stabilize_key', None)
            target = runner, request, sequence
            text = editor.status.get_text() or 'Idle'
            if sequence and request:
                text = w._edit_name(sequence) + '\n' + text
            if runner:
                cancelling = runner._cancelled.is_set()
                if cancelling:
                    text += '\nCancelling…'
                elif editor.progress.get_visible() and editor.progress.get_text():
                    text += '\n' + editor.progress.get_text()
                display(key, target, text, not cancelling, reason='Cancellation requested.')
            elif request and sequence and (
                    editor._failed_key == request and editor.sequence is sequence if key == 'exposure' else
                    request != getattr(w, '_stabilize_ready', None) and request[-1] == id(sequence)):
                display(key, target, text, not blocked, 'Retry', blocked)
            else:
                display(key, target, text, False)
        status = (w.progress.get_text() or "Preparing") if w._rendering else 'Idle'
        if delivery := getattr(w, '_delivery_session', None):
            status += '\n' + delivery.status
        cancelling = w._rendering and w._cancel_requested
        display('delivery', w.runner if w._rendering else None, status, w._rendering and not cancelling,
                reason='Cancellation requested.' if cancelling else '')
        self.diagnostic.set_label(f"{p.quality} · request {p.generation:,} · image generation {w._still_generation:,}\n"
                                  + (f"{len(p.images)} processed images" if p.images else "No refined frame"))
        return True
