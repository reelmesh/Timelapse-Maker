"""Persistent proxy media: every clip's frames, viewer-sized, stored as JPEG windows so scrubbing and stepping read
small files instead of decoding photos.

Each sequence gets ``root/<fingerprint>/`` (the fingerprint covers every frame's name, size and mtime, so a changed
photo gets a fresh proxy and the stale one is evicted later, least recently used first). A window holds the frames of
one playback window (``w{start:06d}.ptmproxy``), decoded by the native worker under the shared decode lock and
encoded with GdkPixbuf. Building is background work (shown clip first, then the clips in priority order), paused for
stills, playback and export, within a disk budget. A live manager holds a shared lock on each current clip's folder;
eviction and clearing skip locked folders, so two app instances never delete each other's proxies.
"""
from concurrent.futures import ThreadPoolExecutor
from collections import deque
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import struct
import tempfile
import threading
import time
from typing import Callable, NamedTuple

import gi
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GdkPixbuf, GLib

from .playback import CACHE_MAX_BYTES, CHUNK_FRAMES, PlaybackCache, _chunk_bounds, _prepare_chunk
from .preferences import runtime_values
from .resources import disk_budgets


def render_budget(root, used=0, cap_gib=0):
    """Automatic render-cache ceiling (plan §3.4): half the space above max(20 GiB, 10 % of the volume) and the
    5 GiB export reserve, counting what the cache already holds as available to it; ``cap_gib`` > 0 caps it."""
    folder = Path(root)
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    try:
        usage = shutil.disk_usage(folder)
    except OSError:
        return 0
    automatic = disk_budgets(usage.free, usage.total, renders_used=used)[1]
    return min(automatic, cap_gib * 1024**3) if cap_gib > 0 else automatic


def preview_budget():
    """The Preferences preview-cache allowance in bytes (Play and scrubbing share it)."""
    return min(CACHE_MAX_BYTES, runtime_values()["preview-cache-mib"] * 1024**2)


DECODE_SCALES = (8, 4, 2, 1)   # JPEG reduced-scale decoding (IDCT scaling) steps
MAX_PREVIEW = 1280             # preview and cache raster limit (playback cache format)
QUALITY = {'low': 75, 'medium': 88, 'high': 95}   # proxy JPEG quality
FORMAT = 1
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


class ClipStatus(NamedTuple):
    state: str   # pending, queued, caching, cached, over_budget, failed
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
        self.directory = self.meta = self.plan = self.lease = None   # set once the builder fingerprinted it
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

    def missing(self):
        return [start for start in self.starts() if start not in self.windows and start not in self.failed]

    def cached(self, index):
        return _chunk_bounds(self.sequence.frame_count, index)[0] in self.windows

    def estimate(self, typical=None):
        """Bytes of a window not built yet: the clip's mean window, else ``typical`` (any clip's), else 4 bits/px."""
        if self.windows:
            return sum(self.windows.values()) // len(self.windows)
        if typical:
            return typical
        width, height = (self.meta['width'], self.meta['height']) if self.meta else self.size
        return CHUNK_FRAMES * width * height // 2

    def read(self, index):
        """(RGB8 rows, width, height, source size) of a built frame; ValueError/OSError if its window is damaged."""
        start, end = _chunk_bounds(self.sequence.frame_count, index)
        meta = self.meta
        if start not in self.windows or meta is None:
            return None
        width, height = meta['width'], meta['height']
        fd = os.open(self.directory / f'w{start:06d}.ptmproxy', os.O_RDONLY | os.O_CLOEXEC)
        try:
            offset, length = _window_index(fd, end - start, width, height)[index - start]
            data = os.pread(fd, length, offset)
        finally:
            os.close(fd)
        if len(data) != length:
            raise OSError('Incomplete proxy frame')
        return _decode(data, width, height), width, height, tuple(meta['source_size'])


