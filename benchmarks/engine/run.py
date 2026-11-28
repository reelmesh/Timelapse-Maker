#!/usr/bin/env python3
"""Reproducible comparison; writes generated media only inside --work."""
import argparse
from datetime import date
import json
import os
from pathlib import Path
import platform
import subprocess as sp
import sys
import tempfile
import time

import numpy as np
import psutil


def check(command):
    return sp.run([str(v) for v in command], check=True, capture_output=True).stdout


def measure(commands, work, label, cancel_after=None):
    processes, logs, samples = [], [], []
    started = time.monotonic()
    previous = None
    process_peaks = []
    try:
        for command in commands:
            log = tempfile.TemporaryFile()
            logs.append(log)
            process = sp.Popen([str(v) for v in command], stdin=previous,
                               stdout=sp.PIPE if len(processes) < len(commands)-1 else sp.DEVNULL,
                               stderr=log)
            if previous is not None:
                previous.close()
            previous = process.stdout
            processes.append(process)
            process_peaks.append(0)
        stop_started = None
        while any(p.poll() is None for p in processes):
            rss = 0
            for index, p in enumerate(processes):
                try:
                    current = psutil.Process(p.pid).memory_info().rss
                    rss += current
                    process_peaks[index] = max(process_peaks[index], current/1024**2)
                except psutil.NoSuchProcess:
                    pass
            samples.append([time.monotonic()-started, rss/1024**2])
            if cancel_after and time.monotonic()-started >= cancel_after and stop_started is None:
                stop_started = time.monotonic()
                for p in processes:
                    if p.poll() is None:
                        p.terminate()
            if time.monotonic()-started > (cancel_after+5 if cancel_after else 600):
                raise TimeoutError(label)
            time.sleep(.01)
        elapsed = time.monotonic()-started
        texts = []
        for log in logs:
            log.seek(0)
            texts.append(log.read().decode(errors='replace'))
        if not cancel_after and any(p.returncode for p in processes):
            raise RuntimeError(f'{label}: {[p.returncode for p in processes]}\n'+ '\n'.join(texts))
        durations = []
        for text in texts:
            for line in text.splitlines():
                if line.startswith('BENCH '):
                    durations = json.loads(line[6:])
        result = dict(label=label, wall_seconds=elapsed,
                      peak_rss_mib=max((s[1] for s in samples), default=0),
                      returncodes=[p.returncode for p in processes],
                      process_peak_rss_mib=process_peaks,
                      stream_probe_log=[line for text in texts for line in text.splitlines() if 'avformat_find_stream_info' in line],
                      frame_ms=durations,
                      rss_first_quarter_mib=max((r for t,r in samples if elapsed*.1<t<elapsed*.25),default=0),
                      rss_last_quarter_mib=max((r for t,r in samples if elapsed*.75<t<elapsed*.95),default=0))
        if stop_started:
            result['termination_ms']=(time.monotonic()-stop_started)*1000
        print(label, f'{elapsed:.2f}s', f'{result["peak_rss_mib"]:.1f}MiB', flush=True)
        return result
    finally:
        for p in processes:
            if p.poll() is None:
                p.kill()
            p.wait()
        for log in logs:
            log.close()


