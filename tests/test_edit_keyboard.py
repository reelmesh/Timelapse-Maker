"""Real GTK input, exact source and canvas alternatives, and reversible handle gestures."""
from dataclasses import replace

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker.handle_values import HandleValues
from timelapse_maker.project import load_project, save_project
from test_cleanup_gui import _widget_point
from test_installed_keyboard import ALT, CTRL, SHIFT, keyboard_walkthrough, press
from test_m3_viewer import snapshot, until
from test_proof_gui import editor
from test_relink_ui import settle
from test_workspace import wait_preview


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_keyboard_only_edit_graph_and_delivery(editor, tmp_path):
    keyboard_walkthrough(editor, tmp_path)


def test_visible_workspace_layout_at_normal_and_compact_sizes(tmp_path, monkeypatch):
    from test_installed_ui_polish import _exercise_layout
    _exercise_layout(tmp_path, monkeypatch)


def _values(w, tool, title):
    assert w._select_edit_tool(tool)
    settle()
    wait_preview(w)
    press(w, Gdk.KEY_E, CTRL | SHIFT)
    until(lambda: isinstance(w.get_visible_dialog(), HandleValues))
    dialog = w.get_visible_dialog()
    if title:
        dialog.select.set_selected(next(i for i, t in enumerate(dialog.targets) if t.title.startswith(title)))
    return dialog


def _fill(dialog, *numbers):
    assert len(numbers) == len(dialog.fields)
    for field, number in zip(dialog.fields, numbers):
        field.set_text(str(number))
    dialog.apply()


def test_source_and_canvas_alternatives_keep_full_precision_and_reopen(editor, tmp_path):
    w = editor
    dialog = _values(w, 'straighten', 'Horizon')
    before = w.history.current
    _fill(dialog, 300.25, 400, 900, 'nan')
    assert w.history.current == before and 'End Y' in dialog.status.get_text()
    _fill(dialog, 300.25, 400, 900, 410.75)
    settle()
    assert w._settings().straighten_horizon == (300.25, 400, 900, 410.75)
    assert w._settings().straighten_angle < 0
    w._undo_project()
    assert w.history.current == before
    w.straighten_editor.change(straighten_mode='perspective')
    for label, top in [('Edge A', 250), ('Edge B', 800)]:
        dialog = _values(w, 'straighten', label)
        _fill(dialog, 300.25, top, 1000, top+1)
        settle()
    assert w._settings().straighten_edge_b == (300.25, 800, 1000, 801)

    dialog = _values(w, 'warp', None)
    u, v, width, height = dialog.target.anchor
    assert (width, height) == (1200, 700)
    _fill(dialog, 2.5, -1.25)
    settle()
    assert w._settings().warp_points == ((u, v, 2.5/1200, -1.25/700),)
    path = tmp_path / 'exact.tlmaker'
    save_project(w.history.current, path)
    assert load_project(path).settings_for(w.active_ref).warp_points == w._settings().warp_points
    dialog = _values(w, 'warp', None)
    dialog.apply(remove=True)
    settle()
    assert not w._settings().warp_points


def test_tracking_boxes_stops_and_pixel_nodes_validate_before_single_edit(editor, tmp_path):
    w = editor
    assert w._select_edit_tool('stabilize')
    w.stabilize_editor.model.set_selected(1)
    dialog = _values(w, 'stabilize', 'New exclusion')
    revision = w.history.revision
    _fill(dialog, 1750, 200, 190, 100)
    assert 'extends beyond' in dialog.status.get_text() and w.history.revision == revision
    _fill(dialog, 220, 200, 190, 100)
    settle()
    assert w.history.revision == revision+1 and w._settings().stabilize_exclusions == ((220, 200, 190, 100),)
    dialog = _values(w, 'stabilize', 'New motion Y')
    _fill(dialog, 3, -2.25)
    settle()
    assert w._settings().stabilize_nodes == ((2, 1, -2.25),)
    dialog = _values(w, 'ramp', 'New exposure')
    revision = w.history.revision
    _fill(dialog, 6, 2)
    assert w.history.revision == revision and 'retained' in dialog.status.get_text()
    _fill(dialog, 3, 5)
    assert w.history.revision == revision and 'stops' in dialog.status.get_text()
    _fill(dialog, 3, -.75)
    settle()
    assert w._settings().ramp_nodes == ((2, -.75),)
    dialog = _values(w, 'color_drift', 'New warmth')
    _fill(dialog, 3, .25)
    settle()
    assert w._settings().color_drift_nodes == ((2, .25),)
    dialog = _values(w, 'spots', 'New spot')
    current = replace(w.history.current, notes='changed while open')
    w.history.commit(current)
    _fill(dialog, 300, 500, 2)
    assert 'changed' in dialog.status.get_text() and w.history.current == current
    dialog.force_close()


