"""Pure pinned Warp field, analytic Jacobian/inverse and project operations."""
from dataclasses import asdict, replace
import json
import math
from pathlib import Path

import pytest

from timelapse_maker.engine import RenderSettings, Sequence, ffmpeg_command, find_sequences, render_settings_from_dict
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit, import_folder, project_from_editor
from timelapse_maker.project import Crop, PanZoom, Project, SequenceRef, Straighten, Timing, Transform, Warp, load_project, save_project
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from timelapse_maker.rendering import validate_project_sources
from timelapse_maker.warp import (INVERSE_TOLERANCE, KERNEL_GRADIENT_MAX, MAX_CONTRACTION,
                                 compile_warp, validate_warp)
from timelapse_maker.project import PROJECT_VERSION

MESH = Warp(True, warp_points=((.3,.4,.01,.02),(.7,.6,-.01,.005)))


@pytest.mark.parametrize('fields', [
    {'warp_enabled':1}, {'warp_columns':True}, {'warp_columns':2.}, {'warp_columns':1}, {'warp_columns':17},
    {'warp_rows':0}, {'warp_rows':'4'}, {'warp_rows':1e300},
    {'warp_influence':True}, {'warp_influence':float('nan')}, {'warp_influence':float('inf')},
    {'warp_influence':-.1}, {'warp_influence':1.1}, {'warp_influence':10**400},
    {'warp_diffusion':None}, {'warp_diffusion':float('-inf')}, {'warp_diffusion':2},
    {'warp_points':{}}, {'warp_points':None}, {'warp_points':[[.5,.5,.01]]},
    {'warp_points':[[True,.5,.01,0]]}, {'warp_points':[[.5,.5,float('nan'),0]]},
    {'warp_points':[[.5,.5,10**400,0]]}, {'warp_points':[[0,.5,.01,0]]},
    {'warp_points':[[1,.5,.01,0]]}, {'warp_points':[[.5,0,.01,0]]},
    {'warp_points':[[.5,1,.01,0]]}, {'warp_points':[[.5,.5,.51,0]]},
    {'warp_points':[[.5,.5,0,-.51]]}, {'warp_points':[[.5,.5,.01,0],[.5,.5,0,.01]]},
    {'warp_points':[[.5,.5,0,0]]*257},
])
def test_strict_json_and_model_validation(fields):
    for factory in (lambda:Warp(**fields),lambda:render_settings_from_dict(fields)):
        with pytest.raises(ValueError, match='Warp'):
            factory()


def test_normalization_zero_offsets_cells_and_neutral_paths():
    model=Warp(True,2,16,warp_points=[[.5,.5,0,0],[.25,.5,.01,-.02]])
    assert model.warp_points==((.25,.5,.01,-.02),)
    assert Warp().warp_columns==Warp().warp_rows==4
    assert Warp().warp_influence==.3 and Warp().warp_diffusion==.65
    for neutral in (Warp(),Warp(True),replace(model,warp_enabled=False),replace(model,warp_influence=0)):
        field=compile_warp(neutral,(640,480))
        assert field.contraction==0
        assert field.map_point(25.5,88.5)==field.inverse(25.5,88.5)==(25.5,88.5)
        assert field.jacobian(25.5,88.5)==(1.,0.,0.,1.)


def test_maximum_anchor_count_and_grid_changes_preserve_hidden_edits():
    points=tuple((x/17,y/17,1e-6,0) for y in range(1,17) for x in range(1,17))
    assert len(Warp(warp_points=points).warp_points)==256
    field=compile_warp(MESH,(640,480))
    other=compile_warp(replace(MESH,warp_columns=2,warp_rows=16),(640,480))
    assert other.points==field.points and other.anchors==field.anchors
    assert other.map_point(192,192)==field.map_point(192,192)


def test_kernel_peak_radius_and_asymmetric_boundary_falloff():
    model=Warp(True,warp_influence=.5,warp_diffusion=0,warp_points=((.5,.5,.03,0),))
    field=compile_warp(model,(1000,1000))
    assert field.displacement(500,500)==(15.,0.)
    assert field.displacement(650,500)==(0.,0.)
    assert field.displacement(575,500)==pytest.approx((15*.75**3,0))
    assert field.contraction==pytest.approx(15*KERNEL_GRADIENT_MAX/150)
    assert field.jacobian(500+150/math.sqrt(5),500)[0]==pytest.approx(1-field.contraction)
    boundary=compile_warp(Warp(True,warp_points=((.1,.2,.01,0),)),(1000,1000))
    assert boundary.displacement(50,200)==pytest.approx((3*.75**3,0))
    assert boundary.displacement(100+50,200)[0] > boundary.displacement(100-50,200)[0]


