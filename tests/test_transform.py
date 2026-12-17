"""Transform model: geometry, Level migration, piece overrides, cut carry rules and operations."""
from dataclasses import replace
import json
import math

import pytest

from timelapse_maker import cuts
from timelapse_maker.engine import RenderSettings, Sequence, render_settings_from_dict
from timelapse_maker.operations import ProjectSession, apply_edit
from timelapse_maker.project import (PROJECT_VERSION, Project, SequenceRef, Straighten, Transform, load_project,
                                     save_project)
from timelapse_maker.straighten import IDENTITY, horizon_angle, inverse_matrix
from timelapse_maker.transform import (TransformValues, geometry_border, geometry_matrix, piece_ticks, transform_matrix,
                                       transform_values, uniform)

SIZE = (640, 480)
PIECE = (1, .1, -.2, 1.5, 1.5, 7., True, False, False)


def point(m, x, y):
    d = m[6]*x + m[7]*y + m[8]
    return (m[0]*x + m[1]*y + m[2])/d, (m[3]*x + m[4]*y + m[5])/d


def multiply(a, b):
    return tuple(sum(a[r*3+k]*b[k*3+c] for k in range(3)) for r in range(3) for c in range(3))


def old_level(angle, auto_fill, flip_h, flip_v, size, crop=None):
    """Level's matrix before schema 20 (git HEAD straighten.py), written out independently."""
    ox, oy, w, h = crop or (0, 0, *size)
    cx, cy = w/2, h/2
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    m = (c, -s, cx-c*cx+s*cy, s, c, cy-s*cx-c*cy, 0., 0., 1.)
    if auto_fill:
        corners = ((0, 0), (w, 0), (w, h), (0, h))
        poly = [point(m, *p) for p in corners]
        zoom = 1.
        for i, (x, y) in enumerate(poly):
            dx, dy = poly[(i+1) % 4][0]-x, poly[(i+1) % 4][1]-y
            zoom = max(zoom, (abs(dx)*cy + abs(dy)*cx) / (dx*(cy-y) - dy*(cx-x)))
        m = multiply((zoom, 0., cx*(1-zoom), 0., zoom, cy*(1-zoom), 0., 0., 1.), m)
    if flip_h:
        m = multiply((-1., 0., w, 0., 1., 0., 0., 0., 1.), m)
    if flip_v:
        m = multiply((1., 0., 0., 0., -1., h, 0., 0., 1.), m)
    return multiply((1., 0., ox, 0., 1., oy, 0., 0., 1.), multiply(m, (1., 0., -ox, 0., 1., -oy, 0., 0., 1.)))


def T(**values):
    return RenderSettings(transform_enabled=True, **values)


# -- geometry -----------------------------------------------------------------

def test_neutral_or_disabled_is_identity():
    assert transform_matrix(RenderSettings(), SIZE) == IDENTITY
    assert transform_matrix(T(), SIZE) == IDENTITY
    assert transform_matrix(RenderSettings(transform_rotation=30, transform_zoom=(2, 2)), SIZE) == IDENTITY
    assert geometry_matrix(T(), SIZE) == IDENTITY


def test_position_moves_centre_by_canvas_fraction_and_zoom_scales_about_centre():
    m = geometry_matrix(T(transform_position=(.25, -.5)), SIZE)
    assert point(m, 320, 240) == pytest.approx((320 + .25*640, 240 - .5*480))
    z = geometry_matrix(T(transform_zoom=(2, .5)), SIZE)
    assert point(z, 320, 240) == pytest.approx((320, 240))
    assert point(z, 420, 340) == pytest.approx((520, 290))
    cropped = RenderSettings(crop_enabled=True, crop_x=100, crop_y=40, crop_width=200, crop_height=100,
                             transform_enabled=True, transform_position=(.5, 0))
    assert point(geometry_matrix(cropped, SIZE), 200, 90) == pytest.approx((300, 90))


@pytest.mark.parametrize('angle', [-30., 12., 90.])
def test_rotation_sign_matches_level(angle):
    level = RenderSettings(straighten_enabled=True, straighten_angle=max(-45, min(45, angle)), straighten_auto_fill=False)
    transform = T(transform_rotation=max(-45, min(45, angle)))
    assert geometry_matrix(transform, SIZE) == pytest.approx(geometry_matrix(level, SIZE))
    m = geometry_matrix(T(transform_rotation=angle), SIZE)
    r = math.radians(angle)
    assert point(m, 420, 240) == pytest.approx((320 + 100*math.cos(r), 240 + 100*math.sin(r)))


