from __future__ import annotations

from collections import deque
from contextlib import ExitStack, contextmanager
from collections.abc import Callable
import os
from pathlib import Path
import shutil
import subprocess
import threading
import tempfile
import struct
import atexit


from ._scratch import scratch_directory, scratch_fds
from .resources import profile, worker_threads


ProgressCallback = Callable[[int, int | None], None]
LogCallback = Callable[[str], None]
STDERR_TAIL_LINES = 200


def _worker_environment(command, active):
    """Apply stage limits in the spawned worker only, preserving stricter qualification caps."""
    if '--ptm-native=1' not in command:
        return None
    from .hardware import validate_worker_backend
    validate_worker_backend(command)
    return {**os.environ, 'TIMELAPSE_THREADS': str(worker_threads(active))}


def parse_progress_line(line: str) -> tuple[str, str] | None:
    if "=" not in line:
        return None
    key, value = line.strip().split("=", 1)
    return key.strip(), value.strip()


class FFmpegRunner:
    persistent = False
    background = False   # BackgroundRunner: speculative work that must yield to the user's own

    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        self._cancelled = threading.Event()
        self._output_color_space: str | None = None
        self._watchdog_process: subprocess.Popen[str] | None = None
        self._watchdog_lock = threading.Lock()

    @property
    def output_color_space(self) -> str | None:
        """Matrix negotiated before encoding by the last successful native render."""
        return None if self._cancelled.is_set() else self._output_color_space

    def cancel(self) -> None:
        self._cancelled.set()
        process = self.process
        if process is None:
            return
        with self._watchdog_lock:
            if process.poll() is not None or self._watchdog_process is process:
                return
            self._watchdog_process = process
        process.terminate()
        try:
            threading.Thread(target=_kill_after_timeout, args=(process,), daemon=False).start()
        except RuntimeError:
            if process.poll() is None:
                process.kill()

    def run(
        self,
        command: list[str],
        total_frames: int | None = None,
        on_progress: ProgressCallback | None = None,
        on_log: LogCallback | None = None,
    ) -> int:
        self._output_color_space = None
        if self._cancelled.is_set():
            return -15
        scratch = ExitStack()
        preflight = "--preflight" in command and command[command.index("--preflight") + 1] == "1"
        if "--ptm-native=1" in command and not preflight:
            temporary = Path(command[command.index("--temporary") + 1])
            destination = Path(command[command.index("--output") + 1])
            directory = temporary.parent
            if not directory.name.startswith(".ptm-job-") or directory.parent.resolve() != destination.parent.resolve():
                raise ValueError("Native temporary directory must belong to this export")
            scratch.enter_context(scratch_directory(directory.parent, ".ptm-job-", name=directory.name,
                                                  recoverable=not self.persistent))
        result = None
        try:
            with _filter_files(command) as prepared:
                result = self._run(prepared, total_frames, on_progress, on_log)
                return result
        finally:
            # Callback failures must not leave a writer alive during temporary-file cleanup.
            if (self.process is not None and self.process.poll() is None
                    and not (self.persistent and result == 0 and not self._cancelled.is_set())):
                self.cancel()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            scratch.close()

    def _start(self, command):
        active = profile()
        delivery = getattr(self, 'delivery', None)
        if delivery is not None:
            delivery.check_worker(command, self._cancelled.is_set)
            active = delivery.budget(active)
        command = _with_progress(command)
        if self.background or active.lower_priority:
            command = _with_low_priority(command)
        command = _with_memory_scope(command)
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        environment, descriptors = _worker_environment(command, active), scratch_fds()
        with ExitStack() as stack:
            if environment is not None:
                environment.pop('TIMELAPSE_YIELD_FD', None)
                fd = delivery.duplicate() if delivery else None
                if fd is not None:
                    stack.callback(os.close, fd)
                    environment['TIMELAPSE_YIELD_FD'] = str(fd)
                    descriptors = (*descriptors, fd)
            self.process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                pass_fds=descriptors,
                env=environment,
                bufsize=1,
                creationflags=creation_flags,
            )
        if self._cancelled.is_set():
            self.cancel()

    def inspect(self, command, *, timeout):
        """One read-only, bounded native report. Keep the queue's cancellation handle and leases."""
        if self.persistent or command[1:2] != ['--inspect-video'] or '--ptm-native=1' not in command:
            raise ValueError('Video inspection requires a one-shot native worker.')
        if self._cancelled.is_set():
            raise ValueError('Video inspection cancelled.')
        self._start(command)
        try:
            report, errors = self.process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ValueError('Video inspection timed out.') from None
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.communicate()
        if self._cancelled.is_set():
            raise ValueError('Video inspection cancelled.')
        if self.process.returncode:
            raise ValueError(errors.strip()[-1024:] or 'Video inspection failed.')
        if len(report) > 128 * 1024:
            raise ValueError('Video inspection report exceeds 128 KiB.')
        return report

    def _run(self, command, total_frames, on_progress, on_log) -> int:
        if self._cancelled.is_set():
            return -15
        self._start(command)
        assert self.process.stdout is not None
        stderr_lines: deque[str] = deque(maxlen=STDERR_TAIL_LINES)
        stderr_thread = threading.Thread(target=_drain, args=(self.process.stderr, stderr_lines), daemon=True)
        stderr_thread.start()
        native = (tuple(command[1:3]) in (('--ptm-native=1', '--input'), ('--ptm-native=1', '--convert-video'))
                  or len(command) > 3 and command[1] == '--combined' and command[3] == '--ptm-native=1')
        capture_matrix = native and '--encoder' in command and '--preflight' not in command
        matrix = None

        for line in self.process.stdout:
            parsed = parse_progress_line(line)
            if parsed is None:
                continue
            key, value = parsed
            if key == "output_color_space" and capture_matrix:
                if not value or len(value) > 32 or matrix is not None and matrix != value:
                    raise ValueError("Invalid or conflicting native colour matrix report.")
                matrix = value
            elif key == "frame" and value.isdigit() and on_progress:
                on_progress(int(value), total_frames)
            elif key == "sequence" and value.isdigit() and on_log:
                on_log(f"Processing sequence {value}")
            elif key == "progress" and value == "end" and on_progress and total_frames:
                on_progress(total_frames, total_frames)
            if self._cancelled.is_set():
                break

        if self._cancelled.is_set() and self.process.poll() is None:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()

        return_code = self.process.wait()
        stderr_thread.join(timeout=1)
        stderr = "".join(stderr_lines)
        if stderr.strip() and (return_code != 0 or on_log):
            if on_log:
                on_log(stderr.strip())
        if return_code == 0:
            self._output_color_space = matrix
        return return_code


