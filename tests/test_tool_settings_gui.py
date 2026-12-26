"""GTK tool comparisons, reviewed transfer lifecycle and preset persistence."""
from dataclasses import replace
import threading

import pytest

from timelapse_maker.app import Gdk
from timelapse_maker import tool_settings
from timelapse_maker.tool_settings_ui import ChangesDialog, PresetDialog, TransferDialog
from test_proof_gui import editor, ready
from test_m3_viewer import until
from test_relink_ui import settle
from test_workspace import wait_preview


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_held_comparisons_and_both_slots_leave_export_unchanged(editor, monkeypatch):
    w, controls = editor, editor.tool_settings
    w.proof.select('Interactive')
    monkeypatch.setattr(w, 'get_focus', lambda: w.output_area)
    controls._populate(controls.popover)
    assert controls.unavailable('settings-preview-a')
    assert w._shortcuts.activate('settings-store-a')
    w._set_crop((100, 100, 800, 600))
    w._commit_project_from_ui()
    wait_preview(w)
    assert w._shortcuts.activate('settings-store-b')
    project, revision = w.history.current, w.history.revision
    assert w._shortcuts.activate('settings-preview-a')
    ready(w)
    assert controls.mode == 'A' and controls.settings.crop_width == 1200
    assert w.proof.key[5] == 'Settings A' and w.proof.key[4] == controls.settings
    assert w._shortcuts.activate('settings-preview-b')
    assert controls.mode == 'B' and controls.settings.crop_width == 800
    assert w._window_key(None, Gdk.KEY_Escape, 0, 0) and controls.mode is None
    ctrl = Gdk.ModifierType.CONTROL_MASK
    assert w._window_key(None, Gdk.KEY_backslash, 55, ctrl) and controls.mode == 'solo'
    assert w._window_key(None, Gdk.KEY_backslash, 55, ctrl) and controls.mode == 'solo'
    w._window_key_released(None, Gdk.KEY_backslash, 55, 0)
    assert controls.mode is None
    assert w._window_key(None, Gdk.KEY_backslash, 55, ctrl | Gdk.ModifierType.ALT_MASK)
    assert controls.mode == 'bypass' and not controls.settings.crop_enabled
    monkeypatch.setattr(w, 'is_active', lambda: False)
    w.notify('is-active')
    assert not controls.mode and w._shortcuts._held_settings is None
    assert w.history.current == project and w.history.revision == revision
    assert w._settings().crop_width == 800


def test_trim_comparison_temporarily_replaces_the_contact_sheet(editor):
    w = editor
    assert w._select_edit_tool('trim')
    wait_preview(w)
    assert w.trim_editor.get_visible() and not w.viewer.get_visible()
    before = w.history.current
    w.tool_settings.command('settings-before')
    assert w.viewer.get_visible() and not w.trim_editor.get_visible()
    ready(w)
    assert w.proof.key[0] is w.preview_area and w.proof.key[5] == 'Before · Trim'
    w.tool_settings.command('settings-current')
    assert not w.viewer.get_visible() and w.trim_editor.get_visible() and w.history.current == before
    until(lambda: w.proof.status == 'Trim · Contact sheet')
    assert not w.proof.images and w.proof.key is None


def test_timing_tool_change_retires_comparisons_before_hiding_or_reusing_the_viewer(editor):
    w, controls = editor, editor.tool_settings
    assert w._select_edit_tool('retime')
    ready(w)
    controls.command('settings-store-a')
    revision, tick = w.history.revision, w._preview_index
    for tool in ('trim', 'ramp', 'color_drift', 'retime', 'warp'):
        controls.command('settings-preview-a')
        assert controls.mode == 'A'
        ready(w)
        assert w.proof.key[5] == 'Settings A'
        assert w._select_edit_tool(tool)
        # A hidden widget never gets a snapshot, so the controls must update synchronously.
        assert controls.mode is None and controls.button.get_label() == 'Settings'
        assert w.inspector.active == w.tool_rail.active == tool
        assert not w.proof.images and w.proof.key is None
        if tool == 'trim':
            assert w.trim_editor.get_visible() and not w.viewer.get_visible()
            until(lambda: w.proof.status == 'Trim · Contact sheet')
        else:
            ready(w)
            assert w.viewer.get_visible()
            assert w.proof.key[0] is (w.output_area if tool == 'warp' else w.preview_area)
        assert w.history.revision == revision and w._preview_index == tick


