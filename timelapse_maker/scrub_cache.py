"""Persistent proxy media: every clip's frames, viewer-sized, stored as JPEG windows so scrubbing and stepping read
small files instead of decoding photos.

Each sequence gets ``root/<fingerprint>/`` (the folder covers every frame's name, size and mtime; metadata also
checks the device, inode and ctime so a replacement retaining the original date is detected). A window holds the frames of
one playback window (``w{start:06d}.ptmproxy``), decoded by the native worker under the shared decode lock and
encoded with GdkPixbuf. Building is background work (shown clip first, then the clips in priority order), paused for
stills, playback and export, within a disk budget. A live manager holds a shared lock on each current clip's folder;
eviction and clearing skip locked folders, so two app instances never delete each other's proxies.
"""
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import tempfile
import threading
import time
from typing import Callable, NamedTuple

import gi
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf, GLib

from .cache_storage import available_locations, check_cache_drive, direct_cache_path, locations, pinned_folder
from .deflicker import _source_record
from .playback import CACHE_MAX_BYTES, CHUNK_FRAMES, PlaybackCache, _chunk_bounds, _prepare_chunk
from .preferences import runtime_values
from .resources import disk_budgets


def _disk_budget(root, used, cap_gib, kind):
    """Count each filesystem once, preserving its free-space and export reserves."""
    volumes = {}
    paths = locations(root)
    active = available_locations(paths) if len(paths) > 1 else ()
    for folder in paths:
        try:
            if folder == paths[-1]:
                while not folder.exists() and folder != folder.parent:
                    folder = folder.parent
            elif folder not in active or not os.access(folder, os.W_OK):
                continue
            volumes[folder.stat().st_dev] = shutil.disk_usage(folder)
        except OSError:
            continue
    # On a single volume its own cache bytes count as available. With several, avoid
    # crediting one device for space that releasing another device would reclaim.
    ours = used if len(volumes) == 1 else 0
    automatic = sum(disk_budgets(volume.free, volume.total, ours, ours)[kind] for volume in volumes.values())
    return min(automatic, cap_gib * 1024**3) if cap_gib > 0 else automatic


def proxy_budget(root, used=0, cap_gib=0):
    return _disk_budget(root, used, cap_gib, 0)


def render_budget(root, used=0, cap_gib=0):
    return _disk_budget(root, used, cap_gib, 1)


def preview_budget():
    """The Preferences preview-cache allowance in bytes (Play and scrubbing share it)."""
    return min(CACHE_MAX_BYTES, runtime_values()["preview-cache-mib"] * 1024**2)


DECODE_SCALES = (8, 4, 2, 1)   # JPEG reduced-scale decoding (IDCT scaling) steps
MAX_PREVIEW = 1280             # preview and cache raster limit (playback cache format)
QUALITY = {'low': 75, 'medium': 88, 'high': 95}   # proxy JPEG quality
FORMAT = 1
PIPELINE = 2  # changing the display transform or preview algorithm invalidates prior metadata
COLOUR = "display-rgb8"
MAX_FRAME_BYTES = 8 * 1024**2
MAGIC = b'PTMPROXY'
WINDOW = struct.Struct('<8s4I')   # magic, version, frames, width, height
ENTRY = struct.Struct('<QI')      # offset, length of one JPEG


def decode_plan(source_size, viewer_sizes, limit=MAX_PREVIEW):
    """(max_size, decode_scale) for fit-to-viewer display: the smallest JPEG decode still covering every viewer.

    Viewer sizes are in device pixels. Scales snap to 1/2, 1/4, 1/8 so small resizes keep the same plan.
    """
    if not source_size or min(source_size) <= 0:
        return limit, 1
    width, height = source_size
    fits = [min(vw / width, vh / height) for vw, vh in viewer_sizes if vw > 0 and vh > 0]
    if not fits:
        return limit, 1
    factor = max(fits)
    scale = next((s for s in DECODE_SCALES if s * factor <= 1), 1)
    return max(2, min(limit, math.ceil(max(width, height) / scale))), scale


def thumbnail_scale(source_size, size):
    """Decode scale for a cover-fitted thumbnail of ``size`` px: its shorter side must still cover it."""
    if not source_size or min(source_size) <= 0:
        return 1
    return next((s for s in DECODE_SCALES if min(source_size) / s >= size), 1)


def proxy_plan(source_size):
    """(max_size, decode_scale) of a proxy: the cheapest JPEG decode whose long side still has 1024 px."""
    if not source_size or min(source_size) <= 0:
        return MAX_PREVIEW, 1
    side = max(source_size)
    scale = next((s for s in DECODE_SCALES if side / s >= 1024), 1)
    return min(MAX_PREVIEW, math.ceil(side / scale)), scale


class Recipe(NamedTuple):
    """How a clip's windows are rendered instead of plain proxies (finished frames: the edit stack applied)."""
    key: str                                 # stable text naming the edit settings; part of the folder fingerprint
    plan: tuple | None                       # (max_size, decode_scale) replacing proxy_plan(source) when set
    command: Callable[[list, int], list]     # builder thread: (cache command of one window, window start) -> command
    fallback: Callable[[], bool] | None = None   # after a failed window: switch to a safer path (GPU -> CPU); True = retry


class _SourceChanged(ValueError):
    """A window prepared against another revision cannot be retried under this identity."""


class ClipStatus(NamedTuple):
    state: str   # pending, queued, caching, partial, cached, over_budget, failed
    done: int
    total: int
    position: int = 0   # 1-based place in the build queue (caching is 1), 0 when not queued


