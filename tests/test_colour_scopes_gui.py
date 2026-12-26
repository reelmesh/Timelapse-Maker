"""Photo normalisation and precise sampled signal scopes in the live editor."""
from dataclasses import replace
import threading
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker.color_drift_ui import ColorDriftEditor
from timelapse_maker.engine import RenderSettings, TimingMap
from test_m3_viewer import until, snapshot
from test_proof_gui import editor
from test_relink_ui import settle


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_independent_tint_axis_and_reference_controls():
    import cairo
    settings = RenderSettings(trim_start=3, color_drift_enabled=True, color_drift_nodes=((5, .4),))
    owner = SimpleNamespace(_preview_timing=TimingMap(settings, 8))
    def change(patch):
        tool.sync(replace(tool.settings, **patch))
    tool = ColorDriftEditor(change, owner)
    tool.sync(settings)
    tool.set_points((i, 0., 0., float(i > 0), (-4., -4., -4.), (-4., -4., -4.)) for i in range(5))
    tool.set_playhead(0)
    assert not tool.match.get_sensitive()
    tool.set_playhead(2)
    tool.match.emit('clicked')
    assert tool.settings.color_drift_reference == 5 and not tool.window.get_sensitive()
    assert 'frame 6' in tool.reference_status.get_label()
    tool.axis.set_selected(1)
    tool.add_at_playhead()
    tool._nudge(.25)
    tool._nudge(1.)
    tool.balance.set_value(-.5)
    tool.tint.set_value(.25)
    assert tool.settings.color_drift_tint == .25 and tool.settings.color_drift_balance == -.5
    assert tool.settings.color_drift_tint_nodes == ((5, 1.),) and tool.settings.color_drift_nodes == ((5, .4),)
    assert 'tint' in tool.readout()
    tool._draw(None, cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 500, 220)), 500, 220)
    tool.axis.set_selected(0)
    assert tool.selected is None and tool._nodes() == ((5, .4),)
    tool.clear.emit('clicked')
    assert tool.window.get_sensitive() and tool.settings.color_drift_reference is None
    tool.reset.emit('clicked')
    assert tool.settings == replace(settings, color_drift_nodes=())


def test_scopes_use_one_output_tick_and_do_not_change_render_settings(editor, tmp_path, monkeypatch):
    w = editor
    before, tick = w.history.current, w._preview_index
    w.proof.select('Interactive')
    monkeypatch.setattr(w, 'get_focus', lambda: w.output_area)
    assert w._shortcuts.activate('settings-scopes')
    dialog = w._scopes_dialog
    def ready():
        until(lambda: dialog.cancel is None, 25)
        assert dialog.result is not None, dialog.status.get_label()
    ready()
    assert 'Sampled preview' in dialog.description.get_label()
    assert f'Output frame {tick+1}' in dialog.description.get_label()
    assert 'Clipped shadows' in dialog.clipping.get_label()
    size = dialog.result.width, dialog.result.height
    for i, button in enumerate(dialog.charts):
        button.set_active(True)
        settle()
        assert dialog.chart == i and dialog.plot.get_width() > 0
    snapshot(w, tmp_path / 'scopes.png')
    dialog.stage.set_selected(0)
    ready()
    assert (dialog.result.width, dialog.result.height) != size
    assert w.history.current == before and w._preview_index == tick
    dialog.force_close()
    until(lambda: not w._scopes_dialog)


def test_changing_scope_stage_cancels_the_old_worker(editor, monkeypatch):
    from timelapse_maker import scopes_ui
    from test_frame_preview import png
    started, cancelled = threading.Event(), threading.Event()

    def work(_project, _sequence, _root, runner, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        if kwargs['view'] == 'output':
            started.set()
            if runner._cancelled.wait(5):
                cancelled.set()
            raise ValueError('This result is stale')
        return {'source_index': 3}, png()

    monkeypatch.setattr(scopes_ui, 'frame_preview', work)
    dialog = scopes_ui.ScopesDialog(editor)
    dialog.present(editor)
    until(started.is_set)
    dialog.stage.set_selected(0)
    until(lambda: dialog.cancel is None)
    assert cancelled.is_set() and dialog.result.shadows == 48
    assert 'stale' not in dialog.status.get_label()
    dialog.force_close()
