"""Single-pass RGB16 geometry; media checks run only in the primary guarded queue."""
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import threading
import zlib

import pytest

from timelapse_maker.combined import combined_path, render_combined
from timelapse_maker.engine import RenderSettings, Sequence, TimingMap
from timelapse_maker.native import native_command, straighten_arguments
from timelapse_maker.pan_zoom import pan_zoom_rect
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import Project, SequenceRef, Straighten, Transform
from timelapse_maker.runner import FFmpegRunner
from test_frame_preview import Runner, png
from test_native import native_binary, pixels, rgb16_sequence

guarded = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')


def settings(**changes):
    return replace(RenderSettings(codec_id='ffv1_mkv', straighten_enabled=True, straighten_auto_fill=False), **changes)


def test_neutral_geometry_keeps_existing_native_plan_and_source_preview(tmp_path, monkeypatch):
    worker = tmp_path / 'worker'; worker.touch(); worker.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(worker))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    frame = tmp_path / 'A000.png'; frame.write_bytes(png())
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, (frame,))
    neutral = settings()
    assert straighten_arguments(neutral, frame) == []
    command = native_command(sequence, neutral, tmp_path / 'neutral.mkv', [])
    assert '--geometry-inverse' not in command and '--pan-start' not in command
    flipped = settings(transform_enabled=True, transform_flip_horizontal=True)
    command = native_command(sequence, flipped, tmp_path / 'flipped.mkv', [])
    assert command[command.index('--geometry-source') + 1] == '8,6'
    assert tuple(map(float, command[command.index('--geometry-inverse') + 1].split(','))) == (-1.,0.,8.,0.,1.,0.,0.,0.,1.)
    for view in ('source', 'output'):
        runner = Runner()
        frame_preview(Project(settings=flipped), sequence, tmp_path / view, runner, view=view)
        assert ('--geometry-inverse' in runner.commands[0]) == (view == 'output')
    monkeypatch.setenv('TIMELAPSE_RENDERER', 'ffmpeg')
    with pytest.raises(ValueError, match='native renderer'):
        native_command(sequence, flipped, tmp_path / 'output.mkv', ['ffmpeg'])


def export(sequence, edited, path):
    logs = []
    assert FFmpegRunner().run(native_command(sequence, edited, path, []), on_log=logs.append) == 0, logs
    return path


@guarded
@pytest.mark.parametrize('horizontal,vertical', [(False,False), (True,False), (False,True), (True,True)])
def test_neutral_and_flips_are_exact_with_crop_and_low_bits(rgb16_sequence, tmp_path, horizontal, vertical):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    edited = settings(transform_enabled=True, transform_flip_horizontal=horizontal, transform_flip_vertical=vertical,
        crop_enabled=True, crop_x=3, crop_y=5, crop_width=72, crop_height=48)
    expected = original[:, 5:53, 3:75][:, ::-1 if vertical else 1, ::-1 if horizontal else 1, :]
    actual = pixels(export(sequence, edited, tmp_path / 'flip.mkv'), 72, 48)
    assert np.array_equal(actual, expected)
    assert np.any(actual % 257)
    if not horizontal and not vertical:
        capabilities = json.loads(subprocess.check_output([os.environ['TIMELAPSE_RENDERER'], '--capabilities'], timeout=5))
        assert capabilities['straighten'] and capabilities['geometry_max_axis_taps'] == 256


