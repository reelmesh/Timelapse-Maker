"""Stored motion samples exercise the same placement files used for inspection and delivery."""
from dataclasses import replace

import pytest

from timelapse_maker import metadata, ramp, subject_tracking as track
from timelapse_maker.deflicker import ExposureSession, GAIN
from timelapse_maker.engine import RenderSettings
from timelapse_maker.stabilize import MOTION, graph_points, read_offset, write_offsets
from timelapse_maker.straighten import IDENTITY, _project
from test_cleanup_pipeline import Runner, records, sequence_of, write_file
from test_subject_tracking import _motion, shift


@pytest.mark.parametrize('missing', ['exposure_time', 'iso', 'aperture'])
def test_ramp_fills_incomplete_exif_from_retained_photos_only(tmp_path, monkeypatch, missing):
    sequence = sequence_of(tmp_path, 10)
    normal = dict(exposure_time='1/100 s', iso=100, aperture=4)
    bright = dict(normal, iso=400)
    incomplete = {key: value for key, value in bright.items() if key != missing}
    settings = RenderSettings(trim_start=1, trim_end=8, trim_cuts=((1, 2), (4, 5), (8, 9)),
                              ramp_enabled=True, ramp_window=3)
    reads = []
    def inspect(path, cancelled=None):
        index = sequence.frames.index(path)
        reads.append(index)
        return incomplete if index in (2, 5) else normal if index in (3, 6, 7) else bright
    monkeypatch.setattr(metadata, 'inspect_file', inspect)
    monkeypatch.setattr(ramp, '_CACHE', {})

    corrections, report = ramp.ramp_corrections(sequence, settings)
    assert report == {'ramp_missing_frames': 2, 'ramp_available': True}
    assert list(corrections) == pytest.approx([0.] * 8)
    # The graph preserves the decode-domain end for node interpolation, even when Out is cut.
    points = ramp.graph_points(sequence, settings, limit=4)
    assert [index for index, _, _ in points] == [1, 4, 6, 7]
    assert all(value == corrected == ramp.settings_ev(normal) for _, value, corrected in points)
    assert reads == [2, 3, 5, 6, 7]


def test_cut_only_exif_cannot_enable_hidden_ramp_nodes(tmp_path, monkeypatch):
    sequence = sequence_of(tmp_path, 5)
    settings = RenderSettings(trim_cuts=((1, 2),), ramp_enabled=True, ramp_window=3, ramp_nodes=((2, .75),))
    monkeypatch.setattr(ramp, '_CACHE', {})
    monkeypatch.setattr(metadata, 'inspect_file', lambda path, **_:
                        dict(exposure_time='1/50 s', iso=100, aperture=4) if path == sequence.frames[1] else {})
    session = ExposureSession()
    try:
        for current, expected in ((settings, 0.), (replace(settings, trim_cuts=()), .75), (settings, 0.)):
            session.prepare(sequence, current, tmp_path, Runner())
            assert session.summary['ramp_missing_frames'] == 4
            assert session.summary['ramp_available'] == bool(expected)
            assert bool(ramp.graph_points(sequence, current)) == bool(expected)
            assert records(session.curve, GAIN)[1][2] == pytest.approx((expected,))
    finally:
        session.close()


def test_smooth_does_not_zoom_or_move_kept_photos_for_a_cut_bump(tmp_path):
    rows = [(0., 0., 1.)] * 7
    rows[3:5] = [(24., -12., 1.), (-24., 12., 1.)]
    source = write_file(tmp_path / 'motion', b'PTMMOTN1', MOTION, rows)
    target = tmp_path / 'offsets'
    result = write_offsets(source, target, (100, 80), smoothing=3, cuts=((3, 4),), zoom_limit=1.05)
    kept = [0, 1, 2, 4, 5, 6]
    assert result['zoom'] == result['required_zoom'] == 1.
    assert result['max_shift'] == (0., 0.)
    assert all(read_offset(target, index) == (0., 0.) for index in kept)
    assert [point[0] for point in result['graph']] == kept


@pytest.mark.parametrize('window', [3, 7, 301])
def test_smooth_across_cuts_matches_the_same_motion_in_a_shorter_take(tmp_path, window):
    positions = [0, 18, 19, 51, 44, 21, 20, -35, 18, 22, 65]
    retained = [1, 2, 5, 6, 8, 9]
    cuts = ((0, 1), (3, 5), (7, 8), (10, 11))

    def stabilize(name, positions, cuts):
        steps = [(0., 0., 1.)] + [(b-a, a-b, 1.) for a, b in zip(positions, positions[1:])]
        path = write_file(tmp_path / 'motion', b'PTMMOTN1', MOTION, steps)
        return write_offsets(path, tmp_path / name, (100, 80), smoothing=window, cuts=cuts)

    cut = stabilize('cut', positions, cuts)
    short = stabilize('short', [positions[i] for i in retained], ())
    assert cut['zoom'] == pytest.approx(short['zoom'])
    for row, original in enumerate(retained):
        assert read_offset(tmp_path / 'cut', original) == pytest.approx(read_offset(tmp_path / 'short', row))


def test_cut_motion_does_not_hide_retained_spikes_or_make_them_uncertain():
    points = graph_points([0., 7., 90., 5., 8.], [0.] * 5, None, bytearray([0, 0, 1, 0, 1]),
                          limit=2, ranges=((0, 2), (3, 5)))
    assert [(p[0], p[-1]) for p in points] == [(1, True), (4, False)]


@pytest.mark.parametrize('model', ['similarity', 'perspective'])
@pytest.mark.parametrize('limit', [1., 1.05, 1.5])
def test_reported_motion_matches_fill_limited_placement_with_manual_nodes(tmp_path, model, limit):
    motion = _motion(tmp_path, [IDENTITY, shift(21., 3.), shift(-30., -20.), IDENTITY])
    target = tmp_path / 'placement'
    settings = RenderSettings(stabilize_model=model, stabilize_zoom_limit=limit, trim_cuts=((2, 3),),
                              stabilize_nodes=((1, 0, 4.), (1, 1, -1.)))
    report = track.write_transforms(motion, target, (100, 80), settings)
    fraction = report['correction_fraction']
    assert (fraction < 1.) == (limit < 1.5)
    assert report['max_shift'] == pytest.approx((17. * fraction, 4. * fraction))
    # The common fill transform cancels when comparing the same point on the two photos.
    first = _project(track.read_transform(target, 0), (50., 40.))
    second = _project(track.read_transform(target, 1), (50., 40.))
    assert tuple(b-a for a, b in zip(first, second)) == pytest.approx(report['max_shift'])
