"""Inspector tool settings, temporary comparisons and reviewed batch paste."""
from dataclasses import replace
import threading

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Graphene', '1.0')
from gi.repository import Adw, Gdk, GLib, Graphene, Gtk

from .window_lifetime import own_controller, release_dialog
from .engine import TimingMap
from .framing import fit_image
from .inspector_ui import TOOLS
from .preview import output_size
from .project import SequenceRef
from .proof import append_tile
from .shortcut_bindings import COMMANDS
from .variants_ui import pending_output_issue
from .tool_settings import (ToolSnapshot, comparison_settings, list_tool_presets, load_tool_preset,
                            modified_values, remove_tool_preset, reset_parameter, review_transfer, save_tool_preset)


_TITLES = {tool: title for tool, title, *_ in TOOLS}
_MODES = {'before': 'Before', 'solo': 'Solo', 'bypass': 'Bypass all', 'A': 'Settings A', 'B': 'Settings B'}
_EDIT = ('Timing', 'Framing')
_COORDINATES = ('straighten', 'warp', 'stabilize', 'spots', 'ramp', 'color_drift')


def _label(text='', *, heading=False):
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=58, hexpand=True,
                     css_classes=['heading' if heading else 'dim-label'])


def _button(text, clicked, *, suggested=False):
    button = Gtk.Button(label=text, css_classes=['suggested-action'] if suggested else [])
    button.connect('clicked', lambda *_: clicked())
    return button


