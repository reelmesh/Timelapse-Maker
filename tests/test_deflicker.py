from dataclasses import replace
from pathlib import Path
import math
import struct
import tempfile

import pytest

from timelapse_maker.deflicker import (HEADER, SAMPLE, GAIN, analyze_sequence, analysis_command,
                                      with_exposure, write_corrections)
from timelapse_maker.engine import RenderSettings, TimingMap, find_sequences, ffmpeg_command, trimmed_sequence
from timelapse_maker.native import native_command, still_preview_command, playback_cache_command
from timelapse_maker.playback import PlaybackCache
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, _matrix_icc, _profiled_png, pixels


def samples_file(path, values):
    with path.open('wb') as f:
        f.write(HEADER.pack(b'PTMLUMA1', len(values), SAMPLE.size))
        for value in values: f.write(SAMPLE.pack(*value))
    return path


def gains(path):
    return [v[0] for v in GAIN.iter_unpack(path.read_bytes()[HEADER.size:])]


@pytest.mark.parametrize('window', [3, 25, 301])
def test_fit_preserves_exposure_ramps_including_edges_and_rebases(tmp_path, window):
    values = [(-7 + i*.001, .3 + (i % 8)*.1) for i in range(5000)]
    source = samples_file(tmp_path/'samples', values); output = tmp_path/'curve'
    write_corrections(source, output, window=window, strength=1)
    assert max(map(abs, gains(output))) < 1e-8


def test_known_flicker_reduces_without_flattening_gradual_change(tmp_path):
    base = [-5 + i*.01 for i in range(301)]
    observed = [v + (-.3 if i % 2 else .3) for i,v in enumerate(base)]
    source = samples_file(tmp_path/'samples', [(v, 1) for v in observed]); output=tmp_path/'curve'
    result = write_corrections(source, output, window=25, strength=1)
    corrected = [a+b for a,b in zip(observed,gains(output))]
    assert max(abs(a-b) for a,b in zip(base,corrected)) < .055
    assert corrected[-1]-corrected[0] == pytest.approx(base[-1]-base[0], abs=.001)
    assert result['limited_frames'] == 0
    write_corrections(source, output, window=25, strength=0)
    assert gains(output) == [0]*len(base)


def test_unreliable_samples_gain_limit_and_cancel_preserve_output(tmp_path):
    source=samples_file(tmp_path/'samples', [(-4,1)]*12+[(-12,1)]+[(-4,1)]*12+[(0,0)])
    output=tmp_path/'curve'
    result=write_corrections(source,output,strength=1)
    assert result['limited_frames'] == 1 and gains(output)[12] == 1
    assert result['unreliable_frames'] == 1 and gains(output)[-1] == 0
    previous=output.read_bytes(); count=0
    def cancelled():
        nonlocal count
        count += 1
        return count > 3
    with pytest.raises(ValueError,match='cancelled'): write_corrections(source,output,cancelled=cancelled)
    assert output.read_bytes()==previous and not list(tmp_path.glob('.exposure-*'))


@pytest.mark.parametrize('kwargs', [{'window':2},{'window':303},{'window':True},{'strength':-1},{'strength':float('nan')},{'strength':True}])
def test_invalid_smoothing_options(tmp_path,kwargs):
    with pytest.raises(ValueError): write_corrections(tmp_path/'missing',tmp_path/'curve',**kwargs)


@pytest.mark.parametrize('value', [(float('nan'),1),(-3,float('inf')),(-33,1),(-3,-1),(-3,2)])
def test_invalid_samples_preserve_previous_curve(tmp_path,value):
    source=samples_file(tmp_path/'samples',[(-3,1),value,(-3,1)])
    output=tmp_path/'curve';output.write_bytes(b'previous')
    with pytest.raises(ValueError): write_corrections(source,output)
    assert output.read_bytes()==b'previous' and not list(tmp_path.glob('.exposure-*'))


