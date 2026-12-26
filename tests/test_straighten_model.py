"""Pure reference geometry, schema12, shared history and recovery for Straighten."""
from dataclasses import asdict, replace
import json
import math
from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, Sequence, ffmpeg_command, find_sequences, render_settings_from_dict
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit, import_folder, project_from_editor
from timelapse_maker.project import Crop, PanZoom, Project, SequenceRef, Straighten, Timing, load_project, save_project
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from timelapse_maker.rendering import validate_project_sources
from timelapse_maker.straighten import IDENTITY, horizon_angle, inverse_matrix, ordered_quad, straighten_matrix, validate_straighten
from timelapse_maker.project import PROJECT_VERSION


def point(matrix, x, y):
    denominator = matrix[6]*x + matrix[7]*y + matrix[8]
    return (matrix[0]*x + matrix[1]*y + matrix[2])/denominator, (matrix[3]*x + matrix[4]*y + matrix[5])/denominator


@pytest.mark.parametrize('fields', [
    {'straighten_enabled': 1}, {'straighten_auto_fill': 'yes'}, {'straighten_mode': 'warp'}, {'straighten_mode': None},
    {'straighten_angle': True}, {'straighten_angle': float('nan')}, {'straighten_angle': float('inf')},
    {'straighten_angle': 45.1}, {'straighten_angle': -46}, {'straighten_angle': '2'},
    {'straighten_edge_a': [0, 0, 5]}, {'straighten_edge_a': [False, 0, 5, 5]},
    {'straighten_edge_a': [0, 0, float('nan'), 5]}, {'straighten_edge_a': [0, 0, float('inf'), 5]},
    {'straighten_edge_a': [-1, 0, 5, 5]}, {'straighten_edge_a': [0, 0, 32769, 5]},
    {'straighten_edge_a': [0, 0, 0, 0]}, {'straighten_horizon': [0, 0, .1, .1]},
    {'straighten_horizon': [0, 0, 100, 20], 'straighten_angle': 0},
    {'straighten_edge_a': [0, 0, 640, 480], 'straighten_edge_b': [640, 0, 0, 480]},
])
def test_strict_model_json_types_and_degenerate_guides(fields):
    for factory in (lambda: Straighten(**fields), lambda: render_settings_from_dict(fields)):
        with pytest.raises(ValueError):
            factory()


@pytest.mark.parametrize('line, expected', [((0,0,100,0), 0), ((100,0,0,0), 0),
                                           ((0,0,0,100), 0), ((0,100,0,0), 0),
                                           ((0,0,100,100), 45), ((0,100,100,0), 45),
                                           ((0,0,100,10), -math.degrees(math.atan(.1)))])
def test_horizon_levels_nearest_axis_independent_of_endpoint_direction(line, expected):
    assert horizon_angle(line) == pytest.approx(expected)
    assert horizon_angle((*line[2:], *line[:2])) == pytest.approx(expected)


def test_normalized_guides_partial_edges_and_neutral_or_bypassed_matrix():
    partial = Straighten(True, 'perspective', straighten_edge_a=[20, 10, 20, 200])
    assert partial.straighten_edge_a == (20., 10., 20., 200.)
    assert straighten_matrix(partial.apply(RenderSettings()), (640, 480)) == IDENTITY
    disabled = replace(partial, straighten_enabled=False, straighten_angle=30)
    assert straighten_matrix(disabled.apply(RenderSettings()), (640, 480)) == IDENTITY
    assert straighten_matrix(Straighten(True).apply(RenderSettings()), (640, 480)) == IDENTITY
    assert inverse_matrix(IDENTITY) == IDENTITY


