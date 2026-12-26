"""Clean-up tool editors, registrations and the Editor-ready check widget; widget checks need a display."""
from dataclasses import replace
from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.inspector_ui import RAIL_TIPS, RAIL_TOOLS, TOOLS
from timelapse_maker.timeline import EDIT_KINDS

NEW = ('ramp', 'color_drift', 'spots', 'stabilize', 'denoise')
ICONS = Path(__file__).parents[1] / 'timelapse_maker' / 'icons' / 'symbolic'


def test_registrations_and_icons(image_loader):
    from gi.repository import GdkPixbuf
    from timelapse_maker.timeline_ui import BADGES, TIME_KINDS, _ICON_FILES
    assert set(NEW) <= set(EDIT_KINDS) and set(NEW) <= set(BADGES) and set(NEW) <= set(_ICON_FILES)
    assert {'ramp', 'color_drift', 'denoise'} <= TIME_KINDS and not {'spots', 'stabilize'} & TIME_KINDS
    assert {'spots', 'stabilize'} <= set(RAIL_TOOLS) and set(RAIL_TOOLS) <= set(RAIL_TIPS)
    for tool, _label, icon, *_ in TOOLS:
        svg = ICONS / f'{icon}.svg'
        assert svg.name == f'tm-{_ICON_FILES[tool]}-symbolic.svg'
        assert 'class="success"' in svg.read_text()  # two-tone: accent part takes the family colour
        assert GdkPixbuf.Pixbuf.new_from_file_at_size(str(svg), 24, 24).get_width() == 24


@pytest.fixture
def gtk():
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    return Gtk


def _editor(cls):
    patches = []
    return cls(patches.append), patches


def test_editors_emit_patches_only_from_the_user(gtk):
    from timelapse_maker.color_drift_ui import ColorDriftEditor
    from timelapse_maker.denoise_ui import DenoiseEditor
    from timelapse_maker.ramp_ui import RampEditor
    s = RenderSettings()
    for cls in (RampEditor, ColorDriftEditor, DenoiseEditor):
        editor, patches = _editor(cls)
        assert not editor.get_sensitive()
        editor.enabled.set_active(True)           # no clip: nothing to change
        editor.sync(s)
        assert editor.get_sensitive() and not editor.enabled.get_active() and patches == []
        editor.enabled.set_active(True)
        assert patches == [{editor.ENABLE: True}]
        editor.reset.emit('clicked')
        assert patches[-1] == editor.DEFAULTS
    ramp, patches = _editor(RampEditor)
    ramp.sync(s); ramp.window.set_value(40)       # even values become the next odd window
    assert patches == [{'ramp_window': 41}] and ramp.window.get_value_as_int() == 41
    drift, patches = _editor(ColorDriftEditor)
    drift.sync(replace(s, color_drift_strength=.25))
    assert drift.percent.get_label() == '25%' and patches == []
    drift.strength.set_value(60)
    assert patches == [{'color_drift_strength': .6}]
    denoise, patches = _editor(DenoiseEditor)
    denoise.sync(replace(s, denoise_frames=5))
    assert denoise.frames.get_active_id() == '5' and patches == []
    denoise.frames.set_active_id('7')
    assert patches == [{'denoise_frames': 7}]


def test_spots_editor(gtk):
    from timelapse_maker.spots_ui import SpotsEditor
    editor, patches = _editor(SpotsEditor)
    editor.sync(RenderSettings())
    assert editor.count.get_label() == '0' and not editor.clear.get_sensitive()
    editor.sync(RenderSettings(spots_enabled=True, spots=((1., 2., 3.), (4., 5., 6.))))
    assert editor.count.get_label() == '2' and editor.clear.get_sensitive() and editor.enabled.get_active()
    editor.size.set_value(12.5)
    assert editor.radius == 12.5 and patches == []  # the default radius is UI state
    editor.clear.emit('clicked')
    assert patches == [{'spots': ()}]


