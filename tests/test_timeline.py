from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, RetimeNode, Sequence, TimingMap
from timelapse_maker.project import Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.timeline import ReviewRange, build_timeline


def sequence(prefix, count):
    root = Path('/timeline-fixture')
    return Sequence(root, prefix, '.png', 0, 3,
                    tuple(root / f'{prefix}{index:03}.png' for index in range(count)))


def project_for(a, b):
    ar, br = map(SequenceRef.of, (a, b))
    return Project(settings=RenderSettings(input_fps=24, output_fps=24),
                   selected_sequences=(br, ar), active_sequence=ar, combine_sequences=True,
                   timings=((ar, Timing(trim_start=2, trim_end=7, retime_enabled=True,
                                        retime_speed=2, hold_seconds=2/24)),
                            (br, Timing(trim_start=1, trim_end=3, retime_enabled=True,
                                        retime_speed=.5, hold_seconds=3/24))))


def test_review_range_handles_hold_edge_marker_and_clip_coordinates():
    a, b = sequence('A', 10), sequence('B', 7)
    timeline = build_timeline(project_for(a, b), [a, b])
    review = ReviewRange.select(timeline, 8, markers=[11, 6, 6, 2])
    assert review.ticks == range(6, 12)
    assert review.windows == {SequenceRef.of(b): range(6, 9), SequenceRef.of(a): range(3)}
    assert all(timeline.locate(i).hold for i in (6, 7, 8))
    assert ReviewRange.select(timeline, 13, seconds=.25).ticks == range(8, 14)
    assert ReviewRange.select(timeline, 1, seconds=.25).ticks == range(6)
    assert ReviewRange.select(timeline, 5).ticks == range(14)
    with pytest.raises(ValueError, match='two markers'):
        ReviewRange.select(timeline, 0, markers=[2, 2])


def test_order_boundaries_holds_and_round_trip_positions():
    a, b = sequence('A', 10), sequence('B', 7)
    project = project_for(a, b)
    timeline = build_timeline(project, [a, b])
    assert [span.reference.prefix for span in timeline.spans] == ['B', 'A']
    assert [(span.start_frame, span.end_frame) for span in timeline.spans] == [(0, 9), (9, 14)]
    assert timeline.output_frames == 14 and timeline.duration == 14 / 24
    assert [timeline.locate(i).source_index for i in range(14)] == [1, 1, 2, 2, 3, 3, 3, 3, 3, 2, 4, 6, 6, 6]
    assert [i for i in range(14) if timeline.locate(i).hold] == [6, 7, 8, 12, 13]
    for frame in range(14):
        located = timeline.locate(frame)
        assert timeline.frame_for(located.span.clip_id, located.local_frame) == frame
    with pytest.raises(FrozenInstanceError):
        timeline.spans[0].end_frame = 1


@pytest.mark.parametrize('frame', [-1, 14, True, 1.5, '1', None])
def test_invalid_frame_indices(frame):
    a, b = sequence('A', 10), sequence('B', 7)
    timeline = build_timeline(project_for(a, b), [a, b])
    with pytest.raises(ValueError, match='outside'):
        timeline.locate(frame)
    with pytest.raises(ValueError, match='outside'):
        timeline.frame_for(timeline.spans[0].clip_id, frame)
    with pytest.raises(ValueError, match='not included'):
        timeline.frame_for('unknown', 0)


def test_single_checked_clip_survives_another_offline_clip_and_reorders(tmp_path):
    a, b = sequence('A', 10), sequence('B', 7)
    project = project_for(a, b)
    before = build_timeline(project, [a, b])
    identifier = before.spans[1].clip_id
    single = build_timeline(project, [a], clip_id=identifier)
    assert single.output_frames == 5 and single.spans[0].start_frame == 0
    assert single.spans[0].timing == before.spans[1].timing
    moved = project.move_sequence(SequenceRef.of(a), -1)
    path = tmp_path / 'timeline.tlmaker'
    save_project(moved, path)
    after = build_timeline(load_project(path), [a, b])
    assert after.spans[0].clip_id == identifier
    for local in range(single.output_frames):
        assert after.locate(after.frame_for(identifier, local)).source_index == single.locate(local).source_index
    assert build_timeline(replace(project, combine_sequences=False), [a, b]) == before


@pytest.mark.parametrize('case', ['empty', 'offline', 'duplicate', 'unknown', 'unchecked', 'boolean'])
def test_invalid_selection(case):
    a, b = sequence('A', 10), sequence('B', 7)
    project = project_for(a, b)
    sequences, clip_id = [a, b], None
    if case == 'empty': project = replace(project, selected_sequences=())
    if case == 'offline': sequences = [a]
    if case == 'duplicate': project = replace(project, selected_sequences=(SequenceRef.of(a),) * 2)
    if case == 'unknown': clip_id = 'unknown'
    if case == 'unchecked':
        clip_id = next(c.id for c in project.clips if c.reference == SequenceRef.of(b))
        project = replace(project, selected_sequences=(SequenceRef.of(a),))
    if case == 'boolean': clip_id = True
    with pytest.raises(ValueError): build_timeline(project, sequences, clip_id=clip_id)


def test_fractional_rates_ramps_and_single_frame_hold_match_timing_map():
    a, b = sequence('A', 101), sequence('B', 1)
    ar, br = map(SequenceRef.of, (a, b))
    project = Project(settings=RenderSettings(input_fps=29.97, output_fps=23.976),
                      selected_sequences=(ar, br),
                      timings=((ar, Timing(trim_start=3, trim_end=97, retime_enabled=True,
                                           retime_nodes=(RetimeNode(0, .5), RetimeNode(1, 3)),
                                           hold_seconds=.375)),
                               (br, Timing(hold_seconds=1.25))))
    timeline = build_timeline(project, [a, b])
    expected = []
    for source in (a, b):
        timing = TimingMap(project.settings_for(SequenceRef.of(source)), source.frame_count)
        expected.extend((source.prefix, timing.source_index(i)) for i in range(timing.output_frames))
    assert [(timeline.locate(i).span.sequence.prefix, timeline.locate(i).source_index)
            for i in range(timeline.output_frames)] == expected
    assert timeline.duration == len(expected)/23.976


def test_output_budget_has_no_per_frame_allocation():
    a = sequence('A', 1)
    ref = SequenceRef.of(a)
    project = Project(settings=RenderSettings(input_fps=1, output_fps=1, hold_seconds=9999999),
                      selected_sequences=(ref,))
    timeline = build_timeline(project, [a])
    assert timeline.output_frames == 10000000 and len(timeline.spans) == len(timeline._ends) == 1
    assert timeline.locate(9999999).hold and timeline.locate(9999999).source_index == 0
    with pytest.raises(ValueError, match='ten million'):
        build_timeline(replace(project, settings=replace(project.settings, hold_seconds=10000000)), [a])


def test_clip_budget_rejects_before_catalog_resolution():
    a = sequence('A', 1)
    project = Project(selected_sequences=(SequenceRef.of(a),) * 10001)
    with pytest.raises(ValueError, match='10,000'):
        build_timeline(project, [])