class ScrubManager:
    """Proxy media for every clip in the export: the shown clip around its playhead first, then the clips in
    priority order, within the disk budget; one builder, one decoder at a time.

    The main thread reads single frames; fingerprinting, scans, encoding and deletion run on the builder thread.
    """

    def __init__(self, root, *, quality, runner_factory, on_ready, disk_budget):
        self.root = Path(root)
        self.quality = QUALITY[quality]
        self._runner_factory, self._on_ready, self._budget = runner_factory, on_ready, disk_budget
        self.root.mkdir(parents=True, exist_ok=True)
        # Raw windows wait here before encoding; held for the manager's lifetime like the old scrub folders.
        self.directory = tempfile.TemporaryDirectory(prefix='scrub-', dir=self.root)
        self._lease = os.open(Path(self.directory.name) / '.lock', os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        fcntl.flock(self._lease, fcntl.LOCK_EX)
        self.clips = {}          # ref -> Clip
        self.order = []          # refs by priority
        self.active = None
        self.version = 0         # bumps when windows are stored or evicted (redraw cache bars only then)
        self.complete = False    # nothing more fits or is missing: the status label hides
        self.paused = False
        self._stale = None       # proxy folder -> [mtime, bytes] of folders no current clip uses (LRU)
        self._stuck = set()      # stale folders another instance holds
        self._rates = deque(maxlen=8)   # (frames, seconds) of recent builds
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='scrub-builder')
        self._future = self._pending = self._runner = self._worker = None
        self._closed = threading.Event()
        self._submit(('scan', None, None, None), _scan, self.root)   # may delete gigabytes: never on the GTK thread

    # --- clips -------------------------------------------------------------------------------------
    def set_clips(self, clips, active, used=None, recipes=None):
        """``clips``: [(ref, sequence)] by priority; ``active``: the shown clip's ref;
        ``used``: {ref: (first, last)} source frames each clip shows in the output;
        ``recipes``: {ref: Recipe} (a missing ref or None builds a plain proxy)."""
        self._collect()
        wanted, recipes = dict(clips), recipes or {}
        for ref in list(self.clips):
            clip = self.clips[ref]
            if (ref not in wanted or (wanted[ref] is not clip.sequence and wanted[ref].frames != clip.sequence.frames)
                    or _key(recipes.get(ref)) != _key(clip.recipe)):
                if self._pending and self._pending[3] is clip and self._runner is not None:
                    self._runner.cancel()
                self._drop(clip); del self.clips[ref]
                self.version += 1
        for ref, sequence in clips:
            if ref not in self.clips:
                self.clips[ref] = Clip(sequence, recipe=recipes.get(ref))
                self.complete = False
            if used is not None: self.clips[ref].used = used.get(ref)
        order = [ref for ref, _ in clips]
        if order != self.order or active != self.active:
            self.complete = False
        self.order, self.active = order, active

    def clip(self, ref):
        return self.clips.get(ref)

    # --- reading -----------------------------------------------------------------------------------
    def frame(self, ref, index):
        self._collect()
        self.focus(ref, index)
        clip = self.clips.get(ref)
        if clip is None:
            return None
        try:
            return clip.read(index)
        except (OSError, ValueError):
            # A damaged or vanished window counts as missing and is built again.
            start, _ = _chunk_bounds(clip.sequence.frame_count, index)
            size = clip.windows.pop(start, 0)
            clip.bytes -= size
            try: (clip.directory / f'w{start:06d}.ptmproxy').unlink(missing_ok=True)
            except OSError: pass
            self.version += 1; self.complete = False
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
            clip.target, self.complete = index, False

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

    def resume(self):
        if self.paused:
            self.paused, self.complete = False, False

    def cancel(self):
        self._closed.set()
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
            state = 'cached' if clip.windows or not clip.failed else 'failed'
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
        """Bytes of every proxy under the root (as scanned at start, then tracked)."""
        return (sum(b for _, b in (self._stale or {}).values())
                + sum(clip.bytes for clip in self.clips.values() if clip.lease is not None))

    def close(self):
        """Off the main thread: wait for a cancelled build and release the scratch folder; proxies stay."""
        self.cancel()
        try:
            self._executor.shutdown(wait=True)
            self._collect()
        finally:
            for clip in self.clips.values():
                self._drop(clip)
            if self._worker is not None:
                self._worker.close()
                self._worker = None
            try:
                self.directory.cleanup()
            finally:
                os.close(self._lease)

    # --- helpers -----------------------------------------------------------------------------------
    def _submit(self, pending, function, *args):
        self._pending = pending
        self._future = self._executor.submit(function, *args)
        self._future.add_done_callback(lambda _future: self._on_ready(self))

    def _drop(self, clip):
        if clip.lease is not None:
            os.close(clip.lease); clip.lease = None
            if self._stale is not None:
                self._stale[clip.directory.name] = [time.time(), clip.bytes]

    def _collect(self):
        future = self._future
        if future is None or not future.done():
            return
        self._future = None
        (kind, ref, start, pending_clip), runner = self._pending, self._runner
        self._pending = self._runner = None
        clip = self.clips.get(ref)
        current = clip is pending_clip and not self._closed.is_set()
        try:
            result = future.result()
        except Exception:
            if kind == 'scan':
                self._stale = {}
            elif kind == 'prepare' and current:
                clip.error = True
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
        elif kind == 'prepare':
            if not current:
                os.close(result['lease'])  # replaced (relink, rescan) or closed while fingerprinting
                return
            clip.directory, clip.lease, clip.meta, clip.plan = result['directory'], result['lease'], result['meta'], result['plan']
            clip.windows, clip.bytes, clip.decode_scale = result['windows'], result['bytes'], result['plan'][1]
            clip.size = result['size']
            self._stale.pop(clip.directory.name, None)
            self.version += 1
        elif kind == 'build':
            if current:   # a replaced clip's window stays on disk for a later session
                clip.meta, clip.windows[start] = result['meta'], result['size']
                clip.bytes += result['size'] + result['meta_bytes']
                self.version += 1
            self._rates.append((result['frames'], result['seconds']))
        elif kind == 'evict':
            for name, freed in result:
                if freed: self._stale.pop(name, None)
                else: self._stuck.add(name)

    def _priority(self):
        return ([self.active] if self.active in self.clips else []) + [r for r in self.order if r != self.active]

    def _next(self, excluded=()):
        """The next job: fingerprint new clips, then the most important missing window within the disk budget."""
        priority = self._priority()
        for ref in priority:
            clip = self.clips[ref]
            if clip.directory is None and not clip.error:
                return ('prepare', ref, None, clip), _prepare, self.root, clip.sequence, self.quality, clip.recipe
        budget = self._budget()
        built = [size for clip in self.clips.values() for size in clip.windows.values()]
        typical = sum(built) // len(built) if built else None
        stale = sorted((mtime, size, name) for name, (mtime, size) in self._stale.items() if name not in self._stuck)
        # Project the missing windows in priority order: clips beyond what the budget holds are left out.
        room, over = budget - self.disk_usage() + sum(size for _, size, _ in stale), False
        for ref in priority:
            clip = self.clips[ref]
            missing = clip.missing() if clip.directory is not None else []
            need = len(missing) * clip.estimate(typical) if missing else 0
            if ref != self.active:
                over = over or need > room or ref in excluded
            clip.over_budget = bool(missing) and (over or ref in excluded)
            if not clip.over_budget: room -= need
        candidates = [((position, clip.window_ranks()[start]), ref, start) for position, ref in enumerate(priority)
                      for clip in (self.clips[ref],) if clip.directory is not None and not clip.over_budget
                      for start in clip.missing()]
        if not candidates:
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
                return ('evict', None, None, None), _evict, victims
            lower = [self.clips[r] for r in reversed(priority) if r != self.active and self.clips[r].windows]
            if ref == self.active and lower:
                # The shown clip makes room from the lowest-priority clip's proxy (its folder and metadata stay).
                victim = lower[0]
                starts, victim.bytes = list(victim.windows), victim.bytes - sum(victim.windows.values())
                victim.windows = {}
                self.version += 1
                return ('evict', None, None, None), _evict_windows, victim.directory, starts
            return self._next((*excluded, ref))
        if self._worker is None or self._worker._cancelled.is_set():
            if self._worker is not None: self._worker.close()
            self._worker = self._runner_factory()
        self._runner = self._worker
        if not getattr(self._worker, 'persistent', False): self._worker = None
        return (('build', ref, start, clip), _build, clip.sequence, start, self.directory.name, self._runner,
                clip.plan[0], clip.decode_scale, self.quality, clip.directory, clip.meta,
                clip.recipe.command if clip.recipe else None)


