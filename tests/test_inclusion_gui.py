"""Inclusion: the timeline shows only exported clips; an excluded clip keeps its order slot; guarded runtime."""
import pytest

from timelapse_maker.app import Gdk
from test_m5_gui import open_two_clips, ready_preview
from test_relink_ui import settle, window_for_test
from test_m3_viewer import until


def test_timeline_shows_only_exported_clips_and_excluding_keeps_the_order_slot(tmp_path, monkeypatch):
    if Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        open_two_clips(window, tmp_path)
        editor = window.timeline_editor
        first, second = (clip.reference for clip in editor.layout)
        assert all(clip.included for clip in editor.layout)
        revision = window.history.revision
        # Excluding the first clip: one undo step, it leaves the timeline, editing moves to the exported clip.
        assert window._set_sequence_included(first, False); ready_preview(window)
        project = window.history.current
        assert project.selected_sequences == (second,) and project.display_order == (first, second)
        assert window.history.revision == revision + 1 and window.active_ref == second
        assert [clip.reference for clip in editor.layout] == [second]  # only what the import chose is shown
        assert editor.timeline.output_frames == editor.layout[0].end - editor.layout[0].start
        # The Media review lists only exported sequences; Combined file needs two of them.
        window._page_buttons['Media'].set_active(True); settle(); ready_preview(window)
        assert [window.order_model.get_item(i).ref for i in range(window.order_model.get_n_items())] == [second]
        if not window.sequence_mode.buttons['combined'].get_active():
            assert not window.sequence_mode.buttons['combined'].get_sensitive()
        # Re-including it restores its original place.
        assert window._set_sequence_included(first, True); ready_preview(window)
        window._page_buttons['Edit'].set_active(True); settle(); ready_preview(window)
        assert [clip.reference for clip in editor.layout] == [first, second]
        window._undo_project(); ready_preview(window)
        assert window.history.current.selected_sequences == (second,)
        assert [clip.reference for clip in editor.layout] == [second]
    finally:
        window._stop_background_work(); window.destroy(); settle()