def test_stabilize_editor(gtk):
    from timelapse_maker.stabilize_ui import StabilizeEditor
    editor, patches = _editor(StabilizeEditor)
    editor.sync(RenderSettings())
    assert editor.mode.get_active_id() == 'lock' and not editor.smoothing.get_sensitive()
    assert editor.area.get_label() == 'Centre 80 %' and not editor.reset_area.get_sensitive() and patches == []
    editor.mode.set_active_id('smooth')
    assert patches == [{'stabilize_smoothing': 31}]
    editor.sync(RenderSettings(stabilize_smoothing=61, stabilize_region=(10, 20, 300, 200), stabilize_fill=False))
    assert editor.smoothing.get_value_as_int() == 61 and editor.smoothing.get_sensitive()
    assert editor.area.get_label() == '300 × 200 at 10, 20' and not editor.fill.get_active()
    editor.reset_area.emit('clicked'); editor.mode.set_active_id('lock'); editor.fill.set_active(True)
    assert patches[1:] == [{'stabilize_region': None}, {'stabilize_smoothing': 0}, {'stabilize_fill': True}]
    editor.set_status('Analyzing camera motion…', 40, 115)   # a progress bar, as Deflicker's analysis
    assert editor.status.get_label() == 'Analyzing camera motion…' and editor.progress.get_visible()
    assert editor.progress.get_fraction() == pytest.approx(40 / 115) and editor.progress.get_text() == '40 / 115 frames'
    editor.set_status('Ready')
    assert not editor.progress.get_visible()
    editor.set_progress(.5, 'Rendering effects · 5 of 10 frames')   # every clean-up tool has one
    assert editor.progress.get_visible() and editor.progress.get_text() == 'Rendering effects · 5 of 10 frames'


def test_ramp_graph_readout(gtk):
    from timelapse_maker.ramp_ui import RampEditor
    editor, _patches = _editor(RampEditor)
    editor.sync(RenderSettings(ramp_enabled=True))
    editor.set_points([(0, 10., 10.), (1, 10., 10.25), (2, 11., 10.75), (3, 11., 11.)])
    editor.set_playhead(2)
    assert editor.readout() == 'Frame 3 · 11.00 EV · -0.25 EV'
    editor.sync(RenderSettings())
    assert editor.readout() == 'Frame 3 · 11.00 EV'
    editor.set_points(())
    assert editor.readout() == 'Frame 3'


def test_switch_binding_and_rail(gtk):
    from timelapse_maker.denoise_ui import DenoiseEditor
    from timelapse_maker.inspector_ui import Inspector, ToolRail
    inspector = Inspector(lambda _t: None)
    assert list(inspector.rows) == [tool[0] for tool in TOOLS]
    editor, patches = _editor(DenoiseEditor)
    editor.sync(RenderSettings())
    inspector.set_body('denoise', editor)
    switch = inspector.bind_switch('denoise', editor.enabled)
    switch.set_active(True)
    assert patches == [{'denoise_enabled': True}]
    rail = ToolRail(lambda _t: None)
    assert rail.buttons['spots'].has_css_class('fam-frame') and rail.buttons['stabilize'].has_css_class('fam-frame')


def test_editor_check_widget(gtk):
    from timelapse_maker.editor_check import check_outputs
    from timelapse_maker.export_ui import EditorCheck
    widget = EditorCheck()
    checks = check_outputs([('a.mov', RenderSettings(codec_id='prores_mov'), 1920, 1080, 48),
                            ('b.mp4', RenderSettings(), 1920, 1080, 48)])
    widget.show(checks, [('c.mp4', 'Source dimensions unavailable')], skipped=3)
    assert widget.status.get_label() == '2 outputs checked · 1 with warnings · 1 failed · 3 more not checked'
    boxes = []
    child = widget.rows.get_first_child()
    while child is not None:
        boxes.append(child); child = child.get_next_sibling()
    assert len(boxes) == 3
    widget.show(checks[:1])
    assert widget.status.get_label() == '1 output checked · ready for an editor'
