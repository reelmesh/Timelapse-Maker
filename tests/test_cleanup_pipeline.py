"""Pure-Python clean-up pipeline checks: no renderer, GTK or FFmpeg is launched."""
from array import array
from dataclasses import replace
import math
from pathlib import Path
import threading

import pytest

from timelapse_maker import ramp, metadata
from timelapse_maker.deflicker import (CHANNELS, GAIN, GAIN3, HEADER, SAMPLE, ExposureSession, curve_key,
                                      ev_anchors, read_graph, with_exposure, write_curve, write_corrections)
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.native import (cleanup_arguments, denoise_breaks, denoise_window, native_command,
                                    straighten_arguments, validate_export_backend)
from timelapse_maker.stabilize import (MOTION, OFFSET, StabilizePlan, axis_nodes, graph_points, node_delta, offsets_key,
                                       read_offset, trimmed_nodes, write_offsets)
from timelapse_maker import stabilize as stabilize_module


def records(path, record):
    data = Path(path).read_bytes()
    magic, count, stride = HEADER.unpack(data[:HEADER.size])
    assert stride == record.size and len(data) == HEADER.size + count * stride
    return magic, list(record.iter_unpack(data[HEADER.size:]))


def write_file(path, magic, record, rows):
    with open(path, 'wb') as f:
        f.write(HEADER.pack(magic, len(rows), record.size))
        for row in rows: f.write(record.pack(*row))
    return path


def sequence_of(tmp_path, count):
    folder = tmp_path / 'photos'; folder.mkdir(exist_ok=True)
    frames = []
    for i in range(count):
        path = folder / f'A{i:03}.jpg'; path.write_bytes(b'x'); frames.append(path)
    return Sequence(folder, 'A', '.jpg', 0, 3, tuple(frames))


class Runner:
    def __init__(self): self._cancelled = threading.Event()


@pytest.mark.parametrize('value,expected', [(250, 250.), ('1/250 s', .004), ('0.004 s', .004), ('f/2.8', 2.8),
                                            ([100, 200], 100.), ('2.8', 2.8), (0, None), ('n/a', None),
                                            (None, None), (True, None), ('1/0', None), (float('nan'), None)])
def test_metadata_numbers_parse_robustly(value, expected):
    assert ramp._number(value) == (pytest.approx(expected) if expected else None)


def test_settings_ev_and_moving_average():
    assert ramp.settings_ev({'exposure_time': '1 s', 'iso': 100, 'aperture': '10'}) == pytest.approx(0)
    assert ramp.settings_ev({'exposure_time': '1 s', 'iso': 100}) is None
    assert list(ramp.moving_average(array('d', [0, 0, 3]), 3)) == pytest.approx([0, 1, 2])


def test_ramp_spreads_a_settings_step_and_keeps_cut_rows_neutral():
    values = array('d', [0.] * 20 + [1.] * 20)
    corrections = ramp.corrections_from(values, 9)
    ramped = [v + c for v, c in zip(values, corrections)]
    assert ramped[0] == pytest.approx(0) and ramped[-1] == pytest.approx(1)
    assert all(b >= a - 1e-12 for a, b in zip(ramped, ramped[1:]))  # a monotone ramp instead of a step
    assert max(abs(b - a) for a, b in zip(ramped, ramped[1:])) == pytest.approx(1 / 9)
    cut = ramp.corrections_from(values, 9, cuts=((18, 22),))
    assert all(cut[i] == 0 for i in range(18, 22))


def test_settings_values_fill_gaps_and_cache_by_signature(tmp_path, monkeypatch):
    sequence = sequence_of(tmp_path, 5)
    calls = []
    table = {1: '1/100 s', 3: '1/50 s'}
    def inspect(path, cancelled=None):
        calls.append(path)
        index = int(path.stem[1:])
        return {'exposure_time': table[index], 'iso': 100, 'aperture': 4} if index in table else {}
    monkeypatch.setattr(metadata, 'inspect_file', inspect)
    ramp._CACHE.clear()
    values, missing = ramp.settings_values(sequence, RenderSettings())
    assert missing == 3
    first, second = math.log2(.01 * 100 / 16), math.log2(.02 * 100 / 16)
    assert list(values) == pytest.approx([first, first, first, second, second])
    ramp.settings_values(sequence, RenderSettings())
    assert len(calls) == 5  # unchanged files come from the cache
    monkeypatch.setattr(metadata, 'inspect_file', lambda *a, **k: {})
    ramp._CACHE.clear()
    assert ramp.settings_values(sequence, RenderSettings()) == (None, 5)
    assert ramp.graph_points(sequence, RenderSettings(ramp_enabled=True, ramp_window=3)) == ()