def golden_matrix(kind, width, height):
    """Independent NumPy affine/DLT construction; no application geometry helper."""
    np = pytest.importorskip('numpy')
    if kind.startswith('rotation'):
        angle = math.radians(7)
        c, s = math.cos(angle), math.sin(angle)
        matrix = np.array([[c,-s,width/2-c*width/2+s*height/2], [s,c,height/2-s*width/2-c*height/2], [0,0,1]])
        if kind.endswith('_fill'):
            zoom = max(abs(c)+height/width*abs(s), abs(c)+width/height*abs(s))
            matrix = np.array([[zoom,0,width/2*(1-zoom)],[0,zoom,height/2*(1-zoom)],[0,0,1]]) @ matrix
        return matrix
    quad = np.array([[8,6], [87,2], [93,61], [3,58]], dtype=float)
    center = quad.mean(axis=0)
    w = (np.linalg.norm(quad[1]-quad[0]) + np.linalg.norm(quad[2]-quad[3])) / 2
    h = (np.linalg.norm(quad[3]-quad[0]) + np.linalg.norm(quad[2]-quad[1])) / 2
    targets = center + np.array([[-w,-h],[w,-h],[w,h],[-w,h]]) / 2
    rows, rhs = [], []
    for (x,y), (u,v) in zip(quad, targets):
        rows.extend([[x,y,1,0,0,0,-u*x,-u*y], [0,0,0,x,y,1,-v*x,-v*y]])
        rhs.extend([u,v])
    matrix = np.append(np.linalg.solve(rows,rhs), 1).reshape(3,3)
    if kind.endswith('_fill'):
        polygon = (matrix @ np.array([[0,0,1],[width,0,1],[width,height,1],[0,height,1]]).T).T
        polygon = polygon[:,:2] / polygon[:,2,None]
        center = np.array([width/2,height/2]); zoom = 1.
        for a,b in zip(polygon,np.roll(polygon,-1,axis=0)):
            edge = b-a
            normal = np.array([-edge[1],edge[0]])
            zoom = max(zoom, np.dot(np.abs(normal),center)/np.dot(normal,center-a))
        matrix = np.array([[zoom,0,width/2*(1-zoom)],[0,zoom,height/2*(1-zoom)],[0,0,1]]) @ matrix
    return matrix


def golden_sample(source, forward, box, output_size, clamp_border=False):
    """Float64 reference with local source-axis Jacobian footprints and black extension."""
    np = pytest.importorskip('numpy')
    inverse = np.linalg.inv(forward)
    width, height = output_size
    dx, dy = box[2] / width, box[3] / height
    result = np.zeros((height,width,3), dtype=np.uint16)
    for y in range(height):
        for x in range(width):
            point = np.array([box[0]+(x+.5)*dx,box[1]+(y+.5)*dy,1.])
            mapped = inverse @ point
            u, v = mapped[:2] / mapped[2] - .5
            derivative = (inverse[:2,:2]*mapped[2] - mapped[:2,None]*inverse[2,:2]) / mapped[2]**2
            scale = np.maximum(1, np.linalg.norm(derivative * [dx,dy], axis=1))
            xs = np.arange(math.ceil(u-3*scale[0]), math.floor(u+3*scale[0])+1)
            ys = np.arange(math.ceil(v-3*scale[1]), math.floor(v+3*scale[1])+1)
            xx, yy = (u-xs)/scale[0], (v-ys)/scale[1]
            wx = np.sinc(xx)*np.sinc(xx/3)*(np.abs(xx)<3)
            wy = np.sinc(yy)*np.sinc(yy/3)*(np.abs(yy)<3)
            wx /= wx.sum(); wy /= wy.sum()
            if clamp_border:
                samples = source[np.ix_(ys.clip(0,source.shape[0]-1),xs.clip(0,source.shape[1]-1))].astype(float)
                value = np.einsum('yxc,y,x->c',samples,wy,wx)
            else:
                valid_x, valid_y = (xs>=0)&(xs<source.shape[1]), (ys>=0)&(ys<source.shape[0])
                samples = source[np.ix_(ys[valid_y],xs[valid_x])].astype(float)
                value = np.einsum('yxc,y,x->c', samples, wy[valid_y], wx[valid_x])
            result[y,x] = np.floor(np.clip(value,0,65535)+.5).astype('uint16')
    return result


