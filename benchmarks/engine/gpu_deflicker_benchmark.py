"""Host-only corrected cache assessment; run through gpu_assessment_guard.py."""
import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from gui_catalog_benchmark import inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--renderer', type=Path, required=True)
    parser.add_argument('--gpu-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--passes', type=int, default=3)
    parser.add_argument('--window', type=int, choices=(24, 115), default=24)
    args = parser.parse_args()
    assert 1 <= args.passes <= 30
    source, output = args.source.resolve(), args.output.resolve()
    assert source != output and source not in output.parents and output not in source.parents
    # Refuse accidental uncontained direct invocation before loading native modules.
    group = next(line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
    cg = Path('/sys/fs/cgroup')/group.lstrip('/')
    assert (cg/'memory.max').read_text().strip() == '2147483648'
    assert (cg/'memory.swap.max').read_text().strip() == '0'
    assert (cg/'memory.oom.group').read_text().strip() == '1'
    output.mkdir(parents=True, exist_ok=False)
    os.environ.update(TIMELAPSE_RENDERER=str(args.renderer.resolve()), TIMELAPSE_GPU_DIR=str(args.gpu_dir.resolve()),
                      TIMELAPSE_MEMORY_MIB='2048', TIMELAPSE_VRAM_MIB='1024')
    from timelapse_maker.engine import RenderSettings, scan_tree
    from timelapse_maker.deflicker import analysis_command, write_corrections, with_exposure
    from timelapse_maker.native import playback_cache_command
    from timelapse_maker.playback import HEADER
    before = inventory(source)
    sequence = next(s for s in scan_tree(source) if s.frame_count == 115 and s.first_number == 1290001)
    runs = []; quality = []

    def execute(command, name):
        temporary = output/(name+'.partial')
        command[command.index('--temporary')+1] = str(temporary)
        begin = time.monotonic(); frames = []
        with (output/(name+'.log')).open('w') as log:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=log, text=True) as process:
                for line in process.stdout:
                    log.write(line)
                    if line.startswith('frame='): frames.append(time.monotonic()-begin)
                code = process.wait()
        assert code == 0, (code, name, (output/(name+'.log')).read_text()[-2000:])
        assert not temporary.exists()
        elapsed = time.monotonic()-begin
        return {'name': name, 'seconds': elapsed, 'frames': len(frames),
                'fps_including_startup': len(frames)/elapsed, 'first_frame_seconds': frames[0] if frames else None,
                'fps_after_first_frame': (len(frames)-1)/(frames[-1]-frames[0]) if len(frames)>1 else None,
                'completion_times': frames}

    samples = output/'analysis.ptm'; curve = output/'curve.ptm'
    analysis = execute(analysis_command(sequence, RenderSettings(), samples, (64,864,230,400)), 'analysis')
    correction = write_corrections(samples, curve, window=31, strength=.6)
    for cycle in range(args.passes):
        for offset in range(0, sequence.frame_count, args.window):
            window = replace(sequence, first_number=sequence.first_number+offset, frames=sequence.frames[offset:offset+args.window])
            # Alternate ordering to reduce systematic OS-cache/clock bias; photos are never modified.
            for backend in (('cpu', 'cuda') if cycle % 2 == 0 else ('cuda', 'cpu')):
                path = output/f'{backend}.ptmcache'
                command = with_exposure(playback_cache_command(window, path, 128 if args.window == 24 else 384), curve, start=offset)
                command[command.index('--backend')+1] = backend
                row = execute(command, f'{backend}-{cycle}-{offset}')
                row.update(backend=backend, cycle=cycle, offset=offset)
                assert row['frames'] == window.frame_count
                runs.append(row)
                print(json.dumps({k:v for k,v in row.items() if k!='completion_times'}), flush=True)
                if args.window == 24 and cycle == offset == 0 and backend == 'cpu': shutil.copyfile(path, output/'reference.ptmcache')
                if args.window == 24 and cycle == offset == 0 and backend == 'cuda':
                    import numpy as np
                    with (output/'reference.ptmcache').open('rb') as ref, path.open('rb') as actual:
                        header = ref.read(HEADER.size); assert actual.read(HEADER.size) == header
                        _, _, sw, sh, width, height, count = HEADER.unpack(header)
                        frame_bytes = width*height*3
                        for index in range(count):
                            a = np.frombuffer(ref.read(frame_bytes), dtype='uint8').astype('int16')
                            b = np.frombuffer(actual.read(frame_bytes), dtype='uint8').astype('int16')
                            difference = np.abs(a-b)
                            quality.append({'frame':index, 'maximum_8bit_difference':int(difference.max()),
                                            'mean_8bit_difference':float(difference.mean()),
                                            'fraction_over_one':float((difference>1).mean())})
                    (output/'reference.ptmcache').unlink()
                path.unlink()
    after = inventory(source); assert before == after
    totals = {}
    for backend in ('cpu', 'cuda'):
        rows = [r for r in runs if r['backend']==backend]
        totals[backend] = {'frames':sum(r['frames'] for r in rows), 'seconds':sum(r['seconds'] for r in rows)}
        totals[backend]['fps_including_startup'] = totals[backend]['frames']/totals[backend]['seconds']
    report = {'window_frames':args.window, 'analysis':analysis, 'correction':correction, 'runs':runs, 'totals':totals, 'quality_versus_ffmpeg':quality,
              'inventory_before':before, 'inventory_after':after,
              'limitations':['Host worker assessment, not installed Flatpak or GTK playback.',
                             'Cold refers to a new worker/context/cache, not a flushed OS photo cache.',
                             'GPU Lanczos-3 and FFmpeg Lanczos use different arithmetic; byte equality is not assumed.',
                             'AMD hardware unavailable.']}
    (output/'results.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(totals), flush=True)


if __name__ == '__main__': main()
