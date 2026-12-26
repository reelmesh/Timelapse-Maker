"""Fixed-reference placement, common crop, exclusions and native single-pass composition."""
from dataclasses import replace
import math
import struct

import pytest

from timelapse_maker import rendering, subject_tracking as track
from timelapse_maker.deflicker import Analysis, HEADER
from timelapse_maker.engine import RenderSettings, find_sequences, render_settings_from_dict
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef, load_project, save_project
from timelapse_maker.runner import FFmpegRunner
from timelapse_maker.stabilize import StabilizeSession, analysis_key, offsets_key
from timelapse_maker.straighten import IDENTITY, _project, inverse_matrix
from test_cleanup_pipeline import sequence_of
from test_native import native_binary, pixels


def shift(x, y=0.):
    return 1., 0., x, 0., 1., y, 0., 0., 1.


def _motion(tmp_path, matrices):
    path = tmp_path / 'matches'
    with path.open('wb') as file:
        file.write(HEADER.pack(b'PTMSUBJ1', len(matrices), track._FIT.size))
        for matrix in matrices:
            file.write(track._FIT.pack(*(matrix or IDENTITY), float(bool(matrix)), .01))
    return Analysis(path, 'source', len(matrices), 0, None)


@pytest.mark.parametrize('field,value', [
    ('model', 'full'), ('reference', False), ('reference', -1), ('regions', [[1, 2, 20, 20]] * 4),
    ('exclusions', [[2, 4, 8, 32]]), ('exclusions', [None]), ('zoom_limit', .9), ('zoom_limit', float('nan')),
    ('corners', [[0, 0], [300, 300], [300, 0], [0, 300]]), ('corners', [[1, 2]]),
])
def test_validation_rejects_malformed_tracking(field, value):
    with pytest.raises(ValueError, match='Stabilize'):
        render_settings_from_dict({'stabilize_' + field: value})


def test_edits_persist_and_keep_original_tracker_for_old_settings(tmp_path):
    clip = sequence_of(tmp_path, 6)
    ref = SequenceRef.of(clip)
    session = ProjectSession(Project(selected_sequences=(ref,)).with_clips((ref,)))
    session.set_catalog((clip,))
    initial = session.current
    patch = {'stabilize_model': 'perspective', 'stabilize_enabled': True, 'stabilize_reference': 2,
             'stabilize_regions': [[100, 40, 100, 60]], 'stabilize_exclusions': [[200, 200, 80, 90]],
             'stabilize_corners': [[10, 10], [300, 15], [290, 190], [20, 200]], 'stabilize_zoom_limit': 1.08}
    apply_edit(session, {'clip': session.clip_id(ref), 'timing': patch})
    path = tmp_path / 'test.tlmaker'
    save_project(session.current, path)
    assert load_project(path) == session.current
    settings = session.current.settings_for(ref)
    assert settings.stabilize_corners[2] == (290, 190)
    assert analysis_key(clip, settings) != analysis_key(clip, replace(settings, stabilize_reference=1))
    assert analysis_key(clip, settings) == analysis_key(clip, replace(settings, stabilize_zoom_limit=1.2))
    assert offsets_key(settings) != offsets_key(replace(settings, stabilize_zoom_limit=1.2))
    assert session.undo() == initial and initial.settings.stabilize_model == 'translation'


def _pairs(matrix):
    for y in range(160, 2480, 280):
        for x in range(250, 4500, 430):
            yield x, y, *_project(matrix, (x, y)), 1.


@pytest.mark.parametrize('model,matrix', [
    ('similarity', (1.002, -.012, 8., .012, 1.002, -3., 0., 0., 1.)),
    ('perspective', (1.001, -.01, 8., .012, 1.002, -3., .000002, -.000001, 1.))
])
def test_fit_rejects_a_moving_subject_and_recovers_known_source_corners(model, matrix):
    size = 4592, 2584
    points = list(_pairs(matrix))
    for i in range(0, len(points), 6):
        x, y, *_ = points[i]
        points[i] = x, y, x + 40., y + 110., 1.
    measured, confidence, rms = track.fit(points, size, model)
    assert confidence > .8 and rms < .001
    for p in track._corners(size):
        assert math.dist(_project(measured, p), _project(matrix, p)) < 1.


