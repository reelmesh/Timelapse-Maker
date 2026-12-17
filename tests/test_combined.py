from dataclasses import replace
from pathlib import Path
import json
import os
import struct
import subprocess

import pytest

from timelapse_maker.combined import combined_path, render_combined
from timelapse_maker.deflicker import ExposureSession
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences
from timelapse_maker.native import native_command
from timelapse_maker.project import Project, Crop, Timing, SequenceRef
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, pixels


@pytest.fixture
def clips(tmp_path, native_binary):
    np = pytest.importorskip('numpy')
    from test_native import _profiled_png, _matrix_icc
    folder=tmp_path/'photos';folder.mkdir()
    y,x=np.mgrid[:64,:96]
    profile=_matrix_icc(False)
    for prefix,base in [('A',7000),('B',25000)]:
        for i in range(9):
            data=np.stack([base+x*210+y*57+i*311,base+x*19+y*190+i*113,base+x*83+y*67+i*97],axis=-1).astype('uint16')
            _profiled_png(folder/f'{prefix}{i:03}.png',data,profile)
    return find_sequences(folder)


def project_for(clips, codec='ffv1_mkv', deflicker=False):
    a,b=map(SequenceRef.of,clips)
    settings=RenderSettings(codec_id=codec)
    return Project(settings=settings,selected_sequences=(b,a),combine_sequences=True,
                   crops=((a,Crop(True,2,4,80,48)),(b,Crop(True,8,6,80,48))),
                   timings=((a,Timing(trim_start=1,trim_end=7,retime_enabled=True,retime_speed=2,hold_seconds=3/24,
                                      deflicker_enabled=deflicker,deflicker_window=5,deflicker_strength=.5)),
                            (b,Timing(trim_start=2,trim_end=8,retime_enabled=True,retime_speed=.5,hold_seconds=2/24,
                                      deflicker_enabled=deflicker,deflicker_window=3,deflicker_strength=1))))


@pytest.mark.parametrize('backend',['cpu','cuda'])
@pytest.mark.parametrize('deflicker',[False,True])
def test_combined_pixels_equal_separate_renders_with_saved_order_and_edits(clips,tmp_path,monkeypatch,backend,deflicker):
    if backend=='cuda' and os.environ.get('PTM_TEST_GPU')!='cuda':pytest.skip('CUDA qualification not requested')
    monkeypatch.setenv('TIMELAPSE_BACKEND',backend)
    project=project_for(clips,deflicker=deflicker); logs=[];progress=[]
    destination=tmp_path/'out';cache=tmp_path/'cache'
    assert render_combined(project,clips,destination,FFmpegRunner(),cache,log=logs.append,status=lambda *x:progress.append(x))==0,logs
    actual=pixels(combined_path(project,destination),80,48)
    expected=[]
    for index,seq in enumerate(project.ordered_sequences(clips)):
        settings=project.settings_for(SequenceRef.of(seq));exposure=ExposureSession()
        try:
            if deflicker:exposure.prepare(seq,settings,cache,FFmpegRunner())
            path=tmp_path/f'separate-{index}.mkv'
            assert FFmpegRunner().run(native_command(seq,settings,path,[],exposure=exposure))==0
            frames=pixels(path,80,48);assert len(frames)==TimingMap(settings,seq.frame_count).output_frames
            expected.extend(frames)
        finally:exposure.close()
    np=pytest.importorskip('numpy')
    assert np.array_equal(actual,np.stack(expected))
    assert not list(cache.iterdir()) and not list(destination.glob('.ptm-job-*'))
    assert max(p[2] for p in progress if p[0]=='Rendering')==14
    assert 'Processing sequence 2' in logs


@pytest.mark.parametrize('codec',['h264_mp4','prores_mov'])
def test_combined_encoder_drains_delayed_frames_and_monotonic_timestamps(clips,tmp_path,codec):
    project=project_for(clips,codec);logs=[]
    assert render_combined(project,clips,tmp_path,FFmpegRunner(),tmp_path/'cache',log=logs.append)==0,logs
    path=combined_path(project,tmp_path)
    probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_frames','-show_streams','-of','json',str(path)]))
    expected=sum(TimingMap(project.settings_for(SequenceRef.of(s)),s.frame_count).output_frames for s in clips)
    assert len(probe['frames'])==expected
    pts=[float(f['best_effort_timestamp_time']) for f in probe['frames']]
    assert pts==pytest.approx([i/24 for i in range(expected)],abs=1e-6)
    stream=probe['streams'][0]
    assert (stream['width'],stream['height'])==(80,48)
    assert stream['pix_fmt']==('yuv422p10le' if codec=='prores_mov' else 'yuv420p')
    if codec=='prores_mov':assert stream['profile']=='HQ' and 'encoder_threads=2' in '\n'.join(logs)