@guarded
@pytest.mark.parametrize('kind', ['rotation','perspective','rotation_fill','perspective_fill'])
def test_rotation_perspective_minification_motion_and_preview_match_golden(rgb16_sequence, tmp_path, kind):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    correction = {'straighten_angle':7.} if kind.startswith('rotation') else {
        'straighten_mode':'perspective','straighten_edge_a':(8.,6.,3.,58.),'straighten_edge_b':(87.,2.,93.,61.)}
    edited = settings(**correction, straighten_auto_fill=kind.endswith('_fill'), pan_zoom_enabled=True, pan_zoom_start=(0,0,96,64),
        pan_zoom_end=(12,8,48,32), pan_zoom_motion='linear', hold_seconds=1/24,
        scale='custom', custom_width=24, custom_height=16)
    actual = pixels(export(sequence, edited, tmp_path / 'geometry.mkv'), 24, 16)
    clock = TimingMap(edited, sequence.frame_count)
    matrix = golden_matrix(kind,96,64)
    assert len(actual) == clock.output_frames
    for tick, frame in enumerate(actual):
        expected = golden_sample(original[clock.source_index(tick)], matrix,
                                 pan_zoom_rect(edited,tick,clock.moving_frames), (24,16),clamp_border=kind.endswith('_fill'))
        assert np.max(np.abs(frame.astype('int32')-expected)) <= 1, (kind,tick)
    assert np.array_equal(actual[-1],actual[-2])
    for tick in (0,clock.output_frames-1):
        info, payload = frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=tick)
        path = tmp_path / f'preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index'] == clock.source_index(tick)
        assert np.array_equal(pixels(path,24,16)[0],actual[tick])


@guarded
@pytest.mark.parametrize('kind',['rotation','perspective'])
def test_auto_fill_replicates_kernel_edges_without_darkening(native_binary,tmp_path,kind):
    np=pytest.importorskip('numpy')
    from test_metadata import chunk
    color=np.array([12345,23456,45678],dtype='>u2')
    source=np.broadcast_to(color,(64,96,3)).copy()
    payload=b''.join(b'\0'+row.tobytes() for row in source)
    path=tmp_path/'C001.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',96,64,16,2,0,0,0))+
                     chunk(b'IDAT',zlib.compress(payload))+chunk(b'IEND',b''))
    sequence=Sequence(tmp_path,'C','.png',1,3,(path,))
    correction={'straighten_angle':7.} if kind=='rotation' else {
        'straighten_mode':'perspective','straighten_edge_a':(8.,6.,3.,58.),'straighten_edge_b':(87.,2.,93.,61.)}
    edited=settings(**correction,straighten_auto_fill=True,scale='custom',custom_width=24,custom_height=16)
    actual=pixels(export(sequence,edited,tmp_path/'solid.mkv'),24,16)
    assert np.array_equal(actual,np.broadcast_to(color,actual.shape))


@guarded
@pytest.mark.parametrize('fault', ['dimensions','singular','pole','footprint'])
def test_invalid_native_geometry_preflight_preserves_destination(rgb16_sequence,tmp_path,fault):
    sequence, _ = rgb16_sequence
    destination = tmp_path / 'previous.mkv'; destination.write_bytes(b'previous export')
    command = native_command(sequence,settings(straighten_angle=7),destination,[])
    if fault == 'dimensions': command[command.index('--geometry-source')+1] = '97,64'
    if fault == 'singular': command[command.index('--geometry-inverse')+1] = '0,0,0,0,0,0,0,0,1'
    if fault == 'pole': command[command.index('--geometry-inverse')+1] = '1,0,0,0,1,0,-0.02,0,1'
    if fault == 'footprint': command[command.index('--gpu-filter')+1] = 'scale=2:2:flags=lanczos,format=gbrp16le'
    logs = []
    assert FFmpegRunner().run([*command,'--preflight','1'],on_log=logs.append) != 0
    expected = {'dimensions':'dimensions changed','singular':'singular','pole':'pole','footprint':'256-tap'}[fault]
    assert expected in ''.join(logs)
    assert destination.read_bytes() == b'previous export' and not list(tmp_path.glob('.ptm-job-*'))


