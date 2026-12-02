"""Focused checks for the human-reviewed sequence/timeline start controls."""
import pytest
from test_workflow_timeline_revision import editor_factory


@pytest.mark.parametrize('combined', [False, True])
def test_sequence_start_does_not_jump_to_first_clip(editor_factory, combined):
    from timelapse_maker.timeline_ui import TimelineEditor
    editor, _ = editor_factory(combined)
    first, second = editor.timeline.spans
    editor.seek(second.start_frame + 2)
    editor.owner._set_play_all(True)
    assert TimelineEditor.to_sequence_start(editor)
    assert editor.owner.active_ref == second.reference
    assert editor.owner._preview_index == 0
    assert not editor.owner._play_all
    assert TimelineEditor.to_start(editor)
    assert editor.owner.active_ref == first.reference
    assert editor.owner._preview_index == 0


def test_sequence_start_without_active_clip_does_not_seek(editor_factory):
    from timelapse_maker.timeline_ui import TimelineEditor
    editor, _ = editor_factory(False)
    index = editor.owner._preview_index
    editor.owner.active_ref = None
    assert not TimelineEditor.to_sequence_start(editor)
    assert editor.owner._preview_index == index