class Clip:
    """One clip's proxy folder and built windows; the manager decides what to build and evict."""
    index_of = PlaybackCache.index_of

    def __init__(self, sequence, used=None, recipe=None):
        self.sequence = sequence
        self.recipe = recipe               # Recipe, or None for a plain proxy
        self.used = used                   # (first, last) source frames in the output; others rank last
        self.requested = None              # optional inclusive source interval, rounded out to full windows
        self.directory = self.meta = self.plan = self.lease = None   # set once the builder fingerprinted it
        self.signature = self.window_signatures = self.pin = None
        self.size = None                   # expected proxy size, from the file header until a window exists
        self.decode_scale = 1              # drops to 1 for this clip if a reduced decode fails
        self.windows = {}                  # built window start -> bytes on disk
        self.bytes = 0                     # the folder's bytes (windows and metadata)
        self.failed = set()                # window starts that failed for a reason other than cancellation
        self.error = False                 # the frames could not be fingerprinted
        self.over_budget = False
        self.target = 0
        self._ranks = None

    def starts(self):
        count = self.sequence.frame_count
        windows = (count + CHUNK_FRAMES - 1) // CHUNK_FRAMES
        return [(slot * count + windows - 1) // windows for slot in range(windows)]

    def window_ranks(self):
        """Window start → rank: nearest the target first (after, then before); frames outside the output last."""
        if self._ranks is None or self._ranks[0] != (self.target, self.used):
            count, starts = self.sequence.frame_count, self.starts()
            centre = starts.index(_chunk_bounds(count, self.target)[0])
            order = sorted(range(len(starts)), key=lambda i: (abs(i - centre), i < centre))
            ranks = {}
            for rank, i in enumerate(order):
                outside = self.used is not None and (_chunk_bounds(count, starts[i])[1] <= self.used[0]
                                                     or starts[i] > self.used[1])
                ranks[starts[i]] = rank + (len(starts) if outside else 0)
            self._ranks = ((self.target, self.used), ranks)
        return self._ranks[1]

    def requested_window(self, start):
        return (self.requested is None or start <= self.requested[1]
                and _chunk_bounds(self.sequence.frame_count, start)[1] > self.requested[0])

    def missing(self):
        return [start for start in self.starts() if start not in self.windows and start not in self.failed
                and self.requested_window(start)]

    def cached(self, index):
        return _chunk_bounds(self.sequence.frame_count, index)[0] in self.windows

    def pending_near_target(self, *, behind=1):
        """Test the neighbourhood without scanning all the windows of a long take."""
        if self.over_budget or self.error:
            return False
        count = self.sequence.frame_count
        first = max(0, self.target - behind * CHUNK_FRAMES)
        last = min(count - 1, self.target + 2 * CHUNK_FRAMES)
        for limits in (self.requested, self.used):
            if limits is not None:
                first, last = max(first, limits[0]), min(last, limits[1])
        while first <= last:
            start, first = _chunk_bounds(count, first)
            if start not in self.windows and start not in self.failed:
                return True
        return False

    def estimate(self, typical=None):
        """Bytes of a window not built yet: the clip's mean window, else ``typical`` (any clip's), else 4 bits/px."""
        if self.windows:
            return sum(self.windows.values()) // len(self.windows)
        if typical:
            return typical
        width, height = (self.meta['width'], self.meta['height']) if self.meta else self.size
        return CHUNK_FRAMES * width * height // 2

    def read(self, index, *, pixbuf=False):
        """Return validated packed RGB8 rows or a pixbuf, width, height and source size."""
        start, end = _chunk_bounds(self.sequence.frame_count, index)
        meta, directory, pin = self.meta, self.directory, self.pin
        if start not in self.windows or meta is None or directory is None:
            return None
        width, height = meta['width'], meta['height']
        with _pinned_proxy(directory, pin) as folder:
            try:
                fd = _open_file(folder / f'w{start:06d}.ptmproxy')
            except FileNotFoundError as error:
                raise ValueError('Missing proxy window') from error
            try:
                offset, length = _window_index(fd, end - start, width, height)[index - start]
                data = os.pread(fd, length, offset)
            finally:
                os.close(fd)
        if len(data) != length:
            raise OSError('Incomplete proxy frame')
        decode = _decode_pixbuf if pixbuf else _decode
        return decode(data, width, height), width, height, tuple(meta['source_size'])


class _Read(NamedTuple):
    clip: Clip
    ref: object
    index: int
    directory: Path
    signature: str
    prepare: Callable | None
    pixbuf: bool = False

    def run(self):
        try:
            frame = self.clip.read(self.index, pixbuf=True) if self.pixbuf else self.clip.read(self.index)
        except (OSError, ValueError) as error:
            return None, error
        if frame is not None and self.prepare is not None:
            frame = self.prepare(frame)
        return frame, None


class _ScrubDirectory:
    """Keep local scratch leased and never recursively delete a replacement."""
    def __init__(self, root):
        self.name = tempfile.mkdtemp(prefix='scrub-', dir=root)
        self.lease = os.open(Path(self.name) / '.lock', os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self.lease, fcntl.LOCK_EX)
        except OSError:
            os.close(self.lease)
            raise

    def check(self):
        path = Path(self.name)
        if not direct_cache_path(path) or not os.path.samestat(os.fstat(self.lease), (path / '.lock').lstat()):
            raise OSError('Local proxy scratch folder changed.')

    def cleanup(self):
        path = Path(self.name)
        try:
            with pinned_folder(path.parent) as parent, pinned_folder(path) as child:
                marker = child / '.lock'
                if os.path.samestat(os.fstat(self.lease), marker.lstat()) and list(child.iterdir()) == [marker]:
                    marker.unlink()
                    if os.path.samestat(child.stat(), (parent / path.name).lstat()):
                        (parent / path.name).rmdir()
        except OSError:
            pass  # stale chunks are checked by the next idle sweep
        finally:
            os.close(self.lease)


class ScrubManager:
    """Proxy media for every clip in the export: the shown clip around its playhead first, then the clips in
    priority order, within the disk budget; one builder, one decoder at a time.

    Cached frame reads have a dedicated worker so neither slow disks nor JPEG decoding block the GTK thread.
    Fingerprinting, scans, encoding and deletion run on the builder thread.
    """

    TRIM_READS = tuple(f'trim-{i}' for i in range(4))
    PREFETCH_READS = tuple(f'ahead-{i}' for i in range(4))
    READ_ORDER = ('current', 'play', *TRIM_READS, *PREFETCH_READS)

    def __init__(self, root, *, quality, runner_factory, on_ready, disk_budget, idle_days=0, disk_allowance=None):
        if type(idle_days) is not int or not 0 <= idle_days <= 3650:
            raise ValueError("Cache expiry must be between 0 and 3650 days.")
        self.roots = locations(root)
        self.root = self.roots[-1]  # bounded scratch stays local even if a dedicated drive is disconnected
        self.idle_days = idle_days
        self.disk_allowance = disk_allowance
        self.budget_hint = None
        self._budget_at = 0.0
        self._unavailable = set()
        self.quality = QUALITY[quality]
        self._runner_factory, self._on_ready, self._budget = runner_factory, on_ready, disk_budget
        if not direct_cache_path(self.root):
            raise OSError('Choose a local proxy folder without symbolic links.')
        self.root.mkdir(parents=True, exist_ok=True)
        # Raw windows wait here before encoding; held for the manager's lifetime like the old scrub folders.
        self.directory = _ScrubDirectory(self.root)
        self.clips = {}          # ref -> Clip
        self.order = []          # refs by priority
        self.active = None
        self.version = 0         # bumps when windows are stored or evicted (redraw cache bars only then)
        self.complete = False    # nothing more fits or is missing: the status label hides
        self.paused = False
        self._stale = None       # proxy folder -> (mtime, bytes, identity) for unused folders
        self._stuck = set()      # stale folders another instance holds
        self._rates = deque(maxlen=8)   # (frames, seconds) of recent builds
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='scrub-builder')
        self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix='scrub-reader')
        self._reads, self._reading = {}, False
        self._future = self._pending = self._runner = self._worker = None
        self._closed = threading.Event()
        self._submit(('scan', None, None, None), _scan_locations, self.roots)

    # --- clips -------------------------------------------------------------------------------------
    def set_clips(self, clips, active, used=None, recipes=None, *, ranges=None):
        """``clips``: [(ref, sequence)] by priority; ``active``: the shown clip's ref;
        ``used``: {ref: (first, last)} source frames each clip shows in the output;
        ``recipes``: {ref: Recipe} (a missing ref or None builds a plain proxy)."""
        self._collect()
        wanted, recipes = dict(clips), recipes or {}
        for ref in list(self.clips):
            clip = self.clips[ref]
            # A rescan can supply the same paths with different pixels. Only a finished recipe
            # has already verified the new sequence off the GTK thread.
            if (ref not in wanted or (wanted[ref] is not clip.sequence and
                    (clip.recipe is None or wanted[ref].frames != clip.sequence.frames))
                    or _key(recipes.get(ref)) != _key(clip.recipe)
                    or getattr(recipes.get(ref), 'plan', None) != getattr(clip.recipe, 'plan', None)):
                if self._pending and self._pending[3] is clip and self._runner is not None:
                    self._runner.cancel()
                for lane, (read, _) in tuple(self._reads.items()):
                    if read.clip is clip:
                        self.clear_reads(lane)
                self._drop(clip); del self.clips[ref]
                self.version += 1
        for ref, sequence in clips:
            if ref not in self.clips:
                self.clips[ref] = Clip(sequence, recipe=recipes.get(ref))
                self.complete = False
            if used is not None: self.clips[ref].used = used.get(ref)
            if ranges is not None:
                self.set_range(ref, *ranges.get(ref, ()))
        order = [ref for ref, _ in clips]
        if order != self.order or active != self.active:
            self.complete = False
        self.order, self.active = order, active

    def clip(self, ref):
        return self.clips.get(ref)

    def set_range(self, ref, first=None, last=None):
        """Build only windows intersecting this source range. Omit both endpoints for the whole clip."""
        clip = self.clips[ref]
        requested = None
        if first is not None or last is not None:
            if type(first) is not int or type(last) is not int or not 0 <= first <= last < clip.sequence.frame_count:
                raise ValueError('Choose an inclusive range within this sequence.')
            requested = first, last
        if requested != clip.requested:
            clip.requested = requested
            clip.over_budget = self.complete = False
            if requested is not None:
                clip.target = first
            if self._runner is not None and self._pending[3] is clip and self._pending[2] not in clip.missing():
                self._runner.cancel()
            self.version += 1

    # --- reading -----------------------------------------------------------------------------------
    def request_frame(self, ref, index, ready, *, lane='current', prepare=None, pixbuf=False):
        """Request one disk hit. Return False for a miss so the caller can decode the original instead.

        Replace the callback and target in a fixed slot, never append to an executor backlog. Only the
        latest target per slot can publish. If a speculative decode becomes the current frame while in
        flight, its pixels serve both requests. `prepare` runs on the decoder, `ready` on GTK's thread.
        With pixbuf=True the decoder retains the checked JPEG layout for texture creation.
        """
        if lane not in self.READ_ORDER:
            raise ValueError('Unknown preview read priority.')
        self._reads.pop(lane, None)
        if self._closed.is_set():
            return False
        self._collect()
        clip = self.clips.get(ref)
        if clip is None or not 0 <= index < clip.sequence.frame_count:
            return False
        if lane == 'current':
            self.focus(ref, index)
        if clip.directory is None or not clip.cached(index):
            return False
        self._reads[lane] = (_Read(clip, ref, index, clip.directory, clip.signature, prepare, pixbuf), ready)
        self._dispatch_read()
        return True

    def clear_reads(self, *lanes):
        """Drop queued work and suppress late callbacks, without waiting on the current disk read."""
        for lane in lanes or self.READ_ORDER:
            self._reads.pop(lane, None)

    def _dispatch_read(self):
        if self._reading or self._closed.is_set() or not self._reads:
            return
        lane = next(slot for slot in self.READ_ORDER if slot in self._reads)
        read, _ = self._reads[lane]
        self._reading = True
        try:
            task = self._reader.submit(read.run)
        except RuntimeError:
            GLib.idle_add(self._read_ready, read, None)
        else:
            task.add_done_callback(lambda future: GLib.idle_add(self._read_ready, read, future))

    def _read_ready(self, read, future):
        if self._closed.is_set():
            return False
        try:
            try:
                frame, error = future.result() if future is not None else (None, None)
            except Exception:
                frame, error = None, None  # e.g. texture allocation failed, leave the disk window intact
            for lane, ticket in tuple(self._reads.items()):
                requested, ready = ticket
                if requested != read or self._reads.get(lane) is not ticket:
                    continue
                del self._reads[lane]
                clip = self.clips.get(read.ref)
                if clip is not read.clip or clip.signature != read.signature or self._closed.is_set():
                    continue
                if clip.directory != read.directory or not clip.cached(read.index):
                    frame = None
                elif error is not None:
                    self._damaged(clip, read.index, error)
                ready(frame)
        finally:
            self._reading = False
            self._dispatch_read()
        return False

    def _damaged(self, clip, index, error):
        # A damaged or vanished window counts as missing and is built again.
        if isinstance(error, OSError) and clip.directory.parent != self.root:
            self._disconnect(clip.directory.parent)
            return
        start, _ = _chunk_bounds(clip.sequence.frame_count, index)
        for other in self.clips.values():
            if other.directory == clip.directory:
                other.bytes -= other.windows.pop(start, 0)
        self.version += 1
        self.complete = False

    def frame(self, ref, index):
        """Blocking version for non-UI clients. GUI callers use request_frame."""
        self._collect()
        self.focus(ref, index)
        clip = self.clips.get(ref)
        if clip is None:
            return None
        try:
            return clip.read(index)
        except (OSError, ValueError) as error:
            self._damaged(clip, index, error)
            return None

    def peek(self, ref, index):
        """Any thread: a cached frame without touching priorities (prefetch of the next scrub steps)."""
        clip = self.clips.get(ref)
        if clip is None or self._closed.is_set():
            return None
        try:
            return clip.read(index)
        except (OSError, ValueError):
            return None

    def focus(self, ref, index):
        """Move a clip's fill target without reading (a prefetched frame was shown)."""
        clip = self.clips.get(ref)
        if clip is not None and ref == self.active and clip.target != index:
            clip.target = index
            if not clip.cached(index):
                self.complete = False

    def building(self, ref, index):
        self._collect()
        clip = self.clips.get(ref)
        return (clip is not None and self._future is not None and self._pending[0] == 'build'
                and self._pending[3] is clip and self._pending[2] == _chunk_bounds(clip.sequence.frame_count, index)[0])

    def want(self, ref, index):
        """Build ``index``'s window next; a build elsewhere is cancelled so a waiting still is not blocked."""
        self._collect()
        clip = self.clips.get(ref)
        if clip is None:
            return
        clip.target, self.complete = index, False
        start, _ = _chunk_bounds(clip.sequence.frame_count, index)
        if self._future is not None and self._pending[2:] != (start, clip) and self._runner is not None:
            self._runner.cancel()

    # --- building ----------------------------------------------------------------------------------
    def fill(self):
        """Collect a finished job and submit the next; returns True while work was submitted or is running."""
        self._collect()
        if self._closed.is_set() or self.paused or self._future is not None:
            return self._future is not None
        job = self._next()
        if job is None:
            self.complete = True
            return False
        self._submit(*job)
        return True

    def pause(self):
        """Stop building (Play, export); built windows stay."""
        self.paused = True
        if self._runner is not None:
            self._runner.cancel()

    def retry_failed(self, ref):
        """Requeue failed windows in the chosen range without dropping good ones or overriding a pause."""
        clip = self.clips.get(ref)
        if self._closed.is_set() or self.paused or clip is None or clip.error:
            return False
        retry = {start for start in clip.failed if clip.requested_window(start)}
        if not retry:
            return False
        clip.failed.difference_update(retry)
        self.complete = clip.over_budget = False
        self.version += 1
        return True

    def release_decoder(self):
        """Pause the builder for delivery but retain decoded proxies for read-only inspection."""
        self.pause()
        self.clear_reads('play', *self.PREFETCH_READS)
        worker, self._worker = self._worker, None
        if worker is not None:
            # Close its pipes on the same thread, after any in-flight call has returned.
            return self._executor.submit(worker.close)
        return self._future

    def resume(self):
        if self.paused:
            self.paused, self.complete = False, False

    def cancel(self):
        self._closed.set()
        self.clear_reads()
        runner = self._runner or self._worker
        if runner is not None:
            runner.cancel()

    @property
    def busy(self):
        return self._future is not None and not self._future.done()

    def progress(self):
        """(cached frames, frames) over the clips that fit the budget, plus the shown one."""
        done = total = 0
        for ref, clip in self.clips.items():
            if ref == self.active or not clip.over_budget:
                status = self.status(ref)
                done, total = done + status.done, total + status.total
        return done, total

    def status(self, ref, queue=None):
        """queue: a ``queue()`` result to reuse when asking for many clips at once (it is linear in the clips)."""
        clip = self.clips[ref]
        count = clip.sequence.frame_count
        done = sum(_chunk_bounds(count, start)[1] - start for start in clip.windows)
        if clip.directory is None:
            state = 'failed' if clip.error else 'pending'
        elif not clip.missing():
            state = ('failed' if any(map(clip.requested_window, clip.failed)) else
                     'partial' if done < count else 'cached')
        elif clip.over_budget:   # the shown clip too, when it alone does not fit (Play then reads the photos)
            state = 'over_budget'
        else:
            # One sequence is built at a time, in queue order: its state does not flicker between windows.
            queue = self.queue() if queue is None else queue
            position = queue.index(ref) + 1 if ref in queue else 0
            state = 'caching' if position == 1 and not self.paused else 'queued'
            return ClipStatus(state, done, count, position)
        return ClipStatus(state, done, count)

    def queue(self):
        """Refs still to build, in build order: the shown clip first, then the export order (over-budget ones excluded)."""
        return [ref for ref in self._priority()
                if (clip := self.clips[ref]).directory is not None and clip.missing()
                and not clip.over_budget]

    def ready(self, ref, first, last):
        """Every frame in [first, last] is cached."""
        clip = self.clips.get(ref)
        if clip is None:
            return False
        count = clip.sequence.frame_count
        return all(start in clip.windows for start in clip.starts()
                   if _chunk_bounds(count, start)[1] > first and start <= last)

    def rate(self):
        """Recent build rate in frames per second (0 while unknown)."""
        seconds = sum(s for _, s in self._rates)
        return sum(f for f, _ in self._rates) / seconds if seconds > 0 else 0.0

    def disk_usage(self):
        """Physical bytes under all roots. Shared windows count once."""
        return sum(b for _, b, _ in (self._stale or {}).values()) + self.usage()[0]

    def usage(self, refs=None):
        """Return deduplicated bytes and each clip's footprint, without touching disk."""
        selected = self.clips.keys() if refs is None else refs
        physical, by_ref = {}, {}
        for ref in selected:
            clip = self.clips.get(ref)
            present = clip is not None and clip.lease is not None
            by_ref[ref] = clip.bytes if present else 0
            if present:
                physical[clip.directory] = clip.bytes
        return sum(physical.values()), by_ref

    def close(self):
        """Off the main thread: wait for a cancelled build and release the scratch folder; proxies stay."""
        self.cancel()
        try:
            self._reader.shutdown(wait=True, cancel_futures=True)
            self._executor.shutdown(wait=True)
            self._collect()
        finally:
            for clip in self.clips.values():
                self._drop(clip)
            if self._worker is not None:
                self._worker.close()
                self._worker = None
            self.directory.cleanup()

    # --- helpers -----------------------------------------------------------------------------------
    def _submit(self, pending, function, *args):
        self._pending = pending
        self._future = self._executor.submit(function, *args)
        self._future.add_done_callback(lambda _future: self._on_ready(self))

    def _drop(self, clip):
        if clip.lease is not None:
            os.close(clip.lease); clip.lease = None
            if self._stale is not None and not any(other.lease is not None and other.directory == clip.directory
                                                   for other in self.clips.values()):
                self._stale[_entry_key(clip.directory, self.root)] = (time.time(), clip.bytes, clip.pin)

    def _disconnect(self, root):
        """Retire an unavailable volume for this manager. Never clear or recreate it."""
        self._unavailable.add(root)
        self.budget_hint = None
        for clip in self.clips.values():
            if clip.directory is None or clip.directory.parent != root:
                continue
            if self._runner is not None and self._pending[3] is clip:
                self._runner.cancel()
            self._drop(clip)
            clip.directory = clip.meta = clip.pin = None
            clip.bytes = 0
            clip.windows.clear()
            clip.failed.clear()
            clip.over_budget = clip.error = False
        for name in list(self._stale or {}):
            if (self.root / name).parent == root:
                del self._stale[name]
        self.complete = False
        self.version += 1

    def _collect(self):
        future = self._future
        if future is None or not future.done():
            return
        self._future = None
        (kind, ref, start, pending_clip), runner = self._pending, self._runner
        self._pending = self._runner = None
        clip = self.clips.get(ref)
        current = (clip is pending_clip and not self._closed.is_set()
                   and (kind != 'build' or clip.lease is not None))
        try:
            result = future.result()
        except Exception as error:
            if kind == 'scan':
                self._stale = {}
            elif kind == 'budget':
                self.budget_hint, self._budget_at = 0, time.monotonic()
            elif kind == 'trim' and pending_clip.directory is not None:
                self._stuck.add(_entry_key(pending_clip.directory, self.root))
            elif kind == 'prepare' and current:
                clip.error = True
            elif kind == 'build' and current and isinstance(error, _SourceChanged):
                self._drop(clip)
                clip.directory, clip.error = None, True
                clip.windows.clear()
                self.version += 1
            elif kind == 'build' and current and isinstance(error, OSError) and clip.directory.parent != self.root:
                self._disconnect(clip.directory.parent)
            # A cancelled window (scrub elsewhere, Play, export) is retried later. The error text is the
            # worker log, so cancellation is read from the runner. A reduced decode that fails retries in full.
            elif kind == 'build' and current and not (runner is not None and runner._cancelled.is_set()):
                if clip.recipe is not None and clip.recipe.fallback is not None and clip.recipe.fallback():
                    pass   # e.g. the GPU was busy or failed: the same window is rendered again on the CPU
                elif clip.decode_scale > 1: clip.decode_scale = 1
                else: clip.failed.add(start)
            return
        if kind == 'scan':
            self._stale = result
        elif kind == 'budget':
            self.budget_hint, self._budget_at = result, time.monotonic()
        elif kind == 'prepare':
            if not current or result['directory'].parent in self._unavailable:
                os.close(result['lease'])  # replaced (relink, rescan) or closed while fingerprinting
                return
            clip.pin = result['pin']
            clip.directory, clip.lease, clip.meta, clip.plan = result['directory'], result['lease'], result['meta'], result['plan']
            clip.windows, clip.bytes, clip.decode_scale = result['windows'], result['bytes'], result['plan'][1]
            clip.size = result['size']
            clip.signature, clip.window_signatures = result['signature'], result['window_signatures']
            self._stale.pop(_entry_key(clip.directory, self.root), None)
            self.version += 1
        elif kind == 'build':
            if current:   # a replaced clip's window stays on disk for a later session
                for other in self.clips.values():
                    if other.directory == clip.directory:
                        other.meta = result['meta']
                        other.bytes += result['size'] + result['meta_bytes'] - other.windows.get(start, 0)
                        other.windows[start] = result['size']
                self.version += 1
            self._rates.append((result['frames'], result['seconds']))
        elif kind == 'evict':
            for name, freed in result:
                if freed: self._stale.pop(name, None)
                else: self._stuck.add(name)
        elif kind == 'trim':
            if not result and pending_clip.directory is not None:
                self._stuck.add(_entry_key(pending_clip.directory, self.root))
            elif result and current:
                clip.bytes -= sum(clip.windows.values())
                clip.windows.clear()
                self.version += 1

    def _priority(self):
        return ([self.active] if self.active in self.clips else []) + [r for r in self.order if r != self.active]

    def _next(self, excluded=()):
        """The next job: fingerprint new clips, then the most important missing window within the disk budget."""
        priority = self._priority()
        for ref in priority:
            clip = self.clips[ref]
            if clip.directory is None and not clip.error:
                return (('prepare', ref, None, clip), _prepare_locations, self.roots, self._unavailable.copy(),
                        clip.sequence, self.quality, clip.recipe)
        if len(self.roots) > 1 and self.disk_allowance is not None:
            if self.budget_hint is None or time.monotonic() - self._budget_at > 10:
                # Disk space probes may block on a disconnected drive. Snapshot GTK-owned
                # usage and the cap here, then let the same background builder probe it.
                cap, effects = self.disk_allowance
                roots = tuple(folder for folder in self.roots if folder not in self._unavailable)
                return ('budget', None, None, None), _disk_budget, roots, self.disk_usage(), cap, int(effects)
            budget = self.budget_hint
        else:
            budget = self._budget()
        built = [size for clip in self.clips.values() for size in clip.windows.values()]
        typical = sum(built) // len(built) if built else None
        stale = sorted((mtime, size, name) for name, (mtime, size, _) in self._stale.items() if name not in self._stuck)
        # Project the missing windows in priority order: clips beyond what the budget holds are left out.
        room, over = budget - self.disk_usage() + sum(size for _, size, _ in stale), False
        projected = set()
        for ref in priority:
            clip = self.clips[ref]
            missing = clip.missing() if clip.directory is not None else []
            additional = {(clip.directory, start) for start in missing} - projected
            need = len(additional) * clip.estimate(typical) if additional else 0
            if ref != self.active:
                over = over or need > room or ref in excluded
            clip.over_budget = bool(missing) and (over or ref in excluded)
            if not clip.over_budget:
                room -= need
                projected.update(additional)
        candidates = [((position, clip.window_ranks()[start]), ref, start) for position, ref in enumerate(priority)
                      for clip in (self.clips[ref],) if clip.directory is not None and not clip.over_budget
                      for start in clip.missing()]
        if not candidates:
            if self.idle_days:
                before = time.time() - self.idle_days * 86400
                victims = [self.root / name for mtime, _, name in stale if mtime < before]
                if victims:
                    return self._eviction(victims, before)
            return None
        _, ref, start = min(candidates)
        clip = self.clips[ref]
        excess = self.disk_usage() + clip.estimate(typical) - budget
        if excess > 0:
            victims = []
            for _, size, name in stale:   # least recently used folders no current clip needs
                if excess <= 0: break
                victims.append(self.root / name); excess -= size
            if victims:
                return self._eviction(victims)
            lower = [r for r in reversed(priority) if r != self.active and self.clips[r].windows
                     and self.clips[r].directory != clip.directory
                     and _entry_key(self.clips[r].directory, self.root) not in self._stuck]
            if ref == self.active and lower:
                # The shown clip makes room from the lowest-priority clip's proxy (its folder and metadata stay).
                victim = self.clips[lower[0]]
                return (('trim', lower[0], None, victim), _evict_windows, victim.directory,
                        tuple(victim.windows), os.dup(victim.lease), victim.pin)
            return self._next((*excluded, ref))
        if self._worker is None or self._worker._cancelled.is_set():
            if self._worker is not None: self._worker.close()
            self._worker = self._runner_factory()
        self._runner = self._worker
        if not getattr(self._worker, 'persistent', False): self._worker = None
        return (('build', ref, start, clip), _build, clip.sequence, start, self.directory, self._runner,
                clip.plan[0], clip.decode_scale, self.quality, clip.directory, clip.meta,
                clip.recipe, clip.signature, clip.window_signatures[start],
                len(self.roots) > 1, clip.pin)

    def _eviction(self, folders, before=None):
        pins = {folder: self._stale[_entry_key(folder, self.root)][2] for folder in folders}
        return ('evict', None, None, None), _evict, folders, self.root, before, pins