@pytest.fixture
def photos(tmp_path,native_binary):
    np=pytest.importorskip('numpy'); folder=tmp_path/'photos';folder.mkdir()
    profile=_matrix_icc(False)
    for i in range(21):
        brightness=.08*2**(i*.015+(.25 if i%2 else -.25))
        data=np.full((12,20,3),round(brightness*65535),dtype=np.uint16)
        data[:,10:,:]=round((.25 if i%3 else .5)*65535)
        _profiled_png(folder/f'A{i:03}.png',data,profile)
    return find_sequences(folder)[0]


def test_native_roi_analysis_trim_and_source_guard(photos,tmp_path):
    settings=RenderSettings(trim_start=2,trim_end=18,retime_enabled=True,retime_speed=8,hold_seconds=1)
    # Analysis includes every trimmed source frame, even when Retime omits it.
    photos.frames[0].write_bytes(b'excluded corrupt source')
    with analyze_sequence(photos,settings,tmp_path/'cache',FFmpegRunner(),region=(0,0,10,12)) as a:
        assert a.frame_count==17 and a.first_number==2
        rows=list(SAMPLE.iter_unpack(a.samples.read_bytes()[HEADER.size:]))
        assert len(rows)==17
        for i,(brightness,confidence) in enumerate(rows,2):
            expected=math.log2(.08)+i*.015+(.25 if i%2 else -.25)
            assert brightness==pytest.approx(expected,abs=.001)
            assert confidence==1
        directory=a.samples.parent
    assert not directory.exists()
    with pytest.raises(ValueError,match='changed'):
        with analyze_sequence(photos,settings,tmp_path/'cache',FFmpegRunner(),
                              progress=lambda *_: photos.frames[18].touch()): pass
    assert not list((tmp_path/'cache').glob('deflicker-*'))


def test_corrected_native_export_still_and_sparse_cache_agree(photos,tmp_path):
    settings=RenderSettings(codec_id='ffv1_mkv',trim_start=2,trim_end=18,retime_enabled=True,
                            retime_speed=2,hold_seconds=2/24)
    with analyze_sequence(photos,settings,tmp_path/'analysis',FFmpegRunner(),region=(0,0,10,12)) as a:
        curve=a.samples.parent/'exposure.ptm'; write_corrections(a.samples,curve,window=9,strength=1)
        fallback,output=ffmpeg_command(photos,tmp_path/'export',settings);output.parent.mkdir()
        command=with_exposure(native_command(photos,settings,output,fallback),curve)
        logs=[];assert FFmpegRunner().run(command,on_log=logs.append)==0,logs
        exported=pixels(output,20,12)
        timing=TimingMap(settings,photos.frame_count)
        assert len(exported)==timing.output_frames
        sequence=trimmed_sequence(photos,settings)
        indices=tuple(sorted({timing.source_index(i)-2 for i in range(timing.output_frames)}))
        directory=tempfile.TemporaryDirectory(dir=tmp_path)
        cache_command=with_exposure(playback_cache_command(sequence,Path(directory.name)/'frames.ptmcache',indices=indices),curve)
        assert FFmpegRunner().run(cache_command)==0
        cache=PlaybackCache(directory,sequence,indices=indices)
        try:
            for out_index in range(timing.output_frames):
                source_index=timing.source_index(out_index)
                still=tmp_path/'still.png'
                command=with_exposure(still_preview_command(photos.frames[source_index],still),curve,start=source_index-2)
                assert FFmpegRunner().run(command)==0
                assert (pixels(still,20,12)[0]==exported[out_index]).all()
                assert cache.read(source_index-2)==(exported[out_index]>>8).astype('uint8').tobytes()
        finally:cache.close()
        # Independent linear-light check, rather than parity alone.
        normalized=exported[:,3,3,0]/65535
        linear=( (normalized+.055)/1.055 )**2.4
        for j,value in enumerate(linear):
            i=timing.source_index(j)
            expected=.08*2**(i*.015+(.25 if i%2 else -.25)+gains(curve)[i-2])
            assert value==pytest.approx(expected,abs=.00003)


