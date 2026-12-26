"""Linux/Wayland GUI stress probe; source media is read-only, results go to a new directory."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time


def read_kib(path: Path, names):
    values = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition(':')
        if key in names:
            values[key] = int(value.split()[0])
    return values


def process_memory(pid):
    try:
        values = read_kib(Path(f'/proc/{pid}/status'), {'VmRSS', 'VmSwap'})
        children = set()
        # Worker threads own their subprocesses; the main thread's list omits them.
        for task in Path(f'/proc/{pid}/task').iterdir():
            try:
                children.update((task / 'children').read_text().split())
            except FileNotFoundError:
                pass
        descendants = [process_memory(int(child)) for child in children]
        rss = values.get('VmRSS', 0)
        return rss, rss + sum(row[1] for row in descendants), values.get('VmSwap', 0), len(children) + sum(row[3] for row in descendants)
    except (OSError, ValueError):
        return 0, 0, 0, 0


def stop_reason(total_kib, available_kib):
    if total_kib > 2 * 1024**2:
        return 'GUI plus descendant RSS exceeded 2 GiB'
    if available_kib < 3 * 1024**2:
        return 'Host available memory fell below 3 GiB'
    return None


def inventory(root):
    rows = []
    with os.scandir(root) as entries:
        folders = [root] + [Path(entry.path) for entry in entries if entry.is_dir()]
    for folder in folders:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_file():
                    stat = entry.stat()
                    rows.append((str(Path(entry.path).relative_to(root)), stat.st_size, stat.st_mtime_ns, stat.st_ino))
    rows.sort()
    return {'files': len(rows), 'bytes': sum(row[1] for row in rows),
            'suffixes': dict(Counter(Path(row[0]).suffix.lower() for row in rows)),
            'metadata_sha256': hashlib.sha256(json.dumps(rows).encode()).hexdigest()}


def distribution(values):
    values = sorted(values)
    if not values:
        return {}
    return {'count': len(values), 'median_ms': round(statistics.median(values) * 1000, 2),
            'p95_ms': round(values[min(len(values) - 1, int(len(values) * .95))] * 1000, 2),
            'p99_ms': round(values[min(len(values) - 1, int(len(values) * .99))] * 1000, 2),
            'max_ms': round(values[-1] * 1000, 2)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--cycles', type=int, default=3)
    parser.add_argument('--self-check', action='store_true')
    parser.add_argument('--profile-memory', action='store_true', help='Trace Python retention and diagnose allocator slack after reset (Linux/glibc)')
    args = parser.parse_args()
    if args.self_check:
        assert stop_reason(1024, 4 * 1024**2) is None
        assert stop_reason(3 * 1024**2, 4 * 1024**2)
        assert stop_reason(1024, 2 * 1024**2)
        assert distribution([.01, .02, .03])['median_ms'] == 20
        assert process_memory(os.getpid())[0] > 0
        launched, release = threading.Event(), threading.Event()
        def child_from_thread():
            with subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)']) as child:
                launched.set()
                release.wait(5)
                child.terminate()
        worker = threading.Thread(target=child_from_thread)
        worker.start()
        try:
            assert launched.wait(2)
            assert process_memory(os.getpid())[3] >= 1
        finally:
            release.set()
            worker.join()
        print('Guard, process sampler and latency summary checks passed')
        return
    if not args.source or not args.output or not 1 <= args.cycles <= 10:
        parser.error('--source, a new --output directory and 1..10 cycles are required')
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Output must be separate from source photographs')
    output.mkdir(parents=True, exist_ok=False)
    before = inventory(source)

    import gi
    gi.require_version('Gsk', '4.0')
    from gi.repository import Gsk
    from timelapse_maker import app as module
    from timelapse_maker.app import Adw, Gio, GLib, Gtk, MainWindow
    assert module.__file__.startswith('/app/'), module.__file__
    if args.profile_memory:
        import ctypes
        import gc
        import tracemalloc
        class MallInfo(ctypes.Structure):
            _fields_ = [(name, ctypes.c_size_t) for name in ('arena', 'ordblks', 'smblks', 'hblks', 'hblkhd', 'usmblks', 'fsmblks', 'uordblks', 'fordblks', 'keepcost')]
        libc = ctypes.CDLL('libc.so.6')
        libc.mallinfo2.restype = MallInfo
        libc.malloc_trim.argtypes = [ctypes.c_size_t]
        tracemalloc.start(8)
        trace_baseline = tracemalloc.take_snapshot()
    report = {'source': str(source), 'inventory_before': before, 'app_module': module.__file__,
              'memory_profiling': args.profile_memory,
              'native_memory_mib': os.environ.get('TIMELAPSE_MEMORY_MIB', '4096'),
              'limits': {'aggregate_rss_mib': 2048, 'minimum_host_available_mib': 3072, 'timeout_seconds': 600},
              'sampling_interval_ms': 50, 'heartbeat_interval_ms': 16, 'phases': [], 'errors': []}
    started = time.monotonic()
    phase = 'startup'
    samples, heartbeat, ready, commands = [], [], [], []
    memory_stop = threading.Event()
    requests = {}
    abort = []
    checkpoints = []
    loop = GLib.MainLoop()
    application = Adw.Application(application_id='org.example.TimelapseRealPhotoBenchmark', flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    window = MainWindow(application)
    window.present()
    report['gtk_renderer'] = type(window.get_renderer()).__name__
    report['display'] = type(window.get_display()).__name__
    original_request, original_done = window._request_still_preview, window._still_preview_done
    original_scan_done = window._scan_done
    def request(path, play_index=None):
        begin = time.monotonic()
        original_request(path, play_index=play_index)
        requests[window._still_generation] = (begin, path.name, phase)
    def done(generation, pixbuf, size, error, *details):
        current = generation == window._still_generation
        result = original_done(generation, pixbuf, size, error, *details)
        if current:
            begin, name, requested_phase = requests[generation]
            row = {'generation': generation, 'file': name, 'phase': requested_phase,
                   'seconds': time.monotonic() - begin, 'source_size': size, 'error': error,
                   'viewer_mapped_at_ready': window.preview_area.get_mapped(), 'first_paint_seconds': None}
            ready.append(row)
            if error: report['errors'].append(row)
        return result
    def scan_done(*values):
        begin = time.monotonic()
        result = original_scan_done(*values)
        report.setdefault('catalog_ui_commits_ms', []).append(round((time.monotonic() - begin) * 1000, 2))
        return result
    window._request_still_preview = request
    window._still_preview_done = done
    window._scan_done = scan_done
    def painted(_clock):
        if ready and window.preview_area.get_mapped():
            row = ready[-1]
            if row['viewer_mapped_at_ready'] and row['generation'] == window._still_generation and row['first_paint_seconds'] is None:
                row['first_paint_seconds'] = time.monotonic() - requests[row['generation']][0]
    window.get_frame_clock().connect('after-paint', painted)
    last_beat = time.monotonic()
    def beat():
        nonlocal last_beat
        now = time.monotonic()
        heartbeat.append((phase, now - last_beat))
        last_beat = now
        return True
    GLib.timeout_add(16, beat)

    def sampler():
        while not memory_stop.wait(.05):
            gui, total, swap, children = process_memory(os.getpid())
            host = read_kib(Path('/proc/meminfo'), {'MemAvailable', 'SwapFree'})
            samples.append({'seconds': round(time.monotonic() - started, 3), 'phase': phase,
                            'gui_rss_kib': gui, 'descendant_rss_kib': total - gui, 'total_rss_kib': total,
                            'gui_swap_kib': swap, 'children': children, 'host_available_kib': host['MemAvailable'],
                            'host_swap_free_kib': host['SwapFree']})
            reason = stop_reason(total, host['MemAvailable'])
            if reason and not abort:
                abort.append(reason)
                if window._still_runner:
                    window._still_runner.cancel()
    sampler_thread = threading.Thread(target=sampler, daemon=True)
    sampler_thread.start()

    def stage(name):
        nonlocal phase
        phase = name
        report['phases'].append({'name': name, 'seconds': round(time.monotonic() - started, 3)})
        print(json.dumps({'phase': name, 'elapsed_s': round(time.monotonic() - started, 1)}), flush=True)
    def pause(seconds):
        until = time.monotonic() + seconds
        return lambda: time.monotonic() >= until, seconds + 2
    def idle():
        return window._still_runner is None and window._still_pending is None and not window._thumbnail_pending
    def frame_ready():
        if window._still_error: raise RuntimeError(window._still_error)
        return window.preview_pixbuf is not None and window._still_pending is None
    def checkpoint(label):
        gui, total, swap, _ = process_memory(os.getpid())
        checkpoints.append({'label': label, 'gui_rss_mib': round(gui / 1024, 2), 'total_rss_mib': round(total / 1024, 2),
                            'gui_swap_mib': round(swap / 1024, 2), 'thumbnail_entries': len(window._thumbnail_cache),
                            'bound_cards': len(window._bound_cards)})
        if args.profile_memory:
            info = libc.mallinfo2()
            traced, _ = tracemalloc.get_traced_memory()
            checkpoints[-1]['allocation'] = {
                'python_bytes': traced, 'trace_overhead_bytes': tracemalloc.get_tracemalloc_memory(),
                'glibc_used_bytes': info.uordblks, 'glibc_free_bytes': info.fordblks, 'glibc_mmap_bytes': info.hblkhd,
                'smaps_kib': read_kib(Path('/proc/self/smaps_rollup'), {'Rss', 'Pss', 'Anonymous', 'Private_Dirty'}),
                'gc_counts': gc.get_count(),
            }
            snapshot = tracemalloc.take_snapshot()
            (output / f'{label}-python-retention.txt').write_text('\n'.join(str(row) for row in snapshot.compare_to(trace_baseline, 'lineno')[:30]))
        print(json.dumps(checkpoints[-1]), flush=True)
    def capture(name):
        if args.profile_memory:
            return  # Keep screenshot allocations out of the retention diagnosis.
        paintable = Gtk.WidgetPaintable.new(window)
        snapshot = Gtk.Snapshot()
        paintable.snapshot(snapshot, window.get_width(), window.get_height())
        texture = window.get_renderer().render_texture(snapshot.to_node(), None)
        texture.save_to_png(str(output / f'{name}.png'))
    def go_frame(position):
        begin = time.monotonic()
        window.preview_slider.set_value(position)
        commands.append((phase, time.monotonic() - begin))

    def actions():
        stage('baseline'); yield pause(2); checkpoint('baseline')
        stage('import')
        imported = time.monotonic()
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0, 0)
        yield lambda: not window._scan_busy, 30
        report['import_seconds'] = round(time.monotonic() - imported, 3)
        report['sequences'] = [{'first': seq.first_number, 'frames': seq.frame_count} for seq in window.sequences]
        assert sum(seq.frame_count for seq in window.sequences) == before['files']
        yield idle, 30
        checkpoint('import_ready')
        stage('import_scroll')
        for position in (0, 5, 10, len(window.sequences) - 1, 0):
            window.samples.scroll_to(position, Gtk.ListScrollFlags.NONE, None)
            yield pause(.4)
        yield idle, 30
        stage('capture'); capture('import'); yield pause(.2)
        stage('all_sequence_previews')
        window.tabs['Sequences'].set_active(True)
        for index, seq in enumerate(window.sequences):
            window._pick_clip(index)
            window.sequence_list.scroll_to(index, Gtk.ListScrollFlags.NONE, None)
            for position in (0, seq.frame_count // 2, seq.frame_count - 1):
                go_frame(position)
                yield frame_ready, 20
                yield pause(.035)
        yield idle, 30
        checkpoint('all_sequences_previewed')
        stage('capture'); capture('sequences'); yield pause(.2)
        selected = next(i for i, seq in enumerate(window.sequences) if seq.first_number == 1290001 and seq.frame_count == 115)
        window._pick_clip(selected)
        window.tabs['Framing'].set_active(True)
        yield frame_ready, 20
        stage('framing')
        window._preset_crop(9, 16)
        report['crop_source_pixels'] = window._crop_rect()
        yield pause(.2)
        stage('capture'); capture('framing'); yield pause(.2)
        for cycle in range(args.cycles):
            stage(f'sequential_scrub_{cycle + 1}')
            for position in range(window._preview_sequence().frame_count):
                go_frame(position)
                yield frame_ready, 20
                yield pause(.02)
            yield idle, 30
            yield pause(.5)
            checkpoint(f'cycle_{cycle + 1}')
        stage('rapid_scrub')
        for index in range(80):
            go_frame((index * 17) % 115)
            yield pause(.02)
        final = window._preview_sequence().frames[window._preview_index]
        yield frame_ready, 20
        assert window._preview_path == final
        checkpoint('rapid_scrub_ready')
        stage('playback')
        window.play_button.set_active(True)
        yield pause(10)
        window.play_button.set_active(False)
        yield idle, 30
        checkpoint('playback_stopped')
        project_path = output / 'test-project.tlmaker'
        stage('project_roundtrip')
        expected_crop = window._crop_rect()
        window._write_project(project_path)
        yield lambda: not window._saving, 20
        assert window.project_path == project_path
        from types import SimpleNamespace
        for index in range(3):
            window._reset_project()
            window._project_opened(SimpleNamespace(open_finish=lambda _: Gio.File.new_for_path(str(project_path))), None)
            yield lambda: not window._scan_busy, 30
            yield frame_ready, 20
            assert window._crop_rect() == expected_crop
            yield idle, 30
            checkpoint(f'reopen_{index + 1}')
        stage('idle_end'); yield pause(3); checkpoint('idle_end')
        stage('reset')
        window._reset_project()
        yield idle, 30
        yield pause(3); checkpoint('reset')
        assert not window._bound_cards and not window._thumbnail_cache
        assert not list((window._preview_cache_root() / 'stills').glob('still-*'))
        if args.profile_memory:
            stage('diagnostic_gc')
            report['diagnostic_gc_collected'] = gc.collect()
            yield pause(1); checkpoint('after_gc')
            stage('diagnostic_trim')
            report['diagnostic_malloc_trim'] = libc.malloc_trim(0)
            yield pause(1); checkpoint('after_trim')

    iterator = actions()
    waiting, deadline = None, started + 600
    def drive():
        nonlocal waiting, deadline
        try:
            if abort: raise RuntimeError(abort[0])
            if time.monotonic() - started > 600: raise TimeoutError('Overall 600-second limit')
            if waiting is not None:
                if time.monotonic() > deadline: raise TimeoutError(f'Timeout in {phase}')
                if not waiting(): return True
            waiting, timeout = next(iterator)
            deadline = time.monotonic() + timeout
            return True
        except StopIteration:
            report['completed'] = True
        except Exception as error:
            report['completed'] = False
            report['failure'] = str(error)
        loop.quit()
        return False
    GLib.timeout_add(5, drive)
    try:
        loop.run()
    finally:
        window.play_button.set_active(False)
        window._stop_background_work()
        window.destroy()
        memory_stop.set(); sampler_thread.join(timeout=2)
    report['elapsed_seconds'] = round(time.monotonic() - started, 3)
    report['checkpoints'] = checkpoints
    report['inventory_after'] = inventory(source)
    report['source_metadata_unchanged'] = report['inventory_before'] == report['inventory_after']
    assert report['source_metadata_unchanged']
    report['memory'] = {
        'gui_peak_rss_mib': round(max(s['gui_rss_kib'] for s in samples) / 1024, 2),
        'descendants_peak_rss_mib': round(max(s['descendant_rss_kib'] for s in samples) / 1024, 2),
        'aggregate_peak_rss_mib': round(max(s['total_rss_kib'] for s in samples) / 1024, 2),
        'minimum_host_available_mib': round(min(s['host_available_kib'] for s in samples) / 1024, 2),
        'gui_max_swap_mib': round(max(s['gui_swap_kib'] for s in samples) / 1024, 2),
    }
    report['heartbeat_by_phase'] = {name: distribution([gap for label, gap in heartbeat if label == name])
                                    for name in dict(heartbeat)}
    report['preview_ready_by_phase'] = {name: distribution([row['seconds'] for row in ready if row['phase'] == name and not row['error']])
                                       for name in dict.fromkeys(row['phase'] for row in ready)}
    report['preview_first_paint'] = distribution([row['first_paint_seconds'] for row in ready if row['first_paint_seconds'] is not None])
    report['input_callback_duration'] = distribution([seconds for _, seconds in commands])
    report['requested_previews'] = len(requests)
    report['completed_current_previews'] = len(ready)
    report['decoded_source_dimensions'] = sorted({tuple(row['source_size']) for row in ready if row['source_size']})
    (output / 'results.json').write_text(json.dumps(report, indent=2) + '\n')
    (output / 'memory-samples.json').write_text(json.dumps(samples) + '\n')
    (output / 'preview-samples.json').write_text(json.dumps(ready, indent=2) + '\n')
    print(json.dumps({'completed': report['completed'], 'elapsed_seconds': report['elapsed_seconds'], 'memory': report['memory']}), flush=True)
    if not report['completed']: raise SystemExit(1)


if __name__ == '__main__':
    main()
