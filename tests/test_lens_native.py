"""Bounded RGB16 Lens acceptance; native/media work belongs to the primary queue.

Synthetic Lensfun coefficients verify model compatibility, not camera calibration
quality. PTM_LENSFUN_LIBRARY optionally selects a read-only Lensfun 0.3.4 reference.
"""
import ctypes
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

from timelapse_maker import hardware
from timelapse_maker.combined import combined_path, render_combined
from timelapse_maker.engine import RenderSettings, Sequence, TimingMap
from timelapse_maker.lens import LensProfile, compile_lens
from timelapse_maker.native import native_command, straighten_arguments
from timelapse_maker.pan_zoom import pan_zoom_rect
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Lens, Project, SequenceRef
from timelapse_maker.runner import FFmpegRunner
from test_frame_preview import Runner, png
from test_native import native_binary, pixels, rgb16_sequence
from test_straighten_native import golden_matrix
from test_warp_native import reference_inverse

guarded = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')
MODELS = [('poly3', (.012,)), ('poly5', (.012, -.001)), ('ptlens', (.002, -.003, .01))]


def settings(**changes):
    return replace(RenderSettings(codec_id='ffv1_mkv', lens_manual_enabled=True, lens_manual_amount=.08), **changes)


def profile(model, coefficients, size=(96,64)):
    return LensProfile('Synthetic Camera', 'Synthetic Lens', 35., 1.5, 1.5, size,
                       model, coefficients, 'lensfun:synthetic.xml:'+'0'*64)


def test_lens_planning_neutral_cpu_and_source_bypass(tmp_path, monkeypatch):
    worker=tmp_path/'worker'; worker.touch(); worker.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER',str(worker)); monkeypatch.setenv('TIMELAPSE_BACKEND','auto')
    monkeypatch.setattr(hardware,'gpu_allowed',lambda preference='auto':True)  # host-independent probe
    path=tmp_path/'A000.png'; path.write_bytes(png())
    sequence=Sequence(tmp_path,'A','.png',0,3,(path,))
    assert straighten_arguments(settings(lens_manual_amount=0),path)==[]
    assert straighten_arguments(settings(lens_manual_enabled=False),path)==[]
    command=native_command(sequence,settings(),tmp_path/'output.mkv',[])
    assert command[command.index('--geometry-border')+1]=='black'
    assert command[command.index('--backend')+1]=='auto'  # geometry may use the CUDA spatial module
    assert len(command[command.index('--lens-stages')+1].split(','))==8
    for view in ('source','output'):
        runner=Runner()
        frame_preview(Project(settings=settings()),sequence,tmp_path/view,runner,view=view)
        assert ('--lens-stages' in runner.commands[0])==(view=='output')
    monkeypatch.setenv('TIMELAPSE_BACKEND','cuda')
    cuda=native_command(sequence,settings(),tmp_path/'output.mkv',[])
    assert cuda[cuda.index('--backend')+1]=='cuda'
    monkeypatch.setenv('TIMELAPSE_BACKEND','hip')
    with pytest.raises(ValueError,match='CPU or CUDA'):
        native_command(sequence,settings(),tmp_path/'output.mkv',[])
    monkeypatch.setenv('TIMELAPSE_RENDERER','ffmpeg')
    with pytest.raises(ValueError,match='native renderer'):
        native_command(sequence,settings(),tmp_path/'output.mkv',['ffmpeg'])


def export(sequence, edited, path):
    logs=[]
    assert FFmpegRunner().run(native_command(sequence,edited,path,[]),on_log=logs.append)==0,logs
    return path


def reference_radial(point, edited, width, height):
    """Independent documented radial polynomials, without compiled stage tuples."""
    np=pytest.importorskip('numpy')
    center=np.array([width/2,height/2]); point=np.asarray(point,dtype=float)
    if edited.lens_manual_enabled:
        delta=point-center
        point=center+delta*(1+edited.lens_manual_amount*4*np.dot(delta,delta)/(width*width+height*height))
    p=edited.lens_profile
    if p:
        delta=point-center
        r=2*math.sqrt(p.aspect_ratio**2+1)*np.linalg.norm(delta)/math.hypot(width-1,height-1)
        if p.model=='poly3':
            k,=p.coefficients; factor=1-k+k*r*r
        elif p.model=='poly5':
            a,b=p.coefficients; factor=1+a*r*r+b*r**4
        else:
            a,b,c=p.coefficients; factor=1-a-b-c+c*r+b*r*r+a*r**3
        point=center+delta*factor
    return point