def test_ramp_only_curve_needs_no_analysis_and_graph_points(tmp_path, monkeypatch):
    sequence = sequence_of(tmp_path, 12)
    monkeypatch.setattr(metadata, 'inspect_file', lambda path, cancelled=None: {
        'exposure_time': '1/100 s' if int(path.stem[1:]) < 6 else '1/50 s', 'iso': 100, 'aperture': 4})
    ramp._CACHE.clear()
    settings = RenderSettings(ramp_enabled=True, ramp_window=5, trim_start=1, trim_end=10)
    points = ramp.graph_points(sequence, settings, limit=4)
    assert [p[0] for p in points] == [0, 3, 6, 9]
    assert points[0][1] == points[0][2] and points[-1][1] == pytest.approx(points[-1][2])
    session = ExposureSession()
    try:
        session.prepare(sequence, settings, tmp_path / 'cache', Runner())
        assert session.analysis.samples is None and session.graph == ()
        magic, rows = records(session.curve, GAIN)
        assert magic == b'PTMEXPO1' and len(rows) == 10 and session.summary['ramp_available']
        settled = [values[0] for values in rows]
        # rows i (decode) = source i+1; the step at source 6 is spread over neighbours.
        assert settled[0] == pytest.approx(0) and settled[4] > 0 and settled[5] < 0
        assert session.index_of(sequence.frames[1]) == 0 and session.index_of(sequence.frames[0]) is None
        assert curve_key(settings) == session.curve_key
    finally:
        session.close()
    assert not list((tmp_path / 'cache').iterdir())


def test_composed_curve_deflickers_after_the_ramp_and_writes_colour_gains(tmp_path):
    count = 61
    settings_ev = array('d', [0.] * 30 + [1.] * 31)
    ramp_values = ramp.corrections_from(settings_ev, 15)
    luma = write_file(tmp_path / 'luma', b'PTMLUMA1', SAMPLE,
                      [(-6 + settings_ev[i] + (.1 if i % 2 else -.1), 1) for i in range(count)])
    channels = write_file(tmp_path / 'rgb', b'PTMRGB01', CHANNELS,
                          [(-6 + (.2 if i % 2 else -.2), -6., -6.3, 1) for i in range(count)])
    curve = tmp_path / 'curve'
    summary = write_curve(curve, count, samples=luma, channels=channels, ramp=ramp_values,
                          deflicker=(9, 1), color=(9, 1))
    magic, rows = records(curve, GAIN3)
    assert magic == b'PTMEXPO3' and len(rows) == count and summary['frames'] == count
    corrected = [-6 + settings_ev[i] + (.1 if i % 2 else -.1) + rows[i][1] for i in range(count)]
    # The settings step was ramped and the flicker removed: interior frames move smoothly.
    assert max(abs(b - a) for a, b in zip(corrected[5:-5], corrected[6:-6])) < .1
    for i in range(5, count - 5):
        red_ratio = (.2 if i % 2 else -.2) + rows[i][0] - rows[i][1]
        assert abs(red_ratio) < .05 and rows[i][2] == pytest.approx(rows[i][1], abs=1e-6)
    graph = read_graph(luma, curve)
    assert len(graph) == count and graph[10][2] == pytest.approx(graph[10][1] + rows[10][1])
    command = with_exposure(['x', '--ptm-native=1', '--frames', '61'], curve)
    assert command[-4:] == ['--exposure-file', str(curve), '--exposure-start', '0']


