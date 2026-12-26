"""Mid-clip cuts: model validation, TimingMap, filters, editing operations and persistence."""
from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from timelapse_maker import cuts
from timelapse_maker.engine import (RenderSettings, RetimeNode, Sequence, TimingMap, cut_select_filter, ffmpeg_command,
                                    kept_frames, render_settings_from_dict, trimmed_sequence)
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, Timing, load_project, save_project
from timelapse_maker.timeline import edit_kinds


def S(**values):
    return RenderSettings(**values)


def sequence(count=20, root=Path("/clips/a")):
    return Sequence(root, "a", ".png", 0, 3, tuple(root / f"a{i:03}.png" for i in range(count)))


# -- TimingMap ---------------------------------------------------------------

def test_kept_ranges_counts_and_positions():
    t = TimingMap(S(trim_start=2, trim_end=15, trim_cuts=((4, 6), (10, 13)), trim_splits=(8,)), 20)
    assert t.kept_ranges == ((2, 4), (6, 10), (13, 16))
    assert t.pieces == ((2, 4), (6, 8), (8, 10), (13, 16))
    assert t.trimmed_count == 9 and t.last_source == 15
    assert [t.kept_source(i) for i in range(9)] == [2, 3, 6, 7, 8, 9, 13, 14, 15]
    assert [t.kept_position(s) for s in (1, 2, 4, 5, 6, 12, 13, 15, 16)] == [None, 0, None, None, 2, None, 6, 8, None]
    for bad in (-1, 9, True):
        with pytest.raises(ValueError):
            t.kept_source(bad)


def test_large_cut_and_split_index_preserves_all_ticks_and_hold():
    # 10,000 single-photo cuts with a blade split in each two-photo survivor.
    cuts = tuple((start, start + 1) for start in range(0, 30000, 3))
    splits = tuple(range(2, 30000, 3))
    s = S(trim_cuts=cuts, trim_splits=splits, hold_seconds=.25, input_fps=24, output_fps=24)
    clock = TimingMap(s, 30000)
    kept = [i for i in range(30000) if i % 3]
    assert clock.pieces == tuple((i, i + 1) for i in kept)
    assert [clock.source_index(i) for i in range(clock.output_frames)] == kept + [29999] * 6
    assert [clock.kept_position(i) for i in kept] == list(range(len(kept)))
    assert all(clock.kept_position(i) is None for i, _ in cuts)
    with pytest.raises(ValueError, match="inside a cut"):
        TimingMap(replace(s, trim_splits=(*splits[:-1], 29998)), 30000)


def test_retained_prefix_clamps_at_trim_and_cut_edges_after_edit():
    settings = S(trim_start=2, trim_end=16, trim_cuts=((2, 4), (7, 10), (14, 17)),
                 trim_splits=(5, 11, 13), hold_seconds=.125, input_fps=24, output_fps=24)
    clock = TimingMap(settings, 20)
    kept = [4, 5, 6, 10, 11, 12, 13]
    assert clock.pieces == ((4, 5), (5, 7), (10, 11), (11, 13), (13, 14))
    for source in range(-1, clock.source_count + 2):
        assert clock.kept_before(source) == sum(i < source for i in kept)
        assert clock.kept_position(source) == (kept.index(source) if source in kept else None)
    assert [clock.source_index(i) for i in range(clock.output_frames)] == kept + [13] * 3
    edited = replace(clock, settings=replace(settings, trim_cuts=((2, 12), (13, 17)), trim_splits=()))
    assert edited.pieces == ((12, 13),)
    assert edited.kept_before(20) == 1
    assert [edited.source_index(i) for i in range(edited.output_frames)] == [12] * 4
    assert clock.kept_before(20) == len(kept)


def test_source_index_skips_cut_frames():
    t = TimingMap(S(trim_cuts=((3, 7),)), 10)
    assert t.output_frames == 6
    assert [t.source_index(i) for i in range(6)] == [0, 1, 2, 7, 8, 9]