def test_flips_about_pixel_centre():
    m = geometry_matrix(T(transform_flip_horizontal=True, transform_flip_vertical=True), SIZE)
    assert point(m, .5, .5) == pytest.approx((639.5, 479.5))


def test_fill_covers_canvas_and_border_rule():
    filled = T(transform_rotation=20, transform_fill=True)
    inverse = inverse_matrix(geometry_matrix(filled, SIZE))
    for corner in ((0, 0), (640, 0), (640, 480), (0, 480)):
        x, y = point(inverse, *corner)
        assert -1e-6 <= x <= 640 + 1e-6 and -1e-6 <= y <= 480 + 1e-6
    assert geometry_border(filled, SIZE) == 'clamp'
    assert geometry_border(T(transform_rotation=20), SIZE) == 'black'
    assert geometry_border(replace(filled, transform_position=(.1, 0)), SIZE) == 'black'
    assert geometry_border(T(transform_zoom=(2, 2)), SIZE) == 'clamp'
    assert geometry_border(T(transform_pieces=(PIECE,)), SIZE) == 'black'  # a piece rotates without fill


@pytest.mark.parametrize('angle,fill,flip_h,flip_v,crop', [
    (5., True, False, False, None), (-12.5, False, True, False, None), (30., True, True, True, None),
    (0., True, False, True, None), (8., True, True, False, (100, 40, 400, 300))])
def test_migrated_v19_matches_old_level_exactly(tmp_path, angle, fill, flip_h, flip_v, crop):
    ref = SequenceRef('/clips/a', 'a', '.png', 0, 3)
    path = tmp_path / 'old.tlmaker'
    save_project(Project(selected_sequences=(ref,)), path)
    data = json.loads(path.read_text())
    data['version'] = 19
    data['settings'].update(straighten_enabled=True, straighten_angle=angle, straighten_auto_fill=fill,
                            straighten_flip_horizontal=flip_h, straighten_flip_vertical=flip_v)
    if crop:
        data['settings'].update(crop_enabled=True, crop_x=crop[0], crop_y=crop[1], crop_width=crop[2], crop_height=crop[3])
    for name in ('transform_enabled', 'transform_position', 'transform_zoom', 'transform_rotation',
                 'transform_flip_horizontal', 'transform_flip_vertical', 'transform_fill', 'transform_pieces'):
        data['settings'].pop(name)
    path.write_text(json.dumps(data))
    settings = load_project(path).settings
    assert settings.straighten_angle == 0 and not settings.straighten_enabled
    assert settings.transform_enabled and settings.transform_rotation == angle
    assert geometry_matrix(settings, SIZE) == pytest.approx(old_level(angle, fill, flip_h, flip_v, SIZE, crop), abs=1e-9)


# -- migration ----------------------------------------------------------------

def _v19(tmp_path, settings, clip_straighten):
    ref = SequenceRef('/clips/a', 'a', '.png', 0, 3)
    other = SequenceRef('/clips/b', 'b', '.png', 0, 3)
    path = tmp_path / 'v19.tlmaker'
    save_project(Project(selected_sequences=(ref, other), straightens=((ref, Straighten(True)),)), path)
    data = json.loads(path.read_text())
    data['version'] = 19
    data['settings'].update(settings)
    data['straightens'][0]['straighten'].update(clip_straighten)
    data.pop('transforms')
    path.write_text(json.dumps(data))
    return load_project(path), ref, other


def test_v19_horizon_stays_in_level_and_flips_move(tmp_path):
    guide = [0, 0, 100, 10]
    project, ref, other = _v19(tmp_path, {'straighten_enabled': True, 'straighten_horizon': guide,
                                          'straighten_angle': horizon_angle(guide), 'straighten_flip_horizontal': True},
                               {'straighten_angle': 4, 'straighten_flip_vertical': True, 'straighten_auto_fill': False})
    default = project.settings
    assert default.straighten_enabled and default.straighten_angle == pytest.approx(horizon_angle(guide))
    assert default.transform_enabled and default.transform_flip_horizontal and default.transform_rotation == 0
    expected = old_level(horizon_angle(guide), True, True, False, SIZE)
    assert geometry_matrix(project.settings_for(other), SIZE) == pytest.approx(expected)
    clip = project.settings_for(ref)
    assert not clip.straighten_enabled and clip.straighten_angle == 0
    assert (clip.transform_rotation, clip.transform_fill, clip.transform_flip_vertical,
            clip.transform_flip_horizontal) == (4, False, True, False)
    assert geometry_matrix(clip, SIZE) == pytest.approx(old_level(4, False, False, True, SIZE))