def _source_size(path):
    """Width and height from the file header (no EXIF orientation; the native window reports the final size)."""
    _, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
    return (width, height) if width and height else None


def _key(recipe):
    return None if recipe is None else recipe.key


def _fingerprint(sequence, quality, recipe_key=None):
    # Without a recipe the text is exactly the plain proxy's, so existing proxies keep their folders.
    fields = [FORMAT, quality, str(sequence.directory), sequence.suffix] + ([recipe_key] if recipe_key is not None else [])
    digest = hashlib.sha256(json.dumps(fields).encode())
    for path in sequence.frames:
        stat = path.stat()
        digest.update(f'{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}\n'.encode())
    return digest.hexdigest()[:32]


def _is_proxy(entry):
    name = entry.name
    return len(name) == 32 and all(c in '0123456789abcdef' for c in name) and entry.is_dir(follow_symlinks=False)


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
    with os.scandir(root) as entries:
        for entry in entries:
            if _is_proxy(entry):
                try: mtime = os.stat(Path(entry.path) / 'meta.json').st_mtime
                except OSError: mtime = 0
                folders[entry.name] = [mtime, _folder_bytes(entry.path)]
    return folders


def _read_meta(folder, count):
    try:
        meta = json.loads((folder / 'meta.json').read_text())
        if (meta['version'] == FORMAT and meta['frame_count'] == count and 2 <= meta['width'] <= MAX_PREVIEW
                and 2 <= meta['height'] <= MAX_PREVIEW and len(meta['source_size']) == 2 and len(meta['plan']) == 2):
            return meta
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _prepare(root, sequence, quality, recipe=None):
    """Builder thread: fingerprint the frames, lock the clip's folder (shared) and list its valid windows."""
    folder = root / _fingerprint(sequence, quality, _key(recipe))
    for _ in range(3):
        folder.mkdir(exist_ok=True)
        try:
            lease = os.open(folder / '.lock', os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        except FileNotFoundError:
            continue   # evicted or cleared between mkdir and open: create it again
        fcntl.flock(lease, fcntl.LOCK_SH)
        try:
            if os.fstat(lease).st_ino == os.stat(folder / '.lock').st_ino:
                break   # not removed by another instance between creation and locking
        except FileNotFoundError:
            pass
        os.close(lease)
    else:
        raise OSError('Proxy folder keeps disappearing')
    try:
        count = sequence.frame_count
        meta = _read_meta(folder, count)
        if meta is not None:
            os.utime(folder / 'meta.json')   # least recently used eviction reads this time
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
            start = int(name[1:7]) if name[1:7].isdigit() else -1
            try:
                if name.endswith('.tmp') and time.time() - entry.stat().st_mtime > 3600:
                    os.unlink(entry.path)   # left by a crash while writing
                if not (name.startswith('w') and name.endswith('.ptmproxy')):
                    continue
                if meta is None or start not in starts:
                    raise ValueError('Orphan proxy window')
                fd = os.open(entry.path, os.O_RDONLY | os.O_CLOEXEC)
                try: _window_index(fd, _chunk_bounds(count, start)[1] - start, meta['width'], meta['height'])
                finally: os.close(fd)
                windows[start] = entry.stat().st_size
            except (OSError, ValueError):
                Path(entry.path).unlink(missing_ok=True)   # damaged: built again
        return {'directory': folder, 'lease': lease, 'meta': meta, 'plan': plan, 'size': size, 'windows': windows,
                'bytes': _folder_bytes(folder)}
    except Exception:
        os.close(lease)
        raise


def _write_atomic(path, data):
    temporary = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _build(sequence, start, scratch, runner, max_size, decode_scale, quality, folder, meta, command_hook=None):
    """Builder thread: decode one window natively, encode its frames as JPEG and store the window atomically."""
    began = time.monotonic()
    chunk = _prepare_chunk(sequence, start, scratch, runner, None, None, None, max_size=max_size, decode_scale=decode_scale,
                           command_hook=command_hook, background=True)
    try:
        width, height = chunk.width, chunk.height
        frames = _chunk_bounds(sequence.frame_count, start)[1] - start
        jpegs = [_encode(chunk.read(i), width, height, quality) for i in range(frames)]
        source_size = list(chunk.source_size)
    finally:
        chunk.close()
    meta_bytes = 0
    if meta is None:
        meta = {'version': FORMAT, 'source_size': source_size, 'width': width, 'height': height,
                'frame_count': sequence.frame_count, 'quality': quality, 'plan': [max_size, decode_scale]}
        data = json.dumps(meta).encode()
        _write_atomic(folder / 'meta.json', data)
        meta_bytes = len(data)
    elif (meta['width'], meta['height']) != (width, height):
        raise ValueError('Proxy window size differs from the clip proxy')
    index, offset = [], WINDOW.size + frames * ENTRY.size
    for jpeg in jpegs:
        index.append(ENTRY.pack(offset, len(jpeg))); offset += len(jpeg)
    _write_atomic(folder / f'w{start:06d}.ptmproxy',
                  b''.join([WINDOW.pack(MAGIC, FORMAT, frames, width, height), *index, *jpegs]))
    return {'meta': meta, 'meta_bytes': meta_bytes, 'size': offset, 'frames': frames, 'seconds': time.monotonic() - began}


def _encode(data, width, height, quality):
    pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, False, 8,
                                             width, height, width * 3)
    ok, jpeg = pixbuf.save_to_bufferv('jpeg', ['quality'], [str(quality)])
    if not ok:
        raise ValueError('Could not encode a proxy frame')
    return jpeg


