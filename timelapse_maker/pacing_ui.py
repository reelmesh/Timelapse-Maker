"""Review a pacing or temporal correction before committing a single edit."""
from gi.repository import Adw, GLib, Gtk

from .window_lifetime import release_dialog
from . import frame_review
from .engine import TimingMap
from .operations import apply_pacing
from .pacing import timing_summary
from .queue_ui import _work
from .review_ui import _choice, _label
from .runner import StillRunner
from .temporal import EFFECTS, REPAIRS

MODES = {'manual': 'Keep current pacing', 'progress': 'Visible progress', 'interval': 'Capture intervals',
         'adaptive': 'Select by change', 'repair': 'Replace or skip a photo'}
METHODS = {**REPAIRS, 'skip': 'Exclude and shorten', 'restore': 'Restore original'}
HINTS = {
    'manual': 'Set a duration or adjust effects without changing the speed curve.',
    'progress': 'Give more time to visible changes. This replaces the current speed curve.',
    'interval': 'Use elapsed camera time. Repeated or reversed timestamps stop the proposal.',
    'adaptive': 'Keep section endpoints and the largest visible changes. Other photos become cuts.',
    'repair': 'A replacement preserves duration. Only neighbours in the same section can be used.',
}
EFFECT_NOTES = {
    'blend': 'Mix in the previous 1, 2 or 3 photos for a 3, 5 or 7 photo window.',
    'average': 'Average a centred window in linear light.',
    'median': 'Suppress short transients with the median of each channel.',
    'exposure': 'Give the centre photo more weight for a smoother exposure.',
    'blur': 'Open the shutter further when more photos land on one output frame.',
    'trails': 'Keep the brightest sample of each channel. The window sets the reset interval.',
}


def present(window):
    if not window._preview_sequence() or not window._finish_crop_entry() or window._rendering:
        window._toast('Choose an available sequence and finish the current operation.')
        return
    if not getattr(window, '_pacing_dialog', None):
        window._pacing_dialog = PacingDialog(window)
    window._pacing_dialog.present(window)
    return window._pacing_dialog


