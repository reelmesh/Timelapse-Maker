"""Installed Wayland playback qualification on the supplied 115-frame full-resolution sequence."""
import argparse
from collections import deque, OrderedDict
import statistics
import json
import os
from pathlib import Path
import threading
import time

from gui_catalog_benchmark import distribution, inventory, process_memory, read_kib, stop_reason


TELEMETRY_LIMIT = 2048


def memory_events_delta(before, after, high):
    previous, current = ({key: int(value) for key, value in
                          (line.split() for line in text.splitlines())} for text in (before, after))
    if previous.keys() != current.keys() or not {'high', 'max', 'oom', 'oom_kill', 'oom_group_kill'} <= current.keys():
        raise ValueError('Incomplete memory event accounting')
    delta = {key: current[key] - value for key, value in previous.items()}
    # Only configured soft reclaim is expected; every other event remains a failure.
    allow_high = high != 'max' and 0 < int(high) < 1536 * 1024**2
    if any(value < 0 or delta[key] < 0 or (delta[key] and not (key == 'high' and allow_high))
           for key, value in previous.items()):
        raise ValueError('Unexpected memory containment event')
    return delta


def charged_memory(scope, current, peak):
    """Keep byte categories separate: shmem/file_mapped are subsets, not extra totals."""
    fields = ('anon', 'file', 'kernel', 'shmem', 'file_mapped', 'file_dirty',
              'file_writeback', 'inactive_file', 'active_file', 'unevictable',
              'pagetables', 'slab_reclaimable', 'slab_unreclaimable')
    values = {key: int(value) for key, value in
              (line.split() for line in (scope/'memory.stat').read_text().splitlines())}
    if not {'anon', 'file', 'kernel'} <= values.keys() or min(current, peak, *values.values()) < 0:
        raise ValueError('Invalid cgroup memory accounting')
    return {'current_bytes': current, 'kernel_peak_bytes': peak,
            'stat_bytes': {key: values[key] for key in fields if key in values}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--long-sequence', action='store_true')
    parser.add_argument('--timing-speed', type=float, choices=(.5, 1, 2))
    parser.add_argument('--cache-mib', type=int, help='Explicit cache budget for comparing diagnostic and production behavior')
    parser.add_argument('--deflicker', action='store_true', help='Measure corrected native playback using a stable source reference area')
    parser.add_argument('--retime-nodes', action='store_true', help='Trim/hold and example speed nodes on the largest real sequence')
    parser.add_argument('--profile-memory', action='store_true', help='Diagnostic Python/glibc retention; perturbs timing, skips screenshots')
    parser.add_argument('--export-workflow', '--concurrent-exports', dest='concurrent_exports', action='store_true', help='Check automatic playback pause, exports, saving, cancellation and recovery')
    args = parser.parse_args()
    if args.concurrent_exports and (not args.deflicker or args.long_sequence or args.retime_nodes or args.timing_speed is not None or args.seconds != 10):
        parser.error('--export-workflow requires --deflicker --seconds 10 and the short sequence')
    if not 10 <= args.seconds <= 7200 or args.seconds % 10:
        parser.error('--seconds must be a multiple of 10 between 10 and 7200')
    if args.retime_nodes and (args.long_sequence or args.timing_speed is not None):
        parser.error('--retime-nodes uses its own real-source timing scenario')
    if args.cache_mib is not None and not 128 <= args.cache_mib <= 5120:
        parser.error('--cache-mib must be between 128 and the production 5120 MiB ceiling')
    source, output = args.source.resolve(), args.output.resolve()
    if source == output or source in output.parents or output in source.parents:
        parser.error('Results must be outside the source folder')
    output.mkdir(parents=True, exist_ok=False)
    before = inventory(source)
    from timelapse_maker import app as module
    from timelapse_maker.app import Adw, Gio, GLib, Gtk, MainWindow
    from timelapse_maker import playback
    from timelapse_maker.engine import scan_tree
    if args.timing_speed is not None or args.retime_nodes:
        playback.CACHE_MAX_BYTES = 128 * 1024**2
    input_root = source
    if args.long_sequence:
        originals = next(s for s in scan_tree(source) if s.first_number == 1290001 and s.frame_count == 115)
        input_root = output / 'fixture'; input_root.mkdir()
        for i in range(2600):
            (input_root / f'W{i:06}.JPG').symlink_to(originals.frames[i % 115])
        playback.CACHE_MAX_BYTES = 128 * 1024**2  # Two windows, to exercise eviction without filling the disk.

    if args.cache_mib is not None: playback.CACHE_MAX_BYTES = args.cache_mib * 1024**2
    assert module.__file__.startswith('/app/'), module.__file__
    app = Adw.Application(application_id='org.example.PreparedPlaybackProbe', flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    window = MainWindow(app); window.present()
    loop = GLib.MainLoop()
    phase = 'startup'; started = time.monotonic()
    # Fixed telemetry storage prevents the probe from manufacturing long-session RSS growth.
    rows, samples, beats = (deque(maxlen=TELEMETRY_LIMIT) for _ in range(3))
    checkpoints = []
    counts = {'ready': 0, 'painted': 0, 'loops': 0, 'samples': 0, 'presented': 0, 'held': 0, 'unfocused_paints': 0}
    peaks = {'gui_kib': 0, 'total_kib': 0, 'swap_kib': 0, 'disk_bytes': 0}
    minimum_available = float('inf')
    previous_ready = previous_paint = previous_presented = None
    frame_order_correct = presented_order_correct = True
    maximum_paint_gap = maximum_loop_gap = 0.0
    loop_gaps = deque(maxlen=TELEMETRY_LIMIT)
    checkpoint_time = checkpoint_paints = 0
    requests = OrderedDict(); abort = []; stopped = threading.Event()
    report = {'source': str(source), 'inventory_before': before, 'app_module': module.__file__,
              'cache_root': str(window._preview_cache_root()), 'gtk_renderer': type(window.get_renderer()).__name__,
              'cache_limit_bytes': playback.CACHE_MAX_BYTES, 'long_sequence_fixture': args.long_sequence, 'retime_nodes': args.retime_nodes}
    if args.concurrent_exports:
        from concurrent_workload import configure, exercise
        report['preview_pixel_samples'] = {}
    if args.profile_memory:
        import ctypes
        import gc
        import tracemalloc
        class MallInfo(ctypes.Structure):
            _fields_ = [(name, ctypes.c_size_t) for name in ('arena', 'ordblks', 'smblks', 'hblks', 'hblkhd', 'usmblks', 'fsmblks', 'uordblks', 'fordblks', 'keepcost')]
        libc = ctypes.CDLL('libc.so.6')
        libc.mallinfo2.restype = MallInfo
        libc.malloc_trim.argtypes = [ctypes.c_size_t]
        tracemalloc.start(1)
        trace_baseline = tracemalloc.take_snapshot()
        report['memory_profiling'] = 'One-level Python tracing, glibc and proc checkpoints; timing includes diagnostic overhead.'
    gpu_backend = os.environ.get('TIMELAPSE_PREVIEW_BACKEND', 'cpu')
    scope = None; scope_peak = 0; gpu_pids = set()
    scope_samples = deque(maxlen=TELEMETRY_LIMIT)
    scope_sampled_peak = None; scope_sample_count = 0
    scope_history_filled_at = None
    if gpu_backend != 'cpu':
        group = next(line[3:] for line in Path('/proc/self/cgroup').read_text().splitlines() if line.startswith('0::/'))
        scope = Path('/sys/fs/cgroup')/group.lstrip('/')
        limits = {key:(scope/key).read_text().strip() for key in ('memory.max','memory.swap.max','memory.oom.group')}
        assert limits == {'memory.max':'2147483648','memory.swap.max':'0','memory.oom.group':'1'}, limits
        report['gpu_scope'] = {'limits':limits, 'memory_high':(scope/'memory.high').read_text().strip(),
                               'pressure_before':(scope/'memory.pressure').read_text(),
                               'events_before':(scope/'memory.events').read_text()}
        report['gpu_scope']['initial_memory'] = charged_memory(
            scope, int((scope/'memory.current').read_text()), int((scope/'memory.peak').read_text()))
        report['preview_backend'] = gpu_backend
    original_request, original_done = window._request_still_preview, window._still_preview_done
    original_present = window._present_playback_frame
    by_generation = OrderedDict(); last_presented = None
    def request(path, play_index=None):
        begin = time.monotonic(); original_request(path, play_index=play_index)
        requests[window._still_generation] = begin
        while len(requests) > 4: requests.popitem(last=False)
    def done(generation, pixbuf, size, error, file_bytes=None):
        nonlocal last_presented, previous_ready, frame_order_correct
        current = generation == window._still_generation
        requested_index = window._play_requested_index
        result = original_done(generation, pixbuf, size, error, file_bytes)
        if current:
            if error: abort.append(error)
            row = {'generation': generation, 'phase': phase,
                   'index': requested_index if requested_index is not None else window._preview_index,
                   'ready': time.monotonic(), 'present': None, 'paint': None,
                   'latency': time.monotonic() - requests[generation]}
            rows.append(row); by_generation[generation] = row
            while len(by_generation) > 4: by_generation.popitem(last=False)
            if phase == 'playback' and requested_index is not None and window._playing:
                counts['ready'] += 1
                if previous_ready is not None:
                    frame_order_correct &= row['index'] == (previous_ready + 1) % report['sequence_frame_count']
                previous_ready = row['index']
            if requested_index is None: last_presented = row
        return result
    def present():
        nonlocal last_presented, previous_presented, presented_order_correct
        generation = window._play_ready[0]
        original_present()
        if args.concurrent_exports and window._preview_index in (0, 57, 114):
            import hashlib
            key = str(window._preview_index)
            if key not in report['preview_pixel_samples']:
                pixbuf = window.preview_pixbuf
                report['preview_pixel_samples'][key] = {
                    'sha256': hashlib.sha256(pixbuf.get_pixels()).hexdigest(),
                    'width': pixbuf.get_width(), 'height': pixbuf.get_height(),
                    'rowstride': pixbuf.get_rowstride()}
        if window._preview_path != window._preview_frames[window._source_preview_index(window._preview_index)]:
            abort.append('Presented source frame disagrees with the output time map')
        last_presented = by_generation[generation]
        last_presented['present'] = time.monotonic()
        if phase == 'playback':
            index = window._preview_index
            counts['presented'] += 1
            if previous_presented is not None:
                presented_order_correct &= index == (previous_presented + 1) % report['sequence_frame_count']
            previous_presented = index
            timing = window._preview_timing
            if timing is not None and index >= timing.moving_frames: counts['held'] += 1
        clock = window.get_frame_clock()
        last_presented['frame_time_us'] = clock.get_frame_time()
        last_presented['refresh_us'], last_presented['predicted_us'] = clock.get_refresh_info(clock.get_frame_time())
    window._request_still_preview, window._still_preview_done = request, done
    window._present_playback_frame = present
    def paint(_clock):
        nonlocal previous_paint, maximum_paint_gap, maximum_loop_gap
        if last_presented is not None and last_presented['paint'] is None:
            last_presented['paint'] = time.monotonic()
            if last_presented['phase'] == 'playback':
                counts['painted'] += 1
                if not window.is_active(): counts['unfocused_paints'] += 1
                if previous_paint is not None:
                    gap = last_presented['paint'] - previous_paint['paint']
                    maximum_paint_gap = max(maximum_paint_gap, gap)
                    if previous_paint['index'] == report['sequence_frame_count'] - 1 and last_presented['index'] == 0:
                        counts['loops'] += 1; loop_gaps.append(gap * 1000)
                        maximum_loop_gap = max(maximum_loop_gap, gap)
                previous_paint = last_presented
    window.get_frame_clock().connect('after-paint', paint)
    focus_seconds = {'focused': 0., 'unfocused': 0.}
    last = time.monotonic()
    def beat():
        nonlocal last
        now = time.monotonic()
        if phase == 'playback': focus_seconds['focused' if window.is_active() else 'unfocused'] += now-last
        beats.append((phase, now-last)); last=now
        return True
    GLib.timeout_add(16, beat)
    def sample_memory():
        nonlocal minimum_available, scope_peak, scope_sampled_peak, scope_sample_count, scope_history_filled_at
        last_scope_sample = -1.
        while not stopped.wait(.05):
            gui,total,swap,children = process_memory(os.getpid())
            available = read_kib(Path('/proc/meminfo'), {'MemAvailable'})['MemAvailable']
            if gui <= 0: raise RuntimeError('Cannot sample GUI memory')
            disk_bytes = 0
            for path in (window._preview_cache_root() / 'playback').rglob('*'):
                try:
                    if path.is_file(): disk_bytes += path.stat().st_size
                except FileNotFoundError: pass
            samples.append({'disk_bytes': disk_bytes, 'time':time.monotonic()-started,'phase':phase,'gui_kib':gui,'total_kib':total,
                            'swap_kib':swap,'available_kib':available,'children':children})
            counts['samples'] += 1
            for key, value in (('gui_kib', gui), ('total_kib', total), ('swap_kib', swap), ('disk_bytes', disk_bytes)):
                peaks[key] = max(peaks[key], value)
            minimum_available = min(minimum_available, available)
            if scope is not None:
                scope_peak = max(scope_peak, int((scope/'memory.peak').read_text()))
                current = int((scope/'memory.current').read_text())
                if current > 1536*1024**2: abort.append('App-scope charged memory exceeded the 1536 MiB diagnostic stop')
                if int((scope/'memory.swap.current').read_text()): abort.append('Unexpected app-scope swap')
                now = time.monotonic()-started
                new_peak = scope_sampled_peak is None or current > scope_sampled_peak['current_bytes']
                if new_peak or now-last_scope_sample >= 1:
                    snapshot = charged_memory(scope, current, scope_peak)
                    snapshot.update(time=now, phase=phase, aggregate_rss_bytes=total*1024)
                    scope_sample_count += 1
                    if new_peak: scope_sampled_peak = snapshot
                    if now-last_scope_sample >= 1:
                        scope_samples.append(snapshot); last_scope_sample = now
                        if scope_history_filled_at is None and len(scope_samples) == TELEMETRY_LIMIT:
                            scope_history_filled_at = now
            reason = stop_reason(total,available)
            if disk_bytes > playback.CACHE_MAX_BYTES: reason = 'Playback disk budget exceeded'
            if reason and not abort:
                abort.append(reason)
                runner=window._still_runner
                if runner: runner.cancel()
                cache = window._playback_cache
                if cache is not None: cache.cancel()
    def sample():
        try:
            sample_memory()
        except Exception as error:
            abort.append(f'Memory monitor failed: {error}')
    sampler=threading.Thread(target=sample,daemon=True);sampler.start()
    def stage(name):
        nonlocal phase
        phase=name;print(json.dumps({'phase':phase,'seconds':round(time.monotonic()-started,2)}),flush=True)
    def pause(seconds):
        end=time.monotonic()+seconds
        return lambda:time.monotonic()>=end, seconds+2
    def idle():return window._still_runner is None and window._still_pending is None and not window._thumbnail_pending
    def checkpoint(label):
        nonlocal checkpoint_time, checkpoint_paints
        gui,total,swap,_=process_memory(os.getpid())
        checkpoints.append({'label':label,'gui_mib':gui/1024,'total_mib':total/1024,'swap_mib':swap/1024})
        now = time.monotonic()
        recent = [s for s in samples.copy() if s['time'] >= now - started - 60 and s['phase'] == 'playback']
        checkpoints[-1].update(fd_count=len(list(Path('/proc/self/fd').iterdir())),
                              threads=read_kib(Path('/proc/self/status'), {'Threads'})['Threads'])
        if scope is not None:
            checkpoints[-1].update(charged_history_entries=len(scope_samples),
                                   charged_history_filled_at=scope_history_filled_at)
            checkpoints[-1]['charged_memory'] = charged_memory(
                scope, int((scope/'memory.current').read_text()), int((scope/'memory.peak').read_text()))
        if args.profile_memory:
            info = libc.mallinfo2()
            checkpoints[-1]['allocation'] = {
                'python_bytes': tracemalloc.get_traced_memory()[0],
                'trace_overhead_bytes': tracemalloc.get_tracemalloc_memory(),
                'glibc_used_bytes': info.uordblks, 'glibc_free_bytes': info.fordblks,
                'glibc_mmap_bytes': info.hblkhd,
                'smaps_kib': read_kib(Path('/proc/self/smaps_rollup'), {'Rss', 'Pss', 'Anonymous', 'Private_Dirty'}),
            }
            cache = window._playback_cache
            worker = cache._worker if cache is not None else None
            if worker is not None and worker.process.poll() is None:
                checkpoints[-1]['allocation']['worker_kib'] = read_kib(Path(f'/proc/{worker.process.pid}/status'), {'VmRSS', 'VmData', 'VmSwap'})
            if label in ('before_prepare', 'reset', 'after_gc', 'after_trim'):
                snapshot = tracemalloc.take_snapshot()
                (output/f'{label}-python-retention.txt').write_text('\n'.join(str(row) for row in snapshot.compare_to(trace_baseline, 'lineno')[:30]))
        if label.startswith('playback_'):
            checkpoints[-1].update(painted_frames=counts['painted'], loops=counts['loops'],
                interval_fps=(counts['painted']-checkpoint_paints)/(now-checkpoint_time),
                presented_frames=counts['presented'], held_frames=counts['held'],
                unfocused_paints=counts['unfocused_paints'], active=window.is_active(),
                gui_last_minute_median_mib=statistics.median(s['gui_kib'] for s in recent)/1024,
                aggregate_last_minute_peak_mib=max(s['total_kib'] for s in recent)/1024)
            checkpoint_time, checkpoint_paints = now, counts['painted']
        print(json.dumps(checkpoints[-1]),flush=True)
    def actions():
        nonlocal checkpoint_time, checkpoint_paints
        stage('baseline');yield pause(2);checkpoint('baseline')
        stage('import');window._drop_folder(None,Gio.File.new_for_path(str(input_root)),0,0)
        yield lambda:not window._scan_busy,30
        index = 0 if args.long_sequence else next(i for i,s in enumerate(window.sequences) if s.first_number==1290001 and s.frame_count==115)
        if args.retime_nodes: index = max(range(len(window.sequences)), key=lambda i: window.sequences[i].frame_count)
        report['sequence_frame_count'] = window.sequences[index].frame_count
        report['first_source_path'] = str(window.sequences[index].frames[0])
        window._pick_clip(index);window.tabs['Framing'].set_active(True)
        window.preview_slider.set_value(0)
        yield idle,30
        if args.concurrent_exports:
            configure(window, index, output)
        else:
            window._preset_crop(9,16)
        yield pause(.2)
        if args.timing_speed is not None or args.retime_nodes:
            window.tabs['Timing'].set_active(True)
            window.retime_tool.set_active(True)
            window.retime_enabled.set_active(True)
            if args.retime_nodes:
                from dataclasses import asdict, replace
                sequence = window.sequences[index]
                window._set_timing_settings(replace(window._settings(), trim_start=11,
                    trim_end=sequence.frame_count-13, hold_seconds=1))
                window.retime_editor._example()
                window.preview_slider.set_value(0)
                report['timing_settings'] = asdict(window._settings())
                report['map_points'] = len(window._preview_timing.curve.positions)
            else:
                window.retime_speed.set_value(args.timing_speed)
            report['source_frame_count'] = window.sequences[index].frame_count
            report['sequence_frame_count'] = window._preview_count()
            report['timing_speed'] = args.timing_speed
            report['output_duration'] = window._preview_timing.duration
            yield idle,30
        if args.deflicker:
            from dataclasses import asdict, replace
            window.tabs['Timing'].set_active(True); window.deflicker_tool.set_active(True)
            editor=window.deflicker_editor
            stage('deflicker_analysis');begin=time.monotonic()
            window._set_timing_settings(replace(window._settings(), deflicker_enabled=True,
                deflicker_region=None if args.concurrent_exports else (64,864,230,400), deflicker_strength=.6, deflicker_window=31))
            yield lambda:editor.ready or editor._failed_key is not None,180
            assert editor.ready,editor.status.get_text()
            report['analysis_seconds']=time.monotonic()-begin
            report['deflicker_settings']=asdict(window._settings())
            editor.compare.set_active(True);window.preview_slider.set_value(0)
            yield idle,30
            report['sequence_frame_count']=window._preview_count()
        crop=window._crop_rect();checkpoint('before_prepare')
        stage('prepare');begin=time.monotonic();window.play_button.set_active(True)
        yield lambda:window._playback_cache is not None or not window._playing,90
        assert window._playback_cache is not None,window.preview_label.get_label()
        cache=window._playback_cache
        report['prepare_seconds']=time.monotonic()-begin
        report['cache_bytes']=os.fstat(cache.fd).st_size
        report['source_size']=cache.source_size;report['display_size']=[cache.width,cache.height]
        if args.long_sequence or args.retime_nodes:
            stage('long_seeks');window.play_button.set_active(False)
            targets = (23, 24, 47, 1200, 1223, 2599, 0) if args.long_sequence else (
                0, window._preview_count()//2, window._preview_count()-2, window._preview_count()-1, 0)
            for target in targets:
                target = min(target, window._preview_count() - 1)
                window.preview_slider.set_value(target)
                yield idle,20
                assert window._preview_index == target and window._preview_path == window._preview_frames[window._source_preview_index(target)]
                assert window._preview_size == cache.source_size and not window._still_error
                checkpoint(f'seek_{target}')
            report['seek_indices'] = list(targets)
            window.play_button.set_active(True)
        else:
            stage('first_pass');begin=time.monotonic()
            yield lambda:window._preview_index == window._preview_count() - 1,45
            report['first_pass_seconds']=time.monotonic()-begin
        stage('playback');begin=time.monotonic()
        checkpoint_time, checkpoint_paints = begin, counts['painted']
        if args.concurrent_exports:
            yield from exercise(window, output, report, counts)
            cache = window._playback_cache
            checkpoint('playback_workload_end')
        interval = 60 if args.seconds > 180 else 10
        for elapsed in range(0, args.seconds, interval):
            step = min(interval, args.seconds-elapsed)
            yield pause(step);checkpoint(f'playback_{elapsed+step}s')
            assert window._playing and window._playback_cache is cache
            if gpu_backend != 'cpu':
                worker=cache._worker
                assert worker is not None and worker.backend==gpu_backend and worker.process.poll() is None
                gpu_pids.add(worker.process.pid)
                assert len(gpu_pids)==1, 'Worker restarted during sequential GPU playback'
                assert 'timelapse-'+gpu_backend+'.so' in Path(f'/proc/{worker.process.pid}/maps').read_text()

            assert window._crop_rect()==crop
        report['playback_seconds']=time.monotonic()-begin
        stage('pause');window.play_button.set_active(False);yield idle,20
        assert window._playback_cache is cache
        stage('resume');window.play_button.set_active(True)
        assert window._playback_cache is cache and not window._playback_building
        yield pause(5)
        stage('capture');window.play_button.set_active(False);yield idle,20;yield pause(.1)
        assert not window.preview_label.get_text().startswith(('Buffering', 'Preparing'))
        if args.profile_memory:
            report['capture_skipped'] = 'Memory diagnosis excludes screenshot allocations'
        else:
            paintable=Gtk.WidgetPaintable.new(window);snapshot=Gtk.Snapshot()
            paintable.snapshot(snapshot,window.get_width(),window.get_height())
            node = snapshot.to_node()
            if node is None:
                report['capture_skipped'] = 'Window has no drawable render node (hidden or unavailable)'
            else:
                window.get_renderer().render_texture(node,None).save_to_png(str(output/'framing.png'))
        stage('clip_change')
        if args.long_sequence: window._reset_project()
        else: window._pick_clip((index+1)%len(window.sequences))
        yield lambda:cache.fd is None and getattr(window, '_playback_closing', 0)==0,20
        assert window._playback_cache is None and not window._playing
        stage('reset');window._reset_project();yield idle,20;yield pause(3);checkpoint('reset')
        assert not list((window._preview_cache_root()/'playback').glob('session-*'))
        if args.deflicker:
            assert not list((window._preview_cache_root()/'deflicker').glob('deflicker-*'))
        if args.profile_memory:
            stage('diagnostic_gc');report['diagnostic_gc_collected'] = gc.collect()
            yield pause(1);checkpoint('after_gc')
            stage('diagnostic_trim');report['diagnostic_malloc_trim'] = libc.malloc_trim(0)
            yield pause(1);checkpoint('after_trim')
    iterator=actions();waiting=None;deadline=started+args.seconds+180
    def drive():
        nonlocal waiting,deadline
        try:
            if abort:raise RuntimeError(abort[0])
            if time.monotonic()-started>args.seconds+180:raise TimeoutError('Overall timeout')
            if waiting is not None:
                if time.monotonic()>deadline:raise TimeoutError(phase)
                if not waiting():return True
            waiting,timeout=next(iterator);deadline=time.monotonic()+timeout;return True
        except StopIteration:report['completed']=True
        except Exception as error:report.update(completed=False,failure=str(error))
        loop.quit();return False
    GLib.timeout_add(5,drive)
    try:loop.run()
    finally:
        window._cancel()
        window.play_button.set_active(False);window._stop_background_work();window.destroy()
        stopped.set();sampler.join(timeout=2)
    selected=[r for r in rows if r['phase']=='playback']
    paints=[r['paint'] for r in selected if r['paint'] is not None]
    duration=report.get('playback_seconds',1)
    report.update(checkpoints=checkpoints, disk_peak_bytes=peaks['disk_bytes'],gui_peak_mib=peaks['gui_kib']/1024,
                  aggregate_peak_mib=peaks['total_kib']/1024, minimum_host_available_mib=minimum_available/1024,
                  max_gui_swap_mib=peaks['swap_kib']/1024, ready_frames=counts['ready'],painted_frames=counts['painted'],
                  painted_fps=counts['painted']/duration, frame_order_correct=frame_order_correct,
                  presented_frames=counts['presented'], presented_order_correct=presented_order_correct,
                  held_presentations=counts['held'], unfocused_paints=counts['unfocused_paints'],
                  focus_seconds=focus_seconds, focus_note='Focus is recorded as context; it does not prove the window is unobscured.',
                  ready_latency=distribution([r['latency'] for r in selected]),
                  paint_intervals=distribution([b-a for a,b in zip(paints,paints[1:])]),
                  heartbeat=distribution([v for p,v in beats if p=='playback']),
                  loop_count=counts['loops'], loop_paint_gaps_ms=list(loop_gaps),
                  lifetime_max_paint_gap_ms=maximum_paint_gap*1000, lifetime_max_loop_gap_ms=maximum_loop_gap*1000,
                  telemetry={'limit_per_ring':TELEMETRY_LIMIT, 'retained_frames':len(rows), 'retained_memory_samples':len(samples),
                             'total_memory_samples':counts['samples'], 'retained_heartbeats':len(beats),
                             'request_map_size':len(requests), 'generation_map_size':len(by_generation),
                             'note':'Counts, peaks, frame order and maxima cover the whole run. Distributions and raw samples cover retained tails only; checkpoints cover every minute in long runs.'})
    assert len(requests) <= 4 and len(by_generation) <= 4
    assert all(len(ring) <= TELEMETRY_LIMIT for ring in (rows, samples, beats, loop_gaps, scope_samples))
    assert (scope_history_filled_at is not None) == (len(scope_samples) == TELEMETRY_LIMIT)
    if counts['ready'] == len(selected):
        assert counts['painted'] == len(paints)
    report['target_met']=report['completed'] and report['painted_fps']>=23.5 and report['frame_order_correct'] and report['presented_order_correct']
    if scope is not None:
        report['gpu_scope'].update(peak_mib=scope_peak/1024**2, events_after=(scope/'memory.events').read_text(),
                                   sequential_worker_pids=sorted(gpu_pids), sampled_peak=scope_sampled_peak,
                                   composition_samples=scope_sample_count,
                                   history_filled_at=scope_history_filled_at,
                                   composition_note='At most 2048 one-second tail samples, plus initial/minute/reset and maximum sampled-current snapshots. Reads are not atomic; categories describe nearby usage, not necessarily the kernel-recorded peak instant. Subcategories overlap; do not sum all memory.stat fields.')
        report['gpu_scope']['pressure_after'] = (scope/'memory.pressure').read_text()
        assert (scope/'memory.high').read_text().strip() == report['gpu_scope']['memory_high']
        report['gpu_scope']['events_delta'] = memory_events_delta(
            report['gpu_scope']['events_before'], report['gpu_scope']['events_after'], report['gpu_scope']['memory_high'])
    report['inventory_after']=inventory(source)
    assert before==report['inventory_after']
    (output/'results.json').write_text(json.dumps(report,indent=2)+'\n')
    (output/'samples.json').write_text(json.dumps({'memory':list(samples),'frames':list(rows),
                                                'charged_memory':list(scope_samples)})+'\n')
    print(json.dumps(report),flush=True)
    if not report['completed']:raise SystemExit(1)


if __name__=='__main__':main()