def _decode(data, width, height):
    loader = GdkPixbuf.PixbufLoader.new_with_type('jpeg')
    try:
        loader.write(data)
        loader.close()
    except GLib.Error as error:
        raise ValueError(f'Damaged proxy frame: {error.message}') from None
    pixbuf = loader.get_pixbuf()
    if (pixbuf is None or (pixbuf.get_width(), pixbuf.get_height()) != (width, height)
            or pixbuf.get_n_channels() != 3 or pixbuf.get_has_alpha()):
        raise ValueError('Damaged proxy frame')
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
    if any(offset < body or length == 0 or offset + length > size for offset, length in entries):
        raise ValueError('Proxy window index out of bounds')
    return entries


def _remove_unlocked(folder):
    """Delete a proxy folder no live manager holds; returns the bytes freed."""
    try:
        lease = os.open(folder / '.lock', os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    except OSError:
        return 0
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lease)
        return 0
    try:
        size = _folder_bytes(folder)
        shutil.rmtree(folder, ignore_errors=True)
        return size
    finally:
        os.close(lease)


def _evict(folders):
    # A folder that is already gone (another instance, Clear) counts as freed, not as held.
    return [(folder.name, _remove_unlocked(folder) or not folder.exists()) for folder in folders]


def _evict_windows(folder, starts):
    for start in starts:
        (folder / f'w{start:06d}.ptmproxy').unlink(missing_ok=True)
    return []


