"""Processed inspection, generation cancellation and current-tick continuity on a real GTK surface."""
import time
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio
from timelapse_maker.viewer import viewport, visible_tiles
from test_m3_viewer import image_sequence, snapshot, until
from test_relink_ui import window_for_test, settle
from test_workspace import wait_preview, confirm_import


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


@pytest.fixture
def editor(tmp_path, monkeypatch):
    # Viewer preferences and shortcut bindings survive window close. Each walkthrough starts clean.
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    folder = image_sequence(tmp_path)
    for i in range(2, 6):
        (folder / f'A{i:03}.png').hardlink_to(folder / 'A001.png')
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache' / 'preview')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(window)
        confirm_import(window)
        window._set_crop((200, 200, 1200, 700))
        window._commit_project_from_ui()
        window.timeline_editor.seek(3)
        wait_preview(window)
        # Proxy reads have their own queue. A retained frame cannot serve as this photo's reference.
        until(lambda: window._shown_path == window._preview_path == window._preview_sequence().frames[3])
        yield window
    finally:
        window._stop_background_work()
        window.destroy()
        settle()


def ready(w):
    proof = w.proof
    try:
        until(lambda: proof.status.startswith(('Ready', 'Preview failed')) and proof.runner is None
              and proof.key is not None and proof.key[3] == w._preview_index and bool(proof.images), 15)
    except AssertionError:
        pytest.fail(f"{proof.status} ({proof.detail}), running={proof.runner}, timer={proof.timer}")
    assert proof.key[0].get_mapped()


def test_hidden_details_wait_for_media_and_show_only_current_photo(editor, monkeypatch):
    w = editor
    before = getattr(w, '_shown_metadata', None)
    current = dict(w._preview_metadata or {}, camera='Current photo')
    w._scrub_metadata_done(w._still_generation, w._preview_path, 42, current)
    assert w._preview_metadata == current and getattr(w, '_shown_metadata', None) == before
    # Moving from the output clock to originals may require a new read of this photo.
    monkeypatch.setattr('timelapse_maker.app.inspect_file', lambda *_args, **_kwargs: dict(current))
    w.tabs['Sequences'].set_active(True)
    until(lambda: w._shown_metadata == current)
    w._scrub_metadata_done(w._still_generation - 1, w._preview_path, 55, {'camera': 'Old photo'})
    assert w._shown_metadata == current


def test_reference_freezes_verified_pixels_or_labels_a_quick_frame(editor):
    w = editor
    w._rail_tool('transform')
    w.proof.select('Accurate')
    ready(w)
    w.view_modes['reference'].set_active(True)
    assert w._reference_active()
    processed = w._reference
    assert processed.label.endswith(' · Processed')
    assert processed.texture is w.proof.images[0][1]
    assert processed.size == (1200, 700)
    assert not processed.settings.crop_enabled  # The verified pixels are already cropped.

    w.view_modes['split'].set_active(True)
    w.proof.select('Interactive')
    w.view_modes['reference'].set_active(True)
    quick = w._reference
    assert quick.label.endswith(' · Quick')
    assert quick.texture is w._current_texture() and quick.texture is not processed.texture
    assert quick.size == w._preview_size and quick.settings.crop_enabled