@pytest.mark.parametrize('tool', ('trim', 'retime', 'crop'))
def test_before_shortcut_has_a_visible_target_in_single_image_and_contact_sheet(editor, tool):
    w = editor
    assert w._select_edit_tool(tool)
    if tool == 'crop':
        w.view_modes['source'].set_active(True)
    settle()
    wait_preview(w)
    project = w.history.current
    assert w._shortcuts.pressed(None, Gdk.KEY_backslash, 51, 0, ('window', None))
    assert w.tool_settings.mode == 'before' and w.tool_settings._area() is w.preview_area
    assert not w._compare_hold and w.viewer.get_visible()
    w._window_key_released(None, Gdk.KEY_backslash, 51, 0)
    assert not w.tool_settings.mode and w.history.current == project
    if tool == 'trim':
        assert w.trim_editor.get_visible() and not w.viewer.get_visible()


def test_actual_size_ignores_a_hidden_source(editor):
    w = editor
    assert w._select_edit_tool('transform')
    w.view_modes['result'].set_active(True)
    settle()
    wait_preview(w)
    assert not w.preview_area.get_mapped() and w.output_area.get_mapped()
    assert w._shortcuts.activate('actual', ('window', None))
    assert w._viewports[w.output_area].scale == 1
    assert w.preview_area not in w._viewports or w._viewports[w.preview_area].scale == 0


def test_comparison_refinement_never_shows_a_different_photo_or_repaired_original(editor, monkeypatch):
    from types import SimpleNamespace
    w, controls = editor, editor.tool_settings
    assert w.timeline_editor.seek(1)
    selected = w._preview_sequence().frames[1]
    assert w._preview_index == 1 and w._preview_path == selected
    # A proxy can be building or reading while the still worker is already idle.
    until(lambda: w._shown_path == selected and w._scrub_waiting is None)
    wait_preview(w)
    assert w._shown_path == w._preview_path == selected
    captured = controls.capture()
    drawn, captions = [], []
    def pending(_area, _settings, caption, *args, **kwargs):
        captions.append(caption)
        return ()
    monkeypatch.setattr(w.proof, 'request', pending)
    surface = SimpleNamespace(append_texture=lambda *args: drawn.append(args))
    for fields, caption, visible in (({}, 'Settings A', True),
                                     ({'trim_start': 1}, 'Settings A · Photo 3', False),
                                     ({'gap_repairs': ((1, 'blend', 0, 2),)}, 'Settings A · Generated photo 2', False)):
        controls.slots[controls._slot('A')] = replace(captured, settings=replace(captured.settings, **fields))
        controls.command('settings-preview-a')
        drawn.clear()
        assert controls.snapshot(controls._area(), surface, 500, 300)
        assert bool(drawn) == visible and captions[-1] == caption
        if visible:
            with monkeypatch.context() as pending_read:
                pending_read.setattr(w, '_shown_path', w._preview_sequence().frames[0])
                drawn.clear()
                assert controls.snapshot(controls._area(), surface, 500, 300)
                assert not drawn  # Never reuse the previous photograph while seeking.
        controls.stop()


def test_duplicate_uses_its_own_comparison_slots_and_processed_image(editor):
    w, controls = editor, editor.tool_settings
    original = w.active_ref
    controls.command('settings-store-a')
    w._duplicate_edit()
    wait_preview(w)
    assert w.active_ref.instance_id and w.active_ref.source_ref == original
    assert controls.unavailable('settings-preview-a')
    w._set_crop((100, 100, 800, 600))
    w._commit_project_from_ui()
    controls.command('settings-store-a')
    controls.command('settings-preview-a')
    ready(w)
    assert w.proof.key[5] == 'Settings A' and w.proof.key[4].crop_width == 800
    assert w.history.current.settings_for(original).crop_width == 1200
    controls.stop()


def test_clipboard_and_comparison_slots_do_not_follow_a_reused_filename(editor, monkeypatch):
    from uuid import uuid4
    from timelapse_maker.framing_transfer_ui import copy_framing, paste_framing

    w, controls = editor, editor.tool_settings
    notices = []
    monkeypatch.setattr(w, '_toast', notices.append)
    controls.command('settings-store-a')
    copy_framing(w)
    original = w.history.current
    clips = tuple(replace(clip, id=str(uuid4())) if clip.reference == w.active_ref else clip
                  for clip in original.clips)
    w.history.commit(replace(original, clips=clips))
    assert controls.unavailable('settings-preview-a')
    paste_framing(w)
    assert 'unavailable' in notices[-1] and not getattr(w, '_framing_paste_dialog', None)