def _source_size(path):
    """Width and height from the file header (no EXIF orientation; the native window reports the final size)."""
    _, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
    return (width, height) if width and height else None


def _key(recipe):
    return None if recipe is None else recipe.key


def _fingerprint(sequence, quality, recipe_key=None):
    return _identify(sequence, quality, recipe_key)[0]


def _identify(sequence, quality, recipe_key=None, *, windows=False):
    """One worker-side stat per frame for the folder name and revision checks."""
    # Without a recipe the text is exactly the plain proxy's, so existing proxies keep their folders.
    fields = [FORMAT, quality, str(sequence.directory), sequence.suffix] + ([recipe_key] if recipe_key is not None else [])
    digest = hashlib.sha256(json.dumps(fields).encode())
    revision, chunks = hashlib.sha256(), {}
    for start in Clip(sequence).starts():
        _, end = _chunk_bounds(sequence.frame_count, start)
        chunk = hashlib.sha256() if windows else None
        for path in sequence.frames[start:end]:
            stat = path.stat()
            digest.update(f'{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}\n'.encode('utf-8', 'surrogateescape'))
            record = _source_record(path, stat)
            revision.update(record)
            if chunk is not None:
                chunk.update(record)
        if chunk is not None:
            chunks[start] = chunk.digest()
    return digest.hexdigest()[:32], revision.hexdigest(), chunks


