"""Pure Lens model, portable calibration and source-header preflight regressions."""
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import json
import math

import pytest

from timelapse_maker.engine import RenderSettings, Sequence, ffmpeg_command, find_sequences, render_settings_from_dict
from timelapse_maker.lens import (LensProfile, compile_lens, detected_lens_profile, lens_choices, lens_unavailable_reason,
                                  validate_lens)
from timelapse_maker.operations import ConflictError, ProjectSession, apply_edit, import_folder, project_from_editor
from timelapse_maker.project import (PROJECT_VERSION, Crop, Lens, PanZoom, Project, SequenceRef, Straighten, Timing, Warp,
                                      load_project, save_project)
from timelapse_maker.relink import apply_relink, capture_sources, review_relink
from timelapse_maker.rendering import validate_project_sources
from test_metadata import png, chunk, tiff

META = dict(camera_make='Panasonic',camera_model='DMC-G7',lens='Lumix G 14mm f/2.5 Asph.',focal_length_mm=14)


def profile():
    chosen, = lens_choices(META,(640,480))
    return chosen


def photograph(focal=14):
    return png(chunk(b'eXIf',tiff([(271,2,META['camera_make']),(272,2,META['camera_model']),
        (42036,2,META['lens']),(37386,5,(focal,1))])))


def test_real_calibration_selection_has_no_fuzzy_or_missing_metadata_guess():
    p = profile()
    assert p.camera=='Panasonic DMC-G7' and p.model=='ptlens'
    assert p.coefficients==(.0115556,-.0589829,.000154452)
    assert p.crop_factor==2 and p.aspect_ratio==4/3 and '14 mm' in p.label
    assert lens_unavailable_reason(META,(640,480))==''
    for changes in ({'camera_model':'Unknown'},{'lens':'Lumix G 14mm'},
                    {'lens':None},{'focal_length_mm':None}):
        assert lens_choices(META|changes,(640,480))==()
        assert lens_unavailable_reason(META|changes,(640,480))
    # Lensfun: outside the calibrated range the nearest calibration applies unchanged.
    clamped,=lens_choices(META|{'focal_length_mm':14.0001},(640,480))
    assert clamped.coefficients==p.coefficients and clamped.calibrated_focals==(14.,)
    # Lensfun normalizes any raster aspect by its diagonal.
    assert lens_choices(META,(640,360))[0].geometry=='full_sensor'
    # Portrait raster retains the same calibrated image-circle normalization.
    assert lens_choices(META,(480,640))[0].size==(480,640)


@pytest.mark.parametrize('fields',[
    {'lens_manual_enabled':1},{'lens_manual_enabled':None},{'lens_manual_amount':True},
    {'lens_manual_amount':.251},{'lens_manual_amount':-.251},{'lens_manual_amount':float('inf')},
    {'lens_manual_amount':float('nan')},{'lens_manual_amount':10**400},
    {'lens_profile':[]},{'lens_profile':{}},{'lens_profile':'automatic'},
])
def test_strict_json_manual_and_profile_validation(fields):
    for factory in (lambda:Lens(**fields),lambda:render_settings_from_dict(fields)):
        with pytest.raises(ValueError):factory()


def test_snapshot_deep_immutability_and_folds_rejected_offline():
    data=asdict(profile());data['coefficients']=list(data['coefficients']);data['size']=list(data['size'])
    settings=RenderSettings(lens_profile=data)
    data['coefficients'][0]=.8;data['size'][0]=16
    assert settings.lens_profile==profile()
    with pytest.raises(ValueError,match='fold'):
        Lens(lens_profile=replace(profile(),model='poly3',coefficients=(-1.,)))
    with pytest.raises(ValueError):LensProfile(**(asdict(profile())|{'size':[True,480]}))


@pytest.mark.parametrize('amount',[-.25,-.1,0,.1,.25])
def test_manual_formula_neutral_and_bypass(amount):
    settings=RenderSettings(lens_manual_enabled=True,lens_manual_amount=amount)
    field=compile_lens(settings,(640,480))
    assert field.active==bool(amount)
    assert field.map_point(320,240)==(320,240)
    assert field.map_point(640,480)==pytest.approx((320+320*(1+amount),240+240*(1+amount)))
    assert compile_lens(replace(settings,lens_manual_enabled=False),(640,480)).map_point(640,480)==(640,480)


