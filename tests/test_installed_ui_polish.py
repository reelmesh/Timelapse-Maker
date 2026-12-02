"""Opt-in installed GTK presentation smoke check; primary guarded queue only."""
import hashlib
import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_INSTALLED_CHECK'),
                               reason='installed qualification only')


def test_installed_ui_polish_layout(tmp_path, monkeypatch):
    import timelapse_maker.app as app
    from test_m3_viewer import image_sequence, snapshot
    from test_relink_ui import settle, window_for_test
    from test_workspace import wait_preview

    package = Path(app.__file__).resolve().parent
    assert package.is_relative_to('/app/')
    record = Path(__file__).resolve().parents[1] / 'benchmarks/engine/ui-polish-validation-2026-11-30.json'
    hashes = json.loads(record.read_text())['source_sha256']
    assert set(hashes) == {'app.py', 'workspace.css', 'pan_zoom_ui.py',
                           'straighten_ui.py', 'warp_ui.py', 'lens_ui.py'}
    for name, digest in hashes.items():
        assert hashlib.sha256((package / name).read_bytes()).hexdigest() == digest, name
    source = image_sequence(tmp_path)
    window = window_for_test(full=True)
    settings = window.settings_store
    remembered = {key: settings.get_user_value(key)
                  for key in ('last-input-folder', 'last-output-folder')}
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, app.Gio.File.new_for_path(str(source)), 0, 0)
        wait_preview(window)
        for width, height in ((1440, 960), (1180, 760)):
            window.set_default_size(width, height); settle()
            assert (window.get_width(), window.get_height()) == (width, height)
            for button in [item[0] for item in window._toolbar_buttons] + [window.tabs['Export']]:
                assert button.get_mapped() and button.get_valign() == app.Gtk.Align.CENTER
                valid, bounds = button.compute_bounds(button.get_parent())
                assert valid and bounds.get_height() > 0
                assert abs(bounds.get_y() + bounds.get_height() / 2 - button.get_parent().get_height() / 2) <= 1
            window.tabs['Sequences'].set_active(True); settle()
            right = 0
            for value in window.detail_values:
                valid, bounds = value.compute_bounds(window)
                assert valid and value.get_mapped() and bounds.get_width() > 0
                assert bounds.get_x() >= right
                right = bounds.get_x() + bounds.get_width()
                assert right <= width
            window.tabs['Framing'].set_active(True); settle()
            for tool in ('crop', 'pan_zoom', 'straighten', 'warp', 'lens'):
                window.framing_tool.set_active_id(tool); settle()
                panel = window.crop_panel if tool == 'crop' else getattr(window, tool + '_editor')
                assert panel.get_mapped() and panel.get_width() > 0 and panel.get_height() > 0
            window.tabs['Export'].set_active(True); settle()
            assert window.workspace.get_visible_child_name() == 'Export'
            for column in (window.delivery_settings, window.delivery_review):
                valid, bounds = column.compute_bounds(window)
                assert valid and column.get_mapped() and bounds.get_width() > 0
                assert bounds.get_x() >= 0 and bounds.get_x() + bounds.get_width() <= width
        snapshot(window, tmp_path / 'installed-ui-polish-compact-export.png')
    finally:
        window._stop_background_work(); window.destroy(); settle()
        for key, value in remembered.items():
            if value is None: settings.reset(key)
            else: settings.set_value(key, value)
        settings.apply()
        app.Gio.Settings.sync()
