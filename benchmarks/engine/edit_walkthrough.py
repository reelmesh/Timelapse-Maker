"""Guarded installed Wayland walkthrough from docs/plan/WORKSPACE.md.

Run the installed harness on this file alone. PTM_WALKTHROUGH_TICK is a zero-based
interior photo index. PTM_WALKTHROUGH_CAPTURES optionally names an existing private
directory outside the checkout, mounted writable in the sandbox. Never save captures
to the report tree. Gesture and key handlers run in GTK, without desktop input injection.
"""
from collections import Counter
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory, mkdtemp

import pytest

if not os.environ.get('PTM_INSTALLED_CHECK'):
    pytest.skip('installed camera qualification only', allow_module_level=True)

from timelapse_maker import app

# The installed harness deliberately excludes the source checkout from PYTHONPATH.
# Resolve the application package before making the benchmark helpers importable.
assert Path(app.__file__).resolve().is_relative_to('/app')
sys.path.append(str(Path(__file__).resolve().parents[2]))
from benchmarks.engine.camera_guard import camera_sequence
from benchmarks.engine.live_workflow import pump, settle, shoot, wait_preview
from test_installed_keyboard import press
from test_m3_viewer import snapshot
from timelapse_maker.activity_ui import Activity
from timelapse_maker.app import Gdk, Graphene, Gtk
from timelapse_maker.framing_pipeline import stage_settings
from timelapse_maker.proof import proof_settings
from timelapse_maker.ui_scale import current_scale
from timelapse_maker.viewer import result_viewer, viewport, visible_tiles


CTRL = Gdk.ModifierType.CONTROL_MASK
CROP = 248, 140, 4096, 2304
FINAL = 'Final result'


def _captures():
    location = os.environ.get('PTM_WALKTHROUGH_CAPTURES')
    if not location:
        return None
    directory = Path(location)
    assert directory.is_absolute() and directory.is_dir()
    directory = directory.resolve(strict=True)
    assert directory.stat().st_uid == os.getuid() and not directory.stat().st_mode & 0o077
    assert not directory.is_relative_to(Path(__file__).resolve().parents[2])
    assert not any((p / '.git').exists() for p in (directory, *directory.parents))
    return Path(mkdtemp(prefix='edit-', dir=directory))


def _drag(widget):
    gesture, = (c for c in widget.observe_controllers()
                if isinstance(c, Gtk.GestureDrag) and c.get_button() == Gdk.BUTTON_PRIMARY)
    return gesture


def _position(w, widget):
    ok, point = widget.compute_point(w, Graphene.Point())
    assert ok and widget.get_mapped() and widget.get_height() > 0
    return round(point.y)


def _selected(w, tool, report):
    settle()
    rail, inspector = w.tool_rail, w.inspector
    row = inspector.rows[tool]
    assert rail.active == inspector.active == tool and rail.buttons[tool].get_active()
    assert row.expanded and row.has_css_class('active') and row.header.get_mapped()
    assert row.switch.get_active() and getattr(w._settings(), tool + '_enabled')
    assert row.dot.get_visible() and rail._dots[tool].get_visible() and row.summary.get_label() != 'Off'
    if tool != 'crop':
        assert w.curve_panel.get_mapped() and w.curve_stack.get_visible_child_name() == tool
        assert w.cleanup_editors[tool].graph.get_mapped()
    else:
        assert not w.curve_panel.get_mapped() and w.output_area.get_mapped()
    timeline = w.timeline_editor
    positions = _position(w, timeline.transport_header), _position(w, timeline)
    report['layout'].append((tool, *positions))
    first = report['layout'][0][1:]
    assert all(abs(a - b) <= 1 for a, b in zip(positions, first)), 'Transport or timeline moved'


def _view(w):
    view = viewport(w, result_viewer(w))
    return view.scale, view.center_x, view.center_y


def _proof(w, tick, ref, expected_view, stage=FINAL):
    """Wait for the real key, displayed label, current source and all visible tiles to agree."""
    p, area = w.proof, result_viewer(w)
    target = w.tool_settings.settings if w.tool_settings.mode else w._settings()
    if stage == 'Through Crop':
        target = proof_settings(stage_settings(target, 'crop', output=True), False)

    def ready():
        return (p.runner is None and p.images and p.key and p.key[0] is area
                and p.key[2:6] == (w._still_generation, tick, target, stage)
                and p.status == 'Ready · ' + stage and not w._still_runner)
    assert pump(ready, 35), f'No paused proof at {stage}, frame {tick}'
    settle()
    assert ready() and not w._playing and w._preview_index == w.timeline_editor.position == tick
    source = w._preview_sequence()
    current = w.active_ref == ref and w._shown_path == w._preview_path == source.frames[tick]
    assert current and p.key[1:3] == (id(source), w._still_generation)
    assert any(label.get_mapped() and label.get_text() == p.status for label, *_ in p.buttons)
    assert ('All corrections applied' in p.detail) == (stage == FINAL)
    if expected_view is None:
        assert p.quality == 'Auto' and p.images[0][0] is None
        return
    assert _view(w) == expected_view and p.quality == '1:1'
    assert area.view_label.get_mapped() and area.view_label.get_text() == '100%'
    width, height = area.get_width(), area.get_height()
    canvas = w._viewer_bounds(area)
    geometry = w._viewer_geometry(area, width, height, *canvas)
    assert geometry[2] == 1
    assert tuple(region for region, _ in p.images) == visible_tiles(width, height, *canvas, geometry)


