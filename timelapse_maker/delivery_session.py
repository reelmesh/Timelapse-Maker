"""Per-run resource sharing for interactive delivery. The render recipe stays immutable."""
from dataclasses import replace
import json
import os
from pathlib import Path
import select
import subprocess
import threading
import time

from .resources import _cgroup_dir, _text, read_memory, under_pressure


def _local_events(proc=Path('/proc'), cgroup=Path('/sys/fs/cgroup')):
    """Cgroup v2 reports reclaim and limit events even when host PSI is low."""
    directory = _cgroup_dir(proc, cgroup)
    if directory is None or '..' in directory.parts or not directory.is_relative_to(cgroup):
        return {}
    events = {}
    for line in (_text(directory / 'memory.events') or '').splitlines():
        parts = line.split()
        if (len(parts) == 2 and parts[0] in ('high', 'max', 'oom', 'oom_kill', 'oom_group_kill')
                and len(parts[1]) <= 20 and parts[1].isascii() and parts[1].isdecimal()):
            events[directory, parts[0]] = int(parts[1])
    return events


def _feedback_capable(executable, cancelled):
    """Worker thread only. Bound the report, startup wait and cancellation latency."""
    with subprocess.Popen([executable, '--capabilities'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, bufsize=0) as child:
        deadline = time.monotonic() + 2
        data = bytearray()
        try:
            while time.monotonic() < deadline and not cancelled() and len(data) <= 512 * 1024:
                if not select.select([child.stdout], [], [], .04)[0]:
                    continue
                block = child.stdout.read(16384)
                if block:
                    data.extend(block)
                    continue
                try:
                    if child.wait(timeout=.04):
                        break
                except subprocess.TimeoutExpired:
                    continue
                report = json.loads(data)
                return isinstance(report, dict) and report.get('adaptive_delivery') is True
        finally:
            if child.poll() is None:
                child.kill()
    return False


def _worker_identity(path):
    info = path.stat()
    return path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class DeliverySession:
    def __init__(self, mode):
        self.lock = threading.Lock()
        self.fd = self.timer = None
        self.mode = mode
        self.last_input = float('-inf')
        self.next_check = 0.
        self.pressure = False
        self.events = {}
        self.worker = None
        self.reason = ''
        self.state = 0
        if mode not in ('adaptive', 'background', 'exclusive'):
            self.mode, self.reason = 'exclusive', "Unrecognized scheduling mode"
        if mode == 'adaptive':
            try:
                self.fd = os.memfd_create('timelapse-delivery')
                os.write(self.fd, b'\x00')
                self.update()
            except (OSError, AttributeError):
                self.fallback()

    def check_worker(self, command, cancelled):
        """One check per actual renderer revision, before its first delivery process."""
        if self.mode != 'adaptive':
            return
        if cancelled():
            raise ValueError('Delivery cancelled.')
        if '--ptm-native=1' not in command:
            self.fallback('The selected renderer does not support Adaptive delivery.')
            return
        try:
            path = Path(command[0])
            identity = _worker_identity(path)
            if identity != self.worker:
                if _feedback_capable(path, cancelled) and _worker_identity(path) == identity:
                    self.worker = identity
                else:
                    self.fallback('The renderer did not confirm Adaptive support.')
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            self.fallback('Unable to verify Adaptive support in the renderer.')
        if cancelled():
            raise ValueError('Delivery cancelled.')

    def duplicate(self):
        # Shutdown may close the session while a queue thread is starting its next child.
        with self.lock:
            if self.fd is not None and self.mode == 'adaptive':
                try:
                    return os.dup(self.fd)
                except OSError:
                    self.fallback()

    def budget(self, active):
        if self.mode == 'exclusive':
            return active
        return replace(active, lower_priority=True,
                       threads=min(active.threads, 2 if self.mode == 'background' else 4))

    def fallback(self, reason='Adaptive feedback unavailable.'):
        # Keep a live descriptor until the last worker has exited.
        self.mode = 'exclusive'
        self.reason = reason + " Continuing with exclusive delivery."

    def interact(self):
        if self.mode == 'adaptive':
            self.last_input = time.monotonic()
            self.update()

    def update(self):
        if self.mode != 'adaptive' or self.fd is None:
            self.timer = None
            return False
        try:
            now = time.monotonic()
            if now >= self.next_check:
                current = _local_events()
                # Ignore pre-existing counts and resets, including a move to a new scope.
                self.pressure = (under_pressure(read_memory()) or
                                 any(count > self.events.get(key, count) for key, count in current.items()))
                self.events = current
                self.next_check = now + 1
            state = 2 if self.pressure else int(now - self.last_input < .6)
            if state != self.state:
                if os.pwrite(self.fd, bytes([state]), 0) != 1:
                    raise OSError("Could not update delivery priority")
                self.state = state
        except (OSError, ValueError):
            self.fallback()
            self.timer = None
            return False
        return True

    @property
    def status(self):
        if self.reason:
            return self.reason
        if self.mode == 'adaptive':
            return ('Adaptive · up to four CPU threads per stage', 'Adaptive · yielding to your edits',
                    'Adaptive · yielding under memory pressure')[self.state]
        if self.mode == 'background':
            return 'Background · up to two CPU threads per stage'
        return 'Exclusive · preview work deferred'

    def close(self):
        if self.timer:
            from gi.repository import GLib
            GLib.source_remove(self.timer)
            self.timer = None
        with self.lock:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None
