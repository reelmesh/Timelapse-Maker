"""Paced headless playback of every distinct catalog file with bounded telemetry and cache."""
import argparse
from collections import deque
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import threading
import time

from gui_catalog_benchmark import distribution, inventory, process_memory, read_kib, stop_reason
from timelapse_maker import playback
from timelapse_maker.deflicker import ExposureSession
from timelapse_maker.engine import RenderSettings, scan_tree
from timelapse_maker.runner import FFmpegRunner, playback_runner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--deflicker', action='store_true')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Results must be separate from source media')
    assert playback.__file__.startswith('/app/'), playback.__file__
    assert os.environ.get('TIMELAPSE_RENDERER') == '/app/bin/timelapse-render'
    assert os.environ.get('TIMELAPSE_MEMORY_MIB') == '2048'
    output.mkdir(parents=True, exist_ok=False)
    cache_root = output / 'cache'; cache_root.mkdir()
    playback.CACHE_MAX_BYTES = 128 * 1024**2
    started = time.monotonic()
    runner = FFmpegRunner(); cache = None
    exposure = ExposureSession() if args.deflicker else None
    settings = RenderSettings(deflicker_enabled=args.deflicker, deflicker_strength=.6, deflicker_window=31)
    backend = os.environ.get('TIMELAPSE_PREVIEW_BACKEND', 'cpu')
    stopped = threading.Event(); abort = threading.Event(); failures = []
    samples = deque(maxlen=2048)
    peaks = dict(parent_kib=0, total_kib=0, swap_kib=0, disk_bytes=0)
    minimum_available = None
    state = {'phase': 'inventory', 'sequence': None, 'frames': 0}
    report = {'source': str(source), 'playback_module': playback.__file__, 'sequences': [],
              'cache_limit_bytes': playback.CACHE_MAX_BYTES, 'target_read_fps': 24,
              'preview_backend': backend, 'deflicker': args.deflicker,
              'completed': False, 'note': 'Headless cache consumer; no GUI painting or visibility dependence. References use fresh workers of the selected backend.'}

    def monitor():
        nonlocal minimum_available
        try:
            while not stopped.wait(.05):
                parent, total, swap, children = process_memory(os.getpid())
                available = read_kib(Path('/proc/meminfo'), {'MemAvailable'})['MemAvailable']
                if parent <= 0: raise RuntimeError('Cannot sample parent memory')
                disk = 0
                for path in cache_root.rglob('*'):
                    try:
                        if path.is_file(): disk += path.stat().st_size
                    except FileNotFoundError: pass
                row = dict(seconds=time.monotonic()-started, **state, parent_kib=parent,
                           total_kib=total, swap_kib=swap, disk_bytes=disk, children=children)
                samples.append(row)
                for key in peaks: peaks[key] = max(peaks[key], row[key])
                minimum_available = available if minimum_available is None else min(minimum_available, available)
                reason = stop_reason(total, available)
                if disk > playback.CACHE_MAX_BYTES: reason = 'Diagnostic disk cache exceeded 128 MiB'
                if time.monotonic()-started > 1200: reason = '1200-second internal timeout'
                if reason: raise RuntimeError(reason)
        except Exception as error:
            failures.append(str(error)); abort.set(); runner.cancel()
            if cache is not None: cache.cancel()

    def check():
        if abort.is_set(): raise RuntimeError('; '.join(failures))

    sampler = threading.Thread(target=monitor, daemon=True); sampler.start()
    try:
        before = report['inventory_before'] = inventory(source)
        sequences = scan_tree(source)
        report['sequence_count'] = len(sequences)
        report['catalog_frames'] = sum(s.frame_count for s in sequences)
        identities = {(s.st_dev, s.st_ino) for seq in sequences for path in seq.frames for s in (path.stat(),)}
        report['distinct_source_files'] = len(identities)
        assert report['catalog_frames'] == len(identities), 'Catalog repeats source files'
        del identities
        assert sequences, 'No image sequences found'
        for number, sequence in enumerate(sequences):
            check(); state.update(phase='serial_references', sequence=number)
            print(json.dumps(dict(event='sequence_start', sequence=number, frames=sequence.frame_count)), flush=True)
            analysis_seconds = 0
            if exposure is not None:
                state['phase'] = 'analysis'; begin = time.monotonic(); runner = FFmpegRunner()
                exposure.prepare(sequence, settings, cache_root, runner)
                analysis_seconds = time.monotonic()-begin
            state['phase'] = 'serial_references'
            expected = {}
            for index in sorted({0, sequence.frame_count//2, sequence.frame_count-1}):
                check(); runner = playback_runner()
                part = replace(sequence, first_number=sequence.first_number+index, frames=(sequence.frames[index],))
                reference = None
                try:
                    reference = playback._prepare_chunk(part, 0, cache_root, runner, exposure=exposure)
                    expected[index] = hashlib.sha256(reference.read(0)).hexdigest()
                finally:
                    if reference is not None: reference.close()
                    if runner.persistent: runner.close()
            check(); runner = playback_runner(); state['phase'] = 'prepare'
            begin = time.monotonic()
            cache = playback.prepare_playback(sequence, cache_root, runner, exposure=exposure)
            preparation = time.monotonic()-begin
            record = dict(sequence=number, frames=sequence.frame_count, source_size=cache.source_size,
                          display_size=[cache.width, cache.height], slots=cache._slots,
                          preparation_seconds=preparation, analysis_seconds=analysis_seconds,
                          serial_reference_indices=list(expected))
            worker_pid = runner.process.pid if runner.persistent else None
            if worker_pid is not None:
                assert f'timelapse-{backend}.so' in Path(f'/proc/{worker_pid}/maps').read_text()
                record['worker_pid'] = worker_pid
            assert cache._slots == 2, 'Fixture must exercise two-window eviction'
            state['phase'] = 'playback'; begin = time.monotonic()
            digest = hashlib.sha256(); latencies = deque(maxlen=2048); maximum_read = 0.0
            for index in range(sequence.frame_count):
                check(); frame_start = time.monotonic()
                data = cache.read(index)
                latency = time.monotonic()-frame_start
                latencies.append(latency); maximum_read = max(maximum_read, latency)
                assert len(data) == cache.frame_bytes
                if index in expected:
                    assert hashlib.sha256(data).hexdigest() == expected[index], (number, index, 'Serial pixel mismatch')
                digest.update(data); del data
                state['frames'] += 1
                abort.wait(max(0, 1/24 - (time.monotonic()-frame_start)))
            record.update(read_seconds=time.monotonic()-begin, rgb8_sha256=digest.hexdigest(),
                          read_latency_tail=distribution(latencies), maximum_read_ms=maximum_read*1000)
            record['read_fps'] = sequence.frame_count/record['read_seconds']
            state['phase'] = 'loop_check'; check(); begin = time.monotonic()
            assert hashlib.sha256(cache.read(0)).hexdigest() == expected[0]
            record['loop_read_ms'] = (time.monotonic()-begin)*1000
            if worker_pid is not None:
                assert runner.process.pid == worker_pid and runner.process.poll() is None
            state['phase'] = 'cleanup'; cache.close(); cache = None
            if exposure is not None: exposure.close()
            assert not list(cache_root.glob('playback/session-*'))
            parent, total, swap, _ = process_memory(os.getpid())
            record.update(after_close_parent_mib=parent/1024, after_close_total_mib=total/1024,
                          after_close_swap_mib=swap/1024, fd_count=len(list(Path('/proc/self/fd').iterdir())),
                          threads=read_kib(Path('/proc/self/status'), {'Threads'})['Threads'])
            report['sequences'].append(record)
            print(json.dumps(record), flush=True)
        check()
        assert state['frames'] == report['catalog_frames']
        report['completed'] = True
    except Exception as error:
        report['failure'] = str(error)
    finally:
        if cache is not None: cache.close()
        if exposure is not None: exposure.close()
        if runner.persistent: runner.close()
        runner.cancel(); stopped.set(); sampler.join(timeout=2)
    report.update(elapsed_seconds=time.monotonic()-started, frames_read=state['frames'],
                  parent_peak_mib=peaks['parent_kib']/1024, aggregate_peak_mib=peaks['total_kib']/1024,
                  max_parent_swap_mib=peaks['swap_kib']/1024, disk_peak_bytes=peaks['disk_bytes'],
                  minimum_host_available_mib=minimum_available/1024 if minimum_available is not None else None,
                  guard_failures=failures, telemetry_limit=2048, retained_memory_samples=len(samples),
                  inventory_after=inventory(source), cache_cleanup=not list(cache_root.glob('playback/session-*')) and not any(
                      p.is_file() and p.name != '.lock' for p in cache_root.rglob('*')))
    if report['inventory_after'] != report.get('inventory_before'):
        report.update(completed=False, failure='Source inventory changed')
    if failures: report['completed'] = False
    assert len(samples) <= 2048 and report['cache_cleanup']
    (output/'results.json').write_text(json.dumps(report, indent=2)+'\n')
    (output/'samples.json').write_text(json.dumps(list(samples))+'\n')
    print(json.dumps({k:v for k,v in report.items() if k != 'sequences'}), flush=True)
    if not report['completed']: raise SystemExit(1)


if __name__ == '__main__': main()
