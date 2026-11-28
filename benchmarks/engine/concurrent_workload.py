"""Export workflow regression (historical filename); leaves production locking intact."""
from collections import deque
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import shutil
import time

from gui_catalog_benchmark import distribution


def configure(window, index, output):
    from timelapse_maker.project import SequenceRef
    ref = SequenceRef.of(window.sequences[index])
    settings = replace(window._settings(), codec_id='prores_mov', scale='custom',
                       custom_width=3840, custom_height=2160, input_fps=24, output_fps=24,
                       crop_enabled=True, crop_x=280, crop_y=158, crop_width=4032, crop_height=2268)
    project = replace(window._project_from_ui(), settings=settings, crops=(), timings=(),
                      selected_sequences=(ref,), active_sequence=ref, output_folder=str(output/'cpu'))
    window.history.commit(project)
    window._apply_project(project)


def exercise(window, output, report, counts):
    from timelapse_maker import app as module
    from timelapse_maker.project import load_project
    GLib = module.GLib
    result = report['export_workflow'] = {'calls': [], 'segments': [], 'messages': []}
    result['policy'] = 'export-is-final-step'
    result['settings'] = asdict(window._settings())
    original_runner, original_finished = module.FFmpegRunner, window._render_finished
    segment = None
    last = time.monotonic()

    class RecordingRunner(original_runner):
        def run(self, command, total_frames=None, on_progress=None, on_log=None):
            if self is not window.runner:
                return super().run(command, total_frames, on_progress, on_log)
            kind = 'preflight' if '--preflight' in command else 'analysis' if '--analyze-luminance' in command else 'encode'
            row = {'kind': kind, 'command': command, 'started': time.monotonic(), 'frame': 0, 'logs': []}
            assert len(result['calls']) < 12
            result['calls'].append(row)
            if kind == 'encode':
                curve = Path(command[command.index('--exposure-file')+1])
                saved = output / f'curve-{len(result["calls"])}.ptm'
                shutil.copyfile(curve, saved)
                row['saved_curve'] = str(saved)
            def progress(frame, total):
                row['frame'] = frame
                if on_progress: on_progress(frame, total)
            def log(message):
                row['logs'] = (row['logs'] + [message])[-32:]
                if on_log: on_log(message)
            try:
                row['returncode'] = super().run(command, total_frames, progress, log)
                return row['returncode']
            finally:
                row['seconds'] = time.monotonic()-row['started']

    def finished(message):
        result['messages'].append(message)
        original_finished(message)

    def beat():
        nonlocal last
        now = time.monotonic()
        if segment is not None:
            delta = now-last
            segment['beats'].append(delta)
            segment['max_heartbeat_seconds'] = max(segment['max_heartbeat_seconds'], delta)
            segment['focused_seconds' if window.is_active() else 'unfocused_seconds'] += delta
            if window.preview_label.get_text().startswith('Buffering'):
                segment['buffering_seconds'] += delta
        last = now
        return True

    def start(name):
        nonlocal segment, last
        last = time.monotonic()
        segment = dict(name=name, start=last, painted_start=counts['painted'],
                       beats=deque(maxlen=2048), buffering_seconds=0., focused_seconds=0.,
                       unfocused_seconds=0., max_heartbeat_seconds=0.)
        print(json.dumps({'workload': name}), flush=True)

    def end():
        nonlocal segment
        segment['seconds'] = time.monotonic()-segment['start']
        segment['painted_frames'] = counts['painted']-segment.pop('painted_start')
        segment['painted_fps'] = segment['painted_frames']/segment['seconds']
        segment['heartbeat'] = distribution(segment.pop('beats'))
        result['segments'].append(segment)
        print(json.dumps(segment), flush=True)
        segment = None

    def pause(seconds):
        until = time.monotonic()+seconds
        return lambda: time.monotonic() >= until, seconds+2

    module.FFmpegRunner = RecordingRunner
    window._render_finished = finished
    timer = GLib.timeout_add(16, beat)
    try:
        start('baseline'); yield pause(10); end()
        cache = window._playback_cache
        window._render_selected()
        assert not window._playing and not window.play_button.get_sensitive() and not result['calls']
        window.play_button.set_active(True)
        assert not window._playing  # Programmatic requests cannot bypass the disabled button.
        window._cancel()
        assert not window._rendering and not window._playing and window.play_button.get_sensitive() and not result['calls']
        result['preparation_cancel_started_no_worker'] = True
        window.play_button.set_active(True)
        for backend in ('cpu', 'cuda'):
            os.environ['TIMELAPSE_BACKEND'] = backend
            window.output_entry.set_text(str(output/backend))
            start(backend+'_export')
            previous_calls = len(result['calls'])
            window._render_selected()
            assert window._rendering
            active = window.runner
            window._render_selected()
            assert window.runner is active
            assert not window._playing and not window.play_button.get_sensitive()
            yield lambda: any(row['kind']=='encode' and 'returncode' not in row
                              for row in result['calls'][previous_calls:]), 30
            assert cache.fd is None and window._playback_closing==0
            window.play_button.set_active(True)
            assert not window._playing and not window.play_button.get_active()
            result['export_blocks_playback'] = True
            if backend == 'cpu':
                snapshot = window._project_from_ui()
                window._write_project(output/'saved-during-export.tlmaker')
                yield lambda: not window._saving, 15
                assert load_project(output/'saved-during-export.tlmaker') == snapshot
                result['project_saved_during_export'] = window._rendering
                assert result['project_saved_during_export']
            yield lambda: not window._rendering, 90
            assert result['messages'][-1] == 'Render queue finished.', result['messages'][-1]
            assert len(list((output/backend).glob('*.mov'))) == 1
            assert not window._playing and window.play_button.get_sensitive()
            end()
            window.play_button.set_active(True)
            yield lambda: window._playback_cache is not None, 20
            cache = window._playback_cache
            start(backend+'_recovery'); yield pause(10); end()
            assert window._playing and window._playback_cache is cache

        os.environ['TIMELAPSE_BACKEND'] = 'cpu'
        window.output_entry.set_text(str(output/'cpu'))
        destination = next((output/'cpu').glob('*.mov'))
        before = destination.stat()
        start('cancel_replacement')
        previous_calls = len(result['calls'])
        window._render_selected()
        assert not window._playing and not window.play_button.get_sensitive()
        yield lambda: any(row['kind']=='encode' and row['frame']>=5 and 'returncode' not in row
                          for row in result['calls'][previous_calls:]) or not window._rendering, 30
        assert window._rendering, result['messages']
        begin = time.monotonic(); window._cancel()
        yield lambda: not window._rendering, 5
        result['cancel_seconds'] = time.monotonic()-begin
        assert result['messages'][-1] == 'Render cancelled.'
        after = destination.stat()
        assert (before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns)
        assert not list(output.rglob('.ptm-job-*'))
        result['cancel_preserved_destination_stat'] = True
        end()
        assert not window._playing and window.play_button.get_sensitive()
        window.play_button.set_active(True)
        yield lambda: window._playback_cache is not None, 20
        cache = window._playback_cache
        start('cancel_recovery'); yield pause(5); end()
        assert window._playing and window._playback_cache is cache
        assert window._playing and window._playback_cache is cache
        result['completed'] = True
    finally:
        GLib.source_remove(timer)
        module.FFmpegRunner = original_runner
        window._render_finished = original_finished