def test_deflicker_only_curve_is_unchanged_and_curve_caps_at_four_stops(tmp_path):
    luma = write_file(tmp_path / 'luma', b'PTMLUMA1', SAMPLE, [(-5 + (.3 if i % 2 else -.3), 1) for i in range(40)])
    write_corrections(luma, tmp_path / 'a', window=9, strength=1)
    write_curve(tmp_path / 'b', 40, samples=luma, deflicker=(9, 1))
    assert (tmp_path / 'a').read_bytes() == (tmp_path / 'b').read_bytes()
    summary = write_curve(tmp_path / 'c', 3, ramp=array('d', [5., -5., 0.]))
    assert [v for v, in records(tmp_path / 'c', GAIN)[1]] == [4, -4, 0] and summary['curve_limited_frames'] == 2
    with pytest.raises(ValueError, match='colour analysis'):
        write_curve(tmp_path / 'd', 40, samples=luma, color=(9, 1))


def test_ramp_nodes_offset_kept_rows_after_the_fit_and_leave_cut_rows_neutral(tmp_path):
    # Source frames 2..12 analysed (trim_start 2, 11 rows); node at source 7 = row 5; out-of-range nodes dropped.
    anchors = ev_anchors(((1, 3.), (7, 1.), (13, 3.)), 2, 11)
    assert anchors == [(0, 0.), (5, 1.), (10, 0.)] and ev_anchors((), 2, 11) == [(0, 0.), (10, 0.)]
    expected = [i / 5 if i <= 5 else (10 - i) / 5 for i in range(11)]
    ramp_values = array('d', [.25] * 4 + [0.] * 2 + [.25] * 5)
    write_curve(tmp_path / 'plain', 11, ramp=ramp_values, cuts=((4, 6),))
    write_curve(tmp_path / 'nodes', 11, ramp=ramp_values, cuts=((4, 6),), ramp_nodes=anchors)
    plain = [v for v, in records(tmp_path / 'plain', GAIN)[1]]
    nodes = [v for v, in records(tmp_path / 'nodes', GAIN)[1]]
    for i in range(11):
        assert nodes[i] == (0 if 4 <= i < 6 else pytest.approx(plain[i] + expected[i]))
    # Deflicker fits measured brightness before the node offset is added, so the offset passes through unchanged.
    luma = write_file(tmp_path / 'luma', b'PTMLUMA1', SAMPLE, [(-5 + (.2 if i % 2 else -.2), 1) for i in range(11)])
    write_curve(tmp_path / 'df', 11, samples=luma, deflicker=(5, 1))
    write_curve(tmp_path / 'dfn', 11, samples=luma, deflicker=(5, 1), ramp_nodes=anchors)
    before, after = ([v for v, in records(tmp_path / name, GAIN)[1]] for name in ('df', 'dfn'))
    assert [b - a for a, b in zip(before, after)] == pytest.approx(expected)
    # The ±4 cap still holds with a node on top.
    write_curve(tmp_path / 'cap', 3, ramp=array('d', [3.5, 3.5, 3.5]), ramp_nodes=[(0, 0.), (1, 4.), (2, 0.)])
    assert [v for v, in records(tmp_path / 'cap', GAIN)[1]] == [3.5, 4, 3.5]


def test_curve_key_changes_with_ramp_nodes_and_the_session_applies_them(tmp_path, monkeypatch):
    assert curve_key(RenderSettings()) != curve_key(RenderSettings(ramp_nodes=((3, 1.),)))
    sequence = sequence_of(tmp_path, 12)
    monkeypatch.setattr(metadata, 'inspect_file', lambda path, cancelled=None: {
        'exposure_time': '1/100 s', 'iso': 100, 'aperture': 4})
    ramp._CACHE.clear()
    base = RenderSettings(ramp_enabled=True, ramp_window=5, trim_start=1, trim_end=10)
    session = ExposureSession()
    try:
        session.prepare(sequence, base, tmp_path / 'cache', Runner())
        plain = [v for v, in records(session.curve, GAIN)[1]]
        analysis = session.analysis
        noded = RenderSettings(ramp_enabled=True, ramp_window=5, trim_start=1, trim_end=10, ramp_nodes=((6, 2.),))
        session.prepare(sequence, noded, tmp_path / 'cache', Runner())
        assert session.analysis is analysis and session.curve_key == curve_key(noded)  # no new analysis
        rows = [v for v, in records(session.curve, GAIN)[1]]
        assert [b - a for a, b in zip(plain, rows)] == pytest.approx([0, .4, .8, 1.2, 1.6, 2, 1.5, 1, .5, 0])
    finally:
        session.close()


