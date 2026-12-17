"""Actual Lens correction interactions/display; guarded Wayland queue only."""
from dataclasses import replace
import hashlib,json,os,shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from timelapse_maker.app import Gdk,GdkPixbuf,Gio,GLib
from timelapse_maker.lens import lens_choices
from timelapse_maker.project import Crop,Lens,PanZoom,Straighten,Warp,load_project
from test_metadata import chunk,tiff
from test_m3_viewer import snapshot
from test_relink_ui import settle,window_for_test
from test_workspace import wait_io,wait_preview
from test_warp_gui import capture_area,rgb

pytestmark=pytest.mark.skipif(Gdk.Display.get_default() is None,reason='requires guarded GTK runtime')


def source_image(tmp_path,profile=False):
    source=tmp_path/'photos';source.mkdir()
    h=450 if profile else 400
    data=(bytes((240,20,20))*400+bytes((20,240,20))*200)*h
    image=GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data),GdkPixbuf.Colorspace.RGB,False,8,600,h,1800)
    path=source/'A001.png';image.savev(str(path),'png',[],[])
    if profile:
        tags=[(271,2,'Panasonic'),(272,2,'DMC-G7'),(42036,2,'Lumix G 14mm f/2.5 Asph.'),(37386,5,(14,1))]
        contents=path.read_bytes();path.write_bytes(contents[:33]+chunk(b'eXIf',tiff(tags))+contents[33:])
    shutil.copyfile(path,source/'B001.png')
    return source


def open_tool(window,source):
    window._drop_folder(None,Gio.File.new_for_path(str(source)),0,0);wait_preview(window)
    window._confirm_import();window._open_in_framing();window.framing_tool.set_active_id('lens');settle()
    return window.lens_editor


def model(window):return Lens.of(window.history.current.settings_for(window.active_ref))


def test_manual_numeric_bypass_pending_save_history_and_reopen(tmp_path,monkeypatch):
    source=source_image(tmp_path);monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window=window_for_test(full=True);monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source)
        window._set_crop((50,50,300,200));window._commit_project_from_ui()
        before={typ:typ.of(window._settings()) for typ in (Crop,PanZoom,Straighten,Warp)}
        assert not model(window).lens_manual_enabled and model(window).lens_profile is None
        assert not editor.profiles and editor.notice.get_label()
        editor.amount.set_text('.11');editor.amount.emit('activate')
        assert model(window).lens_manual_amount==.11 and not model(window).lens_manual_enabled
        editor.enabled.set_active(True);expected=model(window)
        revision=window.history.revision
        editor.grid.set_active(False);window._viewer_zoom(window.output_area,2)
        window._viewer_pan_begin(window.output_area);window._viewer_pan(window.output_area,20,10)
        assert window.history.revision==revision and model(window)==expected
        window._viewer_zoom(window.output_area,'fit')
        editor.enabled.set_active(False);assert model(window)==replace(expected,lens_manual_enabled=False)
        editor.enabled.set_active(True);assert model(window)==expected
        editor.amount.set_text('-.08');editor.amount.emit('activate')
        window._undo_project();wait_preview(window);assert model(window)==expected
        window._redo_project();wait_preview(window);assert model(window).lens_manual_amount==-.08
        for typ,value in before.items():assert typ.of(window._settings())==value
        window._crop_begin(None,100,100);window._crop_end(None,20,10)
        assert Crop.of(window._settings())==before[Crop]
        path=tmp_path/'lens.tlmaker';file=Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _:file),None);wait_io(window)
        editor.amount.set_text('.12');editor.sync();assert editor.amount.get_text()=='.12'
        assert window.lookup_action('save-project').get_enabled()
        window._save_project_file();wait_io(window)
        assert load_project(path).settings_for(window.active_ref).lens_manual_amount==.12
        saved_bytes=path.read_bytes()
        for bad in ('nan','bad','.26'):
            editor.amount.set_text(bad);window._save_project_file();wait_io(window)
            assert path.read_bytes()==saved_bytes and model(window).lens_manual_amount==.12
        editor.amount.set_text('-.09');first=window.active_ref
        window._pick_clip(1);wait_preview(window)
        assert window.history.current.settings_for(first).lens_manual_amount==-.09 and model(window)==Lens()
        window._pick_clip(0);wait_preview(window)
        window._save_project_file();wait_io(window);saved=load_project(path)
        window._reset_project();window._project_opened(SimpleNamespace(open_finish=lambda _:file),None);wait_preview(window)
        assert window.history.current==saved and model(window).lens_manual_amount==-.09
    finally:window._stop_background_work();window.destroy();settle()