@guarded
def test_combined_geometry_matches_per_clip_outputs_and_cancellation(rgb16_sequence,tmp_path):
    np = pytest.importorskip('numpy')
    first, _ = rgb16_sequence
    folder=tmp_path/'second'; folder.mkdir()
    paths=tuple(folder/path.name for path in first.frames)
    for source,destination in zip(first.frames,paths): shutil.copy2(source,destination)
    second=replace(first,directory=folder,frames=paths)
    a,b=SequenceRef.of(first),SequenceRef.of(second)
    left=settings(straighten_angle=4,scale='custom',custom_width=48,custom_height=32)
    right=replace(left,straighten_angle=-3,transform_enabled=True,transform_flip_horizontal=True)
    project=Project(settings=left,selected_sequences=(a,b),combine_sequences=True,straightens=((b,Straighten.of(right)),),
                    transforms=((b,Transform.of(right)),))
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
def test_copied_real_photo_geometry_motion_and_preview(native_binary,tmp_path):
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
    dw,dh=720,max(2,int(720*height/width+.5))
    assert dh<=1152
    edited=settings(straighten_angle=4,straighten_auto_fill=True,transform_enabled=True,transform_flip_horizontal=True,
        pan_zoom_enabled=True,pan_zoom_start=(0,0,width,height),
        pan_zoom_end=((width-cw)//2,(height-ch)//2,cw,ch),hold_seconds=1/24,
        scale='custom',custom_width=dw,custom_height=dh)
    clock=TimingMap(edited,3)
    actual=pixels(export(sequence,edited,tmp_path/'real-geometry.mkv'),dw,dh)
    assert len(actual)==clock.output_frames and np.array_equal(actual[-1],actual[-2])
    for tick in (0,clock.output_frames-1):
        info,payload=frame_preview(Project(settings=edited),sequence,tmp_path/'preview',FFmpegRunner(),output_frame=tick)
        path=tmp_path/f'real-preview-{tick}.png'; path.write_bytes(payload)
        assert info['source_index']==clock.source_index(tick)
        assert np.array_equal(pixels(path,dw,dh)[0],actual[tick])
    assert {path:signature(path) for path in originals}==before
    assert not list((tmp_path/'preview').iterdir()) and not list(tmp_path.glob('.ptm-job-*'))


@guarded
@pytest.mark.parametrize('auto_fill',[False,True])
def test_cropped_geometry_taps_never_sample_outside_crop(native_binary,tmp_path,auto_fill):
    # Audit finding 5: a wide downscale kernel at the crop edge must not reach cropped-out pixels.
    np=pytest.importorskip('numpy')
    from test_metadata import chunk
    source=np.empty((64,96,3),dtype='>u2'); source[:]=(65535,0,0)
    source[8:56,16:80]=30000
    payload=b''.join(b'\0'+row.tobytes() for row in source)
    path=tmp_path/'R001.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',96,64,16,2,0,0,0))+
                     chunk(b'IDAT',zlib.compress(payload))+chunk(b'IEND',b''))
    sequence=Sequence(tmp_path,'R','.png',1,3,(path,))
    edited=settings(straighten_angle=.5,straighten_auto_fill=auto_fill,crop_enabled=True,
        crop_x=16,crop_y=8,crop_width=64,crop_height=48,scale='custom',custom_width=16,custom_height=12)
    actual=pixels(export(sequence,edited,tmp_path/'crop-edge.mkv'),16,12).astype('int32')
    # Grey and black both have R == G; any cropped-out red raises R above G.
    assert np.max(np.abs(actual[...,0]-actual[...,1]))<=1
    assert actual[...,1].max()>20000