def reference(source, sw, sh, dw, dh):
    # An independent vectorized reference checks a deterministic spread of pixels.
    rng=np.random.default_rng(20261125)
    x=np.concatenate(([0,dw-1,0,dw-1,dw//2],rng.integers(0,dw,4096))).astype(np.int32)
    y=np.concatenate(([0,0,dh-1,dh-1,dh//2],rng.integers(0,dh,4096))).astype(np.int32)
    nx=(x.astype(np.float32)+np.float32(.5))/np.float32(dw)*np.float32(2)-np.float32(1)
    ny=(y.astype(np.float32)+np.float32(.5))/np.float32(dh)*np.float32(2)-np.float32(1)
    radial=np.float32(1)+np.float32(.025)*(nx*nx+ny*ny)
    fx=np.clip((nx*radial*np.float32(.45)+np.float32(.5))*np.float32(sw)-np.float32(.5),0,sw-2)
    fy=np.clip((ny*radial*np.float32(.45)+np.float32(.5))*np.float32(sh)-np.float32(.5),0,sh-2)
    ix=fx.astype(np.int32); iy=fy.astype(np.int32)
    ax=(fx-ix.astype(np.float32))[:,None]; ay=(fy-iy.astype(np.float32))[:,None]
    image=np.memmap(source,dtype=np.uint8,mode='r',shape=(sh,sw,3))
    upper=image[iy,ix].astype(np.float32)*(1-ax)+image[iy,ix+1].astype(np.float32)*ax
    lower=image[iy+1,ix].astype(np.float32)*(1-ax)+image[iy+1,ix+1].astype(np.float32)*ax
    expected=(upper*(1-ay)+lower*ay+.5).astype(np.uint8)
    return x,y,expected


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--results',type=Path,required=True)
    parser.add_argument('--gpu',action='store_true')
    args=parser.parse_args()
    source_root=args.source.resolve()
    if any(path==source_root or source_root in path.parents for path in [args.work.resolve(),args.results.resolve()]):
        parser.error('work and results paths must be outside the source-photo folder')
    work=args.work.resolve(); work.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from timelapse_maker.engine import scan_tree
    sequences=scan_tree(args.source)
    seq=next(s for s in sequences if s.first_number==1290001 and s.frame_count==115)
    ff=['ffmpeg','-v','error','-nostdin','-y']
    first=seq.frames[0]
    dimensions=json.loads(check(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height','-of','json',first]))['streams'][0]
    sw,sh=dimensions['width'],dimensions['height']
    raw=work/'source.rgb'; large=work/'derived-8k.rgb'
    check(ff+['-threads','1','-i',first,'-frames:v','1','-pix_fmt','rgb24','-f','rawvideo',raw])
    check(ff+['-threads','1','-i',first,'-frames:v','1','-vf','scale=7680:4320:flags=lanczos','-threads','1','-pix_fmt','rgb24','-f','rawvideo',large])
    results={'date':date.today().isoformat(),'host':platform.platform(),'cpu':platform.processor(),
             'logical_cpus':os.cpu_count(),'physical_cpus':psutil.cpu_count(logical=False),
             'ram_mib':psutil.virtual_memory().total/1024**2,
             'inventory_sequences':len(sequences),'inventory_frames':sum(s.frame_count for s in sequences),
             'source_dimensions':[sw,sh],'sequence_frames':seq.frame_count,
             'ffmpeg':check(['ffmpeg','-version']).decode().splitlines()[0],
             'runs':[],'accuracy':[],'input_validation':[]}
    if args.gpu:
        results['gpu']=check(['nvidia-smi','--query-gpu=name,driver_version,memory.total,memory.used','--format=csv,noheader']).decode().strip()
    def save():
        args.results.write_text(json.dumps(results,indent=2)+'\n')
    def command(lang,source,dims,workers=6,frames=24,gpu=0,output='none'):
        return [work/lang,source,output,*dims,workers,frames,gpu]
    workloads=[('12mp-1080p',raw,(sw,sh,1920,1080)),('derived-8k-4k',large,(7680,4320,3840,2160))]
    for name,source,dims in workloads:
        x,y,expected=reference(source,*dims)
        baseline=None
        for lang,gpu in [('cpp',0),('rust',0)]+([('cpp',1),('rust',1)] if args.gpu else []):
            output=work/f'{lang}-{gpu}.rgb'
            check(command(lang,source,dims,frames=1,gpu=gpu,output=output))
            actual=np.fromfile(output,dtype=np.uint8).reshape(dims[3],dims[2],3)
            error=np.abs(actual[y,x].astype(np.int16)-expected.astype(np.int16))
            assert error.max()<=1,(name,lang,gpu,int(error.max()))
            if baseline is None: baseline=actual.copy()
            difference=np.abs(actual.astype(np.int16)-baseline.astype(np.int16))
            assert difference.max()<=1,(name,lang,gpu,int(difference.max()))
            results['accuracy'].append(dict(workload=name,language=lang,gpu=gpu,reference_max_error=int(error.max()),
                                           cpp_full_image_max_error=int(difference.max()),differing_channels=int(np.count_nonzero(difference))))
        for repeat in range(3):
            order=['cpp','rust'] if repeat%2==0 else ['rust','cpp']
            for workers,gpu in [(1,0),(6,0),(12,0)]+([(1,1)] if args.gpu else []):
                for lang in order:
                    result=measure([command(lang,source,dims,workers=workers,gpu=gpu)],work,f'{name}/{lang}/w{workers}/gpu{gpu}/r{repeat}')
                    result.update(workload=name,language=lang,workers=workers,gpu=gpu,repeat=repeat,kind='cached-transform')
                    results['runs'].append(result); save()
    for lang in ['cpp','rust']:
        for invalid in [command(lang,raw,(0,sh,1920,1080)),command(lang,'/dev/null',(sw,sh,1920,1080))]:
            attempt=sp.run([str(x) for x in invalid],capture_output=True)
            assert attempt.returncode!=0
            results['input_validation'].append(dict(language=lang,returncode=attempt.returncode,error=attempt.stderr.decode().strip()))
    # Real sequential decode -> transform -> ProRes. Pipes enforce backpressure.
    for repeat in range(3):
        for gpu in ([0,1] if args.gpu else [0]):
            for lang in (['cpp','rust'] if repeat%2==0 else ['rust','cpp']):
                output=work/f'export-{lang}-{gpu}.mov'
                decoder=ff+['-threads','2','-framerate','24','-start_number',seq.first_number,'-i',seq.pattern,
                            '-frames:v',seq.frame_count,'-threads','2','-pix_fmt','rgb24','-f','rawvideo','pipe:1']
                encoder=ff+['-f','rawvideo','-pixel_format','rgb24','-video_size','1920x1080','-framerate','24','-i','pipe:0',
                            '-frames:v',seq.frame_count,'-c:v','prores_ks','-profile:v','2','-pix_fmt','yuv422p10le','-threads','2',output]
                result=measure([decoder,command(lang,'-',(sw,sh,1920,1080),frames=seq.frame_count,gpu=gpu,output='-'),encoder],
                               work,f'export/{lang}/gpu{gpu}/r{repeat}')
                probe=json.loads(check(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height,nb_frames','-of','json',output]))['streams'][0]
                assert (probe['width'],probe['height'],int(probe['nb_frames']))==(1920,1080,seq.frame_count)
                result.update(kind='export',language=lang,gpu=gpu,repeat=repeat,output_bytes=output.stat().st_size,probe=probe)
                results['runs'].append(result); save()
                output.unlink()
    # Longer cached run isolates buffer residency from file-cache growth.
    for lang in ['cpp','rust']:
        result=measure([command(lang,raw,(sw,sh,1920,1080),frames=1000)],work,f'endurance/{lang}')
        result.update(kind='endurance',language=lang); results['runs'].append(result); save()
        result=measure([command(lang,raw,(sw,sh,1920,1080),frames=100000,gpu=int(args.gpu))],work,f'termination/{lang}',cancel_after=2)
        assert result['termination_ms']<2000
        result.update(kind='termination',language=lang); results['runs'].append(result); save()
    # The current preview's actual decoder; these are warm-cache decode latencies, not UI seek timings.
    import gi
    gi.require_version('GdkPixbuf','2.0')
    from gi.repository import GdkPixbuf
    for mode in ['full','proxy-sized']:
        durations=[]
        for index in np.linspace(0,seq.frame_count-1,20,dtype=int):
            start=time.perf_counter()
            path=str(seq.frames[index])
            pix=GdkPixbuf.Pixbuf.new_from_file(path) if mode=='full' else GdkPixbuf.Pixbuf.new_from_file_at_scale(path,960,540,True)
            durations.append((time.perf_counter()-start)*1000)
            del pix
        results.setdefault('preview_decode',{})[mode]=durations
    save()
    print('All accuracy, input validation, export frame-count and termination checks passed.',flush=True)


if __name__=='__main__':
    main()
