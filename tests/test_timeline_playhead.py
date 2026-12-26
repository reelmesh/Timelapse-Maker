"""Timeline readouts and marker navigation using two short clips, without decoding media."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from timelapse_maker.app import Gdk, Gtk
from timelapse_maker.timeline_ui import TimelineEditor, format_timecode
from timelapse_maker.variants import edit_variant, select
from timelapse_maker.window_lifetime import release_controllers
from test_timeline import project_for, sequence


pytestmark = pytest.mark.skipif(Gdk.Display.get_default() is None, reason='guarded Wayland only')


@pytest.fixture
def transport():
    sources = [sequence('A', 10), sequence('B', 7)]
    project = project_for(*sources)
    b, a = project.selected_sequences
    project = project.with_markers(b, [2]).with_markers(a, [4])
    owner = SimpleNamespace(project=project, sequences=sources, active_ref=a, _rendering=False,
                            _preview_timing=True, _preview_index=1, deliver_timeline_slot=Gtk.Box(),
                            _edit_name=lambda clip: clip.prefix)
    owner._project_from_ui = lambda: owner.project
    editor = TimelineEditor(owner)
    try:
        editor.sync()
        yield editor
    finally:
        if editor.get_parent():
            owner.deliver_timeline_slot.remove(editor)
        editor.close()
        release_controllers(editor.area)


def test_scrubbing_updates_cross_clip_timecodes_and_holds_without_remapping_markers(transport, monkeypatch):
    editor, owner = transport, transport.owner
    assert editor.markers() == [2, 10]
    monkeypatch.setattr(editor, '_marker_frames', lambda *_: pytest.fail('remapped markers during a scrub'))
    for tick in range(14):
        frame = editor.timeline.locate(tick)
        owner.active_ref = frame.span.reference
        owner._preview_index, owner._preview_timing = frame.local_frame, frame.span.timing
        editor.sync_position()
        assert editor.position == tick
        assert editor.timecode.get_text() == format_timecode(tick, 24)
        assert editor.clip_timecode.get_text() == 'Clip ' + format_timecode(frame.local_frame, 24)
        assert editor.frame_info.get_text() == f'Frame {tick + 1} / 14'
        assert editor.marker_button.has_css_class('on-marker') == (tick in (2, 10))
        assert frame.hold == (tick in (6, 7, 8, 12, 13))
    # Browsing the last source photo of B maps to its first moving tick, before the hold.
    owner.active_ref = editor.timeline.spans[0].reference
    owner._preview_index, owner._preview_timing = 3, None
    editor.sync_position()
    assert editor.position == 4 and editor.frame_info.get_text() == 'Frame 5 / 14'


def test_reorder_variants_and_duration_changes_refresh_labels_markers_and_snap_targets(transport):
    editor, owner = transport, transport.owner
    b, a = owner.project.selected_sequences
    owner.project = edit_variant(owner.project, {'action': 'duplicate', 'name': 'Portrait'})
    owner.deliver_timeline_slot.append(editor)
    editor.sync()
    assert editor.status.get_text() == '2 of 2 sequences included'
    assert not editor.mode_box.get_visible() and editor.position == 10
    owner.project = select(owner.project, 'master')
    timings = dict(owner.project.timings)
    timings[b] = replace(timings[b], hold_seconds=5/24)
    owner.project = replace(owner.project, timings=tuple(timings.items()))
    editor.sync()
    assert editor.position == 12 and editor.frame_info.get_text() == 'Frame 13 / 16'
    assert editor.markers() == [2, 12]
    assert 12 in editor._snap_targets(playhead=False) and 10 not in editor._snap_targets(playhead=False)
    owner.deliver_timeline_slot.remove(editor)
    owner.project = owner.project.move_sequence(a, -1)
    editor.sync()
    assert editor.mode_box.get_visible() and editor.status.get_text().startswith('Selected A')
    assert editor.position == 1 and editor.markers() == [1, 7]
    owner.project = owner.project.with_markers(a, []).with_included(a, False)
    editor.sync()
    assert editor.markers() == [2] and not editor.marker_button.has_css_class('on-marker')
    assert editor.frame_info.get_text() == 'Selected clip is not exported'
    assert editor.clip_timecode.get_text() == '' and editor.status.get_text() == ''


def test_duplicate_edits_with_identical_files_keep_independent_playheads(transport):
    editor, owner = transport, transport.owner
    original = owner.active_ref
    owner.project = owner.project.duplicate_edit(original)
    owner.sequences = owner.project.ordered_sequences(owner.sequences)
    owner.active_ref = owner.project.active_sequence
    editor.sync()
    assert owner.active_ref.source_ref == original and owner.active_ref != original
    assert editor.markers() == [2, 10, 15] and editor.position == 15
    owner.active_ref = original
    editor.sync_position()
    assert editor.position == 10 and editor.marker_button.has_css_class('on-marker')
    assert editor.frame_info.get_text() == 'Frame 11 / 19'