def test_framing_paste_cannot_commit_against_a_rescanned_catalog(editor, monkeypatch):
    from timelapse_maker.framing_transfer_ui import copy_framing, paste_framing

    w, notices = editor, []
    copy_framing(w)
    w._duplicate_edit()
    wait_preview(w)
    paste_framing(w)
    settle()
    revision = w.history.revision
    monkeypatch.setattr(w, '_toast', notices.append)
    monkeypatch.setattr(w, 'sequences', [replace(sequence) for sequence in w.sequences])
    w._framing_paste_dialog.emit('response', 'paste')
    assert w.history.revision == revision and 'project changed' in notices[-1]
    assert not getattr(w, '_framing_transfer_busy', None)


def test_transfer_review_runs_off_gtk_and_rechecks_before_single_undo(editor, monkeypatch):
    w = editor
    before, revision = w.history.current, w.history.revision
    snapshot = w.tool_settings.capture()
    snapshot = replace(snapshot, settings=replace(snapshot.settings, crop_x=50))
    probes, original = [], tool_settings.inspect_file
    def inspect(*args, **kwargs):
        probes.append(threading.current_thread())
        return original(*args, **kwargs)
    monkeypatch.setattr(tool_settings, 'inspect_file', inspect)
    dialog = TransferDialog(w, snapshot)
    dialog.present(w)
    dialog._select(dialog.tools, False)
    assert not dialog.check_button.get_sensitive()
    dialog.tools['crop'].set_active(True)
    dialog.check()
    until(lambda: dialog.review is not None)
    assert dialog.apply_button.get_sensitive()
    dialog.targets[w.active_ref].set_active(False)
    assert dialog.review is None and not dialog.apply_button.get_sensitive()
    dialog.targets[w.active_ref].set_active(True)
    dialog.check()
    until(lambda: dialog.review is not None)
    dialog.apply()
    until(lambda: w.history.revision > revision)
    assert w.history.revision == revision + 1 and w._settings().crop_x == 50
    assert len(probes) == 3 and all(worker is not threading.main_thread() for worker in probes)
    assert w.history.undo() == before


def test_stale_transfer_and_individual_reset_cannot_overwrite_a_new_edit(editor):
    w = editor
    snapshot = w.tool_settings.capture()
    dialog = TransferDialog(w, replace(snapshot, settings=replace(snapshot.settings, crop_y=100)))
    dialog.present(w)
    dialog.check()
    until(lambda: dialog.review is not None)
    current = replace(w.history.current, notes='another edit')
    w.history.commit(current)
    dialog.apply()
    assert 'project changed' in dialog.status.get_label()
    assert w.history.current == current
    dialog.force_close()
    settle()
    changes = ChangesDialog(w, w.tool_settings.capture())
    changes.present(w)
    changes._reset('crop_x')
    assert w._settings().crop_x == 0 and w._settings().crop_y == 200
    assert w.history.current.notes == 'another edit'


def test_preset_dialog_saves_only_active_tool_by_default(editor, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    w = editor
    initial = w.history.current
    presets = PresetDialog(w, w.tool_settings.capture())
    presets.present(w)
    until(lambda: presets.cancel is None)
    presets.name.set_text('Skyline')
    presets._save()
    until(lambda: presets.cancel is None)
    saved = tool_settings.load_tool_preset('Skyline')
    assert saved.tools == ('crop',) and saved.settings.crop_width == 1200
    assert w.history.current == initial
    presets.force_close()


def test_changed_parameter_review_matches_display_units_and_photo_numbers(editor):
    from timelapse_maker.tool_settings_ui import _changed_value
    snapshot = editor.tool_settings.capture()
    snapshot = replace(snapshot, settings=replace(snapshot.settings, trim_start=1, trim_cuts=((2, 4),),
                                               transform_position=(.1, -.2), ramp_nodes=((4, .25),),
                                               color_drift_reference=1, deflicker_strength=.85))
    assert _changed_value(snapshot, 'trim_start') == 'Photo 2'
    assert _changed_value(snapshot, 'trim_cuts') == 'photos 3–4'
    assert _changed_value(snapshot, 'color_drift_reference') == 'Photo 2'
    assert _changed_value(snapshot, 'transform_position') == 'X 120, Y -140 canvas px'
    assert _changed_value(snapshot, 'ramp_nodes') == 'photo 5 · 0.25 stops'
    assert _changed_value(snapshot, 'deflicker_strength') == '85%'
