"""One disposable native display cache. Reads allocate one reduced RGB frame, never mmap a sequence."""
from __future__ import annotations

import os
from collections import OrderedDict
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
import time
import fcntl
from pathlib import Path
import shutil
import struct
import tempfile

from .native import playback_cache_command
from .preferences import runtime_values


CACHE_MAX_BYTES = 5 * 1024**3
HEADER = struct.Struct('<8s6I')
CHUNK_FRAMES = 24


class _DecodeLock:
    """One native preview decoder at a time. Interactive decodes (stills, thumbnails, playback, export) come first:
    a blocking acquire cancels the background cache build holding the lock, whose window is retried later."""

    def __init__(self):
        self._lock, self._count, self.waiting, self.background = threading.Lock(), threading.Lock(), 0, None

    def acquire(self, blocking=True, timeout=-1):
        with self._count:
            self.waiting += 1
            holder = self.background
        try:
            if holder is not None and blocking:
                holder.cancel()
            return self._lock.acquire(blocking, timeout)
        finally:
            with self._count:
                self.waiting -= 1

    @contextmanager
    def cancellable(self, runner, message='Preview cancelled.'):
        """Release an obsolete request even while a long analysis owns the decoder."""
        while not runner._cancelled.is_set():
            if self.acquire(timeout=.1):
                break
        else:
            raise ValueError(message)
        try:
            if runner._cancelled.is_set():
                raise ValueError(message)
            yield
        finally:
            self.release()

    def acquire_background(self, runner):
        """Non-blocking; refused while anyone waits, since the builder retakes the lock between windows."""
        with self._count:
            if self.waiting or not self._lock.acquire(blocking=False):
                return False
            self.background = runner
            return True

    def release(self):
        with self._count:
            self.background = None
            self._lock.release()

    def locked(self):
        return self._lock.locked()

    def __enter__(self):
        self.acquire()

    def __exit__(self, *_):
        self.release()


DECODE_LOCK = _DecodeLock()


def read_still(path, max_size):
    """(rgb24 bytes, width, height, source size) of a still written by still_preview_command(display=True)."""
    with open(path, 'rb') as file:
        data = file.read(HEADER.size + max_size * max_size * 3 + 1)
    if len(data) < HEADER.size:
        raise ValueError('Incomplete still preview')
    magic, version, sw, sh, width, height, count = HEADER.unpack_from(data)
    if (magic != b'PTMCACHE' or version != 1 or count != 1 or not 2 <= width <= max_size or not 2 <= height <= max_size
            or not (2 <= sw <= 32768 and 2 <= sh <= 32768) or len(data) != HEADER.size + width * height * 3):
        raise ValueError('Invalid still preview size or frame')
    return data[HEADER.size:], width, height, (sw, sh)


class PlaybackCache:
    def __init__(self, directory, sequence, lease=None, *, indices=None):
        self.directory = directory
        self.sequence = sequence
        self.lease = lease
        self.indices = range(sequence.frame_count) if indices is None else indices
        self.fd = None
        try:
            self.fd = os.open(Path(directory.name) / 'frames.ptmcache', os.O_RDONLY)
            header = os.pread(self.fd, HEADER.size, 0)
            if len(header) != HEADER.size:
                raise ValueError('Incomplete playback cache header')
            magic, version, sw, sh, width, height, count = HEADER.unpack(header)
            if magic != b'PTMCACHE' or version != 1 or not (2 <= sw <= 32768 and 2 <= sh <= 32768
                    and 2 <= width <= 1280 and 2 <= height <= 1280) or not 1 <= count <= 10_000_000 or count != len(self.indices):
                raise ValueError('Invalid playback cache geometry or frame count')
            self.source_size = (sw, sh)
            self.width, self.height = width, height
            self.frame_bytes = width * height * 3
            size = HEADER.size + count * self.frame_bytes
            if size > CACHE_MAX_BYTES or os.fstat(self.fd).st_size != size:
                raise ValueError('Playback cache size exceeds budget or is incomplete')
        except Exception:
            self.close()
            raise

    def read(self, index):
        if type(index) is not int or not 0 <= index < self.sequence.frame_count:
            raise ValueError('Playback frame index out of range')
        offset = self.indices.index(index)
        data = os.pread(self.fd, self.frame_bytes, HEADER.size + offset * self.frame_bytes)
        if len(data) != self.frame_bytes:
            raise OSError('Incomplete playback frame')
        return data

    def index_of(self, path):
        seq = self.sequence
        if path.parent != seq.directory or path.suffix != seq.suffix or not path.stem.startswith(seq.prefix):
            return None
        try:
            index = int(path.stem[len(seq.prefix):]) - seq.first_number
        except ValueError:
            return None
        return index if 0 <= index < seq.frame_count and seq.frames[index] == path else None

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        try:
            self.directory.cleanup()
        finally:
            if self.lease is not None:
                os.close(self.lease)
                self.lease = None