class PacingDialog(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title='Pacing and effects', content_width=568, content_height=640)
        self.owner = owner
        self.session = owner.history
        self.reference = owner.active_ref
        self.clip_id = self.session.clip_id(self.reference)
        self.revision = self.session.revision
        self.settings = self.session.current.settings_for(self.reference)
        self.frame_count = owner._preview_sequence().frame_count
        timing = TimingMap(self.settings, self.frame_count)
        self.runner = self.proposal = self.identity = None
        self.closed = False
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        box = self.inputs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                                    margin_top=6, margin_start=18, margin_end=18, margin_bottom=12)
        view.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        box.append(_label(f'{timing.trimmed_count:,} kept photos  ·  {timing.output_frames:,} frames  ·  '
                          f'{timing.duration:.3f} s', 'heading'))
        self.mode = _choice('Pacing', list(MODES.values()))
        self.row('Pacing', self.mode)
        self.hint = _label()
        box.append(self.hint)
        self.frame = Gtk.SpinButton.new_with_range(1, self.frame_count, 1)
        self.frame.set_value(1 + (owner._playhead_source()[1] or 0))
        self.frame_row = self.row('Source photo', self.frame)
        self.method = _choice('Replacement', list(METHODS.values()))
        self.method_row = self.row('Replacement', self.method)
        self.keep = Gtk.SpinButton.new_with_range(1, timing.trimmed_count, 1)
        self.keep.set_value(min(timing.trimmed_count, max(2, timing.trimmed_count // 2)))
        self.keep_row = self.row('Photos to keep', self.keep)
        self.fit = Gtk.CheckButton(label='Fit duration (seconds)', hexpand=True)
        self.seconds = Gtk.SpinButton.new_with_range(.001, 86400, .001)
        self.seconds.set_value(timing.duration)
        self.row(self.fit, self.seconds)
        self.fit.connect('toggled', self.changed)
        box.append(Gtk.Separator())
        box.append(_label('Temporal effects', 'heading'))
        box.append(_label('Window in photos  ·  Strength in percent. Effects reset at every cut or split. '
                          'Check the paused Accurate view for moving detail.'))
        self.effects = {}
        existing = {key: (n, v) for key, n, v in self.settings.temporal_effects}
        for key in dict.fromkeys([*existing, *EFFECTS]):
            check = Gtk.CheckButton(label=EFFECTS[key], hexpand=True)
            check.set_active(key in existing)
            check.set_tooltip_text(EFFECT_NOTES[key])
            check.connect('toggled', self.changed)
            n, strength = existing.get(key, (48 if key == 'trails' else 3, .5))
            count = Gtk.SpinButton.new_with_range(*((2, 10000, 1) if key == 'trails' else (3, 7, 2)))
            count.set_value(n)
            count.set_snap_to_ticks(True)
            percent = Gtk.SpinButton.new_with_range(0, 100, 1)
            percent.set_value(strength * 100)
            self.row(check, count, percent)
            count.update_property([Gtk.AccessibleProperty.LABEL], [EFFECTS[key] + ' window in photos'])
            percent.update_property([Gtk.AccessibleProperty.LABEL], [EFFECTS[key] + ' strength in percent'])
            self.effects[key] = check, count, percent
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=12,
                         margin_start=18, margin_end=18)
        view.add_bottom_bar(footer)
        self.status = _label()
        footer.append(self.status)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        footer.append(actions)
        self.inspect = Gtk.Button(label='Review changes')
        self.inspect.connect('clicked', self.preview)
        actions.append(self.inspect)
        self.stop = Gtk.Button(label='Cancel', visible=False)
        self.stop.connect('clicked', lambda *_: self.runner and self.runner.cancel())
        actions.append(self.stop)
        self.apply = Gtk.Button(label='Apply', sensitive=False, css_classes=['suggested-action'])
        self.apply.connect('clicked', self.commit)
        actions.append(self.apply)
        self.connect('closed', self._close)
        self.connect_after('closed', release_dialog)
        self.changed()

    def row(self, title, *widgets):
        row = Gtk.Box(spacing=10)
        row.append(Gtk.Label(label=title, xalign=0, hexpand=True, mnemonic_widget=widgets[0])
                   if isinstance(title, str) else title)
        for widget in widgets:
            row.append(widget)
            widget.connect('value-changed' if isinstance(widget, Gtk.SpinButton) else 'notify::selected', self.changed)
        self.inputs.append(row)
        return row

    def changed(self, *_):
        self.proposal = self.identity = None
        mode = tuple(MODES)[self.mode.get_selected()]
        self.hint.set_label(HINTS[mode])
        self.frame_row.set_visible(mode == 'repair')
        self.method_row.set_visible(mode == 'repair')
        self.keep_row.set_visible(mode == 'adaptive')
        self.seconds.set_sensitive(self.fit.get_active())
        for check, count, percent in self.effects.values():
            count.set_sensitive(check.get_active())
            percent.set_sensitive(check.get_active())
        self.apply.set_sensitive(False)
        self.status.set_label('Review the drops, repeats and duration before applying.')

    def current(self):
        # Show original in the modeless photo review can change the active
        # sequence without making a history entry.
        return (not self.closed and not self.owner._closed and self.owner.history is self.session
                and self.revision == self.session.revision and self.owner.active_ref == self.reference)

    def options(self):
        mode = tuple(MODES)[self.mode.get_selected()]
        opts = dict(mode=mode, effects=[(key, n.get_value_as_int(), v.get_value() / 100)
                    for key, (check, n, v) in self.effects.items() if check.get_active()])
        if mode == 'repair':
            opts.update(frame=self.frame.get_value_as_int()-1, method=tuple(METHODS)[self.method.get_selected()])
        if mode == 'adaptive':
            opts.update(keep=self.keep.get_value_as_int())
        if self.fit.get_active():
            opts.update(target_seconds=self.seconds.get_value())
        return opts

    def preview(self, *_):
        if self.runner:
            return
        self.proposal = self.identity = None
        self.apply.set_sensitive(False)
        if not self.current():
            self.status.set_label('Project or sequence changed. Reopen Pacing and effects to review the current edit.')
            return
        opts = self.options()
        project, catalog = self.session.current, tuple(self.owner.sequences)
        reference, clip_id, frame_count = self.reference, self.clip_id, self.frame_count
        root = self.owner._preview_cache_root() / 'analyses'
        mode = opts['mode']
        visual = mode in ('progress', 'interval', 'adaptive')
        runner = StillRunner()
        if visual and not self.owner._begin_review(runner):
            self.status.set_label('Wait for the current operation to finish.')
            return
        self.runner = runner
        self.inputs.set_sensitive(False)
        self.inspect.set_sensitive(False)
        self.stop.set_visible(True)
        self.status.set_label('Checking source photos…')
        def progress(phase, i, count):
            if i == count or i % max(1, count // 100) == 0:
                GLib.idle_add(self._progress, runner, phase, i, count)
        def work():
            if visual:
                review = frame_review.analyze(project, catalog, clip_id, runner=runner, root=root,
                                              progress=progress, rules=['interval' if mode == 'interval' else 'motion'],
                                              policy='report')
                opts['changes'] = review.timestamps if mode == 'interval' else review.changes
                identity = review.identity
            else:
                # Manual changes and replacements also depend on this exact photo list.
                _, _, identity = frame_review._context(project, catalog, clip_id, runner._cancelled.is_set,
                                                       None, samples=True)
            proposal = apply_pacing(project, catalog, clip_id, **opts)
            stats = timing_summary(proposal.settings_for(reference), frame_count)
            return proposal, stats, identity
        def done(result, error):
            self.runner = None
            if visual and not self.owner._closed:
                self.owner._finish_review()
            if self.closed:
                return False
            self.inputs.set_sensitive(True)
            self.inspect.set_sensitive(True)
            self.stop.set_visible(False)
            if runner._cancelled.is_set() or not self.current():
                self.status.set_label('Cancelled or project changed. No changes applied.')
            elif error:
                self.status.set_label(error)
            else:
                self.proposal, stats, self.identity = result
                self.apply.set_sensitive(self.proposal != self.session.current)
                self.status.set_label(
                    f"{stats['frames']:,} frames · {stats['seconds']:.3f} s · {stats['hold_frames']:,} held\n"
                    f"{stats['dropped']:,} dropped · {stats['repeated']:,} repeated · "
                    f"{stats['excluded']:,} excluded · {stats['replaced']:,} replaced"
                    + ('' if self.apply.get_sensitive() else '\nSettings are unchanged.'))
            return False
        def ready():
            if runner._cancelled.is_set() or not self.current():
                return done(None, 'Cancelled')
            try:
                if visual and not self.owner._delivery_released():
                    return True
                _work(work, done)
            except Exception as error:
                return done(None, str(error))
            return False
        if ready():
            GLib.timeout_add(50, ready)

    def _progress(self, runner, phase, i, count):
        if runner is self.runner and not self.closed:
            self.status.set_label(f'{phase} · {i:,} of {count:,} photos')
        return False

    def commit(self, *_):
        if self.runner or not self.proposal or not self.current():
            self.status.set_label('Project or sequence changed. Review timing again before applying.')
            return
        self.apply.set_sensitive(False)
        self.inputs.set_sensitive(False)
        self.inspect.set_sensitive(False)
        self.stop.set_visible(True)
        self.status.set_label('Rechecking source photos…')
        self.runner = runner = StillRunner()
        project, catalog = self.session.current, tuple(self.owner.sequences)
        proposal, clip_id, identity = self.proposal, self.clip_id, self.identity
        def verify():
            frame_review._verify_identity(project, catalog, clip_id, identity, cancelled=runner._cancelled.is_set)
        def finish(_, error):
            self.runner = None
            if self.closed:
                return False
            self.stop.set_visible(False)
            self.inputs.set_sensitive(True)
            self.inspect.set_sensitive(True)
            if runner._cancelled.is_set():
                error = 'Cancelled. No changes applied.'
            if (error or not self.current() or self.proposal is not proposal
                    or not self.owner._apply_review_project(proposal)):
                self.proposal = self.identity = None
                self.status.set_label(error or 'Project changed. Review timing again.')
            else:
                self.close()
            return False
        try:
            _work(verify, finish)
        except Exception as error:
            finish(None, str(error))

    def _close(self, *_):
        self.closed = True
        if self.runner:
            self.runner.cancel()
        self.owner._pacing_dialog = None
