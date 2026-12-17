"""Guarded host playback-cache qualification with one reusable GPU worker and forced eviction."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import time

from gui_catalog_benchmark import inventory


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--seconds',type=int,default=120)
    args=parser.parse_args()
    assert 10<=args.seconds<=300
    source, output=args.source.resolve(),args.output.resolve()
    assert source!=output and source not in output.parents and output not in source.parents
    output.mkdir(parents=True,exist_ok=False)
    # This script is intentionally NVIDIA-host-only until AMD/Flatpak qualification.
    assert os.environ.get('TIMELAPSE_PREVIEW_BACKEND')=='cuda'
    assert os.environ.get('TIMELAPSE_MEMORY_MIB')=='2048'
    group=next(x[3:] for x in Path('/proc/self/cgroup').read_text().splitlines() if x.startswith('0::'))
    assert (Path('/sys/fs/cgroup')/group.lstrip('/')/'memory.max').read_text().strip()=='2147483648'
    from timelapse_maker import playback
    from timelapse_maker.deflicker import ExposureSession
    from timelapse_maker.engine import RenderSettings, scan_tree
    from timelapse_maker.runner import FFmpegRunner, playback_runner
    playback.CACHE_MAX_BYTES=128*1024**2
    before=inventory(source)
    sequence=next(s for s in scan_tree(source) if s.frame_count==115 and s.first_number==1290001)
    settings=RenderSettings(deflicker_enabled=True,deflicker_region=(64,864,230,400),deflicker_strength=.6,deflicker_window=31)
    exposure=ExposureSession(); session=None; rows=[]; groups=[]; reference={}; worker_pids=set(); max_disk=0
    started=time.monotonic()
    try:
        exposure.prepare(sequence,settings,output/'analysis',FFmpegRunner())
        analysis_seconds=time.monotonic()-started
        begin=time.monotonic();runner=playback_runner()
        session=playback.prepare_playback(sequence,output/'cache',runner,exposure=exposure)
        initial_seconds=time.monotonic()-begin
        begin=time.monotonic(); due=begin; count=0
        while time.monotonic()-begin<args.seconds:
            index=count%sequence.frame_count
            delay=due-time.monotonic()
            if delay>0: time.sleep(delay)
            read_start=time.monotonic(); data=session.read(index); now=time.monotonic()
            digest=hashlib.sha256(data).hexdigest()
            if index not in reference: reference[index]=digest
            assert reference[index]==digest, (count,index)
            del data
            worker_pids.add(session._worker.process.pid)
            rows.append({'seconds':now-begin,'frame':index,'read_seconds':now-read_start})
            if count%24==0:
                pid=session._worker.process.pid
                cg=next(x[3:] for x in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
                path=Path('/sys/fs/cgroup')/cg.lstrip('/')
                limits={key:(path/key).read_text().strip() for key in ('memory.max','memory.swap.max','memory.oom.group')}
                assert limits=={'memory.max':'2147483648','memory.swap.max':'0','memory.oom.group':'1'},limits
                events=dict(line.split() for line in (path/'memory.events').read_text().splitlines())
                assert all(int(events[k])==0 for k in ('max','oom','oom_kill'))
                assert int((path/'memory.swap.current').read_text())==0
                groups.append({'seconds':now-begin,'current_mib':int((path/'memory.current').read_text())/1024**2,
                               'peak_mib':int((path/'memory.peak').read_text())/1024**2,'limits':limits,'events':events})
                disk=sum(p.stat().st_size for p in (output/'cache').rglob('*') if p.is_file())
                max_disk=max(max_disk,disk); assert disk<=128*1024**2
            count+=1
            due=max(due+1/24,now)
        elapsed=time.monotonic()-begin
        assert len(worker_pids)==1, worker_pids
        # A distant source seek may cancel prefetch and replace the worker; old output remains valid.
        seeks=[]
        for index in (57,0,114):
            t=time.monotonic();data=session.read(index)
            assert hashlib.sha256(data).hexdigest()==reference[index]
            seeks.append({'frame':index,'seconds':time.monotonic()-t})
        worker=session._worker.process
        session.close();session=None
        assert worker.poll() is not None
    finally:
        if session: session.close()
        exposure.close()
    assert not list((output/'cache/playback').glob('session-*'))
    assert not list((output/'analysis').glob('deflicker-*'))
    after=inventory(source);assert before==after
    report={'seconds':elapsed,'frames':count,'fps':(count-1)/(rows[-1]['seconds']-rows[0]['seconds']),
            'loops':count//115,'worker_pids':sorted(worker_pids),'analysis_seconds':analysis_seconds,
            'initial_window_seconds':initial_seconds,'max_disk_mib':max_disk/1024**2,
            'max_read_seconds':max(r['read_seconds'] for r in rows),'rows':rows,'worker_cgroup':groups,
            'seeks':seeks,'inventory_before':before,'inventory_after':after,'cleanup_verified':True,
            'limitations':['Host cache consumption paced at 24 fps, not GTK/Wayland presentation.',
                           'Original JPEG fixture only; AMD and Flatpak GPU execution unqualified.']}
    (output/'results.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k not in {'rows','worker_cgroup','inventory_before','inventory_after'}}),flush=True)


if __name__=='__main__':main()
