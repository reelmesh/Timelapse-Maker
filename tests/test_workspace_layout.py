from dataclasses import replace
import json

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker.ui_scale import current_scale
from timelapse_maker.workspace_ui import Layout, load
from test_proof_gui import editor
from test_relink_ui import settle
from test_workspace import wait_preview


@pytest.mark.parametrize('bad', [
    {'tools': ['crop', 'crop']}, {'tools': ['typo']}, {'timeline_height': False},
    {'inspector_width': 0}, {'graph_height': 901}, {'rail': 'no'}, {'favourites': ('unknown',)},
])
def test_untrusted_layout_never_hides_controls_implicitly(bad):
    with pytest.raises(ValueError):
        Layout(**bad)


def test_load_refuses_unrecognized_or_linked_layout(tmp_path):
    path = tmp_path / 'layout.json'
    assert load(path) == (Layout(), {}, {}, {})
    path.write_text(json.dumps({'version': 2}))
    with pytest.raises(ValueError):
        load(path)
    link = tmp_path / 'linked'
    link.symlink_to(path)
    with pytest.raises(ValueError):
        load(link)
    dangling = tmp_path / 'missing-target'
    dangling.symlink_to(tmp_path / 'missing-layout.json')
    with pytest.raises(ValueError):
        load(dangling)
    path.write_text(json.dumps({'version': 1, 'active': {}, 'views': {}, 'counts': {},
                                'saved': {'Edit': {}, ' Edit ': {'rail': False}}}))
    with pytest.raises(ValueError, match='Duplicate'):
        load(path)


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_private_layout_detach_persist_and_restore(editor, tmp_path):
    w = editor
    revision = w.history.revision
    layout = w.layout
    layout.path = tmp_path / 'views' / 'workspace.json'
    layout._apply(replace(Layout(), favourites=('crop',), tools=('crop', 'transform'), compact=True))
    layout.used('transform')
    layout.save('Vertical')
    restored, saved, views, counts = load(layout.path)
    assert saved['Vertical'] == restored and restored.compact and restored.tools == ('crop', 'transform')
    assert counts['transform'] > 0
    layout.detach()
    settle()
    assert layout.second.get_child().get_paintable().get_widget() == layout._viewer()
    layout._monitor_change(None, 0, 1, 0)
    settle()
    assert layout.second is None
    layout.maximize()
    assert not w.timeline_editor.get_visible() and not w.inspector.get_visible()
    assert layout.escape() and w.timeline_editor.get_visible() and w.inspector.get_visible()
    layout._apply(replace(layout.active, inspector=False, rail=False))
    assert not w.rail_scroll.get_visible()
    layout.reset()
    assert w.rail_scroll.get_visible() and w.inspector.get_visible()
    assert layout.active == Layout() and w.history.revision == revision
    layout.present()
    settle()
    layout.dialog.close()
    w.tabs['Export'].set_active(True)
    settle()
    assert w.timeline_editor.get_mapped() and w.timeline_editor.get_height() > 0
    assert w.timeline_editor.get_parent() is w.deliver_timeline_slot


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_reset_restores_both_viewers_and_releases_transient_references(editor):
    w = editor
    assert w._select_edit_tool('transform')
    settle()
    wait_preview(w)
    original = w.history.current
    w.view_modes['reference'].set_active(True)
    assert w._reference_active()
    w.reference_overlay.set_active(True)
    w.reference_opacity.set_value(10)
    w.proof.select('1:1')
    w.proof.set_final(True)
    w._split = .3
    w.layout.reset()
    settle()
    assert w._view_mode == w._preferred_view == 'split' and not w._remembered_views
    assert w.preview_area.get_mapped() and w.output_area.get_mapped()
    assert w._reference is None and not w.reference_overlay.get_active() and w._split == .5
    assert w.reference_opacity.get_value() == 50
    assert w.proof.quality == 'Auto' and not w.proof.final
    assert w.preview_area.view_label.get_text() == w.output_area.view_label.get_text() == 'Fit'
    assert w.history.current == original


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_detached_trim_mirror_tracks_comparison_and_return(editor):
    w = editor
    assert w._select_edit_tool('trim')
    settle()
    wait_preview(w)
    w.layout.detach()
    mirror = w.layout.second.get_child().get_paintable()
    assert mirror.get_widget() is w.trim_editor
    w.tool_settings.command('settings-before')
    assert mirror.get_widget() is w.preview_area
    w.tool_settings.stop()
    assert mirror.get_widget() is w.trim_editor
    w.layout.second.close()


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_detached_viewer_survives_deliver_to_trim_and_releases_on_media(editor):
    w, layout = editor, editor.layout
    w.tabs['Export'].set_active(True)
    settle()
    tick = w._preview_index
    layout.detach()
    mirror = layout.second.get_child().get_paintable()
    assert mirror.get_widget() is w.export_preview
    # Opening Trim hides the ordinary viewer just before the stack changes page.
    assert w._select_edit_tool('trim')
    assert layout.second is not None and mirror.get_widget() is w.trim_editor
    assert w._select_edit_tool('crop')
    assert mirror.get_widget() is w.output_area
    w.view_modes['source'].set_active(True)
    assert mirror.get_widget() is w.preview_area
    w.tabs['Export'].set_active(True)
    assert mirror.get_widget() is w.export_preview
    assert w._preview_index == tick and not w._playing
    w.tabs['Sequences'].set_active(True)
    settle()
    assert layout.second is None and mirror.get_widget() is None


def _resize_vertical(pane):
    drag = next(c for c in pane._editor_controllers if isinstance(c, Gtk.GestureDrag))
    position = pane.get_position()
    drag.emit('drag-begin', pane.get_width() / 2, position)
    pane.set_position(max(pane.props.min_position, position - round(42 * current_scale())))
    drag.emit('drag-end', 0., float(pane.get_position() - position))
    settle()
    assert pane.get_position() < position
    return round((pane.get_height() - pane.get_position() - 1) / current_scale())


def _check_height(pane, expected):
    observed = pane.get_height() - pane.get_position() - 1
    assert abs(observed - expected * current_scale()) <= 1, (
        observed, expected, pane._layout_size, pane.props.min_position, pane.props.max_position, pane._placed)


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')
def test_deliver_and_graph_drags_survive_page_changes_and_named_layout_recall(editor):
    w, layout = editor, editor.layout
    revision = w.history.revision
    w.tabs['Export'].set_active(True)
    settle()
    deliver = w.deliver_timeline_slot.get_parent()
    height = _resize_vertical(deliver)
    assert layout.active.timeline_height == height
    assert w._select_edit_tool('retime')
    settle()
    assert w.timeline_editor.get_parent() is w.edit_split
    _check_height(w.edit_split, height)
    graph = _resize_vertical(w.edit_vpaned)
    assert w._select_edit_tool('crop')
    settle()
    assert not w.curve_panel.get_mapped()
    layout.save('Curves')
    saved = load(layout.path)[1]['Curves']
    assert saved.timeline_height == height and saved.graph_height == graph
    layout.reset()
    layout.maximize()
    layout._apply(saved)
    assert not layout.focus and w.timeline_editor.get_visible() and w.inspector.get_visible()
    assert w._select_edit_tool('retime')
    settle()
    _check_height(w.edit_vpaned, graph)
    w.tabs['Export'].set_active(True)
    settle()
    _check_height(deliver, height)
    assert w.history.revision == revision
