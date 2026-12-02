"""Ordered-pool navigation and transport state, without media or a GTK window."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker.operations import project_timeline
from test_timeline import project_for, sequence


def test_output_mode_does_not_change_timeline_order_or_clock():
    sequences = [sequence('A', 10), sequence('B', 7)]
    project = project_for(*sequences)
    timeline = project_timeline(project, sequences)
    separate = replace(project, combine_sequences=False)
    assert project_timeline(separate, sequences) == timeline
    assert project_timeline(separate.move_sequence(timeline.spans[0].reference, 1), sequences).spans[0].clip_id == timeline.spans[1].clip_id
    assert len(project_timeline(separate, sequences, clip_id=timeline.spans[0].clip_id).spans) == 1


@pytest.fixture
def editor_factory(monkeypatch):
    gi = pytest.importorskip('gi')
    gi.require_version('Gtk', '4.0')
    gi.require_version('Gdk', '4.0')
    from timelapse_maker.timeline_ui import GLib, TimelineEditor

    class Editor:
        position = TimelineEditor.position
        cancel_resume = TimelineEditor.cancel_resume
        seek = TimelineEditor.seek
        boundary = TimelineEditor.boundary
        _resume_ready = TimelineEditor._resume_ready
        move = TimelineEditor.move

        def sync(self):
            self.timeline = project_timeline(self.owner._project_from_ui(), self.owner.sequences)

    callbacks = []
    monkeypatch.setattr(GLib, 'timeout_add', lambda *args: callbacks.append(args))

    def create(combined):
        sequences = [sequence('A', 10), sequence('B', 7)]
        project = replace(project_for(*sequences), combine_sequences=combined)
        timeline = project_timeline(project, sequences)
        first = timeline.spans[0]
        project = replace(project, active_sequence=first.reference)
        owner = SimpleNamespace(sequences=sequences, active_ref=first.reference,
            _play_all=False, _rendering=False, _preview_index=first.timing.output_frames - 1,
            _preview_timing=first.timing, _image_executor=object(),
            _playback_closing=False, _playback_building=False, _still_runner=None,
            _finish_crop_entry=lambda: True, _clear_playback=lambda: None,
            _update_preview=lambda: None, _wants_exposure=lambda: False,
            tabs={'Timing': SimpleNamespace(get_active=lambda: True)},
            framing_tool=SimpleNamespace(get_active_id=lambda: 'crop'),
            retime_tool=SimpleNamespace(get_active=lambda: True),
            deflicker_tool=SimpleNamespace(get_active=lambda: False))
        owner._set_play_all = lambda active: setattr(owner, '_play_all', active)
        owner.play_button = SimpleNamespace(active=True)
        owner.play_button.set_active = lambda active: setattr(owner.play_button, 'active', active)
        editor = Editor()
        editor.owner, editor.timeline, editor._project = owner, timeline, project
        editor._resume, editor._resuming = None, False
        editor.cancel_buffer = SimpleNamespace(visible=False)
        editor.cancel_buffer.set_visible = lambda visible: setattr(editor.cancel_buffer, 'visible', visible)
        owner._project_from_ui = lambda: editor._project

        def apply(project):
            editor.cancel_resume()  # Project application also cancels stale transport work.
            editor._project = project
            owner.active_ref = project.active_sequence
            owner._preview_timing = next(s.timing for s in timeline.spans if s.reference == owner.active_ref)

        owner._apply_project = apply
        owner._move_sequence = lambda ref, direction: apply(editor._project.move_sequence(ref, direction))
        return editor, callbacks

    return create


@pytest.mark.parametrize('combined', [False, True])
def test_normal_play_stays_local_and_play_all_crosses_and_wraps(editor_factory, combined):
    editor, callbacks = editor_factory(combined)
    owner = editor.owner
    first, second = editor.timeline.spans
    assert not editor.boundary()
    assert owner.active_ref == first.reference
    owner._set_play_all(True)
    assert editor.boundary()
    assert owner.active_ref == second.reference and owner._preview_index == 0
    assert owner._play_all and editor.cancel_buffer.visible
    assert not owner.play_button.active
    assert callbacks[-1][1](callbacks[-1][2]) is False
    assert owner.play_button.active and owner._play_all
    assert editor._resume is None and not editor.cancel_buffer.visible
    owner._preview_index = second.timing.output_frames - 1
    assert editor.boundary()
    assert owner.active_ref == first.reference and owner._preview_index == 0
    editor.cancel_resume()
    assert not owner._play_all
    assert callbacks[-1][1](callbacks[-1][2]) is False
    assert not owner.play_button.active


@pytest.mark.parametrize('combined', [False, True])
def test_manual_seek_and_reorder_return_to_sequence_loop(editor_factory, combined):
    editor, _ = editor_factory(combined)
    owner = editor.owner
    first, second = editor.timeline.spans
    owner._set_play_all(True)
    assert editor.seek(second.start_frame)
    assert owner.active_ref == second.reference
    assert not owner._play_all and not owner.play_button.active
    owner._set_play_all(True)
    editor.move(-1)
    assert not owner._play_all
    assert [s.clip_id for s in editor.timeline.spans] == [second.clip_id, first.clip_id]


def test_failed_crossing_cancels_play_all(editor_factory):
    editor, callbacks = editor_factory(False)
    editor.owner._set_play_all(True)
    editor.owner._finish_crop_entry = lambda: False
    assert editor.boundary()
    assert not editor.owner._play_all and not editor.owner.play_button.active
    assert not callbacks and editor._resume is None