def test_retime_runs_over_kept_frames():
    cut = TimingMap(S(retime_enabled=True, retime_speed=2.0, trim_cuts=((10, 20),)), 40)
    plain = TimingMap(S(retime_enabled=True, retime_speed=2.0), 30)
    assert cut.moving_frames == plain.moving_frames == 15
    assert [cut.source_index(i) for i in range(15)] == [plain.source_index(i) + (10 if plain.source_index(i) >= 10 else 0)
                                                       for i in range(15)]
    nodes = (RetimeNode(0., 1.), RetimeNode(1., 3.))
    curved = TimingMap(S(retime_enabled=True, retime_nodes=nodes, trim_cuts=((5, 15),)), 40)
    assert curved.moving_frames == TimingMap(S(retime_enabled=True, retime_nodes=nodes), 30).moving_frames
    assert all(not 5 <= curved.source_index(i) < 15 for i in range(curved.output_frames))


@pytest.mark.parametrize("settings", [
    S(), S(trim_start=3, trim_end=40, hold_seconds=1.0),
    S(retime_enabled=True, retime_speed=0.4, input_fps=30.0, output_fps=24.0),
    S(retime_enabled=True, retime_preset="ease_in_out", trim_start=5),
    S(retime_enabled=True, retime_nodes=(RetimeNode(0., 2.), RetimeNode(.5, .5), RetimeNode(1., 4.))),
])
def test_no_cuts_matches_contiguous_trim(settings):
    t = TimingMap(settings, 60)
    assert t.kept_ranges == t.pieces == ((settings.trim_start, t.last_source + 1),)
    assert [t.source_index(i) for i in range(t.output_frames)] == [
        min(t.last_source, settings.trim_start + _contiguous_index(t, i)) for i in range(t.output_frames)]


def _contiguous_index(t, output):
    # The original binary search, which returned trim_start + kept index.
    output = min(output, t.moving_frames - 1)
    low, high = 0, t.trimmed_count
    while low < high:
        middle = (low + high) // 2
        if t.source_tick(middle) <= output:
            low = middle + 1
        else:
            high = middle
    return max(0, low - 1)


# -- validation --------------------------------------------------------------

@pytest.mark.parametrize("values", [
    {"trim_cuts": ((6, 8), (2, 4))},                 # unsorted
    {"trim_cuts": ((2, 6), (4, 8))},                 # overlapping
    {"trim_cuts": ((2, 4), (4, 8))},                 # touching
    {"trim_cuts": ((3, 3),)},                        # empty
    {"trim_start": 3, "trim_cuts": ((2, 5),)},       # before In
    {"trim_end": 9, "trim_cuts": ((5, 11),)},        # past Out
    {"trim_end": 9, "trim_cuts": ((0, 10),)},        # nothing left
    {"trim_cuts": ((1.0, 3),)}, {"trim_cuts": ((True, 3),)}, {"trim_cuts": ((1, 2, 3),)},
    {"trim_cuts": [(1, 3)]}, {"trim_cuts": ([1, 3],)},
    {"trim_splits": (5, 3)}, {"trim_splits": (3, 3)}, {"trim_splits": (0,)},
    {"trim_end": 9, "trim_splits": (10,)}, {"trim_splits": (2.0,)}, {"trim_splits": [3]},
    {"trim_cuts": ((2, 5),), "trim_splits": (3,)},   # inside a cut
    {"trim_cuts": ((2, 5),), "trim_splits": (5,)},   # at a cut end
    {"trim_cuts": ((2, 5),), "trim_splits": (2,)},   # at a cut start (removed frame)
])
def test_validation_rejects(values):
    with pytest.raises(ValueError):
        TimingMap(S(**values), 20)


def test_validation_against_clip_length():
    with pytest.raises(ValueError):
        TimingMap(S(trim_cuts=((15, 21),)), 20)
    with pytest.raises(ValueError):
        TimingMap(S(trim_cuts=((0, 20),)), 20)
    with pytest.raises(ValueError):
        TimingMap(S(trim_splits=(20,)), 20)
    assert TimingMap(S(trim_cuts=((15, 20),)), 20).trimmed_count == 15


def test_dict_loading_converts_json_lists_and_validates():
    data = json.loads(json.dumps(asdict(S(trim_cuts=((2, 4), (6, 9)), trim_splits=(5,)))))
    assert render_settings_from_dict(data) == S(trim_cuts=((2, 4), (6, 9)), trim_splits=(5,))
    for bad in ({"trim_cuts": [[4, 2]]}, {"trim_cuts": [3]}, {"trim_cuts": "x"}, {"trim_splits": [[1]]},
                {"trim_end": 5, "trim_cuts": [[0, 6]]}):
        with pytest.raises(ValueError):
            render_settings_from_dict(bad)


