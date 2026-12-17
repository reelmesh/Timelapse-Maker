#!/usr/bin/env python3
"""Supplement: current path, real-stream endurance, GPU memory and cleanup."""
import argparse
import json
from pathlib import Path
import subprocess as sp
import sys
import time
from run import check, measure


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--results',type=Path,required=True)
    parser.add_argument('--queues-only',action='store_true')
    parser.add_argument('--queue-mode',choices=['default','queue-cap','probe-cap','mux-cap'])
    parser.add_argument('--queue-repeats',type=int,default=1)
    args=parser.parse_args()
    if args.queue_repeats<1:parser.error("queue repeats must be positive")
    source_root=args.source.resolve()
    if any(path==source_root or source_root in path.parents for path in [args.work.resolve(),args.results.resolve()]):
        parser.error('work and results paths must be outside the source-photo folder')
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from timelapse_maker.engine import scan_tree, ffmpeg_command, RenderSettings
    seq=next(s for s in scan_tree(args.source) if s.first_number==1290001 and s.frame_count==115)
    work=args.work.resolve()
    results={'runs':[],'gpu_memory':[]}
    def save():args.results.write_text(json.dumps(results,indent=2)+'\n')
    ff=['ffmpeg','-nostdin','-v','error','-y']
    decoder=ff+['-threads','2','-framerate','24','-start_number',seq.first_number,'-i',seq.pattern,
                '-frames:v',115,'-threads','2','-pix_fmt','rgb24','-f','rawvideo','pipe:1']
    if args.queues_only:
        modes=[args.queue_mode] if args.queue_mode else ['default','queue-cap','probe-cap','mux-cap']
        for trial,mode in enumerate(modes*args.queue_repeats):
            dec=decoder.copy();dec[dec.index('error')]='debug'
            native=[work/'cpp','-','-',4592,2584,1920,1080,6,115,0]
            output=work/'queue-probe.mov'
            encoder=ff+['-f','rawvideo','-pixel_format','rgb24','-video_size','1920x1080','-framerate','24','-i','pipe:0',
                        '-frames:v',115,'-c:v','prores_ks','-profile:v','2','-pix_fmt','yuv422p10le','-threads','2',output]
            encoder[encoder.index('error')]='debug'
            if mode!='default':
                for cmd in [dec,encoder]:
                    cmd[1:1]=['-filter_threads','1']
                    index=cmd.index('-i')
                    cmd[index:index]=['-thread_queue_size','1']
            if mode=='mux-cap':
                for cmd in [dec,encoder]:
                    cmd[-1:-1]=['-thread_queue_size','1']
            if mode=='probe-cap':
                for cmd in [dec,encoder]:
                    index=cmd.index('-i')
                    cmd[index:index]=['-probesize','32','-analyzeduration','1','-fpsprobesize','0']
            result=measure([dec,native,encoder],work,f'queue-probe/{mode}/trial{trial}')
            probe=json.loads(check(['ffprobe','-v','error','-show_entries','stream=width,height,nb_frames','-of','json',output]))['streams'][0]
            assert (probe['width'],probe['height'],int(probe['nb_frames']))==(1920,1080,115)
            result['probe']=probe;results['runs'].append(result);output.unlink();save()
        return
    for repeat in range(3):
        results['runs'].append(measure([decoder],work,f'decode-only/r{repeat}'))
        # Current application command; different effect, hence contextual baseline only.
        command,output=ffmpeg_command(seq,work,RenderSettings(codec_id='prores_mov',scale='custom',
            custom_width=1920,custom_height=1080,output_basename='current-baseline',
            crop_enabled=True,crop_x=230,crop_y=129,crop_width=4132,crop_height=2326))
        command[1:1]=['-nostdin','-v','error']
        result=measure([command],work,f'current-export/r{repeat}')
        probe=json.loads(check(['ffprobe','-v','error','-show_entries','stream=width,height,nb_frames','-of','json',output]))['streams'][0]
        assert (probe['width'],probe['height'],int(probe['nb_frames']))==(1920,1080,115),probe
        result['probe']=probe
        results['runs'].append(result); output.unlink(); save()
    # Isolate automatic filter-thread buffering from language choice.
    capped=decoder.copy(); capped[1:1]=['-filter_threads','1']
    for repeat in range(3):
        for gpu in [0,1]:
            output=work/'capped-export.mov'
            native=[work/'cpp','-','-',4592,2584,1920,1080,6,115,gpu]
            encoder=ff+['-filter_threads','1','-f','rawvideo','-pixel_format','rgb24','-video_size','1920x1080',
                        '-framerate','24','-i','pipe:0','-frames:v',115,'-c:v','prores_ks','-profile:v','2',
                        '-pix_fmt','yuv422p10le','-threads','2',output]
            result=measure([capped,native,encoder],work,f'capped-filters/cpp/gpu{gpu}/r{repeat}')
            probe=json.loads(check(['ffprobe','-v','error','-show_entries','stream=width,height,nb_frames','-of','json',output]))['streams'][0]
            assert (probe['width'],probe['height'],int(probe['nb_frames']))==(1920,1080,115)
            result['gpu']=gpu;result['repeat']=repeat;result['probe']=probe
            results['runs'].append(result);output.unlink();save()
    for lang in ['cpp','rust']:
        longer=capped.copy()
        longer[longer.index('-i'):longer.index('-i')]=['-stream_loop','9']
        longer[longer.index('-frames:v')+1]=1150
        native=[work/lang,'-','none',4592,2584,1920,1080,6,1150,1]
        result=measure([longer,native],work,f'real-stream-1150/{lang}')
        assert len(result['frame_ms'])==1150
        results['runs'].append(result);save()
    for lang in ['cpp','rust']:
        command=[work/lang,work/'derived-8k.rgb','none',7680,4320,3840,2160,1,100000,1]
        log=work/f'vram-{lang}.log'
        with log.open('wb') as stderr:
            process=sp.Popen([str(x) for x in command],stdout=sp.DEVNULL,stderr=stderr)
            samples=[];start=time.monotonic()
            try:
                while time.monotonic()-start<5 and process.poll() is None:
                    text=check(['nvidia-smi','--query-compute-apps=pid,used_gpu_memory','--format=csv,noheader,nounits']).decode()
                    for line in text.splitlines():
                        fields=[x.strip() for x in line.split(',')]
                        if fields[0]==str(process.pid):samples.append(int(fields[1]))
                    time.sleep(.1)
                assert process.poll() is None,'GPU worker exited early'
                assert samples,'No process GPU memory telemetry'
                stop=time.monotonic();process.terminate();process.wait(timeout=2)
                termination_ms=(time.monotonic()-stop)*1000
                deadline=time.monotonic()+2
                while True:
                    remaining=check(['nvidia-smi','--query-compute-apps=pid','--format=csv,noheader,nounits']).decode().splitlines()
                    if str(process.pid) not in [s.strip() for s in remaining]:break
                    assert time.monotonic()<deadline,'GPU allocation not released after process exit'
                    time.sleep(.05)
                results['gpu_memory'].append(dict(language=lang,peak_process_vram_mib=max(samples),min_process_vram_mib=min(samples),
                    termination_ms=termination_ms,release_confirmed=True,sample_count=len(samples)))
                save()
            finally:
                if process.poll() is None:process.kill()
                process.wait()
    print('Diagnostics passed.',flush=True)


if __name__=='__main__':main()