@pytest.mark.parametrize('failure',['geometry','late_decode','cancel','queued_cancel','source_change','plan_limit'])
def test_combined_failures_preserve_destination_and_clean_scratch(clips,tmp_path,monkeypatch,failure):
    project=project_for(clips,deflicker=failure=='source_change')
    path=combined_path(project,tmp_path);path.write_bytes(b'previous master')
    cache=tmp_path/'cache';runner=FFmpegRunner();logs=[]
    if failure=='geometry':project=replace(project,crops=project.crops[:1])
    if failure=='late_decode':clips[0].frames[5].write_bytes(b'corrupt late clip')
    if failure=='queued_cancel':runner.cancel()
    if failure=='plan_limit':monkeypatch.setattr('timelapse_maker.combined.PLAN_LIMIT',1)
    def status(phase,name,frame,total):
        if failure=='cancel' and phase=='Rendering' and frame>=3:runner.cancel()
        if failure=='source_change' and phase=='Analyzing' and name.startswith('A'):
            clips[1].frames[3].touch()
    try:
        code=render_combined(project,clips,tmp_path,runner,cache,status=status,log=logs.append)
        assert code!=0,logs
    except ValueError as error:
        assert failure in ('queued_cancel','source_change','plan_limit'),str(error)
    assert path.read_bytes()==b'previous master'
    assert not list(cache.iterdir()) and not list(tmp_path.glob('.ptm-job-*'))
    if failure=='geometry':assert 'matching output dimensions' in '\n'.join(logs)


@pytest.mark.parametrize('damage',['short_header','short_record','huge_record','configuration','nested_preflight','empty'])
def test_combined_manifest_validation(clips,tmp_path,damage):
    project=project_for(clips);path=combined_path(project,tmp_path);path.write_bytes(b'previous')
    clip=native_command(clips[0],project.settings_for(SequenceRef.of(clips[0])),path,[])
    manifest=tmp_path/'manifest';command=[clip[0],'--combined',str(manifest),'--ptm-native=1']
    for flag in ('--backend','--memory-mib','--vram-mib','--gpu-dir','--output','--temporary','--overwrite'):
        command.extend((flag,clip[clip.index(flag)+1]))
    if damage=='configuration':clip[clip.index('--memory-mib')+1]='1024'
    if damage=='nested_preflight':clip.extend(('--preflight','1'))
    payload=b''.join(os.fsencode(v)+b'\0' for v in clip[1:])
    data=b'PTMCMB01'+struct.pack('<I',len(payload))+payload
    if damage=='short_header':data=b'PTM'
    if damage=='short_record':data=data[:-1]
    if damage=='huge_record':data=b'PTMCMB01'+struct.pack('<I',65537)
    if damage=='empty':data=b'PTMCMB01'
    manifest.write_bytes(data)
    assert FFmpegRunner().run(command)!=0
    assert path.read_bytes()==b'previous' and not list(tmp_path.glob('.ptm-job-*'))


def test_many_clips_share_one_encoder_and_release_scratch(clips,tmp_path):
    from timelapse_maker.engine import Sequence
    sequences=[]
    folder=tmp_path/'many';folder.mkdir()
    for i in range(128):
        path=folder/f'C{i:03}_001.png';path.hardlink_to(clips[i%2].frames[0])
        sequences.append(Sequence(folder,f'C{i:03}_','.png',1,3,(path,)))
    project=Project(settings=RenderSettings(codec_id='ffv1_mkv'),combine_sequences=True,
                    selected_sequences=tuple(SequenceRef.of(s) for s in reversed(sequences)))
    logs=[]
    assert render_combined(project,sequences,tmp_path/'out',FFmpegRunner(),tmp_path/'cache',log=logs.append)==0,logs
    frames=pixels(combined_path(project,tmp_path/'out'),96,64)
    assert len(frames)==128
    assert logs.count('Processing sequence 128')==2
    assert not list((tmp_path/'cache').iterdir())
    assert (frames[0]==frames[2]).all() and (frames[0]!=frames[1]).any()


def test_combined_forced_worker_kill_keeps_previous_output(clips,tmp_path):
    import signal
    project=project_for(clips);path=combined_path(project,tmp_path);path.write_bytes(b'previous')
    runner=FFmpegRunner();killed=False
    def status(phase,name,frame,total):
        nonlocal killed
        if phase=='Rendering' and frame and not killed:
            os.kill(runner.process.pid,signal.SIGKILL);killed=True
    assert render_combined(project,clips,tmp_path,runner,tmp_path/'cache',status=status)!=0
    assert killed and path.read_bytes()==b'previous'
    assert not list(tmp_path.glob('.ptm-job-*')) and not list((tmp_path/'cache').iterdir())
