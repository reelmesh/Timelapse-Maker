"""Portable command bindings and keyboard priority in the real editor window."""
import json

import pytest

from timelapse_maker.shortcut_bindings import Bindings, COMMANDS, MAX_BYTES, path
from gi.repository import Gdk, Gtk


def test_defaults_preserve_context_precedence_and_physical_shift():
    keys = Bindings()
    control = Gdk.ModifierType.CONTROL_MASK
    shift = Gdk.ModifierType.SHIFT_MASK
    assert keys.lookup(Gdk.KEY_N, 0, ('graph', 'edit', 'window')) == 'graph-add'
    assert keys.lookup(Gdk.KEY_n, 0, ('timeline', 'edit', 'window')) == 'snap'
    assert keys.lookup(Gdk.KEY_Delete, 0, ('graph', 'edit')) == 'graph-delete'
    assert keys.lookup(Gdk.KEY_Delete, shift, ('timeline', 'edit')) == 'delete-here'
    assert keys.lookup(Gdk.KEY_space, 0, ('timeline', 'window')) == 'toggle-inclusion'
    assert keys.lookup(Gdk.KEY_space, 0, ('window',)) == 'play'
    assert keys.lookup(Gdk.KEY_plus, shift, ('window',)) == 'zoom-in'
    assert keys.lookup(Gdk.KEY_plus, shift, ('graph', 'edit', 'window')) == 'curve-zoom-in'
    assert keys.lookup(Gdk.KEY_minus, 0, ('graph', 'edit', 'window')) == 'curve-zoom-out'
    assert keys.lookup(Gdk.KEY_f, 0, ('graph', 'edit', 'window')) == 'curve-fit'
    assert keys.lookup(Gdk.KEY_f, 0, ('viewer', 'edit', 'window')) == 'fit'
    assert keys.lookup(Gdk.KEY_L, shift, ('edit', 'window')) == 'loop-around'
    assert keys.lookup(Gdk.KEY_L, control | shift, ('edit', 'window')) == 'loop-markers'
    assert keys.lookup(Gdk.KEY_l, Gdk.ModifierType.ALT_MASK, ('edit', 'window')) == 'loop-clear'
    assert keys.lookup(Gdk.KEY_L, shift, ('window',)) is None
    for key in (Gdk.KEY_backslash, Gdk.KEY_b):
        alt = Gdk.ModifierType.ALT_MASK
        assert keys.lookup(key, alt, ('viewer', 'edit', 'window')) == 'settings-before'
        assert keys.lookup(key, alt | control, ('edit',)) == 'settings-bypass'
        assert keys.lookup(key, alt, ('window',)) is None
    assert COMMANDS['review-frames'].scope == COMMANDS['pacing'].scope == 'edit'
    assert keys.lookup(Gdk.KEY_question, control | shift, ('window',)) == 'shortcuts'
    assert keys.lookup(Gdk.KEY_Z, control | shift, ('window',)) == 'redo'
    assert keys.lookup(Gdk.KEY_C, Gdk.ModifierType.LOCK_MASK, ('edit',)) == 'tool-crop'
    assert keys.lookup(Gdk.KEY_F, shift, ('edit', 'window')) == 'layout-focus'
    assert keys.lookup(Gdk.KEY_F11, 0, ('window',)) == 'layout-fullscreen'
    assert keys.lookup(Gdk.KEY_d, control, ('window',)) == 'duplicate-edit'
    assert keys.lookup(Gdk.KEY_H, control | shift, ('window',)) == 'versions'
    assert keys.lookup(Gdk.KEY_1, control, ('window',)) == 'focus-source'
    assert keys.lookup(Gdk.KEY_2, control, ('window',)) == 'focus-result'
    assert keys.lookup(Gdk.KEY_4, control, ('window',)) == 'focus-timeline'


