"""Opt-in GTK layout audit for a disposable scaled Wayland output and private XDG state."""
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

from timelapse_maker.app import Gdk, Gio, Gtk
from timelapse_maker.ui_scale import fitting_scale

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from test_installed_ui_polish import _bounds  # noqa: E402
from test_m3_viewer import snapshot, until  # noqa: E402
from test_relink_ui import window_for_test, require_drawn, settle  # noqa: E402
from test_workspace import wait_preview  # noqa: E402


@pytest.mark.parametrize('large', [False, True])
def test_display(tmp_path, monkeypatch, large):
    target = os.environ.get('PTM_VIRTUAL_DISPLAY')
    if not target or os.environ.get('GSETTINGS_BACKEND') != 'keyfile':
        pytest.skip('Use a private display with isolated preferences')
    width, height, scale = map(float, target.split('x'))
    monitor, = Gdk.Display.get_default().get_monitors()
    assert monitor.get_connector() == 'Meta-0' and monitor.get_model() == 'MetaVirtualMonitor'
    area = monitor.get_geometry()
    assert (area.width, area.height) == (round(width / scale), round(height / scale))
    assert monitor.get_scale() == scale
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'preferences'))
    # Use a copy of the same JPEG as the approved Crop prototype.
    folder = tmp_path / 'Study'
    folder.mkdir()
    first = folder / 'Study001.jpg'
    shutil.copyfile(ROOT / 'docs/design/workspace/assets/source-0.png', first)
    for i in range(2, 41):
        (folder / f'Study{i:03d}.jpg').hardlink_to(first)
    settings = Gtk.Settings.get_default()
    original = settings.props.gtk_xft_dpi
    dpi = round((original if original > 0 else 96 * 1024) * (1.25 if large else 1))
    settings.props.gtk_xft_dpi = dpi
    w = window_for_test(full=True)
    monkeypatch.setattr(w, '_preview_cache_root', lambda: tmp_path / 'cache' / 'preview')
    monkeypatch.setattr(w, 'render_cache_folder', lambda: tmp_path / 'cache' / 'effects')
    metrics = dict(physical=[width, height], logical=[area.width, area.height], scale=scale, large=large, screens={})

    def record(name, **widgets):
        settle()
        assert snapshot(w, tmp_path / f'{name}.png', scale=scale) == (width, height)
        bounds = {key: _bounds(widget, w) for key, widget in dict(page=w.page_bar, **widgets).items()}
        metrics['screens'][name] = bounds
        (tmp_path / 'display.json').write_text(json.dumps(metrics, indent=2))
        print('Measured', name, {k: (round(r - l), round(b - t)) for k, (l, t, r, b) in bounds.items()}, flush=True)

    try:
        w.maximize()
        until(w.is_maximized)
        require_drawn(w)
        interface = w.interface_scale.scale
        print('Display', target, large, (w.get_width(), w.get_height()), interface, settings.props.gtk_xft_dpi, flush=True)
        assert (w.get_width(), w.get_height()) == (area.width, area.height)
        assert interface == fitting_scale(area.width, area.height)
        assert settings.props.gtk_xft_dpi == round(dpi * interface)
        metrics.update(interface=interface, dpi=settings.props.gtk_xft_dpi)
        w._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0)
        wait_preview(w)
        w._confirm_import()
        wait_preview(w)
        record('media', inspector=w.frame_inspector)
        w._open_in_framing()
        wait_preview(w)
        w._set_crop((148, 88, 1200, 672))
        w._commit_project_from_ui()
        w.timeline_editor.seek(21)
        wait_preview(w)
        for tool in ('crop', 'color_drift', 'stabilize', 'crop'):
            assert w._rail_tool(tool)
            until(lambda: w.inspector.rows[tool].revealer.get_child_revealed())
            wait_preview(w)
            assert w.inspector.active == w.tool_rail.active == tool and w._preview_index == 21
            widgets = dict(timeline=w.timeline_editor, rail=w.rail_scroll, inspector=w.inspector)
            if tool == 'crop':
                widgets.update(source=w.preview_area, result=w.output_area)
            else:
                widgets.update(curves=w.curve_panel)
            record(tool, transport=w.timeline_editor.transport_header, **widgets)
            _bounds(w.inspector.rows[tool].header, w.inspector._scroller)
            assert all(row.expanded or row.revealer.get_height() == 0 for row in w.inspector.rows.values())
            assert not w.retime_editor.sequence_controls.get_mapped()
            for bar in ('transport', 'timeline'):
                assert metrics['screens'][tool][bar] == metrics['screens']['crop'][bar]
        w._page_buttons['Deliver'].set_active(True)
        wait_preview(w)
        record('deliver', timeline=w.timeline_editor, preview=w.export_preview,
               quality=next(label for label, *_ in w.proof.buttons if label.get_mapped()))
    finally:
        w._stop_background_work()
        w.destroy()
        settle()
        settings.props.gtk_xft_dpi = original
