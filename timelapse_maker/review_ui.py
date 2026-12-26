"""Modeless photo review. The underlying viewer stays available for full-resolution checks."""
from __future__ import annotations

from collections import Counter
import threading
import time

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from . import frame_review as review
from .engine import TimingMap
from .preferences import read_preferences
from .project import SequenceRef
from .queue_ui import _work
from .review_analysis import shadow_trial
from .runner import StillRunner
from .variants_ui import pending_output_issue


_POLICIES = ('suggest', 'report', 'automatic')
_ACTIONS = {'': 'Undecided', 'keep': 'Keep', 'mark': 'Mark', 'exclude': 'Exclude',
            'restore': 'Restore', 'spot': 'Add spot', 'keyframe': 'Add keyframe'}


def _label(text='', style='dim-label'):
    return Gtk.Label(label=text, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=[style], max_width_chars=68)


def _choice(title, labels):
    control = Gtk.DropDown.new_from_strings(labels)
    control.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return control


def _texture(item):
    return Gdk.MemoryTexture.new(item.width, item.height, Gdk.MemoryFormat.R8G8B8,
                                 GLib.Bytes.new(item.rgb), item.width * 3)


def _clips(window):
    project = window.history.current
    catalog = {SequenceRef.of(item): item for item in window.sequences}
    clips = {entry.reference: entry for entry in project.clips}
    return [(clips[ref], catalog[ref]) for ref in project.display_order if ref in catalog]


def _clip_names(window, clips):
    names = []
    for i, (clip, item) in enumerate(clips, 1):
        label = window.history.current.label_for(clip.reference)[0] or item.frames[0].name
        suffix = getattr(window, '_edit_suffix', {}).get(clip.reference, ' · Duplicate' if clip.reference.instance_id else '')
        names.append(f'{i} · {label[:24]}{suffix} · {item.frame_count:,} photos')
    return names


def _automatic_settings(prefs):
    return tuple(prefs[key] for key in ('review-policy', 'review-automatic-rules', 'review-exclude-duplicates'))


def present(window):
    dialog = getattr(window, '_review_dialog', None)
    if not dialog:
        clips = _clips(window)
        if not clips:
            window._toast('Open or relink a photo sequence before reviewing it.')
            return None
        window._review_dialog = dialog = ReviewWindow(window, clips)
    elif not (dialog._runner or dialog._checking or dialog.confirmation):
        dialog._refresh_clips()
    dialog.present()
    return dialog


def close(window):
    """Release the transient during owner shutdown, including unfinished checks."""
    dialog = getattr(window, '_review_dialog', None)
    if dialog:
        dialog._closed = True
        dialog.close()


