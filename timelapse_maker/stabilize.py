"""Stabilize: disk-backed motion analysis and per-frame shifts; no GTK imports."""
from __future__ import annotations

from array import array
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import dataclass
import math
import os
from pathlib import Path
import struct
import tempfile

from .deflicker import HEADER, MAX_FRAMES, Analysis, ExposureSession, _header, _signature, run_analysis
from .engine import RenderSettings, TimingMap, trimmed_sequence, validate_cleanup
from .native import still_preview_command

MOTION = struct.Struct('<ddd')
OFFSET = struct.Struct('<dd')
MAX_ZOOM = 2.
GRAPH_POINTS = 2048   # sub-timeline samples: about one per pixel of a wide panel


def analysis_key(sequence, settings):
    key = (sequence, settings.trim_start, settings.trim_end, settings.stabilize_region)
    if settings.stabilize_model == 'translation':
        return key
    from .subject_tracking import reference_frame
    return (*key, settings.stabilize_model, reference_frame(settings),
            settings.stabilize_regions, settings.stabilize_exclusions)


def offsets_key(settings):
    key = (settings.stabilize_smoothing, settings.stabilize_nodes, settings.trim_cuts)
    if settings.stabilize_model == 'translation':
        return (*key, settings.stabilize_zoom_limit if settings.stabilize_fill else None)
    return (*key, settings.stabilize_model, settings.stabilize_corners, settings.stabilize_fill,
            settings.stabilize_zoom_limit, settings.crop_enabled, settings.crop_x, settings.crop_y,
            settings.crop_width, settings.crop_height)


def trimmed_nodes(settings, count):
    """``stabilize_nodes`` as ``(index, axis, delta)`` in the trimmed decode domain (In = 0); others dropped."""
    return tuple((frame - settings.trim_start, axis, delta) for frame, axis, delta in settings.stabilize_nodes
                 if 0 <= frame - settings.trim_start < count)


def axis_nodes(nodes, axis, count):
    """Sorted ``(index, delta)`` anchors of one axis: implicit zeros at 0 and count − 1 unless a node sits there."""
    points = dict.fromkeys({0, count - 1}, 0.) if count > 0 else {}
    points.update((index, float(delta)) for index, a, delta in nodes if a == axis and 0 <= index < count)
    return sorted(points.items())


def node_delta(nodes, axis, index, count):
    """Kept-path delta of ``axis`` at trimmed ``index``, linear between that axis's anchors; 0 outside the clip.

    ``nodes`` are ``(index, axis, delta)`` triples, or the ``axis_nodes`` anchor list (then axis and count are
    ignored) so a caller sampling many points builds the anchors once."""
    anchors = nodes if nodes and len(nodes[0]) == 2 else axis_nodes(nodes, axis, count)
    k = bisect_right(anchors, (index, math.inf))
    if k == 0: return 0.
    (a, da) = anchors[k - 1]
    if a == index: return da
    if k == len(anchors): return 0.
    b, db = anchors[k]
    return da + (db - da) * (index - a) / (b - a)


def _validate_nodes(nodes, count):
    for node in nodes:
        if (len(node) != 3 or type(node[0]) is not int or not 0 <= node[0] < count or node[1] not in (0, 1)
                or type(node[1]) is not int or type(node[2]) not in (int, float)
                or not math.isfinite(node[2]) or abs(node[2]) > 32768):
            raise ValueError('Stabilize nodes must be (frame, axis, offset) values inside the clip')


def _subtract_nodes(path, anchors):
    """path_i −= delta_i in place, walking each segment between anchors (no per-frame objects)."""
    for (a, da), (b, db) in zip(anchors, anchors[1:]):
        if da == db == 0: continue
        slope = (db - da) / (b - a)
        for i in range(a, b):
            path[i] -= da + slope * (i - a)
    if anchors:
        path[anchors[-1][0]] -= anchors[-1][1]


def default_region(source):
    """Centre 80 % of the stored source raster."""
    from .metadata import inspect_file
    metadata = inspect_file(source)
    width, height = metadata['width'], metadata['height']
    x, y = width // 10, height // 10
    return x, y, width - 2 * x, height - 2 * y