def test_rebind_conflict_round_trip_and_load_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    initial = Bindings()
    with pytest.raises(ValueError, match='assigned to both'):
        initial.rebind('tool-crop', ('<Control>z',))
    with pytest.raises(ValueError, match='assigned to both'):
        initial.rebind('snap', ('x',))
    with pytest.raises(ValueError):
        initial.rebind('snap', ('Escape',))
    with pytest.raises(ValueError):
        initial.rebind('snap', ('not-a-key',))
    changed = initial.rebind('tool-crop', ('F12',)).rebind('graph-add', ('<Primary>F7',)).rebind('redo', ())
    changed.save()
    assert path().is_relative_to(tmp_path)
    assert Bindings.load().keys == changed.keys and initial.keys['tool-crop'] != changed.keys['tool-crop']
    exported = tmp_path / 'Workstation.json'
    changed.save(exported)
    assert Bindings.load(exported).keys == changed.keys
    candidate = json.loads(exported.read_text())
    candidate['bindings']['unknown-action'] = ['p']
    exported.write_text(json.dumps(candidate))
    with pytest.raises(ValueError, match='Unknown command'):
        Bindings.load(exported)
    exported.write_bytes(b' ' * (MAX_BYTES + 1))
    with pytest.raises(ValueError, match='64 KiB'):
        Bindings.load(exported)
    assert Bindings.load().keys == changed.keys
    original = tmp_path / 'A001.jpg'
    original.write_bytes(b'photo data')
    with pytest.raises(ValueError, match='json'):
        changed.save(original)
    assert original.read_bytes() == b'photo data'