class PreviewWorkerRunner(FFmpegRunner):
    """One sequential cache worker; cancellation ends its context and requires a fresh runner."""
    persistent = True

    def __init__(self, backend):
        super().__init__()
        if backend not in {'cpu', 'cuda', 'hip'}:
            raise ValueError('Preview worker requires an explicit CPU/CUDA/HIP backend')
        self.backend = backend
        self._configuration = None
        self._profile = None
        self._stderr_lines = deque(maxlen=STDERR_TAIL_LINES)
        self._stderr_thread = None
        self._log_end = threading.Event()
        self._request_lock = threading.Lock()

    def run(self, command, total_frames=None, on_progress=None, on_log=None):
        if not self._request_lock.acquire(blocking=False):
            raise ValueError('Preview worker already has a request')
        try:
            command = list(command)
            frames = int(command[command.index('--frames')+1])
            cache = '--preview-cache' in command and command[command.index('--preview-cache')+1] == '1'
            still = ('--preview-cache' not in command and '--still-preview' in command
                     and command[command.index('--still-preview')+1] == '1')
            if not (cache and 1 <= frames <= 24 or still and frames == 1):
                raise ValueError('Preview worker accepts only still previews or cache windows of at most 24 frames')
            command[command.index('--backend')+1] = self.backend
            return super().run(command, total_frames, on_progress, on_log)
        finally:
            if self.process is not None and self.process.poll() is not None:
                self._cancelled.set()
                self._release()
            self._request_lock.release()

    def _run(self, command, total_frames, on_progress, on_log):
        configuration = _worker_configuration(command)
        if self._configuration is not None and configuration != self._configuration:
            raise ValueError('Preview worker configuration changed')
        payload = b''.join(os.fsencode(arg)+b'\0' for arg in command[1:])
        if not payload or len(payload) > 65536 or len(command) > 128 or any(not arg or '\0' in arg for arg in command[1:]):
            raise ValueError('Preview request exceeds its argument/64 KiB limit')
        self._stderr_lines.clear()
        self._log_end.clear()
        if self.process is None:
            startup = [configuration[0], '--preview-worker', '--ptm-native=1', *configuration[1:]]
            self._profile = profile()
            if self._profile.lower_priority:
                startup = _with_low_priority(startup)
            self.process = subprocess.Popen(_with_memory_scope(startup), stdin=subprocess.PIPE,
                                            env=_worker_environment(startup, self._profile),
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace", bufsize=1)
            self._configuration = configuration
            self._stderr_thread = threading.Thread(target=_drain_worker, args=(self.process.stderr, self._stderr_lines, self._log_end),
                                                   daemon=True)
            self._stderr_thread.start()
            if self._cancelled.is_set(): self.cancel()
            if self.process.stdout.readline().strip() != 'worker_ready=1':
                self.close()
                raise ValueError('Preview worker failed to start: '+''.join(self._stderr_lines)[-1000:])
        if self._cancelled.is_set(): return -15
        try:
            self.process.stdin.buffer.write(struct.pack('<I', len(payload))+payload)
            self.process.stdin.buffer.flush()
        except (BrokenPipeError, OSError):
            self.process.wait()
            raise ValueError('Preview worker stopped before accepting the request') from None
        for line in self.process.stdout:
            parsed = parse_progress_line(line)
            if parsed is None: continue
            key, value = parsed
            if key == 'frame' and value.isdigit() and on_progress:
                on_progress(int(value), total_frames)
            elif key == 'worker_result':
                result = int(value)
                if result: self.process.wait(); self._stderr_thread.join(timeout=1)
                # stderr is drained separately: wait for this request's lines (source_size=...) to arrive.
                self._log_end.wait(timeout=2)
                if on_log and self._stderr_lines: on_log(''.join(self._stderr_lines).strip())
                return result
        self.process.wait()
        self._stderr_thread.join(timeout=1)
        if on_log: on_log(''.join(self._stderr_lines).strip())
        return self.process.returncode or 1

    def _release(self):
        if self._stderr_thread: self._stderr_thread.join(timeout=1)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream and not stream.closed: stream.close()

    def close(self):
        self.cancel()
        if self.process is not None:
            try: self.process.wait(timeout=3)
            except subprocess.TimeoutExpired: self.process.kill(); self.process.wait()
            self._release()


def _worker_configuration(command):
    keys = ('--backend', '--memory-mib', '--vram-mib', '--gpu-dir')
    return [command[0], *[part for key in keys for part in (key, command[command.index(key)+1])]]


STILL_WORKER_IDLE_SECONDS = 20.0
# The native worker refuses these in still requests; such stills render one-shot.
_ONE_SHOT_STILL_FLAGS = frozenset({
    '--output-region', '--pan-start', '--pan-end', '--pan-motion', '--pan-moving', '--pan-frame', '--geometry-inverse',
    '--geometry-source', '--geometry-border', '--geometry-pieces', '--warp-grid', '--warp-points',
    '--lens-stages', '--denoise-frames', '--stabilize-file'})
_still_lock = threading.Lock()
_still_worker = None
_still_timer = None
_still_request = None   # the StillRunner whose still the shared worker is rendering


class StillRunner(FFmpegRunner):
    """Per-still request: plain still previews go to one shared CPU worker, everything else one-shot.

    cancel() stops the shared worker only while it renders this request, as a one-shot still would stop:
    a superseded still must not delay the next one. An idle worker stays.
    """

    def cancel(self):
        super().cancel()
        worker = _still_worker
        if _still_request is self and worker is not None:
            worker.cancel()   # _run_still then discards it; the next still starts a fresh worker

    def run(self, command, total_frames=None, on_progress=None, on_log=None):
        if self._cancelled.is_set():
            return -15
        if (os.environ.get('TIMELAPSE_STILL_WORKER') != '0' and '--still-preview' in command
                and not _ONE_SHOT_STILL_FLAGS.intersection(command)):
            try:
                return _run_still(self, command, total_frames, on_progress, on_log)
            except (ValueError, OSError):
                if self._cancelled.is_set():
                    return -15
                # The worker was discarded; a worker problem must not cost the preview.
        return super().run(command, total_frames, on_progress, on_log)


def _run_still(request, command, total_frames, on_progress, on_log):
    global _still_worker, _still_timer, _still_request
    with _still_lock:
        if request._cancelled.is_set():
            return -15
        if _still_timer is not None:
            _still_timer.cancel()
            _still_timer = None
        worker = _still_worker
        configuration = _worker_configuration(command)
        configuration[2] = 'cpu'  # PreviewWorkerRunner('cpu') rewrites --backend.
        if worker is not None and (worker._cancelled.is_set() or worker.process is None or worker.process.poll() is not None
                                   or worker._configuration != configuration or worker._profile != profile()):
            _discard_still_worker()
            worker = None
        if worker is None:
            worker = _still_worker = PreviewWorkerRunner('cpu')
        _still_request = request
        try:
            if request._cancelled.is_set():   # cancelled while this request waited for the lock
                return -15
            result = worker.run(command, total_frames, on_progress, on_log)
        except BaseException:
            _discard_still_worker()
            raise
        finally:
            _still_request = None
        if worker._cancelled.is_set() or worker.process is None or worker.process.poll() is not None:
            _discard_still_worker()  # A nonzero worker_result ends the native worker.
        else:
            _still_timer = threading.Timer(STILL_WORKER_IDLE_SECONDS, _idle_close)
            _still_timer.daemon = True
            _still_timer.start()
        return result


def _idle_close():
    global _still_timer
    with _still_lock:
        if _still_timer is threading.current_thread():  # Not superseded by a later request.
            _still_timer = None
            _discard_still_worker()


def _discard_still_worker():
    """Caller holds _still_lock."""
    global _still_worker
    worker, _still_worker = _still_worker, None
    if worker is not None:
        worker.close()


def close_still_worker():
    """Stop the shared still-preview worker (app shutdown); idempotent."""
    global _still_timer
    with _still_lock:
        if _still_timer is not None:
            _still_timer.cancel()
            _still_timer = None
        _discard_still_worker()


atexit.register(close_still_worker)


def playback_runner():
    backend = os.environ.get('TIMELAPSE_PREVIEW_BACKEND', 'cpu')
    if backend == 'cpu': return FFmpegRunner()
    return PreviewWorkerRunner(backend)


class BackgroundRunner(FFmpegRunner):
    """Runs background renders (finished preview windows) at low CPU and disk priority."""
    background = True


def _with_low_priority(command: list[str]) -> list[str]:
    """Yield CPU (nice 10) and disk (best-effort, lowest level) to foreground work; tools missing = unchanged."""
    prefix = []
    if shutil.which('ionice'): prefix += ['ionice', '-c', '2', '-n', '7']
    if shutil.which('nice'): prefix += ['nice', '-n', '10']
    return [*prefix, *command]


def _with_memory_scope(command: list[str]) -> list[str]:
    if "--ptm-native=1" not in command or "--backend" not in command:
        return command
    hardware_encoder = "--encoder" in command and command[command.index("--encoder") + 1] in {"h264_nvenc", "hevc_nvenc"}
    if command[command.index("--backend") + 1] not in {"auto", "cuda", "hip"} and not hardware_encoder:
        return command
    memory_mib = int(command[command.index("--memory-mib") + 1])
    if not 64 <= memory_mib <= 1048576:
        raise ValueError("Invalid worker memory budget")
    if os.path.exists("/.flatpak-info"):
        _verify_flatpak_scope(memory_mib)
        return command  # The enclosing app scope also contains this worker; native code rechecks it.
    launcher = shutil.which("systemd-run")
    if launcher is None:
        raise ValueError("GPU processing/encoding requires systemd-run and a user session; select CPU processing and a software encoder")
    # Scope mode execs the worker with its environment, pipes and PID intact.
    return [launcher, "--user", "--scope", "--quiet", "--collect", "--no-ask-password",
            "--expand-environment=no", f"--property=MemoryMax={memory_mib * 1024 * 1024}",
            "--property=MemorySwapMax=0", "--property=OOMPolicy=kill", "--", *command]


def _verify_flatpak_scope(memory_mib):
    try:
        membership = Path('/proc/self/cgroup').read_text().splitlines()
        group = next(line[3:] for line in membership if line.startswith('0::/'))
        directory = Path('/sys/fs/cgroup') / group.lstrip('/')
        maximum = int((directory/'memory.max').read_text())
        swap = int((directory/'memory.swap.max').read_text())
        oom_group = int((directory/'memory.oom.group').read_text())
        if 0 < maximum <= memory_mib * 1024**2 and swap == 0 and oom_group == 1:
            return
    except (OSError, ValueError, StopIteration):
        pass
    raise ValueError('GPU memory containment is not available in this Flatpak: configure the app scope '
                     'with MemoryMax, MemorySwapMax=0 and OOMPolicy=kill, or select CPU processing and a software encoder')


def _with_progress(command: list[str]) -> list[str]:
    if "--ptm-native=1" in command:
        return command
    try:
        index = command.index("-i")
    except ValueError:
        return [command[0], "-progress", "pipe:1", *command[1:]]
    return [*command[:index], "-progress", "pipe:1", *command[index:]]


def _drain(stream: object, lines: deque[str]) -> None:
    if stream is None:
        return
    for line in stream:
        lines.append(line)


def _drain_worker(stream, lines, log_end):
    """_drain for the preview worker: worker_log_end=N marks the end of one request's stderr."""
    try:
        for line in stream:
            if line.startswith('worker_log_end='):
                log_end.set()
            else:
                lines.append(line)
    finally:
        log_end.set()  # EOF: nothing more will come.


def _kill_after_timeout(process: subprocess.Popen[str]) -> None:
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()


_PLAN_FIELDS = {
    '--filter': 1 << 20, '--gpu-filter': 1 << 20, '-vf': 1 << 20,
    '--denoise-breaks': 1 << 20, '--replace-frames': 80 << 10, '--shutter': 100000,
    '--geometry-pieces': 120000, '--spots': 65536,
}


@contextmanager
def _filter_files(command, *, root=None):
    """Keep graphs and per-photo data within the argv and 64 KiB clip transport bounds."""
    limit = 4096 if sum(len(os.fsencode(arg)) + 1 for arg in command[1:]) > 65536 else 16000
    indices = [i for i, key in enumerate(command[:-1])
               if key in _PLAN_FIELDS and len(os.fsencode(command[i+1])) > limit]
    if not indices:
        yield command
        return
    with tempfile.TemporaryDirectory(prefix='ptm-filters-', dir=root) as directory:
        prepared = list(command)
        for i in indices:
            key = command[i]
            data = os.fsencode(command[i+1])
            if len(data) > _PLAN_FIELDS[key]:
                if key in ('--filter', '--gpu-filter', '-vf'):
                    raise ValueError('Processing graph exceeds the 1 MiB limit.')
                raise ValueError(f'{key} exceeds the {_PLAN_FIELDS[key]:,}-byte processing limit.')
            if b'\0' in data:
                raise ValueError(f'{key} contains an invalid null byte.')
            path = Path(directory) / f'{i}.txt'
            path.write_bytes(data)
            prepared[i:i+2] = '-filter_script:v' if key == '-vf' else key + '-file', str(path)
        yield prepared