def _is_proxy(entry):
    name = entry.name
    return len(name) == 32 and all(c in '0123456789abcdef' for c in name) and entry.is_dir(follow_symlinks=False)


def _entry_key(folder, local):
    return folder.name if folder.parent == local else str(folder)


def _proxy_pin(folder):
    """A mount path can return with a completely different cache under it."""
    directory = folder.stat()
    lock = (folder / '.lock').lstat()
    if not stat.S_ISREG(lock.st_mode) or lock.st_nlink != 1:
        raise OSError('Invalid proxy lease.')
    return directory.st_dev, directory.st_ino, lock.st_dev, lock.st_ino


@contextmanager
def _pinned_proxy(folder, expected):
    with pinned_folder(folder) as pinned:
        check_cache_drive(folder.parent)
        if expected is not None and _proxy_pin(pinned) != expected:
            raise OSError('Proxy folder changed after preparation.')
        yield pinned


def _window_start(name):
    match = re.fullmatch(r'w([0-9]{6,8})\.ptmproxy', name)
    if match:
        start = int(match[1])
        if name == f'w{start:06d}.ptmproxy':
            return start
    return None


def _temporary(name):
    return re.fullmatch(r'\.(?:meta\.json|w[0-9]{6,8}\.ptmproxy)\.[\w.]+\.tmp', name) is not None


