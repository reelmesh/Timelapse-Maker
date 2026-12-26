"""Framing clipboard and one atomic paste through the shared transfer operation."""
import threading

from gi.repository import Adw, GLib, Gtk

from .framing_transfer import transfer_framing
from .project import SequenceRef
from .variants_ui import pending_output_issue


def copy_framing(owner):
    if getattr(owner, '_framing_transfer_busy', False) or owner._rendering:
        return
    if issue := pending_output_issue(owner):
        owner._toast(issue)
        return
    if not owner._finish_crop_entry():
        return
    try:
        project = owner._project_from_ui()
        if owner.active_ref not in project.selected_sequences:
            raise ValueError('Choose a checked sequence to copy framing settings.')
        owner._framing_clipboard = (owner.history.session_id, owner.history.clip_id(owner.active_ref),
                                    project.settings_for(owner.active_ref))
        owner._toast('Framing settings copied. Choose a sequence, then Paste framing.')
    except ValueError as error:
        owner._toast(str(error))


def paste_framing(owner):
    if getattr(owner, '_framing_transfer_busy', False) or owner._rendering:
        return
    existing = getattr(owner, '_framing_paste_dialog', None)
    if existing is not None:
        existing.present(owner)
        return
    clipboard = getattr(owner, '_framing_clipboard', None)
    if clipboard is None:
        owner._toast('Copy framing settings from a sequence first.')
        return
    if issue := pending_output_issue(owner):
        owner._toast(issue)
        return
    if not owner._finish_crop_entry():
        return
    try:
        project = owner._project_from_ui()
    except ValueError as error:
        owner._toast(str(error))
        return
    session, source_id, settings = clipboard
    history = owner.history
    available = {SequenceRef.of(sequence): sequence for sequence in owner.sequences}
    source = next((clip.reference for clip in project.clips if clip.id == source_id), None)
    if session != history.session_id or source not in available:
        owner._toast('The copied sequence is unavailable. Locate it or copy framing again.')
        return
    targets = [ref for ref in project.selected_sequences if ref != source]
    if source not in project.selected_sequences or not targets:
        owner._toast('Keep the copied sequence checked and select another sequence for pasting.')
        return
    owner.timeline_editor.cancel_resume()
    owner.play_button.set_active(False)
    revision = history.revision
    sequences = tuple(owner.sequences)
    dialog = Adw.AlertDialog(heading='Paste framing settings',
        body='Choose tools and target sequences. Timing stays unchanged. '
             'Checking source metadata may take a moment for Lens Correction.')
    owner._framing_paste_dialog = dialog
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.append(Gtk.Label(label='Tools', xalign=0, css_classes=['heading']))
    tool_checks = {}
    for key, label in (('crop', 'Crop'), ('pan_zoom', 'Pan & Zoom'),
                       ('straighten', 'Straighten'), ('transform', 'Transform'), ('warp', 'Warp'), ('lens', 'Lens Correction')):
        check = Gtk.CheckButton(label=label, active=True)
        tool_checks[key] = check
        content.append(check)
    content.append(Gtk.Separator())
    content.append(Gtk.Label(label='Paste to', xalign=0, css_classes=['heading']))
    target_checks = {}
    for ref in targets:
        sequence = available.get(ref)
        name = owner._edit_name(sequence) if sequence else f'{ref.prefix}{ref.first_number:0{ref.digits}d} · Offline'
        check = Gtk.CheckButton(label=name, active=sequence is not None and ref == owner.active_ref,
                                sensitive=sequence is not None, tooltip_text=ref.directory)
        if sequence:
            target_checks[ref] = check
        content.append(check)
    all_targets = Gtk.Button(label='Select all target sequences')
    all_targets.connect('clicked', lambda *_: [check.set_active(True) for check in target_checks.values()])
    content.append(all_targets)
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
        min_content_height=180, max_content_height=360, propagate_natural_height=True)
    scroll.set_child(content)
    dialog.set_extra_child(scroll)
    dialog.add_response('cancel', 'Cancel')
    dialog.add_response('paste', 'Paste framing')
    dialog.set_response_appearance('paste', Adw.ResponseAppearance.SUGGESTED)
    dialog.set_default_response('cancel')
    dialog.set_close_response('cancel')

    def selection_changed(*_):
        dialog.set_response_enabled('paste', any(c.get_active() for c in tool_checks.values())
                                    and any(c.get_active() for c in target_checks.values()))

    for check in (*tool_checks.values(), *target_checks.values()):
        check.connect('toggled', selection_changed)
    selection_changed()

    def current():
        return (owner._image_executor is not None and owner.history is history
                and history.session_id == session and history._group is None
                and not (owner._rendering or owner._scan_busy or owner._saving or pending_output_issue(owner))
                and len(sequences) == len(owner.sequences) and all(a is b for a, b in zip(sequences, owner.sequences))
                and owner._finish_crop_entry() and history.revision == revision and owner._project_from_ui() == project)

    def finished(result, error):
        owner._framing_transfer_busy = False
        if owner._image_executor is None:
            return False
        for name in ('copy_framing_button', 'paste_framing_button'):
            button = getattr(owner, name, None)
            if button is not None:
                button.set_sensitive(not owner._rendering)
        try:
            if error:
                raise ValueError(error)
            if not current():
                raise ValueError('The project changed while checking framing. Paste again to use the current project.')
            history.commit(result, expected_revision=revision)
            owner._apply_project(result)
            owner._toast('Framing settings pasted. Undo restores the previous settings.')
        except ValueError as failure:
            owner._toast(str(failure))
        return False

    def response(_dialog, name):
        owner._framing_paste_dialog = None
        if name != 'paste' or getattr(owner, '_framing_transfer_busy', False):
            return
        try:
            if not current():
                raise ValueError('The project changed. Open Paste framing again.')
            chosen_tools = tuple(key for key, check in tool_checks.items() if check.get_active())
            chosen_targets = tuple(ref for ref, check in target_checks.items() if check.get_active())
        except ValueError as error:
            owner._toast(str(error))
            return
        owner._framing_transfer_busy = True
        for name in ('copy_framing_button', 'paste_framing_button'):
            button = getattr(owner, name, None)
            if button is not None:
                button.set_sensitive(False)
        owner._toast('Checking source metadata before pasting framing…')

        def worker():
            try:
                result = transfer_framing(project, source, chosen_targets, chosen_tools,
                                          sequences, source_settings=settings)
                error = None
            except Exception as failure:
                result, error = None, str(failure)
            GLib.idle_add(finished, result, error)

        try:
            threading.Thread(target=worker, daemon=True).start()
        except RuntimeError as error:
            finished(None, str(error))

    dialog.connect('response', response)
    dialog.present(owner)