class ToolSettings:
    """Only explicit Apply actions affect a project. A/B belongs to one clip in one open session."""

    def __init__(self, window):
        self.window = window
        self.mode = self.origin = self.clipboard = None
        self.slots = {}
        self.session = None
        self.button = Gtk.MenuButton(label='Settings', css_classes=['flat'],
                                     tooltip_text='Tool presets, copy settings and compare corrections')
        self.button.update_property([Gtk.AccessibleProperty.LABEL], ['Tool settings and comparisons'])
        self.popover = Gtk.Popover()
        self.button.set_popover(self.popover)
        self.popover.connect('show', self._populate)
        window.connect('notify::is-active', lambda w, _p: None if w.is_active() else self.stop())
        window.connect('map', self._mount)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self._key)
        own_controller(window, keys)

    def control(self):
        return self.button

    def _mount(self, w):
        if getattr(self, '_mounted', False):
            return
        self._mounted = True
        w.workspace.connect('notify::visible-child-name', lambda *_: self.stop())
        for area in (w.preview_area, w.output_area):
            click = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
            click.connect('pressed', self._return_to_edit)
            own_controller(area, click)
            menu = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY, propagation_phase=Gtk.PropagationPhase.CAPTURE)
            menu.connect('pressed', self._viewer_menu)
            own_controller(area, menu)

    def _return_to_edit(self, click, *_):
        if self.mode and click.get_current_button() != Gdk.BUTTON_MIDDLE and click.get_widget() is self._area():
            click.set_state(Gtk.EventSequenceState.CLAIMED)
            self.stop()

    def _viewer_menu(self, click, _presses, x, y):
        area = click.get_widget()
        w = self.window
        if area is w.preview_area and w._cleanup_viewer_tool() == 'spots':
            point = w._source_pixel(x, y)
            if point and w._spot_at(*point) is not None:
                return  # preserve direct right-click removal of an existing spot
        if self.viewer_menu(area, x, y):
            click.set_state(Gtk.EventSequenceState.CLAIMED)

    def viewer_menu(self, area, x=None, y=None):
        w = self.window
        if self.mode or w.workspace.get_visible_child_name() not in _EDIT:
            return False
        actions = ['settings-coordinates'] if w.inspector.active in _COORDINATES else []
        actions.extend(('settings-modified', 'settings-toggle', 'fit', 'actual'))
        if area is w.output_area and w.inspector.active == 'warp':
            actions.insert(1, 'reset-warp-point')
        popup = Gtk.Popover()
        popup.set_parent(area)
        popup.connect('closed', lambda menu: menu.unparent())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        popup.set_child(box)
        if x is not None:
            rect = Gdk.Rectangle()
            rect.x, rect.y, rect.width, rect.height = round(x), round(y), 1, 1
            popup.set_pointing_to(rect)
        context = ('viewer', area)
        for action in actions:
            reason = w._shortcuts.unavailable(action, context)
            if reason:
                continue
            button = _button(COMMANDS[action].label,
                             lambda name=action: (popup.popdown(), w._shortcuts.activate(name, context)))
            button.add_css_class('flat')
            box.append(button)
        if not box.get_first_child():
            popup.unparent()
            return False
        popup.popup()
        return True

    def cancel_drag(self, *, discard=False):
        """Invalidate a viewer draft before Escape, project replacement or a late gesture end."""
        w = self.window
        if getattr(w, '_split_drag_x', None) is not None:
            w._split_drag_x = None
            w._split = getattr(w, '_split_origin', w._split)
            w.output_area.queue_draw()
            return True
        editors = (w.pan_zoom_editor, w.straighten_editor, w.warp_editor, w.transform_editor, w.deflicker_editor)
        active = (w._drag is not None or getattr(w, '_cleanup_drag', None) is not None or
                  any(editor._drag is not None for editor in editors))
        if not active:
            return False
        for editor in editors:
            editor._drag = None
        w._drag = w._cleanup_drag = w._transform_start = None
        w.transform_editor._last = w.deflicker_editor._draft = w.stabilize_editor.tracking.draft = None
        w._draw_crop = False
        if not discard:
            w._apply_project(w.history.current.at_selection(w.active_ref))
            w._toast('Gesture cancelled.')
        return True

    def _key(self, _controller, key, _code, _state):
        if key == Gdk.KEY_Escape and self.mode and self.window._shortcuts.context()[0] not in ('dialog', 'text'):
            self.stop()
            return True
        return False

    def _slot(self, letter):
        w = self.window
        if self.session != w.history.session_id:
            self.session = w.history.session_id
            self.slots.clear()
        return w.history.session_id, w.history.clip_id(w.active_ref), letter

    def unavailable(self, action):
        w = self.window
        if action == 'settings-current':
            return '' if self.mode else 'The current edit is already visible.'
        if w._rendering or w._saving or w._scan_busy or getattr(w, '_framing_transfer_busy', False):
            return 'Finish the active operation first.'
        if issue := pending_output_issue(w):
            return issue
        if w.active_ref is None or not w._preview_size or not w._preview_sequence():
            return 'Select an online clip and wait for its first image.'
        if action == 'settings-coordinates' and w.inspector.active not in _COORDINATES:
            return 'Use this tool’s numeric fields in the Inspector.'
        if action == 'settings-toggle':
            switch = w.inspector.rows[w.inspector.active].switch
            if switch is None or not switch.is_sensitive():
                return 'The selected tool has no available switch.'
        if action == 'settings-paste' and self.clipboard is None:
            return 'Copy tool settings first.'
        if action.startswith(('settings-preview-', 'settings-apply-')):
            letter = action[-1].upper()
            if self._slot(letter) not in self.slots:
                return f'Store settings in {letter} on this clip first.'
        return ''

    def _populate(self, popover):
        w = self.window
        tool = w.inspector.active
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=10, margin_end=10,
                      margin_top=10, margin_bottom=10)
        popover.set_child(box)

        def row(*items):
            line = Gtk.Box(spacing=6)
            for name, title in items:
                action = 'settings-' + name
                button = _button(title, lambda key=action: self._activate(key))
                reason, label = self.unavailable(action), COMMANDS[action].label
                key = w._shortcuts.bindings.describe(action)
                button.set_sensitive(not reason)
                button.set_tooltip_text(reason or label + (f' ({key})' if key else ''))
                button.update_property([Gtk.AccessibleProperty.LABEL], [label])
                button.set_hexpand(True)
                line.append(button)
            box.append(line)

        box.append(_label(_TITLES.get(tool, 'Tool settings'), heading=True))
        row(('modified', 'Changes…'), ('presets', 'Presets…'))
        if tool in _COORDINATES:
            row(('coordinates', 'Edit coordinates or node values…'))
        row(('copy', 'Copy settings'), ('paste', 'Paste…'))
        row(('scopes', 'Image scopes…'))
        box.append(Gtk.Separator())
        box.append(_label('Compare without changing the export', heading=True))
        row(('before', 'Before'), ('solo', 'Solo'), ('bypass', 'Bypass all'))
        for letter in ('a', 'b'):
            row(('store-' + letter, 'Store ' + letter.upper()), ('preview-' + letter, 'View ' + letter.upper()),
                ('apply-' + letter, 'Apply ' + letter.upper() + '…'))
        row(('current', 'Return to current edit'))
        box.append(_label('Escape ends a comparison. A and B last until you close this project.'))

    def _activate(self, action):
        self.button.popdown()
        self.window._shortcuts.activate(action)

    def capture(self):
        w = self.window
        if not w._finish_crop_entry():
            raise ValueError('Finish editing the current parameter first.')
        project, sequence = w._project_from_ui(), w._preview_sequence()
        if not sequence or not w._preview_size or w.active_ref != SequenceRef.of(sequence):
            raise ValueError('Choose an online clip with a visible image.')
        return ToolSnapshot(project.settings_for(w.active_ref), w._preview_size, sequence.frame_count)

    def command(self, action):
        w = self.window
        if reason := self.unavailable(action):
            w._toast(reason)
            return
        name = action.removeprefix('settings-')
        if name == 'current':
            self.stop()
            return
        w.timeline_editor.cancel_resume()
        w.play_button.set_active(False)
        try:
            snapshot = self.capture()
            if name in ('before', 'solo', 'bypass') or name.startswith('preview-'):
                self._compare(name[-1].upper() if name.startswith('preview-') else name, snapshot)
                return
            self.stop()
            if name == 'coordinates':
                from .handle_values import HandleValues
                HandleValues(w, snapshot).present(w)
            elif name == 'toggle':
                switch = w.inspector.rows[w.inspector.active].switch
                switch.set_active(not switch.get_active())
            elif name == 'reset':
                w._reset_tool(w.inspector.active)
            elif name == 'copy':
                self.clipboard = (w.history.session_id, w.history.clip_id(w.active_ref), snapshot)
                w._toast('Tool settings copied. Choose a clip and select Paste to review changes.')
            elif name == 'paste':
                session, identifier, copied = self.clipboard
                excluded = next((clip.reference for clip in w.history.current.clips if clip.id == identifier), None)
                TransferDialog(w, copied, exclude=excluded if session == w.history.session_id else None).present(w)
            elif name == 'presets':
                PresetDialog(w, snapshot).present(w)
            elif name == 'modified':
                ChangesDialog(w, snapshot).present(w)
            elif name == 'scopes':
                from .scopes_ui import ScopesDialog
                ScopesDialog(w).present(w)
            elif name.startswith('store-'):
                letter = name[-1].upper()
                self.slots[self._slot(letter)] = snapshot
                w._toast(f'Stored {letter} for {w._edit_name(w._preview_sequence())}.')
            elif name.startswith('apply-'):
                TransferDialog(w, self.slots[self._slot(name[-1].upper())]).present(w)
        except (ValueError, OSError) as exc:
            w._toast(str(exc))

    def _origin(self):
        w = self.window
        return w.history.session_id, w.history.revision, w.active_ref, w.inspector.active, id(w._preview_sequence())

    def _compare(self, mode, snapshot):
        w = self.window
        if self.mode == mode:
            self.stop()
            return
        saved = self.slots.get(self._slot(mode))
        if saved and (saved.dimensions != snapshot.dimensions or saved.frame_count != snapshot.frame_count):
            raise ValueError('The source size or photo count changed. Store a new comparison on this clip.')
        tool = w.inspector.active
        settings = comparison_settings(snapshot.settings, mode, tool, saved, source_size=snapshot.dimensions)
        clock = TimingMap(settings, snapshot.frame_count)
        if w._preview_index >= clock.output_frames:
            raise ValueError(f'This comparison ends at output frame {clock.output_frames:,}. Move to an earlier frame.')
        self.size = output_size(settings, snapshot.dimensions)
        self.clock = clock
        self.generated = {i for i, *_ in settings.gap_repairs}
        self.settings = settings
        self.caption = _MODES[mode]
        if mode in ('before', 'solo'):
            self.caption += ' · ' + _TITLES[tool]
        if mode == 'solo' and tool != 'crop' and settings.crop_enabled:
            self.caption += ' · Crop kept'
        if (mode == 'before' and tool == 'crop' and snapshot.settings.pan_zoom_enabled
                and not settings.pan_zoom_enabled):
            self.caption += ' · Pan & Zoom off'
        if mode == 'bypass':
            self.caption += ' · Timing kept'
        if mode in ('bypass', 'solo') and snapshot.settings.gap_repairs:
            self.caption += ' · Original photos'
        w.compare_button.set_active(False)
        w._set_compare_hold(False)
        self.mode, self.origin = mode, self._origin()
        if tool == 'trim':
            # Trim normally fills the viewer with its contact sheet.
            w.trim_editor.set_visible(False)
            w.viewer.set_visible(True)
        self.button.set_label(_MODES[mode])
        self.button.set_tooltip_text(self.caption + '. Press Escape to return to the edit.')
        w.proof.invalidate()
        w._redraw_viewers()

    def stop(self):
        if not self.mode:
            return
        w = self.window
        self.mode = self.origin = None
        self.button.set_label('Settings')
        self.button.set_tooltip_text('Tool presets, copy settings and compare corrections')
        if not w._closed:
            if w.workspace.get_visible_child_name() == 'Timing' and w.trim_tool.get_active():
                w.viewer.set_visible(False)
                w.trim_editor.set_visible(True)
                w.proof.contact_sheet()
            else:
                w.proof.invalidate()
            w._redraw_viewers()

    def _area(self):
        w = self.window
        if w.workspace.get_visible_child_name() == 'Framing' and w.output_column.get_visible():
            return w.output_area
        return w.preview_area

    def snapshot(self, area, snapshot, width, height):
        """Only paint a processed comparison for its original clip, tool and project revision."""
        w = self.window
        if not self.mode or area is not self._area():
            return False
        if (w._closed or w._playing or w._rendering or w._comparing() or w._preview_index >= self.clock.output_frames
                or w.workspace.get_visible_child_name() not in _EDIT or self.origin != self._origin()):
            origin = self.origin
            GLib.idle_add(lambda: self.stop() if origin is self.origin else False)
            return False
        x, y, scale = geometry = w._viewer_geometry(area, width, height, *self.size)
        # A/B and Before Trim can map the same output tick to a different source photo.
        index = self.clock.source_index(w._preview_index)
        source = w._preview_sequence().frames[index]
        caption = self.caption
        if index in self.generated:
            caption += f' · Generated photo {index+1:,}'
        elif source != w._preview_path:
            caption += f' · Photo {index+1:,}'
        images = w.proof.request(area, self.settings, caption, geometry, width, height, comparison=True)
        if not images:
            # While refining, retain only the source image of the requested frame.
            if (index not in self.generated and source == w._shown_path == w._preview_path
                    and w._preview_size and (image := w._current_texture())):
                iw, ih = w._preview_size
                left, top, fit = fit_image(width, height, iw, ih)
                snapshot.append_texture(image, Graphene.Rect().init(left, top, iw * fit, ih * fit))
            return True
        snapshot.push_clip(Graphene.Rect().init(0, 0, width, height))
        for region, image in images:
            tx, ty, tw, th = region or (0, 0, *self.size)
            bounds = Graphene.Rect().init(x + tx * scale, y + ty * scale, tw * scale, th * scale)
            if region:
                append_tile(snapshot, image, bounds)
            else:
                snapshot.append_texture(image, bounds)
        snapshot.pop()
        return True


