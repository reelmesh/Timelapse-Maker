from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker.app import MainWindow, GdkPixbuf, Gdk
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.export_ui import delivery_details
class Widget:
    def set_fraction(self, value): self.value=value
    def set_text(self, text): self.text=text


def test_delivery_details_include_crop_scale_timing_and_hold(tmp_path, image_loader):
    path = tmp_path/'A000.png'
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x998877ff); image.savev(str(path), 'png', [], [])
    seq = Sequence(tmp_path, 'A', '.png', 0, 3, (path,)*48)
    settings = RenderSettings(crop_enabled=True, crop_x=10, crop_y=10, crop_width=200, crop_height=100,
                              scale='1080p', trim_start=0, trim_end=23, hold_seconds=1)
    assert delivery_details(seq, settings) == '1920 × 960 · 24 fps · 48 frames · 2.00 s\nMP4 · 8-bit 4:2:0 · Crop'
    assert delivery_details(seq, replace(settings, crop_enabled=False, crop_width=0, codec_id='prores_mov')).endswith('\nMOV · 422 HQ · 10-bit')
    assert delivery_details(seq, replace(settings, scale='custom',custom_width=640,custom_height=360)).startswith('640 × 360')
    with pytest.raises(ValueError, match='Crop extends'):
        delivery_details(seq, replace(settings,crop_width=500))
    path.unlink()
    with pytest.raises(ValueError, match='dimensions unavailable'):
        delivery_details(seq, settings)


def test_export_progress_distinguishes_analysis_current_file_and_overall():
    window=SimpleNamespace(progress=Widget(), current_progress=Widget())
    MainWindow._export_status(window,'Checking',2,3,'second.mov')
    assert window.progress.value == 0
    MainWindow._export_status(window,'Analyzing',2,3,'second.mov',5,10)
    assert window.progress.value == pytest.approx(1/3)
    assert window.current_progress.value == .5
    MainWindow._export_status(window,'Rendering',2,3,'second.mov',5,10)
    assert window.progress.value == .5
    MainWindow._export_status(window,'Rendering',3,3,'last.mov',10,10)
    assert window.progress.value == 1


@pytest.mark.skipif(Gdk.Display.get_default() is None,
                    reason='requires a GTK display')
def test_planned_files_virtualize_and_discard_stale_metadata(tmp_path):
    import time
    from timelapse_maker.app import Gtk, GLib
    from timelapse_maker.export_ui import PlannedFiles, Choice
    from timelapse_maker.project import Project
    path=tmp_path/'A000.png'
    image=GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB,False,8,320,200)
    image.fill(0x998877ff);image.savev(str(path),'png',[],[])
    seq=Sequence(tmp_path,'A','.png',0,3,(path,))
    choice=Choice({'a':'A'})
    menu=choice.menu.get_child()
    choice.set_choices({'a':'A'})
    assert choice.menu.get_child() is menu
    panel=PlannedFiles();window=Gtk.Window(default_width=600,default_height=300)
    window.set_child(panel);window.present()
    def until(predicate):
        end=time.monotonic()+10
        while not predicate() and time.monotonic()<end:
            while GLib.MainContext.default().pending():GLib.MainContext.default().iteration(False)
            time.sleep(.01)
        assert predicate()
    try:
        panel.refresh(Project(output_folder=str(tmp_path)),[replace(seq,prefix=f'S{i}') for i in range(1000)])
        until(lambda:bool(panel.cache) and not panel.active and not panel.pending)
        assert panel.model.get_n_items()==1000
        assert 0<len(panel.bound)<1000 and len(panel.cache)<=64
        assert len(panel.pending)<=len(panel.bound)
        panel.refresh(Project(),[seq])
        panel.refresh(Project(),[])
        until(lambda:not panel.active)
        assert not panel.cache and not panel.pending and panel.model.get_n_items()==0
    finally:
        panel.close();window.destroy()


def test_hidden_export_workspace_does_not_rebuild_controls_or_plan():
    window=SimpleNamespace(_rendering=False,_syncing_delivery=False,
                           tabs={'Export':SimpleNamespace(get_active=lambda:False)})
    MainWindow._refresh_delivery(window)
