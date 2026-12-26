"""Edit page layout: tool rail, Inspector, viewer modes and curve panel; run in the guarded runtime."""
import pytest

from timelapse_maker.app import Gdk, Gio
from test_relink_ui import settle, window_for_test
from test_workspace import wait_preview
from test_workspace_pages import _photos


def _ancestor(widget, target):
    while widget is not None and widget is not target:
        widget = widget.get_parent()
    return widget is target


def test_edit_page_rail_inspector_modes_and_curves(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_photos(tmp_path))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._page_buttons['Edit'].set_active(True); settle(); wait_preview(window)
        rail, inspector = window.tool_rail, window.inspector
        # Both splits open at their designed sizes (352 px Inspector) once allocated.
        assert window.edit_paned._placed
        assert abs(window.inspector.get_width() - 352) <= 2
        assert window.workspace.get_visible_child_name() == 'Framing'
        edit_parent = window.edit_split.get_parent()
        assert _ancestor(window.edit_body, edit_parent) and _ancestor(window.viewer, window.stage)
        assert window.edit_split.get_mapped()
        # Opening a graph must leave transport and the full-width timeline in place.
        from test_installed_ui_polish import _bounds
        transport = window.timeline_editor.transport_header
        assert transport.get_prev_sibling() is window.edit_vpaned
        initial = _bounds(transport, window), _bounds(window.timeline_editor, window)
        assert window.timeline_editor.get_parent() is window.edit_split and window.edit_split._placed
        assert abs(window.timeline_editor.get_height() - 208) <= 2
        assert rail.active == inspector.active == 'crop'
        for row in inspector.rows.values():
            if not row.expanded:
                assert row.revealer.get_height() == 0
        assert _ancestor(window.crop_panel, inspector) and _ancestor(window.lens_editor, inspector)
        # Dragging on the ruler or clip body scrubs the playhead; release keeps the last frame.
        timeline = window.timeline_editor; width = timeline.area.get_width()
        timeline._begin(None, 1, 5); settle()
        assert timeline.position == 0
        timeline._scrub(None, width - 2, 0); timeline._end(None, width - 2, 0); settle(); wait_preview(window)
        assert timeline.position == timeline.timeline.output_frames - 1 > 0
        timeline.seek(0); settle(); wait_preview(window)
        # Rail clicks drive the existing tool switches and follow refusals.
        rail.buttons['straighten'].set_active(True)
        assert inspector.rows['straighten'].revealer.get_child_revealed()
        settle()
        assert window.framing_tool.get_active_id() == 'straighten' and inspector.active == 'straighten'
        unmapped = []
        handler = window.preview_area.connect('unmap', lambda *_: unmapped.append(True))
        rail.buttons['retime'].set_active(True); settle(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Timing' and window.retime_tool.get_active()
        assert _ancestor(window.edit_body, edit_parent) and inspector.active == 'retime'
        assert window.edit_split.get_parent() is edit_parent and window.edit_split.get_mapped()
        assert window.curve_panel.get_visible() and window.curve_stack.get_visible_child_name() == 'retime'
        assert window.edit_vpaned._placed and abs(window.curve_panel.get_height() - 250) <= 2
        assert (_bounds(transport, window), _bounds(window.timeline_editor, window)) == initial
        assert not window.view_mode_box.get_visible()
        assert window.retime_editor.sequence_controls.get_mapped()
        rail.buttons['color_drift'].set_active(True)
        settle()
        assert inspector.active == 'color_drift'
        active = inspector.rows['color_drift'].header
        _bounds(active, inspector._scroller)
        # When analysis changes an earlier row's height, follow the heading until the user scrolls.
        previous = inspector.rows['retime']
        previous.set_expanded(False)
        settle()
        _bounds(active, inspector._scroller)
        adjustment = inspector._scroller.get_vadjustment()
        adjustment.set_value(10)
        previous.set_expanded(True)
        settle()
        assert adjustment.get_value() == 10
        assert not window.retime_editor.sequence_controls.get_mapped()
        rail.buttons['retime'].set_active(True)
        settle()
        assert window.retime_editor.sequence_controls.get_mapped()
        window.deflicker_tool.set_active(True); settle(); wait_preview(window)
        assert rail.active == 'deflicker' and window.curve_stack.get_visible_child_name() == 'deflicker'
        window.preview_area.disconnect(handler)
        assert not unmapped and window.preview_area.get_mapped()
        window.trim_tool.set_active(True); settle()
        assert rail.active == 'trim' and not window.curve_panel.get_visible()
        assert (_bounds(transport, window), _bounds(window.timeline_editor, window)) == initial
        # Inspector row headers select tools too.
        inspector.rows['warp'].header.emit('clicked'); settle(); wait_preview(window)
        assert window.workspace.get_visible_child_name() == 'Framing' and window.framing_tool.get_active_id() == 'warp'
        # Viewer modes: Source only, Result only and Wipe (the existing split compare).
        window.view_modes['source'].set_active(True); settle()
        assert window.source_column.get_visible() and not window.output_column.get_visible()
        window.view_modes['result'].set_active(True); settle()
        assert not window.source_column.get_visible() and window.output_column.get_visible()
        window.view_modes['wipe'].set_active(True); settle()
        assert window.split_button.get_active() and window.output_column.get_visible()
        window.split_button.set_active(False); settle()
        assert window.view_modes['split'].get_active() and window.source_column.get_visible()
        # Inspector switches mirror the editors' own enable checkboxes.
        window.inspector.rows['warp'].switch.set_active(True); settle()
        assert window.warp_editor.enabled.get_active()
        window.inspector.rows['warp'].switch.set_active(False); settle()
        # Tools whose handles live on one viewer keep that viewer visible.
        rail.buttons['crop'].set_active(True); settle()
        assert not window.view_modes['result'].get_sensitive() and window.source_column.get_visible()
        window.view_modes['source'].set_active(True); rail.buttons['warp'].set_active(True); settle()
        assert window.view_modes['split'].get_active() and window.output_column.get_visible()
        # A refused switch (e.g. an unfinished locked-ratio crop field) stays on Crop with its editor shown.
        rail.buttons['crop'].set_active(True); settle()
        monkeypatch.setattr(window, '_finish_crop_entry', lambda: False)
        window._select_edit_tool('straighten'); settle()
        assert window.framing_tool.get_active_id() == 'crop' and rail.active == inspector.active == 'crop'
        monkeypatch.undo(); monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
        # Tool letters work from anywhere on the Edit page except while typing.
        window.timeline_editor.area.grab_focus()
        window._window_key(None, Gdk.KEY_s, 0, 0); settle()
        assert rail.active == 'straighten'
        # Applied corrections show on the rail and in the Inspector summary.
        rail.buttons['crop'].set_active(True); settle(); wait_preview(window)
        window.crop_width.set_text('160'); window.crop_height.set_text('100')
        window.crop_enabled.set_active(True); settle(); wait_preview(window)
        assert rail._dots['crop'].get_visible() and inspector.rows['crop'].summary.get_label() != 'Off'
        # Timing page keeps one viewer even after Result-only was chosen.
        window.view_modes['result'].set_active(True); window.tabs['Timing'].set_active(True); settle()
        assert window.source_column.get_visible()
    finally:
        window._stop_background_work(); window.destroy(); settle()


def _until_texture(window, settle, seconds=10):
    import time
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if all(p.texture is not None for p in window.trim_view._panes): return True
        settle()
    return False


def test_inspector_rows_toggle_rail_arms_tools_and_blade_cuts(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    from timelapse_maker.app import GdkPixbuf
    from timelapse_maker.timeline_ui import HEADER, LANE_TOP, PAD
    source = tmp_path / 'clip'; source.mkdir()
    photo = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for index in range(30):
        photo.fill(0x10203000 | index << 24 | 0xff); photo.savev(str(source / f'C{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._page_buttons['Edit'].set_active(True); settle(); wait_preview(window)
        rail, inspector, timeline = window.tool_rail, window.inspector, window.timeline_editor
        # Both surfaces browse corrections in the same order. Blade is a timeline operation.
        assert list(rail.buttons) == list(inspector.rows) and 'blade' not in rail.buttons
        # Rows open and close from their headers, several at once; their editors stay live.
        assert inspector.expanded == ('crop',)
        inspector.rows['warp'].header.emit('clicked'); settle()
        assert inspector.expanded == ('warp', 'crop') and inspector.active == 'warp'
        assert window.crop_panel.get_visible() and window.warp_editor.get_visible()
        inspector.rows['crop'].header.emit('clicked'); settle()
        assert inspector.expanded == ('warp',)
        inspector.rows['warp'].header.emit('clicked'); settle()
        assert inspector.expanded == () and inspector.active == 'warp'   # stays closed through re-syncs
        window._sync_edit_tool(); settle(); assert inspector.expanded == ()
        # Crop on the rail opens its row and arms drawing with a crosshair on Source.
        rail.buttons['crop'].set_active(True); settle()
        assert inspector.expanded == ('crop',) and window._draw_crop
        assert window.source_heading.get_text() == 'Source · Drag to crop'
        from timelapse_maker.cursors import cursor
        assert window.preview_area.get_cursor() is cursor('crop')
        rail.buttons['straighten'].set_active(True); settle()
        assert window.preview_area.get_cursor() is cursor('level') and 'straighten' in inspector.expanded
        assert window.source_heading.get_text() == 'Source' and not window._draw_crop
        rail.buttons['pan_zoom'].set_active(True); settle()
        assert window.preview_area.get_cursor().get_name() == 'move'
        rail.buttons['warp'].set_active(True); settle()
        assert window.output_area.get_cursor().get_name() == 'crosshair' and window.preview_area.get_cursor() is None
        rail.buttons['pan_zoom'].set_active(True); settle()
        toasts = []; original_toast = window._toast
        monkeypatch.setattr(window, '_toast', lambda text, *a, **k: (toasts.append(text), original_toast(text, *a, **k))[1])
        width = timeline.area.get_width(); y = LANE_TOP + HEADER + 10
        at = lambda frame: PAD + (frame + .5) / timeline._total * (width - 2 * PAD)
        # Timeline modes live in its toolbar; Select is the default (the plain arrow).
        assert window._timeline_tool in (None, 'select') and timeline.modes['select'].get_active()
        # Blade: the razor cursor; a click cuts there without moving the playhead or the viewer tool.
        timeline.modes['blade'].set_active(True); settle()
        assert window._timeline_tool == 'blade' and timeline.area.get_cursor() is cursor('blade')
        assert window.framing_tool.get_active_id() == 'pan_zoom'
        before = timeline.position
        timeline._begin(None, at(10), y); timeline._end(None, 0, 0); settle(); wait_preview(window)
        assert window._settings().trim_splits == (10,), toasts
        assert timeline.position == before
        timeline._begin(None, at(20), y); timeline._end(None, 0, 0); settle(); wait_preview(window)
        assert window._settings().trim_splits == (10, 20)
        timeline.seek(25); settle(); wait_preview(window)
        window._window_key(None, Gdk.KEY_b, 0, Gdk.ModifierType.CONTROL_MASK); settle()   # Ctrl+B at the playhead
        assert window._settings().trim_splits == (10, 20, 25)
        # Select (A): click the middle piece, Delete removes it and the clip closes up.
        window._window_key(None, Gdk.KEY_a, 0, 0); settle()
        assert window._timeline_tool == 'select' and timeline.modes['select'].get_active()
        timeline._begin(None, at(15), y); timeline._end(None, 0, 0); settle(); wait_preview(window)
        assert timeline.selected == (window.active_ref, 10)
        assert timeline._key(None, Gdk.KEY_Delete, 0, 0); settle(); wait_preview(window)
        settings = window._settings()
        assert settings.trim_cuts == ((10, 20),) and settings.trim_splits == (25,) and timeline.selected is None
        assert timeline.timeline.output_frames == 20
        # Trim (T): on the cut point the cursor is Roll; dragging it keeps the length and moves the cut.
        window._window_key(None, Gdk.KEY_t, 0, 0); settle(); wait_preview(window)
        timeline._hover(None, None, None)   # the compositor's pointer may sit over a clip; hover off it
        assert window._timeline_tool == 'trim' and timeline.area.get_cursor() is cursor('trim')
        edges = timeline._clip_edges(timeline.layout[0], width)   # In, cut at output 10, split at output 15, Out
        timeline._hover(None, edges[1], y); assert timeline.area.get_cursor() is cursor('roll')
        timeline._hover(None, edges[1] - 8, y); assert timeline.area.get_cursor() is cursor('ripple-out')
        timeline._hover(None, edges[1] + 8, y); assert timeline.area.get_cursor() is cursor('ripple-in')
        step = (width - 2 * PAD) / timeline._total
        timeline._begin(None, edges[1], y); timeline._scrub(None, 2 * step, 0); timeline._end(None, 2 * step, 0)
        settle(); wait_preview(window)
        assert window._settings().trim_cuts == ((12, 22),) and timeline.timeline.output_frames == 20
        # Ripple the outgoing side back: the left piece ends earlier and the clip gets shorter.
        edges = timeline._clip_edges(timeline.layout[0], width)
        timeline._begin(None, edges[1] - 8, y); timeline._scrub(None, -3 * step, 0); timeline._end(None, -3 * step, 0)
        settle(); wait_preview(window)
        assert window._settings().trim_cuts == ((9, 22),) and timeline.timeline.output_frames == 17
        # The trim view shows the frames either side of the edit while dragging, and goes away after.
        edges = timeline._clip_edges(timeline.layout[0], width)
        timeline._begin(None, edges[1], y)
        assert window.trim_view.get_visible() and [p.title for p in window.trim_view._panes] == ['Outgoing · out', 'Incoming · in']
        assert window.trim_view._panes[0].caption.startswith('Frame 9 ') and window.trim_view._panes[1].caption.startswith('Frame 23 ')
        timeline._scrub(None, step, 0); settle()
        assert window.trim_view._panes[0].caption.startswith('Frame 10 ') and window.trim_view._panes[1].caption.startswith('Frame 24 ')
        assert _until_texture(window, settle)  # a proxy or the background decode fills both panes
        timeline._end(None, -0.0, 0); settle(); wait_preview(window)
        assert not window.trim_view.get_visible() and window._settings().trim_cuts == ((9, 22),)
        # Over a piece, Trim slips (the content moves inside it); over its bottom band it slides.
        edges = timeline._clip_edges(timeline.layout[0], width)   # pieces [0,9) [22,25) [25,30)
        middle = (edges[1] + edges[2]) / 2
        timeline._hover(None, middle, y); assert timeline.area.get_cursor() is cursor('slip')
        bottom = timeline.area.get_height() - 8
        timeline._hover(None, middle, bottom); assert timeline.area.get_cursor() is cursor('slide')
        timeline._begin(None, middle, y)
        assert [p.title for p in window.trim_view._panes] == ['Piece · first', 'Piece · last']
        timeline._scrub(None, step, 0); timeline._end(None, step, 0); settle(); wait_preview(window)
        settings = window._settings()   # dragging right shows earlier frames; the length stays
        assert settings.trim_cuts == ((9, 21), (24, 25)) and timeline.timeline.output_frames == 17
        edges = timeline._clip_edges(timeline.layout[0], width)
        timeline._begin(None, (edges[1] + edges[2]) / 2, bottom)
        assert len(window.trim_view._panes) == 4
        timeline._scrub(None, step, 0); timeline._end(None, step, 0); settle(); wait_preview(window)
        assert window._settings().trim_cuts == ((10, 21), (24, 26)) and timeline.timeline.output_frames == 17
        # Up/Down and the transport buttons go to the start/end of the section under the playhead, then on.
        assert timeline.sections() == [(0, 9), (10, 12), (13, 16)]
        timeline.seek(11); settle(); wait_preview(window)
        moves = []
        for go in (timeline.to_section_start, timeline.to_section_start, timeline.to_section_end, timeline.to_section_end):
            go(); settle(); wait_preview(window); moves.append(timeline.position)
        assert moves == [10, 0, 9, 12]
        window._window_key(None, Gdk.KEY_Down, 0, 0); settle(); wait_preview(window)
        assert timeline.position == 16
        window._window_key(None, Gdk.KEY_Down, 0, 0); settle(); assert timeline.position == 16   # the last section's end
        window.section_buttons[0].emit('clicked'); settle(); wait_preview(window)
        assert timeline.position == 13 and window.section_buttons[0].get_mapped()
        # Markers (M) sit on source frames; Shift+Up/Down go between them; M on a marker removes it.
        timeline.seek(12); settle(); wait_preview(window)
        marked = window._playhead_source()[1]
        window._window_key(None, Gdk.KEY_m, 0, 0); settle()
        assert window._project_from_ui().markers_for(window.active_ref) == (marked,) and timeline.markers() == [12]
        assert timeline.marker_button.has_css_class('on-marker')   # lit while the playhead is on a marker
        timeline.seek(3); settle(); wait_preview(window)
        assert not timeline.marker_button.has_css_class('on-marker')
        timeline.marker_button.emit('clicked'); settle()
        assert timeline.markers() == [3, 12]
        timeline.seek(8); settle(); wait_preview(window)
        window._window_key(None, Gdk.KEY_Down, 0, Gdk.ModifierType.SHIFT_MASK); settle(); wait_preview(window)
        assert timeline.position == 12
        window._window_key(None, Gdk.KEY_Up, 0, Gdk.ModifierType.SHIFT_MASK); settle(); wait_preview(window)
        assert timeline.position == 3
        window._window_key(None, Gdk.KEY_m, 0, 0); settle()
        assert timeline.markers() == [12]
        # Snapping (on by default): a Roll lands exactly on the marker and the snap point is highlighted.
        edges, step = timeline._clip_edges(timeline.layout[0], width), (width - 2 * PAD) / timeline._total
        timeline._begin(None, edges[1], y); timeline._scrub(None, 2 * step - 3, 0)
        assert timeline._snap_frame == 12
        timeline._end(None, 2 * step - 3, 0); settle(); wait_preview(window)
        assert window._settings().trim_cuts == ((12, 23), (24, 26)) and timeline._snap_frame is None
        assert timeline.markers() == [12]   # the marker stays on its picture
        # The Blade snaps to it too; N turns snapping off.
        timeline.modes['blade'].set_active(True); settle()
        mx = timeline._x(12, width)
        timeline._hover(None, mx + 4, y); assert timeline._snap_frame == 12 and timeline._hover_x == mx
        assert timeline.snap_button.get_icon_name() == 'tm-snap-symbolic'
        window._window_key(None, Gdk.KEY_n, 0, 0); settle(); assert not timeline.snap_button.get_active()
        assert timeline.snap_button.get_icon_name() == 'tm-snap-off-symbolic'
        timeline._hover(None, mx + 4, y); assert timeline._snap_frame is None
        timeline._hover(None, None, None)
    finally:
        window._stop_background_work(); window.destroy(); settle()