def reference_sample(source, edited, forward, box, size):
    """Finite-difference Jacobian and NumPy Lanczos; black extension retains normalization."""
    np=pytest.importorskip('numpy')
    inverse=np.linalg.inv(forward); width,height=size
    sh,sw=source.shape[:2]; step=np.array([sw/width,sh/height])
    output=np.zeros((height,width,3),dtype='uint16')
    def mapped(point):
        # Chain order Lens -> Crop -> Straighten -> Pan & Zoom -> Warp: un-warp in the output frame first,
        # then place the frame in the Pan & Zoom box, then undo Straighten and Lens.
        if edited.warp_enabled: point=reference_inverse(point,edited,sw,sh)
        pan=np.array(box[:2])+point*np.array(box[2:])/np.array([sw,sh])
        homogeneous=inverse@np.append(pan,1.)
        return reference_radial(homogeneous[:2]/homogeneous[2],edited,sw,sh)-.5
    for y in range(height):
        for x in range(width):
            point=(np.array([x,y])+.5)*step
            u,v=mapped(point); epsilon=1e-4
            derivative=np.column_stack(((mapped(point+[epsilon,0])-mapped(point-[epsilon,0]))/(2*epsilon),
                                         (mapped(point+[0,epsilon])-mapped(point-[0,epsilon]))/(2*epsilon)))
            scale=np.maximum(1,np.linalg.norm(derivative*step,axis=1))
            xs=np.arange(math.ceil(u-3*scale[0]),math.floor(u+3*scale[0])+1)
            ys=np.arange(math.ceil(v-3*scale[1]),math.floor(v+3*scale[1])+1)
            xx,yy=(u-xs)/scale[0],(v-ys)/scale[1]
            wx=np.sinc(xx)*np.sinc(xx/3)*(np.abs(xx)<3); wx/=wx.sum()
            wy=np.sinc(yy)*np.sinc(yy/3)*(np.abs(yy)<3); wy/=wy.sum()
            vx,vy=(xs>=0)&(xs<sw),(ys>=0)&(ys<sh)
            value=np.einsum('yxc,y,x->c',source[np.ix_(ys[vy],xs[vx])].astype(float),wy[vy],wx[vx])
            output[y,x]=np.floor(np.clip(value,0,65535)+.5).astype('uint16')
    return output


@guarded
@pytest.mark.parametrize('neutral',[{'lens_manual_enabled':False},{'lens_manual_amount':0.}])
def test_neutral_lens_preserves_every_source_bit(rgb16_sequence,tmp_path,neutral):
    np=pytest.importorskip('numpy'); sequence,original=rgb16_sequence
    actual=pixels(export(sequence,settings(**neutral),tmp_path/'neutral.mkv'),96,64)
    assert np.array_equal(actual,original) and np.any(actual%257)
    capabilities=json.loads(subprocess.check_output([os.environ['TIMELAPSE_RENDERER'],'--capabilities'],timeout=5))
    assert capabilities['lens_correction'] and set(capabilities['lens_models'])=={'poly3','poly5','ptlens','manual-radial'}


@guarded
@pytest.mark.parametrize('amount,composed',[(-.15,False),(.12,True)])
def test_lens_reference_motion_preview_and_hold(rgb16_sequence,tmp_path,amount,composed):
    np=pytest.importorskip('numpy'); sequence,original=rgb16_sequence
    edited=settings(lens_manual_amount=amount,straighten_enabled=composed,straighten_angle=7.,
        straighten_auto_fill=False,warp_enabled=composed,warp_points=((.5,.5,.025,-.02),),
        pan_zoom_enabled=True,pan_zoom_start=(0,0,96,64),pan_zoom_end=(12,8,48,32),
        pan_zoom_motion='linear',hold_seconds=1/24,scale='custom',custom_width=24,custom_height=16)
    actual=pixels(export(sequence,edited,tmp_path/'lens.mkv'),24,16)
    clock=TimingMap(edited,sequence.frame_count)
    assert len(actual)==clock.output_frames and np.array_equal(actual[-1],actual[-2])
    forward=golden_matrix('rotation',96,64) if composed else np.eye(3)
    for tick in (0,clock.moving_frames//2,clock.output_frames-1):
        expected=reference_sample(original[clock.source_index(tick)],edited,forward,
                                  pan_zoom_rect(edited,tick,clock.moving_frames),(24,16))
        error=int(np.abs(actual[tick].astype('int32')-expected).max())
        assert error<=1,(amount,composed,tick,error)
        info,payload=frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=tick)
        path=tmp_path/f'preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index']==clock.source_index(tick)
        assert np.array_equal(pixels(path,24,16)[0],actual[tick])