def test_stabilize_offsets_lock_smooth_and_fill_zoom(tmp_path):
    motion = write_file(tmp_path / 'motion', b'PTMMOTN1', MOTION,
                        [(0, 0, 1), (2, -1, 1), (2, -1, 1), (50, 50, .1), (-4, 2, 1)])
    summary = write_offsets(motion, tmp_path / 'lock', (100, 80))
    _, rows = records(tmp_path / 'lock', OFFSET)
    # Path (0,0) (2,-1) (4,-2) (4,-2) (0,0) (an unreliable match = no motion), recentred by the middle of its range.
    assert rows == [(-2, 1), (0, 0), (2, -1), (2, -1), (-2, 1)]
    assert summary['max_shift'] == (2, 1)
    assert summary['unreliable_frames'] == 1 and summary['zoom'] == pytest.approx(max(100 / 96, 80 / 78))
    # Sub-timeline: the raw camera path, what Lock keeps (frame 0's position) and the unsure frame.
    assert summary['graph'] == ((0, 0, 0, 0, 0, True), (1, 2, -1, 0, 0, True), (2, 4, -2, 0, 0, True),
                                (3, 4, -2, 0, 0, False), (4, 0, 0, 0, 0, True))
    write_offsets(motion, tmp_path / 'smooth', (100, 80), smoothing=3)
    _, smooth = records(tmp_path / 'smooth', OFFSET)
    for axis in (0, 1):  # smoothed residuals are recentred too
        assert max(r[axis] for r in smooth) == pytest.approx(-min(r[axis] for r in smooth))
    assert read_offset(tmp_path / 'lock', 2) == (2, -1)
    with pytest.raises(ValueError): read_offset(tmp_path / 'lock', 5)
    huge = write_file(tmp_path / 'huge', b'PTMMOTN1', MOTION, [(0, 0, 1), (110, 0, 1)])
    assert write_offsets(huge, tmp_path / 'h', (100, 80))['zoom'] == math.inf
    capped = write_offsets(huge, tmp_path / 'h', (100, 80), zoom_limit=1.25)
    assert capped['zoom'] == 1.25 and capped['required_zoom'] is None
    assert capped['correction_fraction'] == pytest.approx(10 / 55)
    assert read_offset(tmp_path / 'h', 0) == pytest.approx((-10, 0))
    assert read_offset(tmp_path / 'h', 1) == pytest.approx((10, 0))
    with pytest.raises(ValueError, match='fill limit'):
        write_offsets(huge, tmp_path / 'h', (100, 80), zoom_limit=0)
    with pytest.raises(ValueError):
        write_offsets(motion, tmp_path / 'bad', (100, 80), smoothing=4)