def motion_command(sequence, settings, destination, region):
    """Native standalone CPU phase-correlation pass writing PTMMOTN1 over the trimmed frames."""
    source = trimmed_sequence(sequence, settings)
    if source.frame_count > MAX_FRAMES:
        raise ValueError('Stabilize supports at most ten million source frames')
    if len(region) != 4 or any(type(v) is not int for v in region) or min(region[:2]) < 0 or min(region[2:]) < 2:
        raise ValueError('Stabilize area must be integer x, y, width and height')
    command = still_preview_command(source.frames[0], Path(destination))
    command[command.index('--still-preview')] = '--analyze-motion'
    values = {'--input': str(source.pattern), '--start': source.start_number, '--frames': str(source.frame_count),
              '--crop-x': region[0], '--crop-y': region[1], '--crop-width': region[2], '--crop-height': region[3]}
    for key, value in values.items(): command[command.index(key) + 1] = str(value)
    return command


def _motion(handle):
    raw = handle.read(MOTION.size)
    if len(raw) != MOTION.size:
        raise ValueError('Incomplete motion sample')
    dx, dy, confidence = MOTION.unpack(raw)
    if not (all(math.isfinite(v) and abs(v) <= 32768 for v in (dx, dy))
            and math.isfinite(confidence) and 0 <= confidence <= 1):
        raise ValueError('Invalid motion sample')
    # An unreliable match counts as no motion rather than a jump.
    return (dx, dy, confidence) if confidence >= .25 else (0., 0., 0.)


def write_offsets(motion, destination, size, *, smoothing=0, nodes=(), cuts=(), zoom_limit=None, cancelled=lambda: False):
    """PTMSTAB1 d_i = path_i − (kept_i + delta_i) from PTMMOTN1; Lock (0) keeps frame 0's position, Smooth the
    moving average, and ``nodes`` (trimmed ``(index, axis, delta)``, see ``node_delta``) pin that kept path.
    ``summary['graph']`` keeps the automatic kept path, without the node deltas.

    Tracking and offsets span In..Out, including ``cuts`` (half-open ranges relative to In). Only frames
    kept for output contribute to smoothing, centre and fill. Recentre on the middle of each axis's kept range
    so ``zoom`` only needs to cover its half-spread, ``max_shift`` (math.inf zoom if motion is too large).
    If a fill limit is supplied, keep the same fraction of each axis's correction on every frame.
    shortcut: holds the two cumulative paths in RAM (160 MB at ten million frames); stream if needed.
    """
    from .ramp import moving_average
    if type(smoothing) is not int or not (smoothing == 0 or (3 <= smoothing <= 301 and smoothing % 2)):
        raise ValueError('Stabilize smoothing must be 0 (Lock) or an odd frame count from 3 to 301')
    destination = Path(destination)
    xs, ys, flags = array('d'), array('d'), bytearray()
    with open(motion, 'rb') as handle:
        count = _header(handle, b'PTMMOTN1', MOTION.size)
        kept = TimingMap(RenderSettings(trim_cuts=cuts), count).kept_ranges
        x = y = 0.
        for i in range(count):
            if i % 4096 == 0 and cancelled(): raise ValueError('Stabilize analysis cancelled')
            dx, dy, confidence = _motion(handle)
            if i:
                x += dx; y += dy
            xs.append(x); ys.append(y); flags.append(bool(i) and not confidence)
    unreliable = sum(flags.count(1, start, end) for start, end in kept)
    smooth = (tuple(moving_average(axis, smoothing, kept=kept, cancelled=cancelled) for axis in (xs, ys))
              if smoothing else None)
    graph = graph_points(xs, ys, smooth, flags, ranges=kept)
    if smooth is not None:
        for i in range(count):
            xs[i] -= smooth[0][i]; ys[i] -= smooth[1][i]
    _validate_nodes(nodes, count)
    _subtract_nodes(xs, axis_nodes(nodes, 0, count)); _subtract_nodes(ys, axis_nodes(nodes, 1, count))
    def extent(axis):
        samples = memoryview(axis)   # slices over a long kept run need no second copy
        low = min(min(samples[start:end]) for start, end in kept)
        high = max(max(samples[start:end]) for start, end in kept)
        return (high + low) / 2, (high - low) / 2

    centre_x, limit_x = extent(xs)
    centre_y, limit_y = extent(ys)
    width, height = size
    room = min(width - 2 * limit_x, height - 2 * limit_y)
    required = max(width / (width - 2 * limit_x), height / (height - 2 * limit_y)) if room > 0 else math.inf
    fraction, zoom = 1., required
    if zoom_limit is not None:
        if type(zoom_limit) not in (int, float) or not 1 <= zoom_limit <= MAX_ZOOM:
            raise ValueError('Stabilize fill limit must be between 1 and 2')
        if required > zoom_limit:
            zoom = zoom_limit
            fraction = (1 - 1 / zoom) / max(2 * limit_x / width, 2 * limit_y / height)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('wb', dir=destination.parent, prefix='.stabilize-', delete=False) as output:
            temporary = Path(output.name)
            output.write(HEADER.pack(b'PTMSTAB1', count, OFFSET.size))
            for i in range(count):
                if i % 4096 == 0 and cancelled(): raise ValueError('Stabilize analysis cancelled')
                output.write(OFFSET.pack((xs[i] - centre_x) * fraction, (ys[i] - centre_y) * fraction))
            output.flush(); os.fsync(output.fileno())
        if cancelled(): raise ValueError('Stabilize analysis cancelled')
        os.replace(temporary, destination)
    finally:
        if temporary is not None: temporary.unlink(missing_ok=True)
    return {'frames': count, 'unreliable_frames': unreliable, 'max_shift': (limit_x * fraction, limit_y * fraction),
            'zoom': zoom, 'required_zoom': required if math.isfinite(required) else None,
            'correction_fraction': fraction, 'graph': graph}


