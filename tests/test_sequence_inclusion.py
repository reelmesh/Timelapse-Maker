import json
from dataclasses import replace
from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.operations import ProjectSession, project_from_editor
from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.engine import find_sequences
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from timelapse_maker.timeline import build_timeline, display_layout, display_to_output, output_to_display


def seq(prefix, count):
    root = Path('/inclusion-fixture')
    return Sequence(root, prefix, '.png', 0, 3, tuple(root / f'{prefix}{i:03}.png' for i in range(count)))


A, B, C, D = (SequenceRef('/inclusion-fixture', p, '.png', 0, 3) for p in 'ABCD')


def test_normalisation_appends_and_refills_slots():
    project = Project(selected_sequences=(C, A), sequence_order=(A, B, D))
    # A's slot is refilled by C (selected order wins), D stays, then missing-from-order A appended
    assert project.sequence_order == (C, B, D, A)
    assert {clip.reference for clip in project.clips} == {A, B, C, D}
    with pytest.raises(ValueError, match='duplicates'):
        Project(sequence_order=(A, A))
    with pytest.raises(ValueError, match='10,000'):
        Project(sequence_order=tuple(replace(A, first_number=i) for i in range(10001)))


def test_display_and_excluded_orders():
    plain = Project(selected_sequences=(B,)).with_clips((A, B, C))
    assert plain.display_order == (B, A, C) and plain.excluded_sequences == (A, C)
    ordered = Project(selected_sequences=(B,), sequence_order=(A, B, C))
    assert ordered.display_order == (A, B, C) and ordered.excluded_sequences == (A, C)


def test_with_included_keeps_slots():
    project = Project(selected_sequences=(A, B, C))
    excluded = project.with_included(B, False)
    assert excluded.selected_sequences == (A, C) and excluded.display_order == (A, B, C)
    assert excluded.excluded_sequences == (B,)
    back = excluded.with_included(B, True)
    assert back.selected_sequences == (A, B, C) and back.display_order == (A, B, C)
    assert back.with_included(B, True) is back and project.with_included(A, True) is project
    added = project.with_included(D, False)
    assert added.display_order == (A, B, C, D) and D in added.known_refs()


def test_move_sequence_passes_excluded_row():
    project = Project(selected_sequences=(A, C), sequence_order=(A, B, C))
    moved = project.move_sequence(C, -1)
    assert moved.display_order == (A, C, B) and moved.selected_sequences == (A, C)
    moved = moved.move_sequence(C, -1)
    assert moved.display_order == (C, A, B) and moved.selected_sequences == (C, A)
    assert moved.move_sequence(C, -1) is moved
    with pytest.raises(ValueError):
        moved.move_sequence(D, 1)
    with pytest.raises(ValueError, match='one position'):
        moved.move_sequence(C, 2)


def test_json_round_trip(tmp_path):
    path = tmp_path / 'p.json'
    project = Project(selected_sequences=(C, A), sequence_order=(A, B, C))
    save_project(project, path)
    data = json.loads(path.read_text())
    assert data['version'] == PROJECT_VERSION and len(data['sequence_order']) == 3
    assert load_project(path) == project
    plain = Project(selected_sequences=(A,))
    save_project(plain, path)
    assert 'sequence_order' not in json.loads(path.read_text()) and load_project(path) == plain
    # A v16 payload (no sequence_order) loads unchanged
    data = json.loads(path.read_text()); data['version'] = 16
    path.write_text(json.dumps(data))
    assert load_project(path) == plain
    data['version'] = PROJECT_VERSION; data['sequence_order'] = {}
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='array'):
        load_project(path)


def test_relink_relocates_sequence_order(tmp_path):
    old = tmp_path / 'old'; old.mkdir()
    for prefix in 'XYZ':
        for index in range(3):
            (old / f'{prefix}{index:03d}.png').write_bytes((prefix + str(index)).encode())
    sequences = find_sequences(old)
    x, y, z = map(SequenceRef.of, sequences)
    project = capture_sources(Project(str(old), selected_sequences=(z, x), sequence_order=(x, y, z)), sequences)
    new = tmp_path / 'new'; new.mkdir()
    for path in old.iterdir():
        (new / path.name).write_bytes(path.read_bytes())
    report = review_relink(project, str(old), str(new))
    moved = apply_relink(project, report, {clip.id: str(new) for clip in project.clips})
    assert [ref.directory for ref in moved.sequence_order] == [str(new)] * 3
    assert [ref.prefix for ref in moved.display_order] == ['Z', 'Y', 'X']
    assert [ref.prefix for ref in moved.selected_sequences] == ['Z', 'X'] and len(moved.clips) == 3


def test_editor_checks_ref_at_its_display_slot():
    base = Project(selected_sequences=(A, C), sequence_order=(A, B, C))
    edited = project_from_editor(base, base.settings, (A, B, C), (A, C, B), None, '', '', False)
    assert edited.selected_sequences == (A, B, C) and edited.display_order == (A, B, C)
    unchecked = project_from_editor(edited, edited.settings, (A, B, C), (A, C), None, '', '', False)
    assert unchecked.selected_sequences == (A, C) and unchecked.display_order == (A, B, C)


def test_select_reorders_included_refs_in_their_slots():
    session = ProjectSession(Project(selected_sequences=(A, C), sequence_order=(A, B, C)))
    session.select((C, A))
    assert session.current.display_order == (C, B, A)
    session.select((B,))
    assert session.current.display_order == (C, B, A) and session.current.excluded_sequences == (C, A)


def test_display_layout_and_conversions():
    a, b, c = seq('A', 4), seq('B', 3), seq('C', 2)
    project = Project(settings=RenderSettings(input_fps=24, output_fps=24),
                      selected_sequences=(A, C), sequence_order=(A, B, C, D),
                      timings=((B, Timing(hold_seconds=2 / 24)),))
    timeline = build_timeline(project, [a, b, c])
    layout = display_layout(project, [a, b, c], timeline)  # D is offline and skipped
    assert [(clip.reference, clip.included, clip.start, clip.end) for clip in layout] == [
        (A, True, 0, 4), (B, False, 4, 9), (C, True, 9, 11)]
    assert layout[0].span is timeline.spans[0] and layout[1].span is None and layout[2].span is timeline.spans[1]
    assert [output_to_display(layout, f) for f in range(6)] == [0, 1, 2, 3, 9, 10]
    assert [display_to_output(layout, f) for f in range(11)] == [0, 1, 2, 3, None, None, None, None, None, 4, 5]
    with pytest.raises(ValueError):
        display_to_output(layout, 11)
    with pytest.raises(ValueError):
        output_to_display(layout, 6)
    assert all(clip.span is None for clip in display_layout(project, [a, b, c], None))