def test_planar_tracking_rejects_parallax_degenerate_support_and_unstable_transforms():
    a, b = list(_pairs(shift(2.))), list(_pairs(shift(-5.)))
    assert track.fit(a[::2] + b[1::2], (4592, 2584), 'perspective') is None
    assert track.fit(a[:10] * 2, (4592, 2584), 'perspective') is None
    assert track.fit(list(_pairs(shift(3000.))), (4592, 2584), 'similarity') is None


def test_fill_intersects_only_kept_frames_even_while_smoothing_and_reports_lost_tracks(tmp_path):
    size = 100, 80
    motion = _motion(tmp_path, [IDENTITY, shift(4.), shift(28.), None, shift(2.)])
    target = tmp_path / 'tracked'
    base = RenderSettings(stabilize_model='similarity', trim_cuts=((2, 3),))
    for smooth in (0, 3):
        summary = track.write_transforms(motion, target, size, replace(base, stabilize_smoothing=smooth))
        assert summary['unreliable_frames'] == 1 and summary['unreliable_spans'] == ((3, 4),)
        assert summary['zoom'] <= 1.05 and summary['correction_fraction'] == 1.
        assert track.read_transform(target, 2) == IDENTITY
        if smooth == 0:
            assert summary['zoom'] == pytest.approx(100 / 96, abs=.0001)
            assert track.read_transform(target, 1) == track.read_transform(target, 3)
        for i in range(5):
            for point in track._corners(size):
                x, y = _project(track.read_transform(target, i), point)
                assert -.0001 <= x <= 100.0001 and -.0001 <= y <= 80.0001
    cropped = replace(base, crop_enabled=True, crop_x=10, crop_y=10, crop_width=80, crop_height=60)
    assert track.write_transforms(motion, target, size, cropped)['zoom'] == 1.
    capped = track.write_transforms(motion, target, size, replace(base, trim_cuts=()))
    assert capped['zoom'] == 1.05 and capped['required_zoom'] > 1.3 and 0 < capped['correction_fraction'] < .5
    expanded = track.write_transforms(motion, target, size, replace(base, trim_cuts=(), stabilize_zoom_limit=1.5))
    assert expanded['zoom'] == pytest.approx(100 / 72, abs=.0001) and expanded['correction_fraction'] == 1.
    old = target.read_bytes()
    with pytest.raises(ValueError, match='cancelled'):
        track.write_transforms(motion, target, size, base, lambda: True)
    assert old == target.read_bytes()


def test_manual_nodes_and_canvas_are_composed_only_once(tmp_path):
    motion = _motion(tmp_path, [IDENTITY] * 3)
    target = tmp_path / 'tracked'
    canvas = ((10., 10.), (190., 15.), (190., 140.), (10., 135.))
    settings = RenderSettings(stabilize_model='perspective', stabilize_fill=False, stabilize_corners=canvas,
                              stabilize_nodes=((1, 0, 3.),))
    track.write_transforms(motion, target, (200, 150), settings)
    base = inverse_matrix(track.read_transform(target, 0))
    rectified = [_project(base, p) for p in canvas]
    assert rectified[0][1] == pytest.approx(rectified[1][1])
    assert rectified[2][0] == pytest.approx(rectified[1][0])
    x, y = _project(track.read_transform(target, 0), (100, 75))
    assert _project(track.read_transform(target, 1), (100, 75)) == pytest.approx((x-3, y))


def test_perspective_fill_and_capped_correction_keep_every_retained_corner_inside(tmp_path):
    size = 4592, 2584
    motion = _motion(tmp_path, [IDENTITY, (.99, -.04, 65., .04, 1.011, -65., .00001, -.000007, 1.),
                               (1., .013, -76., -.013, 1., 90., -.000007, .000004, 1.)])
    target = tmp_path / 'tracked'
    for limit in (1., 1.05, 1.5):
        s = RenderSettings(stabilize_model='perspective', stabilize_zoom_limit=limit)
        summary = track.write_transforms(motion, target, size, s)
        assert 1. <= summary['zoom'] <= limit
        assert summary['required_zoom'] > 1.05
        for i in range(3):
            for corner in track._corners(size):
                projected = _project(track.read_transform(target, i), corner)
                assert all(-.0001 <= p <= extent+.0001 for p, extent in zip(projected, size))