# -- frames and filters ------------------------------------------------------

def test_kept_frames_and_select_filter():
    seq = sequence()
    settings = S(trim_start=2, trim_end=15, trim_cuts=((4, 6), (10, 13)))
    assert kept_frames(seq, settings) == tuple(seq.frames[i] for i in (2, 3, 6, 7, 8, 9, 13, 14, 15))
    assert trimmed_sequence(seq, settings).frames == seq.frames[2:16]
    # N relative to In; each frame stamped with the kept index at or after it, then fps keeps the last per stamp.
    assert cut_select_filter(settings) == r"settb=expr=1,setpts=N-clip(N-2\,0\,2)-clip(N-8\,0\,3),fps=1"
    assert cut_select_filter(S(trim_start=2)) is None and kept_frames(seq, S()) == seq.frames


def test_fallback_command_drops_cut_frames_before_retime(tmp_path):
    command, _ = ffmpeg_command(sequence(), tmp_path, S(trim_cuts=((5, 8),)))
    graph = command[command.index("-vf") + 1]
    cut = cut_select_filter(S(trim_cuts=((5, 8),)))
    assert cut + "," in graph and graph.index(cut) < graph.index("setpts=floor")
    assert "clip(N-" not in ffmpeg_command(sequence(), tmp_path, S())[0][command.index("-vf") + 1]


# -- editing operations ------------------------------------------------------

def test_split_rules():
    s = cuts.split(S(), 20, 8)
    assert s.trim_splits == (8,) and cuts.split(s, 20, 8) == s
    assert cuts.split(s, 20, 3).trim_splits == (3, 8)
    for frame in (0, 20, -1):
        with pytest.raises(ValueError):
            cuts.split(S(), 20, frame)
    with pytest.raises(ValueError):
        cuts.split(S(trim_cuts=((5, 9),)), 20, 6)  # inside a cut
    assert cuts.split(S(trim_cuts=((5, 9),)), 20, 9) == S(trim_cuts=((5, 9),))  # already a boundary
    with pytest.raises(ValueError):
        cuts.split(S(trim_start=4), 20, 4)


def test_remove_middle_piece_merges_and_drops_covered_splits():
    s = S(trim_splits=(5, 8, 12))
    s = cuts.remove_piece(s, 20, 9)
    assert (s.trim_cuts, s.trim_splits) == (((8, 12),), (5,))
    s = cuts.remove_piece(s, 20, 6)  # piece [5, 8) touches the cut: merged
    assert (s.trim_cuts, s.trim_splits) == (((5, 12),), ())
    assert TimingMap(s, 20).pieces == ((0, 5), (12, 20))


def test_remove_head_or_tail_trims_instead_of_cutting():
    s = S(trim_splits=(5, 15), trim_cuts=((8, 10),))
    head = cuts.remove_piece(s, 20, 2)
    assert (head.trim_start, head.trim_cuts, head.trim_splits) == (5, ((8, 10),), (15,))
    tail = cuts.remove_piece(s, 20, 17)
    assert (tail.trim_end, tail.trim_cuts, tail.trim_splits) == (14, ((8, 10),), (5,))
    # Removing the head up to a cut drops the cut along with it.
    after_cut = cuts.remove_piece(S(trim_cuts=((5, 8),), trim_splits=(12,)), 20, 0)
    assert (after_cut.trim_start, after_cut.trim_cuts, after_cut.trim_splits) == (8, (), (12,))


def test_refuses_last_piece_and_missing_frames():
    with pytest.raises(ValueError, match="only remaining piece"):
        cuts.remove_piece(S(trim_cuts=((5, 10),), trim_start=5), 20, 12)
    with pytest.raises(ValueError):
        cuts.remove_piece(S(trim_splits=(5,), trim_cuts=((8, 10),)), 20, 9)
    with pytest.raises(ValueError):
        cuts.remove_piece(S(trim_splits=(5,)), 20, "5")


def test_restore_cut_keeps_boundary_splits():
    s = cuts.remove_piece(S(trim_splits=(5, 10)), 20, 7)
    assert s.trim_cuts == ((5, 10),)
    for frame in (5, 7, 10):
        restored = cuts.restore_cut(s, 20, frame)
        assert (restored.trim_cuts, restored.trim_splits) == ((), (5, 10))
    assert TimingMap(restored, 20).pieces == ((0, 5), (5, 10), (10, 20))
    edge = cuts.restore_cut(S(trim_cuts=((0, 4), (15, 20))), 20, 16)
    assert (edge.trim_cuts, edge.trim_splits) == (((0, 4),), (15,))
    with pytest.raises(ValueError):
        cuts.restore_cut(s, 20, 12)