def _pixels(w):
    """A fixed grid in output coordinates, even if Edit and Deliver use different tiles."""
    area = result_viewer(w)
    assert w._viewer_bounds(area) == CROP[2:]
    _, cx, cy = _view(w)
    points = [(round(cx * CROP[2]) + dx, round(cy * CROP[3]) + dy)
              for dy in range(-32, 33, 4) for dx in range(-32, 33, 4)]
    samples = {}
    for (x, y, width, height), image in w.proof.images:
        reader = Gdk.TextureDownloader.new(image)
        reader.set_format(Gdk.MemoryFormat.R8G8B8)
        raw, stride = reader.download_bytes()
        data = raw.get_data()
        for u, v in points:
            if x <= u < x + width and y <= v < y + height:
                offset = (v - y) * stride + (u - x) * 3
                samples[u, v] = data[offset:offset + 3]
    assert len(samples) == len(points)
    return b''.join(samples[point] for point in points)


def _exposure(w, tick):
    ramp = w.ramp_editor
    assert pump(lambda: ramp.points and ramp.playhead == tick and ramp.add_button.get_sensitive(), 15)
    press(w, Gdk.KEY_3, CTRL)
    assert w.get_focus() is ramp.graph
    press(w, Gdk.KEY_n)
    settle()
    assert ramp.selected == tick and w._settings().ramp_nodes == ((tick, 0.),)
    gesture, revision = _drag(ramp.graph), w.history.revision
    x, y = ramp._node_xy(tick, 0.)
    dy = -.25 * ramp._scale
    gesture.emit('drag-begin', x, y)
    gesture.emit('drag-update', 0., dy)
    assert ramp._draft == ((tick, .25),)
    press(w, Gdk.KEY_Escape)
    gesture.emit('drag-end', 0., dy)
    assert ramp._draft is None and w.history.revision == revision and w._settings().ramp_nodes == ((tick, 0.),)
    gesture.emit('drag-begin', x, y)
    for i in range(1, 101):
        gesture.emit('drag-update', 0., dy * i / 100)
    assert w.history.revision == revision
    gesture.emit('drag-end', 0., dy)
    assert w.history.revision == revision + 1 and w._settings().ramp_nodes == ((tick, .25),)


def _crop(w):
    area = w.preview_area
    assert w._draw_crop and viewport(w, area).scale == 0
    x, y, scale = w._viewer_geometry(area, area.get_width(), area.get_height(), *w._preview_size)
    gesture = _drag(area)
    gesture.emit('drag-begin', x + scale * CROP[0], y + scale * CROP[1])
    gesture.emit('drag-update', scale * CROP[2], scale * CROP[3])
    gesture.emit('drag-end', scale * CROP[2], scale * CROP[3])
    assert w._crop_rect() == CROP and not w._draw_crop


def _tasks(w, capture):
    menu, = (button for button, _ in w.proof.controls if button.get_mapped())
    menu.popup()
    button = menu.get_popover().get_child().get_last_child()
    assert pump(button.get_mapped, 5) and button.get_label() == 'Background tasks…'
    button.emit('clicked')
    assert pump(lambda: isinstance(w.get_visible_dialog(), Activity), 5)
    dialog = w.get_visible_dialog()
    try:
        settle()
        info, action = dialog.rows['proof']
        assert info.get_mapped() and action.get_mapped() and action.get_label() == 'Retry'
        assert all(text in info.get_text() for text in (w._preview_path.name, 'Ready · Final result',
                   'Applied · ', 'Exposure ramp', 'Colour drift', 'Crop'))
        assert not dialog.rows['delivery'][1].get_sensitive() and '1:1' in dialog.diagnostic.get_text()
        capture('tasks')
    finally:
        dialog.force_close()
        settle()
    assert dialog.timer is None and w.get_visible_dialog() is None