def test_stabilize_cut_and_undo_recentre_only_kept_frames_without_retracking(tmp_path, monkeypatch):
    from timelapse_maker.deflicker import Analysis, _signature
    from timelapse_maker.engine import trimmed_sequence
    from timelapse_maker.project import Project, ProjectHistory

    sequence = sequence_of(tmp_path, 8)
    original = RenderSettings(trim_start=2, trim_end=6, stabilize_enabled=True)
    history = ProjectHistory(Project(settings=original))
    clip = trimmed_sequence(sequence, original)
    motion = write_file(tmp_path / 'motion', b'PTMMOTN1', MOTION,
                        [(0, 0, 1), (0, 0, 1), (60, -8, 1), (-60, 8, 1), (0, 0, 1)])
    monkeypatch.setattr(metadata, 'inspect_file', lambda path: {'width': 100, 'height': 80})
    session = stabilize_module.StabilizeSession()
    session.key = session.analysis_key(sequence, original)
    session.analysis = analysis = Analysis(motion, _signature(clip, lambda: False), 5, clip.first_number,
                                           None, directory=tmp_path)

    def derive():
        session.prepare(sequence, history.current.settings, tmp_path, Runner())
        assert session.analysis is analysis
        assert session.offsets_key == offsets_key(history.current.settings)
        return records(session.path, OFFSET)[1]

    before = derive()
    assert session.summary['required_zoom'] == pytest.approx(2.5)
    assert session.zoom == 1.05 and before[0] == pytest.approx((-30 * 5 / 63, 4 * 5 / 63))
    cut = replace(original, trim_cuts=((4, 5),))
    assert offsets_key(cut) != offsets_key(original)
    history.commit(replace(history.current, settings=cut))
    assert derive() == [(0, 0), (0, 0), (60, -8), (0, 0), (0, 0)]
    assert session.zoom == 1 and session.summary['max_shift'] == (0, 0)
    history.undo()
    assert derive() == before and session.zoom == pytest.approx(1.05)
    history.commit(replace(history.current, settings=replace(original, stabilize_zoom_limit=2.)))
    assert derive()[0] == pytest.approx((-25., 4 * 5 / 6)) and session.zoom == 2.
    history.commit(replace(history.current, settings=replace(original, stabilize_fill=False)))
    assert derive()[0] == (-30, 4) and session.summary['correction_fraction'] == 1.


def test_stabilize_fill_handles_cuts_at_both_ends_and_a_single_kept_frame(tmp_path):
    motion = write_file(tmp_path / 'motion', b'PTMMOTN1', MOTION,
                        [(0, 0, 1), (3, 5, 1), (4, 2, 1), (4, 6, 1)])
    for smoothing in (0, 3):
        summary = write_offsets(motion, tmp_path / 'single', (100, 80), cuts=((0, 1), (2, 4)),
                                smoothing=smoothing)
        assert summary['zoom'] == 1 and read_offset(tmp_path / 'single', 1) == (0, 0)
    with pytest.raises(ValueError, match='at least one frame'):
        write_offsets(motion, tmp_path / 'empty', (100, 80), cuts=((0, 4),))


def test_stabilize_node_delta_interpolates_between_implicit_end_anchors():
    bump = ((5, 0, 10.),)
    assert [node_delta(bump, 0, i, 11) for i in range(11)] == [0, 2, 4, 6, 8, 10, 8, 6, 4, 2, 0]
    assert all(node_delta(bump, 1, i, 11) == 0 for i in range(11))  # the other axis is untouched
    hold = ((3, 0, 4.), (7, 0, 4.))
    assert [node_delta(hold, 0, i, 11) for i in range(3, 8)] == [4] * 5
    assert node_delta(hold, 0, 1, 11) == pytest.approx(4 / 3) and node_delta(hold, 0, 10, 11) == 0
    on_in = ((0, 1, 6.),)  # a node on In replaces its zero anchor
    assert [node_delta(on_in, 1, i, 4) for i in range(4)] == [6, 4, 2, 0]
    anchors = axis_nodes(on_in, 1, 4)
    assert anchors == [(0, 6.), (3, 0.)] and node_delta(anchors, 1, 1, 4) == 4
    assert node_delta(bump, 0, -1, 11) == 0 and node_delta(bump, 0, 11, 11) == 0


def test_stabilize_trimmed_nodes_offset_and_drop_outside_the_trim():
    settings = RenderSettings(trim_start=2, stabilize_nodes=((1, 0, 1.), (4, 0, 2.), (6, 0, 3.), (3, 1, 4.)))
    assert trimmed_nodes(settings, 4) == ((2, 0, 2.), (1, 1, 4.))
    assert offsets_key(settings) != offsets_key(RenderSettings(trim_start=2))


