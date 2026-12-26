"""Focused actual-GTK workflow check, only in the primary guarded queue."""
import json
from pathlib import Path

import pytest
from timelapse_maker.app import Gdk, GdkPixbuf, Gio
from test_relink_ui import window_for_test, settle
from test_m3_viewer import snapshot, until
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK')


def test_workflow_selection_navigation_and_layout(tmp_path):
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 960, 640)
    for n, prefix in enumerate(('Studio', 'Garden', 'Sky')):
        image.fill((0x556650 + n * 0x141418) * 256 + 255)
        for i in range(1, 4): image.savev(str(folder / f'{prefix}{i:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        assert len(window.sequences) == 3
        assert not window.sample_view.has_css_class('tool-tabs')
        for key, icon in (('grid', 'view-grid-symbolic'), ('list', 'view-list-symbolic')):
            assert window.sample_view.buttons[key].get_icon_name() == icon
        window._inspect_sample(1)
        assert window.workspace.get_visible_child_name() == 'Import'
        assert window.import_selection.get_selection().get_size() == 2
        window._confirm_import(); settle()
        assert len(window.history.current.selected_sequences) == 2
        assert window.order_model.get_n_items() == 2  # the review lists only the chosen sequences
        first_item = window.order_model.get_item(0)
        window._refresh_sequence_order()
        assert window.order_model.get_item(0) is first_item
        from types import SimpleNamespace
        rows = sorted((row for row in window.order_drag.rows if row.item.get_item()), key=lambda row: row.item.get_position())
        icons = []
        window.order_drag._prepare(SimpleNamespace(set_icon=lambda image, x, y: icons.append(image)), rows[0], 24, 24)
        assert icons[0].get_intrinsic_width() > 0
        revision = window.history.revision
        window.order_drag._begin(rows[0]); window.order_drag._hover(rows[1]); settle()
        assert window.history.revision == revision
        snapshot(window, tmp_path / 'sequence-drag-hover.png')
        assert window.order_drag._drop(str(rows[0].item.get_item().sequence.frames[0]), rows[1])
        window.order_drag._end(); settle()
        assert window.history.revision == revision + 1
        window.tabs['Framing'].set_active(True); settle()
        assert window.workspace.get_visible_child_name() == 'Framing setup'
        window._open_in_framing(); settle()
        assert window.workspace.get_visible_child_name() == 'Framing'
        assert len(window.timeline_editor.timeline.spans) == 2
        window._set_crop((10, 10, 600, 400)); window._commit_project_from_ui()
        crop = window.history.current.settings_for(window.active_ref)
        window.tabs['Timing'].set_active(True); settle()
        assert window._settings().crop_width == crop.crop_width == 600
        for label, width, height in [('normal', 1440, 960), ('compact', 1180, 760)]:
            window.set_default_size(width, height); settle()
            for page in ('Import', 'Sequences', 'Framing', 'Timing', 'Export'):
                window.tabs[page].set_active(True); settle()
                if page == 'Framing':
                    assert list(window.framing_tool.buttons) == ['lens', 'crop', 'straighten', 'transform', 'pan_zoom', 'warp', 'spots', 'stabilize']
                    assert window.framing_tool.buttons['crop'].get_height() <= 33
                    assert window.source_view_controls.get_first_child().get_height() <= 27
                    assert window.source_dimensions.get_parent() is window.source_header
                    assert not window.preview_label.get_visible()
                    for tool in window.framing_tool.buttons:
                        window.framing_tool.set_active_id(tool); settle()
                        assert abs(window.preview_area.get_width() - window.output_area.get_width()) <= 1
                        if tool in ('straighten', 'pan_zoom', 'warp'):
                            assert window._viewer_bounds(window.preview_area) == (600, 400)
                        snapshot(window, tmp_path / f'{label}-{tool}.png')
                elif page == 'Timing':
                    for tool in ('trim', 'retime', 'deflicker'):
                        getattr(window, tool + '_tool').set_active(True); settle()
                        snapshot(window, tmp_path / f'{label}-{tool}.png')
                else:
                    if page == 'Sequences':
                        assert window.preview_controls.get_parent() is window.source_controls_row
                    if page == 'Export':
                        timeline = window.timeline_editor
                        assert window.brand_label.get_visible()
                        assert not window.scale_combo.caption.get_layout().is_ellipsized()
                        assert not timeline.status.get_layout().is_ellipsized()
                        if label == 'compact':
                            assert not timeline.caption.get_visible()
                            assert timeline.status.get_text() == '2/2 · 0.25 s'
                            assert '2 of 2 sequences included' in timeline.status.get_tooltip_text()
                            timeline.zoom(2); settle()
                            assert timeline.status.get_text() == '2/2 · 0.25 s'
                            timeline.fit(); settle()
                        else:
                            assert timeline.caption.get_visible() and not timeline.caption.get_layout().is_ellipsized()
                        before = window.current_progress.get_allocation().y
                        window._append_log('Render log sample\n' * 100); settle()
                        assert window.current_progress.get_allocation().y == before
                        assert not window.log_details.get_expanded() and not window.log_scroll.get_mapped()
                        window.log_details.set_expanded(True)
                        until(lambda: window.log_scroll.get_mapped() and window.log_scroll.get_height() > 0)
                        assert window.log_scroll.get_height() >= 108
                        expanded = window.current_progress.get_allocation().y
                        window._append_log('Another update\n' * 100); settle()
                        assert window.current_progress.get_allocation().y == expanded
                        snapshot(window, tmp_path / f'{label}-render-log.png')
                        window.log_details.set_expanded(False); settle()
                        assert window.current_progress.get_allocation().y == before
                    snapshot(window, tmp_path / f'{label}-{page.lower()}.png')
                assert window.get_width() <= width, (page, window.get_width())
                assert window.get_height() <= height, (page, window.get_height())
            window.tabs['Import'].set_active(True)
            window.sample_view.set_active_id('list'); settle()
            snapshot(window, tmp_path / f'{label}-import-list.png')
            window.sample_view.set_active_id('grid')
        window.tabs['Sequences'].set_active(True); settle()
        window.sequence_mode.set_active_id('combined'); settle()
        assert len(window.timeline_editor.timeline.spans) == 2
        window.tabs['Framing'].set_active(True); settle()
        assert window.workspace.get_visible_child_name() == 'Framing setup'
        window._open_in_framing(); settle()
        from timelapse_maker.framing_transfer_ui import copy_framing, paste_framing
        copy_framing(window)
        source = window.active_ref
        other = next(ref for ref in window.history.current.selected_sequences if ref != source)
        window.sequence_selection.set_selected(window._sequence_indices[other]); settle()
        paste_framing(window); settle()
        snapshot(window, tmp_path / 'paste-framing.png')
        revision = window.history.revision
        window._framing_paste_dialog.emit('response', 'paste')
        until(lambda: not getattr(window, '_framing_transfer_busy', False))
        assert window.history.revision == revision + 1
        assert window.history.current.settings_for(other).crop_width == window.history.current.settings_for(source).crop_width
        # Exclude the viewed clip and confirm without losing its retained edits.
        window.tabs['Import'].set_active(True)
        window._inspect_sample(window._sequence_indices[other]); window._confirm_import(); settle()
        assert other not in window.history.current.selected_sequences
        assert window.active_ref in window.history.current.selected_sequences
        assert window.history.current.settings_for(other).crop_width is not None
    finally:
        window._stop_background_work(); window.destroy(); settle()