@pytest.mark.parametrize('horizontal,vertical', [(True,False), (False,True), (True,True)])
def test_flip_preserves_pixel_center_convention(horizontal, vertical):
    # Flips moved to Transform in schema 20; the pixel-centre convention is unchanged.
    from timelapse_maker.transform import geometry_matrix
    settings = RenderSettings(transform_enabled=True, transform_flip_horizontal=horizontal,
                              transform_flip_vertical=vertical)
    matrix = geometry_matrix(settings, (640, 480))
    assert point(matrix, .5, .5) == (639.5 if horizontal else .5, 479.5 if vertical else .5)
    assert point(inverse_matrix(matrix), *point(matrix, 101.5, 87.5)) == pytest.approx((101.5, 87.5))


@pytest.mark.parametrize('angle', [-45., -23., 0., 19., 45.])
def test_rotation_reference_center_and_autofill_coverage(angle):
    settings = Straighten(True, straighten_angle=angle, straighten_auto_fill=False).apply(RenderSettings())
    matrix = straighten_matrix(settings, (640, 480))
    assert point(matrix, 320, 240) == pytest.approx((320, 240))
    radians = math.radians(angle)
    assert point(matrix, 420, 240) == pytest.approx((320+100*math.cos(radians), 240+100*math.sin(radians)))
    filled = straighten_matrix(replace(settings, straighten_auto_fill=True), (640, 480))
    inverse = inverse_matrix(filled)
    for corner in ((0,0),(640,0),(640,480),(0,480)):
        x,y = point(inverse, *corner)
        assert -1e-8 <= x <= 640+1e-8 and -1e-8 <= y <= 480+1e-8


@pytest.mark.parametrize('swap,reverse_a,reverse_b', [(False,False,False),(True,False,True),(False,True,True)])
def test_opposite_edges_order_and_centroid_mean_edge_target(swap, reverse_a, reverse_b):
    a, b = (100,100,80,400), (500,120,520,420)
    if reverse_a: a = (*a[2:], *a[:2])
    if reverse_b: b = (*b[2:], *b[:2])
    if swap: a,b = b,a
    quad = ordered_quad(a,b)
    assert quad == ((100.,100.),(500.,120.),(520.,420.),(80.,400.))
    settings = Straighten(True, 'perspective', straighten_edge_a=a, straighten_edge_b=b,
                          straighten_auto_fill=False).apply(RenderSettings())
    matrix = straighten_matrix(settings, (640,480))
    width = (math.dist(quad[0],quad[1])+math.dist(quad[3],quad[2]))/2
    height = (math.dist(quad[0],quad[3])+math.dist(quad[1],quad[2]))/2
    for p,(sx,sy) in zip(quad,((-1,-1),(1,-1),(1,1),(-1,1))):
        expected = (300+sx*width/2,260+sy*height/2)
        assert point(matrix,*p) == pytest.approx(expected,abs=1e-8)
        assert point(inverse_matrix(matrix), *expected) == pytest.approx(p,abs=1e-8)
    # A smaller axis-aligned surface stays where it was; it is not stretched to the full canvas.
    neutral = replace(settings, straighten_edge_a=(100,100,100,300), straighten_edge_b=(400,100,400,300))
    assert straighten_matrix(neutral,(640,480)) == IDENTITY


def test_horizontal_edges_and_invalid_quads():
    assert ordered_quad((250,10,40,100),(390,10,600,100)) == ((250.,10.),(390.,10.),(600.,100.),(40.,100.))
    assert ordered_quad((100,100,500,100),(100,400,500,400)) == ((100.,100.),(500.,100.),(500.,400.),(100.,400.))
    for a,b in [((0,0,100,100),(100,0,0,100)), ((0,0,100,0),(0,0,100,0)),
                ((0,0,100,0),(10,0,90,0)), ((0,0,100,0),(50,1,50,50))]:
        with pytest.raises(ValueError): ordered_quad(a,b)


