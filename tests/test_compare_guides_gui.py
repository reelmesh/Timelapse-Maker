"""Framing compare split, divider drag, aspect frame guide and hold-to-compare; guarded Wayland queue only."""
import pytest
from timelapse_maker.app import Gdk, GdkPixbuf, Gio, GLib, Gtk
from test_relink_ui import settle, window_for_test
from test_warp_gui import capture_area, rgb
from test_workspace import confirm_import, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')
RED, GREEN = bytes((240, 20, 20)), bytes((20, 240, 20))


def framed_window(tmp_path, monkeypatch, width, height, row):
    source = tmp_path / 'photos'; source.mkdir()
    GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(row * height), GdkPixbuf.Colorspace.RGB, False, 8,
                                    width, height, width * 3).savev(str(source / 'A001.png'), 'png', [], [])
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    window._guides.update(thirds=False, safe=False)  # display-only; leave the persisted preference alone
    window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
    confirm_import(window)
    window.framing_tool.set_active_id('crop'); settle()
    return window


def is_red(c): return c[0] > 180 and max(c[1:]) < 80
def is_green(c): return c[1] > 180 and max(c[0], c[2]) < 80


class FakeGesture:
    def __init__(self): self.states = []
    def set_state(self, state): self.states.append(state)


def test_split_draws_before_left_after_right_and_moves_with_divider(tmp_path, monkeypatch):
    # Left half red, right half green; Crop keeps the green half, so Before (uncropped) differs from After.
    window = framed_window(tmp_path, monkeypatch, 320, 200, (RED * 160 + GREEN * 160))
    try:
        window._set_crop((160, 0, 160, 200)); window._commit_project_from_ui(); wait_preview(window)
        # Compare the same finished stage on both sides of the mode change.
        from test_proof_gui import ready
        window.proof.select("Accurate")
        ready(window)
        project, revision = window.history.current, window.history.revision
        plain = capture_area(window, window.output_area, tmp_path / 'plain.png')
        window._split = .8; window.split_button.set_active(True)
        shot = capture_area(window, window.output_area, tmp_path / 'split-80.png')
        x, y, w, h = window._split_box
        at = lambda image, f: rgb(image, x + w * f, y + h / 2)
        # plain is the side-by-side Split view (a narrower Result viewer), so check it on its own geometry
        assert all(is_green(rgb(plain, plain.get_width() * f, plain.get_height() / 2)) for f in (.45, .5, .55))
        assert is_red(at(shot, .1)) and is_red(at(shot, .4)), (at(shot, .1), at(shot, .4))  # Before: uncropped red half
        assert is_green(at(shot, .9))  # After: the crop
        window._split = .2; window._redraw_viewers()
        shot = capture_area(window, window.output_area, tmp_path / 'split-20.png')
        assert window._split_box == (x, y, w, h)
        assert is_red(at(shot, .1)) and is_green(at(shot, .4)), (at(shot, .1), at(shot, .4))
        window.split_button.set_active(False)
        ready(window)
        off = capture_area(window, window.output_area, tmp_path / 'split-off.png')
        assert (off.get_width(), off.get_height(), off.get_pixels()) == (plain.get_width(), plain.get_height(), plain.get_pixels())
        assert window.history.current == project and window.history.revision == revision
    finally: window._stop_background_work(); window.destroy(); settle()


def test_divider_drag_claims_only_near_the_divider(tmp_path, monkeypatch):
    window = framed_window(tmp_path, monkeypatch, 320, 200, (RED * 160 + GREEN * 160))
    try:
        revision = window.history.revision
        gesture = FakeGesture()
        window._split_box = None; window._split_drag_begin(gesture, 0, 0)  # split off: never claims
        assert gesture.states == [Gtk.EventSequenceState.DENIED]
        window._split = .5; window.split_button.set_active(True)
        capture_area(window, window.output_area, tmp_path / 'split.png')
        x, y, w, h = window._split_box
        gesture = FakeGesture()
        window._split_drag_begin(gesture, x + w * .5 + 8, y + h / 2)
        assert gesture.states == [Gtk.EventSequenceState.CLAIMED]
        window._split_drag_update(gesture, w * .25, 0)
        assert window._split == pytest.approx(.75 + 8 / w)
        window._split_drag_update(gesture, w * 2, 0); assert window._split == 1.0  # clamped
        window._split_drag_x = None  # drag-end
        window._split = .5; gesture = FakeGesture()
        window._split_drag_begin(gesture, x + w * .1, y + h / 2)
        assert gesture.states == [Gtk.EventSequenceState.DENIED]
        window._split_drag_update(gesture, w * .3, 0)
        assert window._split == .5 and window.history.revision == revision
    finally: window._stop_background_work(); window.destroy(); settle()


def test_aspect_guide_dims_outside_square_and_never_touches_project(tmp_path, monkeypatch):
    window = framed_window(tmp_path, monkeypatch, 320, 180, bytes((200, 200, 200)) * 320)
    try:
        project, revision = window.history.current, window.history.revision
        area = window.output_area
        plain = capture_area(window, area, tmp_path / 'plain.png')
        x, y, scale = window._viewer_geometry(area, area.get_width(), area.get_height(), 320, 180)
        w, h = 320 * scale, 180 * scale
        window.guide_aspects[1.0].set_active(True)
        assert window._guides['aspect'] == 1.0
        guided = capture_area(window, area, tmp_path / 'square.png')
        outside = [(x + w * .05, y + h / 2), (x + w * .95, y + h * .2)]
        inside = [(x + w / 2, y + h / 2), (x + w / 2 - h * .4, y + h * .3)]  # square spans w/2 ± h/2
        for px, py in outside:
            assert sum(rgb(guided, px, py)) < .7 * sum(rgb(plain, px, py)), (px, py)
        for px, py in inside:
            assert rgb(guided, px, py) == rgb(plain, px, py), (px, py)
        window.guide_aspects[None].set_active(True)
        assert window._guides['aspect'] is None
        cleared = capture_area(window, area, tmp_path / 'cleared.png')
        assert rgb(cleared, *outside[0]) == rgb(plain, *outside[0])
        assert window.history.current == project and window.history.revision == revision
    finally: window._stop_background_work(); window.destroy(); settle()


def test_hold_to_compare_restores_deflicker_show_correction_after_tool_switch(tmp_path, monkeypatch):
    window = framed_window(tmp_path, monkeypatch, 64, 40, bytes((120, 120, 120)) * 64)
    try:
        editor = window.deflicker_editor
        window.tabs['Timing'].set_active(True); window.deflicker_tool.set_active(True); settle()
        editor.compare.set_active(True); settle()
        window._set_compare_hold(True); settle()
        assert window._comparing() and not editor.compare.get_active()
        window.trim_tool.set_active(True); settle()
        window._set_compare_hold(False); settle()
        assert not window._comparing() and editor.compare.get_active()
        # Off stays off: holding does not invent a correction view.
        window.deflicker_tool.set_active(True); editor.compare.set_active(False); settle()
        window._set_compare_hold(True); window._set_compare_hold(False); settle()
        assert not editor.compare.get_active() and window._deflicker_compare_saved is None
    finally: window._stop_background_work(); window.destroy(); settle()
