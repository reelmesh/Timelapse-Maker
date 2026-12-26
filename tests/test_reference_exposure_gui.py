"""Use the same GTK brightness area fields for every reference. Deflicker remains node-free."""
import pytest

from timelapse_maker.app import Gdk
from test_m3_viewer import until
from test_proof_gui import editor


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_extra_areas_edit_independently_and_reuse_the_native_measurement(editor):
    w, exposure = editor, editor.deflicker_editor
    controls = exposure.references
    assert w._select_edit_tool('deflicker')
    exposure.enabled.set_active(True)
    exposure._change(deflicker_region=(0, 0, 120, 80))
    controls.set_expanded(True)
    controls.add.emit('clicked')
    assert controls.index == 1
    exposure.fields[0].set_value(200)
    until(lambda: exposure.ready, 15)
    measured = exposure.session.analysis
    assert measured.references is not None
    assert w._settings().deflicker_region == (0, 0, 120, 80)
    assert w._settings().deflicker_regions[0][0] == 200
    controls.weight.set_value(2)
    controls.passes.set_value(3)
    controls.reject.set_active(True)
    until(lambda: exposure.ready, 15)
    assert exposure.session.analysis is measured
    assert w._settings().deflicker_regions[0][4] == 2 and w._settings().deflicker_passes == 3
    assert w._settings().deflicker_reject_motion and 'Residual' in exposure.status.get_label()
    controls.choice.set_active(0)
    assert not controls.remove.get_sensitive()
    assert exposure.fields[0].get_value_as_int() == 0
    assert w._shortcuts.unavailable('graph-add', ('graph', exposure))
    controls.choice.set_active(1)
    before = w.history.current
    controls.remove.emit('clicked')
    assert w._settings().deflicker_regions == ()
    w._undo_project()
    until(lambda: exposure.ready, 15)
    assert w.history.current == before and w._settings().deflicker_regions[0][4] == 2


def test_next_warning_seeks_only_a_visible_photo_and_reports_skips(monkeypatch, editor):
    from timelapse_maker.engine import RenderSettings, TimingMap
    from timelapse_maker.reference_exposure import CLIPPED
    w, exposure = editor, editor.deflicker_editor
    s = RenderSettings(input_fps=24, output_fps=24, retime_enabled=True, retime_speed=2)
    calls = []
    monkeypatch.setattr(w, '_toast', calls.append)
    monkeypatch.setattr(w.preview_slider, 'set_value', calls.append)
    exposure.settings, exposure._timing, exposure.playhead = s, TimingMap(s, 6), 0
    exposure.references.show_marks(((1, CLIPPED), (2, CLIPPED)))
    exposure.references._next()
    assert calls == [1, 'Frame 3 · Clipped']
    exposure.references.show_marks(((1, CLIPPED),))
    exposure.references._next()
    assert len(calls) == 3 and 'skips' in calls[-1]
