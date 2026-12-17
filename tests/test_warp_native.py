"""Exact compact Warp field composed with RGB16 geometry; guarded media queue only."""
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
from timelapse_maker.native import native_command, straighten_arguments
from timelapse_maker.pan_zoom import pan_zoom_rect
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef, Warp
from timelapse_maker.runner import FFmpegRunner
from test_frame_preview import Runner, png
from test_native import native_binary, pixels, rgb16_sequence
from test_straighten_native import golden_matrix

guarded=pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'),reason='requires primary guarded native queue')


def settings(**changes):
    return replace(RenderSettings(codec_id='ffv1_mkv',warp_enabled=True,warp_points=((.5,.5,.04,-.03),)),**changes)


def test_warp_planning_neutral_cpu_limits_and_source_bypass(tmp_path,monkeypatch):
    worker=tmp_path/'worker'; worker.touch(); worker.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER',str(worker)); monkeypatch.setenv('TIMELAPSE_BACKEND','auto')
    monkeypatch.setattr(hardware,'gpu_allowed',lambda preference='auto':True)  # host-independent probe
    path=tmp_path/'A000.png'; path.write_bytes(png())
    sequence=Sequence(tmp_path,'A','.png',0,3,(path,))
    neutral=settings(warp_influence=0)
    assert straighten_arguments(neutral,path)==[]
    edited=settings(warp_columns=2,warp_rows=16)
    command=native_command(sequence,edited,tmp_path/'output.mkv',[])
    assert command[command.index('--warp-grid')+1]=='2,16'
    assert command[command.index('--backend')+1]=='auto'  # geometry may use the CUDA spatial module
    assert command[command.index('--geometry-border')+1]=='clamp'
    assert command[command.index('--filter')+1].endswith('format=gbrp16le')
    for view in ('source','output'):
        runner=Runner()
        frame_preview(Project(settings=edited),sequence,tmp_path/view,runner,view=view)
        assert ('--warp-points' in runner.commands[0])==(view=='output')
    monkeypatch.setenv('TIMELAPSE_BACKEND','cuda')
    cuda=native_command(sequence,edited,tmp_path/'output.mkv',[])
    assert cuda[cuda.index('--backend')+1]=='cuda'
    monkeypatch.setenv('TIMELAPSE_BACKEND','hip')
    with pytest.raises(ValueError,match='CPU or CUDA'):
        native_command(sequence,edited,tmp_path/'output.mkv',[])
    monkeypatch.setenv('TIMELAPSE_RENDERER','ffmpeg')
    with pytest.raises(ValueError,match='native renderer'):
        native_command(sequence,edited,tmp_path/'output.mkv',['ffmpeg'])


def export(sequence,edited,path):
    logs=[]
    assert FFmpegRunner().run(native_command(sequence,edited,path,[]),on_log=logs.append)==0,logs
    return path


@guarded
@pytest.mark.parametrize('neutral',[{'warp_enabled':False},{'warp_points':()},{'warp_influence':0.}])
def test_neutral_warp_preserves_every_source_bit(rgb16_sequence,tmp_path,neutral):
    np=pytest.importorskip('numpy')
    sequence,original=rgb16_sequence
    actual=pixels(export(sequence,settings(**neutral),tmp_path/'neutral.mkv'),96,64)
    assert np.array_equal(actual,original) and np.any(actual%257)
    capabilities=json.loads(subprocess.check_output([os.environ['TIMELAPSE_RENDERER'],'--capabilities'],timeout=5))
    assert capabilities['warp'] is True and capabilities['warp_max_controls']==256


def reference_field(point,edited,width,height):
    """Independent direct NumPy kernel, deliberately without native cell bins or analytic Jacobian."""
    np=pytest.importorskip('numpy')
    x,y=point
    if not 0<x<width or not 0<y<height: return np.zeros(2)
    radius=min(width,height)*(.15+.85*edited.warp_diffusion)
    delta=np.zeros(2)
    for u,v,dx,dy in edited.warp_points:
        anchor=np.array([u*width,v*height])
        radii=np.minimum(radius,np.where(point<anchor,anchor,[width,height]-anchor))
        normalized=(point-anchor)/radii
        weight=max(0.,1-np.dot(normalized,normalized))**3
        delta+=weight*edited.warp_influence*np.array([dx*width,dy*height])
    return delta