def test_v19_clip_without_rotation_overrides_default_transform(tmp_path):
    project, ref, other = _v19(tmp_path, {'straighten_enabled': True, 'straighten_angle': 3}, {})
    assert project.settings.transform_rotation == 3 and dict(project.transforms)[ref] == Transform()
    assert geometry_matrix(project.settings_for(ref), SIZE) == IDENTITY
    disabled, _, _ = _v19(tmp_path, {'straighten_angle': 3, 'straighten_flip_vertical': True}, {})
    assert not disabled.settings.transform_enabled and disabled.settings.transform_flip_vertical
    assert geometry_matrix(disabled.settings_for(other), SIZE) == IDENTITY


def test_v20_roundtrip_with_piece_overrides(tmp_path):
    ref = SequenceRef('/clips/a', 'a', '.png', 0, 3)
    transform = Transform(True, (.1, 0), (1.2, 1.2), -5., True, False, True, (PIECE,))
    project = Project(selected_sequences=(ref,), transforms=((ref, transform),))
    path = tmp_path / 'v20.tlmaker'
    save_project(project, path)
    data = json.loads(path.read_text())
    assert data['version'] == PROJECT_VERSION >= 20 and data['transforms'][0]['transform']['transform_pieces'] == [list(PIECE)]
    assert load_project(path) == project
    data['transforms'][0]['transform']['bogus'] = 1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match='Transform'):
        load_project(path)


# -- values, pieces, validation ------------------------------------------------

def test_piece_override_selection_and_uniform():
    s = T(transform_rotation=2, transform_pieces=(PIECE,))
    assert transform_values(s) == TransformValues(rotation=2.)
    assert transform_values(s, 0) == transform_values(s) and transform_values(s, 1) == TransformValues(*PIECE[1:])
    assert transform_matrix(s, SIZE, 1) != transform_matrix(s, SIZE, 0)
    assert not uniform(s) and uniform(replace(s, transform_enabled=False)) and uniform(T())
    assert uniform(T(transform_pieces=((3, *TransformValues()),)))
    off = replace(s, transform_enabled=False)
    assert transform_matrix(off, SIZE, 1) == IDENTITY


def test_piece_ticks_follow_cuts_and_retime():
    s = RenderSettings(trim_splits=(5,), trim_cuts=((8, 10),))
    assert piece_ticks(s, 20) == ((0, 0), (5, 1), (8, 2))
    assert piece_ticks(replace(s, retime_enabled=True, retime_speed=2.), 20) == ((0, 0), (3, 1), (4, 2))
    assert piece_ticks(RenderSettings(trim_start=3), 20) == ((0, 0),)


@pytest.mark.parametrize('fields', [
    {'transform_enabled': 1}, {'transform_position': (3, 0)}, {'transform_position': (0,)},
    {'transform_zoom': (0, 1)}, {'transform_zoom': (1, 21)}, {'transform_rotation': 361},
    {'transform_rotation': float('nan')}, {'transform_rotation': True}, {'transform_fill': 'yes'},
    {'transform_flip_horizontal': 0}, {'transform_pieces': ((1, 0, 0, 1, 1, 0, False, False),)},
    {'transform_pieces': ((1, *TransformValues()), (1, *TransformValues()))},
    {'transform_pieces': ((-1, *TransformValues()),)}, {'transform_pieces': ((0, 0, 0, 1, 1, 0, 1, False, False),)},
])
def test_validation_errors(fields):
    for factory in (lambda: Transform(**fields), lambda: render_settings_from_dict(fields)):
        with pytest.raises(ValueError, match='Transform'):
            factory()


def test_json_lists_normalize_to_tuples():
    s = render_settings_from_dict({'transform_position': [0, 1], 'transform_pieces': [[0, 0, 0, 1, 1, 0, False, False, False]]})
    assert s.transform_position == (0., 1.) and s.transform_pieces == ((0, 0., 0., 1., 1., 0., False, False, False),)


# -- cuts carry rules ----------------------------------------------------------

def _p(index, rotation):
    return (index, 0., 0., 1., 1., float(rotation), False, False, False)