def test_edges_always_pinned_and_field_identity_outside_canvas():
    field=compile_warp(MESH,(640,480))
    for x,y in [(0,0),(640,480),(0,157),(640,319),(27,0),(610,480),(-10,200),(650,200),(200,500)]:
        assert field.map_point(x,y)==field.inverse(x,y)==(x,y)
        assert field.evaluate(x,y)==(0.,0.,1.,0.,0.,1.)


@pytest.mark.parametrize('point',[(320,240),(271,198),(499,311),(120,200),(192,192)])
def test_analytic_jacobian_matches_independent_finite_difference(point):
    field=compile_warp(MESH,(640,480));x,y=point;step=1e-4
    xp,xm=field.map_point(x+step,y),field.map_point(x-step,y)
    yp,ym=field.map_point(x,y+step),field.map_point(x,y-step)
    expected=((xp[0]-xm[0])/(2*step),(yp[0]-ym[0])/(2*step),
              (xp[1]-xm[1])/(2*step),(yp[1]-ym[1])/(2*step))
    assert field.jacobian(x,y)==pytest.approx(expected,abs=1e-7)
    assert field.evaluate(x,y)[:2]==pytest.approx(field.displacement(x,y))


def test_contraction_guarantees_positive_jacobian_and_precise_inverse_between_nodes():
    field=compile_warp(MESH,(640,480))
    for row in range(25):
        for column in range(33):
            x,y=column*20,row*20
            mapped=field.map_point(x,y)
            assert 0<=mapped[0]<=640 and 0<=mapped[1]<=480
            assert field.inverse(*mapped)==pytest.approx((x,y),abs=2*INVERSE_TOLERANCE)
            a,b,c,d=field.jacobian(x,y)
            assert a*d-b*c >= (1-field.contraction)**2-1e-12
            a-=1;d-=1
            squared=a*a+b*b+c*c+d*d
            norm=math.sqrt((squared+math.sqrt(max(0,squared*squared-4*(a*d-b*c)**2)))/2)
            assert norm<=field.contraction+1e-12


def test_near_limit_large_canvas_inverse_is_bounded_and_zero_strength_is_neutral():
    dx=.49*.5/(KERNEL_GRADIENT_MAX*.3)
    model=Warp(True,warp_points=((.5,.5,dx,0),))
    field=compile_warp(model,(32768,32768))
    assert field.contraction==pytest.approx(.49)
    p=(16384+16384/math.sqrt(5),16384)
    assert field.inverse(*field.map_point(*p))==pytest.approx(p,abs=2*INVERSE_TOLERANCE)
    unsafe=Warp(True,warp_influence=1,warp_points=((.5,.5,.5,0),))
    validate_warp(unsafe)  # Offline structure does not guess the source aspect.
    with pytest.raises(ValueError,match='no-fold'):
        compile_warp(unsafe,(640,480))
    assert compile_warp(replace(unsafe,warp_influence=0),(640,480)).contraction==0
    assert MAX_CONTRACTION==.5


def test_aspect_dependent_safety_and_nonfinite_evaluation():
    model=Warp(True,warp_points=((.5,.5,.01,0),))
    validate_warp(model,(100,100))
    with pytest.raises(ValueError,match='no-fold'):
        validate_warp(model,(32768,2))
    field=compile_warp(model,(100,100))
    for value in (float('nan'),float('inf'),10**400,True):
        with pytest.raises(ValueError):field.inverse(value,20)
    with pytest.raises(ValueError):compile_warp(model,(True,100))


def session():
    ref=SequenceRef('/offline/photos','A','.png',0,3)
    project=Project(selected_sequences=(ref,),active_sequence=ref,crops=((ref,Crop(True,0,0,640,480,(4,3))),),
                    pan_zooms=((ref,PanZoom(True,(0,0,640,480),(160,120,320,240))),),
                    straightens=((ref,Straighten(True,straighten_angle=5)),),
                    timings=((ref,Timing(trim_start=1,hold_seconds=.5)),))
    return ProjectSession(project),ref