def reference_inverse(target,edited,width,height):
    np=pytest.importorskip('numpy')
    point=target.copy()
    for _ in range(80):
        candidate=target-reference_field(point,edited,width,height)
        if np.linalg.norm(candidate-point)<1e-11: return candidate
        point=candidate
    raise AssertionError('Independent Warp reference failed to converge')


def reference_sample(source,edited,forward,box,size):
    np=pytest.importorskip('numpy')
    inverse=np.linalg.inv(forward); width,height=size
    source_h,source_w=source.shape[:2]
    dx,dy=source_w/width,source_h/height
    output=np.zeros((height,width,3),dtype='uint16')
    clamp=not edited.straighten_enabled or edited.straighten_auto_fill
    def mapped(point):
        unwarped=reference_inverse(point,edited,source_w,source_h)
        pan=np.array(box[:2])+unwarped*np.array(box[2:])/np.array([source_w,source_h])
        homogeneous=inverse@np.append(pan,1.)
        return homogeneous[:2]/homogeneous[2]-.5
    for y in range(height):
        for x in range(width):
            point=np.array([(x+.5)*dx,(y+.5)*dy])
            u,v=mapped(point)
            epsilon=1e-4
            derivative=np.column_stack(((mapped(point+[epsilon,0])-mapped(point-[epsilon,0]))/(2*epsilon),
                                        (mapped(point+[0,epsilon])-mapped(point-[0,epsilon]))/(2*epsilon)))
            scales=np.maximum(1,np.linalg.norm(derivative*[dx,dy],axis=1))
            xs=np.arange(math.ceil(u-3*scales[0]),math.floor(u+3*scales[0])+1)
            ys=np.arange(math.ceil(v-3*scales[1]),math.floor(v+3*scales[1])+1)
            xx,yy=(u-xs)/scales[0],(v-ys)/scales[1]
            wx=np.sinc(xx)*np.sinc(xx/3)*(np.abs(xx)<3); wx/=wx.sum()
            wy=np.sinc(yy)*np.sinc(yy/3)*(np.abs(yy)<3); wy/=wy.sum()
            if clamp:
                samples=source[np.ix_(ys.clip(0,source_h-1),xs.clip(0,source_w-1))].astype(float)
            else:
                valid_x,valid_y=(xs>=0)&(xs<source_w),(ys>=0)&(ys<source_h)
                samples=source[np.ix_(ys[valid_y],xs[valid_x])].astype(float)
                wx,wy=wx[valid_x],wy[valid_y]
            value=np.einsum('yxc,y,x->c',samples,wy,wx)
            output[y,x]=np.floor(np.clip(value,0,65535)+.5).astype('uint16')
    return output


@guarded
@pytest.mark.parametrize('corrected',[False,True])
def test_warp_motion_minification_preview_matches_independent_reference(rgb16_sequence,tmp_path,corrected):
    np=pytest.importorskip('numpy')
    sequence,original=rgb16_sequence
    edited=settings(warp_columns=2,warp_rows=3,warp_diffusion=.4,
        warp_points=((.5,.5,.04,-.03),(.25,.6,-.01,.008)),straighten_enabled=corrected,
        straighten_angle=7.,straighten_auto_fill=False,pan_zoom_enabled=True,
        pan_zoom_start=(0,0,96,64),pan_zoom_end=(12,8,48,32),pan_zoom_motion='linear',
        hold_seconds=1/24,scale='custom',custom_width=24,custom_height=16)
    actual=pixels(export(sequence,edited,tmp_path/'warp.mkv'),24,16)
    if not corrected:
        resized_grid=replace(edited,warp_columns=16,warp_rows=2)
        assert np.array_equal(pixels(export(sequence,resized_grid,tmp_path/'new-grid.mkv'),24,16),actual)
    clock=TimingMap(edited,sequence.frame_count)
    forward=golden_matrix('rotation',96,64) if corrected else np.eye(3)
    assert len(actual)==clock.output_frames and np.array_equal(actual[-1],actual[-2])
    for tick in (0,clock.moving_frames//2,clock.output_frames-1):
        expected=reference_sample(original[clock.source_index(tick)],edited,forward,
                                  pan_zoom_rect(edited,tick,clock.moving_frames),(24,16))
        error=int(np.abs(actual[tick].astype('int32')-expected).max())
        assert error<=1,(corrected,tick,error)
        info,payload=frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=tick)
        path=tmp_path/f'preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index']==clock.source_index(tick)
        assert np.array_equal(pixels(path,24,16)[0],actual[tick])