def explicit_selection_only(monkeypatch):
    """These tests cover explicit selection; import-time auto-detection is tested in test_operations."""
    import timelapse_maker.preferences as preferences
    current = preferences.runtime_values
    monkeypatch.setattr(preferences, 'runtime_values', lambda: {**current(), 'lens-auto-apply': False})


def test_explicit_real_profile_manual_independence_and_saved_snapshot(tmp_path,monkeypatch):
    source=source_image(tmp_path,True);monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'));explicit_selection_only(monkeypatch)
    window=window_for_test(full=True);monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source)
        # Calibrated choices are offered and the metadata lens is preselected, but nothing is applied implicitly.
        assert editor.profiles and model(window).lens_profile is None
        profiles=lens_choices(window._preview_metadata,window._preview_size)
        key=editor.profile.get_active_id()
        assert key!='none' and editor.profile_names[key] in {p.lens for p in profiles}
        chosen=editor.profiles[key]
        assert chosen.selection=='manual' and replace(chosen,selection='metadata') in profiles
        assert '14 mm' in editor.camera.get_label()
        assert editor.apply_profile.get_sensitive()
        editor.apply_profile.emit('clicked')
        assert model(window).lens_profile==chosen and not editor.apply_profile.get_sensitive()
        editor.enabled.set_active(True);editor.amount.set_text('.02');editor.amount.emit('activate')
        assert model(window).lens_profile==chosen
        editor.enabled.set_active(False)
        assert model(window).lens_profile==chosen and model(window).lens_manual_amount==.02
        snapshot(window,tmp_path/'profile-selected.png')
        editor.profile.set_active_id('none');assert model(window).lens_profile==chosen  # Choosing alone never applies.
        editor.apply_profile.emit('clicked');assert model(window).lens_profile is None
        window._undo_project();wait_preview(window);assert model(window).lens_profile==chosen
        path=tmp_path/'profile.tlmaker';file=Gio.File.new_for_path(str(path))
        window._project_saved(SimpleNamespace(save_finish=lambda _:file),None);wait_io(window)
        saved=load_project(path);assert saved.settings_for(window.active_ref).lens_profile==chosen
        window._reset_project();window._project_opened(SimpleNamespace(open_finish=lambda _:file),None);wait_preview(window)
        assert window.history.current==saved
        window.tabs['Framing'].set_active(True);window.framing_tool.set_active_id('lens');settle()
        assert model(window).lens_profile==chosen and window._lens_error() is None
        assert editor.profile_names[editor.profile.get_active_id()]==chosen.lens  # Saved snapshot shown as selected.
        # An explicit selection survives missing/different metadata, but stays bound to the raster size;
        # a metadata-matched snapshot still requires compatible metadata.
        metadata=window._preview_metadata
        for changed in (None,{**metadata,'focal_length_mm':51.,'focal_length':'51 mm'}):
            window._preview_metadata=changed;window._redraw_viewers()
            assert window._lens_error() is None and model(window).lens_profile==chosen
            assert window._lens_error(replace(window._settings(),lens_profile=replace(chosen,selection='metadata')))
        assert window._lens_error(replace(window._settings(),lens_profile=replace(chosen,size=(800,600))))
        editor.profile.set_active_id('none');editor.apply_profile.emit('clicked')
        assert model(window).lens_profile is None and not window._lens_error()
        editor.enabled.set_active(True);assert model(window).lens_manual_amount==.02
    finally:window._stop_background_work();window.destroy();settle()