def test_escape_cancels_spot_crop_transform_and_ignores_late_release(editor):
    w = editor
    assert w._select_edit_tool('spots')
    settle()
    wait_preview(w)
    original, revision = w.history.current, w.history.revision
    w._crop_begin(None, *_widget_point(w, 200, 300))
    w._crop_update(None, 30, 50)
    assert w._settings().spots
    press(w, Gdk.KEY_Escape)
    w._crop_end(None, 30, 50)
    assert not w._settings().spots and w.history.current == original and w.history.revision == revision

    assert w._select_edit_tool('crop')
    settle()
    wait_preview(w)
    old_rect = w._crop_rect()
    w._begin_draw_crop()
    area = w.preview_area
    x, y, scale = w._viewer_geometry(area, area.get_width(), area.get_height(), *w._preview_size)
    w._crop_begin(None, x+100*scale, y+100*scale)
    w._crop_update(None, 65, 50)
    assert w._crop_rect() != old_rect
    press(w, Gdk.KEY_Escape)
    w._crop_end(None, 65, 50)
    assert w._crop_rect() == old_rect and w.history.current == original and w.history.revision == revision

    press(w, Gdk.KEY_x)
    settle()
    wait_preview(w)
    w._crop_begin(None, *_widget_point(w, 100, 100))
    assert w._drag is None  # Transform uses Result. A source click cannot silently draw a Crop.
    initial = w.history.current
    w.transform_editor.drag_begin()
    w.transform_editor.drag_update((100, 100), (165, 100))
    assert w._settings().transform_position[0] != 0
    press(w, Gdk.KEY_Escape)
    w.transform_editor.drag_end()
    assert w._settings().transform_position == (0, 0) and w.history.current == initial


def test_viewer_mode_follows_user_preference_after_temporary_override(editor, tmp_path):
    from test_installed_ui_polish import _bounds
    w = editor
    assert w._select_edit_tool('transform')
    settle()
    wait_preview(w)

    def transport():
        return _bounds(w.timeline_editor.transport_header, w), _bounds(w.timeline_editor, w)

    initial = transport()
    for mode in ('result', 'wipe', 'reference'):
        assert w._shortcuts.activate('view-' + mode)
        settle()
        assert w._view_mode == mode and transport() == initial
        assert w.output_column.get_width() == w.viewer_pair.get_width()
        assert w.output_area.get_height() > 0
    reference = w._reference
    assert reference is not None
    press(w, Gdk.KEY_Left, ALT)
    assert w._split == .45
    press(w, Gdk.KEY_Right, ALT)
    assert w._split == .5
    for tool in ('spots', 'stabilize'):
        assert w._select_edit_tool(tool)
        settle()
        assert w._view_mode == 'split' and not w.view_modes['reference'].is_sensitive()
    assert w._select_edit_tool('transform')
    settle()
    assert w._view_mode == 'reference' and w._reference is reference
    assert w._view_notice is None and transport() == initial
    snapshot(w, tmp_path / 'keyboard-reference.png')
    press(w, Gdk.KEY_2, CTRL)
    press(w, Gdk.KEY_F10, SHIFT)
    settle()
    assert w._shortcuts.context()[0] == 'dialog'
    menu = w.get_focus().get_ancestor(Gtk.Popover)
    snapshot(menu, tmp_path / 'keyboard-viewer-menu.png')
    menu.popdown()
    settle()
