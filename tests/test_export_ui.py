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


@pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires a GTK display')
@pytest.mark.parametrize('settings', [
    RenderSettings(),
    RenderSettings(codec_id='prores_4444_xq_mov', rate='24000/1001', input_fps=24000/1001,
                   output_fps=24000/1001, timecode='01:00:00:00'),
])
def test_editor_ready_height_for_narrow_render_queue(settings):
    from timelapse_maker.app import Gtk
    from timelapse_maker.editor_check import check_outputs, describe
    from timelapse_maker.export_ui import EditorCheck
    panel = EditorCheck()
    checks = check_outputs([('Dawn', settings, 4592, 2584, 2000)])
    panel.show(checks, destination=False)
    card = panel.rows.get_first_child()
    fields = card.get_first_child().get_next_sibling()
    # Even wrapped values must not inflate the overall height beyond the
    # allocation for a real width, which would produce a GTK layout warning.
    for widget in (fields, card, panel):
        minimum = widget.measure(Gtk.Orientation.VERTICAL, -1)[0]
        for width in (177, 186, 204, 320, 420):
            assert widget.measure(Gtk.Orientation.VERTICAL, width)[0] >= minimum
    widths = set()
    for row, (label, text) in zip(MainWindow._children(fields), describe(checks[0]), strict=True):
        key, value = row.get_first_child(), row.get_last_child()
        widths.add(key.measure(Gtk.Orientation.HORIZONTAL, -1)[0])
        assert key.get_label() == label and value.get_label() == text
        assert value.get_wrap() and value.get_selectable()
    assert len(widths) == 1


def test_photo_details_show_actual_canvas_clock_and_file_count(tmp_path, image_loader):
    from timelapse_maker.export_ui import photo_details
    from timelapse_maker.photo_export import review_photos
    from timelapse_maker.project import Project, SequenceRef
    path = tmp_path / 'A000.png'
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x998877ff)
    image.savev(str(path), 'png', [], [])
    seq = Sequence(tmp_path, 'A', '.png', 0, 3, (path,) * 48)
    settings = RenderSettings(crop_enabled=True, crop_width=200, crop_height=100, hold_seconds=1,
                              scale='custom', scale_policy='fit', custom_width=100, custom_height=100)
    project = Project(str(tmp_path), settings=settings, selected_sequences=(SequenceRef.of(seq),))

    def details(format, mode):
        review = review_photos(project, [seq], tmp_path / 'out', format=format, mode=mode)
        return photo_details(review.clips[0], format, mode)

    retained = details('tiff', 'retained')
    assert '100 × 50 · 48 files' in retained and 'fps' not in retained
    assert '48 retained photos · 72 output ticks' in retained and 'Size varies with content' in retained
    ticks = details('dpx', 'ticks')
    assert '100 × 50 · 24 fps · 3.00 s · 72 files' in ticks and 'Estimated size' in ticks
    loop = details('apng', 'ticks')
    assert '100 × 50 · 24 fps · 3.00 s · 1 looping animation' in loop
    assert '48 retained photos · 72 output ticks' in loop


def test_delivery_details_include_crop_scale_timing_and_hold(tmp_path, image_loader):
    path = tmp_path/'A000.png'
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 320, 200)
    image.fill(0x998877ff); image.savev(str(path), 'png', [], [])
    seq = Sequence(tmp_path, 'A', '.png', 0, 3, (path,)*48)
    settings = RenderSettings(crop_enabled=True, crop_x=10, crop_y=10, crop_width=200, crop_height=100,
                              scale='1080p', trim_start=0, trim_end=23, hold_seconds=1)
    assert delivery_details(seq, settings) == '1920 × 960 · 24 fps · 48 frames · 2.00 s\nMP4 · 8-bit 4:2:0 · Crop'
    assert delivery_details(seq, replace(settings, crop_enabled=False, crop_width=0, codec_id='prores_mov')).endswith('\nMOV · 422 HQ · 10-bit')
    exact = replace(settings, codec_id='prores_mov', rate='30000/1001', output_fps=30000/1001,
                    timecode='01:00:00;00')
    planned = delivery_details(seq, exact)
    assert '30000/1001 fps' in planned and 'MOV start 01:00:00;00' in planned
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
    before = window.progress.value
    MainWindow._export_status(window,'Verifying',3,3,'last.mov')
    assert before <= window.progress.value < 1 and window.current_progress.value == .99
    MainWindow._export_status(window,'Completed',3,3,'last.mov')
    assert window.progress.value == window.current_progress.value == 1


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