@pytest.mark.parametrize('damage',['header','short','count','nan','excessive','start','outside_roi','cancel','alpha'])
def test_native_analysis_and_correction_failures_preserve_destination(photos,tmp_path,damage):
    image=pytest.importorskip('PIL.Image')
    destination=tmp_path/'previous.bin';destination.write_bytes(b'previous')
    runner=FFmpegRunner();progress=None
    if damage in ('outside_roi','cancel','alpha'):
        region=(100,0,4,4) if damage=='outside_roi' else None
        command=analysis_command(photos,RenderSettings(),destination,region)
        if damage=='cancel': progress=lambda *_:runner.cancel()
        if damage=='alpha': image.new('RGBA',(20,12),(70,70,70,80)).save(photos.frames[0])
    else:
        curve=tmp_path/'curve';curve.write_bytes(HEADER.pack(b'PTMEXPO1',1,8)+GAIN.pack(0))
        command=with_exposure(still_preview_command(photos.frames[0],destination),curve)
        if damage=='header': curve.write_bytes(b'bad header')
        if damage=='short': curve.write_bytes(HEADER.pack(b'PTMEXPO1',1,8))
        if damage=='count': curve.write_bytes(HEADER.pack(b'PTMEXPO1',10_000_001,8)+GAIN.pack(0))
        if damage in ('nan','excessive'):
            curve.write_bytes(HEADER.pack(b'PTMEXPO1',1,8)+GAIN.pack(float('nan') if damage=='nan' else 5))  # limit is ±4 stops
        if damage=='start': command[-1]='1'
    logs=[]
    assert runner.run(command,on_progress=progress,on_log=logs.append)!=0,logs
    assert destination.read_bytes()==b'previous'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_black_and_clipped_regions_do_not_invent_exposure(tmp_path,native_binary):
    image=pytest.importorskip('PIL.Image');folder=tmp_path/'photos';folder.mkdir()
    for i,color in enumerate((0,255)):
        image.new('RGB',(16,12),(color,)*3).save(folder/f'A{i}.png')
    with analyze_sequence(find_sequences(folder)[0],RenderSettings(),tmp_path/'analysis',FFmpegRunner()) as a:
        assert list(SAMPLE.iter_unpack(a.samples.read_bytes()[HEADER.size:]))==[(0,0),(0,0)]
        curve=a.samples.parent/'curve';write_corrections(a.samples,curve)
        assert gains(curve)==[0,0]


@pytest.mark.parametrize('mode,progressive', [('RGB',False),('RGB',True),('L',False)])
def test_jpeg_analysis_and_corrected_cache_use_the_same_source_indices(tmp_path,native_binary,mode,progressive):
    image=pytest.importorskip('PIL.Image');folder=tmp_path/'photos';folder.mkdir()
    for i in range(5):
        value=80+i*8
        image.new(mode,(32,24),value if mode=='L' else (value,value,value)).save(folder/f'A{i}.jpg',progressive=progressive)
    sequence=find_sequences(folder)[0]
    with analyze_sequence(sequence,RenderSettings(),tmp_path/'analysis',FFmpegRunner()) as a:
        measurements=list(SAMPLE.iter_unpack(a.samples.read_bytes()[HEADER.size:]))
        assert all(c==1 for _,c in measurements)
        assert all(left[0]<right[0] for left,right in zip(measurements,measurements[1:]))
        curve=a.samples.parent/'curve';write_corrections(a.samples,curve,window=5,strength=1)
        directory=tempfile.TemporaryDirectory(dir=tmp_path);indices=(1,3,4)
        command=with_exposure(playback_cache_command(sequence,Path(directory.name)/'frames.ptmcache',indices=indices),curve)
        logs=[];assert FFmpegRunner().run(command,on_log=logs.append)==0,logs
        assert 'preview_decode_workers=2' in '\n'.join(logs)
        cache=PlaybackCache(directory,sequence,indices=indices)
        try:
            for i in indices:
                still=tmp_path/'still.png'
                assert FFmpegRunner().run(with_exposure(still_preview_command(sequence.frames[i],still),curve,start=i))==0
                assert cache.read(i)==(pixels(still,32,24)[0]>>8).astype('uint8').tobytes()
        finally: cache.close()


