"""Actual M5 timeline acceptance; only run in the primary guarded Wayland queue."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, GLib
from timelapse_maker.project import SequenceRef, load_project
from test_m3_viewer import snapshot, until
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded Wayland/GTK runtime')


def ready_preview(window):
    if window._wants_exposure():
        until(lambda: window.deflicker_editor.ready, seconds=20)
    wait_preview(window)


def open_two_clips(window, tmp_path, deflicker=False):
    source = tmp_path / 'photos'; source.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    for prefix, colors in [('A', (0xe02020ff, 0xe05020ff, 0xe08020ff)),
                           ('B', (0x2040e0ff, 0x2070e0ff, 0x20a0e0ff))]:
        for index, color in enumerate(colors):
            image.fill(color); image.savev(str(source / f'{prefix}{index:03}.png'), 'png', [], [])
    window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); ready_preview(window)
    window._confirm_import(); window._open_in_framing()
    window.tabs['Timing'].set_active(True); window.retime_tool.set_active(True)
    for index in range(2):
        window._pick_clip(index); ready_preview(window)
        window._set_timing_settings(replace(window._settings(), input_fps=3., output_fps=12., hold_seconds=.25,
                                                    deflicker_enabled=deflicker, deflicker_window=3, deflicker_strength=.7))
        ready_preview(window)
    window.sequence_mode.set_active_id('combined'); settle()
    return source


@pytest.mark.parametrize('deflicker', [False, True])
def test_review_range_prioritises_cut_hold_and_wraps_without_an_edit(tmp_path, monkeypatch, deflicker):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        open_two_clips(window, tmp_path, deflicker)
        editor = window.timeline_editor
        editor.seek(0)
        ready_preview(window)
        window._set_timing_settings(replace(window._settings(), trim_cuts=((1, 2),)))
        ready_preview(window)
        first, second = editor.timeline.spans
        assert first.end_frame == 11
        for position in (4, second.start_frame + 4):
            editor.seek(position)
            ready_preview(window)
            window._toggle_marker()
        editor.seek(first.end_frame - 1)
        ready_preview(window)
        project, revision = window.history.current, window.history.revision
        duration = editor.timeline.duration
        window.activate_action('win.loop-markers', None)
        assert editor.review.ticks == range(4, second.start_frame + 5)
        priority = window._scrub_used([(s.reference, s.sequence) for s in editor.timeline.spans])
        assert priority == {first.reference: (2, 2), second.reference: (0, 1)}
        visited = []
        def wrapped():
            assert editor.review is not None
            if editor._resume is None and window._playing and window.preview_pixbuf is not None:
                tick = editor.position
                assert tick in editor.review.ticks
                expected = editor.timeline.locate(tick)
                if window._preview_path == expected.span.sequence.frames[expected.source_index]:
                    if not visited or visited[-1] != tick:
                        visited.append(tick)
            return bool(visited) and visited[-1] == 4 and second.start_frame in visited
        until(wrapped, seconds=15)
        assert any(first.timing.moving_frames <= tick < first.end_frame for tick in visited)
        assert second.start_frame + 4 in visited
        window.play_button.set_active(False)
        editor.cancel_resume()
        ready_preview(window)
        window._step_preview(-1)
        ready_preview(window)
        assert editor.position == second.start_frame + 4
        window._step_preview(1)
        ready_preview(window)
        assert editor.position == 4
        if not deflicker:
            snapshot(window, tmp_path / 'review-loop.png')
        window.activate_action('win.loop-clear', None)
        settle()
        assert editor.review is None and not window._playing and editor._resume is None
        assert window.history.current == project and window.history.revision == revision
        assert editor.timeline.duration == duration
        editor.loop_duration.set_value(1)
        editor.seek(second.end_frame - 1)
        ready_preview(window)
        window.activate_action('win.loop-around', None)
        ticks = editor.review.ticks
        assert ticks == range(second.end_frame - 12, second.end_frame)
        until(lambda: window._playing and editor.position >= ticks.stop - 2)
        until(lambda: window._playing and editor.position == ticks.start)
        editor.seek(0)
        ready_preview(window)
        assert editor.review is None and not window._playing
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def test_timeline_seek_reorder_modes_history_reopen_and_three_size_layout(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    report = {'screenshots': []}
    try:
        open_two_clips(window, tmp_path)
        editor = window.timeline_editor
        timeline = editor.timeline
        assert len(timeline.spans) == 2 and timeline.output_frames == 30
        first, second = timeline.spans
        editor.seek(second.start_frame + 4); ready_preview(window)
        assert window.active_ref == second.reference and window._preview_index == 4
        assert editor.position == second.start_frame + 4
        before, revision = window.history.current, window.history.revision
        for tick in (0, first.timing.moving_frames - 1, first.end_frame - 1,
                     second.start_frame, second.end_frame - 1):
            editor.seek(tick); ready_preview(window)
            expected = timeline.locate(tick)
            assert window.active_ref == expected.span.reference
            assert window._preview_index == expected.local_frame and editor.position == tick
            assert window._preview_path == expected.span.sequence.frames[expected.source_index]
        assert window.history.current == before and window.history.revision == revision
        editor.seek(second.start_frame + 4); ready_preview(window)
        active, local = window.active_ref, window._preview_index
        adjustment = editor.scroll.get_hadjustment()
        anchor_before = editor.position / editor.timeline.output_frames * editor.area.get_width() - adjustment.get_value()
        editor.zoom(4); settle()
        anchor_after = editor.position / editor.timeline.output_frames * editor.area.get_width() - adjustment.get_value()
        assert anchor_after == pytest.approx(anchor_before, abs=2)
        assert adjustment.get_upper() > adjustment.get_page_size()
        assert adjustment.get_lower() <= adjustment.get_value() <= adjustment.get_upper() - adjustment.get_page_size()
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size()); settle()
        assert editor.position == second.start_frame + 4 and window.active_ref == active
        editor.seek(0); ready_preview(window); settle()
        playhead_x = (editor.position + .5) / editor.timeline.output_frames * editor.area.get_width()
        assert adjustment.get_value() <= playhead_x <= adjustment.get_value() + adjustment.get_page_size()
        editor.seek(second.start_frame + 4); ready_preview(window); settle()
        playhead_x = (editor.position + .5) / editor.timeline.output_frames * editor.area.get_width()
        assert adjustment.get_value() <= playhead_x <= adjustment.get_value() + adjustment.get_page_size()
        editor.fit(); settle()
        assert adjustment.get_upper() <= adjustment.get_page_size() + 1
        assert window._preview_index == local and window.history.revision == revision
        editor.move(-1); ready_preview(window)
        assert window.history.revision == revision + 1
        assert window.active_ref == active and window._preview_index == local
        assert editor.timeline.spans[0].reference == active and editor.position == local
        assert window.history.current.settings_for(active) == before.settings_for(active)
        window._undo_project(); ready_preview(window)
        assert editor.timeline.spans[1].reference == active
        window._redo_project(); ready_preview(window)
        assert editor.timeline.spans[0].reference == active
        # Dragging a whole clip title has one undo step and keeps its local playhead.
        prior_order = window.history.current.selected_sequences
        drag_revision = window.history.revision
        width = editor.area.get_width()
        editor._begin(None, width / 4, 39)  # clip title band, below the ruler
        editor._end(None, width / 2, 0); ready_preview(window)
        assert window.history.revision == drag_revision + 1
        assert window.history.current.selected_sequences == tuple(reversed(prior_order))
        assert window.active_ref == active and window._preview_index == local
        window._undo_project(); ready_preview(window)
        assert window.history.current.selected_sequences == prior_order
        editor.seek(4); ready_preview(window)
        for mode in ('separate', 'combined'):
            window.sequence_mode.set_active_id(mode); settle()
            assert window.active_ref == active and window._preview_index == 4
            assert len(editor.timeline.spans) == 2
        held = editor.timeline.spans[0].end_frame - 1
        editor.seek(held); ready_preview(window)
        for tab in ('Framing', 'Timing', 'Sequences', 'Timing'):
            window.tabs[tab].set_active(True); ready_preview(window)
            if tab == 'Framing':
                # Switching to combined mode invalidated the earlier Open in Framing confirmation.
                assert window.workspace.get_visible_child_name() == 'Framing setup'
                assert not window.preview_area.get_mapped()
                window._open_in_framing(); ready_preview(window)
                assert window.workspace.get_visible_child_name() == 'Framing'
            assert window.active_ref == active
            if tab != 'Sequences': assert editor.position == held
            if tab == 'Framing': assert window.viewer.get_mapped() and window.preview_area.get_mapped()
        window.tabs['Sequences'].set_active(True); ready_preview(window)
        window.preview_slider.set_value(0); ready_preview(window)
        window.tabs['Timing'].set_active(True); ready_preview(window)
        assert window._preview_index == 0 and editor.position == 0
        window.tabs['Framing'].set_active(True); window.framing_tool.set_active_id('lens'); ready_preview(window)
        window.lens_editor.amount.set_text('0.12')
        window.tabs['Timing'].set_active(True); ready_preview(window)
        assert window.history.current.settings_for(active).lens_manual_amount == .12
        window.tabs['Framing'].set_active(True); ready_preview(window)
        window.lens_editor.amount.set_text('not a number')
        window.tabs['Timing'].set_active(True); settle()
        assert window.tabs['Framing'].get_active() and window.workspace.get_visible_child_name() == 'Framing'
        assert window.history.current.settings_for(active).lens_manual_amount == .12
        window.tabs['Timing'].set_active(True); ready_preview(window)
        window.retime_tool.set_active(True); ready_preview(window)
        editor.seek(4); ready_preview(window)
        path = tmp_path / 'timeline.tlmaker'; file = Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _: file), None); wait_io(window)
        saved = load_project(path)
        assert saved.selected_sequences == window.history.current.selected_sequences
        window._reset_project()
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None); ready_preview(window)
        assert window.history.current == saved
        window.tabs['Timing'].set_active(True); window.retime_tool.set_active(True); ready_preview(window)
        for name, width, height in [('normal', 1440, 960), ('compact', 1180, 760), ('maximized', 1440, 960)]:
            window.set_default_size(width, height)
            if name == 'maximized': window.maximize()
            settle(); editor.fit(); settle()
            if name != 'maximized':
                assert window.get_width() <= width and window.get_height() <= height
            for tool in (window.trim_tool, window.retime_tool, window.deflicker_tool):
                tool.set_active(True); settle()
                if name != 'maximized':
                    assert window.get_width() <= width and window.get_height() <= height, (name, tool.get_label(), window.get_height())
                assert editor.get_mapped() and editor.area.get_width() > 100 and editor.area.get_height() > 20
                valid, bounds = editor.compute_bounds(window)
                assert valid and bounds.get_y() >= 0
                assert bounds.get_y() + bounds.get_height() <= window.get_height()
                if tool is not window.trim_tool: assert window.play_button.get_mapped()
                if tool is not window.retime_tool:
                    shot = tmp_path / f'timeline-{tool.get_label().lower()}-{name}.png'
                    snapshot(window, shot); report['screenshots'].append(str(shot))
            window.retime_tool.set_active(True); settle()
            shot = tmp_path / f'timeline-{name}.png'; snapshot(window, shot)
            report['screenshots'].append(str(shot))
        report['output_frames'] = editor.timeline.output_frames
    finally:
        window._stop_background_work(); window.destroy(); settle()
        (tmp_path / 'm5-timeline-gui.json').write_text(json.dumps(report, indent=2))


@pytest.mark.parametrize('deflicker', [False, True], ids=['source', 'deflicker'])
@pytest.mark.parametrize('mode', ['separate', 'combined'])
def test_combined_playback_crosses_holds_cuts_and_wraps_without_history_or_cache_leaks(tmp_path, monkeypatch, deflicker, mode):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    cache_root = tmp_path / 'cache'
    monkeypatch.setattr(window, '_preview_cache_root', lambda: cache_root)
    report = {'seen': []}
    try:
        open_two_clips(window, tmp_path, deflicker)
        window.sequence_mode.set_active_id(mode); settle()
        editor = window.timeline_editor
        timeline = editor.timeline
        first, second = timeline.spans
        editor.seek(first.end_frame - 2); ready_preview(window)
        before, revision = window.history.current, window.history.revision
        seen = set(); caches = set()
        window.play_all_button.set_active(True)
        def crossed_and_wrapped():
            if window._playback_cache is not None:
                caches.add(window._playback_cache)
            if window.preview_pixbuf is not None and not window._still_runner and editor._resume is None:
                position = editor.position
                expected = timeline.locate(position)
                if window._preview_path == expected.span.sequence.frames[expected.source_index]:
                    assert window.retime_editor.playhead == expected.source_index
                    seen.add((expected.span.clip_id, expected.local_frame))
                    if deflicker:
                        assert window.deflicker_editor.ready
                        assert window.deflicker_editor.session.key[0] == expected.span.sequence
                    channels = window.preview_pixbuf.get_pixels()[:3]
                    if expected.span.reference.prefix == 'A': assert channels[0] > channels[2]
                    else: assert channels[2] > channels[0]
            return (second.clip_id, 0) in seen and (first.clip_id, 0) in seen
        until(crossed_and_wrapped, seconds=20)
        window.play_button.set_active(False); editor.cancel_resume(); ready_preview(window)
        assert window.history.current == before and window.history.revision == revision
        assert len(caches) >= 2 if deflicker else not caches  # source playback reads proxy media, no playback cache
        assert all(cache is window._playback_cache or cache.fd is None for cache in caches)
        # Pausing during a boundary preparation must not restart playback later.
        editor.seek(first.end_frame - 1); ready_preview(window)
        window.play_all_button.set_active(True)
        until(lambda: editor._resume is not None or window.active_ref == second.reference, seconds=8)
        editor.cancel_resume(); window.play_button.set_active(False)
        settle(); ready_preview(window); settle()
        assert not window._playing and editor._resume is None
        # Export admission remains a hard playback exclusion and never autostarts afterwards.
        window._rendering = True
        window.play_button.set_active(True)
        assert not window._playing
        window._rendering = False
        report['seen'] = sorted(seen)
        report['cache_sessions'] = len(caches)
        window._reset_project()
        until(lambda: window._playback_closing == 0 and all(cache.fd is None for cache in caches))
        assert not window._playing and editor._resume is None
        assert not list((cache_root / 'playback').glob('session-*'))
    finally:
        window._stop_background_work(); window.destroy(); settle()
        (tmp_path / 'm5-playback-gui.json').write_text(json.dumps(report, indent=2))


def test_empty_timeline_clicks_and_checked_selector_preserve_excluded_browsing(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        open_two_clips(window, tmp_path)
        editor = window.timeline_editor
        window.export_selection.unselect_all(); settle()
        assert editor.timeline is None and not window.clip_picker.get_sensitive()
        assert window.preview_pixbuf is None and not window._playing
        before, revision = window.history.current, window.history.revision
        editor._begin(None, 30, 40); editor._end(None, 0, 0); editor.seek(0)
        assert window.history.current == before and window.history.revision == revision
        assert not before.selected_sequences
        window.tabs['Sequences'].set_active(True); ready_preview(window)
        assert window.clip_picker.get_sensitive() and window.clip_choices.get_model().get_n_items() == 2
        window.clip_choices.emit('activate', 0); ready_preview(window)
        assert window.active_ref == SequenceRef.of(window.sequences[0])
        assert not window.history.current.selected_sequences
        window.export_selection.select_item(1, False); settle()
        window.tabs['Timing'].set_active(True); ready_preview(window)
        assert window.clip_choices.get_model().get_n_items() == 1
        window.clip_choices.emit('activate', 0); ready_preview(window)
        assert window.active_ref == SequenceRef.of(window.sequences[1])
        assert window.history.current.selected_sequences == (window.active_ref,)
        revision = window.history.revision
        # The excluded clip stays on the timeline; click the middle of the exported one.
        clip = next(clip for clip in editor.layout if clip.included)
        x = editor._x(clip.start + editor.timeline.output_frames // 2 + .5, editor.area.get_width())
        editor._begin(None, x, 40); editor._end(None, 0, 0); ready_preview(window)
        assert editor.position == editor.timeline.output_frames // 2
        assert window.history.revision == revision
    finally:
        window._stop_background_work(); window.destroy(); settle()