def _chunk_bounds(count, index):
    # Balance windows so a short final tail cannot starve preparation across the loop.
    windows = (count + CHUNK_FRAMES - 1) // CHUNK_FRAMES
    slot = index * windows // count
    return ((slot * count + windows - 1) // windows,
            ((slot + 1) * count + windows - 1) // windows)


def _kept_index(timing, position):
    """Kept index of the first kept frame at or after a slice position (None past Out).

    Playback windows index the contiguous In..Out slice; cut frames are never shown.
    """
    source = timing.settings.trim_start + position
    start = next((max(a, source) for a, b in timing.kept_ranges if b > source), None)
    return None if start is None else timing.kept_position(start)


def _window_indices(timing, start, end):
    if timing is None:
        return None
    first = timing.settings.trim_start
    # Quantized timestamps can share a tick; only its last source frame is displayed.
    return tuple(i - start for i in range(start, end)
                 if (kept := timing.kept_position(first + i)) is not None
                 and (tick := timing.source_tick(kept)) < timing.moving_frames
                 and timing.source_index(tick) == first + i)


def _prepare_chunk(sequence, start, root, runner, progress=None, indices=None, exposure=None, *, max_size=1280, decode_scale=1,
                   command_hook=None, background=False):
    _, end = _chunk_bounds(sequence.frame_count, start)
    chunk = replace(sequence, first_number=sequence.first_number + start,
                    frames=sequence.frames[start:end])
    directory = tempfile.TemporaryDirectory(prefix='chunk-', dir=root)
    def signature():
        return [(s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino, s.st_dev)
                for path in chunk.frames for s in (path.stat(),)]
    try:
        before = signature()
        logs = []
        sizing = {} if (max_size, decode_scale) == (1280, 1) else {'max_size': max_size, 'decode_scale': decode_scale}
        command = playback_cache_command(chunk, Path(directory.name) / 'frames.ptmcache', indices=indices, **sizing)
        if command_hook is not None:   # e.g. the finished-frame cache adds the edit stack for this window
            command = command_hook(command, start)
        if exposure is not None:
            from .deflicker import with_exposure
            command = with_exposure(command, exposure.curve, start=chunk.first_number - exposure.first_number)
        # Only one native preview decoder may allocate source buffers at a time.
        while not runner._cancelled.is_set():
            if DECODE_LOCK.acquire_background(runner) if background else DECODE_LOCK.acquire(timeout=0.1):
                break
            if background:
                time.sleep(0.1)
        else:
            raise ValueError('Playback preparation cancelled')
        try:
            if runner._cancelled.is_set():
                raise ValueError('Playback preparation cancelled')
            code = runner.run(command, chunk.frame_count if indices is None else len(indices),
                              on_progress=progress, on_log=logs.append)
        finally:
            DECODE_LOCK.release()
        if code or runner._cancelled.is_set():
            raise ValueError('\n'.join(logs)[-500:] or 'Playback preparation cancelled')
        if before != signature():
            raise ValueError('Source files changed during playback preparation; rescan the folder')
        return PlaybackCache(directory, chunk, indices=indices)
    except Exception:
        directory.cleanup()
        raise


class PlaybackSession:
    """A bounded disk LRU plus one builder; pixel reads still allocate only one frame."""
    index_of = PlaybackCache.index_of

    def __init__(self, directory, sequence, start, chunk, lease, timing=None, exposure=None, worker=None, reserved_bytes=0):
        self.directory, self.sequence, self.lease = directory, sequence, lease
        self.timing = timing
        self.exposure = exposure
        self._worker = worker
        self.source_size, self.width, self.height = chunk.source_size, chunk.width, chunk.height
        self.frame_bytes = chunk.frame_bytes
        # Tiny images must not turn the disk allowance into unbounded descriptors/metadata.
        budget = min(CACHE_MAX_BYTES, runtime_values()["preview-cache-mib"] * 1024**2)
        # The scrub cache's current share (trimmed to at most half before Play starts) comes off the allowance.
        budget = max(budget // 2, budget - reserved_bytes) if reserved_bytes else budget
        self._slots = min(128, budget // (HEADER.size + CHUNK_FRAMES * self.frame_bytes))
        if self._slots < 2:
            raise ValueError('Playback budget must fit the current and next window')
        self._chunks = OrderedDict([(start, chunk)])
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='playback-builder')
        self._future = self._runner = self._pending = None
        self._cancelled = threading.Event()

    @property
    def capacity(self):
        """Disk bytes this session may grow to (its window slots)."""
        return self._slots * (HEADER.size + CHUNK_FRAMES * self.frame_bytes)

    @property
    def usage(self):
        """Disk bytes held by built windows (the scrub cache gets what is left)."""
        return len(self._chunks) * (HEADER.size + CHUNK_FRAMES * self.frame_bytes)

    @property
    def fd(self):
        return next(iter(self._chunks.values())).fd if self._chunks else None

    def _finish_pending(self, discard=False):
        if self._future is None:
            return
        try:
            chunk = self._future.result()
            if discard:
                chunk.close()
            elif (chunk.source_size, chunk.width, chunk.height) != (self.source_size, self.width, self.height):
                chunk.close()
                raise ValueError('Source geometry changed between playback windows')
            else:
                self._chunks[self._pending] = chunk
        except Exception:
            if not discard:
                raise
        finally:
            self._future = self._runner = self._pending = None

    def _queue(self, start, required=None):
        from .runner import playback_runner
        if self._cancelled.is_set():
            raise ValueError('Playback session closed')
        while len(self._chunks) >= self._slots:
            self._chunks.popitem(last=False)[1].close()
        if self._worker is None or self._worker._cancelled.is_set():
            if self._worker is not None: self._worker.close()
            self._worker = playback_runner()
        self._runner = self._worker
        if not self._worker.persistent: self._worker = None
        if self._cancelled.is_set():
            self._runner.cancel()
        self._pending = start
        try:
            _, end = _chunk_bounds(self.sequence.frame_count, start)
            indices = _window_indices(self.timing, start, end)
            if not indices or (required is not None and required - start not in indices):
                indices = None
            self._future = self._executor.submit(_prepare_chunk, self.sequence, start,
                                                 self.directory.name, self._runner, None, indices, self.exposure)
        except RuntimeError:
            self._runner.cancel()
            self._executor.shutdown(wait=False, cancel_futures=True)
            raise

    def read(self, index):
        if type(index) is not int or not 0 <= index < self.sequence.frame_count:
            raise ValueError('Playback frame index out of range')
        if self._cancelled.is_set():
            raise ValueError('Playback session closed')
        start, next_start = _chunk_bounds(self.sequence.frame_count, index)
        if self._future is not None and self._future.done():
            self._finish_pending()
        if start not in self._chunks:
            if self._future is not None and self._pending != start:
                self._runner.cancel()
                self._finish_pending(discard=True)
            if self._future is None:
                self._queue(start, required=index)
            self._finish_pending()
        chunk = self._chunks[start]
        if index - start not in chunk.indices:
            # A speed edit or source seek can request a frame omitted by the earlier curve.
            if self._future is not None:
                self._runner.cancel()
                self._finish_pending(discard=True)
            self._chunks.pop(start).close()
            self._queue(start, required=index)
            self._finish_pending()
            chunk = self._chunks[start]
        self._chunks.move_to_end(start)
        data = chunk.read(index - start)
        timing = self.timing
        if timing is not None:
            kept = _kept_index(timing, next_start) if next_start < self.sequence.frame_count else None
            tick = timing.moving_frames if kept is None else timing.source_tick(kept)
            next_index = timing.source_index(tick if tick < timing.moving_frames else 0) - timing.settings.trim_start
            next_start, _ = _chunk_bounds(self.sequence.frame_count, next_index)
        elif next_start >= self.sequence.frame_count:
            next_start = 0
        if self._future is None and next_start not in self._chunks:
            self._queue(next_start)
        return data

    def cancel(self):
        self._cancelled.set()
        runner = self._runner or self._worker
        if runner is not None:
            runner.cancel()

    def close(self):
        self.cancel()
        try:
            self._finish_pending(discard=True)
            self._executor.shutdown(wait=True)
            for chunk in self._chunks.values():
                chunk.close()
        finally:
            if self._worker is not None:
                self._worker.close()
                self._worker = None
            self._chunks.clear()
            try:
                self.directory.cleanup()
            finally:
                if self.lease is not None:
                    os.close(self.lease)
                    self.lease = None


def prepare_playback(sequence, root, runner, progress=None, start_index=0, timing=None, exposure=None, reserved_bytes=0):
    if type(start_index) is not int or not 0 <= start_index < sequence.frame_count:
        raise ValueError('Playback start index out of range')
    if timing is not None and timing.last_source - timing.settings.trim_start + 1 != sequence.frame_count:
        raise ValueError('Playback timing must match the trimmed source domain')
    root = Path(root) / 'playback'
    root.mkdir(parents=True, exist_ok=True)
    directory = chunk = None
    lease = os.open(root / '.lock', os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Playback cache is in use by another window') from None
        for stale in root.glob('session-*'):
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
        directory = tempfile.TemporaryDirectory(prefix='session-', dir=root)
        start, end = _chunk_bounds(sequence.frame_count, start_index)
        indices = _window_indices(timing, start, end)
        if indices is not None and start_index - start not in indices:
            indices = None
        chunk = _prepare_chunk(sequence, start, directory.name, runner, progress, indices, exposure)
        worker = runner if getattr(runner, 'persistent', False) else None
        session = PlaybackSession(directory, sequence, start, chunk, lease, timing, exposure, worker, reserved_bytes)
        lease = None
        return session
    except Exception:
        if getattr(runner, 'persistent', False): runner.close()
        if chunk is not None:
            chunk.close()
        if directory is not None:
            directory.cleanup()
        raise
    finally:
        if lease is not None:
            os.close(lease)