@pytest.fixture
def editor(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None:
        pytest.skip('requires guarded GTK runtime')
    from test_relink_ui import window_for_test, settle
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    try:
        yield window
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def test_entry_graph_timeline_and_node_free_deflicker_route_independently(editor, monkeypatch):
    w = editor
    monkeypatch.setattr(w.workspace, 'get_visible_child_name', lambda: 'Timing')
    graph = w.ramp_editor
    calls = []
    monkeypatch.setattr(graph, '_editable', lambda: True)
    monkeypatch.setattr(graph, 'add_at_playhead', lambda: calls.append('node'))
    monkeypatch.setattr(graph, 'delete_selected', lambda: calls.append('remove node'))
    monkeypatch.setattr(w.timeline_editor, 'delete_selected', lambda **_: calls.append('cut'))
    monkeypatch.setattr(w, '_toast', lambda *args: None)
    focus = [w.basename_entry.get_first_child()]
    monkeypatch.setattr(w, 'get_focus', lambda: focus[0])
    snap = w.timeline_editor.snap_button
    initial = snap.get_active()

    def press(key):
        return w._window_key(None, key, 0, 0)

    assert not press(Gdk.KEY_n) and not press(Gdk.KEY_Delete) and not press(Gdk.KEY_c)
    assert not press(Gdk.KEY_space) and not press(Gdk.KEY_Return)
    assert not w._window_key(None, Gdk.KEY_2, 0, Gdk.ModifierType.CONTROL_MASK)
    assert not calls and snap.get_active() == initial
    focus[0] = graph.graph
    graph.selected = 0
    assert press(Gdk.KEY_n) and press(Gdk.KEY_Delete)
    assert calls == ['node', 'remove node'] and snap.get_active() == initial
    focus[0] = w.deflicker_editor.graph
    assert press(Gdk.KEY_n) and press(Gdk.KEY_Delete)
    assert calls == ['node', 'remove node'] and snap.get_active() == initial
    focus[0] = w.timeline_editor.area
    assert press(Gdk.KEY_n) and press(Gdk.KEY_Delete)
    assert calls == ['node', 'remove node', 'cut'] and snap.get_active() != initial

    w._shortcuts.change(w._shortcuts.bindings.rebind('graph-add', ('F8',)))
    assert 'F8' in graph.add_button.get_tooltip_text()
    assert 'F8' in w.retime_editor.add.get_tooltip_text()
    assert 'F8' in w.stabilize_graph.add_button.get_tooltip_text()
    focus[0] = graph.graph
    assert press(Gdk.KEY_n) and calls[-1] == 'cut' and snap.get_active() != initial
    assert press(Gdk.KEY_F8) and calls[-1] == 'node'


def test_numeric_focus_undo_and_held_comparison_follow_the_configured_keys(editor, monkeypatch):
    from dataclasses import replace
    w = editor
    initial = w.history.current
    w.history.begin_group()
    for index in range(100):
        w.history.commit(replace(initial, output_folder=f'frame-{index}'))
    w.history.end_group()
    w._refresh_document_state()
    monkeypatch.setattr(w, 'get_focus', lambda: w.input_fps.get_first_child())
    w._shortcuts.change(w._shortcuts.bindings.rebind('undo', ('<Primary>F9',)))
    ctrl = Gdk.ModifierType.CONTROL_MASK
    assert not w._window_key(None, Gdk.KEY_z, 0, ctrl)
    assert w._window_key(None, Gdk.KEY_F9, 0, ctrl)
    assert w.history.current == initial and not w.history.can_undo
    monkeypatch.setattr(w, 'get_focus', lambda: None)
    w._shortcuts.change(w._shortcuts.bindings.rebind('compare', ('F8',)))
    assert not w._window_key(None, Gdk.KEY_backslash, 0, 0)
    assert w._window_key(None, Gdk.KEY_F8, 77, 0) and w._compare_hold
    w._window_key_released(None, Gdk.KEY_a, 45, 0)
    assert w._compare_hold
    w._window_key_released(None, Gdk.KEY_F8, 77, 0)
    assert not w._compare_hold


def test_search_rebinding_conflict_cancel_defaults_and_palette_share_actions(editor, monkeypatch):
    from timelapse_maker.shortcuts_ui import build_shortcuts_window, build_command_palette
    from test_relink_ui import settle
    w = editor
    assert all(w.lookup_action(name) is not None for name in COMMANDS)
    dialog = build_shortcuts_window(w)
    dialog.present(w)
    settle()
    dialog.search.set_text('fit to view')
    assert [name for name, row in dialog.rows.items() if row.get_visible()] == ['fit']
    row = dialog.rows['fit']
    dialog._activate(dialog.listing, row)
    dialog._key(None, Gdk.KEY_m, 0, 0)
    assert 'assigned to both' in dialog.status.get_label()
    assert not path().exists()
    dialog._key(None, Gdk.KEY_Escape, 0, 0)
    assert not dialog.recording
    dialog._activate(dialog.listing, row)
    dialog._key(None, Gdk.KEY_F12, 0, 0)
    assert Bindings.load().keys['fit'] == ('F12',)
    dialog._restore()
    assert Bindings.load().keys == w._shortcuts.defaults.keys
    dialog.force_close()
    settle()

    monkeypatch.setattr(w.workspace, 'get_visible_child_name', lambda: 'Framing')
    called = []
    monkeypatch.setattr(w, '_rail_tool', called.append)
    palette = build_command_palette(w, ('window', None))
    palette.present(w)
    settle()
    for words, name in (('perspective', 'tool-straighten'), ('white balance', 'tool-color-drift'),
                        ('holds', 'tool-trim'), ('dust', 'tool-spots'), ('mesh', 'tool-warp')):
        palette.search.set_text(words)
        assert palette.listing.get_selected_row() is palette.rows[name]
    palette.search.set_text('tool crop')
    assert palette.listing.get_selected_row() is palette.rows['tool-crop']
    palette.search.emit('activate')
    settle()
    assert called == ['crop']
    assert w._window_key(None, Gdk.KEY_c, 0, 0) and called == ['crop', 'crop']


def test_menu_follows_the_same_binding_and_unassignment(editor):
    controller = editor._shortcuts
    menu = controller._menu
    row, = [index for index in range(menu.get_n_items())
            if menu.get_item_attribute_value(index, 'action', None).get_string() == 'win.commands']
    assert menu.get_item_attribute_value(row, 'accel', None).get_string() == controller.bindings.keys['commands'][0]
    controller.change(controller.bindings.rebind('commands', ('F12',)))
    assert menu.get_item_attribute_value(row, 'accel', None).get_string() == 'F12'
    controller.change(controller.bindings.rebind('commands', ()))
    assert menu.get_item_attribute_value(row, 'accel', None) is None


def test_hints_share_current_state_and_bindings_across_rail_inspector_and_timeline(editor):
    w, controller = editor, editor._shortcuts
    controller.change(controller.bindings.rebind('tool-crop', ('F12',)).rebind('marker', ('F7',)))
    row, button = w.inspector.rows['crop'], w.tool_rail.buttons['crop']
    row.summary.set_label('1920 × 1080')
    assert '1920 × 1080' in row.header.get_tooltip_text() == button.get_tooltip_text()
    assert 'F12' in button.get_tooltip_text()
    marker = w.timeline_editor.marker_button
    assert 'F7' in marker.get_tooltip_text()
    marker.add_css_class('on-marker')
    controller.marker_hint(w.timeline_editor)
    assert 'F7' in marker.get_tooltip_text() and 'Remove marker' in marker.get_tooltip_text()
    controller.change(controller.bindings.rebind('page-edit', ('F6',)).rebind('play', ('F5',))
                      .rebind('previous-section', ('F4',)).rebind('next-section', ()))
    assert 'F6' in w._page_buttons['Edit'].get_tooltip_text()
    assert 'F5' in w.play_button.get_tooltip_text()
    assert 'F4' in w.section_buttons[0].get_tooltip_text()
    assert '(' not in w.section_buttons[1].get_tooltip_text()


def test_tool_hints_distinguish_bypassed_modifications_and_viewer_hints_rebind(editor):
    from dataclasses import replace
    from timelapse_maker.engine import RenderSettings
    w, controller = editor, editor._shortcuts
    row, button = w.inspector.rows['warp'], w.tool_rail.buttons['warp']
    controller.update_tool_states(replace(RenderSettings(), warp_enabled=False, warp_rows=9))
    row.set_expanded(True)
    text = button.get_tooltip_text()
    assert 'Expanded' in text and 'Modified' in text and 'Disabled' in text
    assert text == row.header.get_tooltip_text()
    row.set_expanded(False)
    assert 'Collapsed' in row.header.get_tooltip_text()
    controller.change(controller.bindings.rebind('actual', ('F12',)))
    for area, role in ((w.preview_area, 'Source viewer'), (w.output_area, 'Result viewer'),
                       (w.export_preview, 'Delivery preview')):
        tip = area.zoom_buttons['actual'].get_tooltip_text()
        assert role in tip and 'F12' in tip and 'F12' in area.get_tooltip_text()


def test_escape_reaches_layout_only_after_focused_edits(editor, monkeypatch):
    calls = []
    monkeypatch.setattr(editor.layout, 'escape', lambda: calls.append('layout') or True)
    monkeypatch.setattr(editor, 'get_focus', lambda: editor.basename_entry.get_first_child())
    assert not editor._window_key(None, Gdk.KEY_Escape, 0, 0) and not calls
    monkeypatch.setattr(editor, 'get_focus', lambda: editor.timeline_editor.area)
    assert not editor._shortcuts._priority(None, Gdk.KEY_Escape, 0, 0) and not calls
    assert editor._window_key(None, Gdk.KEY_Escape, 0, 0) and calls == ['layout']
    monkeypatch.setattr(editor.workspace, 'get_visible_child_name', lambda: 'Import')
    assert editor._shortcuts.unavailable('layout-focus', ('window', None))
    monkeypatch.setattr(editor.workspace, 'get_visible_child_name', lambda: 'Framing')
    assert not editor._shortcuts.unavailable('layout-focus', ('window', None))
    assert not editor._shortcuts.unavailable('layout-detach', ('window', None))
