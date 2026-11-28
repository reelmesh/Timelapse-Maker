"""Disk-backed exposure analysis; no GTK imports or sequence-sized pixel/curve arrays."""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import stat
import struct
import tempfile

from .engine import trimmed_sequence, validate_deflicker
from .native import still_preview_command

HEADER = struct.Struct('<8sII')
SAMPLE = struct.Struct('<dd')
GAIN = struct.Struct('<d')
MAX_FRAMES = 10_000_000


def _header(handle, magic, stride):
    raw = handle.read(HEADER.size)
    if len(raw) != HEADER.size:
        raise ValueError('Incomplete exposure header')
    found, count, size = HEADER.unpack(raw)
    info = os.fstat(handle.fileno())
    if (not stat.S_ISREG(info.st_mode) or found != magic or size != stride
            or not 1 <= count <= MAX_FRAMES or info.st_size != HEADER.size + count * stride):
        raise ValueError('Invalid exposure file header, count or size')
    return count


def _sample(handle):
    raw = handle.read(SAMPLE.size)
    if len(raw) != SAMPLE.size:
        raise ValueError('Incomplete luminance sample')
    brightness, confidence = SAMPLE.unpack(raw)
    if not (math.isfinite(brightness) and -32 <= brightness <= 0
            and math.isfinite(confidence) and 0 <= confidence <= 1):
        raise ValueError('Invalid luminance sample')
    return brightness, confidence if confidence >= .25 else 0.0


def write_corrections(samples, destination, *, window=25, strength=.7, cancelled=lambda: False):
    """Weighted local linear fit in exposure stops, capped at ±1 EV; O(N) work, O(window) RAM."""
    if type(window) is not int or not 3 <= window <= 301 or window % 2 != 1:
        raise ValueError('Deflicker window must be an odd frame count from 3 to 301')
    if type(strength) not in (int, float) or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise ValueError('Deflicker strength must be between 0 and 1')
    destination = Path(destination)
    if Path(samples).resolve() == destination.resolve():
        raise ValueError('Exposure curve must not replace its analysis')
    temporary = None
    try:
        with open(samples, 'rb') as source, tempfile.NamedTemporaryFile('wb', dir=destination.parent,
                prefix='.exposure-', delete=False) as output:
            temporary = Path(output.name)
            count = _header(source, b'PTMLUMA1', SAMPLE.size)
            output.write(HEADER.pack(b'PTMEXPO1', count, GAIN.size))
            rows = deque(); read = 0; anchor = 0; sums = [0.] * 5
            skipped = limited = 0
            def add(index, brightness, weight, sign):
                x = index - anchor
                for j, value in enumerate((weight, weight*x, weight*x*x, weight*brightness, weight*x*brightness)):
                    sums[j] += sign * value
            for i in range(count):
                if cancelled():
                    raise ValueError('Deflicker analysis cancelled')
                first, end = max(0, i - window//2), min(count, i + window//2 + 1)
                while rows and rows[0][0] < first:
                    index, brightness, weight = rows.popleft(); add(index, brightness, weight, -1)
                while read < end:
                    brightness, weight = _sample(source)
                    rows.append((read, brightness, weight)); add(read, brightness, weight, 1); read += 1
                if i % 1024 == 0:
                    # Rebase coordinates to avoid cancellation on multi-million-frame clips.
                    anchor = i; sums = [0.] * 5
                    for row in rows: add(*row, 1)
                _, observed, weight = rows[i - first]
                sw, sx, sxx, sy, sxy = sums
                determinant = sw*sxx - sx*sx
                correction = 0.0
                if weight and determinant > 1e-8:
                    slope = (sw*sxy - sx*sy) / determinant
                    target = sy/sw + slope * (i - anchor - sx/sw)
                    correction = strength * (target - observed)
                    limited += abs(correction) > 1
                    correction = max(-1., min(1., correction))
                else:
                    skipped += 1
                output.write(GAIN.pack(correction))
            output.flush(); os.fsync(output.fileno())
        if cancelled(): raise ValueError('Deflicker analysis cancelled')
        os.replace(temporary, destination)
        return {'frames': count, 'unreliable_frames': skipped, 'limited_frames': limited}
    finally:
        if temporary is not None: temporary.unlink(missing_ok=True)


def analysis_command(sequence, settings, destination, region=None):
    source = trimmed_sequence(sequence, settings)
    if source.frame_count > MAX_FRAMES:
        raise ValueError('Deflicker supports at most ten million source frames')
    if region is not None and (len(region) != 4 or any(type(v) is not int for v in region)
                              or min(region[:2]) < 0 or min(region[2:]) < 2):
        raise ValueError('Reference area must be integer x, y, width and height')
    command = still_preview_command(source.frames[0], Path(destination))
    command[command.index('--still-preview')] = '--analyze-luminance'
    x, y, w, h = (0, 0, 0, 0) if region is None else region
    values = {'--input': str(source.pattern), '--start': source.start_number, '--frames': str(source.frame_count),
              '--crop-x': str(x), '--crop-y': str(y), '--crop-width': str(w), '--crop-height': str(h)}
    for key, value in values.items(): command[command.index(key)+1] = value
    return command


def with_exposure(command, curve, *, start=0):
    """Attach a private source-domain curve to a native still, cache or export command."""
    if '--ptm-native=1' not in command:
        raise ValueError('Deflicker correction requires the native renderer')
    if '--exposure-file' in command or '--exposure-start' in command or '--analyze-luminance' in command:
        raise ValueError('Exposure correction is already attached or this is an analysis command')
    with open(curve, 'rb') as handle:
        count = _header(handle, b'PTMEXPO1', GAIN.size)
    frames = int(command[command.index('--frames')+1])
    if type(start) is not int or start < 0 or start + frames > count:
        raise ValueError('Exposure range does not cover the source frames')
    return [*command, '--exposure-file', str(curve), '--exposure-start', str(start)]


def _signature(sequence, cancelled):
    digest = hashlib.sha256()
    for path in sequence.frames:
        if cancelled(): raise ValueError('Deflicker analysis cancelled')
        info = path.stat()
        digest.update(str(path).encode('utf-8', 'surrogateescape'))
        digest.update(repr((info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino)).encode())
    return digest.hexdigest()


@dataclass(frozen=True)
class Analysis:
    samples: Path
    source_signature: str
    frame_count: int
    first_number: int
    region: tuple | None


@contextmanager
def analyze_sequence(sequence, settings, root, runner, *, region=None, progress=None):
    """Own disposable artifacts; caller runs off GTK and owns cancellation throughout the pass."""
    from .playback import DECODE_LOCK
    source = trimmed_sequence(sequence, settings)
    root = Path(root); root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='deflicker-', dir=root) as directory:
        samples = Path(directory) / 'luminance.ptm'
        before = _signature(source, runner._cancelled.is_set)
        logs = []
        with DECODE_LOCK:
            code = runner.run(analysis_command(sequence, settings, samples, region), source.frame_count,
                              on_progress=progress, on_log=logs.append)
        if code or runner._cancelled.is_set():
            raise ValueError('\n'.join(logs)[-500:] or 'Deflicker analysis cancelled')
        if before != _signature(source, runner._cancelled.is_set):
            raise ValueError('Source files changed during analysis; rescan the folder')
        with samples.open('rb') as handle:
            if _header(handle, b'PTMLUMA1', SAMPLE.size) != source.frame_count:
                raise ValueError('Analysis frame count does not match the trim')
        yield Analysis(samples, before, source.frame_count, source.first_number, region)