def test_actual_lens_pixels_bypass_and_corrected_guides(tmp_path,monkeypatch):
    source=source_image(tmp_path);monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'))
    window=window_for_test(full=True);monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source);editor.grid.set_active(False)
        def sample(area,name):
            image=capture_area(window,area,tmp_path/(name+'.png'))
            ox,oy,s=window._viewer_geometry(area,area.get_width(),area.get_height(),600,400)
            return rgb(image,ox+398*s,oy+50*s)
        red=sample(window.output_area,'neutral');assert red[0]>180 and red[1]<80
        editor.amount.set_text('.25');editor.amount.emit('activate');editor.enabled.set_active(True)
        green=sample(window.output_area,'manual');assert green[1]>180 and green[0]<80,green
        red=sample(window.preview_area,'source');assert red[0]>180 and red[1]<80
        window.framing_tool.set_active_id('straighten');settle()
        assert window.source_heading.get_label()=='Source'  # Straighten Source = Lens-corrected stage.
        green=sample(window.preview_area,'straighten-source');assert green[1]>180 and green[0]<80
        window.framing_tool.set_active_id('warp');settle()
        green=sample(window.preview_area,'warp-source');assert green[1]>180 and green[0]<80
        # Invalid downstream guides must not blank the Lens-only repair surface.
        window._straighten=Straighten(straighten_enabled=True,straighten_horizon=(0,0,700,0))
        window._commit_project_from_ui();assert window._straighten_error()
        window.framing_tool.set_active_id('lens');settle()
        green=sample(window.output_area,'repair-lens');assert green[1]>180 and green[0]<80
        editor.enabled.set_active(False)
        red=sample(window.output_area,'bypass');assert red[0]>180 and red[1]<80
        assert model(window).lens_manual_amount==.25
    finally:window._stop_background_work();window.destroy();settle()


def test_real_photo_manual_lens_three_size_layout_and_original_unchanged(tmp_path,monkeypatch):
    root=os.environ.get('PTM_REAL_PHOTOS')
    if not root:pytest.skip('requires read-only local photo source')
    original=next(Path(root).rglob('P1290001.JPG'));digest=hashlib.sha256(original.read_bytes()).hexdigest()
    source=tmp_path/'copy';source.mkdir();shutil.copyfile(original,source/original.name)
    monkeypatch.setenv('XDG_CONFIG_HOME',str(tmp_path/'config'));explicit_selection_only(monkeypatch)
    window=window_for_test(full=True);monkeypatch.setattr(window,'_preview_cache_root',lambda:tmp_path/'cache')
    try:
        editor=open_tool(window,source)
        # darktable-style detection interpolates this zoom between its calibrated focal lengths.
        from timelapse_maker.lens import detected_lens_profile
        detected=detected_lens_profile(window._preview_metadata,window._preview_size)
        assert detected is not None and '45-200' in detected.lens and detected.focal==51 and len(detected.calibrated_focals)>1
        editor.amount.set_text('.11');editor.amount.emit('activate');editor.enabled.set_active(True)
        assert model(window).lens_profile is None  # No guessed profile on this uncalibrated raster/metadata.
        before,revision=window.history.current,window.history.revision
        for name,width,height in [('normal',1440,960),('compact',1180,760),('maximized',1440,960)]:
            window.set_default_size(width,height)
            if name=='maximized':window.maximize()
            settle()
            if name!='maximized':assert window.get_height()<=height and window.get_width()<=width
            for widget in (editor.profile,editor.enabled,editor.slider,editor.amount,editor.grid,editor.camera,editor.notice):
                valid,bounds=widget.compute_bounds(window);assert valid and widget.get_mapped()
                assert bounds.get_x()>=0 and bounds.get_y()>=0
                assert bounds.get_x()+bounds.get_width()<=window.get_width()
                assert bounds.get_y()+bounds.get_height()<=window.get_height()
            snapshot(window,tmp_path/f'lens-{name}.png')
        editor.grid.set_active(False);assert window.history.current==before and window.history.revision==revision
        editor.enabled.set_active(False);settle();snapshot(window,tmp_path/'lens-bypass.png')
        assert model(window).lens_manual_amount==.11
        assert hashlib.sha256(original.read_bytes()).hexdigest()==digest
        (tmp_path/'real-photo-gui.json').write_text(json.dumps({'original':str(original),'sha256':digest,'unchanged':True,'manual':.11,'profile':None},indent=2))
    finally:window._stop_background_work();window.destroy();settle()


def test_lens_straighten_warp_playback_cache_and_cleanup(tmp_path,monkeypatch):
    import test_warp_gui
    original=test_warp_gui.open_tool
    def corrected(window,source):
        editor=original(window,source)
        window._lens=Lens(lens_manual_enabled=True,lens_manual_amount=.11)
        window._straighten=Straighten(straighten_enabled=True,straighten_angle=3.)
        window._commit_project_from_ui()
        return editor
    monkeypatch.setattr(test_warp_gui,'open_tool',corrected)
    test_warp_gui.test_warp_playback_changes_textures_bounds_cache_and_releases_it(tmp_path,monkeypatch)