def test_clear_and_normalize():
    s = S(trim_cuts=((4, 6), (10, 13)), trim_splits=(2, 8, 16))
    assert cuts.clear_cuts(s) == S()
    assert cuts.normalize(s, 20) is s
    moved_in = cuts.normalize(replace(s, trim_start=5), 20)
    assert (moved_in.trim_cuts, moved_in.trim_splits) == (((5, 6), (10, 13)), (8, 16))
    moved_out = cuts.normalize(replace(s, trim_end=11), 20)
    assert (moved_out.trim_cuts, moved_out.trim_splits) == (((4, 6), (10, 12)), (2, 8))
    TimingMap(moved_in, 20), TimingMap(moved_out, 20)
    covered = cuts.normalize(replace(s, trim_start=10, trim_end=12), 20)
    assert (covered.trim_cuts, covered.trim_splits) == ((), ())
    assert cuts.normalize(replace(s, trim_end=5), None).trim_cuts == ((4, 6),)


# -- timeline, project, operations ------------------------------------------

def test_edit_kinds_counts_cuts_not_splits():
    assert 'trim' in edit_kinds(S(trim_cuts=((2, 4),)), frame_count=20)
    assert 'trim' not in edit_kinds(S(trim_splits=(4,)), frame_count=20)


def test_project_v18_roundtrip_and_v17_load(tmp_path):
    ref = SequenceRef("/clips/a", "a", ".png", 0, 3)
    timing = Timing(trim_cuts=((2, 4), (6, 9)), trim_splits=(5,))
    project = Project(selected_sequences=(ref,), timings=((ref, timing),)).with_clips((ref,))
    path = tmp_path / "p.tlmaker"
    save_project(project, path)
    data = json.loads(path.read_text())
    assert data["version"] == PROJECT_VERSION
    assert data["timings"][0]["timing"]["trim_cuts"] == [[2, 4], [6, 9]]
    assert load_project(path) == project
    assert load_project(path).settings_for(ref).trim_cuts == ((2, 4), (6, 9))
    data["version"] = 17
    data["settings"]["trim_cuts"] = [[1, 2]]
    path.write_text(json.dumps(data))
    old = load_project(path)
    assert old.settings.trim_cuts == () and old.settings_for(ref).trim_cuts == () == old.settings_for(ref).trim_splits


def _session(tmp_path, count=20):
    root = tmp_path / "in"
    root.mkdir()
    frames = tuple(root / f"a{i:03}.png" for i in range(count))
    for frame in frames:
        frame.touch()
    seq = Sequence(root, "a", ".png", 0, 3, frames)
    ref = SequenceRef.of(seq)
    session = ProjectSession(Project(selected_sequences=(ref,)))
    session.set_catalog([seq])
    return session, ref


def test_operations_patch_and_cut_actions(tmp_path):
    session, ref = _session(tmp_path)
    apply_edit(session, {"clip": 1, "timing": {"trim_cuts": [[4, 6]], "trim_splits": [10]}})
    assert session.current.settings_for(ref).trim_cuts == ((4, 6),)
    apply_edit(session, {"clip": 1, "timing": {"remove_piece": 12}})
    s = session.current.settings_for(ref)
    assert (s.trim_end, s.trim_cuts, s.trim_splits) == (9, ((4, 6),), ())
    apply_edit(session, {"clip": 1, "timing": {"split": 8}})
    apply_edit(session, {"clip": 1, "timing": {"remove_piece": 7}})
    assert session.current.settings_for(ref).trim_cuts == ((4, 8),)
    apply_edit(session, {"clip": 1, "timing": {"restore_cut": 8}})
    assert session.current.settings_for(ref).trim_splits == (4, 8)
    apply_edit(session, {"clip": 1, "timing": {"clear_cuts": True}})
    assert Timing.of(session.current.settings_for(ref)) == Timing(trim_end=9)
    assert session.undo().settings_for(ref).trim_splits == (4, 8)