class _Dialog(Adw.Dialog):
    """Keep long metadata checks off GTK. Closing or changing a selection invalidates the result."""
    def __init__(self, owner, title):
        super().__init__(title=title, content_width=560, content_height=570)
        self.owner = owner
        self.history, self.revision = owner.history, owner.history.revision
        self.project = owner._project_from_ui()
        self.tool = owner.inspector.active
        self.sequences = tuple(owner.sequences)
        self.cancel = None
        self.connect('closed', self._cancel)
        self.connect('closed', release_dialog)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=16, margin_end=16,
                       margin_top=8, margin_bottom=16)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.append(Gtk.ScrolledWindow(child=self.content, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.status = _label()
        body.append(self.status)
        self.buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        body.append(self.buttons)
        view.set_content(body)

    def current(self):
        w = self.owner
        try:
            if (not (w._closed or w._scan_busy or w._saving or w._rendering or w._playing)
                    and not getattr(w, '_framing_transfer_busy', False) and not pending_output_issue(w)
                    and w.history._group is None
                    and self.history is w.history and self.revision == w.history.revision
                    and self.project == w._project_from_ui() and len(self.sequences) == len(w.sequences)
                    and all(a is b for a, b in zip(self.sequences, w.sequences))):
                return True
        except ValueError:
            pass
        self.status.set_label('The project changed. Close this window and review the current settings.')
        return False

    def _cancel(self, *_):
        if self.cancel:
            self.cancel.set()
            self.cancel = None

    def _run(self, task, done):
        self._cancel()
        stop = self.cancel = threading.Event()

        def finish(result, error):
            if stop is self.cancel and not self.owner._closed:
                self.cancel = None
                if error:
                    self.status.set_label(error)
                done(result, error)
            return False

        def worker():
            if stop.is_set():
                return
            try:
                result = task(stop.is_set)
            except Exception as exc:
                GLib.idle_add(finish, None, str(exc) or 'Could not load settings.')
            else:
                GLib.idle_add(finish, result, None)

        try:
            self.owner._submit_image_work(worker)
        except RuntimeError as exc:
            finish(None, str(exc))

    def _commit(self, project):
        if not self.current():
            return
        try:
            self.history.commit(project, expected_revision=self.revision)
        except ValueError as exc:
            self.status.set_label(str(exc))
            return
        self.owner._apply_project(project)
        self.owner._toast('Settings applied. Undo restores the previous edit.')
        self.close()


class TransferDialog(_Dialog):
    def __init__(self, owner, snapshot, *, exclude=None):
        super().__init__(owner, 'Review tool settings')
        self.snapshot, self.review = snapshot, None
        self.tools, self.targets, self.notes = {}, {}, {}
        self._selecting = False
        self.content.append(_label(f'Source · {snapshot.dimensions[0]} × {snapshot.dimensions[1]} pixels'
                                   f' · {snapshot.frame_count:,} photos', heading=True))
        self.content.append(_label('Only the selected Inspector tools change. Capture rate, gap repairs, temporal '
                                   'effects, delivery and clip inclusion stay unchanged.'))
        grid = Gtk.Grid(column_spacing=12, row_spacing=4, column_homogeneous=True)
        self.content.append(grid)
        for i, tool in enumerate(snapshot.tools):
            check = Gtk.CheckButton(label=_TITLES[tool], active=True)
            check.connect('toggled', self._invalidate)
            self.tools[tool] = check
            grid.attach(check, i % 2, i // 2, 1, 1)
        actions = Gtk.Box(spacing=8)
        actions.append(_button('All tools', lambda: self._select(self.tools, True)))
        actions.append(_button('Clear tools', lambda: self._select(self.tools, False)))
        self.content.append(actions)
        self.content.append(Gtk.Separator())
        self.content.append(_label('Apply to', heading=True))
        available = {SequenceRef.of(seq): seq for seq in self.sequences}
        for ref in self.project.display_order:
            if ref == exclude:
                continue
            sequence = available.get(ref)
            name = owner._edit_name(sequence) if sequence else ref.prefix + ' · Offline'
            check = Gtk.CheckButton(label=name, active=ref == owner.active_ref, tooltip_text=ref.directory)
            check.connect('toggled', self._invalidate)
            self.targets[ref] = check
            self.notes[ref] = _label()
            self.notes[ref].set_margin_start(28)
            self.content.append(check)
            self.content.append(self.notes[ref])
        actions = Gtk.Box(spacing=8)
        actions.append(_button('All clips', lambda: self._select(self.targets, True)))
        actions.append(_button('Clear clips', lambda: self._select(self.targets, False)))
        self.content.append(actions)
        self.check_button = _button('Check targets', self.check)
        self.apply_button = _button('Apply as one edit', self.apply, suggested=True)
        self.buttons.append(self.check_button)
        self.buttons.append(self.apply_button)
        self._invalidate()

    def _select(self, checks, active):
        self._selecting = True
        try:
            for check in checks.values():
                check.set_active(active)
        finally:
            self._selecting = False
            self._invalidate()

    def _invalidate(self, *_):
        if self._selecting:
            return
        self._cancel()
        self.review = None
        for label in self.notes.values():
            label.set_visible(False)
        self.apply_button.set_sensitive(False)
        self.check_button.set_sensitive(any(b.get_active() for b in self.tools.values())
                                        and any(b.get_active() for b in self.targets.values()))
        self.status.set_label('Check dimensions and dependencies before applying.' if self.targets
                              else 'There are no other clips. Duplicate this edit or add another sequence first.')

    def apply(self):
        if self.review and self.review.candidate is not None:
            self.check(apply=True)

    def check(self, *, apply=False):
        if not self.current():
            return
        tools = tuple(name for name, check in self.tools.items() if check.get_active())
        targets = tuple(ref for ref, check in self.targets.items() if check.get_active())
        if not tools or not targets:
            return
        self.check_button.set_sensitive(False)
        self.apply_button.set_sensitive(False)
        self.status.set_label('Checking source dimensions and correction dependencies…')

        def done(review, error):
            self.check_button.set_sensitive(True)
            if error or not self.current():
                self.review = None
                return
            if apply and self.review == review and review.candidate is not None:
                self._commit(review.candidate)
                return
            self.review = review
            for row in review.rows:
                label = self.notes[row.ref]
                text = row.error or ', '.join(_TITLES[tool] for tool in row.changed) or 'No changes'
                label.set_label(text + (' · ' + row.warning if row.warning else ''))
                label.set_visible(True)
            blocked = sum(bool(row.error) for row in review.rows)
            changed = sum(bool(row.changed) for row in review.rows)
            self.apply_button.set_sensitive(not blocked and changed > 0)
            self.status.set_label(f'{blocked} incompatible. Review the selected clips or leave out those tools.'
                                  if blocked else f'{changed} of {len(review.rows)} clips will change.')

        self._run(lambda stop: review_transfer(self.project, self.snapshot, targets, tools,
                                                self.sequences, cancelled=stop), done)


class PresetDialog(_Dialog):
    def __init__(self, owner, snapshot):
        super().__init__(owner, 'Tool presets')
        self.snapshot = snapshot
        self.content.append(_label('Save current settings', heading=True))
        self.name = Gtk.Entry(placeholder_text='Preset name')
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['Tool preset name'])
        self.content.append(self.name)
        self.all_tools = Gtk.CheckButton(label=f'Save all tools instead of only {_TITLES[self.tool]}')
        self.content.append(self.all_tools)
        self.content.append(_button('Save new preset', self._save, suggested=True))
        self.content.append(Gtk.Separator())
        self.content.append(_label('Saved presets', heading=True))
        self.listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.content.append(self.listing)
        self._refresh()

    def _refresh(self):
        def done(names, error):
            if error:
                return
            while child := self.listing.get_first_child():
                self.listing.remove(child)
            for name in names:
                row = Gtk.Box(spacing=8)
                row.append(_label(name, heading=True))
                for deleting, title in ((False, 'Review…'), (True, 'Delete…')):
                    button = _button(title, lambda n=name, d=deleting: self._load(n, d))
                    button.update_property([Gtk.AccessibleProperty.LABEL], [f'{title} {name}'])
                    row.append(button)
                self.listing.append(row)
            if not names:
                self.listing.append(_label('No tool presets yet.'))
        self._run(lambda _: list_tool_presets(), done)

    def _save(self):
        if not self.current() or self.cancel:
            return
        name = self.name.get_text().strip()
        snapshot = self.snapshot if self.all_tools.get_active() else replace(self.snapshot, tools=(self.tool,))
        def done(path, error):
            if not error:
                self.name.set_text('')
                self.status.set_label(f'Saved {name}.')
                self._refresh()
        self._run(lambda _: save_tool_preset(name, snapshot), done)

    def _load(self, name, deleting):
        if not self.current() or self.cancel:
            return
        def loaded(snapshot, error):
            if error or not self.current():
                return
            if not deleting:
                transfer = TransferDialog(self.owner, snapshot)
                transfer.connect('closed', lambda *_: self.close() if self.revision != self.history.revision else None)
                transfer.present(self)
                return
            confirm = Adw.AlertDialog(heading=f'Delete “{name}”?', body='Clips using these settings will keep them.')
            confirm.add_response('cancel', 'Cancel')
            confirm.add_response('delete', 'Delete preset')
            confirm.set_close_response('cancel')
            confirm.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
            def response(_dialog, choice):
                if choice == 'delete':
                    self._run(lambda _: remove_tool_preset(name, snapshot),
                              lambda _result, failure: None if failure else self._refresh())
            confirm.connect('response', response)
            confirm.present(self)
        self._run(lambda _: load_tool_preset(name), loaded)


def _changed_value(snapshot, field):
    """Keep the Inspector's one-based photo numbers and units in the reset review."""
    settings = snapshot.settings
    value = getattr(settings, field)
    if isinstance(value, bool):
        return 'On' if value else 'Off'
    if field == 'lens_profile':
        return value.lens
    if field in ('trim_start', 'trim_end', 'color_drift_reference', 'stabilize_reference'):
        return f'Photo {value+1:,}'
    if field in ('hold_seconds', 'hold_saved_seconds'):
        return f'{value:g} s'
    if field in ('straighten_angle', 'transform_rotation'):
        return f'{value:g}°'
    if field in ('retime_speed', 'stabilize_zoom_limit'):
        return f'{value:g}×'
    if field in ('color_drift_balance', 'color_drift_tint'):
        return f'{value:g} stops'
    if field.endswith(('_window', '_smoothing', '_frames')):
        return f'{value:,} frames'
    if field in ('color_drift_strength', 'deflicker_strength', 'denoise_strength', 'warp_influence', 'warp_diffusion'):
        return f'{value*100:g}%'
    if field in ('crop_x', 'crop_y', 'crop_width', 'crop_height'):
        return f'{value:,} px'
    if field == 'crop_ratio':
        return f'{value[0]}∶{value[1]}'
    if field == 'transform_position':
        w, h = ((settings.crop_width, settings.crop_height) if settings.crop_enabled else snapshot.dimensions)
        if not w or not h:
            return f'X {value[0]*100:g}%, Y {value[1]*100:g}% of canvas'
        return f'X {value[0]*w:g}, Y {value[1]*h:g} canvas px'
    if field == 'transform_zoom':
        return f'X {value[0]:g}×, Y {value[1]:g}×'
    if field in ('pan_zoom_start', 'pan_zoom_end', 'deflicker_region', 'stabilize_region'):
        return f'{value[2]} × {value[3]} px at {value[0]}, {value[1]}'
    if field in ('straighten_horizon', 'straighten_edge_a', 'straighten_edge_b'):
        return f'{value[0]:g}, {value[1]:g} → {value[2]:g}, {value[3]:g} px'
    if field == 'stabilize_model':
        return {'translation': 'Translation', 'similarity': 'Rotation & scale', 'perspective': 'Flat canvas'}[value]
    if isinstance(value, tuple):
        if len(value) > 4:
            return f'{len(value):,} entries'
        if field == 'trim_splits':
            return ', '.join(f'before photo {index+1:,}' for index in value)
        if field == 'trim_cuts':
            return ', '.join(f'photos {start+1:,}–{end:,}' for start, end in value)
        if field == 'retime_nodes':
            timing = TimingMap(settings, snapshot.frame_count)
            return ', '.join(f'photo {timing.kept_source(round(n.position*(timing.trimmed_count-1)))+1:,}'
                             f' at {n.speed:g}×' for n in value)
        if field == 'stabilize_nodes':
            return ', '.join(f'photo {i+1:,} · {"XY"[axis]} {d:g} px' for i, axis, d in value)
        if field.endswith('_nodes'):
            return ', '.join(f'photo {i+1:,} · {d:g} stops' for i, d in value)
        if field == 'transform_pieces':
            return ', '.join(f'piece {p[0]+1}' for p in value)
        if field == 'spots':
            return ', '.join(f'{x:g}, {y:g} · radius {r:g} px' for x, y, r in value)
        return f'{len(value):,} entries'
    return str(value).replace('_', ' ')


class ChangesDialog(_Dialog):
    def __init__(self, owner, snapshot):
        super().__init__(owner, 'Changed parameters')
        self.content.append(_label(_TITLES[self.tool], heading=True))
        self.dimensions = snapshot.dimensions
        changes = modified_values(snapshot.settings, self.tool)
        if not changes:
            self.content.append(_label('All parameters use their defaults.'))
        for field in changes:
            name = field.removeprefix(self.tool + '_').replace('_', ' ').capitalize()
            text = _changed_value(snapshot, field)
            row = Gtk.Box(spacing=8)
            row.append(_label(f'{name} · {text}', heading=True))
            reset = _button('Reset', lambda key=field: self._reset(key))
            reset.update_property([Gtk.AccessibleProperty.LABEL], [f'Reset {name}'])
            row.append(reset)
            self.content.append(row)
        self.buttons.append(_button('Reset this tool', self._reset_tool))

    def _reset(self, name):
        if not self.current():
            return
        try:
            updated = reset_parameter(self.project, self.owner._preview_sequence(), self.dimensions, self.tool, name)
        except ValueError as exc:
            self.status.set_label(str(exc))
            return
        self._commit(updated)

    def _reset_tool(self):
        if self.current():
            self.owner._reset_tool(self.tool)
            self.close()
