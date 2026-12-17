"""One acceptance regression: Stop also cancels combined-timeline buffering."""
from test_gui_session_integration import live, args_for
from test_relink_ui import settle
from test_workspace import wait_preview


def test_gui_stop_cancels_combined_boundary_restart(live):
    window, endpoint, call, background = live
    call('edit', {**args_for(call()), 'patch': {'combine_sequences': True}})
    wait_preview(window); settle()
    state = call()
    call('viewer', {**args_for(state, view=True), 'patch': {'workspace': 'Framing'}})
    wait_preview(window); settle()
    editor = window.timeline_editor
    editor.sync()
    assert editor.timeline is not None and len(editor.timeline.spans) == 2
    first = editor.timeline.spans[0]
    assert editor.seek(first.end_frame - 1)
    wait_preview(window); settle()
    window._playback_closing += 1  # Hold the existing cleanup gate at the clip boundary.
    try:
        window._set_play_all(True)
        assert editor.boundary()
        token = editor._resume
        assert token is not None and not window.play_button.get_active()
        state = call()
        assert state['viewer']['preparing_playback'] and state['busy']
        stopped = call('playback', {**args_for(state), 'action': 'stop'})
        assert editor._resume is None and not editor.cancel_buffer.get_visible()
        assert not stopped['viewer']['playing']
    finally:
        window._playback_closing -= 1
    assert not editor._resume_ready(token)
    settle()
    assert not window._playing and not window.play_button.get_active()