@guarded
@pytest.mark.parametrize('model,coefficients',MODELS)
def test_native_synthetic_calibrations_match_reference(rgb16_sequence,tmp_path,model,coefficients):
    """Worker protocol test: synthetic TIFFs intentionally have no camera EXIF identity."""
    np=pytest.importorskip('numpy'); sequence,original=rgb16_sequence
    edited=settings(lens_profile=profile(model,coefficients),scale='custom',custom_width=24,custom_height=16)
    command=native_command(sequence,replace(edited,lens_profile=None),tmp_path/'profile.mkv',[])
    field=compile_lens(edited,(96,64))
    command[command.index('--lens-stages')+1]=';'.join(','.join(map(repr,stage)) for stage in field.stages)
    assert FFmpegRunner().run(command)==0
    actual=pixels(tmp_path/'profile.mkv',24,16)[0]
    expected=reference_sample(original[0],edited,np.eye(3),(0,0,96,64),(24,16))
    assert int(np.abs(actual.astype('int32')-expected).max())<=1,model


@pytest.mark.skipif(not os.environ.get('PTM_LENSFUN_LIBRARY'),reason='optional read-only Lensfun 0.3.4 coordinate reference')
@pytest.mark.parametrize('model,coefficients',MODELS)
def test_profile_coordinates_match_maintained_lensfun(model,coefficients):
    # ABI from Lensfun v0.3.4 lensfun.h: U16=1, RECTILINEAR=1, MODIFY_DISTORTION=8.
    lib=ctypes.CDLL(os.environ['PTM_LENSFUN_LIBRARY']); ptr=ctypes.c_void_p; f=ctypes.c_float; i=ctypes.c_int
    signatures={'lf_db_new':([],ptr),'lf_db_destroy':([ptr],None),
        'lf_db_load_data':([ptr,ctypes.c_char_p,ctypes.c_char_p,ctypes.c_size_t],i),
        'lf_db_get_lenses':([ptr],ctypes.POINTER(ptr)),
        'lf_modifier_new':([ptr,f,i,i],ptr),'lf_modifier_destroy':([ptr],None),
        'lf_modifier_initialize':([ptr,ptr,i,f,f,f,f,i,i,i],i),
        'lf_modifier_apply_geometry_distortion':([ptr,f,f,i,i,ctypes.POINTER(f)],i)}
    for name,(args,result) in signatures.items():
        function=getattr(lib,name); function.argtypes=args; function.restype=result
    keys={'poly3':('k1',),'poly5':('k1','k2'),'ptlens':('a','b','c')}[model]
    attributes=' '.join(f'{key}="{value}"' for key,value in zip(keys,coefficients))
    xml=(f'<lensdatabase version="1"><lens><maker>Synthetic</maker><model>Synthetic Lens</model>'
         f'<mount>synthetic</mount><cropfactor>1.5</cropfactor><aspect-ratio>1.5</aspect-ratio>'
         f'<type>rectilinear</type><calibration><distortion model="{model}" focal="35" {attributes}/>'
         '</calibration></lens></lensdatabase>').encode()
    db=lib.lf_db_new(); modifier=None
    try:
        assert lib.lf_db_load_data(db,b'synthetic.xml',xml,len(xml))==0
        lens=lib.lf_db_get_lenses(db)[0]; assert lens
        width,height=6000,4000
        modifier=lib.lf_modifier_new(lens,1.5,width,height); assert modifier
        assert lib.lf_modifier_initialize(modifier,lens,1,35.,8.,100.,1.,1,8,0)&8
        field=compile_lens(settings(lens_manual_enabled=False,lens_profile=profile(model,coefficients,(width,height))),(width,height))
        for x,y in ((.5,.5),(5999.5,3999.5),(3000,2000),(124.5,2000.5),(4789.5,512.5)):
            result=(f*2)()
            assert lib.lf_modifier_apply_geometry_distortion(modifier,x-.5,y-.5,1,1,result)
            expected=field.map_point(x,y)
            assert max(abs(expected[axis]-(result[axis]+.5)) for axis in (0,1))<.002,(model,x,y,expected,list(result))
    finally:
        if modifier: lib.lf_modifier_destroy(modifier)
        lib.lf_db_destroy(db)


@guarded
@pytest.mark.parametrize('stages',['48,32,.02,1,0,-2,0,0','48,32,nan,1,0,0,0,0',
    '48,32,.02,1,0,0,0,0;'*3,'48,32,.02,16,16,16,16,16'])
def test_invalid_lens_preserves_previous_output(rgb16_sequence,tmp_path,stages):
    sequence,_=rgb16_sequence
    destination=tmp_path/'previous.mkv'; destination.write_bytes(b'previous export')
    command=native_command(sequence,settings(),destination,[])
    command[command.index('--lens-stages')+1]=stages
    assert FFmpegRunner().run([*command,'--preflight','1'])!=0
    assert destination.read_bytes()==b'previous export' and not list(tmp_path.glob('.ptm-job-*'))