class ReviewWindow(Adw.Window):
    def __init__(self, owner, clips):
        super().__init__(title='Review photos', transient_for=owner, default_width=690, default_height=760)
        self.owner, self.clips = owner, clips
        self._menu_session = owner.history
        self._closed = False
        self._syncing = True
        self._runner = self._checking = self.confirmation = self.report = None
        self._last_progress = 0.
        self._applied = False
        self.choices, self.features = {}, {}
        self.connect('close-request', self._dismiss)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20,
                       margin_end=20, margin_top=10, margin_bottom=20)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=body, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_content(view)
        self.inputs = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.append(self.inputs)
        top = Gtk.Box(spacing=8)
        self._names = _clip_names(owner, clips)
        active_ref = getattr(owner, 'active_ref', owner.history.current.active_sequence)
        active = next((i for i, (clip, _) in enumerate(clips) if clip.reference == active_ref), 0)
        self.clip = _choice('Sequence', self._names)
        self.clip.set_selected(active)
        self.clip.set_hexpand(True)
        self.workflow = _choice('Workflow', [entry[0] for entry in review.WORKFLOWS.values()])
        top.append(self.clip)
        top.append(self.workflow)
        self.inputs.append(top)
        self.description = _label()
        self.inputs.append(self.description)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=6)
        self.options = Gtk.Expander(label='Checks, reference and approval', child=details)
        self.inputs.append(self.options)
        self.rules = {}
        grid = Gtk.Grid(row_spacing=4, column_spacing=12, column_homogeneous=True)
        for i, (rule, title) in enumerate(review.RULES.items()):
            check = self.rules[rule] = Gtk.CheckButton(label=title)
            check.connect('toggled', self._changed)
            grid.attach(check, i % 2, i // 2, 1, 1)
        details.append(grid)
        second = Gtk.Box(spacing=10)
        self.policy = _choice('Review policy', ['Ask for approval', 'Report only', 'Automatic'])
        prefs = self._preferences()
        self.policy.set_selected(_POLICIES.index(prefs.get('review-policy', 'suggest')))
        second.append(self.policy)
        second.append(Gtk.Box(hexpand=True))
        self.reference = Gtk.SpinButton.new_with_range(1, clips[active][1].frame_count, 1)
        self.reference.set_numeric(True)
        self.reference.update_property([Gtk.AccessibleProperty.LABEL], ['Comparison photo'])
        second.append(Gtk.Label(label='Reference photo', mnemonic_widget=self.reference))
        second.append(self.reference)
        details.append(second)
        self.policy_note = _label()
        self.inputs.append(self.policy_note)
        self.clip.connect('notify::selected', self._clip_changed)
        self.workflow.connect('notify::selected', self._workflow_changed)
        self.reference.connect('value-changed', self._changed)
        self.policy.connect('notify::selected', self._changed)
        self._clip_changed()
        self._workflow_changed()
        toolbar = Gtk.Box(spacing=8)
        self.start = Gtk.Button(label='Review photos', css_classes=['suggested-action'])
        self.start.connect('clicked', self._start)
        toolbar.append(self.start)
        self.discard = Gtk.Button(label='Discard pending choices…', visible=False)
        self.discard.connect('clicked', self._discard)
        toolbar.append(self.discard)
        self.progress = Gtk.ProgressBar(hexpand=True, valign=Gtk.Align.CENTER, show_text=True, visible=False)
        toolbar.append(self.progress)
        self.stop = Gtk.Button(label='Cancel', visible=False)
        self.stop.connect('clicked', self._cancel)
        toolbar.append(self.stop)
        body.append(toolbar)
        self.status = _label('', 'heading')
        self.warnings = _label()
        body.append(self.status)
        body.append(self.warnings)
        self.results = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        body.append(self.results)
        self.selection = Gtk.SingleSelection(can_unselect=False)
        self.selection.connect('notify::selected', self._selected)
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', lambda _, row: row.set_child(Gtk.Label(xalign=0, margin_top=7, margin_bottom=7,
                       margin_start=10, margin_end=10, ellipsize=Pango.EllipsizeMode.END)))
        factory.connect('bind', lambda _, row: row.get_child().set_label(row.get_item().get_string()))
        self.listview = Gtk.ListView(model=self.selection, factory=factory, css_classes=['boxed-list'])
        self.listview.update_property([Gtk.AccessibleProperty.LABEL], ['Photo findings'])
        self.listview.connect('activate', self._activate_finding)
        self.scroll = Gtk.ScrolledWindow(child=self.listview, min_content_height=128,
                                         hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.results.append(self.scroll)
        self.reason = _label()
        self.results.append(self.reason)
        self.photos = Gtk.Box(spacing=8, homogeneous=True)
        self.results.append(self.photos)
        self.row_tools = Gtk.Box(spacing=8)
        self.goto = Gtk.Button(label='Show original')
        self.goto.connect('clicked', lambda *_: self._navigate())
        self.row_tools.append(self.goto)
        self.action = _choice('Decision for this photo', list(_ACTIONS.values()))
        self.action.connect('notify::selected', self._decide)
        self.row_tools.append(self.action)
        self.note = Gtk.Entry(placeholder_text='Decision note', max_length=400, hexpand=True, width_chars=14)
        self.note.update_property([Gtk.AccessibleProperty.LABEL], ['Decision note'])
        self.note.connect('changed', self._decide)
        self.row_tools.append(self.note)
        self.results.append(self.row_tools)
        self.workflow_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.preset = Gtk.Expander(label='Workflow suggestions', child=self.workflow_box)
        self.results.append(self.preset)
        bottom = Gtk.Box(spacing=8)
        self.summary = _label()
        self.summary.set_hexpand(True)
        bottom.append(self.summary)
        self.apply = Gtk.Button(label='Review changes…', css_classes=['suggested-action'], sensitive=False)
        self.apply.connect('clicked', self._prepare)
        bottom.append(self.apply)
        self.results.append(bottom)
        self._syncing = False
        self._changed()

    def _preferences(self):
        return read_preferences(settings=getattr(self.owner, 'settings_store', None))['values']

    def _refresh_clips(self):
        if self._has_pending():
            if not self._current():
                self.status.set_label('Project changed. Discard pending choices to review the current edit.')
            return False
        clips = _clips(self.owner)
        names = _clip_names(self.owner, clips)
        if self._menu_session is self.owner.history and clips == self.clips and names == self._names:
            return True
        if not clips:
            self._changed()
            self.status.set_label('Open or relink a photo sequence before reviewing it.')
            return False
        self._menu_session, self.clips, self._names = self.owner.history, clips, names
        ref = getattr(self.owner, 'active_ref', self.owner.history.current.active_sequence)
        active = next((i for i, (clip, _) in enumerate(clips) if clip.reference == ref), 0)
        self._syncing = True
        self.clip.set_model(Gtk.StringList.new(names))
        self.clip.set_selected(active)
        if self.mode == 'automatic':
            self.policy.set_selected(0)
        self._syncing = False
        self._clip_changed()
        self.status.set_label('The sequence list changed. Check the selection and run review again.')
        return False

    def _dismiss(self, *_):
        if not self._closed and self._has_pending():
            if self._checking:
                self._cancel()
            self._discard(closing=True)
            return True
        self._closed = True
        self._cancel()
        if self.confirmation:
            self.confirmation.force_close()
        if self.owner._review_dialog is self:
            self.owner._review_dialog = None
        GLib.idle_add(release_dialog, self)
        return False

    def _has_pending(self):
        return bool(self.report and not self._applied and
                    (self.choices or any(check.get_active() for check in self.features.values())))

    def _discard(self, *_, closing=False):
        if self.confirmation or not self._has_pending():
            return
        report, batch = self.report, self._batch()
        alert = self.confirmation = Adw.AlertDialog(
            heading='Discard pending choices?',
            body='This removes the unapplied decisions, notes and workflow suggestions you selected.')
        alert.add_response('back', 'Back')
        alert.add_response('discard', 'Discard and close' if closing else 'Discard choices')
        alert.set_default_response('back')
        alert.set_close_response('back')
        alert.set_response_appearance('discard', Adw.ResponseAppearance.DESTRUCTIVE)
        def respond(dialog, response):
            if self.confirmation is not dialog:
                return
            self.confirmation = None
            if self._closed or response != 'discard':
                return
            if self.report is not report or self._batch() != batch:
                self.status.set_label('Decisions changed. Check them before discarding.')
                return
            if closing:
                self._closed = True
                GLib.idle_add(self.close)
            elif self._current() and self._configuration() == self._run_configuration:
                self.choices.clear()
                self._display()
                self.status.set_label('Pending choices discarded.')
            else:
                self.report = None
                self._changed()
                if self._refresh_clips():
                    self.status.set_label('Pending choices discarded. Review the current edit again.')
        alert.connect('response', respond)
        alert.present(self)

    def _cancel(self, *_):
        if self._runner:
            self._runner.cancel()
        if self._checking:
            self._checking.set()
        self.stop.set_sensitive(False)
        self.status.set_label('Stopping photo review…')

    def _workflow_changed(self, *_):
        self.workflow_id = tuple(review.WORKFLOWS)[self.workflow.get_selected()]
        self.description.set_label(review.WORKFLOWS[self.workflow_id][1])
        was_syncing = self._syncing
        self._syncing = True
        if not was_syncing and self.policy.get_selected() == 2:
            self.policy.set_selected(0)
        for rule, check in self.rules.items():
            check.set_active(rule in review.DEFAULT_RULES[self.workflow_id])
        self._syncing = was_syncing
        self._changed()

    def _clip_changed(self, *_):
        index = self.clip.get_selected()
        if index >= len(self.clips):
            return
        count = self.clips[index][1].frame_count
        self.reference.set_range(1, count)
        self.reference.set_value(count)
        self._changed()

    def _changed(self, *_):
        if self._syncing or self._has_pending():
            return
        self.report = None
        self.choices.clear()
        self.features.clear()
        self.apply.set_sensitive(False)
        self.results.set_visible(False)
        self._state()
        self.status.set_label('')
        self.warnings.set_label('')
        self.mode = _POLICIES[self.policy.get_selected()]
        prefs = self._preferences()
        self._shown_settings = _automatic_settings(prefs)
        rules = [key for key, check in self.rules.items() if check.get_active()]
        self.start.set_sensitive(bool(rules))
        if self.mode == 'automatic':
            automatic = [key for key in prefs['review-automatic-rules'].split(',') if key in rules]
            titles = ', '.join(review.RULES[key] for key in automatic)
            note = f'Automatically mark strong findings for {titles}.' if titles else 'Select automatic rules in Preferences first.'
            if 'duplicate' in automatic and prefs['review-exclude-duplicates']:
                note += (' Cut exact duplicates while protecting markers, references, corrections and the held photo.'
                         ' Source photos stay on disk.')
            self.start.set_sensitive(bool(automatic))
            self.start.set_label('Review and apply rules')
        else:
            note = 'Report only. No project edits.' if self.mode == 'report' else 'You choose which changes to apply.'
            self.start.set_label('Review photos')
        self.policy_note.set_label(note)

    def _current(self):
        return (not self._closed and not getattr(self.owner, '_closed', False)
                and self.owner.history is self.session and self.session.revision == self.revision
                and self.session.current is self._project and self.catalog == tuple(self.owner.sequences)
                and self.binding is getattr(self.owner, '_project_file', None))

    def _ready(self):
        owner = self.owner
        pending_crop = getattr(owner, '_pending_crop_axis', None)
        return (self._current() and self._configuration() == self._run_configuration
                and self.session._group is None and not pending_output_issue(owner)
                and not any(getattr(owner, key, False) for key in
                            ('_saving', '_rendering', '_scan_busy', '_drag', '_cleanup_drag',
                             '_cache_transfer', '_framing_transfer_busy'))
                and (pending_crop is None or pending_crop() is None)
                and not any(getattr(editor, 'pending', None) or getattr(editor, '_drag', None)
                            for editor in (getattr(owner, name, None) for name in (
                                'pan_zoom_editor', 'straighten_editor', 'transform_editor', 'warp_editor',
                                'lens_editor', 'trim_editor', 'retime_editor', 'deflicker_editor'))))

    def _rules_changed(self):
        self.policy.set_selected(1 if self._preferences()['review-policy'] == 'report' else 0)
        self._changed()
        self.status.set_label('Automatic review settings changed. Check the rules before starting again.')

    def _configuration(self):
        return (self.clip.get_selected(), self.workflow.get_selected(), self.policy.get_selected(),
                self.reference.get_value_as_int(),
                tuple(key for key, check in self.rules.items() if check.get_active()))

    def _commit(self, proposed):
        if not self._ready():
            return False
        # Show original is a temporary view. Applying to a duplicate must not
        # switch the viewer back to another edit or create a navigation undo.
        index = self._last_navigation
        ref = self.current_clip.reference
        viewing = (index is not None and getattr(self.owner, '_preview_timing', None) is None
                   and getattr(self.owner, 'active_ref', None) == ref
                   and getattr(self.owner, '_preview_index', None) == index
                   and self.owner.tabs['Sequences'].get_active())
        if not self.owner._apply_review_project(proposed):
            return False
        self._project, self.revision = self.session.current, self.session.revision
        self.timing = TimingMap(self._project.settings_for(ref), len(self.report.names))
        self._applied = True
        self.choices.clear()
        if viewing:
            self.owner._review_frame(ref, index)
        return True

    def _state(self):
        busy = bool(self._runner or self._checking)
        pending = self._has_pending()
        self.inputs.set_sensitive(not busy and not pending)
        self.start.set_visible(not busy and not pending)
        self.discard.set_visible(not busy and pending)
        self.inputs.set_tooltip_text('Apply or discard pending choices before changing checks.' if pending else None)
        self.results.set_sensitive(not busy)
        self.stop.set_visible(busy)
        self.stop.set_sensitive(busy)
        self.progress.set_visible(busy)

    def _start(self, *_):
        if (self._closed or self._runner or self._checking or self.confirmation or not self._refresh_clips()
                or self.clip.get_selected() >= len(self.clips) or not self.start.get_sensitive()):
            return
        prefs = self._preferences()
        if self.mode == 'automatic' and self._shown_settings != _automatic_settings(prefs):
            self._rules_changed()
            return
        if message := pending_output_issue(self.owner):
            self.status.set_label(message)
            return
        runner = StillRunner()
        if not self.owner._begin_review(runner):
            self.status.set_label('Wait for the current operation to finish.')
            return
        self.session = self.owner.history
        self.revision = self.session.revision
        self.binding = getattr(self.owner, '_project_file', None)
        self._project = project = self.session.current
        self.catalog = catalog = tuple(self.owner.sequences)
        self.current_clip, sequence = self.clips[self.clip.get_selected()]
        opts = dict(workflow=self.workflow_id, rules=[key for key, check in self.rules.items() if check.get_active()],
                    reference=self.reference.get_value_as_int() - 1, policy=self.mode, preferences=prefs)
        self._run_settings = self._shown_settings
        self._run_configuration = self._configuration()
        self._last_navigation = self.report = None
        self.choices.clear()
        self._runner = runner
        self._state()
        self.results.set_visible(False)
        self.status.set_label('Waiting for preview resources…')
        self.progress.set_fraction(0)
        self.progress.set_text('Preparing…')
        self.warnings.set_label('')
        clip_id = self.current_clip.id
        root = self.owner._preview_cache_root() / 'analyses'
        def progress(phase, index, count):
            now = time.monotonic()
            if now - self._last_progress < .1 and index != count:
                return
            self._last_progress = now
            GLib.idle_add(self._update_progress, runner, phase, index, count)
        def work():
            result = review.analyze(project, catalog, clip_id, runner=runner, root=root, progress=progress, **opts)
            automatic = (review.candidate(project, catalog, result, automatic=True, cancelled=runner._cancelled.is_set)
                         if opts['policy'] == 'automatic' else None)
            return result, automatic
        def ready():
            if self._closed or runner._cancelled.is_set() or not self._current():
                return self._done(None, 'Review cancelled or project changed.')
            try:
                if not self.owner._delivery_released():
                    return True
            except Exception as error:
                return self._done(None, str(error))
            self.status.set_label(f'Checking {sequence.frame_count:,} photos…')
            _work(work, self._done)
            return False
        GLib.timeout_add(45, ready)

    def _update_progress(self, runner, phase, index, count):
        if not self._closed and runner is self._runner:
            self.progress.set_fraction(index / count)
            self.progress.set_text(f'{phase} · {index:,}/{count:,}')
        return False

    def _done(self, result, error):
        was_cancelled = self._runner._cancelled.is_set()
        self._runner = None
        if not getattr(self.owner, '_closed', False):
            self.owner._finish_review()
        if self._closed:
            return False
        self._state()
        if error or was_cancelled or not self._current() or self._run_configuration != self._configuration():
            self.status.set_label(error or ('Photo review cancelled.' if was_cancelled else 'The project changed. Review it again.'))
            return False
        self.report, automatic = result
        if automatic is not None and self._run_settings != _automatic_settings(self._preferences()):
            self._rules_changed()
            return False
        self._applied = False
        self.choices = {}
        count = len(self.report.findings)
        self.status.set_label(f'{count:,} findings in {len(self.report.names):,} photos' if count else
                              f'No findings in {len(self.report.names):,} photos.')
        self.warnings.set_label(' '.join(self.report.warnings))
        try:
            self.timing = TimingMap(self.session.current.settings_for(self.current_clip.reference), len(self.report.names))
        except ValueError as error:
            self.status.set_label(f'Check the sequence timing before applying a review. {error}')
            return False
        if automatic is not None and automatic != self.session.current:
            if not self._commit(automatic):
                self.status.set_label('The project changed or an edit is unfinished. Review again when ready.')
                return False
            self.status.set_label('Automatic rules applied as one undo step. Review again for manual changes.')
        self._display()
        return False

    def _display(self):
        self._syncing = True
        self._previous = {row.source_index: row for row in self.session.current.review_decisions
                          if row.clip_id == self.current_clip.id}
        self.model = Gtk.StringList.new([self._title(row) for row in self.report.findings])
        self.selection.set_model(self.model)
        self.results.set_visible(True)
        self.scroll.set_visible(bool(self.report.findings))
        self.row_tools.set_visible(bool(self.report.findings))
        self.features = {}
        while child := self.workflow_box.get_first_child():
            self.workflow_box.remove(child)
        for item in self.report.features():
            check = self.features[item['id']] = Gtk.CheckButton(label=item['title'])
            check.connect('toggled', self._pending)
            check.set_sensitive(not item['unavailable'])
            self.workflow_box.append(check)
            self.workflow_box.append(_label(item['unavailable'] or item['effect']))
        self.preset.set_label(review.WORKFLOWS[self.workflow_id][0] + ' suggestions')
        self.preset.set_sensitive(self.mode != 'report' and not self._applied)
        self._syncing = False
        self._selected()
        self._pending()

    def _title(self, row):
        i = row.source_index
        choice, previous = self.choices.get(i), self._previous.get(i)
        tail = ''
        if choice and choice['rule'] == row.rule:
            tail = f" · {_ACTIONS[choice['action']]} (pending)"
        elif previous and row.rule in previous.rules:
            tail = f' · {_ACTIONS[previous.action]} (previous review)'
        return f'{i+1:,} · {review.RULES[row.rule]} · {row.confidence:.0%}{tail} · {self.report.names[i]}'

    def _row(self):
        index = self.selection.get_selected()
        return self.report.findings[index] if self.report and index < len(self.report.findings) else None

    def _reason(self, row):
        previous = self._previous.get(row.source_index)
        if not previous or row.rule in previous.rules:
            return row.reason
        rules = ', '.join(review.RULES[key] for key in previous.rules)
        note = ' and its note' if previous.note else ''
        return (f"{row.reason}\nSaved decision for {rules} · {_ACTIONS[previous.action]}. "
                f"Applying another decision replaces this record{note}.")

    def _selected(self, *_):
        if self._syncing:
            return
        row = self._row()
        while child := self.photos.get_first_child():
            self.photos.remove(child)
        if not row:
            self.reason.set_label('')
            return
        i = row.source_index
        self._syncing = True
        reason = self._reason(row)
        frames = {j: title for j, title in ((i-1, 'Before'), (i, 'Flagged'), (i+1, 'After'))
                  if 0 <= j < len(self.report.names)}
        if row.match_index is not None:
            frames[row.match_index] = 'Match'
        if self.workflow_id == 'artwork' and self.report.samples:
            frames.setdefault(self.report.options.reference, 'Reference')
        for index, title in frames.items():
            image = self.report.samples[index] if self.report.samples else None
            self._photo(image, f'{title} · {index+1}', index)
        if row.rule == 'shadow' and self.report.samples:
            trial = shadow_trial(*self.report.samples[i-1:i+2])
            if trial:
                self._photo(trial, 'Trial only', None)
        actions = ['', 'keep', 'mark']
        if self.timing.settings.trim_start <= i <= self.timing.last_source:
            actions.append('exclude' if self.timing.kept_position(i) is not None else 'restore')
        if row.spot:
            actions.append('spot')
        if row.curve and self.timing.kept_position(i) is not None:
            actions.append('keyframe')
        self._actions = actions
        self.action.set_model(Gtk.StringList.new([_ACTIONS[item] for item in actions]))
        choice = self.choices.get(i, {})
        if choice and choice['rule'] != row.rule:
            reason += (f"\n{_ACTIONS[choice['action']]} is pending for {review.RULES[choice['rule']]}. "
                       'Choosing a decision here replaces it.')
            choice = {}
        self.reason.set_label(reason)
        index = actions.index(choice['action']) if choice.get('action') in actions else 0
        self.action.set_selected(index)
        previous = self._previous.get(i)
        self.note.set_text(choice.get('note', previous.note if previous and row.rule in previous.rules else ''))
        self.action.set_sensitive(self.mode != 'report' and not self._applied)
        self.note.set_sensitive(self.action.get_sensitive() and index > 0)
        self._syncing = False

    def _photo(self, item, label, index):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        if item is not None:
            box.append(Gtk.Picture(paintable=_texture(item), can_shrink=True, height_request=66))
        box.append(Gtk.Label(label=label, ellipsize=Pango.EllipsizeMode.END))
        if item is None:
            box.append(Gtk.Label(label=self.report.names[index], css_classes=['dim-label'],
                                 ellipsize=Pango.EllipsizeMode.MIDDLE))
        if index is None:
            box.set_tooltip_text('Conservative local shadow trial. No correction is exported.')
            self.photos.append(box)
        else:
            button = Gtk.Button(child=box, css_classes=['flat'], tooltip_text=self.report.names[index])
            button.connect('clicked', lambda *_: self._navigate(index))
            self.photos.append(button)

    def _activate_finding(self, _list, position):
        if self.report and 0 <= position < len(self.report.findings):
            self.selection.set_selected(position)
            self._navigate()

    def _navigate(self, index=None):
        row = self._row()
        if not row:
            return
        if not self._ready():
            self.status.set_label('The project changed or an edit is unfinished. Review the sequence again.')
            return
        index = row.source_index if index is None else index
        if self.owner._review_frame(self.current_clip.reference, index):
            self._last_navigation = index
        else:
            self.status.set_label('The source is unavailable. Reopen or relink the sequence.')

    def _decide(self, widget, *_):
        if self._syncing or self.mode == 'report' or self._applied:
            return
        row = self._row()
        if not row or self.action.get_selected() >= len(self._actions):
            return
        i = row.source_index
        action = self._actions[self.action.get_selected()]
        self.note.set_sensitive(bool(action))
        replacing = action and i in self.choices and self.choices[i]['rule'] != row.rule
        if action:
            self.choices[i] = dict(source_index=i, rule=row.rule, action=action, note=self.note.get_text())
        elif self.choices.get(i, {}).get('rule') == row.rule:
            self.choices.pop(i, None)
        if widget is self.note:
            return  # Notes do not change titles or the decision count.
        selected = self.selection.get_selected()
        self._syncing = True
        for n, other in enumerate(self.report.findings):
            if other.source_index == i:
                self.model.splice(n, 1, [self._title(other)])
        self.selection.set_selected(selected)
        self._syncing = False
        if replacing:
            # Replacing the dropdown model during its own notification can crash GTK.
            self.reason.set_label(self._reason(row))
        self._pending()

    def _pending(self, *_):
        if self._syncing:
            return
        count = sum(check.get_active() for check in self.features.values())
        self.summary.set_label(f'{len(self.choices):,} photo decisions · {count} workflow settings')
        self.apply.set_sensitive(bool(self.choices or count) and self.mode != 'report' and not self._applied)
        self._state()

    def _batch(self):
        return (tuple(self.choices.values()),
                tuple(key for key, check in self.features.items() if check.get_active()))

    def _prepare(self, *_):
        if self._checking or self._runner or self.confirmation or not self.report or self._applied:
            return
        if not self._ready():
            self.status.set_label('The project changed or an edit is unfinished. Review this sequence again.')
            return
        project, catalog, report = self._project, self.catalog, self.report
        choices, features = self._batch()
        def current():
            return self.report is report and self._batch() == (choices, features) and self._ready()
        check = self._checking = threading.Event()
        self.progress.set_text('Checking decisions…')
        self._state()
        def done(proposed, error):
            self._checking = None
            if self._closed:
                return
            self._state()
            if error or check.is_set() or not current():
                self.status.set_label(error or 'Review cancelled or decisions changed. Check the sequence again.')
                return
            if proposed == project:
                self.status.set_label('The selected decisions and settings already match this edit.')
                return
            counts = Counter(choice['action'] for choice in choices)
            changes = [f'{_ACTIONS[action]} · {count}' for action, count in counts.items()]
            replaced = [choice['source_index'] + 1 for choice in choices
                        if (previous := self._previous.get(choice['source_index']))
                        and previous.note and previous.note != choice['note']]
            if replaced:
                changes.append(f'Replace the saved decision note for photo {replaced[0]:,}.' if len(replaced) == 1
                               else f'Replace {len(replaced):,} saved decision notes.')
            if counts['spot']:
                changes.append('Enable Spots across this sequence.')
            if counts['keyframe']:
                changes.append('Enable the selected correction curves across this sequence.')
            changes.extend(f"{item['title']} · {item['effect']}" for item in report.features() if item['id'] in features)
            updated = TimingMap(proposed.settings_for(self.current_clip.reference), len(report.names))
            removed = len(self.timing.settings.gap_repairs) - len(updated.settings.gap_repairs)
            if removed:
                changes.append('Remove the existing replacement on the chosen photo.' if removed == 1 else
                               f'Remove existing replacements on {removed:,} chosen photos.')
            body = (self._names[self.clip.get_selected()] + '\n\n' + '\n'.join(changes)
                    + f'\n\nOutput frames · {self.timing.output_frames:,} → {updated.output_frames:,}'
                    '\nOne undo step. Original photos stay on disk.')
            alert = self.confirmation = Adw.AlertDialog(heading='Apply reviewed changes?', body=body)
            alert.set_body_use_markup(False)
            alert.add_response('back', 'Back')
            alert.add_response('apply', 'Apply changes')
            alert.set_close_response('back')
            alert.set_default_response('back')
            alert.set_response_appearance('apply', Adw.ResponseAppearance.SUGGESTED)
            alert.connect('response', lambda dialog, choice: self._approved(
                dialog, choice, proposed, project, catalog, report, current))
            alert.present(self)
        _work(lambda: review.candidate(project, catalog, report, choices, features=features, cancelled=check.is_set), done)

    def _approved(self, dialog, choice, proposed, project, catalog, report, current):
        if self.confirmation is not dialog:
            return
        self.confirmation = None
        if choice != 'apply' or self._checking or self._closed:
            return
        if not current():
            self.status.set_label('Project or decisions changed. Review the changes again.')
            return
        check = self._checking = threading.Event()
        self.progress.set_text('Checking originals…')
        self._state()
        def done(_ignored, error):
            self._checking = None
            if self._closed:
                return
            self._state()
            if error or check.is_set() or not current() or not self._commit(proposed):
                self.status.set_label(error or 'Project or decisions changed. Check the sequence again.')
                return
            self.status.set_label('Review applied. Run it again to make further decisions.')
            self._display()
        _work(lambda: report.verify(project, catalog, cancelled=check.is_set), done)