def test_stabilize_offsets_apply_nodes_to_the_kept_path(tmp_path):
    still = write_file(tmp_path / 'still', b'PTMMOTN1', MOTION, [(0, 0, 1)] * 5)
    # Lock: a still camera with an X node of 4 px at frame 2 keeps 0, 2, 4, 2, 0 → d = −kept, recentred by −2.
    summary = write_offsets(still, tmp_path / 'lock', (100, 80), nodes=((2, 0, 4.),))
    _, rows = records(tmp_path / 'lock', OFFSET)
    assert rows == [(2, 0), (0, 0), (-2, 0), (0, 0), (2, 0)]
    assert summary['max_shift'] == (2, 0) and summary['zoom'] == pytest.approx(100 / 96)
    assert all(point[3:5] == (0, 0) for point in summary['graph'])  # the graph keeps the automatic kept path
    # Smooth: the moving average of a still path is still, so the same node gives the same offsets.
    smooth = write_offsets(still, tmp_path / 'smooth', (100, 80), smoothing=3, nodes=((2, 0, 4.),))
    assert records(tmp_path / 'smooth', OFFSET)[1] == rows and all(p[3:5] == (0, 0) for p in smooth['graph'])
    # A node that follows a one-way drift removes it: Lock keeps the pinned path exactly.
    drift = write_file(tmp_path / 'drift', b'PTMMOTN1', MOTION, [(0, 0, 1)] + [(0, 3, 1)] * 4)
    pinned = write_offsets(drift, tmp_path / 'pinned', (100, 80), nodes=((4, 1, 12.),))
    assert records(tmp_path / 'pinned', OFFSET)[1] == [(0, 0)] * 5 and pinned['zoom'] == 1
    assert [p[4] for p in pinned['graph']] == [0] * 5 and [p[2] for p in pinned['graph']] == [0, 3, 6, 9, 12]
    # Smooth on a drift: the node subtracts its delta from each offset (up to the recentring constant).
    plain = write_offsets(drift, tmp_path / 'sp', (100, 80), smoothing=3)
    nodal = write_offsets(drift, tmp_path / 'sn', (100, 80), smoothing=3, nodes=((2, 1, 2.),))
    before, after = records(tmp_path / 'sp', OFFSET)[1], records(tmp_path / 'sn', OFFSET)[1]
    change = [a[1] - b[1] for a, b in zip(after, before)]
    assert [c - change[0] for c in change] == pytest.approx([0, -1, -2, -1, 0])
    assert [a[0] for a in after] == [b[0] for b in before] and nodal['graph'] == plain['graph']
    with pytest.raises(ValueError):
        write_offsets(still, tmp_path / 'bad', (100, 80), nodes=((5, 0, 1.),))


def test_stabilize_graph_points_keep_spikes_and_unsure_runs_when_downsampled():
    xs = [0.] * 10; xs[7] = 9.   # one shake spike
    points = graph_points(xs, [0.] * 10, ([0.] * 10, [0.] * 10), bytearray([0, 0, 1] + [0] * 7), limit=2)
    assert points == ((0, 0, 0, 0, 0, False), (7, 9, 0, 0, 0, True))
    assert graph_points([], [], None, bytearray()) == ()


def test_denoise_breaks_windows_and_spot_arguments():
    settings = RenderSettings(trim_start=2, trim_end=30, trim_cuts=((10, 14),), trim_splits=(20,),
                              denoise_enabled=True, denoise_frames=5, spots_enabled=True, spots=((1., 2.5, 3.),))
    assert denoise_breaks(settings, 40) == [8, 12, 18]
    assert denoise_window(settings, 40, 9) == (7, 3, 2)   # clipped at the cut start
    assert denoise_window(settings, 40, 14) == (14, 3, 0)  # piece after the cut
    assert denoise_window(settings, 40, 25) == (23, 5, 2)
    export = cleanup_arguments(settings, 40)
    assert export == ['--spots', '1.0,2.5,3.0', '--denoise-frames', '5', '--denoise-strength', '0.5',
                      '--denoise-breaks', '8,12,18']
    assert cleanup_arguments(settings, 40, source_index=25)[-2:] == ['--denoise-centre', '2']