@pytest.mark.parametrize('model,coefficients', [('poly3',(.01,)),('poly5',(.01,-.001)),('ptlens',(.001,-.01,.002))])
def test_lensfun_formula_normalization_and_analytic_jacobian(model,coefficients):
    p=replace(profile(),model=model,coefficients=coefficients)
    settings=RenderSettings(lens_profile=p,lens_manual_enabled=True,lens_manual_amount=.08)
    field=compile_lens(settings,(640,480))
    assert len(field.stages)==2 and field.stages[1][2]==pytest.approx(2*math.sqrt((4/3)**2+1)/math.hypot(639,479))
    for x,y in ((320,240),(50,90),(500,320),(640,480)):
        result=field.evaluate(x,y);epsilon=1e-3
        dx=tuple((a-b)/(2*epsilon) for a,b in zip(field.map_point(x+epsilon,y),field.map_point(x-epsilon,y)))
        dy=tuple((a-b)/(2*epsilon) for a,b in zip(field.map_point(x,y+epsilon),field.map_point(x,y-epsilon)))
        assert result[2:]==pytest.approx((dx[0],dy[0],dx[1],dy[1]),abs=1e-8)
        assert result[2]*result[5]-result[3]*result[4] > .05**4
    # Direct independent radial-stage formula, manual first.
    x,y=17.,100.;cx,cy=320.,240.
    r=math.hypot(x-cx,y-cy)/400;factor=1+.08*r*r;x,y=cx+(x-cx)*factor,cy+(y-cy)*factor
    r=2*math.sqrt((4/3)**2+1)/math.hypot(639,479)*math.hypot(x-cx,y-cy)
    if model=='poly3':factor=1-coefficients[0]+coefficients[0]*r*r
    elif model=='poly5':factor=1+coefficients[0]*r*r+coefficients[1]*r**4
    else:
        a,b,c=coefficients;factor=1-a-b-c+c*r+b*r*r+a*r**3
    assert field.map_point(17,100)==pytest.approx((cx+(x-cx)*factor,cy+(y-cy)*factor))


def test_source_compatibility_and_offcanvas_straighten_domain():
    settings=RenderSettings(lens_profile=profile())
    validate_lens(settings,(640,480),META)
    for info in ({},META|{'focal_length_mm':15},META|{'lens':'different'}):
        with pytest.raises(ValueError):validate_lens(settings,(640,480),info)
    with pytest.raises(ValueError,match='raster'):validate_lens(settings,(1280,960),META)
    # A converging perspective asks for farther radial samples; reject the
    # combined domain if a negative manual correction folds there.
    unsafe=RenderSettings(lens_manual_enabled=True,lens_manual_amount=-.25,
                           straighten_enabled=True,straighten_mode='perspective',
                           straighten_edge_a=(200,0,440,0),straighten_edge_b=(0,480,640,480),straighten_auto_fill=False)
    with pytest.raises(ValueError,match='fold'):compile_lens(unsafe,(640,480))
    field=compile_lens(replace(unsafe,lens_manual_amount=.05),(640,480))
    assert field.map_point(-50,100)[0]<-50
    for x in (True,float('inf'),10**400):
        with pytest.raises(ValueError):field.map_point(x,1)


def session():
    ref=SequenceRef('/offline/photos','A','.png',0,3)
    project=Project(selected_sequences=(ref,),active_sequence=ref,crops=((ref,Crop(True,0,0,640,480)),),
        pan_zooms=((ref,PanZoom(True,(0,0,640,480),(160,120,320,240))),),
        straightens=((ref,Straighten(True,straighten_angle=3)),),
        warps=((ref,Warp(True,warp_points=((.5,.5,.01,0),))),),timings=((ref,Timing(hold_seconds=.5)),))
    return ProjectSession(project),ref


