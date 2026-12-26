"""The desktop bridge must target the widget that actually shows the requested image."""
import pytest

from timelapse_maker.app import Gdk
from timelapse_maker.gui_control import GuiControl
from test_proof_gui import editor, ready
from test_relink_ui import settle
from test_workspace import wait_preview


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


def test_output_zoom_pan_and_capture_follow_visible_result(editor):
    gui = GuiControl(editor)
    original = gui.inspect()
    gui._viewer({'workspace': 'Export'})
    settle()
    wait_preview(editor)
    gui._viewer({'view': 'output', 'zoom': 'actual'})
    ready(editor)
    state = gui.inspect()
    assert state['view_revision'] != original['view_revision']
    assert state['viewer']['quality'] == '1:1' and state['viewer']['final_result']
    views = state['viewer']['viewports']
    assert views['output']['visible'] and not views['source']['visible']
    assert views['output']['scale'] == 1
    gui._viewer({'view': 'output', 'pan': [-40, 0]})
    ready(editor)
    shifted = gui.inspect()
    assert shifted['view_revision'] != state['view_revision']
    assert shifted['viewer']['viewports']['output']['center_x'] > views['output']['center_x']
    for area in (editor.export_preview, editor.preview_area):
        if area is editor.preview_area:
            assert editor._select_edit_tool('retime')
            wait_preview(editor)
            ready(editor)
        settle()
        capture = gui._capture('output')
        assert capture['width'] == area.get_width() and capture['height'] == area.get_height()
        assert capture['view'] == 'output' and capture['png_base64']
        with pytest.raises(RuntimeError, match='hidden'):
            gui._capture('source')
        with pytest.raises(ValueError, match='source or output'):
            gui._viewer({'view': 'source', 'zoom': 'fit'})
    gui._viewer({'view': 'output', 'zoom': 'fit'})
    assert gui.inspect()['viewer']['viewports']['output']['scale'] == 0
    assert gui.inspect()['revision'] == original['revision']


def test_capture_rejects_last_photo_while_a_new_one_is_pending(editor, monkeypatch):
    gui = GuiControl(editor)
    ready(editor)
    current = gui.inspect()
    assert current['viewer']['preview_ready']
    monkeypatch.setattr(editor, '_shown_path', editor._preview_sequence().frames[0])
    assert editor._shown_path != editor._preview_path
    stalled = gui.inspect()
    assert not stalled['viewer']['preview_ready'] and stalled['view_revision'] == current['view_revision']
    with pytest.raises(RuntimeError, match='still loading'):
        gui._capture('output')
