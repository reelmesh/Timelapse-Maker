"""Opt-in installed, Wayland-only keyboard acceptance through the real window's GTK key handlers."""
import os
from pathlib import Path

import pytest

from timelapse_maker.app import Gdk
from test_m3_viewer import snapshot, until
from test_proof_gui import editor
from test_relink_ui import settle
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'), reason='installed qualification only')

CTRL = Gdk.ModifierType.CONTROL_MASK
SHIFT = Gdk.ModifierType.SHIFT_MASK
ALT = Gdk.ModifierType.ALT_MASK


def press(window, key, state=0, code=0):
    """Route the key through the same capture and bubble callbacks, with actual GTK focus."""
    result = window._shortcuts._priority(None, key, code, state) or window._window_key(None, key, code, state)
    assert result, (Gdk.keyval_name(key), state, window._shortcuts.context())


def keyboard_walkthrough(w, output):
    from timelapse_maker.handle_values import HandleValues
    from timelapse_maker.shortcuts_ui import ShortcutDialog

    # Start with one imported sequence. From here on only keyboard commands and text entry.
    press(w, Gdk.KEY_4, CTRL)
    assert w.get_focus() is w.timeline_editor.area
    initial = w.timeline_editor.snap_button.get_active()
    press(w, Gdk.KEY_n)
    assert w.timeline_editor.snap_button.get_active() != initial
    press(w, Gdk.KEY_n)
    press(w, Gdk.KEY_r)
    settle()
    wait_preview(w)
    press(w, Gdk.KEY_3, CTRL)
    assert w.get_focus() is w.retime_editor.graph
    press(w, Gdk.KEY_Home)
    press(w, Gdk.KEY_Right)
    assert w._preview_index == 1
    press(w, Gdk.KEY_n)
    settle()
    assert len(w._settings().retime_nodes) == 3 and w.timeline_editor.snap_button.get_active() == initial
    selected = w.retime_editor.selected
    assert selected == 1
    press(w, Gdk.KEY_Up)
    assert w._settings().retime_nodes[1].speed == pytest.approx(1.05)
    press(w, Gdk.KEY_plus, SHIFT)
    settle()
    assert w.graph_views.view.span < w.graph_views.view.last
    snapshot(w, output / 'keyboard-graph.png')
    press(w, Gdk.KEY_0, CTRL)
    until(lambda: w.graph_views.overview.get_mapped())
    settle()
    snapshot(w.graph_views.popover, output / 'keyboard-overview.png')
    assert w.graph_views._overview_key(None, Gdk.KEY_Return, 0, 0)
    settle()
    assert w.get_focus() is w.retime_editor.graph
    before = w.history.current
    press(w, Gdk.KEY_Delete)
    assert len(w._settings().retime_nodes) == 2 and not w._settings().trim_cuts
    press(w, Gdk.KEY_z, CTRL)
    settle()
    assert w.history.current == before

    press(w, Gdk.KEY_k, CTRL)
    until(lambda: isinstance(w.get_visible_dialog(), ShortcutDialog))
    palette = w.get_visible_dialog()
    palette.search.set_text('tool spots')
    assert palette.listing.get_selected_row() is palette.rows['tool-spots']
    settle()
    snapshot(w, output / 'keyboard-palette.png')
    palette.search.emit('activate')
    until(lambda: w.get_visible_dialog() is None and w.inspector.active == 'spots')
    settle()
    wait_preview(w)
    press(w, Gdk.KEY_5, CTRL)
    assert w.get_focus() is w.inspector.rows['spots'].header
    press(w, Gdk.KEY_E, CTRL | SHIFT)
    until(lambda: isinstance(w.get_visible_dialog(), HandleValues))
    dialog = w.get_visible_dialog()
    assert dialog.target.title == 'New spot'
    for field, text in zip(dialog.fields, ('317.5', '215.2', '6.5')):
        field.set_text(text)
        if field is dialog.fields[-1]:
            settle()
            snapshot(w, output / 'keyboard-spot-position.png')
        field.emit('activate')
    until(lambda: w.get_visible_dialog() is None)
    settle()
    wait_preview(w)
    assert w._settings().spots == ((317.5, 215.2, 6.5),)
    press(w, Gdk.KEY_1, CTRL)
    assert w.get_focus() is w.preview_area
    press(w, Gdk.KEY_2, CTRL)
    assert w.get_focus() is w.output_area
    project, revision = w.history.current, w.history.revision
    press(w, Gdk.KEY_backslash, ALT, code=51)
    assert w.tool_settings.mode == 'before' and not w.tool_settings.settings.spots_enabled
    w._window_key_released(None, Gdk.KEY_backslash, 51, 0)
    assert w.tool_settings.mode is None and (w.history.current, w.history.revision) == (project, revision)
    for state, mode in ((ALT, 'before'), (CTRL | ALT, 'bypass')):
        press(w, Gdk.KEY_b, state, code=56)
        assert w.tool_settings.mode == mode and not w.tool_settings.settings.spots_enabled
        w._window_key_released(None, Gdk.KEY_b, 56, 0)
        assert w.tool_settings.mode is None and (w.history.current, w.history.revision) == (project, revision)
    settle()
    snapshot(w, output / 'keyboard-spots.png')
    tick = w._preview_index
    press(w, Gdk.KEY_3, ALT)
    settle()
    wait_preview(w)
    assert w.tabs['Export'].get_active() and w._preview_index == tick
    snapshot(w, output / 'keyboard-deliver.png')


def test_installed_keyboard_only_edit_graph_and_delivery(editor, tmp_path):
    from timelapse_maker import app, graph_views, handle_values, shortcut_bindings, shortcuts, tool_settings_ui
    for module in (app, graph_views, handle_values, shortcut_bindings, shortcuts, tool_settings_ui):
        assert Path(module.__file__).resolve().is_relative_to('/app/'), module.__file__
    assert Gdk.Display.get_default() is not None
    keyboard_walkthrough(editor, tmp_path)