def test_offline_edit_history_editor_persistence_and_atomic_failure():
    editor,ref=session();initial=editor.current
    lens=Lens(profile(),True,.1)
    apply_edit(editor,{'clip':1,'lens':asdict(lens)})
    edited=editor.current
    assert Lens.of(edited.settings_for(ref))==lens
    assert project_from_editor(initial,edited.settings_for(ref),(ref,),(ref,),ref,'','',False)==edited
    for name in ('crops','pan_zooms','straightens','warps','timings','clips'):
        assert getattr(edited,name)==getattr(initial,name)
    apply_edit(editor,{'clip':1,'lens':{'lens_manual_enabled':False}})
    assert editor.current.settings_for(ref).lens_manual_amount==.1
    apply_edit(editor,{'clip':1,'lens':{'lens_profile':None}})
    assert editor.current.settings_for(ref).lens_profile is None
    editor.undo();editor.undo();assert editor.current==edited
    current,revision=editor.current,editor.revision
    with pytest.raises(ValueError):apply_edit(editor,{'output_folder':'/uncommitted','clip':1,'lens':{'lens_manual_amount':1}})
    assert editor.current==current and editor.revision==revision
    with pytest.raises(ConflictError):apply_edit(editor, {"clip": editor.clip_id(ref), "lens": asdict(Lens())}, expected_revision=0)


@pytest.mark.parametrize('version',range(1,14))
def test_schema14_migration_roundtrip(tmp_path,version):
    editor,ref=session();apply_edit(editor, {"clip": editor.clip_id(ref), "lens": asdict(Lens(profile(),True,.1))})
    path=tmp_path/'lens.tlmaker';save_project(editor.current,path)
    data=json.loads(path.read_text());assert data['version']==PROJECT_VERSION
    assert load_project(path)==editor.current
    data['version']=version;data['settings'].update(asdict(Lens(profile(),True,.1)))
    if version==8:
        for clip in data['clips']:clip.pop('source')
    path.write_text(json.dumps(data));old=load_project(path)
    assert old.lenses==() and Lens.of(old.settings)==Lens()
    if version>=8:assert old.clips[0].id==editor.current.clips[0].id
    if version>=13:assert old.warps==editor.current.warps


def test_relink_and_header_preflight_check_every_consumed_frame(tmp_path):
    old=tmp_path/'old';old.mkdir()
    for index in range(3):(old/f'A{index:03}.png').write_bytes(photograph())
    sequence,=find_sequences(old);ref=SequenceRef.of(sequence);lens=Lens(profile())
    project=capture_sources(Project(str(old),selected_sequences=(ref,),lenses=((ref,lens),)),[sequence])
    validate_project_sources(project,[sequence],check_files=True)
    (old/'A002.png').write_bytes(photograph(15))
    with pytest.raises(ValueError,match='incompatible'):validate_project_sources(project,[sequence],check_files=True)
    trimmed=replace(project,timings=((ref,Timing(trim_end=1)),))
    validate_project_sources(trimmed,[sequence],check_files=True)
    with pytest.raises(CancelledError):validate_project_sources(project,[sequence],check_files=True,cancelled=lambda:True)
    (old/'A002.png').write_bytes(photograph());new=tmp_path/'new';old.rename(new)
    restored=apply_relink(project,review_relink(project,str(old),str(new)),{project.clips[0].id:str(new)})
    newref=replace(ref,directory=str(new))
    assert restored.lenses==((newref,lens),) and restored.clips[0].id==project.clips[0].id
    editor=ProjectSession(restored);apply_edit(editor, {"clip": editor.clip_id(newref), "lens": asdict(Lens())});editor.select(())
    assert editor.current.known_refs()==(newref,)
    other = tmp_path / 'other'; other.mkdir()
    (other / 'B001.png').touch()
    imported, _ = import_folder(restored, other, replace_existing=True)
    assert imported.lenses == ()
    with pytest.raises(ValueError,match='native'):ffmpeg_command(sequence,tmp_path,project.settings_for(ref))


# Schema 16: Lensfun interpolation, vignetting, TCA, strengths and auto scale.
ZOOM=META|{'lens':'Lumix G Vario 14-45mm f/3.5-5.6 Asph. Mega OIS','focal_length_mm':20,'aperture':'5'}


