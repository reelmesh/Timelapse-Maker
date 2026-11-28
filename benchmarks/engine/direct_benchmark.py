#!/usr/bin/env python3
"""Compare direct FFmpeg integration with the equivalent bounded CLI pipeline."""
import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile
import numpy as np
from run import check, measure


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--app',type=Path,required=True)
    p.add_argument('--previous-build',type=Path,required=True)
    p.add_argument('--work',type=Path,required=True)
    p.add_argument('--results',type=Path,required=True)
    p.add_argument('--continue-validation',action='store_true')
    args=p.parse_args()
    root=args.source.resolve(); work=args.work.resolve();app=args.app.resolve()
    if any(path==root or root in path.parents for path in [work,args.results.resolve()]):
        p.error('work and results must be outside source photographs')
    work.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from timelapse_maker.engine import scan_tree
    seq=next(s for s in scan_tree(root) if s.first_number==1290001 and s.frame_count==115)
    binary=app/'bin/ptm-direct'
    ff=['ffmpeg','-v','error','-nostdin','-y']
    env=os.environ.copy();env['PATH']='/nonexistent'
    def direct(output,count=115,binary=binary):return [binary,seq.pattern,seq.first_number,seq.frame_count,count,output,6]
    def verify(output,frames):
        info=json.loads(check(['ffprobe','-v','error','-select_streams','v:0','-show_entries',
                              'stream=width,height,nb_frames,pix_fmt,r_frame_rate','-of','json',output]))['streams'][0]
        assert (info['width'],info['height'],int(info['nb_frames']),info['pix_fmt'],info['r_frame_rate'])==(1920,1080,frames,'yuv422p10le','24/1'),info
        return info
    def hashes(output):
        text=check(ff+['-i',output,'-map','0:v:0','-f','framemd5','-']).decode()
        return [line.rsplit(',',1)[1].strip() for line in text.splitlines() if not line.startswith('#')]
    result={'date':date.today().isoformat(),'runs':[],'checks':{},'libraries':{},
            'capabilities':check([binary,'--capabilities']).decode().splitlines(),
            'ldd':check(['ldd',binary]).decode().splitlines()}
    for path in (app/'lib').iterdir():
        result['libraries'][path.name]={'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'bytes':path.stat().st_size}
    def save():args.results.write_text(json.dumps(result,indent=2)+'\n')
    if args.continue_validation:result=json.loads(args.results.read_text())
    if not args.continue_validation:
        raw=work/'input.rgb';ref=work/'reference.rgb';actual=work/'actual.rgb';smoke=work/'smoke.mov'
        check(ff+['-threads','2','-i',seq.frames[0],'-frames:v','1','-threads','2','-pix_fmt','rgb24','-f','rawvideo',raw])
        check([args.previous_build/'cpp',raw,ref,4592,2584,1920,1080,6,1,0])
        # No ffmpeg executable is reachable for the direct render.
        run=sp.run([str(x) for x in direct(smoke,1)+[actual]],env=env,capture_output=True,check=True)
        verify(smoke,1)
        error=np.abs(np.fromfile(ref,dtype=np.uint8).astype(np.int16)-np.fromfile(actual,dtype=np.uint8).astype(np.int16))
        result['checks']['rgb_max_error']=int(error.max())
        result['checks']['rgb_differing_channels']=int(np.count_nonzero(error))
        assert error.max()==0,'direct decode/transform differs from CLI reference'
        result['checks']['render_with_empty_path']=True;smoke.unlink();save()
        reference_hashes=None
        for trial in range(3):
            for mode in (['direct','cli'] if trial%2==0 else ['cli','direct']):
                output=work/f'{mode}-{trial}.mov'
                if mode=='direct':commands=[direct(output)]
                else:
                    decoder=ff+['-filter_threads','1','-threads','2','-framerate','24','-start_number',seq.first_number,
                                '-thread_queue_size','1','-i',seq.pattern,'-frames:v',115,'-threads','2',
                                '-pix_fmt','rgb24','-f','rawvideo','-thread_queue_size','1','pipe:1']
                    native=[args.previous_build/'cpp','-','-',4592,2584,1920,1080,6,115,0]
                    encoder=ff+['-filter_threads','1','-f','rawvideo','-pixel_format','rgb24','-video_size','1920x1080',
                                '-framerate','24','-thread_queue_size','1','-i','pipe:0','-frames:v',115,'-c:v','prores_ks',
                                '-profile:v','2','-pix_fmt','yuv422p10le','-threads','2','-thread_queue_size','1',output]
                    commands=[decoder,native,encoder]
                r=measure(commands,work,f'{mode}/r{trial}');r['mode']=mode;r['trial']=trial
                r['probe']=verify(output,115)
                decoded=hashes(output);assert len(decoded)==115
                if reference_hashes is None:reference_hashes=decoded
                assert decoded==reference_hashes,'decoded exports differ between implementations/trials'
                r['decoded_frame_hashes_match']=True;r['output_bytes']=output.stat().st_size
                result['runs'].append(r);output.unlink();save()
    if not any(r.get('mode')=='endurance' for r in result['runs']):
        output=work/'endurance.mov'
        r=measure([direct(output,1150)],work,'direct/endurance1150');r['mode']='endurance';r['probe']=verify(output,1150)
        result['runs'].append(r);output.unlink();save()
    for iteration in range(3):
        if any(r["label"]==f"direct/cooperative-cancel{iteration}" for r in result["runs"]):continue
        output=work/f'cancel-{iteration}.mov'
        r=measure([direct(output,10000)],work,f'direct/cooperative-cancel{iteration}',cancel_after=1)
        assert r['returncodes']==[130] and r['termination_ms']<2000,r
        assert not output.exists() and not Path(str(output)+'.partial.mov').exists()
        r['mode']='cancellation';r['partial_removed']=True;result['runs'].append(r);save()
    # Fail before overwriting an existing destination; fail cleanly on missing/corrupt inputs.
    protected=work/'protected.mov';protected.write_bytes(b'preserve me')
    run=sp.run([str(x) for x in direct(protected,1)],capture_output=True)
    assert run.returncode!=0 and protected.read_bytes()==b'preserve me'
    result['checks']['existing_output_preserved']=True
    bad=work/'bad0001.JPG';bad.write_bytes(b'not a JPEG')
    for pattern in [work/'missing%04d.JPG',work/'bad%04d.JPG']:
        target=work/'invalid.mov'
        run=sp.run([str(x) for x in [binary,pattern,1,1,1,target,1]],capture_output=True)
        assert run.returncode!=0 and not target.exists() and not Path(str(target)+'.partial.mov').exists()
    result['checks']['missing_and_corrupt_input_rejected']=True
    # Relative library lookup survives moving the application directory.
    with tempfile.TemporaryDirectory(prefix='relocated-',dir=work) as relocated:
        moved=Path(relocated)/'app';shutil.copytree(app,moved)
        target=work/'relocated.mov'
        sp.run([str(x) for x in direct(target,1,binary=moved/'bin/ptm-direct')],env=env,capture_output=True,check=True)
        verify(target,1);target.unlink()
    result['checks']['relocated_bundle_empty_path']=True;save()
    print('Direct-library equivalence, endurance, cancellation, relocation and failure checks passed.',flush=True)


if __name__=='__main__':main()