def _scan_locations(roots):
    stale = {}
    for folder in available_locations(roots, create=True):
        try:
            for name, usage in _scan(folder).items():
                stale[_entry_key(folder / name, roots[-1])] = usage
        except OSError:
            continue
    return stale


def _open_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError('Expected a regular cache file')
    return fd


def _folder_bytes(folder):
    total = 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try: total += entry.stat(follow_symlinks=False).st_size
                except OSError: pass
    except OSError:
        pass
    return total


def _scan(root):
    """Builder thread at start: remove abandoned scratch folders; size every proxy folder (LRU by metadata time)."""
    _remove_abandoned(root)
    folders = {}
    with pinned_folder(root) as pinned, os.scandir(pinned) as entries:
        check_cache_drive(root)
        for entry in entries:
            if _is_proxy(entry):
                folder = Path(entry.path)
                try: pin = _proxy_pin(folder)
                except OSError: continue
                try: mtime = (folder / 'meta.json').lstat().st_mtime
                except OSError: mtime = 0
                folders[entry.name] = (mtime, _folder_bytes(folder), pin)
    return folders


def _read_meta(folder, count):
    try:
        with os.fdopen(_open_file(folder / 'meta.json'), 'rb') as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return None
        meta = json.loads(raw)
        if (meta['version'] == FORMAT and meta['frame_count'] == count
                and all(type(meta[k]) is int and 2 <= meta[k] <= MAX_PREVIEW for k in ('width', 'height'))
                and len(meta['source_size']) == 2 and all(type(n) is int and 1 <= n <= 2**31 - 1
                                                         for n in meta['source_size'])
                and len(meta['plan']) == 2 and all(type(n) is int for n in meta['plan'])
                and 1 <= meta['plan'][0] <= MAX_PREVIEW and meta['plan'][1] in DECODE_SCALES):
            return meta
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    return None