def graph_points(xs, ys, smooth, flags, limit=GRAPH_POINTS, *, ranges=None):
    """Sub-timeline samples ``(index, path_x, path_y, kept_x, kept_y, reliable)``: the cumulative camera path and
    the part Smooth keeps (Lock keeps frame 0's position), at most ``limit`` of them. Each sample stands for a run of
    frames: it is the frame with the largest correction (so a shake spike survives) and is unreliable if any is."""
    ranges = ((0, len(xs)),) if ranges is None else ranges
    count = sum(end - start for start, end in ranges)
    step = max(1, -(-count // limit))
    kept = (lambda i: (smooth[0][i], smooth[1][i])) if smooth else (lambda i: (xs[0], ys[0]))
    points = []
    # Exclude cuts before decimation so a discarded bump cannot hide an adjacent retained sample.
    for i, index in enumerate(j for start, end in ranges for j in range(start, end)):
        if i % step == 0:
            largest, uncertain = -1., False
        x, y = kept(index)
        removed = (xs[index] - x)**2 + (ys[index] - y)**2
        if removed > largest:
            candidate, largest = (index, xs[index], ys[index], x, y), removed
        uncertain |= bool(flags[index])
        if (i + 1) % step == 0 or i + 1 == count:
            points.append((*candidate, not uncertain))
    return tuple(points)


def read_offset(path, index):
    with open(path, 'rb') as handle:
        count = _header(handle, b'PTMSTAB1', OFFSET.size)
        if type(index) is not int or not 0 <= index < count:
            raise ValueError('Frame is outside the motion analysis')
        handle.seek(HEADER.size + index * OFFSET.size)
        dx, dy = OFFSET.unpack(handle.read(OFFSET.size))
    if not all(math.isfinite(v) for v in (dx, dy)):
        raise ValueError('Invalid stabilize offset')
    return dx, dy


@dataclass(frozen=True)
class StabilizePlan:
    """A copied offsets file plus what native_command needs, after the session closes."""
    path: Path
    zoom: float
    key: tuple
    offsets_key: tuple


@contextmanager
def analyze_motion(sequence, settings, root, runner, *, region, progress=None):
    source = trimmed_sequence(sequence, settings)
    root = Path(root); root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='stabilize-', dir=root) as directory:
        motion = Path(directory) / 'motion.ptm'
        signature = run_analysis(sequence, settings, runner, motion_command(sequence, settings, motion, region),
                                 ((motion, b'PTMMOTN1', MOTION.size),), progress)
        yield Analysis(motion, signature, source.frame_count, source.first_number, region, None, Path(directory))


class StabilizeSession:
    """One worker-owned motion analysis and offsets file, like ExposureSession.

    ``state`` is 'idle' or 'ready'; ``summary`` holds frames, unreliable_frames, max_shift, zoom.
    """
    index_of = ExposureSession.index_of
    verify = ExposureSession.verify
    first_number = ExposureSession.first_number

    def __init__(self):
        self._context = self.key = self.analysis = None
        self.path = self.offsets_key = None
        self.zoom = 1.
        self.summary = {}

    analysis_key = staticmethod(analysis_key)

    @property
    def state(self):
        return 'ready' if self.path is not None else 'idle'

    def prepare(self, sequence, settings, root, runner, progress=None):
        validate_cleanup(settings)
        key = analysis_key(sequence, settings)
        source = trimmed_sequence(sequence, settings)
        if self.key != key or (self.analysis is not None and
                self.analysis.source_signature != _signature(source, runner._cancelled.is_set)):
            self.close()
        if self.analysis is None:
            region = settings.stabilize_region or default_region(source.frames[0])
            if settings.stabilize_model == 'translation':
                context = analyze_motion(sequence, settings, root, runner, region=region, progress=progress)
            else:
                from .subject_tracking import analyze_subject
                context = analyze_subject(sequence, settings, root, runner, region, progress)
            self.analysis = context.__enter__()
            self._context, self.key = context, key
        wanted = offsets_key(settings)
        if self.offsets_key != wanted:
            # The previous generation is no longer safe to snapshot while its file changes.
            self.offsets_key = None
            from .metadata import inspect_file
            metadata = inspect_file(source.frames[0])
            path = self.analysis.directory / 'offsets.ptm'
            size = metadata['width'], metadata['height']
            if settings.stabilize_model == 'translation':
                self.summary = write_offsets(self.analysis.samples, path, size,
                                             smoothing=settings.stabilize_smoothing,
                                             zoom_limit=settings.stabilize_zoom_limit if settings.stabilize_fill else None,
                                             nodes=trimmed_nodes(settings, source.frame_count),
                                             cuts=tuple((a - settings.trim_start, b - settings.trim_start)
                                                        for a, b in settings.trim_cuts),
                                             cancelled=runner._cancelled.is_set)
            else:
                from .subject_tracking import write_transforms
                self.summary = write_transforms(self.analysis, path, size, settings, runner._cancelled.is_set)
            self.path, self.zoom, self.offsets_key = path, self.summary['zoom'], wanted
        return self

    def offset(self, index):
        """Translation or sampling matrix of a decode index (In = 0), for ``--stabilize-offset``."""
        if self.summary.get('model'):
            from .subject_tracking import read_transform
            return read_transform(self.path, index)
        return read_offset(self.path, index)

    def plan(self, destination):
        """Copy the offsets to ``destination`` so an export can outlive this session."""
        import shutil
        shutil.copyfile(self.path, destination)
        return StabilizePlan(Path(destination), self.zoom, self.key, self.offsets_key)

    def close(self):
        if self._context is not None:
            self._context.__exit__(None, None, None)
        self._context = self.key = self.analysis = self.path = self.offsets_key = None
        self.zoom = 1.; self.summary = {}


def stabilize_offset_arguments(session, path):
    """``--stabilize-offset dx,dy`` for one source frame of a prepared session."""
    index = session.index_of(path)
    if index is None:
        raise ValueError('Preview frame is outside its motion analysis.')
    return ['--stabilize-offset', ','.join(map(repr, session.offset(index)))]


def stabilize_arguments(session):
    """Export flags (the offsets file spans the trimmed decode domain, so start 0)."""
    return ['--stabilize-file', str(session.path), '--stabilize-start', '0']