def test_offline_shared_edits_grid_bypass_reset_history_and_editor_parity():
    editor,ref=session();initial=editor.current
    apply_edit(editor,{'clip':1,'warp':asdict(MESH)})
    edited=editor.current
    assert Warp.of(edited.settings_for(ref))==MESH
    assert project_from_editor(initial,edited.settings_for(ref),(ref,),(ref,),ref,'','',False)==edited
    assert edited.crops==initial.crops and edited.pan_zooms==initial.pan_zooms
    assert edited.straightens==initial.straightens and edited.timings==initial.timings
    apply_edit(editor,{'clip':1,'warp':{'warp_columns':2,'warp_rows':16}})
    assert editor.current.settings_for(ref).warp_points==MESH.warp_points
    apply_edit(editor,{'clip':1,'warp':{'warp_enabled':False}})
    assert editor.current.settings_for(ref).warp_points==MESH.warp_points
    apply_edit(editor,{'clip':1,'warp':{'warp_points':[]}})
    assert editor.current.settings_for(ref).warp_points==()
    for _ in range(3):editor.undo()
    assert editor.current==edited
    editor.redo();assert editor.current.settings_for(ref).warp_rows==16
    current,revision=editor.current,editor.revision
    with pytest.raises(ValueError):
        apply_edit(editor,{'output_folder':'/uncommitted','clip':1,'warp':{'warp_points':[[.5,.5,10**400,0]]}})
    assert editor.current==current and editor.revision==revision
    with pytest.raises(ConflictError):apply_edit(editor, {"clip": editor.clip_id(ref), "warp": asdict(Warp())}, expected_revision=0)


@pytest.mark.parametrize('version',range(1,13))
def test_schema13_migration_and_roundtrip(tmp_path,version):
    editor,ref=session();apply_edit(editor, {"clip": editor.clip_id(ref), "warp": asdict(MESH)})
    path=tmp_path/'mesh.tlmaker';save_project(editor.current,path)
    data=json.loads(path.read_text());assert data['version']==PROJECT_VERSION
    assert load_project(path)==editor.current
    data['version']=version;data['settings'].update(asdict(MESH))
    if version==8:
        for clip in data['clips']:clip.pop('source')
    path.write_text(json.dumps(data));old=load_project(path)
    assert old.warps==() and Warp.of(old.settings)==Warp()
    if version>=8:assert old.clips[0].id==editor.current.clips[0].id
    if version>=10:assert old.settings_for(ref).crop_ratio==(4,3)
    if version>=11:assert old.pan_zooms==editor.current.pan_zooms
    if version>=12:  # Level's manual angle moves to Transform when loading version 19 and older
        assert old.straightens==((ref,Straighten()),)
        assert old.transforms==((ref,Transform(True,transform_rotation=5,transform_fill=True)),)


def test_relink_registry_import_and_source_preflight(tmp_path):
    old=tmp_path/'old';old.mkdir()
    for index in range(3):(old/f'A{index:03}.png').write_bytes(bytes([index])*10)
    sequence,=find_sequences(old);ref=SequenceRef.of(sequence)
    project=capture_sources(Project(str(old),selected_sequences=(ref,),warps=((ref,MESH),)),[sequence])
    new=tmp_path/'new';old.rename(new)
    restored=apply_relink(project,review_relink(project,str(old),str(new)),{project.clips[0].id:str(new)})
    newref=replace(ref,directory=str(new))
    assert restored.warps==((newref,MESH),) and restored.clips[0].id==project.clips[0].id
    editor=ProjectSession(restored);apply_edit(editor, {"clip": editor.clip_id(newref), "warp": asdict(Warp())});editor.select(())
    assert editor.current.known_refs()==(newref,)
    other = tmp_path / 'other'; other.mkdir()
    (other / 'B001.png').touch()
    imported, _ = import_folder(restored, other, replace_existing=True)
    assert imported.warps==()
    invalid=replace(project,warps=((ref,Warp(True,warp_influence=1,warp_points=((.5,.5,.5,0),))),))
    with pytest.raises(ValueError,match='no-fold'):
        validate_project_sources(invalid,[sequence],lambda _:(640,480))
    with pytest.raises(ValueError,match='native'):
        ffmpeg_command(sequence,tmp_path,project.settings_for(ref))


@pytest.mark.parametrize('fields', [{'straighten_angle':10**400}, {'straighten_edge_a':[0,0,10**400,1]},
                                    {'straighten_horizon':[0,0,1,10**400]}])
def test_huge_straighten_json_integers_are_structured_validation_errors(fields):
    for factory in (lambda:Straighten(**fields),lambda:render_settings_from_dict(fields)):
        with pytest.raises(ValueError,match='Straighten'):
            factory()
