"""Run a bounded host GPU assessment inside an already-created 2 GiB user scope."""
import argparse
from collections import deque
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from gui_catalog_benchmark import process_memory, read_kib, stop_reason


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=240)
    parser.add_argument('--ac-online', type=Path, help='Require this power-supply online file to remain 1')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    assert command and 1 <= args.seconds <= 7440
    group = next(line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::'))
    cg = Path('/sys/fs/cgroup') / group.lstrip('/')
    limits = {key: (cg/key).read_text().strip() for key in ('memory.max', 'memory.swap.max', 'memory.oom.group')}
    assert limits == {'memory.max': '2147483648', 'memory.swap.max': '0', 'memory.oom.group': '1'}, limits
    events_before = (cg/'memory.events').read_text()
    started = time.monotonic(); samples = deque(maxlen=2048); reason = None; process = None
    summary = {'count': 0, 'aggregate_rss_peak_mib': 0,
               'minimum_host_available_mib': float('inf'),
               'gpu_global_used_min_mib': float('inf'), 'gpu_global_used_max_mib': 0}

    def sample():
        if args.ac_online is not None:
            assert args.ac_online.read_text().strip() == '1', 'AC power disconnected'
        rss, total, swap, _ = process_memory(os.getpid())
        available = read_kib(Path('/proc/meminfo'), {'MemAvailable'})['MemAvailable']
        gpu = subprocess.run(['nvidia-smi', '--query-gpu=memory.used,memory.total', '--format=csv,noheader,nounits'],
                             check=True, capture_output=True, text=True, timeout=3)
        used, capacity = map(int, gpu.stdout.splitlines()[0].split(','))
        samples.append({'seconds': time.monotonic()-started, 'rss_mib': total/1024,
                        'host_available_mib': available/1024, 'gpu_global_used_mib': used})
        summary['count'] += 1
        summary['aggregate_rss_peak_mib'] = max(summary['aggregate_rss_peak_mib'], total/1024)
        summary['minimum_host_available_mib'] = min(summary['minimum_host_available_mib'], available/1024)
        summary['gpu_global_used_min_mib'] = min(summary['gpu_global_used_min_mib'], used)
        summary['gpu_global_used_max_mib'] = max(summary['gpu_global_used_max_mib'], used)
        assert rss > 0 and total > 0, 'RSS monitor unavailable'
        assert not swap and int((cg/'memory.swap.current').read_text()) == 0, 'Unexpected swap use'
        problem = stop_reason(total, available)
        assert not problem, problem
        assert capacity-used >= 512, 'Less than 512 MiB GPU memory available'
        assert time.monotonic()-started <= args.seconds, 'Assessment deadline'

    sample()
    try:
        process = subprocess.Popen(command, start_new_session=True)
        while process.poll() is None:
            sample()
            time.sleep(.2)
    except Exception as error:
        reason = str(error)
    finally:
        if process and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL); process.wait(timeout=5)
        events_after = (cg/'memory.events').read_text()
        report = {'limits': limits, 'seconds': time.monotonic()-started, 'stop_reason': reason,
                  'ac_online_path': str(args.ac_online) if args.ac_online else None,
                  'returncode': process.returncode if process else None,
                  'cgroup_peak_mib': int((cg/'memory.peak').read_text())/1024**2,
                  'events_before': events_before, 'events_after': events_after, 'samples': list(samples),
                  'samples_summary': summary,
                  'telemetry_note': 'At most 2048 tail samples; summary extrema and count cover the whole run.',
                  'gpu_note': 'GPU-wide memory includes unrelated desktop applications.'}
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2)+'\n')
    assert not reason, reason
    assert events_before == events_after, 'Memory containment events changed'
    raise SystemExit(process.returncode)


if __name__ == '__main__': main()
