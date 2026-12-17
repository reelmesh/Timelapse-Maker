"""Actual Straighten guide/persistence/layout checks; guarded Wayland queue only."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, Gio
from timelapse_maker.framing_pipeline import stage_settings
from timelapse_maker.project import Crop, PanZoom, Straighten, load_project
from timelapse_maker.straighten import horizon_angle, straighten_matrix
from test_m3_viewer import image_sequence, snapshot
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def open_tool(window, source):
    window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0); wait_preview(window)
    window._confirm_import(); window._open_in_framing(); window.framing_tool.set_active_id('straighten'); settle()
    editor = window.straighten_editor
    editor.enabled.set_active(True)
    return editor


def draw(window, start, end):
    area = window.preview_area
    # Straighten guides are drawn on the preceding stage (Lens → Crop), in source coordinates.
    ox,oy,scale = window._framing_source_geometry(area, area.get_width(), area.get_height())
    window._crop_begin(None, ox+start[0]*scale, oy+start[1]*scale)
    window._crop_update(None, (end[0]-start[0])*scale, (end[1]-start[1])*scale)
    window._crop_end(None, (end[0]-start[0])*scale, (end[1]-start[1])*scale)


def model(window):
    return Straighten.of(window.history.current.settings_for(window.active_ref))


def test_horizon_perspective_corners_flip_pending_save_and_reopen(tmp_path, monkeypatch):
    source = image_sequence(tmp_path); shutil.copyfile(source/'A001.png', source/'B001.png')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path/'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path/'cache')
    try:
        editor = open_tool(window, source)
        # Crop precedes Straighten, so guides must lie inside this crop domain.
        window._set_crop((100,100,1600,1000)); window._commit_project_from_ui()
        crop = Crop.of(window._settings()); motion = PanZoom.of(window._settings())
        revision = window.history.revision
        draw(window, (300,400), (1000,450))
        assert window.history.revision == revision+1
        assert model(window).straighten_angle == pytest.approx(horizon_angle((300,400,1000,450)))
        assert model(window).straighten_horizon == pytest.approx((300,400,1000,450))
        original = model(window)
        window._viewer_zoom(window.preview_area, 'actual'); settle()
        draw(window, (1000,450), (1020,470))
        assert model(window).straighten_horizon[2:] == pytest.approx((1020,470))
        window._undo_project(); assert model(window) == original
        window._viewer_zoom(window.preview_area, 'fit'); settle()
        editor.mode.set_active_id('perspective')
        draw(window, (300,200), (320,1000))
        assert model(window).straighten_edge_a is not None
        assert model(window).straighten_edge_b is None
        editor.edges['b'].set_active(True)
        draw(window, (1100,260), (1000,980))
        assert model(window).straighten_edge_b == pytest.approx((1100,260,1000,980))
        before = model(window); revision = window.history.revision
        editor.corner.set_active_id('1')
        assert window._viewer_key(window.preview_area, Gdk.KEY_Left)
        assert model(window).straighten_edge_b[2] == before.straighten_edge_b[2]-1
        assert window.history.revision == revision+1
        window._undo_project(); assert model(window) == before
        assert Crop.of(window._settings()) == crop and PanZoom.of(window._settings()) == motion
        kept = model(window)
        editor.enabled.set_active(False); assert model(window) == replace(kept, straighten_enabled=False)
        assert not editor.key(Gdk.KEY_Left)
        assert model(window) == replace(kept, straighten_enabled=False)
        editor.enabled.set_active(True); assert model(window) == kept
        editor.clear.emit('clicked')
        assert model(window).straighten_edge_a is None and model(window).straighten_edge_b is None
        window._undo_project(); assert model(window) == kept
        # Lens → Crop → Straighten → Pan & Zoom → Warp: each Source shows the preceding stages only.
        for tool, straightened in (('crop', False), ('pan_zoom', True), ('straighten', False)):
            window.framing_tool.set_active_id(tool); settle()
            assert window.source_heading.get_label() == 'Source'
            assert stage_settings(window._settings(), tool).straighten_enabled is straightened
        path = tmp_path/'geometry.tlmaker'; file = Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _: file), None); wait_io(window)
        # The manual angle and flips moved to Transform (docs/TRANSFORM.md); they save and stay per clip.
        window._change_transform(transform_enabled=True, transform_rotation=7.25,
                                 transform_flip_horizontal=True, transform_flip_vertical=True)
        assert window.lookup_action('save-project').get_enabled()
        window._save_project_file(); wait_io(window)
        saved_settings = load_project(path).settings_for(window.active_ref)
        assert saved_settings.transform_rotation == 7.25 and saved_settings.transform_flip_vertical
        window._change_transform(transform_rotation=-3.5); first = window.active_ref
        window._pick_clip(1); wait_preview(window)
        assert window.history.current.settings_for(first).transform_rotation == -3.5
        assert model(window) == Straighten() and not window._settings().transform_enabled
        window._pick_clip(0); wait_preview(window)
        window._save_project_file(); wait_io(window)
        saved = load_project(path)
        window._reset_project()
        window._project_opened(SimpleNamespace(open_finish=lambda _: file), None); wait_preview(window)
        assert window.history.current == saved
        window.tabs['Framing'].set_active(True); window.framing_tool.set_active_id('straighten'); settle()
        snapshot(window, tmp_path/'straighten-edited.png')
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_real_photo_geometry_three_size_layout_and_originals_unchanged(tmp_path, monkeypatch):
    root = os.environ.get('PTM_REAL_PHOTOS')
    if not root: pytest.skip('requires read-only local photo source')
    original = next(Path(root).rglob('P1290001.JPG'))
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    source = tmp_path/'copy'; source.mkdir(); shutil.copyfile(original, source/original.name)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path/'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path/'cache')
    try:
        editor = open_tool(window, source)
        w,h = window._preview_size
        editor.mode.set_active_id('perspective')
        draw(window, (.25*w,.05*h), (.23*w,.95*h))
        editor.edges['b'].set_active(True)
        draw(window, (.6*w,.06*h), (.58*w,.91*h))
        matrix = straighten_matrix(window._settings(), window._preview_size)
        assert len(matrix) == 9 and matrix != (1.,0.,0.,0.,1.,0.,0.,0.,1.)
        before, revision = window.history.current, window.history.revision
        for name,width,height in [('normal',1440,960),('compact',1180,760),('maximized',1440,960)]:
            window.set_default_size(width,height)
            if name == 'maximized': window.maximize()
            settle()
            if name != 'maximized': assert window.get_height() <= height and window.get_width() <= width
            for widget in (window.inspector.rows['straighten'].switch, editor.mode, *editor.edges.values(), editor.corner, editor.grid,
                           editor.fill, editor.clear, window.source_view_controls):
                valid,bounds = widget.compute_bounds(window)
                assert valid and widget.get_mapped()
                assert bounds.get_x() >= 0 and bounds.get_y() >= 0
                assert bounds.get_x()+bounds.get_width() <= window.get_width()
                assert bounds.get_y()+bounds.get_height() <= window.get_height()
            snapshot(window,tmp_path/f'straighten-{name}.png')
        editor.grid.set_active(False); assert window.history.current == before and window.history.revision == revision
        editor.mode.set_active_id('rotation'); settle()
        snapshot(window,tmp_path/'straighten-rotation.png')
        assert hashlib.sha256(original.read_bytes()).hexdigest() == digest
        (tmp_path/'real-photo-gui.json').write_text(json.dumps({'original':str(original),'sha256':digest,'unchanged':True,'matrix':matrix},indent=2))
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_actual_output_flip_pixels_and_corrected_source_remain_visible(tmp_path, monkeypatch):
    from timelapse_maker.app import GdkPixbuf, GLib, Gtk
    from timelapse_maker.project import PanZoom
    source = tmp_path/'colors'; source.mkdir()
    row_top = bytes((240,20,20))*300 + bytes((20,240,20))*300
    row_bottom = bytes((20,20,240))*300 + bytes((240,240,20))*300
    image = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(row_top*200+row_bottom*200),
                 GdkPixbuf.Colorspace.RGB,False,8,600,400,1800)
    image.savev(str(source/'A001.png'),'png',[],[])
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window,'_preview_cache_root',lambda: tmp_path/'cache')
    def sample(area, label):
        settle()
        capture = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(area).snapshot(capture,area.get_width(),area.get_height())
        node = capture.to_node(); assert node is not None
        texture = window.get_renderer().render_texture(node,None)
        path = tmp_path/(label+'.png'); assert texture.save_to_png(str(path))
        pixels = GdkPixbuf.Pixbuf.new_from_file(str(path))
        ox,oy,scale = window._viewer_geometry(area,area.get_width(),area.get_height(),600,400)
        x,y = round(ox+120*scale),round(oy+80*scale)
        offset = y*pixels.get_rowstride()+x*pixels.get_n_channels()
        return tuple(pixels.get_pixels()[offset:offset+3])
    try:
        editor = open_tool(window,source); editor.grid.set_active(False)
        red = sample(window.output_area,'neutral')
        assert red[0] > 180 and max(red[1:]) < 80
        # Flips are Transform's (docs/TRANSFORM.md): its Result viewer shows them.
        window.framing_tool.set_active_id('transform'); settle()
        transform = window.transform_editor
        transform.enabled.set_active(True); settle()
        transform.flips['flip_horizontal'].set_active(True)
        green = sample(window.output_area,'horizontal')
        assert green[1] > 180 and max(green[0],green[2]) < 80
        transform.flips['flip_vertical'].set_active(True)
        yellow = sample(window.output_area,'both')
        assert min(yellow[:2]) > 180 and yellow[2] < 80
        # End extends beyond the source frame, so the motion is invalid; Straighten precedes it.
        window._pan_zoom = PanZoom(True,(0,0,600,400),(400,300,300,200))
        window._commit_project_from_ui()
        window.framing_tool.set_active_id('pan_zoom'); wait_preview(window)
        assert window._framing_error() and window._straighten_error() is None
        corrected = sample(window.preview_area,'corrected-invalid-motion')
        assert min(corrected[:2]) > 180 and corrected[2] < 80
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_perspective_edge_b_is_armed_after_edge_a(tmp_path, monkeypatch):
    source = image_sequence(tmp_path)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path/'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path/'cache')
    try:
        editor = open_tool(window, source)
        editor.mode.set_active_id('perspective'); editor.arm()
        assert editor.edge == 'a' and 'edge A' in editor.notice.get_label()
        draw(window, (300,200), (320,1000))
        assert model(window).straighten_edge_a is not None and model(window).straighten_edge_b is None
        assert editor.edge == 'b' and editor.edges['b'].get_active() and not editor.edges['a'].get_active()
        assert editor.notice.get_label().startswith('Now draw edge B')
        draw(window, (1100,260), (1000,980))
        assert model(window).straighten_edge_b == pytest.approx((1100,260,1000,980))
        assert model(window).straighten_edge_a == pytest.approx((300,200,320,1000))
        assert editor.edge == 'b'
        # Refining A's endpoint selects A and keeps it; the selection does not jump back to B.
        draw(window, (320,1000), (330,990))
        assert model(window).straighten_edge_a[2:] == pytest.approx((330,990))
        assert editor.edge == 'a' and editor.edges['a'].get_active()
        editor.arm(); assert editor.edge == 'a'  # both set: arm keeps the selection
    finally:
        window._stop_background_work(); window.destroy(); settle()