def test_bounds_and_projection_poles_reject_before_rendering():
    outside = Straighten(True,'perspective',straighten_edge_a=(0,0,0,500))
    with pytest.raises(ValueError, match='beyond'):
        validate_straighten(outside.apply(RenderSettings()),(640,480))
    for a,b in [((100,100,300,400),(540,100,340,400)), ((250,10,390,10),(40,100,600,100))]:
        model = Straighten(True,'perspective',straighten_edge_a=a,straighten_edge_b=b,straighten_auto_fill=False)
        with pytest.raises(ValueError, match='infinite projection'):
            straighten_matrix(model.apply(RenderSettings()),(640,480))
    with pytest.raises(ValueError, match='singular'):
        inverse_matrix((1.,0.,0.,0.,0.,0.,0.,0.,1.))


def session():
    ref = SequenceRef('/offline/photos','A','.png',0,3)
    crop = Crop(True, 0,0,640,480,(4,3))
    move = PanZoom(True,(0,0,640,480),(160,120,320,240))
    project = Project(selected_sequences=(ref,),active_sequence=ref,crops=((ref,crop),),
                      pan_zooms=((ref,move),),timings=((ref,Timing(trim_start=1,hold_seconds=.5)),))
    return ProjectSession(project),ref


def test_horizon_semantic_derivation_manual_clear_atomicity_history_editor():
    editor,ref = session(); before = editor.current
    apply_edit(editor, {'clip':1,'straighten':{'straighten_enabled':True,'straighten_horizon':[0,0,100,10]}})
    guided = editor.current
    settings = guided.settings_for(ref)
    assert settings.straighten_angle == pytest.approx(horizon_angle((0,0,100,10)))
    assert guided.crops == before.crops and guided.pan_zooms == before.pan_zooms and guided.timings == before.timings
    assert project_from_editor(before,settings,(ref,),(ref,),ref,'','',False) == guided
    apply_edit(editor,{'clip':1,'straighten':{'straighten_angle':12}})
    assert editor.current.settings_for(ref).straighten_horizon is None
    editor.undo(); assert editor.current == guided
    editor.redo(); assert editor.current.settings_for(ref).straighten_angle == 12
    initial,revision = editor.current,editor.revision
    with pytest.raises(ValueError,match='agree'):
        apply_edit(editor,{'output_folder':'/uncommitted','clip':1,
                           'straighten':{'straighten_angle':0,'straighten_horizon':[0,0,100,10]}})
    assert editor.current == initial and editor.revision == revision
    with pytest.raises(ConflictError):
        apply_edit(editor, {"clip": editor.clip_id(ref), "straighten": asdict(Straighten())}, expected_revision=0)
    apply_edit(editor,{'clip':1,'straighten':{'straighten_enabled':False,'straighten_auto_fill':False}})
    saved = Straighten.of(editor.current.settings_for(ref))
    assert saved.straighten_angle == 12 and not saved.straighten_auto_fill
    assert straighten_matrix(editor.current.settings_for(ref),(640,480)) == IDENTITY


def test_partial_guides_save_and_invalid_completed_quad_are_atomic(tmp_path):
    editor,ref = session()
    apply_edit(editor,{'clip':1,'straighten':{'straighten_enabled':True,'straighten_mode':'perspective',
                                            'straighten_edge_a':[0,0,640,480]}})
    original,revision = editor.current,editor.revision
    path=tmp_path/'partial.tlmaker';save_project(original,path)
    assert load_project(path)==original
    with pytest.raises(ValueError,match='convex'):
        apply_edit(editor,{'clip':1,'crop':{'crop_x':1},'straighten':{'straighten_edge_b':[640,0,0,480]}})
    assert editor.current==original and editor.revision==revision
    apply_edit(editor,{'clip':1,'straighten':{'straighten_edge_a':[100,100,100,400],
                                            'straighten_edge_b':[500,100,500,400]}})
    assert straighten_matrix(editor.current.settings_for(ref),(640,480)) == IDENTITY