def test_stabilize_fill_folds_into_the_geometry_inverse(tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, 'inspect_file', lambda *a, **k: {'width': 100, 'height': 80})
    settings = RenderSettings(stabilize_enabled=True)
    arguments = straighten_arguments(settings, tmp_path / 'A.jpg', stabilize_zoom=1.25)
    inverse = [float(v) for v in arguments[arguments.index('--geometry-inverse') + 1].split(',')]
    assert inverse == pytest.approx([.8, 0, 10, 0, .8, 8, 0, 0, 1])
    assert arguments[arguments.index('--geometry-border') + 1] == 'clamp'
    unfilled = straighten_arguments(RenderSettings(stabilize_enabled=True, stabilize_fill=False), tmp_path / 'A.jpg',
                                    stabilize_zoom=1.)
    assert unfilled[unfilled.index('--geometry-border') + 1] == 'black'
    with pytest.raises(ValueError, match='too large'):
        straighten_arguments(settings, tmp_path / 'A.jpg', stabilize_zoom=math.inf)


def test_backend_preflight_enforces_motion_requirements_before_analysis(monkeypatch, tmp_path):
    settings = RenderSettings(stabilize_enabled=True)
    monkeypatch.setenv('TIMELAPSE_RENDERER', 'ffmpeg')
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    with pytest.raises(ValueError, match='Stabilize.*native renderer'):
        validate_export_backend(settings)
    for backend in ('auto', 'cpu'):
        monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
        assert validate_export_backend(settings, executable=tmp_path / 'worker') == backend
    for backend in ('cuda', 'hip'):
        monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
        with pytest.raises(ValueError, match='Stabilize.*CPU'):
            validate_export_backend(settings)
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'invalid')
    with pytest.raises(ValueError, match='TIMELAPSE_BACKEND'):
        validate_export_backend(settings)


def test_native_command_emits_cleanup_flags_and_requires_analyses(tmp_path, monkeypatch):
    fake = tmp_path / 'timelapse-render'; fake.write_text('#!/bin/sh\n'); fake.chmod(0o755)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(fake)); monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    monkeypatch.setattr(metadata, 'inspect_file', lambda *a, **k: {'width': 100, 'height': 80})
    sequence = sequence_of(tmp_path, 6)
    settings = RenderSettings(codec_id='ffv1_mkv', stabilize_enabled=True, denoise_enabled=True,
                              spots_enabled=True, spots=((5., 5., 2.),))
    with pytest.raises(ValueError, match='motion analysis'):
        native_command(sequence, settings, tmp_path / 'out.mkv', [])
    plan = StabilizePlan(tmp_path / 'offsets', 1.1, stabilize_module.analysis_key(sequence, settings),
                         offsets_key(settings))
    command = native_command(sequence, settings, tmp_path / 'out.mkv', [], stabilize=plan)
    for flag in ('--spots', '--denoise-frames', '--geometry-inverse', '--stabilize-file'):
        assert flag in command
    assert '--denoise-breaks' not in command
    stale = StabilizePlan(plan.path, 1.1, plan.key, (3,))
    with pytest.raises(ValueError, match='does not match'):
        native_command(sequence, settings, tmp_path / 'out.mkv', [], stabilize=stale)
    with pytest.raises(ValueError, match='CPU'):
        monkeypatch.setenv('TIMELAPSE_BACKEND', 'cuda')
        native_command(sequence, settings, tmp_path / 'out.mkv', [], stabilize=plan)
    with pytest.raises(ValueError, match='exposure analysis'):
        native_command(sequence, RenderSettings(ramp_enabled=True), tmp_path / 'out.mkv', [])
    monkeypatch.setenv('TIMELAPSE_RENDERER', 'ffmpeg')
    with pytest.raises(ValueError, match='native renderer'):
        native_command(sequence, RenderSettings(denoise_enabled=True), tmp_path / 'out.mkv', ['ffmpeg'])