def test_operations_trim_moves_refit_cuts_and_reject_bad_patches(tmp_path):
    session, ref = _session(tmp_path)
    apply_edit(session, {"clip": 1, "timing": {"trim_cuts": [[4, 6], [10, 13]], "trim_splits": [8]}})
    apply_edit(session, {"clip": 1, "timing": {"trim_start": 5, "trim_end": 11}})
    s = session.current.settings_for(ref)
    assert (s.trim_start, s.trim_end, s.trim_cuts, s.trim_splits) == (5, 11, ((5, 6), (10, 12)), (8,))
    revision = session.revision
    for patch in ({"trim_cuts": [[2, 4], [4, 6]]}, {"trim_cuts": [[0, 30]]}, {"trim_splits": [7, 7]},
                  {"split": 8, "trim_start": 0}, {"split": "8"}, {"clear_cuts": 1}, {"remove_piece": 0, "split": 3},
                  {"split": 5}):
        with pytest.raises(ValueError):
            apply_edit(session, {"clip": 1, "timing": patch})
    assert session.revision == revision


def test_cut_actions_need_online_clip():
    ref = SequenceRef("/missing", "a", ".png", 0, 3)
    session = ProjectSession(Project(selected_sequences=(ref,)).with_clips((ref,)))
    with pytest.raises(ValueError, match="online"):
        apply_edit(session, {"clip": 1, "timing": {"split": 3}})
    apply_edit(session, {"clip": 1, "timing": {"clear_cuts": True}})


# -- ripple and roll at edit points ----------------------------------------------

TRIM = S(trim_start=2, trim_end=17, trim_cuts=((6, 9),), trim_splits=(12,))  # pieces (2,6) (9,12) (12,18)


def test_edit_points_and_ripple_in_out_edges():
    assert TimingMap(TRIM, 20).pieces == ((2, 6), (9, 12), (12, 18)) and cuts.edit_point_count(TRIM, 20) == 4
    assert cuts.ripple(TRIM, 20, 0, "in", 2).trim_start == 4
    assert cuts.ripple(TRIM, 20, 0, "in", 99).trim_start == 5  # first piece keeps one frame
    assert cuts.ripple(TRIM, 20, 0, "in", -99).trim_start == 0  # earlier into unused frames
    assert cuts.ripple(TRIM, 20, 3, "out", -3).trim_end == 14
    assert cuts.ripple(TRIM, 20, 3, "out", -99).trim_end == 12
    assert cuts.ripple(TRIM, 20, 3, "out", 1).trim_end == 18
    assert cuts.ripple(TRIM, 20, 3, "out", 2).trim_end is None  # reached the source end
    for moved in (cuts.ripple(TRIM, 20, 0, "in", 3), cuts.ripple(TRIM, 20, 3, "out", 2)):
        assert (moved.trim_cuts, moved.trim_splits) == (TRIM.trim_cuts, TRIM.trim_splits)
        assert TimingMap(moved, 20).output_frames != TimingMap(TRIM, 20).output_frames


def test_ripple_inner_sides_clamp_and_collapse_to_split():
    out = cuts.ripple(TRIM, 20, 1, "out", 1)
    assert (out.trim_cuts, out.trim_splits) == (((7, 9),), (12,))
    assert cuts.ripple(TRIM, 20, 1, "out", -99).trim_cuts == ((3, 9),)  # left piece keeps one frame
    closed = cuts.ripple(TRIM, 20, 1, "out", 99)  # grows only into the cut, which becomes a split
    assert (closed.trim_cuts, closed.trim_splits) == ((), (9, 12))
    assert cuts.ripple(TRIM, 20, 1, "in", -2).trim_cuts == ((6, 7),)
    assert cuts.ripple(TRIM, 20, 1, "in", 99).trim_cuts == ((6, 11),)  # right piece keeps one frame
    assert cuts.ripple(TRIM, 20, 1, "in", -99).trim_splits == (6, 12)
    opened = cuts.ripple(TRIM, 20, 2, "in", 2)  # split opens into a cut; the other cut is untouched
    assert (opened.trim_cuts, opened.trim_splits) == (((6, 9), (12, 14)), ())
    assert cuts.ripple(TRIM, 20, 2, "out", 5) == TRIM  # a split's left side cannot grow
    assert cuts.ripple(TRIM, 20, 2, "out", -1).trim_cuts == ((6, 9), (11, 12))
    assert TimingMap(opened, 20).output_frames < TimingMap(TRIM, 20).output_frames


