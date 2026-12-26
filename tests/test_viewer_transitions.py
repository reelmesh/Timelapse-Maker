"""Exercise viewer transitions without a display, decoder or cache worker."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker import app
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.operations import ProjectSession
from timelapse_maker.pan_zoom_ui import PanZoomEditor
from timelapse_maker.project import PanZoom
from timelapse_maker.timeline_ui import TimelineEditor
from timelapse_maker.tool_settings_ui import ToolSettings
from test_app import Widget
from test_workflow_timeline_revision import editor_factory


def _bind(window, *names):
    for name in names:
        setattr(window, name, getattr(app.MainWindow, name).__get__(window))


def _ignore(*_):
    pass


@pytest.fixture
def second_clip(editor_factory):
    editor, _ = editor_factory(False)
    w, second = editor.owner, editor.timeline.spans[1]
    saved = w._project_from_ui()
    w.history = ProjectSession(saved)
    w.history.sequences = tuple(w.sequences)
    w._toast = _ignore
    assert editor.seek(second.start_frame + 2)
    assert w.active_ref == second.reference != saved.active_sequence
    return w, second


@pytest.fixture
def second_clip_drag(second_clip):
    w, second = second_clip
    w._drag = object()  # A crop gesture is still a draft, not an undo step.
    for name in ("pan_zoom", "straighten", "warp", "transform", "deflicker"):
        setattr(w, name + "_editor", SimpleNamespace(_drag=None))
    w.stabilize_editor = SimpleNamespace(tracking=SimpleNamespace())
    return w, second


@pytest.mark.parametrize("new_revision", [False, True])
def test_cancel_after_cross_clip_seek_keeps_the_selected_edit_and_tick(second_clip_drag, new_revision):
    w, second = second_clip_drag
    if new_revision:
        w.history.commit(replace(w.history.current, notes="Latest notes"))
    current = w.history.current
    assert ToolSettings.cancel_drag(SimpleNamespace(window=w))
    assert w._drag is None and w.history.current is current
    assert w.active_ref == second.reference and w._preview_index == 2
    assert w._project_from_ui() == replace(current, active_sequence=second.reference)


def test_cancel_cannot_reselect_an_edit_removed_from_the_project(second_clip_drag):
    w, second = second_clip_drag
    current = w.history.current
    updated = current.with_included(second.reference, False)
    w.history.commit(updated)
    assert ToolSettings.cancel_drag(SimpleNamespace(window=w))
    assert w._project_from_ui() == updated
    assert w.active_ref == current.active_sequence


def test_late_gesture_cancel_cannot_override_a_replacement(second_clip_drag):
    w, _ = second_clip_drag
    controls = SimpleNamespace(window=w)
    # MainWindow._apply_project invalidates the gesture before restoring the new selection.
    assert ToolSettings.cancel_drag(controls, discard=True)
    replacement = replace(w.history.current, notes="New project")
    w.history = ProjectSession(replacement)
    w._apply_project(replacement)
    applied = w._project_from_ui()
    assert not ToolSettings.cancel_drag(controls)
    assert w._project_from_ui() is applied is replacement


@pytest.mark.parametrize("event", ["preset", "invalid entry", "discard pending input"])
def test_refreshing_the_editor_does_not_restore_the_previous_selection(second_clip, event):
    w, second = second_clip
    before = w.history.current
    if event == "preset":
        w.preview_pixbuf, w._preview_size = object(), (160, 96)
        w.crop_preset_editor = Widget()
        app.MainWindow._apply_crop_preset(w, "Square · 1:1")
        assert w.history.current.settings_for(second.reference).crop_width == 96
        assert not w.history.current.settings_for(before.active_sequence).crop_enabled
    elif event == "invalid entry":
        w._applying_project, w._crop_ratio = False, (1, 1)
        w.crop_enabled, w.crop_width = Widget(True), Widget("")
        assert not app.MainWindow._crop_numeric(w, "width")
        assert w.history.current is before
    else:
        w.pan_zoom_editor = SimpleNamespace(pending={"width"})
        app.MainWindow._undo_project(w)
        assert w.history.current is before
    assert w.active_ref == second.reference and w._preview_index == 2
    assert w._project_from_ui() == replace(w.history.current, active_sequence=second.reference)


def test_swap_endpoints_selects_the_correct_box_on_the_newly_viewed_edit(second_clip):
    w, second = second_clip
    first = w.history.current.active_sequence
    start, end = (0, 0, 160, 96), (20, 12, 120, 72)
    w.history.set_pan_zoom(second.reference, PanZoom(True, start, end))
    selected = []
    editor = SimpleNamespace(owner=w, selected="start", finish_entry=lambda: True,
                             select=lambda name: selected.append((name, w.active_ref)))
    PanZoomEditor._swap(editor)
    assert selected == [("start", second.reference)]
    assert not w.history.current.settings_for(first).pan_zoom_enabled
    assert PanZoom.of(w._project_from_ui().settings_for(second.reference)) == PanZoom(True, end, start)


@pytest.mark.parametrize(("before", "after", "playing"), [
    ("retime", "ramp", True), ("ramp", "color_drift", False), ("denoise", "retime", True),
])
def test_switch_within_retime_view_pauses_even_without_a_toggle_signal(before, after, playing):
    # These four tools share one active Gtk.ToggleButton. Re-selecting it emits no toggled signal.
    w = SimpleNamespace(
        workspace=SimpleNamespace(get_visible_child_name=lambda: "Timing"),
        tabs={"Timing": Widget(True), "Framing": Widget(False)}, inspector=SimpleNamespace(active=before),
        trim_tool=Widget(False), retime_tool=Widget(True), deflicker_tool=Widget(False),
        _cleanup_tool=None if before == "retime" else before, play_button=Widget(playing),
        trim_editor=Widget(), viewer=Widget(), source_heading=Widget(), _set_play_all=_ignore,
        _finish_crop_entry=lambda: True, _interactive_motion=_ignore, _update_preview=_ignore,
    )
    w._sync_edit_tool = lambda: setattr(w.inspector, "active", w._cleanup_tool or "retime")
    w.trim_editor.cancel = _ignore
    editor = w.timeline_editor = SimpleNamespace(owner=w, _resuming=False, cancel_buffer=Widget(),
                                              _resume=None if playing else object())
    editor.cancel_resume = TimelineEditor.cancel_resume.__get__(editor)
    _bind(w, "_select_edit_tool", "_show_timing_tool")
    assert w._select_edit_tool(after)
    assert w.inspector.active == after and w.retime_tool.get_active()
    assert not w.play_button.get_active() and editor._resume is None


@pytest.mark.parametrize("change", ["exposure", "spots", "other edit"])
def test_same_photo_cannot_stand_in_for_different_corrections(tmp_path, change):
    """A failed reload can retain an identical still, never an old recipe of the same file."""
    photo = tmp_path / "A001.png"
    clip = Sequence(tmp_path, "A", ".png", 1, 3, (photo,))
    settings = RenderSettings(deflicker_enabled=True, spots_enabled=True, spots=((30., 40., 4.),))
    exposure = object() if change == "exposure" else None
    w = SimpleNamespace(
        tabs={"Timing": SimpleNamespace(get_active=lambda: exposure is not None),
              "Framing": SimpleNamespace(get_active=lambda: exposure is None)},
        deflicker_editor=SimpleNamespace(sync_region=_ignore, _result_key=("measured",)),
        _current_exposure=lambda: exposure, _still_spots=settings.spots,
        _preview_sig=None, _preview_timing=None, _preview_path=None, _preview_index=0,
        _shown_path=None, _shown_revision=None, preview_pixbuf=None, _still_generation=0,
        _still_runner=None, _playback_cache=None, play_button=SimpleNamespace(set_active=_ignore),
        _show_scrub_frame=lambda path: False, _start_still_preview=_ignore, _clear_playback=_ignore,
        _update_preview=_ignore, _refresh_control_sensitivity=_ignore, _show_metadata=_ignore,
    )
    _bind(w, "_resolve_preview", "_request_still_preview", "_cancel_still_preview", "_still_preview_done")
    w._resolve_preview(clip, settings)
    w._request_still_preview(photo)
    old, stat = object(), ("same file", 123)
    w._still_preview_done(w._still_generation, old, (160, 96), None, revision=stat)
    assert w.preview_pixbuf is old and w._shown_path == photo

    if change == "exposure":  # Timing's baked-in exposure must not appear on Framing's input.
        exposure = None
    elif change == "spots":
        settings = replace(settings, spots=((90., 40., 5.),))
        w._still_spots = settings.spots
    else:
        clip = replace(clip, instance_id="second")
    w._resolve_preview(clip, settings)
    w._request_still_preview(photo)
    assert w.preview_pixbuf is not old or w._shown_path != photo
    w._still_preview_done(w._still_generation, None, None, "decode failed", revision=stat)
    assert w._still_error and w.preview_pixbuf is None and w._shown_path is None


def test_cache_root_change_recovers_after_effects_cache_failed(monkeypatch):
    """A cache creation failure belongs to the old location, not the next one."""
    values = {"cache-roots": ["new"], "show-hardware-meters": False}
    monkeypatch.setattr(app, "read_preferences", lambda settings: {"values": values})
    monkeypatch.setattr(app, "_FINISHED_RAM", SimpleNamespace(cap=1))

    def failed_root():
        raise OSError("old cache disappeared")

    w = SimpleNamespace(
        settings_store=None, _runtime={"cache-roots": ["old"]}, _render_roots=failed_root,
        _clear_playback=_ignore, _release_finished_ram=_ignore, _schedule_fill=_ignore,
        interface_scale=SimpleNamespace(apply=_ignore), _effective_scale=lambda scale: scale,
        remove_css_class=_ignore, _toolbar_buttons=[], _update_brand=_ignore,
        monitor_label=SimpleNamespace(set_visible=_ignore),
        guide_thirds=None, guide_safe=None, _redraw_viewers=_ignore,
    )
    _bind(w, "_finished_manager", "_discard_scrub_cache", "_discard_finished_cache",
          "_cancel_finished_recipe", "_update_proxy_power", "_refresh_preferences")
    assert w._finished_manager() is None
    assert w._finished_failed and "old cache" in w._finished_error
    w._refresh_preferences()
    assert not w._finished_failed and w._finished_error is None


@pytest.mark.parametrize("unavailable", [False, True])
def test_empty_or_unavailable_preview_cache_does_not_abandon_the_current_frame(tmp_path, monkeypatch, unavailable):
    def detach(root):
        if unavailable:
            raise OSError("unavailable")
        return None  # The cache was already empty.

    monkeypatch.setattr(app, "detach_local_cache", detach)
    photo = tmp_path / "A001.png"
    w = SimpleNamespace(
        _rendering=False, _preview_path=photo, _shown_path=photo, _still_generation=0, _still_runner=None,
        _preview_cache_root=lambda: tmp_path, _clear_playback=_ignore, _cancel_detail=_ignore,
        deflicker_editor=SimpleNamespace(cancel=lambda clear: None), trim_editor=SimpleNamespace(cancel=_ignore),
        _update_preview=lambda: setattr(w, "_preview_path", photo), _toast=_ignore,
    )
    _bind(w, "_cancel_still_preview", "clear_preview_cache")
    w.clear_preview_cache()
    assert w._preview_path == photo