@guarded
def test_combined_lens_and_cancellation(rgb16_sequence,tmp_path):
    np=pytest.importorskip('numpy'); first,_=rgb16_sequence
    folder=tmp_path/'second'; folder.mkdir(); paths=tuple(folder/path.name for path in first.frames)
    for source,destination in zip(first.frames,paths): shutil.copy2(source,destination)
    second=replace(first,directory=folder,frames=paths); a,b=SequenceRef.of(first),SequenceRef.of(second)
    left=settings(scale='custom',custom_width=24,custom_height=16)
    right=replace(left,lens_manual_amount=-.12)
    project=Project(settings=left,selected_sequences=(a,b),combine_sequences=True,lenses=((b,Lens.of(right)),))
    expected=[pixels(export(seq,edit,tmp_path/f'{index}.mkv'),24,16) for index,(seq,edit) in enumerate(((first,left),(second,right)))]
    logs=[]
    assert render_combined(project,[first,second],tmp_path/'combined',FFmpegRunner(),tmp_path/'cache',log=logs.append)==0,logs
    assert np.array_equal(pixels(combined_path(project,tmp_path/'combined'),24,16),np.concatenate(expected))
    destination=tmp_path/'cancel.mkv'; destination.write_bytes(b'previous export')
    runner=FFmpegRunner(); progress=[]; timer=threading.Timer(8,runner.cancel); timer.start()
    try:
        def cancel(frame,total):
            progress.append(frame)
            if frame>=1: runner.cancel()
        code=runner.run(native_command(first,replace(left,hold_seconds=60),destination,[]),first.frame_count,cancel)
    finally:
        timer.cancel(); timer.join()
    assert code!=0 and progress and destination.read_bytes()==b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


@guarded
@pytest.mark.skipif(not os.environ.get('PTM_REAL_PHOTOS'),reason='requires read-only local photo dataset')
def test_copied_real_photo_lens_preview_and_end_hold(native_binary,tmp_path):
    np=pytest.importorskip('numpy')
    from timelapse_maker.engine import find_sequences
    from timelapse_maker.metadata import inspect_file
    original=next(seq for seq in find_sequences(Path(os.environ['PTM_REAL_PHOTOS'])) if seq.frame_count>=3)
    originals=original.frames[:3]
    def signature(path):
        info=path.stat()
        return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,hashlib.sha256(path.read_bytes()).hexdigest()
    before={path:signature(path) for path in originals}
    folder=tmp_path/'copies'; folder.mkdir()
    paths=tuple(folder/f'P{index:03}{path.suffix}' for index,path in enumerate(originals))
    for source,destination in zip(originals,paths): shutil.copy2(source,destination)
    sequence=Sequence(folder,'P',paths[0].suffix,0,3,paths)
    metadata=inspect_file(paths[0]); width,height=metadata['width'],metadata['height']
    cw=width//2; ch=int(cw*height/width+.5)
    dw,dh=720,max(2,int(720*height/width+.5)); assert dh<=1152
    edited=settings(straighten_enabled=True,straighten_angle=4,straighten_auto_fill=True,
        warp_enabled=True,warp_points=((.5,.5,.02,-.015),),
        pan_zoom_enabled=True,pan_zoom_start=(0,0,width,height),
        pan_zoom_end=((width-cw)//2,(height-ch)//2,cw,ch),hold_seconds=1/24,
        scale='custom',custom_width=dw,custom_height=dh)
    clock=TimingMap(edited,3)
    actual=pixels(export(sequence,edited,tmp_path/'real-lens.mkv'),dw,dh)
    assert len(actual)==clock.output_frames and np.array_equal(actual[-1],actual[-2])
    for tick in (0,clock.output_frames-1):
        info,payload=frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=tick)
        path=tmp_path/f'real-preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index']==clock.source_index(tick)
        assert np.array_equal(pixels(path,dw,dh)[0],actual[tick])
    assert {path:signature(path) for path in originals}==before
    assert not list((tmp_path/'preview').iterdir()) and not list(tmp_path.glob('.ptm-job-*'))


@guarded
def test_rotation_domain_uses_projected_corners_not_artificial_aabb(rgb16_sequence,tmp_path):
    # A rectangle's radius about its center survives rotation; its AABB radius does not.
    np=pytest.importorskip('numpy'); sequence,original=rgb16_sequence
    edited=settings(lens_manual_amount=-.2,straighten_enabled=True,straighten_angle=45.,
                    straighten_auto_fill=False,scale='custom',custom_width=24,custom_height=16)
    field=compile_lens(edited,(96,64)); assert field.active
    actual=pixels(export(sequence,edited,tmp_path/'rotated.mkv'),24,16)[0]
    c=s=math.sqrt(.5)
    forward=np.array([[c,-s,48-c*48+s*32],[s,c,32-s*48-c*32],[0,0,1]])
    expected=reference_sample(original[0],edited,forward,(0,0,96,64),(24,16))
    assert int(np.abs(actual.astype('int32')-expected).max())<=1