def test_interpolated_snapshot_resolves_all_corrections_and_roundtrips_json():
    p,=lens_choices(ZOOM,(640,480))
    assert p.calibrated_focals==(16.,18.,21.,24.) and p.aperture==5 and p.distance==1000
    assert len(p.vignetting)==3 and p.tca[0]=='poly3' and len(p.tca[1])==6
    data=json.loads(json.dumps(asdict(p)))
    assert RenderSettings(lens_profile=data).lens_profile==p
    assert detected_lens_profile(ZOOM,(640,480))==p
    # Unknown aperture: Lensfun cannot place vignetting, distortion/TCA still apply.
    q,=lens_choices(ZOOM|{'aperture':None},(640,480))
    assert q.vignetting is None and q.aperture is None and q.coefficients==p.coefficients
    assert detected_lens_profile(ZOOM|{'lens':None},(640,480)) is None


def test_detection_declines_ambiguous_equal_scores(monkeypatch):
    import timelapse_maker.lens as lens_module
    p,=lens_choices(ZOOM,(640,480))
    monkeypatch.setattr(lens_module,'_scored_choices',lambda m,s:((15,p),(15,replace(p,coefficients=(0.,0.,0.)))))
    assert detected_lens_profile(ZOOM,(640,480)) is None
    monkeypatch.setattr(lens_module,'_scored_choices',lambda m,s:((15,p),(10,replace(p,coefficients=(0.,0.,0.)))))
    assert detected_lens_profile(ZOOM,(640,480))==p


def test_legacy_snapshot_without_new_fields_renders_identically():
    legacy={k:v for k,v in asdict(profile()).items() if k in ('camera','lens','focal','crop_factor','aspect_ratio','size',
                                                                'model','coefficients','source','selection','geometry')}
    restored=RenderSettings(lens_profile=legacy).lens_profile
    assert restored.camera_crop is None and restored.vignetting is None and restored.tca is None
    field=compile_lens(RenderSettings(lens_profile=restored),(640,480))
    a,b,c=restored.coefficients
    assert field.stages==((320,240,2*math.sqrt((4/3)**2+1)/math.hypot(639,479),1-a-b-c,c,b,a,0.),)
    assert field.vignetting is None and field.tca is None


@pytest.mark.parametrize('fields',[
    {'lens_distortion_strength':-.1},{'lens_vignetting_strength':2.1},{'lens_tca_strength':float('nan')},
    {'lens_tca_strength':True},{'lens_vignetting_enabled':1},{'lens_tca_enabled':None},{'lens_auto_scale':'yes'},
])
def test_new_switches_and_strengths_validated(fields):
    for factory in (lambda:Lens(**fields),lambda:render_settings_from_dict(fields)):
        with pytest.raises(ValueError):factory()


@pytest.mark.parametrize('changes',[{'vignetting':(1.,2.)},{'vignetting':(float('inf'),0,0)},{'tca':('poly5',(1,1))},
    {'tca':('poly3',(1,1,0,0))},{'tca':('linear',(0.,1.))},{'camera_crop':0},{'aperture':-1},{'distance':float('nan')},
    {'calibrated_focals':(1,2,3,4,5)},{'model':'none','coefficients':(1.,)}])
def test_snapshot_new_fields_validated(changes):
    with pytest.raises(ValueError):replace(profile(),**changes)


def test_strengths_switches_fold_into_native_tuples():
    p,=lens_choices(ZOOM,(640,480))
    full=compile_lens(RenderSettings(lens_profile=p),(640,480))
    norm=full.stages[0][2]
    assert full.vignetting==(320,240,norm/math.sqrt((4/3)**2+1),*p.vignetting,1.)
    vr,vb,cr,cb,br,bb=p.tca[1]
    assert full.tca==pytest.approx((320,240,norm,vr,cr,br,vb,cb,bb))
    half=compile_lens(RenderSettings(lens_profile=p,lens_distortion_strength=.5,lens_tca_strength=.5,lens_vignetting_strength=.5),(640,480))
    assert half.stages[0][3:]==pytest.approx(tuple(.5*(c-i)+i for c,i in zip(full.stages[0][3:],(1,0,0,0,0))))
    assert half.tca[3:]==pytest.approx((1+.5*(vr-1),.5*cr,.5*br,1+.5*(vb-1),.5*cb,.5*bb)) and half.vignetting[-1]==.5
    off=compile_lens(RenderSettings(lens_profile=p,lens_distortion_strength=0.,lens_vignetting_enabled=False,lens_tca_strength=0.),(640,480))
    assert off.stages==() and off.vignetting is None and off.tca is None
    # Crop ratio: a calibration from a larger sensor covers a smaller normalized radius.
    smaller=compile_lens(RenderSettings(lens_profile=replace(p,camera_crop=2.7)),(640,480))
    assert smaller.stages[0][2]==pytest.approx(norm*2/2.7)


