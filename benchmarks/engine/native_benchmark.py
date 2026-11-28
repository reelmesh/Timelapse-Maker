"""Run alone on an idle machine; outputs are validation media, not user exports."""
import argparse
import json, os, subprocess, time, threading
from pathlib import Path
from timelapse_maker.engine import find_sequences, RenderSettings, ffmpeg_command
from timelapse_maker.native import native_command
from timelapse_maker.runner import FFmpegRunner
parser = argparse.ArgumentParser(description='Native CPU/CUDA streaming export validation')
parser.add_argument('sequence_json', type=Path, help='JSON containing an ordered frames list')
parser.add_argument('output_directory', type=Path, help='New directory for generated links, exports and measurements')
parser.add_argument('--counts', type=int, nargs='+', default=[115, 1150], help='Frame counts to compare')
args = parser.parse_args()
assert all(0 < count <= 10000000 for count in args.counts)
root = args.output_directory; root.mkdir(parents=True, exist_ok=False)
source = json.loads(args.sequence_json.read_text())['frames']
assert source and all(Path(p).is_absolute() and Path(p).is_file() for p in source)
long = root / 'long'; long.mkdir(exist_ok=True)
for i in range(max(args.counts)):
    path = long / f'A{i+1:05d}{Path(source[i % len(source)]).suffix}'
    if not path.exists(): path.symlink_to(source[i % len(source)])
seq = find_sequences(long)[0]
report = []
for count, backend in ((count, backend) for count in args.counts for backend in ('cpu', 'cuda')):
    from dataclasses import replace
    selected = replace(seq, frames=seq.frames[:count])
    folder = root / f'{backend}-{count}'; folder.mkdir(exist_ok=True)
    settings = RenderSettings(codec_id='prores_mov', scale='1080p')
    fallback, output = ffmpeg_command(selected, folder, settings)
    os.environ['TIMELAPSE_BACKEND'] = backend
    command = native_command(selected, settings, output, fallback)
    runner = FFmpegRunner(); rss = []; steps = []; logs = []; stopped = threading.Event()
    cgroup_peaks = []; cgroup_oom_kills = []
    def sample():
        while not stopped.wait(.03):
            if runner.process:
                try:
                    data = Path(f'/proc/{runner.process.pid}/status').read_text()
                    resident = int(next(line.split()[1] for line in data.splitlines() if line.startswith('VmRSS:')))
                    rss.append(resident)
                    if backend != 'cpu' and steps:
                        membership = Path(f'/proc/{runner.process.pid}/cgroup').read_text().splitlines()
                        group = next(line[3:] for line in membership if line.startswith('0::/'))
                        control = Path('/sys/fs/cgroup' + group)
                        cgroup_peaks.append(int((control / 'memory.peak').read_text()))
                        events = dict(line.split() for line in (control / 'memory.events').read_text().splitlines())
                        cgroup_oom_kills.append(int(events['oom_kill']))
                except (OSError, StopIteration): pass
    sampler = threading.Thread(target=sample); sampler.start(); start = time.monotonic()
    code = runner.run(command, count, lambda n,total: steps.append((n, rss[-1] if rss else 0)), logs.append)
    elapsed = time.monotonic()-start; stopped.set(); sampler.join()
    assert code == 0, logs
    info = json.loads(subprocess.check_output(['ffprobe','-v','error','-count_frames','-show_streams','-of','json',str(output)]))['streams'][0]
    assert int(info['nb_read_frames']) == count, info
    row = dict(backend=backend, frames=count, seconds=round(elapsed,3), peak_rss_mib=round(max(rss)/1024,1),
               middle_rss_mib=round(steps[len(steps)//2][1]/1024,1), final_rss_mib=round(steps[-1][1]/1024,1),
               output_bytes=output.stat().st_size, width=info['width'],height=info['height'],pixel_format=info['pix_fmt'],log=logs,
               sampled_cgroup_peak_mib=round(max(cgroup_peaks)/1024**2,1) if cgroup_peaks else None,
               sampled_cgroup_oom_kills=max(cgroup_oom_kills) if cgroup_oom_kills else None)
    report.append(row); (root/'results.json').write_text(json.dumps(report,indent=2)); print(json.dumps(row),flush=True)