def test_analysis_plan_ignores_crop_speed_and_hold_but_preserves_trim(photos,tmp_path):
    a=RenderSettings(trim_start=2,trim_end=10)
    b=replace(a,crop_enabled=True,crop_x=10,crop_y=3,crop_width=4,crop_height=4,
              retime_enabled=True,retime_speed=8,hold_seconds=60)
    ca=analysis_command(photos,a,tmp_path/'a'); cb=analysis_command(photos,b,tmp_path/'b')
    for flag in ('--input','--start','--frames','--crop-x','--crop-y','--crop-width','--crop-height','--filter'):
        assert ca[ca.index(flag)+1]==cb[cb.index(flag)+1]
    for region in ((-1,0,2,2),(0,0,1,2),(0,0,True,2),(0,0,2)):
        with pytest.raises(ValueError): analysis_command(photos,a,tmp_path/'a',region)
    with pytest.raises(ValueError,match='native'): with_exposure(['ffmpeg'],tmp_path/'none')


@pytest.mark.parametrize('values', [dict(deflicker_enabled=1), dict(deflicker_strength=float('nan')),
    dict(deflicker_strength=1.1), dict(deflicker_window=4), dict(deflicker_window=True),
    dict(deflicker_region=[0,0,1,20]), dict(deflicker_region=[-1,0,20,20]), dict(deflicker_region=[0,0,True,20])])
def test_invalid_saved_deflicker_settings(values):
    from timelapse_maker.engine import render_settings_from_dict
    with pytest.raises(ValueError): render_settings_from_dict(values)


def test_deflicker_project_versions_presets_and_validation(tmp_path, monkeypatch):
    import json
    from timelapse_maker.engine import render_settings_from_dict
    from timelapse_maker.project import PROJECT_VERSION, Project, SequenceRef, Timing, load_project, save_project
    settings = render_settings_from_dict(dict(deflicker_enabled=True, deflicker_region=[2,3,40,30],
                                             deflicker_strength=.8, deflicker_window=51))
    from timelapse_maker import presets
    monkeypatch.setattr(presets, 'preset_dir', lambda: tmp_path)
    path = presets.save_export_preset('Deflicker', settings)
    loaded_preset = presets.load_export_preset(path.stem, path.parent)
    assert presets.apply_export_preset(settings, loaded_preset) == settings
    ref = SequenceRef(str(tmp_path/'photos'), 'A', '.png', 0, 3)
    project = Project(input_folder=str(tmp_path/'photos'), settings=settings, timings=((ref, Timing.of(settings)),))
    path = tmp_path/'saved.tlmaker'; save_project(project,path)
    loaded = load_project(path)
    assert loaded == project and loaded.settings_for(ref).deflicker_region == (2,3,40,30)
    payload = json.loads(path.read_text()); assert payload['version'] == PROJECT_VERSION
    for version in range(1,6):
        path.write_text(json.dumps({'version':version,'settings':{}}))
        legacy=load_project(path).settings
        assert not legacy.deflicker_enabled and legacy.deflicker_region is None
    payload['timings'][0]['timing']['deflicker_window']=2
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError): load_project(path)