@pytest.mark.parametrize('manual',[0.,.15,-.1])
def test_auto_scale_keeps_every_border_pixel_inside_and_is_tight(manual):
    p,=lens_choices(ZOOM,(640,480))
    settings=RenderSettings(lens_profile=p,lens_auto_scale=True,lens_manual_enabled=bool(manual),lens_manual_amount=manual)
    field=compile_lens(settings,(640,480))
    assert len(field.stages)==(2 if manual else 1)
    border=[(x+.5,y+.5) for x in range(0,640,4) for y in (0,479)]+[(x+.5,y+.5) for y in range(0,480,4) for x in (0,639)]
    points=[field.map_point(x,y) for x,y in border]
    assert all(.5-1e-9<=u<=639.5+1e-9 and .5-1e-9<=v<=479.5+1e-9 for u,v in points)
    # Within Lensfun's 1/1000 margins (+TCA margin) of touching the source edge.
    slack=min(min(u-.5,639.5-u,v-.5,479.5-v) for u,v in points)
    assert slack<.003*320
    assert compile_lens(replace(settings,lens_auto_scale=False),(640,480)).stages!=field.stages


def test_native_emits_vignetting_and_tca_with_identity_stage(tmp_path):
    from timelapse_maker.native import straighten_arguments
    from test_frame_preview import png as plain_png
    path=tmp_path/'A000.png';path.write_bytes(plain_png(8,6))
    p=replace(lens_choices(ZOOM,(640,480))[0],size=(8,6),selection='manual')
    args=straighten_arguments(RenderSettings(lens_profile=p,lens_distortion_strength=0.),path)
    stages=args[args.index('--lens-stages')+1].split(',')
    assert [float(v) for v in stages]==[4.,3.,.2,1.,0.,0.,0.,0.]
    field=compile_lens(RenderSettings(lens_profile=p),(8,6))
    assert args[args.index('--lens-vignetting')+1]==','.join(repr(float(v)) for v in field.vignetting)
    assert len(args[args.index('--lens-tca')+1].split(','))==9
    args=straighten_arguments(RenderSettings(lens_profile=p,lens_vignetting_enabled=False,lens_tca_enabled=False),path)
    assert '--lens-vignetting' not in args and '--lens-tca' not in args and '--lens-stages' in args


def test_vignetting_aperture_and_unstable_color_corrections_are_rejected_before_rendering():
    """Review fixes: vignetting must match the frame's f-number; values the worker would reject fail in Python first."""
    from timelapse_maker.lens import LensProfile, compile_lens
    from timelapse_maker.engine import RenderSettings
    source = "lensfun:synthetic.xml:" + "0" * 64
    profile = LensProfile("Synthetic Camera", "Synthetic Lens", 35., 1.5, 1.5, (96, 64), "poly3", (.01,), source,
                          aperture=5., vignetting=(-.1, 0., 0.))
    metadata = {"camera_make": "Synthetic", "camera_model": "Camera", "lens": "Synthetic Lens", "focal_length_mm": 35.}
    settings = RenderSettings(lens_profile=profile)
    assert compile_lens(settings, (96, 64), {**metadata, "aperture": "5"}).vignetting is not None
    with pytest.raises(ValueError, match="f/5 but this photo was taken at f/8"):
        compile_lens(settings, (96, 64), {**metadata, "aperture": "8"})
    compile_lens(RenderSettings(lens_profile=profile, lens_vignetting_enabled=False), (96, 64), {**metadata, "aperture": "8"})
    with pytest.raises(ValueError, match="Vignetting correction is unstable"):
        RenderSettings(lens_profile=replace(profile, vignetting=(-9., 0., 0.)))
    unstable = replace(profile, tca=("poly3", (1., 1., -1.5, 0., 0., 0.)))
    with pytest.raises(ValueError, match="Colour-fringing correction is unstable"):
        RenderSettings(lens_profile=unstable)
    RenderSettings(lens_profile=unstable, lens_tca_enabled=False)
