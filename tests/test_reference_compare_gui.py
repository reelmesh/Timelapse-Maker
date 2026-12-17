"""Reference view mode: a saved Result frame from one clip beside another clip's Result; Wipe is unchanged."""
import pytest

from timelapse_maker.app import Gdk, GdkPixbuf, Gio, GLib
from test_relink_ui import settle, window_for_test
from test_transform_gui import _sample
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def _clips(folder):
    folder.mkdir()
    halves = bytes((230, 30, 30)) * 160 + bytes((30, 30, 230)) * 160   # A: red | blue
    green = bytes((30, 200, 30)) * 320                                   # B: green
    for prefix, row in (('A', halves), ('B', green)):
        image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(row * 200), GdkPixbuf.Colorspace.RGB, False, 8, 320, 200, 960)
        for index in range(4):
            image.savev(str(folder / f'{prefix}{index:03}.png'), 'png', [], [])
    return folder


def test_reference_mode_compares_clips_and_leaves_wipe_alone(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    window._test_capture_path = tmp_path / 'capture.png'
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_clips(tmp_path / 'clips'))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._open_in_framing(); settle(); wait_preview(window)   # confirms the multi-clip setup
        window._window_key(None, Gdk.KEY_x, 0, 0); settle()
        first, second = sorted(window._sequence_indices.values())[:2]
        window._pick_clip(first); settle(); wait_preview(window)
        # Choosing Reference keeps clip A's Result frame.
        window.view_modes['reference'].set_active(True); settle()
        assert window._view_mode == 'reference' and window._reference is not None
        assert not window.split_button.get_active()   # Wipe's own state is untouched
        window._pick_clip(second); settle(); wait_preview(window); settle()
        left, right = _sample(window, 40, 100), _sample(window, 280, 100)
        assert left[0] > 180 and left[1] < 80        # reference: clip A's red half
        assert right[1] > 150 and right[0] < 80      # Result: clip B
        # Wipe still shows this clip's own Before on the left.
        window.view_modes['wipe'].set_active(True); settle(); wait_preview(window); settle()
        assert not window._reference_active()
        left = _sample(window, 40, 100)
        assert left[1] > 150 and left[0] < 80
        # Re-entering Reference takes the frame shown now (clip B); tools that edit on Source block the mode.
        window.view_modes['reference'].set_active(True); settle()
        assert window._reference_active() and window._reference.label.startswith('B')
        # Edits made while comparing are ordinary edits: they stay after leaving Reference.
        editor = window.transform_editor
        editor.enabled.set_active(True); editor.fields['x'].set_value(32); settle()
        window.view_modes['split'].set_active(True); settle(); wait_preview(window)
        assert window.history.current.settings_for(window.active_ref).transform_position == pytest.approx((.1, 0))
        assert editor.fields['x'].get_value() == 32
        window.view_modes['reference'].set_active(True); settle()
        window._rail_tool('crop'); settle()
        assert not window.view_modes['reference'].get_sensitive()
        assert window._view_mode == 'split'
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_reference_mode_without_a_reference_uses_the_current_frame(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_clips(tmp_path / 'clips'))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._open_in_framing(); settle(); wait_preview(window)   # confirms the multi-clip setup
        window.view_modes['reference'].set_active(True); settle()
        assert window._view_mode == 'reference' and window._reference is not None
        assert window._reference.label.startswith(window._preview_path.stem if hasattr(window._preview_path, 'stem')
                                                  else str(window._preview_path).rsplit('/', 1)[-1].rsplit('.', 1)[0])
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_reference_overlay_blends_at_the_chosen_opacity(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    window._test_capture_path = tmp_path / 'capture.png'
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_clips(tmp_path / 'clips'))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._open_in_framing(); settle(); wait_preview(window)
        window._window_key(None, Gdk.KEY_x, 0, 0); settle()
        first, second = sorted(window._sequence_indices.values())[:2]
        window._pick_clip(first); settle(); wait_preview(window)
        assert not window.reference_controls.get_visible()
        window.view_modes['reference'].set_active(True); settle()
        assert window.reference_controls.get_visible() and not window.reference_opacity.get_sensitive()
        window._pick_clip(second); settle(); wait_preview(window); settle()
        window.reference_overlay.set_active(True); settle()
        assert window.reference_opacity.get_sensitive()
        window.reference_opacity.set_value(100); settle()
        assert _sample(window, 280, 100)[2] > 180               # the whole box is clip A: blue right half
        window.reference_opacity.set_value(0); settle()
        assert _sample(window, 280, 100)[1] > 150               # only clip B's green
        window.reference_opacity.set_value(50); settle()
        red, green, _ = _sample(window, 40, 100)
        assert 90 < red < 170 and 80 < green < 150              # an even blend of A's red and B's green
        # The overlay belongs to Reference; Wipe hides its controls and keeps Before/After.
        window.view_modes['wipe'].set_active(True); settle()
        assert not window.reference_controls.get_visible() and not window._reference_active()
    finally:
        window._stop_background_work(); window.destroy(); settle()
