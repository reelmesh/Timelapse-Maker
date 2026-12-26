"""Bounded native/GTK lens integration; primary guarded queue owns execution."""
import os
from pathlib import Path

import pytest
from timelapse_maker.app import Gdk, Gio
from timelapse_maker.engine import RenderSettings
from timelapse_maker.lens import select_lens_profile
from timelapse_maker.metadata import inspect_file
from timelapse_maker.native import native_command
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Crop,Project,load_project,save_project
from timelapse_maker.runner import FFmpegRunner
from test_functional_delivery import loaded
from test_native import native_binary,pixels,rgb16_sequence
from test_relink_ui import window_for_test,settle
from test_workspace import wait_preview

CAMERA='Panasonic DMC-G7'
LENS='Lumix G Vario 45-200mm f/4.0-5.6 Mega OIS'
guarded=pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'),reason='guarded native queue required')
gui=pytest.mark.skipif(Gdk.Display.get_default() is None,reason='guarded GTK required')


@guarded
def test_manual_center_crop_native_preview_export_and_independent_coordinates(rgb16_sequence,tmp_path,monkeypatch):
    import test_lens_native as reference
    np=pytest.importorskip('numpy')
    sequence,original=rgb16_sequence
    profile=select_lens_profile(CAMERA,LENS,61,(96,64))
    assert profile.geometry=='center_crop' and profile.selection=='manual'
    # This test checks centre-crop distortion geometry only; colour corrections have their own native tests.
    edited=RenderSettings(codec_id='ffv1_mkv',lens_profile=profile,lens_tca_enabled=False,lens_vignetting_enabled=False,
                          scale='custom',custom_width=24,custom_height=16)
    destination=tmp_path/'lens.mkv';logs=[]
    assert FFmpegRunner().run(native_command(sequence,edited,destination,[]),on_log=logs.append)==0,logs
    actual=pixels(destination,24,16)
    assert len(actual)==sequence.frame_count

    def centered_sensor_reference(point,settings,width,height):
        # Independent sensor reconstruction: 96x64 is a centered crop of 4:3.
        # Full sensor short edge is 95/(4/3); the optical centre remains the crop centre.
        assert (width,height)==(96,64)
        center=np.array([48.,32.]);delta=np.asarray(point)-center
        radius=np.linalg.norm(delta)*2*(4/3)/95
        # Bundled61mm ptlens calibration a=0,b=.00494,c=0.
        assert settings.lens_profile.coefficients==(0.,.00494,0.)
        return center+delta*(1-.00494+.00494*radius*radius)

    monkeypatch.setattr(reference,'reference_radial',centered_sensor_reference)
    expected=reference.reference_sample(original[0],edited,np.eye(3),(0,0,96,64),(24,16))
    assert np.abs(actual[0].astype('int32')-expected).max()<=1
    info,payload=frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=0)
    png=tmp_path/'preview.png';png.write_bytes(payload)
    assert (info['width'],info['height'])==(24,16)
    assert np.array_equal(pixels(png,24,16)[0],actual[0])


def choose_profile(editor,focal):
    camera=next(key for key,value in editor.cameras.items() if f"{value['maker']} {value['model']}"==CAMERA)
    editor.camera_profile.set_active_id(camera)
    editor.focal.set_text(str(focal));editor.focal.emit('activate')
    editor.profile.set_active_id(next(key for key,value in editor.profile_names.items() if value==LENS))
    assert editor.apply_profile.get_sensitive(),editor.notice.get_label()
    editor.apply_profile.emit('clicked');settle()


@gui
def test_gui_manual_profile_missing_metadata_apply_undo_and_save(tmp_path):
    window=window_for_test(full=True)
    try:
        loaded(window,tmp_path);window.framing_tool.set_active_id('lens');settle()
        assert not window._preview_metadata.get('lens')
        previous_crop=Crop.of(window._settings());revision=window.history.revision
        choose_profile(window.lens_editor,61)
        saved=window._settings().lens_profile
        assert saved and (saved.selection,saved.geometry)==('manual','center_crop')
        assert saved.lens==LENS and saved.size==(96,64)
        assert window.history.revision==revision+1
        assert window._lens_error() is None
        assert Crop.of(window._settings())==previous_crop
        window._undo_project();wait_preview(window)
        assert window._settings().lens_profile is None
        window._redo_project();wait_preview(window)
        assert window._settings().lens_profile==saved
        path=tmp_path/'manual-lens.tlmaker';save_project(window._project_from_ui(),path)
        assert load_project(path).settings_for(window.active_ref).lens_profile==saved
    finally:
        window._stop_background_work();window.destroy();settle()


@gui
@pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS'),reason='optional read-only user photo header')
def test_gui_real_panasonic_header_selects_catalog_and_applies_zero_calibration(tmp_path):
    path=Path(os.environ['PTM_REAL_PHOTOS'])/'P1250061.JPG'
    if not path.is_file():pytest.skip('sample unavailable')
    metadata=inspect_file(path)
    assert metadata['lens']=='LUMIX G VARIO 45-200/F4.0-5.6'
    window=window_for_test(full=True)
    try:
        # A proxy refresh restores the real size and EXIF, so exercise the matching raster throughout.
        folder = tmp_path / 'camera'
        folder.mkdir()
        for i in range(2):
            (folder / f'shot{i:04}.jpg').symlink_to(path)
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(window)
        window._confirm_import()
        window._open_in_framing()
        window.framing_tool.set_active_id('lens')
        wait_preview(window)
        assert window._preview_size == (metadata['width'], metadata['height'])
        editor = window.lens_editor
        assert editor.cameras[editor.camera_profile.get_active_id()]['model']=='DMC-G7'
        assert editor.profile_names[editor.profile.get_active_id()]==LENS
        assert editor.focal.get_text()=='45'
        assert editor.apply_profile.get_sensitive(),editor.notice.get_label()
        editor.apply_profile.emit('clicked');settle()
        profile=window._settings().lens_profile
        assert profile and profile.lens==LENS and profile.geometry=='center_crop'
        assert profile.coefficients==(0.,0.,0.) and profile.selection=='manual'
        assert window._lens_error() is None
        assert 'Applied:' in editor.notice.get_label() and 'zero distortion' in editor.notice.get_label()
    finally:
        window._stop_background_work();window.destroy();settle()