def test_output_preview_passes_single_frame_cleanup_variants(tmp_path, monkeypatch):
    from test_frame_preview import Runner as PreviewRunner, png
    from timelapse_maker import preview
    from timelapse_maker.project import Project, SequenceRef, Timing
    binary = tmp_path / 'native'; binary.write_text(''); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary)); monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    frames = tuple(tmp_path / f'A{index:03}.png' for index in range(9))
    for frame in frames: frame.write_bytes(png())
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, frames)
    ref = SequenceRef.of(sequence)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv'), selected_sequences=(ref,),
                      timings=((ref, Timing(trim_start=1, trim_end=8, ramp_enabled=True, stabilize_enabled=True,
                                            denoise_enabled=True, denoise_frames=5)),))
    events = []
    class Exposure:
        curve = 'curve'
        def prepare(self, *a): events.append('exposure')
        def verify(self, runner): pass
        def index_of(self, path): return frames.index(path) - 1
        def close(self): pass
    class Motion:
        zoom = 1.1
        def prepare(self, *a): events.append('motion')
        def verify(self, runner): pass
        def index_of(self, path): return frames.index(path) - 1
        def offset(self, index): return (1.5, -2.)
        def close(self): pass
    def attach(command, curve, *, start):
        events.append(start); return command
    monkeypatch.setattr(preview, 'ExposureSession', Exposure)
    monkeypatch.setattr(preview, 'StabilizeSession', Motion)
    monkeypatch.setattr(preview, 'with_exposure', attach)
    runner = PreviewRunner()
    metadata_, _ = preview.frame_preview(project, sequence, tmp_path / 'cache', runner, output_frame=3)
    command = runner.commands[0]
    shown = metadata_['source_index']
    first = max(1, shown - 2)
    assert command[command.index('--start') + 1] == str(first) and command[command.index('--frames') + 1] == str(min(9, shown + 3) - first)
    assert command[command.index('--denoise-centre') + 1] == str(shown - first)
    assert command[command.index('--stabilize-offset') + 1] == '1.5,-2.0'
    assert '--geometry-inverse' in command and '--denoise-breaks' not in command
    assert events == ['motion', 'exposure', first - 1]


def test_native_export_with_every_cleanup_tool(tmp_path, monkeypatch):
    """End to end through rendering.py: ramp (no metadata), colour drift, spots, Lock+fill stabilize, denoise."""
    import os
    import subprocess
    image = pytest.importorskip('PIL.Image')
    renderer = os.environ.get('PTM_TEST_RENDERER')
    if not renderer:
        pytest.skip('requires the primary guarded native queue')
    monkeypatch.setenv('TIMELAPSE_RENDERER', renderer); monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    monkeypatch.setenv('TIMELAPSE_MEMORY_MIB', '2048')
    from timelapse_maker import rendering
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.project import Project, SequenceRef, Timing
    from timelapse_maker.runner import FFmpegRunner
    folder = tmp_path / 'photos'; folder.mkdir()
    import random
    rng = random.Random(3)
    texture = image.new('RGB', (96, 72))
    texture.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(96 * 72)])
    for i in range(8):
        shift = (i % 3) - 1  # camera shake of ±1 px
        frame = texture.crop((8 + shift, 8, 72 + shift, 56))
        tint = image.new('RGB', frame.size, (40 if i % 2 else 0, 0, 0))
        image.blend(frame, tint, .1).save(folder / f'A{i:03}.png')
    sequence = find_sequences(folder)[0]
    ref = SequenceRef.of(sequence)
    timing = Timing(input_fps=8, ramp_enabled=True, ramp_window=3, color_drift_enabled=True, color_drift_window=3,
                    spots_enabled=True, spots=((20.5, 20.5, 3.),), stabilize_enabled=True, stabilize_smoothing=0,
                    stabilize_fill=True, denoise_enabled=True, denoise_frames=3, denoise_strength=.5)
    project = Project(settings=RenderSettings(codec_id='ffv1_mkv', input_fps=8, output_fps=8),
                      selected_sequences=(ref,), timings=((ref, timing),))
    logs = []
    result = rendering.render_project(project, [sequence], tmp_path / 'out', FFmpegRunner(), tmp_path / 'cache',
                                      log=logs.append)
    assert result.success, (result.message, logs[-20:])
    output, = result.completed
    frames = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries',
                             'stream=nb_read_frames', '-of', 'csv=p=0', str(output)],
                            capture_output=True, text=True, check=True).stdout.strip()
    from timelapse_maker.engine import TimingMap
    assert int(frames) == TimingMap(project.settings_for(ref), 8).output_frames
    assert any('camera motion' in line for line in logs) and any('exposure' in line for line in logs)
