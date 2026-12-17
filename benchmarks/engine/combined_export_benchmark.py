"""Long combined ProRes qualification; launch only inside the existing resource guards."""
from collections import deque
from dataclasses import asdict, replace
from fractions import Fraction
from pathlib import Path
import argparse
import hashlib
import json
import os
import signal
import subprocess
import tempfile
import time

from gui_catalog_benchmark import inventory
from prepared_playback_benchmark import charged_memory


def frame_hashes(path, *, decode=False):
    """Bounded hashes of packets or decoded 10-bit samples; no pixel arrays in Python."""
    codec = ['-pix_fmt', 'yuv422p10le', '-c:v', 'rawvideo', '-threads', '2'] if decode else ['-c', 'copy']
    result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-threads', '2', '-i', str(path), '-map', '0:v:0',
                             *codec, '-frames:v', '20001', '-f', 'framemd5', 'pipe:1'], capture_output=True, text=True,
                            check=True, timeout=180)
    assert not result.stderr, result.stderr
    rows = [line.split(',') for line in result.stdout.splitlines() if line and not line.startswith('#')]
    assert 0 < len(rows) <= 20000
    return [row[-1].strip() for row in rows]


def verify_decode(path, expected, fps):
    """Stream decoded frame timestamps and check every frame, including both sides of the join."""
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(['ffprobe', '-v', 'error', '-threads', '2', '-select_streams', 'v:0',
                                    '-show_entries', 'frame=best_effort_timestamp_time', '-of', 'csv=p=0',
                                    str(path)], stdout=subprocess.PIPE, stderr=errors, text=True)
        try:
            count = 0
            for line in process.stdout:
                assert abs(float(line.strip()) - count/fps) <= .000001, (count, line)
                count += 1
                assert count <= expected
            assert process.wait(timeout=10) == 0
            errors.seek(0); assert not errors.read(8192)
            assert count == expected, (count, expected)
            return count
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=('cpu', 'cuda'), required=True)
    parser.add_argument('--baseline-output', type=Path, help='Retained previous-renderer output for exact decoded-pixel comparison')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    assert source != output and source not in output.parents and output not in source.parents
    assert os.environ['TIMELAPSE_MEMORY_MIB'] == '2048'
    assert os.environ['TIMELAPSE_BACKEND'] == args.backend
    from timelapse_maker import combined
    from timelapse_maker._storage import atomic_write_text
    from timelapse_maker.combined import render_combined, combined_path
    from timelapse_maker.deflicker import ExposureSession
    from timelapse_maker.engine import scan_tree, RenderSettings, TimingMap
    from timelapse_maker.native import native_command
    from timelapse_maker.project import Project, SequenceRef, Crop, Timing, save_project, load_project
    from timelapse_maker.runner import FFmpegRunner
    from PIL import Image
    assert combined.__file__.startswith('/app/'), combined.__file__
    group = next(line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::/'))
    scope = Path('/sys/fs/cgroup')/group.lstrip('/')
    limits = {key:(scope/key).read_text().strip() for key in ('memory.high','memory.max','memory.swap.max','memory.oom.group')}
    assert limits == dict(zip(limits, ('1342177280','2147483648','0','1'))), limits
    output.mkdir(parents=True, exist_ok=False)
    before = inventory(source)
    clips = sorted(scan_tree(source), key=lambda s:s.frame_count, reverse=True)[:2]
    assert len(clips)==2 and all(900 <= s.frame_count <= 1000 for s in clips), [s.frame_count for s in clips]
    crops = []
    for index, clip in enumerate(clips):
        with Image.open(clip.frames[0]) as image: width,height = image.size
        assert (width,height) == (4592,2584), (width,height)
        crops.append((SequenceRef.of(clip), Crop(True, (width-4096)//2+index*16, (height-2304)//2, 4096,2304)))
    settings = RenderSettings(codec_id='prores_mov',scale='4k',output_basename='Long combined qualification')
    project = Project(input_folder=str(source),output_folder=str(output),settings=settings,combine_sequences=True,
        selected_sequences=tuple(SequenceRef.of(s) for s in reversed(clips)),crops=tuple(crops),
        timings=tuple((SequenceRef.of(s),Timing(trim_start=2 if i==0 else 1, trim_end=s.frame_count-3 if i==0 else s.frame_count-2,
            retime_enabled=True,retime_speed=1.25 if i==0 else .9,hold_seconds=(4 if i==0 else 3)/24,
            deflicker_enabled=True,deflicker_strength=.6 if i==0 else .5,deflicker_window=31 if i==0 else 25)) for i,s in enumerate(clips)))
    save_project(project,output/'qualification.tlmaker');project=load_project(output/'qualification.tlmaker')
    ordered = project.ordered_sequences(clips)
    maps = [TimingMap(project.settings_for(SequenceRef.of(s)),s.frame_count) for s in ordered]
    expected = sum(m.output_frames for m in maps)
    if args.baseline_output is not None:
        baseline=load_project(args.baseline_output.parent/'qualification.tlmaker')
        assert replace(baseline,output_folder=project.output_folder)==project, 'Previous project settings differ'
        previous_report=json.loads((args.baseline_output.parent/'results.json').read_text())
        assert previous_report['completed'] and previous_report['backend']==args.backend
        assert previous_report['expected_output_frames']==expected
        with args.baseline_output.open('rb') as f:
            assert hashlib.file_digest(f,'sha256').hexdigest()==previous_report['output_sha256'], 'Previous output changed'
    started=time.monotonic();events=[];logs=deque(maxlen=100);phase='starting';last_key=None;last_frame=-100
    report = dict(backend=args.backend,completed=False,source_inventory_before=before,limits=limits,
                  source_sequences=[asdict(SequenceRef.of(s))|dict(frames=s.frame_count) for s in ordered],
                  expected_output_frames=expected,clip_output_frames=[m.output_frames for m in maps],
                  trimmed_input_frames=sum(m.trimmed_count for m in maps),events=events,references=[])
    def emit(event, **fields):
        row=dict(event=event,phase=phase,seconds=time.monotonic()-started,monotonic=time.monotonic(),**fields)
        row['memory']=charged_memory(scope,int((scope/'memory.current').read_text()),int((scope/'memory.peak').read_text()))
        assert len(events)<512
        events.append(row)
        atomic_write_text(output/'status.json',json.dumps(row))
        print(json.dumps({k:v for k,v in row.items() if k!='memory'}),flush=True)
    def status(stage,name,frame=0,total=None):
        nonlocal last_key,last_frame
        key=(phase,stage,name)
        if key!=last_key or frame-last_frame>=100 or (total and frame==total):
            emit('progress',stage=stage,name=name,frame=frame,total=total)
            last_key,last_frame=key,frame
    def log(text):
        logs.append(text)
        if text.startswith('Processing sequence '):emit('sequence',message=text)
    def interrupted(signum,_frame):raise RuntimeError(f'Interrupted by signal {signum}')
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    runner=FFmpegRunner();exposure=None
    try:
        phase='combined';emit('start',expected_frames=expected)
        begin=time.monotonic()
        assert render_combined(project,clips,output,runner,output/'cache',status=status,log=log)==0,list(logs)
        report['combined_render_seconds']=time.monotonic()-begin
        path=combined_path(project,output)
        assert not list(output.glob('.ptm-job-*')) and not list((output/'cache').iterdir())
        emit('render_complete',bytes=path.stat().st_size)
        combined_hashes=frame_hashes(path);assert len(combined_hashes)==expected
        phase='combined_decode';emit('start')
        report['decoded_frames']=verify_decode(path,expected,settings.output_fps)
        stream=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(path)],timeout=30))['streams'][0]
        assert (stream['codec_name'],stream['profile'],stream['pix_fmt'],stream['width'],stream['height'])==('prores','HQ','yuv422p10le',3840,2160)
        assert Fraction(stream['r_frame_rate'])==24
        color = {'color_primaries':'bt709','color_transfer':'iec61966-2-1','color_space':'bt709',
                 'color_range':'tv','sample_aspect_ratio':'1:1'}
        assert all(stream.get(key)==value for key,value in color.items()), stream
        report['stream']=stream;report['output_bytes']=path.stat().st_size
        with path.open('rb') as f:report['output_sha256']=hashlib.file_digest(f,'sha256').hexdigest()
        (output/'combined-frame-hashes.json').write_text(json.dumps(combined_hashes))
        offset=0
        for index,(clip,timing) in enumerate(zip(ordered,maps)):
            phase=f'reference_{index+1}';emit('start')
            clip_settings=project.settings_for(SequenceRef.of(clip));exposure=ExposureSession();runner=FFmpegRunner();begin=time.monotonic()
            try:
                exposure.prepare(clip,clip_settings,output/'cache',runner,lambda f,t:status('Analyzing',clip.frames[0].stem,f,t))
                exposure.verify(runner)
                reference=output/f'reference-{index+1}.mov'
                command=native_command(clip,clip_settings,reference,[],exposure=exposure)
                assert runner.run(command,timing.trimmed_count,lambda f,t:status('Rendering',reference.name,f,t),log)==0,list(logs)
            finally:
                exposure.close();exposure=None
            hashes=frame_hashes(reference)
            assert len(hashes)==timing.output_frames
            matches=hashes==combined_hashes[offset:offset+len(hashes)]
            assert matches, f'Encoded frame mismatch in clip {index+1}'
            reference_stream=json.loads(subprocess.check_output(
                ['ffprobe','-v','error','-show_streams','-of','json',str(reference)],timeout=30))['streams'][0]
            metadata_keys=(*color,'codec_name','profile','pix_fmt','width','height','bits_per_raw_sample','r_frame_rate')
            assert all(reference_stream.get(key)==stream.get(key) for key in metadata_keys), reference_stream
            report['references'].append(dict(clip=index+1,output_frames=len(hashes),all_encoded_frames_identical=matches,
                seconds=time.monotonic()-begin,bytes=reference.stat().st_size,
                delivery_metadata={key:reference_stream.get(key) for key in metadata_keys},
                hashes_sha256=hashlib.sha256(json.dumps(hashes).encode()).hexdigest()))
            offset+=len(hashes);emit('reference_verified',frames=len(hashes),offset=offset)
        assert offset==expected
        if args.baseline_output is not None:
            phase='baseline_pixels';emit('start')
            actual=frame_hashes(path,decode=True);previous=frame_hashes(args.baseline_output,decode=True)
            assert len(actual)==expected and actual==previous, 'Decoded pixels differ from the previous renderer'
            report['previous_renderer_comparison']=dict(path=str(args.baseline_output.resolve()),frames=len(actual),
                all_decoded_pixels_identical=True,decoded_hashes_sha256=hashlib.sha256(json.dumps(actual).encode()).hexdigest())
            emit('baseline_verified',frames=len(actual))
        assert not list(output.glob('.ptm-job-*')) and not list((output/'cache').iterdir())
        report['source_inventory_after']=inventory(source);assert report['source_inventory_after']==before
        report['completed']=True;phase='complete';emit('complete',matched_frames=expected)
    finally:
        runner.cancel()
        if exposure is not None:exposure.close()
        report['seconds']=time.monotonic()-started
        report['logs']=list(logs)
        atomic_write_text(output/'results.json',json.dumps(report,indent=2))
    assert report['completed']


if __name__=='__main__':main()