def test_roll_cut_and_split_keeps_length():
    frames = TimingMap(TRIM, 20).output_frames
    rolled = cuts.roll(TRIM, 20, 1, 2)
    assert (rolled.trim_cuts, rolled.trim_splits) == (((8, 11),), (12,))
    assert cuts.roll(TRIM, 20, 1, 99).trim_cuts == ((8, 11),)  # right piece keeps one frame
    assert cuts.roll(TRIM, 20, 1, -99).trim_cuts == ((3, 6),)  # left piece keeps one frame
    split = cuts.roll(TRIM, 20, 2, 3)
    assert (split.trim_cuts, split.trim_splits) == (((6, 9),), (15,))
    assert cuts.roll(TRIM, 20, 2, -99).trim_splits == (10,) and cuts.roll(TRIM, 20, 2, 99).trim_splits == (17,)
    for s in (rolled, split, cuts.roll(TRIM, 20, 1, -99)):
        assert TimingMap(s, 20).output_frames == frames


@pytest.mark.parametrize("call", [
    lambda: cuts.ripple(TRIM, 20, 0, "out", 1), lambda: cuts.ripple(TRIM, 20, 3, "in", 1),
    lambda: cuts.ripple(TRIM, 20, 4, "out", 1), lambda: cuts.ripple(TRIM, 20, -1, "in", 1),
    lambda: cuts.ripple(TRIM, 20, 1, "both", 1), lambda: cuts.ripple(TRIM, 20, 1, "in", 1.0),
    lambda: cuts.ripple(TRIM, 20, True, "in", 1), lambda: cuts.roll(TRIM, 20, 0, 1),
    lambda: cuts.roll(TRIM, 20, 3, 1), lambda: cuts.roll(TRIM, 20, "1", 1)])
def test_invalid_edit_points(call):
    with pytest.raises(ValueError):
        call()


def test_operations_ripple_and_roll(tmp_path):
    session, ref = _session(tmp_path)
    apply_edit(session, {"clip": 1, "timing": {"trim_cuts": [[6, 9]], "trim_splits": [12]}})
    apply_edit(session, {"clip": 1, "timing": {"ripple": {"boundary": 1, "side": "out", "delta": 1}}})
    assert session.current.settings_for(ref).trim_cuts == ((7, 9),)
    apply_edit(session, {"clip": 1, "timing": {"roll": {"boundary": 2, "delta": 2}}})
    assert session.current.settings_for(ref).trim_splits == (14,)
    apply_edit(session, {"clip": 1, "timing": {"ripple": {"boundary": 3, "side": "out", "delta": -2}}})
    assert session.current.settings_for(ref).trim_end == 17
    assert session.undo().settings_for(ref).trim_end is None
    assert session.undo().settings_for(ref).trim_splits == (12,)
    revision = session.revision
    for patch in ({"roll": {"boundary": 1}}, {"roll": {"boundary": 1, "delta": 1, "side": "in"}},
                  {"roll": [1, 1]}, {"roll": {"boundary": 0, "delta": 1}}, {"roll": {"boundary": 1, "delta": "1"}},
                  {"ripple": {"boundary": 1, "side": "up", "delta": 1}}, {"ripple": {"boundary": 1, "delta": 1}},
                  {"roll": {"boundary": 1, "delta": 1}, "trim_start": 0}):
        with pytest.raises(ValueError):
            apply_edit(session, {"clip": 1, "timing": patch})
    assert session.revision == revision
    offline = SequenceRef("/missing", "a", ".png", 0, 3)
    session = ProjectSession(Project(selected_sequences=(offline,)).with_clips((offline,)))
    with pytest.raises(ValueError, match="online"):
        apply_edit(session, {"clip": 1, "timing": {"roll": {"boundary": 1, "delta": 1}}})


# -- slip and slide a piece -------------------------------------------------------

def _shape(s):
    return s.trim_start, s.trim_end, s.trim_cuts, s.trim_splits