def test_failed_proposal_and_touching_corners_preserve_last_good_file(tmp_path):
    target = tmp_path / 'tracked'
    target.write_bytes(b'last good view')
    settings = RenderSettings(stabilize_model='perspective')
    samples = _motion(tmp_path, [IDENTITY, IDENTITY])
    template = tmp_path / 'bad-template'
    template.write_bytes(b'broken')
    with pytest.raises(ValueError):
        track.write_transforms(replace(samples, references=template), target, (200, 150), settings)
    assert target.read_bytes() == b'last good view'
    with pytest.raises(ValueError, match='no shared area'):
        track.write_transforms(samples, target, (200, 150), replace(
            settings, stabilize_nodes=((1, 0, 200.), (1, 1, 150.))))
    assert target.read_bytes() == b'last good view'


def test_canvas_proposal_needs_actual_four_sided_evidence(tmp_path):
    path = tmp_path / 'reference'
    width, height = 220, 180
    for white in (True, False):
        with path.open('wb') as file:
            file.write(HEADER.pack(b'PTMGRID1', 1, 8+2*width*height))
            file.write(struct.pack('<2I', width, height))
            for y in range(height):
                for x in range(width):
                    code = 52000 if white and 22 <= x < 198 and 16 <= y < 150 else 14000
                    file.write(struct.pack('<H', code))
        proposed = track.propose_corners(path, (width, height))
        assert proposed == (((22., 16.), (198., 16.), (198., 150.), (22., 150.)) if white else ())


def test_native_subject_tracking_matches_output_preview_and_excludes_the_bump(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    image = pytest.importorskip('PIL.Image')
    filters = pytest.importorskip('PIL.ImageFilter')
    size = 480, 320
    folder = tmp_path / 'photos'
    folder.mkdir()
    raw = np.random.default_rng(410).integers(50, 210, (size[1], size[0]), dtype='uint8')
    source = image.fromarray(raw).filter(filters.GaussianBlur(1.0)).convert('RGB')
    # A mild rotation and zoom, a large excluded bump and a moving object.
    true = (1.003, -.009, 1.3, .009, 1.003, -3.1, 0., 0., 1.)
    expected = (IDENTITY, true, shift(32., -15.), shift(-2., 2.))
    for i, transform in enumerate(expected):
        frame = source.transform(size, image.Transform.AFFINE, inverse_matrix(transform)[:6],
                                 image.Resampling.BICUBIC, fillcolor=(130, 130, 130))
        if i:
            frame.paste((225, 160, 130), (125, 90, 260, 245))
        frame.save(folder / f'C{i:03}.png')
    seq, = find_sequences(folder)
    settings = RenderSettings(codec_id='ffv1_mkv', trim_cuts=((2, 3),), stabilize_model='similarity',
                              stabilize_enabled=True, stabilize_exclusions=((120, 85, 145, 165),))
    cache = tmp_path / 'cache'
    session = StabilizeSession()
    runner = FFmpegRunner()
    runner.analysis_cache = cache / 'analyses'
    try:
        session.prepare(seq, replace(settings, stabilize_fill=False), cache, runner)
        analysis = session.analysis
        assert session.summary['unreliable_frames'] == 0
        for i in (0, 1, 3):
            measured = session.offset(i)
            error = max(math.dist(_project(measured, p), _project(expected[i], p)) for p in track._corners(size))
            print(f'Frame {i} maximum corner error {error:.4f} px')
            assert error < 1.
        session.prepare(seq, settings, cache, runner)
        assert session.analysis is analysis and session.zoom <= 1.05
        assert session.summary['correction_fraction'] == 1.
    finally:
        session.close()
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(seq),))
    result = rendering.render_project(project, [seq], tmp_path / 'output', runner, cache)
    assert result.success, result.message
    movie, = result.completed
    actual = pixels(movie, *size)
    assert len(actual) == 3 and actual.min() > 0
    for tick in (0, 1, 2):
        metadata, png = frame_preview(project, seq, cache, runner, output_frame=tick, region=(0, 0, *size))
        assert metadata['source_index'] == (0, 1, 3)[tick]
        still = tmp_path / 'proof.png'
        still.write_bytes(png)
        assert np.array_equal(actual[tick], pixels(still, *size)[0])