def _matches(meta, signature, quality, recipe=None):
    return (meta is not None and meta.get('source_signature') == signature
            and meta.get('pipeline') == PIPELINE and meta.get('colour') == COLOUR
            and meta.get('stage') == ('processed' if recipe is not None else 'proxy')
            and meta.get('quality') == quality and meta.get('recipe') == _key(recipe)
            and (recipe is None or recipe.plan is None or meta.get('requested_plan') == list(recipe.plan)))


def _candidate(folder):
    """A drive can disappear after enumeration, before we see its first proxy."""
    try:
        return not folder.is_symlink()
    except OSError:
        return False


def _prepare_locations(roots, unavailable, sequence, quality, recipe):
    """Prefer a verified reusable folder, otherwise the first available dedicated disk."""
    identity = _identify(sequence, quality, _key(recipe), windows=True)
    name, signature, _ = identity
    candidates = []
    # Only the initial scan claims new roots. An unmounted drive can leave an
    # empty mount point behind, on which a later build must not create a cache.
    for folder in available_locations(tuple(path for path in roots if path not in unavailable)):
        target = folder / name
        if not _candidate(target):
            continue
        stored = _matches(_read_meta(target, sequence.frame_count), signature, quality, recipe)
        if not stored and folder != roots[-1] and _disk_budget(folder, 0, 0, int(recipe is not None)) == 0:
            continue
        candidates.append((not stored, folder))
    best = None
    try:
        for empty, folder in sorted(candidates, key=lambda candidate: candidate[0]):
            if empty and best is not None:
                break
            try:
                prepared = _prepare(folder, sequence, quality, recipe, identity=identity)
            except OSError:
                continue
            if best is None or len(prepared['windows']) > len(best['windows']):
                if best is not None:
                    os.close(best['lease'])
                best = prepared
            else:
                os.close(prepared['lease'])
            if len(best['windows']) == len(identity[2]):
                break
        if best is None:
            raise OSError('No writable proxy cache is available')
        return best
    except BaseException:
        if best is not None:
            os.close(best['lease'])
        raise


def _prepare(root, sequence, quality, recipe=None, *, identity=None):
    """Builder thread: fingerprint the frames, lock the clip's folder (shared) and list its valid windows."""
    name, signature, window_signatures = identity or _identify(sequence, quality, _key(recipe), windows=True)
    if recipe is not None and getattr(recipe.command, 'source_signature', signature) != signature:
        raise _SourceChanged('Source changed after preparing effects')
    folder = root / name
    for _ in range(3):
        with pinned_folder(root) as parent:
            check_cache_drive(root)
            (parent / name).mkdir(exist_ok=True)
        try:
            with _pinned_proxy(folder, None) as pinned:
                lease = os.open(pinned / '.lock', os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        except FileNotFoundError:
            continue   # evicted or cleared between mkdir and open: create it again
        try:
            if not stat.S_ISREG(os.fstat(lease).st_mode):
                raise OSError('Proxy lease must be a regular file')
            fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if direct_cache_path(folder) and os.path.samestat(os.fstat(lease), (folder / '.lock').lstat()):
                break   # not removed by another instance between creation and locking
        except FileNotFoundError:
            pass
        except BaseException:
            os.close(lease)
            raise
        os.close(lease)
    else:
        raise OSError('Proxy folder keeps disappearing')
    try:
        with _pinned_proxy(folder, None) as pinned:
            pin = _proxy_pin(pinned)
            if not os.path.samestat(os.fstat(lease), (pinned / '.lock').lstat()):
                raise OSError('Proxy folder changed during preparation.')
            result = _inspect_proxy(pinned, lease, sequence, quality, recipe, signature)
            return dict(result, directory=folder, lease=lease, pin=pin, signature=signature,
                        window_signatures=window_signatures)
    except BaseException:
        os.close(lease)
        raise


def _inspect_proxy(folder, lease, sequence, quality, recipe, signature):
    count = sequence.frame_count
    meta = _read_meta(folder, count)
    if not _matches(meta, signature, quality, recipe) and os.path.lexists(folder / 'meta.json'):
        # Another instance can still be using the old revision. In that case the
        # viewer falls back to original photos instead of deleting a live proxy.
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(lease), (folder / '.lock').lstat()):
            raise OSError('Proxy folder changed while checking revisions')
        meta = _read_meta(folder, count)
        if not _matches(meta, signature, quality, recipe):
            for stale in folder.glob('w*.ptmproxy'):
                if _window_start(stale.name) is not None:
                    stale.unlink(missing_ok=True)
            (folder / 'meta.json').unlink(missing_ok=True)
            meta = None
        fcntl.flock(lease, fcntl.LOCK_SH)
    if meta is not None:
        os.utime(folder / 'meta.json', follow_symlinks=False)   # least recently used eviction reads this time
    source = tuple(meta['source_size']) if meta is not None else _source_size(sequence.frames[0])
    plan = (tuple(meta['plan']) if meta is not None
            else tuple(recipe.plan) if recipe is not None and recipe.plan is not None else proxy_plan(source))
    fit = plan[0] / max(source) if source else 1
    # A finished frame may be cropped: until the first window reports its size, estimate a square bound.
    size = ((round(source[0] * fit), round(source[1] * fit)) if source and recipe is None
            else (plan[0], plan[0]))
    windows, starts = {}, set(Clip(sequence).starts())
    with os.scandir(folder) as entries:
        entries = list(entries)
    for entry in entries:
        name = entry.name
        start = _window_start(name)
        try:
            if _temporary(name) and time.time() - entry.stat(follow_symlinks=False).st_mtime > 3600:
                os.unlink(entry.path)   # left by a crash while writing
            if start is None:
                continue
            if meta is None or start not in starts:
                continue   # another builder may be between writing its metadata and this window
            fd = _open_file(entry.path)
            try: _window_index(fd, _chunk_bounds(count, start)[1] - start, meta['width'], meta['height'])
            finally: os.close(fd)
            windows[start] = entry.stat().st_size
        except (OSError, ValueError):
            continue  # invalid windows are replaced atomically by the next successful build
    return dict(meta=meta, plan=plan, size=size, windows=windows, bytes=_folder_bytes(folder))