@pytest.mark.parametrize('version',range(1,12))
def test_schema12_migration_roundtrip_and_identity(tmp_path,version):
    editor,ref=session();apply_edit(editor, {"clip": editor.clip_id(ref), "straighten": asdict(Straighten(True,straighten_angle=5))})
    path=tmp_path/'move.tlmaker';save_project(editor.current,path)
    data=json.loads(path.read_text());assert data['version']==PROJECT_VERSION
    assert load_project(path)==editor.current
    data['version']=version;data['settings'].update(asdict(Straighten(True,straighten_angle=12)))
    if version==8:
        for clip in data['clips']:clip.pop('source')
    path.write_text(json.dumps(data));old=load_project(path)
    assert old.straightens==() and Straighten.of(old.settings)==Straighten()
    if version>=8:assert old.clips[0].id==editor.current.clips[0].id
    if version>=10:assert old.settings_for(ref).crop_ratio==(4,3)
    if version>=11:assert old.pan_zooms==editor.current.pan_zooms


def test_relink_registry_import_and_source_preflight(tmp_path):
    old=tmp_path/'old';old.mkdir()
    for index in range(3):(old/f'A{index:03}.png').write_bytes(bytes([index])*10)
    sequence,=find_sequences(old);ref=SequenceRef.of(sequence)
    model=Straighten(True,straighten_angle=10)
    base=capture_sources(Project(str(old),selected_sequences=(ref,),straightens=((ref,model),)),[sequence])
    new=tmp_path/'new';old.rename(new)
    restored=apply_relink(base,review_relink(base,str(old),str(new)),{base.clips[0].id:str(new)})
    newref=replace(ref,directory=str(new))
    assert restored.straightens==((newref,model),) and restored.clips[0].id==base.clips[0].id
    editor=ProjectSession(restored);apply_edit(editor, {"clip": editor.clip_id(newref), "straighten": asdict(Straighten())});editor.select(())
    assert editor.current.known_refs()==(newref,)
    other = tmp_path / 'other'; other.mkdir()
    (other / 'B001.png').touch()
    imported, _ = import_folder(restored, other, replace_existing=True)
    assert imported.straightens==()
    out_of_bounds=replace(base,straightens=((ref,Straighten(True,'perspective',straighten_edge_a=(0,0,0,500))),))
    with pytest.raises(ValueError,match='beyond'):
        validate_project_sources(out_of_bounds,[sequence],lambda _:(640,480))
    with pytest.raises(ValueError,match='native'):
        ffmpeg_command(sequence,tmp_path,base.settings_for(ref))


def test_level_guide_outside_a_later_crop_does_not_fail_the_render():
    """Rotation uses only the angle: a horizon drawn before a tighter crop still renders, the same as one inside it."""
    from timelapse_maker.straighten import horizon_angle, straighten_matrix
    outside = (10., 100., 990., 120.)                      # across the full 1000 × 600 frame
    inside = (300., 200., 700., 200. + 20. * 400 / 980)   # same slope, within the crop
    base = dict(crop_enabled=True, crop_x=250, crop_y=150, crop_width=500, crop_height=300,
                straighten_enabled=True, straighten_mode='rotation', straighten_angle=horizon_angle(outside))
    moved = straighten_matrix(RenderSettings(**base, straighten_horizon=outside), (1000, 600))
    assert moved == pytest.approx(straighten_matrix(RenderSettings(**base, straighten_horizon=inside), (1000, 600)))
    # Perspective edges left over from before switching to rotation do not count either.
    stale = straighten_matrix(RenderSettings(**base, straighten_horizon=outside, straighten_edge_a=(0., 0., 0., 600.),
                                             straighten_edge_b=(1000., 0., 1000., 600.)), (1000, 600))
    assert stale == pytest.approx(moved)
    # Perspective really uses its edges, so ones outside the crop still need redrawing.
    with pytest.raises(ValueError, match='cropped source frame'):
        straighten_matrix(RenderSettings(**{**base, 'straighten_mode': 'perspective', 'straighten_angle': 0.},
                                         straighten_edge_a=(0., 0., 0., 600.), straighten_edge_b=(1000., 0., 1000., 600.)),
                          (1000, 600))