def clear_proxies(root, keep=()):
    """Delete every proxy folder no live manager holds, except those named in ``keep``; returns the bytes freed."""
    root, keep = Path(root), set(keep)
    try:
        with os.scandir(root) as entries:
            folders = [Path(entry.path) for entry in entries if _is_proxy(entry) and entry.name not in keep]
    except FileNotFoundError:
        return 0
    return sum(_remove_unlocked(folder) for folder in folders)


def proxy_summary(root):
    """(bytes, folders) of stored proxies; one folder per sequence and quality."""
    total = count = 0
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if _is_proxy(entry):
                    total += _folder_bytes(entry.path); count += 1
    except FileNotFoundError:
        pass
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


class Coverage(NamedTuple):
    missing: int       # sequences with at least one proxy window not built
    total: int
    frames: int        # frames still to build
    bytes: int         # their estimated size on disk
    ready: tuple = ()  # indices of the sequences whose proxies are complete


def proxy_coverage(root, sequences, quality):
    """What building ``sequences``' proxies would still take; reads names and sizes only (no frame decoding).

    Unreadable frames count as missing: opening them shows the problem where it belongs."""
    root, missing, frames, per_frame, unknown, ready = Path(root), 0, 0, [], [], []
    for number, sequence in enumerate(sequences):
        starts, count = Clip(sequence).starts(), sequence.frame_count
        try:
            folder = root / _fingerprint(sequence, QUALITY[quality])
            meta = _read_meta(folder, count)
            built = {start: (folder / f'w{start:06d}.ptmproxy').stat().st_size for start in starts
                     if meta is not None and (folder / f'w{start:06d}.ptmproxy').is_file()}
        except OSError:
            meta, built = None, {}
        if built:
            per_frame.append(sum(built.values()) / sum(_chunk_bounds(count, s)[1] - s for s in built))
        todo = sum(_chunk_bounds(count, start)[1] - start for start in starts if start not in built)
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
    return Coverage(missing, len(sequences), frames, round(rate * frames) if frames else 0, tuple(ready))


def _remove_abandoned(root):
    """Delete scrub folders whose lock no live cache holds (left by a crash or kill, or by earlier versions)."""
    for folder in root.glob('scrub-*'):
        try:
            # A folder younger than a minute may be between creation and its owner's lock.
            if not folder.is_dir() or folder.is_symlink() or time.time() - folder.stat().st_mtime < 60:
                continue
        except OSError:
            continue
        try:
            lease = os.open(folder / '.lock', os.O_RDWR | os.O_CLOEXEC)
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
            shutil.rmtree(folder, ignore_errors=True)
        finally:
            os.close(lease)
