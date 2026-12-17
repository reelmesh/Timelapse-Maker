"""Compare bounded native JPEG cache preparation against a preserved serial worker."""
import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from gui_catalog_benchmark import inventory, process_memory, read_kib, stop_reason
from timelapse_maker.engine import scan_tree
from timelapse_maker.native import playback_cache_command
from timelapse_maker.runner import FFmpegRunner


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'output', 'baseline', 'candidate'):
        parser.add_argument('--' + name, required=True, type=Path)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Results must be separate from source photos')
    output.mkdir(parents=True, exist_ok=False)
    before = inventory(source)
    sequence = next(s for s in scan_tree(source) if s.first_number == 1290001 and s.frame_count == 115)
    results = []
    for start, count in ((0, 24), (24, 24), (48, 24), (72, 24), (96, 19), (0, 115)):
        part = replace(sequence, first_number=sequence.first_number + start, frames=sequence.frames[start:start+count])
        pair = []
        for name, binary in (('baseline', args.baseline), ('candidate', args.candidate)):
            os.environ['TIMELAPSE_RENDERER'] = str(binary.resolve())
            os.environ['TIMELAPSE_MEMORY_MIB'] = '2048'
            target = output / f'{name}-{start}-{count}.cache'
            runner = FFmpegRunner(); samples = []; stopped = threading.Event(); failures = []; logs = []
            def sample():
                while not stopped.wait(.02):
                    parent, total, _, _ = process_memory(os.getpid())
                    available = read_kib(Path('/proc/meminfo'), {'MemAvailable'})['MemAvailable']
                    samples.append((total / 1024, (total - parent) / 1024))
                    reason = stop_reason(total, available)
                    if reason:
                        failures.append(reason); runner.cancel()
            monitor = threading.Thread(target=sample); monitor.start()
            begin = time.monotonic()
            try:
                code = runner.run(playback_cache_command(part, target), count, on_log=logs.append)
                elapsed = time.monotonic() - begin
            finally:
                stopped.set(); monitor.join()
            assert code == 0 and not failures, logs + failures
            row = dict(mode=name, start=start, frames=count, seconds=elapsed, fps=count/elapsed,
                       aggregate_peak_mib=max((r[0] for r in samples), default=0),
                       worker_peak_mib=max((r[1] for r in samples), default=0),
                       sha256=sha256(target), log='\n'.join(logs))
            results.append(row); pair.append(row)
            print(json.dumps(row), flush=True)
        assert pair[0]['sha256'] == pair[1]['sha256'], 'Decoded cache bytes changed'
        for name in ('baseline', 'candidate'):
            (output / f'{name}-{start}-{count}.cache').unlink()
    assert before == inventory(source)
    (output / 'results.json').write_text(json.dumps(dict(source=str(source), inventory=before,
        binaries={name: dict(path=str(getattr(args, name).resolve()), sha256=sha256(getattr(args, name)))
                  for name in ('baseline', 'candidate')}, results=results,
        note='Serial then candidate, non-randomized. File hashing is outside RSS/timing measurement. All cache bytes match; scratch pixel files removed.'), indent=2)+'\n')


if __name__ == '__main__':
    main()