def test_cuts_carry_piece_overrides():
    base = RenderSettings(trim_splits=(5, 10), transform_pieces=(_p(1, 1), _p(2, 2)))
    split = cuts.split(base, 20, 7)
    assert split.transform_pieces == (_p(1, 1), _p(2, 1), _p(3, 2))
    assert cuts.remove_piece(base, 20, 6).transform_pieces == (_p(1, 2),)  # middle piece dropped, later shift down
    head = cuts.remove_piece(RenderSettings(trim_splits=(5,), transform_pieces=(_p(0, 9), _p(1, 1))), 20, 0)
    assert head.trim_start == 5 and head.transform_pieces == (_p(0, 1),)
    removed = cuts.remove_piece(base, 20, 6)
    restored = cuts.restore_cut(removed, 20, 5)
    assert len(cuts.TimingMap(restored, 20).pieces) == 3 and restored.transform_pieces == (_p(2, 2),)
    assert cuts.clear_cuts(RenderSettings(trim_splits=(5,), transform_pieces=(_p(0, 3), _p(1, 1)))).transform_pieces == (_p(0, 3),)
    for moved in (cuts.roll(base, 20, 1, 2), cuts.ripple(base, 20, 1, 'out', -1), cuts.slip(base, 20, 1, 1),
                  cuts.slide(base, 20, 1, 1)):
        assert moved.transform_pieces == base.transform_pieces
    trimmed = cuts.normalize(replace(base, trim_end=8), 20)
    assert trimmed.transform_pieces == (_p(1, 1),)


# -- operations ----------------------------------------------------------------

def _session(tmp_path, count=20):
    root = tmp_path / 'in'
    root.mkdir()
    frames = tuple(root / f'a{i:03}.png' for i in range(count))
    for frame in frames:
        frame.touch()
    seq = Sequence(root, 'a', '.png', 0, 3, frames)
    session = ProjectSession(Project(selected_sequences=(SequenceRef.of(seq),)))
    session.set_catalog([seq])
    return session, SequenceRef.of(seq)


def test_operations_transform_edits_piece_overrides_and_undo(tmp_path):
    session, ref = _session(tmp_path)
    apply_edit(session, {'clip': 1, 'transform': {'transform_enabled': True, 'transform_rotation': 3,
                                                  'transform_position': [.1, 0]}})
    s = session.current.settings_for(ref)
    assert s.transform_enabled and s.transform_rotation == 3 and s.transform_position == (.1, 0.)
    assert session.current.settings == RenderSettings()
    apply_edit(session, {'clip': 1, 'timing': {'split': 10}})
    apply_edit(session, {'clip': 1, 'transform': {'piece': 1, 'values': {'rotation': -4, 'fill': True}}})
    s = session.current.settings_for(ref)
    assert s.transform_pieces == ((1, .1, 0., 1., 1., -4., False, False, True),)
    report = session.inspect()['clips'][0]['transform']
    assert report['rotation'] == 3 and report['pieces'] == [{'piece': 1, 'x': .1, 'y': 0., 'zoom_x': 1., 'zoom_y': 1.,
        'rotation': -4., 'flip_horizontal': False, 'flip_vertical': False, 'fill': True}]
    apply_edit(session, {'clip': 1, 'timing': {'split': 15}})
    assert [e[0] for e in session.current.settings_for(ref).transform_pieces] == [1, 2]
    apply_edit(session, {'clip': 1, 'timing': {'clear_cuts': True}})
    assert session.current.settings_for(ref).transform_pieces == ()
    session.undo()
    apply_edit(session, {'clip': 1, 'transform': {'piece': 2, 'reset': True}})
    assert [e[0] for e in session.current.settings_for(ref).transform_pieces] == [1]
    session.undo(); session.undo()
    assert [e[0] for e in session.current.settings_for(ref).transform_pieces] == [1]


@pytest.mark.parametrize('edit,message', [
    ({'piece': 5, 'values': {'rotation': 1}}, 'piece index'),
    ({'piece': 0, 'values': {'zoom_x': 0}}, 'Zoom X'),
    ({'piece': 0, 'values': {'spin': 1}}, 'Unknown'),
    ({'piece': 0, 'reset': False}, 'reset must be true'),
    ({'piece': 0, 'values': {}, 'transform_rotation': 1}, 'exactly'),
    ({'transform_rotation': 400}, 'Rotation'),
    ({'transform_flip_horizontal': 'yes'}, 'Flip horizontal'),
])
def test_operations_transform_validation_is_atomic(tmp_path, edit, message):
    session, _ = _session(tmp_path)
    before, revision = session.current, session.revision
    with pytest.raises(ValueError, match=message):
        apply_edit(session, {'clip': 1, 'output_folder': '/uncommitted', 'transform': edit})
    assert session.current == before and session.revision == revision