def _write_atomic(path, data, pin=None):
    with _pinned_proxy(path.parent, pin) as folder:
        handle = tempfile.NamedTemporaryFile(dir=folder, prefix=f'.{path.name}.', suffix='.tmp', delete=False)
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(data)
            os.replace(temporary, folder / path.name)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise


def _build(sequence, start, scratch, runner, max_size, decode_scale, quality, folder, meta, recipe,
           signature, window_signature, check_volume=False, pin=None):
    """Builder thread: decode one window natively, encode its frames as JPEG and store the window atomically."""
    began = time.monotonic()
    scratch.check()
    chunk = _prepare_chunk(sequence, start, scratch.name, runner, None, None, None, max_size=max_size, decode_scale=decode_scale,
                           command_hook=recipe.command if recipe else None, background=True)
    try:
        width, height = chunk.width, chunk.height
        frames = _chunk_bounds(sequence.frame_count, start)[1] - start
        jpegs = [_encode(chunk.read(i), width, height, quality) for i in range(frames)]
        source_size = list(chunk.source_size)
    finally:
        chunk.close()
    # Validate just this bounded window after decode, before publishing any bytes.
    actual = hashlib.sha256()
    for path in sequence.frames[start:start + frames]:
        actual.update(_source_record(path, path.stat()))
    if actual.digest() != window_signature:
        raise _SourceChanged('Source changed during preview decoding')
    if check_volume and _disk_budget(folder, 0, 0, int(recipe is not None)) < sum(map(len, jpegs)):
        raise OSError('Cache drive has reached its free-space reserve')
    meta_bytes = 0
    if meta is None:
        meta = {'version': FORMAT, 'source_size': source_size, 'width': width, 'height': height,
                'frame_count': sequence.frame_count, 'quality': quality, 'plan': [max_size, decode_scale],
                'source_signature': signature, 'pipeline': PIPELINE, 'colour': COLOUR,
                'stage': 'processed' if recipe else 'proxy', 'recipe': _key(recipe),
                'requested_plan': recipe.plan if recipe else None}
        data = json.dumps(meta).encode()
        _write_atomic(folder / 'meta.json', data, pin)
        meta_bytes = len(data)
    elif (meta['width'], meta['height']) != (width, height):
        raise ValueError('Proxy window size differs from the clip proxy')
    index, offset = [], WINDOW.size + frames * ENTRY.size
    for jpeg in jpegs:
        index.append(ENTRY.pack(offset, len(jpeg))); offset += len(jpeg)
    _write_atomic(folder / f'w{start:06d}.ptmproxy',
                  b''.join([WINDOW.pack(MAGIC, FORMAT, frames, width, height), *index, *jpegs]), pin)
    return {'meta': meta, 'meta_bytes': meta_bytes, 'size': offset, 'frames': frames, 'seconds': time.monotonic() - began}


def _encode(data, width, height, quality):
    pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, False, 8,
                                             width, height, width * 3)
    ok, jpeg = pixbuf.save_to_bufferv('jpeg', ['quality'], [str(quality)])
    if not ok:
        raise ValueError('Could not encode a proxy frame')
    return jpeg


def _decode_pixbuf(data, width, height):
    loader = GdkPixbuf.PixbufLoader.new_with_type('jpeg')
    wrong_size = False
    def check_size(loader, actual_width, actual_height):
        nonlocal wrong_size
        if (actual_width, actual_height) != (width, height):
            wrong_size = True
            loader.set_size(2, 2)
    loader.connect('size-prepared', check_size)
    try:
        loader.write(data)
        loader.close()
    except GLib.Error as error:
        raise ValueError(f'Damaged proxy frame: {error.message}') from None
    pixbuf = loader.get_pixbuf()
    if (wrong_size or pixbuf is None or (pixbuf.get_width(), pixbuf.get_height()) != (width, height)
            or pixbuf.get_colorspace() != GdkPixbuf.Colorspace.RGB or pixbuf.get_bits_per_sample() != 8
            or pixbuf.get_n_channels() != 3 or pixbuf.get_has_alpha()
            or pixbuf.get_rowstride() < width * 3
            or pixbuf.get_byte_length() < (height - 1) * pixbuf.get_rowstride() + width * 3):
        raise ValueError('Damaged proxy frame')
    return pixbuf


def _decode(data, width, height):
    pixbuf = _decode_pixbuf(data, width, height)
    pixels, stride = pixbuf.read_pixel_bytes().get_data(), pixbuf.get_rowstride()
    row = width * 3
    return pixels if stride == row else b''.join(pixels[y * stride:y * stride + row] for y in range(height))


def _window_index(fd, frames, width, height):
    """[(offset, length)] of a window file, checked against its header, the clip geometry and the file size."""
    header = os.pread(fd, WINDOW.size, 0)
    if len(header) != WINDOW.size or WINDOW.unpack(header) != (MAGIC, FORMAT, frames, width, height):
        raise ValueError('Invalid proxy window header')
    raw = os.pread(fd, frames * ENTRY.size, WINDOW.size)
    if len(raw) != frames * ENTRY.size:
        raise ValueError('Incomplete proxy window index')
    entries, body, size = list(ENTRY.iter_unpack(raw)), WINDOW.size + len(raw), os.fstat(fd).st_size
    for offset, length in entries:
        if offset != body or not 1 <= length <= MAX_FRAME_BYTES or offset + length > size:
            raise ValueError('Proxy window index out of bounds')
        body += length
    if body != size:
        raise ValueError('Unexpected data after proxy window')
    return entries


def _remove_unlocked(folder, before=None, pin=None):
    """Delete a proxy folder no live manager holds; returns the bytes freed."""
    try:
        with pinned_folder(folder.parent) as parent, _pinned_proxy(folder, pin) as pinned:
            return _remove_pinned(pinned, parent / folder.name, before)
    except OSError:
        return 0


def _remove_pinned(folder, location, before):
    try:
        if not os.path.samestat(folder.stat(), location.lstat()):
            return 0
        lease = os.open(folder / '.lock', os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return 0
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lease)
        return 0
    try:
        if not os.path.samestat(os.fstat(lease), (folder / '.lock').lstat()) or os.fstat(lease).st_nlink != 1:
            return 0
        if before is not None and (folder / 'meta.json').lstat().st_mtime >= before:
            return 0  # another session touched it after the initial inventory
        entries = list(folder.iterdir())
        if any((entry.name not in ('.lock', 'meta.json') and _window_start(entry.name) is None
                and not _temporary(entry.name)) or not stat.S_ISREG(entry.lstat().st_mode) for entry in entries):
            return 0   # leave unrecognized files and folders alone
        size = _folder_bytes(folder)
        for entry in entries:
            if entry.name != '.lock':
                entry.unlink(missing_ok=True)
        (folder / '.lock').unlink(missing_ok=True)
        if os.path.samestat(folder.stat(), location.lstat()):
            location.rmdir()
        return size
    except OSError:
        return 0
    finally:
        os.close(lease)