@guarded
@pytest.mark.parametrize('fault',['fold','grid','anchor','duplicate','nonfinite'])
def test_native_rejects_invalid_warp_without_replacing_output(rgb16_sequence,tmp_path,fault):
    sequence,_=rgb16_sequence
    destination=tmp_path/'previous.mkv'; destination.write_bytes(b'previous export')
    command=native_command(sequence,settings(),destination,[])
    updates={'fold':('--warp-points','0.5,0.5,0.5,0.5'), 'grid':('--warp-grid','17,2'),
             'anchor':('--warp-points','0,0.5,0.01,0'),
             'duplicate':('--warp-points','0.5,0.5,0.01,0;0.5,0.5,0.02,0'),
             'nonfinite':('--warp-strength','nan,0.5')}
    flag,value=updates[fault]; command[command.index(flag)+1]=value
    assert FFmpegRunner().run([*command,'--preflight','1'])!=0
    assert destination.read_bytes()==b'previous export' and not list(tmp_path.glob('.ptm-job-*'))


@guarded
def test_combined_warp_matches_separate_and_cancel_cleans_temp(rgb16_sequence,tmp_path):
    np=pytest.importorskip('numpy')
    first,_=rgb16_sequence
    folder=tmp_path/'second'; folder.mkdir()
    paths=tuple(folder/path.name for path in first.frames)
    for source,destination in zip(first.frames,paths): shutil.copy2(source,destination)
    second=replace(first,directory=folder,frames=paths)
    a,b=SequenceRef.of(first),SequenceRef.of(second)
    left=settings(scale='custom',custom_width=48,custom_height=32)
    right=replace(left,warp_points=((.6,.4,-.03,.02),),warp_diffusion=.2)
    project=Project(settings=left,selected_sequences=(a,b),combine_sequences=True,warps=((b,Warp.of(right)),))
    expected=[pixels(export(seq,edit,tmp_path/f'{i}.mkv'),48,32) for i,(seq,edit) in enumerate(((first,left),(second,right)))]
    logs=[]
    assert render_combined(project,[first,second],tmp_path/'combined',FFmpegRunner(),tmp_path/'cache',log=logs.append)==0,logs
    assert np.array_equal(pixels(combined_path(project,tmp_path/'combined'),48,32),np.concatenate(expected))
    destination=tmp_path/'cancel.mkv'; destination.write_bytes(b'previous export')
    runner=FFmpegRunner(); progress=[]
    timer=threading.Timer(8,runner.cancel); timer.start()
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
def test_copied_real_photo_warp_preview_and_end_hold(native_binary,tmp_path):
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
        pan_zoom_enabled=True,pan_zoom_start=(0,0,width,height),
        pan_zoom_end=((width-cw)//2,(height-ch)//2,cw,ch),hold_seconds=1/24,
        scale='custom',custom_width=dw,custom_height=dh)
    clock=TimingMap(edited,3)
    actual=pixels(export(sequence,edited,tmp_path/'real-warp.mkv'),dw,dh)
    assert len(actual)==clock.output_frames and np.array_equal(actual[-1],actual[-2])
    for tick in (0,clock.output_frames-1):
        info,payload=frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=tick)
        path=tmp_path/f'real-preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index']==clock.source_index(tick)
        assert np.array_equal(pixels(path,dw,dh)[0],actual[tick])
    assert {path:signature(path) for path in originals}==before
    assert not list((tmp_path/'preview').iterdir()) and not list(tmp_path.glob('.ptm-job-*'))