class ExposureSession:
    """One worker-owned analysis and curve; close only after its preview readers stop."""
    def __init__(self):
        self._context = self.key = self.analysis = None
        self.curve = None
        self.graph = ()
        self.summary = {}
        self.curve_key = None

    @staticmethod
    def analysis_key(sequence, settings):
        return (sequence, settings.trim_start, settings.trim_end, settings.deflicker_region)

    def prepare(self, sequence, settings, root, runner, progress=None):
        validate_deflicker(settings)
        key = self.analysis_key(sequence, settings)
        source = trimmed_sequence(sequence, settings)
        if self.key != key or (self.analysis is not None and
                self.analysis.source_signature != _signature(source, runner._cancelled.is_set)):
            self.close()
        if self.analysis is None:
            context = analyze_sequence(sequence, settings, root, runner,
                                       region=settings.deflicker_region, progress=progress)
            self.analysis = context.__enter__()
            self._context, self.key = context, key
        curve_key = (settings.deflicker_strength, settings.deflicker_window)
        if self.curve_key != curve_key:
            self.curve = self.analysis.samples.parent / 'curve.ptm'
            self.summary = write_corrections(self.analysis.samples, self.curve,
                                            strength=settings.deflicker_strength, window=settings.deflicker_window,
                                            cancelled=runner._cancelled.is_set)
            self.graph = read_graph(self.analysis.samples, self.curve)
            self.curve_key = curve_key
        return self

    @property
    def first_number(self):
        return self.analysis.first_number

    def index_of(self, path):
        sequence = self.key[0]
        if path.parent != sequence.directory or path.suffix != sequence.suffix or not path.stem.startswith(sequence.prefix):
            return None
        try: index = int(path.stem[len(sequence.prefix):]) - self.first_number
        except ValueError: return None
        return index if 0 <= index < self.analysis.frame_count and sequence.frames[index + self.key[1]] == path else None

    def verify(self, runner):
        source = self.key[0]
        first = self.key[1]
        # Compare only the exact analysis domain, without looking at unrelated source files.
        from dataclasses import replace
        source = replace(source, frames=source.frames[first:first + self.analysis.frame_count])
        if _signature(source, runner._cancelled.is_set) != self.analysis.source_signature:
            raise ValueError('Source files changed after analysis; rescan the folder')

    def close(self):
        if self._context is not None:
            self._context.__exit__(None, None, None)
        self._context = self.key = self.analysis = self.curve = self.curve_key = None
        self.graph = (); self.summary = {}


def read_graph(samples, curve, limit=1024):
    """Bounded graph points in source coordinates, including both endpoints."""
    if type(limit) is not int or not 2 <= limit <= 1024: raise ValueError('Graph limit must be 2–1024')
    with open(samples, 'rb') as source, open(curve, 'rb') as corrections:
        count = _header(source, b'PTMLUMA1', SAMPLE.size)
        if _header(corrections, b'PTMEXPO1', GAIN.size) != count: raise ValueError('Curve count mismatch')
        points = []
        for j in range(min(count, limit)):
            i = round(j * (count - 1) / max(1, min(count, limit) - 1))
            source.seek(HEADER.size + i * SAMPLE.size); value, confidence = _sample(source)
            corrections.seek(HEADER.size + i * GAIN.size)
            correction = GAIN.unpack(corrections.read(GAIN.size))[0]
            if not math.isfinite(correction) or abs(correction) > 1: raise ValueError('Invalid exposure value')
            points.append((i, value, value + correction, confidence))
        return tuple(points)
