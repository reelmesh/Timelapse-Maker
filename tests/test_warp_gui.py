"""Actual Warp interaction/display acceptance; primary guarded Wayland queue only."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest
from timelapse_maker.app import Gdk, GdkPixbuf, Gio, GLib, Gtk
from timelapse_maker.project import Crop, PanZoom, Warp, load_project
from test_m3_viewer import image_sequence, snapshot
from test_relink_ui import settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark=pytest.mark.skipif(Gdk.Display.get_default() is None,reason='requires guarded GTK runtime')


def open_tool(window,source):
    window._drop_folder(None,Gio.File.new_for_path(str(source)),0,0); wait_preview(window)
    window._confirm_import(); window._open_in_framing(); window.framing_tool.set_active_id('warp'); settle()
    editor=window.warp_editor
    editor.enabled.set_active(True)
    return editor


def model(window):return Warp.of(window.history.current.settings_for(window.active_ref))


def drag(editor,anchor,delta):
    editor.selected=anchor
    tx,ty,sx,sy=editor.transform(); w,h=editor.canvas_size()
    x,y=editor.position(anchor)
    editor.begin(tx+x*w*sx,ty+y*h*sy)
    assert editor._drag is not None
    editor.move(delta[0]*w*sx,delta[1]*h*sy)
    editor.end(delta[0]*w*sx,delta[1]*h*sy)


def test_output_handles_grid_retention_history_save_and_reopen(tmp_path,monkeypatch):
    source=image_sequence(tmp_path); shutil.copyfile(source/'A001.png',source/'B001.png')
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window=window_for_test(full=True)
    monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source)
        window._set_crop((100,100,200,200)); window._commit_project_from_ui()
        # Invalid retained motion cannot hide the full-canvas Warp edit view.
        window._pan_zoom=PanZoom(True,(0,0,1800,1200),(450,300,900,600)); window._commit_project_from_ui()
        crop,motion=Crop.of(window._settings()),PanZoom.of(window._settings())
        editor.counts['columns'].set_text('2'); editor.counts['rows'].set_text('2'); assert editor.finish_entry()
        assert editor.handles()==[(.5,.5)]
        assert not editor.key(Gdk.KEY_Tab) and not editor.key(Gdk.KEY_ISO_Left_Tab)
        # Warp follows Crop, so its full edit canvas is the crop domain.
        assert window._viewer_bounds(window.output_area)==editor.canvas_size()==(200,200)
        revision=window.history.revision
        drag(editor,(.5,.5),(.045,-.02))
        assert window.history.revision==revision+1
        assert model(window).warp_points[0]==pytest.approx((.5,.5,.045,-.02))
        edited=model(window)
        window._undo_project(); assert not model(window).warp_points
        window._redo_project(); wait_preview(window); assert model(window)==edited
        window._crop_begin(None,100,100); window._crop_end(None,60,40)
        assert Crop.of(window._settings())==crop and PanZoom.of(window._settings())==motion
        editor.counts['columns'].set_text('3'); editor.counts['rows'].set_text('5'); editor.finish_entry()
        assert model(window).warp_points==edited.warp_points and '1 edited point' in editor.notice.get_label()
        editor.selected=editor.handles()[0]
        assert window._viewer_key(window.output_area,Gdk.KEY_Tab)
        selected=editor.selected
        assert window._viewer_key(window.output_area,Gdk.KEY_Right)
        assert any(p[:2]==selected for p in model(window).warp_points)
        editor.reset_point.emit('clicked'); assert model(window).warp_points==edited.warp_points
        editor.counts['columns'].set_text('16'); editor.counts['rows'].set_text('16'); editor.finish_entry()
        # A retained point beyond the denser grid's default limit does not jump back.
        editor.selected=(.5,.5); old=editor.position(editor.selected)
        editor.key(Gdk.KEY_Left)
        assert editor.position(editor.selected)[0]==pytest.approx(old[0]-1/200)
        editor.counts['columns'].set_text('2'); editor.counts['rows'].set_text('2'); editor.finish_entry()
        before=model(window)
        for view in ('actual','fit'):
            window._viewer_zoom(window.output_area,view)
            if view=='actual':window._viewer_pan_begin(window.output_area);window._viewer_pan(window.output_area,20,10)
            drag(editor,(.5,.5),(-.01,.005))
            assert model(window).warp_points[0][2:]==pytest.approx((before.warp_points[0][2]-.01,before.warp_points[0][3]+.005))
            window._undo_project(); wait_preview(window); assert model(window)==before
        assert not editor.apply(replace(before,warp_influence=1.,warp_diffusion=0.,warp_points=((.5,.5,.5,.5),)))
        assert model(window)==before
        editor.enabled.set_active(False); assert model(window)==replace(before,warp_enabled=False)
        assert not editor.key(Gdk.KEY_Left)
        editor.enabled.set_active(True); assert model(window)==before
        editor.reset_mesh.emit('clicked'); assert not model(window).warp_points
        window._undo_project(); wait_preview(window); assert model(window)==before
        window._pan_zoom=PanZoom(); window._commit_project_from_ui()  # Save only valid framing.
        path=tmp_path/'warp.tlmaker'; file=Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _:file),None); wait_io(window)
        editor.counts['columns'].set_text('7'); editor.sync()
        assert editor.counts['columns'].get_text()=='7' and window.lookup_action('save-project').get_enabled()
        window._save_project_file(); wait_io(window)
        assert load_project(path).settings_for(window.active_ref).warp_columns==7
        saved_bytes=path.read_bytes()
        editor.counts['rows'].set_text('17'); window._save_project_file(); wait_io(window)
        assert path.read_bytes()==saved_bytes
        editor.counts['rows'].set_text('bad'); window._save_project_file(); wait_io(window)
        assert path.read_bytes()==saved_bytes
        editor.counts['rows'].set_text('6'); first=window.active_ref
        window._pick_clip(1); wait_preview(window)
        assert window.history.current.settings_for(first).warp_rows==6 and model(window)==Warp()
        window._pick_clip(0); wait_preview(window)
        window._save_project_file(); wait_io(window); saved=load_project(path)
        window._reset_project(); window._project_opened(SimpleNamespace(open_finish=lambda _:file),None); wait_preview(window)
        assert window.history.current==saved
        assert model(window).warp_points==before.warp_points
    finally:window._stop_background_work();window.destroy();settle()


def capture_area(window,area,path):
    import time
    # The paintable is the widget's last painted frame: empty from a queued redraw until GTK paints it again.
    node=None;deadline=time.monotonic()+5
    while node is None and time.monotonic()<deadline:
        settle(); shot=Gtk.Snapshot()
        Gtk.WidgetPaintable.new(area).snapshot(shot,area.get_width(),area.get_height())
        node=shot.to_node()
        if node is None: time.sleep(.02)
    assert node is not None
    assert window.get_renderer().render_texture(node,None).save_to_png(str(path))
    return GdkPixbuf.Pixbuf.new_from_file(str(path))


def rgb(image,x,y):
    index=round(y)*image.get_rowstride()+round(x)*image.get_n_channels()
    return tuple(image.get_pixels()[index:index+3])


def test_actual_warp_pixels_source_bypass_strength_and_seam_free_constant(tmp_path,monkeypatch):
    source=tmp_path/'colors';source.mkdir()
    image=GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new((bytes((240,20,20))*300+bytes((20,240,20))*300)*400),GdkPixbuf.Colorspace.RGB,False,8,600,400,1800)
    image.savev(str(source/'A001.png'),'png',[],[])
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window=window_for_test(full=True); monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source); editor.show.set_active(False)
        edited=replace(window._warp,warp_columns=2,warp_rows=2,warp_points=((.5,.5,.1,.02),))
        assert editor.apply(edited)
        ox,oy,sx,sy=editor.transform()
        output=capture_area(window,window.output_area,tmp_path/'warped.png')
        red=rgb(output,ox+306*sx,oy+200*sy)
        assert red[0]>180 and max(red[1:])<80,red
        raw=capture_area(window,window.preview_area,tmp_path/'source.png')
        x,y,scale=window._viewer_geometry(window.preview_area,window.preview_area.get_width(),window.preview_area.get_height(),600,400)
        green=rgb(raw,x+306*scale,y+200*scale)
        assert green[1]>180 and max(green[0],green[2])<80,green
        editor.sliders['influence'].set_value(0)
        bypass=capture_area(window,window.output_area,tmp_path/'zero-influence.png')
        green=rgb(bypass,ox+306*sx,oy+200*sy)
        assert green[1]>180 and max(green[0],green[2])<80
        assert window._warp.warp_points==edited.warp_points
        editor.sliders['influence'].set_value(30); editor.sliders['diffusion'].set_value(80)
        window.framing_tool.set_active_id('crop');settle()
        # Warp is the last stage: the Crop Source viewer shows the unwarped source.
        assert window.source_heading.get_label()=='Source'
        unwarped=capture_area(window,window.preview_area,tmp_path/'crop-source.png')
        green=rgb(unwarped,x+306*scale,y+200*scale)
        assert green[1]>180 and max(green[0],green[2])<80
        window.framing_tool.set_active_id('warp');settle()
        # Constant texture exposes dark antialias seams across the whole display mesh.
        constant=GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB,False,8,600,400);constant.fill(0xe6a05aff)
        window._finished_failed=True  # this checks the GTK mesh (drag aid); finished frames would replace it
        window.preview_pixbuf=constant;window._redraw_viewers()
        actual=capture_area(window,window.output_area,tmp_path/'constant.png')
        ox,oy,sx,sy=editor.transform()
        for yy in range(round(oy+4*sy),round(oy+396*sy)):
            for xx in range(round(ox+4*sx),round(ox+596*sx)):
                assert max(abs(a-b) for a,b in zip(rgb(actual,xx,yy),(230,160,90)))<=2,(xx,yy,rgb(actual,xx,yy))
        assert len(window._warp_preview.nodes)<=3 and len(window._warp_preview.triangles)<=3200
    finally:window._stop_background_work();window.destroy();settle()


def test_real_photo_warp_three_size_layout_and_original_unchanged(tmp_path,monkeypatch):
    root=os.environ.get('PTM_REAL_PHOTOS')
    if not root:pytest.skip('requires read-only local photo source')
    original=next(Path(root).rglob('P1290001.JPG'));digest=hashlib.sha256(original.read_bytes()).hexdigest()
    source=tmp_path/'copy';source.mkdir();shutil.copyfile(original,source/original.name)
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window=window_for_test(full=True);monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source)
        editor.counts['columns'].set_text('3');editor.counts['rows'].set_text('4');editor.finish_entry()
        drag(editor,(1/3,.5),(.06,-.03))
        drag(editor,(2/3,.25),(-.025,.02))
        before,revision=window.history.current,window.history.revision
        for name,width,height in [('normal',1440,960),('compact',1180,760),('maximized',1440,960)]:
            window.set_default_size(width,height)
            if name=='maximized':window.maximize()
            settle()
            if name!='maximized':assert window.get_height()<=height and window.get_width()<=width
            for widget in (*editor.counts.values(),*editor.sliders.values(),editor.show,window.inspector.rows['warp'].switch,editor.reset_point,editor.reset_mesh,editor.notice,window.source_view_controls):
                valid,bounds=widget.compute_bounds(window)
                assert valid and widget.get_mapped()
                assert bounds.get_x()>=0 and bounds.get_y()>=0
                assert bounds.get_x()+bounds.get_width()<=window.get_width()
                assert bounds.get_y()+bounds.get_height()<=window.get_height()
            snapshot(window,tmp_path/f'warp-{name}.png')
        editor.show.set_active(False)
        assert window.history.current==before and window.history.revision==revision
        assert hashlib.sha256(original.read_bytes()).hexdigest()==digest
        (tmp_path/'real-photo-gui.json').write_text(json.dumps({'original':str(original),'sha256':digest,'unchanged':True,'points':model(window).warp_points},indent=2))
    finally:window._stop_background_work();window.destroy();settle()


def test_warp_playback_changes_textures_bounds_cache_and_releases_it(tmp_path,monkeypatch):
    import time
    from test_m3_viewer import until
    source=tmp_path/'colors';source.mkdir()
    image=GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB,False,8,600,400)
    for index,color in enumerate((0xe61414ff,0x14e614ff,0x1414e6ff)):
        image.fill(color);image.savev(str(source/f'A{index:03}.png'),'png',[],[])
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window=window_for_test(full=True);monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source);editor.show.set_active(False)
        editor.apply(replace(window._warp,warp_points=((.5,.5,.03,-.02),)))
        window.input_fps.set_value(3);window.output_fps.set_value(3);window._commit_project_from_ui()
        before=window.history.current
        window.play_button.set_active(True)
        until(lambda:window._proxy_play and not window._proxy_waiting,seconds=30)  # plays from proxy media
        assert window._playback_cache is None;seen=set();deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            while GLib.MainContext.default().pending():GLib.MainContext.default().iteration(False)
            seen.add(window._preview_index)
            assert len(window._warp_preview.nodes)<=3
            time.sleep(.005)
        assert seen=={0,1,2}
        window.play_button.set_active(False);wait_preview(window)
        output=capture_area(window,window.output_area,tmp_path/'stopped.png')
        ox,oy,sx,sy=editor.transform()
        assert rgb(output,ox+300*sx,oy+200*sy)==pytest.approx(tuple(window.preview_pixbuf.get_pixels()[:3]),abs=2)
        assert window.history.current==before and window._warp_preview.nodes
        window._clear_playback()
        until(lambda:not window._playback_closing)
        assert not window._playing and window._play_source is None and not window._warp_preview.nodes
        assert not list((tmp_path/'cache/playback').glob('session-*'))
    finally:window._stop_background_work();window.destroy();settle()