def test_crop_actual_pixels_and_deliver_share_the_output_tick(editor, tmp_path):
    w = editor
    revision = w.history.revision
    w.proof.select("1:1")
    ready(w)
    assert w.proof.key[5] == 'Through Crop'
    assert w.proof.key[3] == 3 and w._preview_index == 3
    assert 1 <= len(w.proof.images) <= 4
    for i, ((x, _, width, height), image) in enumerate(w.proof.images):
        assert (image.get_width(), image.get_height()) == (width, height)
        path = tmp_path / f'result-{i}.png'
        assert image.save_to_png(str(path))
        decoded = GdkPixbuf.Pixbuf.new_from_file(str(path))
        values = decoded.get_pixels()
        for column in range(min(20, width)):
            value = values[(height // 2) * decoded.get_rowstride() + column * decoded.get_n_channels()]
            assert value >= 254 if (x + column) % 2 else value <= 1
    w.proof.select("Accurate")
    w.proof.set_final(True)
    ready(w)
    assert w.proof.key[5] == "Final result" and w.proof.images[0][0] is None
    snapshot(w, tmp_path / 'proof-edit.png')
    assert w.history.revision == revision
    w.tabs['Export'].set_active(True)
    ready(w)
    assert w._preview_index == 3
    assert w.proof.key[0] is w.export_preview and w.proof.key[5] == 'Final result'
    label, _, choices, _ = next(group for group in w.proof.buttons if group[0].get_mapped())
    assert label.get_text() == "Ready · Final result" and choices["Accurate"].get_active()
    assert w.export_context.get_text() == '1 sequence · 1 output file'
    assert w.timeline_editor.status.get_text() == '1 of 1 sequence included'
    snapshot(w, tmp_path / 'proof-deliver.png')
    choices["Interactive"].set_active(True)
    until(lambda: label.get_text() == "Interactive · Final result")
    assert w.proof.quality == "Interactive" and w.history.revision == revision


def test_result_inspection_follows_deliver_timing_and_edit_with_zoom_and_keyboard_pan(editor, tmp_path):
    w = editor
    revision = w.history.revision
    w.proof.select('1:1')
    ready(w)
    w._viewer_pan_begin(w.output_area)
    w._viewer_pan(w.output_area, -60, -35)
    result = viewport(w, w.output_area)
    assert result.center_x > .5 and result.center_y > .5

    def check(area):
        wait_preview(w)
        ready(w)
        assert w.proof.key[0] is area and w.proof.key[3] == w._preview_index == 3
        assert w.proof.quality == '1:1' and all(group[2]['1:1'].get_active() for group in w.proof.buttons)
        assert area.view_label.get_mapped() and area.view_label.get_text() == '100%'
        assert viewport(w, area) is result
        width, height = area.get_width(), area.get_height()
        canvas = w._viewer_bounds(area)
        geometry = w._viewer_geometry(area, width, height, *canvas)
        assert geometry[2] == 1
        assert tuple(region for region, _image in w.proof.images) == visible_tiles(width, height, *canvas, geometry)

    w.tabs['Export'].set_active(True)
    check(w.export_preview)
    assert w._window_key(None, Gdk.KEY_4, 0, Gdk.ModifierType.CONTROL_MASK)
    assert w.get_focus() is w.timeline_editor.area
    assert w._window_key(None, Gdk.KEY_2, 0, Gdk.ModifierType.CONTROL_MASK)
    assert w._shortcuts.context() == ('viewer', w.export_preview)
    center = result.center_x
    assert w._window_key(None, Gdk.KEY_Right, 0, 0)
    assert result.center_x > center
    check(w.export_preview)
    snapshot(w, tmp_path / 'deliver-one-to-one.png')
    assert w._select_edit_tool('retime')
    check(w.preview_area)
    assert w._select_edit_tool('crop')
    check(w.output_area)
    assert viewport(w, w.preview_area).scale == 0
    assert w._shortcuts.activate('zoom-out', ('viewer', w.output_area))
    ready(w)
    assert result.scale < 1 and w.proof.quality == 'Accurate' and w.proof.images[0][0] is None
    w.tabs['Export'].set_active(True)
    until(w.export_preview.get_mapped)
    assert w._shortcuts.activate('actual', ('window', None))
    check(w.export_preview)
    assert w._shortcuts.activate('fit', ('window', None))
    ready(w)
    assert w.export_preview.view_label.get_text() == 'Fit' and w.proof.images[0][0] is None
    assert w.history.revision == revision


def test_painted_detail_retains_single_pixel_stripes_and_no_op_gestures_keep_the_result(editor, tmp_path):
    import base64
    from timelapse_maker.gui_control import GuiControl
    w, area = editor, editor.output_area
    gui = GuiControl(w)
    ready(w)
    generation = w.proof.generation
    w._viewer_pan_begin(area)
    w._viewer_pan(area, 60, 0)
    w._viewer_zoom(area, 'fit')
    assert w.proof.generation == generation and w.proof.images
    for action, scale in (('actual', 1), (2, 2)):
        w._viewer_zoom(area, action)
        w._viewer_pan_begin(area)
        w._viewer_pan(area, 12.5, 0)
        ready(w)
        settle()
        capture = gui._capture('output')
        assert (capture['width'], capture['height']) == (area.get_width(), area.get_height())
        path = tmp_path / f'detail-{scale}x.png'
        path.write_bytes(base64.b64decode(capture['png_base64']))
        image = GdkPixbuf.Pixbuf.new_from_file(str(path))
        row = image.get_height() // 2 * image.get_rowstride()
        start = image.get_width() // 2 - 20
        pixels = image.get_pixels()
        stripe = [pixels[row + x * image.get_n_channels()] for x in range(start, start + 40)]
        assert all(abs(a - b) >= 240 for a, b in zip(stripe, stripe[scale:])), stripe
    w._viewer_pan_begin(area)
    w._viewer_pan(area, 9999, 0)
    ready(w)
    generation = w.proof.generation
    w._viewer_pan(area, 11000, 0)
    assert w.proof.generation == generation and w.proof.images


def test_timing_information_uses_output_geometry_and_project_rate_while_paused(editor, monkeypatch):
    labels = []
    monkeypatch.setattr(editor, '_draw_overlay', lambda ctx, width, text: labels.append(text))
    assert editor._rail_tool('crop')
    assert editor._rail_tool('retime')
    until(lambda: labels)
    assert not editor._playing and not editor._draw_crop
    assert labels[-1] == '1200 × 700 · 24 fps'
    editor.draw_crop_button.emit('clicked')
    assert editor.inspector.active == 'crop' and editor._draw_crop


def test_hidden_handles_cannot_change_warp_or_transform_during_inspection(editor):
    w = editor
    assert w._select_edit_tool('warp')
    w.warp_editor.enabled.set_active(True)
    w.warp_editor.show.set_active(True)
    settle()
    wait_preview(w)
    w.proof.select('1:1')
    revision = w.history.revision
    for mode in ('final', 'before', 'slot'):
        if mode == 'final':
            w.proof.set_final(True)
        elif mode == 'before':
            w.proof.set_final(False)
            w.compare_button.set_active(True)
        else:
            w.compare_button.set_active(False)
            w.tool_settings.command('settings-store-a')
            w.tool_settings.command('settings-preview-a')
            assert w.tool_settings.mode == 'A'
        output = viewport(w, w.output_area)
        x = output.center_x
        assert w._viewer_key(w.output_area, Gdk.KEY_Right)
        assert output.center_x > x and not w._settings().warp_points
        assert w.history.revision == revision
    click = SimpleNamespace(get_widget=lambda: w.output_area, get_current_button=lambda: Gdk.BUTTON_MIDDLE)
    w.tool_settings._return_to_edit(click)
    assert w.tool_settings.mode == 'A'
    w.tool_settings.stop()
    assert w._viewer_key(w.output_area, Gdk.KEY_Right)
    assert w._settings().warp_points and w.history.revision == revision + 1

    assert w._select_edit_tool('transform')
    w.transform_editor.enabled.set_active(True)
    settle()
    wait_preview(w)
    revision, values = w.history.revision, w._settings()
    ctrl = SimpleNamespace(get_current_event_state=lambda: Gdk.ModifierType.CONTROL_MASK)
    for final in (True, False):
        w.proof.set_final(final)
        w.compare_button.set_active(not final)
        assert w._transform_scroll(ctrl, 0, -1)
        assert w._transform_drag(None, 120, 120, 'begin')
        assert getattr(w, '_transform_start', None) is None
        assert w._settings() == values and w.history.revision == revision
    w.compare_button.set_active(False)
    assert w._transform_scroll(ctrl, 0, -1)
    assert w._settings().transform_zoom != values.transform_zoom


def test_before_zoom_uses_the_tool_input_canvas_even_when_final_is_selected(editor):
    w = editor
    w.proof.set_final(True)
    assert w._viewer_bounds(w.output_area) == (1200, 700)
    w.compare_button.set_active(True)
    assert w._viewer_bounds(w.output_area) == w._preview_size
    w.compare_button.set_active(False)
    assert w._viewer_bounds(w.output_area) == (1200, 700)


def test_reference_never_captures_a_previous_photo_or_survives_a_new_project(editor, monkeypatch):
    w = editor
    assert w._select_edit_tool('transform')
    settle()
    wait_preview(w)
    with monkeypatch.context() as patch:
        patch.setattr(w, '_shown_path', w._preview_sequence().frames[0])
        assert w._shown_path != w._preview_path
        assert not w._set_reference() and w._reference is None
    w.view_modes['reference'].set_active(True)
    assert w._reference_active()
    w._reset_project()
    assert w._reference is None and not w._reference_active()
    assert 'reference' not in w._remembered_views.values() and w._preferred_view != 'reference'


def test_accurate_revisit_validates_temporal_neighbours_and_explicit_retry(editor, monkeypatch):
    from dataclasses import replace
    import os
    from timelapse_maker import app, proof
    w = editor
    original = proof.frame_preview
    calls = []

    def render(project, *args, **kwargs):
        calls.append((kwargs['output_frame'], project.settings.temporal_effects))
        return original(project, *args, **kwargs)

    monkeypatch.setattr(proof, 'frame_preview', render)
    effects = (('average', 3, 1.),)
    w._set_timing_settings(replace(w._settings(), temporal_effects=effects))
    w.proof.select("Accurate")
    w.proof.set_final(True)
    ready(w)
    tick = w._preview_index
    assert calls[-1] == (tick, effects)
    n = len(calls)
    # A new request generation may reuse the verified PNG after leaving the tool.
    w.proof.select("Interactive")
    assert w._select_edit_tool('transform')
    wait_preview(w)
    w.proof.select("Accurate")
    ready(w)
    assert w._preview_index == tick and len(calls) == n
    assert app._FINISHED_RAM.bytes == sum(p.get_byte_length() for p in app._FINISHED_RAM.frames.values())
    w.timeline_editor.seek(tick - 1)
    ready(w)
    assert calls[-1] == (tick - 1, effects)
    w.timeline_editor.seek(tick)
    ready(w)
    assert len(calls) == n + 1
    # Replace an adjacent exposure at the same path, size and mtime.
    neighbour = w._preview_sequence().frames[tick - 1]
    incoming = neighbour.with_suffix('.new')
    incoming.write_bytes(neighbour.read_bytes())
    original_stat = neighbour.stat()
    os.utime(incoming, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    incoming.replace(neighbour)
    w.proof.invalidate()
    w.output_area.queue_draw()
    ready(w)
    assert len(calls) == n + 2 and calls[-1] == (tick, effects)
    assert app._FINISHED_RAM.bytes == sum(p.get_byte_length() for p in app._FINISHED_RAM.frames.values())
    w.proof.retry()
    ready(w)
    assert len(calls) == n + 3
    w._release_finished_ram()
    assert not app._FINISHED_RAM.frames and app._FINISHED_RAM.bytes == 0


def test_cancel_retry_never_accepts_an_obsolete_tile(editor, monkeypatch):
    from timelapse_maker import proof
    w = editor
    original = proof.render_proof
    attempts = []
    def slow(*args):
        attempts.append(args[2])
        if len(attempts) == 1:
            time.sleep(.15)
            raise ValueError('obsolete tile')
        return original(*args)
    monkeypatch.setattr(proof, 'render_proof', slow)
    w.proof.select("Accurate")
    until(lambda: bool(attempts))
    w.proof.cancel()
    until(lambda: w.proof.runner is None)
    assert w.proof.status == 'Preview cancelled' and not w.proof.images
    assert all(not cancel.get_sensitive() for _, _, _, cancel in w.proof.buttons)
    w.timeline_editor.seek(1)
    w.proof.retry()
    ready(w)
    assert attempts[-1] == w._preview_index == 1
    assert 'obsolete' not in w.proof.detail
    original_edit = w.history.current
    w.proof.select('Interactive')
    until(lambda: w.proof.status.startswith('Interactive'))
    assert w.history.current == original_edit and not w.proof.images


def test_recipe_failure_explains_retry_and_cannot_replace_a_newer_result(editor, monkeypatch):
    from timelapse_maker import native
    w = editor
    original = native.finished_window_recipe
    def fail(*args, **kwargs):
        raise ValueError('Check the motion area')
    monkeypatch.setattr(native, 'finished_window_recipe', fail)
    w.proof.retry()
    until(lambda: getattr(w, '_finished_error', None) == 'Check the motion area')
    old = w._finished_memo
    w._finished_frame(w._settings())
    assert w._render_note_reason == 'Check the motion area'
    assert 'Retry preview' in w._render_note_text
    monkeypatch.setattr(native, 'finished_window_recipe', original)
    w.proof.retry()
    until(lambda: w._finished_memo and w._finished_memo[2])
    w._finished_recipe_done(old[0], None, None, None, 'Stale analysis')
    assert w._finished_error is None
    ready(w)
    assert w._render_note_reason is None


def test_preview_failure_has_remedy_and_is_scoped_to_its_target(editor, monkeypatch):
    from timelapse_maker import proof
    w = editor
    original = proof.render_proof
    def fail(*args):
        raise ValueError('Temporary preview failure')
    monkeypatch.setattr(proof, 'render_proof', fail)
    w.proof.select("Accurate")
    until(lambda: 'Temporary preview failure' in w.proof.detail)
    assert w.preview_pixbuf is not None
    monkeypatch.setattr(proof, 'render_proof', original)
    w.proof.retry()
    ready(w)
    assert 'Temporary preview failure' not in w.proof.detail