def _walk(w, tick, capture, report):
    ref = w.active_ref
    assert w.timeline_editor.seek(tick - 1)
    settle()
    wait_preview(w)
    press(w, Gdk.KEY_4, CTRL)
    assert w.get_focus() is w.timeline_editor.area
    press(w, Gdk.KEY_Right)
    assert w._preview_index == tick
    w.tool_rail.buttons['ramp'].set_active(True)
    _proof(w, tick, ref, None)
    _selected(w, 'ramp', report)
    press(w, Gdk.KEY_2, CTRL)
    assert w.get_focus() is w.preview_area
    press(w, Gdk.KEY_1)
    press(w, Gdk.KEY_Right)
    press(w, Gdk.KEY_Down)
    view = report['view'] = _view(w)
    assert view[0] == 1 and view[1] > .5 and view[2] > .5
    _exposure(w, tick)
    _proof(w, tick, ref, view)
    capture('exposure')

    w.inspector.rows['color_drift'].header.emit('clicked')
    _proof(w, tick, ref, view)
    _selected(w, 'color_drift', report)
    assert w._settings().ramp_nodes == ((tick, .25),) and w._settings().ramp_enabled
    capture('colour')
    press(w, Gdk.KEY_c)
    settle()
    _crop(w)
    _proof(w, tick, ref, view, 'Through Crop')
    _selected(w, 'crop', report)
    capture('crop')

    press(w, Gdk.KEY_e)
    _proof(w, tick, ref, view)
    _selected(w, 'ramp', report)
    press(w, Gdk.KEY_5, CTRL)
    assert w.get_focus() is w.inspector.rows['ramp'].header
    press(w, Gdk.KEY_3, CTRL)
    press(w, Gdk.KEY_n)
    original, old_pixels = w.history.current, _pixels(w)
    settings = original.settings_for(ref)
    assert settings.ramp_enabled and settings.color_drift_enabled and settings.crop_enabled
    assert settings.ramp_nodes == ((tick, .25),)
    press(w, Gdk.KEY_Up)
    assert w._settings().ramp_nodes == ((tick, .35),)
    _proof(w, tick, ref, view)
    edited, revision, pixels = w.history.current, w.history.revision, _pixels(w)
    report['nudge_changes'] = sum(a != b for a, b in zip(pixels, old_pixels))
    assert report['nudge_changes'] > 0
    capture('graph')

    press(w, Gdk.KEY_backslash, code=51)
    assert w.tool_settings.mode == 'before'
    _proof(w, tick, ref, view, 'Before · Exposure ramp')
    temporary = w.proof.key[4]
    assert not temporary.ramp_enabled and temporary.color_drift_enabled and temporary.crop_enabled
    report['before_changes'] = sum(a != b for a, b in zip(pixels, _pixels(w)))
    assert report['before_changes'] > 0
    capture('before')
    w._window_key_released(None, Gdk.KEY_backslash, 51, 0)
    assert w.tool_settings.mode is None and w.history.revision == revision and w.history.current == edited
    _proof(w, tick, ref, view)
    report['release_differences'] = sum(a != b for a, b in zip(pixels, _pixels(w)))
    assert not report['release_differences']
    press(w, Gdk.KEY_z, CTRL)
    _proof(w, tick, ref, view)
    report['undo_differences'] = sum(a != b for a, b in zip(old_pixels, _pixels(w)))
    assert w.history.current == original and w.proof.key[4] == settings and not report['undo_differences']
    capture('undo')
    _tasks(w, capture)
    press(w, Gdk.KEY_3, Gdk.ModifierType.ALT_MASK)
    assert w.tabs['Export'].get_active()
    _proof(w, tick, ref, view)
    assert result_viewer(w) is w.export_preview and w.proof.key[4] == settings
    report['delivery_differences'] = sum(a != b for a, b in zip(old_pixels, _pixels(w)))
    report['channels'] = len(old_pixels)
    assert not report['delivery_differences'] and w.history.current == original
    capture('deliver')


def test_installed_edit_walkthrough(tmp_path, monkeypatch):
    originals = camera_sequence(tmp_path, desktop=True, cpu_preview=True)
    assert os.environ['PTM_TEST_RENDERER'] == '/app/bin/timelapse-render'
    tick = int(os.environ.get('PTM_WALKTHROUGH_TICK', '4'))
    assert 1 <= tick <= originals.frame_count - 2
    count = max(9, tick + 2)
    captures = _captures()
    report = dict(photos=count, tick=tick, layout=[], phases=Counter(), captures=0)
    try:
        with TemporaryDirectory(dir=tmp_path) as directory:
            root = Path(directory)
            monkeypatch.setenv('XDG_STATE_HOME', str(root / 'state'))
            monkeypatch.setenv('TIMELAPSE_HW_DECODE', '0')
            with shoot(root, monkeypatch, count, 'exclusive') as (w, trace, _):
                def capture(name):
                    if captures:
                        snapshot(w, captures / (name + '.png'))
                        report['captures'] += 1

                def status(label, _):
                    if label.get_mapped():
                        phase = label.get_text().split(' · ')[0]
                        if phase in ('Interactive', 'Refining', 'Ready', 'Previewing', 'Analyzing'):
                            report['phases'][phase] += 1

                report.update(viewport=(w.get_width(), w.get_height()), scale=current_scale(),
                              surface_scale=w.get_surface().get_scale())
                handlers = [(label, label.connect('notify::label', status)) for label, *_ in w.proof.buttons]
                try:
                    _walk(w, tick, capture, report)
                finally:
                    for label, handler in handlers:
                        label.disconnect(handler)
                    report.update(worst_heartbeat_ms=max(trace.gaps, default=0), paints=len(trace.paints))
                assert report['phases']['Interactive'] and report['phases']['Refining'] and report['phases']['Ready']
                assert all(Path(module.__file__).resolve().is_relative_to('/app') for name, module in sys.modules.copy().items()
                           if name.startswith('timelapse_maker.') and getattr(module, '__file__', None))
    finally:
        (tmp_path / 'walkthrough.json').write_text(json.dumps(report, indent=2))