def _evict(folders, local=None, before=None, pins=None):
    # A folder that is already gone (another instance, Clear) counts as freed, not as held.
    return [(_entry_key(folder, local) if local is not None else folder.name,
             _remove_unlocked(folder, before, pins[folder] if pins else None) or not folder.exists())
            for folder in folders]


def _evict_windows(folder, starts, lease, pin):
    """A low-priority clip may be another window's active clip. Respect its shared lease."""
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with _pinned_proxy(folder, pin) as pinned:
            if not os.path.samestat(os.fstat(lease), (pinned / '.lock').lstat()):
                return False
            for start in starts:
                (pinned / f'w{start:06d}.ptmproxy').unlink(missing_ok=True)
        return True
    except OSError:
        return False
    finally:
        try:
            fcntl.flock(lease, fcntl.LOCK_SH)
        finally:
            os.close(lease)


def clear_proxies(root, keep=()):
    """Delete every proxy folder no live manager holds, except those named in ``keep``; returns the bytes freed."""
    spared, freed = set(keep), 0
    for location in available_locations(root):
        try:
            with pinned_folder(location) as pinned, os.scandir(pinned) as entries:
                check_cache_drive(location)
                for entry in entries:
                    if _is_proxy(entry) and entry.name not in spared:
                        try:
                            pin = _proxy_pin(Path(entry.path))
                        except OSError:
                            continue
                        freed += _remove_unlocked(location / entry.name, pin=pin)
        except OSError:
            continue
    return freed


def proxy_summary(root):
    """(bytes, folders) of stored proxies; one folder per sequence and quality."""
    total = count = 0
    for location in available_locations(root):
        try:
            with os.scandir(location) as entries:
                for entry in entries:
                    if _is_proxy(entry):
                        total += _folder_bytes(entry.path); count += 1
        except OSError:
            continue
    return total, count


def proxy_usage(root):
    return proxy_summary(root)[0]


def proxy_names(sequences, quality):
    """Proxy folder names of ``sequences`` at ``quality`` ('low'/'medium'/'high'); unreadable frames are skipped."""
    names = set()
    for sequence in sequences:
        try: names.add(_fingerprint(sequence, QUALITY[quality]))
        except OSError: pass
    return names


def project_proxy_usage(root, sequences, quality):
    """Worker-side project total and individual footprints in caller order, counting shared folders once."""
    roots, charged, sizes = available_locations(root), set(), []
    measured = {}
    total = 0
    for sequence in sequences:
        frames = tuple(sequence.frames)
        if frames in measured:
            sizes.append(measured[frames])
            continue
        size = 0
        try:
            name, signature, _ = _identify(sequence, QUALITY[quality])
        except OSError:
            measured[frames] = 0
            sizes.append(0)
            continue
        for folder in roots:
            target = folder / name
            if not _candidate(target) or not _matches(_read_meta(target, sequence.frame_count), signature, QUALITY[quality]):
                continue
            amount = _folder_bytes(target)
            size += amount
            if target not in charged:
                charged.add(target)
                total += amount
        measured[frames] = size
        sizes.append(size)
    return total, tuple(sizes)


class Coverage(NamedTuple):
    missing: int       # sequences with at least one proxy window not built
    total: int
    frames: int        # frames still to build
    bytes: int         # their estimated size on disk
    ready: tuple = ()  # indices of the sequences whose proxies are complete


def proxy_coverage(root, sequences, quality):
    """What building ``sequences``' proxies would still take; reads names and sizes only (no frame decoding).

    Unreadable frames count as missing: opening them shows the problem where it belongs."""
    roots, missing, frames, per_frame, unknown, ready = available_locations(root), 0, 0, [], [], []
    complete = {}
    for number, sequence in enumerate(sequences):
        source = tuple(sequence.frames)
        if source in complete:
            if complete[source]:
                ready.append(number)
            continue
        starts, count = Clip(sequence).starts(), sequence.frame_count
        try:
            name, signature, _ = _identify(sequence, QUALITY[quality])
            built = {}
            for root in roots:
                folder = root / name
                if not _candidate(folder):
                    continue
                meta = _read_meta(folder, count)
                if not _matches(meta, signature, QUALITY[quality]):
                    continue
                available = {}
                for start in starts:
                    try:
                        fd = _open_file(folder / f'w{start:06d}.ptmproxy')
                        try:
                            _window_index(fd, _chunk_bounds(count, start)[1] - start, meta['width'], meta['height'])
                            available[start] = os.fstat(fd).st_size
                        finally:
                            os.close(fd)
                    except (OSError, ValueError):
                        continue
                if len(available) > len(built):
                    built = available
                if len(built) == len(starts):
                    break
        except OSError:
            built = {}
        if built:
            per_frame.append(sum(built.values()) / sum(_chunk_bounds(count, s)[1] - s for s in built))
        todo = sum(_chunk_bounds(count, start)[1] - start for start in starts if start not in built)
        complete[source] = not todo
        if todo:
            missing += 1; frames += todo; unknown.append((sequence, todo))
        else:
            ready.append(number)
    if per_frame:
        rate = sum(per_frame) / len(per_frame)
    elif unknown:   # nothing built yet: one header stands for all (a shortcut: mixed cameras estimate roughly)
        try: source = _source_size(unknown[0][0].frames[0])
        except (OSError, GLib.Error): source = None
        side = proxy_plan(source)[0]
        fit = side / max(source) if source else 1
        rate = (source[0] * fit * source[1] * fit if source else side * side) / 2   # 4 bits per pixel, like Clip.estimate
    return Coverage(missing, len(complete), frames, round(rate * frames) if frames else 0, tuple(ready))


def _remove_abandoned(root):
    """Delete scrub folders whose lock no live cache holds (left by a crash or kill, or by earlier versions)."""
    try:
        with pinned_folder(root) as pinned:
            check_cache_drive(Path(root))
            _remove_abandoned_in(pinned)
    except OSError:
        return


def _remove_abandoned_in(root):
    for folder in root.glob('scrub-*'):
        try:
            # A folder younger than a minute may be between creation and its owner's lock.
            if not folder.is_dir() or folder.is_symlink() or time.time() - folder.stat().st_mtime < 60:
                continue
        except OSError:
            continue
        try:
            lease = os.open(folder / '.lock', os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue  # being created right now; its owner locks it next
        except OSError:
            continue
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lease)
            continue
        try:
            if (not stat.S_ISREG(os.fstat(lease).st_mode)
                    or not os.path.samestat(os.fstat(lease), (folder / '.lock').lstat())):
                continue
            chunks = [entry for entry in folder.iterdir() if entry.name != '.lock']
            if any(not entry.name.startswith('chunk-') or not stat.S_ISDIR(entry.lstat().st_mode)
                   or any(child.name != 'frames.ptmcache' or not stat.S_ISREG(child.lstat().st_mode)
                          for child in entry.iterdir()) for entry in chunks):
                continue
            for entry in chunks:
                (entry / 'frames.ptmcache').unlink(missing_ok=True)
                entry.rmdir()
            (folder / '.lock').unlink()
            folder.rmdir()
        except OSError:
            continue
        finally:
            os.close(lease)
