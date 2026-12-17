"""One GUI transaction through the running-session edit adapter."""
import pytest
from timelapse_maker.app import Gdk, GdkPixbuf, Gio
from timelapse_maker.gui_control import GuiControl
from test_relink_ui import window_for_test, settle
from test_workspace import wait_preview
from test_m3_viewer import until

pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='requires guarded GTK')


def test_gui_transfer_is_one_undo_step(tmp_path):
    folder = tmp_path / 'photos'; folder.mkdir()
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 640, 480)
    image.fill(0x557799ff)
    for prefix in ('A', 'B', 'C'):
        for index in range(2): image.savev(str(folder / f'{prefix}{index:03}.png'), 'png', [], [])
    window = window_for_test(full=True)
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(folder)), 0, 0); wait_preview(window)
        window._confirm_import(); settle()
        control = GuiControl(window)

        def request(action, values):
            until(lambda: not control._busy())
            return control({'action': action, 'arguments': {'session_id': window.history.session_id,
                'expected_revision': window.history.revision, **values},
                'read_roots': [str(tmp_path)], 'write_roots': [str(tmp_path)]})

        request('edit', {'patch': {'clip': 1, 'crop': {'crop_enabled': True, 'crop_width': 320, 'crop_height': 240}}})
        before = window.history.current; revision = window.history.revision
        request('edit', {'patch': {'framing_transfer': {'source': 1, 'targets': [2, 3], 'tools': ['crop']}}})
        assert window.history.revision == revision + 1
        assert all(window.history.current.settings_for(ref).crop_width == 320
                   for ref in before.selected_sequences)
        request('history', {'action': 'undo'})
        assert window.history.current == before
    finally:
        window.destroy(); settle()