def test_slip_first_middle_last_piece_clamps_and_keeps_length():
    frames = TimingMap(TRIM, 20).output_frames
    results = {
        (0, 2): (4, 17, ((8, 9),), (12,)),          # In moves, the cut after shrinks
        (0, 99): (5, 17, (), (9, 12)),               # cut closes into a split
        (0, -99): (0, 17, ((4, 9),), (12,)),         # In reaches the source start
        (1, -2): (2, 17, ((6, 7), (10, 12)), ()),    # split after opens into a cut
        (1, -99): (2, 17, ((9, 12),), (6,)),         # cut before closes, split after opens
        (2, 1): (2, 18, ((6, 9), (12, 13)), ()),
        (2, 99): (2, None, ((6, 9), (12, 14)), ()),  # Out reaches the source end
    }
    for (piece, delta), shape in results.items():
        slipped = cuts.slip(TRIM, 20, piece, delta)
        assert _shape(slipped) == shape, (piece, delta)
        assert TimingMap(slipped, 20).output_frames == frames
    assert cuts.slip(TRIM, 20, 1, 5) == TRIM and cuts.slip(TRIM, 20, 2, -1) == TRIM  # a split cannot go negative
    whole = cuts.slip(S(trim_start=3, trim_end=10), 20, 0, 99)
    assert (whole.trim_start, whole.trim_end) == (12, None)


def test_slide_moves_neighbour_edges_and_clamps():
    frames = TimingMap(TRIM, 20).output_frames
    assert _shape(cuts.slide(TRIM, 20, 1, 2)) == (2, 17, ((8, 9), (12, 14)), ())
    assert _shape(cuts.slide(TRIM, 20, 1, 99)) == (2, 17, ((12, 15),), (9,))
    assert cuts.slide(TRIM, 20, 1, -1) == TRIM  # the split after cannot go negative
    both = S(trim_start=2, trim_end=17, trim_cuts=((6, 9), (12, 14)))  # (2,6) (9,12) (14,18)
    assert _shape(cuts.slide(both, 20, 1, -99)) == (2, 17, ((4, 9),), (12,))
    assert cuts.slide(replace(both, trim_start=5), 20, 1, -5) == replace(both, trim_start=5)  # previous keeps 1 frame
    assert cuts.slide(replace(both, trim_end=14), 20, 1, 99) == replace(both, trim_end=14)  # next keeps 1 frame
    for s in (cuts.slide(TRIM, 20, 1, 2), cuts.slide(TRIM, 20, 1, 99)):
        assert TimingMap(s, 20).output_frames == frames


@pytest.mark.parametrize("call", [
    lambda: cuts.slip(TRIM, 20, 3, 1), lambda: cuts.slip(TRIM, 20, -1, 1), lambda: cuts.slip(TRIM, 20, True, 1),
    lambda: cuts.slip(TRIM, 20, 1, 1.0), lambda: cuts.slide(TRIM, 20, 0, 1), lambda: cuts.slide(TRIM, 20, 2, 1),
    lambda: cuts.slide(TRIM, 20, 3, 1), lambda: cuts.slide(TRIM, 20, 1, "1")])
def test_invalid_slip_and_slide(call):
    with pytest.raises(ValueError):
        call()


def test_slide_end_piece_message():
    with pytest.raises(ValueError, match="Slide needs pieces on both sides"):
        cuts.slide(TRIM, 20, 0, 1)


def test_operations_slip_and_slide(tmp_path):
    session, ref = _session(tmp_path)
    apply_edit(session, {"clip": 1, "timing": {"trim_start": 2, "trim_end": 17, "trim_cuts": [[6, 9]], "trim_splits": [12]}})
    apply_edit(session, {"clip": 1, "timing": {"slip": {"piece": 1, "delta": -2}}})
    assert session.current.settings_for(ref).trim_cuts == ((6, 7), (10, 12))
    apply_edit(session, {"clip": 1, "timing": {"slide": {"piece": 1, "delta": 1}}})
    assert _shape(session.current.settings_for(ref)) == (2, 17, ((10, 13),), (7,))
    assert session.undo().settings_for(ref).trim_cuts == ((6, 7), (10, 12))
    assert session.undo().settings_for(ref).trim_cuts == ((6, 9),)
    revision = session.revision
    for patch in ({"slip": {"piece": 1}}, {"slip": {"piece": 1, "delta": 1, "side": "in"}}, {"slip": [1, 1]},
                  {"slip": {"piece": 9, "delta": 1}}, {"slide": {"piece": 0, "delta": 1}},
                  {"slide": {"piece": 1, "delta": 1}, "trim_start": 0}):
        with pytest.raises(ValueError):
            apply_edit(session, {"clip": 1, "timing": patch})
    assert session.revision == revision