def test_exposure_session_reuses_samples_invalidates_source_and_bounds_graph(tmp_path, native_binary):
    from PIL import Image
    from timelapse_maker.deflicker import ExposureSession, read_graph
    photos=tmp_path/'photos';photos.mkdir()
    for i in range(9): Image.new('RGB',(32,24),(80+i%2*30,)*3).save(photos/f'A{i:03}.png')
    sequence=find_sequences(photos)[0]
    settings=RenderSettings(deflicker_enabled=True,trim_start=1,trim_end=7,deflicker_window=3)
    session=ExposureSession();runner=FFmpegRunner()
    try:
        session.prepare(sequence,settings,tmp_path/'analysis',runner)
        samples=session.analysis.samples; first=session.graph
        assert len(first)==7 and session.index_of(photos/'A001.png')==0
        assert session.index_of(photos/'A000.png') is None
        changed=replace(settings,deflicker_strength=.2,deflicker_window=5)
        session.prepare(sequence,changed,tmp_path/'analysis',runner)
        assert session.analysis.samples==samples and session.graph!=first
        session.prepare(sequence,replace(changed,retime_enabled=True,retime_speed=2,hold_seconds=2),tmp_path/'analysis',runner)
        assert session.analysis.samples==samples
        fallback,output=ffmpeg_command(sequence,tmp_path,replace(changed,deflicker_enabled=False))
        assert '--exposure-file' in native_command(sequence,changed,output,fallback,exposure=session)
        with pytest.raises(ValueError,match='does not match'): native_command(sequence,settings,output,fallback,exposure=session)
        with pytest.raises(ValueError,match='prepared'): native_command(sequence,settings,output,fallback)
        with pytest.raises(ValueError,match='native'): ffmpeg_command(sequence,tmp_path,settings)
        Image.new('RGB',(32,24),(90,)*3).save(photos/'A002.png')
        with pytest.raises(ValueError,match='changed'): session.verify(runner)
        session.prepare(sequence,changed,tmp_path/'analysis',runner)
        assert session.analysis.samples!=samples and not samples.exists()
        samples=session.analysis.samples
        session.prepare(sequence,replace(changed,deflicker_region=(2,2,16,12)),tmp_path/'analysis',runner)
        assert session.analysis.samples!=samples and not samples.exists()
    finally: session.close()
    assert not list((tmp_path/'analysis').iterdir())
    source=samples_file(tmp_path/'long', [(-4+i*.0001,1) for i in range(12000)])
    write_corrections(source,tmp_path/'curve')
    graph=read_graph(source,tmp_path/'curve')
    assert len(graph)==1024 and graph[0][0]==0 and graph[-1][0]==11999




@pytest.mark.parametrize('stops', [-1, -.17, .03125, 1])
def test_correction_preserves_all_16bit_values(native_binary, tmp_path, stops):
    np=pytest.importorskip('numpy')
    ramp=np.arange(65536,dtype=np.uint16).reshape(256,256)
    source=np.stack((ramp,np.flip(ramp,0),np.flip(ramp,1)),axis=-1)
    photo=tmp_path/'A001.png';_profiled_png(photo,source,None)
    curve=tmp_path/'curve';curve.write_bytes(HEADER.pack(b'PTMEXPO1',1,8)+GAIN.pack(stops))
    output=tmp_path/'corrected.png'
    assert FFmpegRunner().run(with_exposure(still_preview_command(photo,output),curve))==0
    v=source.astype('float64')/65535
    linear=np.where(v<=.04045,v/12.92,((v+.055)/1.055)**2.4)
    linear=np.minimum(1,linear*2**stops)
    expected=np.floor(np.where(linear<=.0031308,linear*12.92,1.055*linear**(1/2.4)-.055)*65535+.5).astype('int32')
    actual=pixels(output,256,256)[0].astype('int32')
    assert np.array_equal(actual,expected)


def test_deflicker_keeps_untagged_source_colour_tags(tmp_path,native_binary):
    # Audit finding 4: the deflicker frame swap must not mark untagged sources as managed sRGB.
    import json,subprocess
    image=pytest.importorskip('PIL.Image');folder=tmp_path/'photos';folder.mkdir()
    image.new('RGB',(32,24),(70,100,140)).save(folder/'A001.png')
    sequence=find_sequences(folder)[0];settings=RenderSettings(codec_id='ffv1_mkv')
    curve=tmp_path/'curve';curve.write_bytes(HEADER.pack(b'PTMEXPO1',1,8)+GAIN.pack(0))
    tags={}
    for corrected in (False,True):
        fallback,output=ffmpeg_command(sequence,tmp_path/str(corrected),settings);output.parent.mkdir()
        command=native_command(sequence,settings,output,fallback)
        if corrected: command=with_exposure(command,curve)
        logs=[];assert FFmpegRunner().run(command,on_log=logs.append)==0,logs
        assert 'managed_srgb=0' in ''.join(logs),logs
        stream=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(output)]))['streams'][0]
        tags[corrected]=tuple(stream.get(key) for key in ('color_space','color_primaries','color_transfer'))
    assert tags[True]==tags[False]
