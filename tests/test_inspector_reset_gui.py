"""A row's Reset in the real window: that tool's settings return to defaults on the clip, as one undo step."""
import pytest

from timelapse_maker.app import Gdk, Gio
from timelapse_maker.engine import RenderSettings
from test_relink_ui import settle, window_for_test
from test_transform_gui import _photos
from test_workspace import wait_preview

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK runtime')


def test_reset_returns_one_tool_to_defaults_as_one_undo_step(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(_photos(tmp_path / 'clip'))), 0, 0); wait_preview(window)
        window._confirm_import(); settle(); wait_preview(window)
        window._page_buttons['Edit'].set_active(True); settle(); wait_preview(window)
        editor = window.transform_editor
        editor.enabled.set_active(True); settle()
        editor.fields['x'].set_value(100); settle()
        window._set_crop((10, 10, 200, 120)); window._commit_project_from_ui(); settle()
        edited = window._settings()
        assert edited.transform_enabled and edited.transform_position != (0, 0) and edited.crop_enabled
        revision = window.history.revision

        window.inspector.rows['transform'].reset.emit('clicked'); settle(); wait_preview(window)
        reset = window._settings()
        defaults = RenderSettings()
        assert (reset.transform_enabled, reset.transform_position) == (defaults.transform_enabled, defaults.transform_position)
        assert not window.inspector.rows['transform'].switch.get_active()
        assert editor.fields['x'].get_value() == 0
        assert window.inspector.rows['transform'].summary.get_text() == 'Off'
        assert (reset.crop_enabled, reset.crop_width) == (True, 200)   # other tools keep their edits
        assert window.history.revision == revision + 1

        window.inspector.rows['transform'].reset.emit('clicked'); settle()   # already at defaults: no new step
        assert window.history.revision == revision + 1

        window._undo_project(); settle(); wait_preview(window)
        assert window._settings().transform_position == edited.transform_position
        assert window.inspector.rows['transform'].switch.get_active()
    finally:
        window._stop_background_work(); window.destroy(); settle()
