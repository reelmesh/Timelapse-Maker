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

from .engine import trimmed_sequence, validate_cleanup, validate_deflicker
from .native import color_drift_active, deflicker_active, ramp_active, still_preview_command

HEADER = struct.Struct('<8sII')
SAMPLE = struct.Struct('<dd')
GAIN = struct.Struct('<d')
GAIN3 = struct.Struct('<ddd')
CHANNELS = struct.Struct('<dddd')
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


def _kept_rows(count, cuts):
    """Sample rows that reach the output, in order; cuts are sample-relative [start, end)."""
    position = 0
    for start, end in (*cuts, (count, count)):
        yield from range(position, start)
        position = end


def _fit(rows, count, window, strength, cancelled, stats):
    """Weighted local linear fit in stops over ``count`` kept rows; O(N) work, O(window) RAM.

    ``rows`` yields (value, weight) per kept row in order; yields one correction (capped at
    ±1 EV) per row. ``stats`` counts unreliable and limited rows.
    """
    rows_in = iter(rows)
    window_rows = deque(); read = 0; anchor = 0; sums = [0.] * 5
    def add(index, value, weight, sign):
        x = index - anchor
        for j, term in enumerate((weight, weight*x, weight*x*x, weight*value, weight*x*value)):
            sums[j] += sign * term
    for i in range(count):
        if cancelled():
            raise ValueError('Deflicker analysis cancelled')
        first, end = max(0, i - window//2), min(count, i + window//2 + 1)
        while window_rows and window_rows[0][0] < first:
            index, value, weight = window_rows.popleft(); add(index, value, weight, -1)
        while read < end:
            value, weight = next(rows_in)
            window_rows.append((read, value, weight)); add(read, value, weight, 1); read += 1
        if i % 1024 == 0:
            # Rebase coordinates to avoid cancellation on multi-million-frame clips.
            anchor = i; sums = [0.] * 5
            for row in window_rows: add(*row, 1)
        _, observed, weight = window_rows[i - first]
        sw, sx, sxx, sy, sxy = sums
        determinant = sw*sxx - sx*sx
        correction = 0.0
        if weight and determinant > 1e-8:
            slope = (sw*sxy - sx*sy) / determinant
            target = sy/sw + slope * (i - anchor - sx/sw)
            correction = strength * (target - observed)
            stats['limited'] += abs(correction) > 1
            correction = max(-1., min(1., correction))
        else:
            stats['skipped'] += 1
        yield correction


def _rows(path, magic, record, check, kept):
    """Validated records of a disk analysis, kept rows only, read by seeking (no full load)."""
    with open(path, 'rb') as handle:
        _header(handle, magic, record.size)
        for row in kept:
            handle.seek(HEADER.size + row * record.size)
            yield check(handle)


def _channels(handle):
    raw = handle.read(CHANNELS.size)
    if len(raw) != CHANNELS.size:
        raise ValueError('Incomplete colour sample')
    *values, confidence = CHANNELS.unpack(raw)
    if not (all(math.isfinite(v) and -32 <= v <= 0 for v in values)
            and math.isfinite(confidence) and 0 <= confidence <= 1):
        raise ValueError('Invalid colour sample')
    return (*values, confidence if confidence >= .25 else 0.0)


def _check_fit_options(window, strength, name):
    if type(window) is not int or not 3 <= window <= 301 or window % 2 != 1:
        raise ValueError(f'{name} window must be an odd frame count from 3 to 301')
    if type(strength) not in (int, float) or not math.isfinite(strength) or not 0 <= strength <= 1:
        raise ValueError(f'{name} strength must be between 0 and 1')


def ev_anchors(nodes, trim_start, count):
    """``stabilize.axis_nodes`` anchors of exposure nodes ``(source frame, delta EV)`` in the trimmed decode
    domain (row = frame − trim_start, rows 0..count − 1 including cut rows); nodes outside are dropped.

    ``stabilize.node_delta(anchors, 0, row, count)`` is then the delta at a row: linear between nodes, with
    implicit zero anchors at In and Out unless a node sits there."""
    from .stabilize import axis_nodes
    return axis_nodes(tuple((f - trim_start, 0, d) for f, d in nodes if 0 <= f - trim_start < count), 0, count)


def write_curve(destination, rows_total, *, samples=None, channels=None, ramp=None, deflicker=None,
                color=None, cuts=(), cancelled=lambda: False, ramp_nodes=(), color_nodes=(), passes=1,
                balance=0., tint=0., tint_nodes=(), reference=None, areas=None):
    """Compose ramp + deflicker + colour drift into one decode-domain curve, atomically.

    ``ramp`` is a per-row stops sequence (cut rows 0) or None; ``deflicker`` and ``color`` are
    (window, strength) or None and need ``samples`` (PTMLUMA1) / ``channels`` (PTMRGB01).
    Deflicker fits measured brightness after the ramp. Writes PTMEXPO3 when colour drift is
    on, else PTMEXPO1; every value is capped at ±4 stops. Cut rows get a neutral correction.
    ``ramp_nodes`` is an ``ev_anchors`` list (passed only while the ramp applies); its delta is added to each
    kept row's total after the Deflicker fit. ``color_nodes`` (an ``ev_anchors`` list of red/blue balance deltas,
    used only with ``color``) shift each kept row's balance after the Colour drift fit: half to red, minus half to blue.
    ``balance`` is a constant offset on that axis. ``tint`` and ``tint_nodes`` move red and blue together relative
    to green. ``reference`` (a row relative to In) replaces the rolling fit with a per-area colour match.
    """
    if type(passes) is not int or not 1 <= passes <= 4:
        raise ValueError('Use one to four Deflicker passes')
    if deflicker is not None:
        _check_fit_options(*deflicker, 'Deflicker')
        if samples is None: raise ValueError('Deflicker needs a brightness analysis')
    if color is not None:
        _check_fit_options(*color, 'Colour drift')
        if channels is None: raise ValueError('Colour drift needs a colour analysis')
        if (type(balance) not in (int, float) or not -2 <= balance <= 2 or
                type(tint) not in (int, float) or not -1 <= tint <= 1 or
                reference is not None and type(reference) is not int):
            raise ValueError('Invalid colour balance, tint or reference frame')
    if type(rows_total) is not int or not 1 <= rows_total <= MAX_FRAMES:
        raise ValueError('Exposure curve frame count is out of range')
    if ramp is not None and len(ramp) != rows_total:
        raise ValueError('Exposure ramp does not match the analysis')
    destination = Path(destination)
    for analysis, magic, record in ((samples, b'PTMLUMA1', SAMPLE), (channels, b'PTMRGB01', CHANNELS)):
        if analysis is None: continue
        if Path(analysis).resolve() == destination.resolve():
            raise ValueError('Exposure curve must not replace its analysis')
        with open(analysis, 'rb') as handle:
            if _header(handle, magic, record.size) != rows_total:
                raise ValueError('Analysis frame count does not match the curve')
    if any(not 0 <= a < b <= rows_total for a, b in cuts) or any(b > c for (_, b), (c, _) in zip(cuts, cuts[1:])):
        raise ValueError('Deflicker cuts must be ordered ranges inside the analysis')
    count = rows_total - sum(b - a for a, b in cuts)
    stats = {'skipped': 0, 'limited': 0}
    colour_stats = {'skipped': 0, 'limited': 0}
    ramp_at = (lambda row: 0.) if ramp is None else ramp.__getitem__
    from .stabilize import node_delta
    node_at = (lambda row: 0.) if not ramp_nodes else (lambda row: node_delta(ramp_nodes, 0, row, rows_total))
    balance_at = (lambda row: 0.) if not color_nodes or color is None else (
        lambda row: node_delta(color_nodes, 0, row, rows_total) / 2)
    zero = iter(lambda: 0., None)
    def measured():
        return ((value + ramp_at(row), weight) for row, (value, weight) in
                zip(_kept_rows(rows_total, cuts), _rows(samples, b'PTMLUMA1', SAMPLE, _sample, _kept_rows(rows_total, cuts))))
    def ratio(a, b):
        return ((sample[a] - sample[b], sample[3]) for sample in
                _rows(channels, b'PTMRGB01', CHANNELS, _channels, _kept_rows(rows_total, cuts)))
    if color is None:
        gains = zip(zero, zero)
    elif reference is not None:
        from .reference_exposure import match_frames
        gains = match_frames(channels, rows_total, cuts, reference, color[1], colour_stats, cancelled, areas)
    else:
        gains = zip(_fit(ratio(0, 1), count, color[0], color[1], cancelled, colour_stats),
                    _fit(ratio(2, 1), count, color[0], color[1], cancelled, colour_stats))
    if passes > 1 and deflicker is not None:
        from .reference_exposure import residual_fit

        def developed():
            # Estimate the change in brightness from the colour correction using the same
            # linear RGB means. Manual creative nodes still overlay the automatic fits.
            rgb = None if color is None else _rows(channels, b'PTMRGB01', CHANNELS, _channels,
                                                    _kept_rows(rows_total, cuts))
            for (value, weight), (r, b) in zip(measured(), gains):
                if rgb is not None:
                    cr, cg, cb, _ = next(rgb)
                    y_r, y_g, y_b = .2126 * 2.**cr, .7152 * 2.**cg, .0722 * 2.**cb
                    value += math.log2((y_r * 2.**r + y_g + y_b * 2.**b) / (y_r + y_g + y_b))
                yield value, weight, r, b

        corrections = residual_fit(developed(), count, *deflicker, passes, destination.parent, cancelled, stats)
    else:
        brightness = zero if deflicker is None else _fit(measured(), count, *deflicker, cancelled, stats)
        corrections = ((level, r, b) for level, (r, b) in zip(brightness, gains))
    magic, record = (b'PTMEXPO1', GAIN) if color is None else (b'PTMEXPO3', GAIN3)
    neutral = record.pack(*(0.,) * (record.size // 8))
    limited = 0
    def capped(value):
        nonlocal limited
        limited += abs(value) > 4
        return max(-4., min(4., value))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('wb', dir=destination.parent, prefix='.exposure-', delete=False) as output:
            temporary = Path(output.name)
            output.write(HEADER.pack(magic, rows_total, record.size))
            written = 0
            for row, (d, r, b) in zip(_kept_rows(rows_total, cuts), corrections):
                total = ramp_at(row) + node_at(row) + d
                values = (total,)
                if color is not None:
                    shift = balance_at(row) + balance / 2
                    cast = tint + (node_delta(tint_nodes, 0, row, rows_total) if tint_nodes else 0.)
                    values = (total + r + shift + cast, total, total + b - shift + cast)
                output.write(neutral * (row - written) + record.pack(*map(capped, values)))
                written = row + 1
            output.write(neutral * (rows_total - written))
            output.flush(); os.fsync(output.fileno())
        if cancelled(): raise ValueError('Deflicker analysis cancelled')
        os.replace(temporary, destination)
        if 'colour_reference_available' in colour_stats:
            stats['colour_reference_available'] = colour_stats['colour_reference_available']
        return {'frames': count, 'cut_frames': rows_total - count, 'unreliable_frames': stats.pop('skipped'),
                'limited_frames': stats.pop('limited'), 'colour_unreliable_frames': colour_stats['skipped'] // 2,
                'curve_limited_frames': limited, **stats}
    finally:
        if temporary is not None: temporary.unlink(missing_ok=True)


def write_corrections(samples, destination, *, window=25, strength=.7, cancelled=lambda: False, cuts=()):
    """Deflicker-only PTMEXPO1 curve (see write_curve), capped at ±1 EV.

    The fit runs over kept rows only, as output-adjacent frames; cut rows are not measured
    into any window and get a neutral correction so the curve stays in the decode domain.
    """
    _check_fit_options(window, strength, 'Deflicker')
    with open(samples, 'rb') as handle:
        rows_total = _header(handle, b'PTMLUMA1', SAMPLE.size)
    summary = write_curve(destination, rows_total, samples=samples, deflicker=(window, strength),
                          cuts=cuts, cancelled=cancelled)
    return {key: summary[key] for key in ('frames', 'cut_frames', 'unreliable_frames', 'limited_frames')}


def analysis_command(sequence, settings, destination, region=None, channels=None):
    """Native luminance pass; ``channels`` also writes PTMRGB01 per-channel means in the same pass."""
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
    if channels is not None:
        command += ['--channels-output', str(channels)]
    return command


def curve_magic(curve):
    """Validated (magic, frame count) of a PTMEXPO1 or PTMEXPO3 curve."""
    with open(curve, 'rb') as handle:
        magic = handle.read(8); handle.seek(0)
        record = GAIN3 if magic == b'PTMEXPO3' else GAIN
        return magic, _header(handle, b'PTMEXPO3' if record is GAIN3 else b'PTMEXPO1', record.size)


def with_exposure(command, curve, *, start=0):
    """Attach a private source-domain curve to a native still, cache or export command."""
    if '--ptm-native=1' not in command:
        raise ValueError('Exposure correction (Deflicker, Exposure ramp, Colour drift) requires the native renderer')
    if '--exposure-file' in command or '--exposure-start' in command or '--analyze-luminance' in command:
        raise ValueError('Exposure correction is already attached or this is an analysis command')
    _, count = curve_magic(curve)
    frames = int(command[command.index('--frames')+1])
    if type(start) is not int or start < 0 or start + frames > count:
        raise ValueError('Exposure range does not cover the source frames')
    return [*command, '--exposure-file', str(curve), '--exposure-start', str(start)]


def _source_record(path, info):
    """Same revision evidence for measurement, finished frames and plain proxies."""
    return (str(path).encode('utf-8', 'surrogateescape') +
            repr((info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino)).encode())


def _signature(sequence, cancelled):
    digest = hashlib.sha256()
    for path in sequence.frames:
        if cancelled(): raise ValueError('Deflicker analysis cancelled')
        digest.update(_source_record(path, path.stat()))
    return digest.hexdigest()


@dataclass(frozen=True)
class Analysis:
    samples: Path | None  # None when no pixel pass was needed (Exposure ramp alone)
    source_signature: str
    frame_count: int
    first_number: int
    region: tuple | None
    channels: Path | None = None
    directory: Path | None = None
    references: Path | None = None


def run_analysis(sequence, settings, runner, command, outputs, progress=None, *, expected_signature=None):
    """Run one native analysis pass under the decode lock and guard the sources; returns the signature.

    ``outputs`` is ((path, magic, stride), ...) whose frame counts must match the trim.
    """
    from . import analysis_cache
    from .playback import DECODE_LOCK
    source = trimmed_sequence(sequence, settings)
    before = _signature(source, runner._cancelled.is_set)
    if expected_signature is not None and before != expected_signature:
        raise ValueError('The photos changed after reading the reference. Rescan the sequence.')
    cache = analysis_cache.analysis_path(getattr(runner, 'analysis_cache', None), before, command, outputs)

    def restored():
        return not getattr(runner, 'refresh_analysis', False) and analysis_cache.restore(
            cache, outputs, source.frame_count, HEADER)

    def verify():
        if before != _signature(source, runner._cancelled.is_set):
            raise ValueError('Source files changed during analysis; rescan the folder')
        for path, magic, stride in outputs:
            with Path(path).open('rb') as handle:
                if _header(handle, magic, stride) != source.frame_count:
                    raise ValueError('Analysis frame count does not match the trim')

    if restored():
        verify()
        return before
    # Another viewer may be measuring this same trim. Publish before releasing its decoder.
    with DECODE_LOCK.cancellable(runner, 'Analysis cancelled'):
        reused = restored()
        if not reused:
            logs = []
            code = runner.run(command, source.frame_count, on_progress=progress, on_log=logs.append)
            if code or runner._cancelled.is_set():
                raise ValueError('\n'.join(logs)[-500:] or 'Analysis cancelled')
        verify()
        if not reused:
            analysis_cache.store(cache, outputs)
    return before


@contextmanager
def analyze_sequence(sequence, settings, root, runner, *, region=None, progress=None, channels=False):
    """Own disposable artifacts; caller runs off GTK and owns cancellation throughout the pass."""
    source = trimmed_sequence(sequence, settings)
    root = Path(root); root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='deflicker-', dir=root) as directory:
        directory = Path(directory)
        samples = directory / 'luminance.ptm'
        colours = directory / 'channels.ptm' if channels else None
        outputs = ((samples, b'PTMLUMA1', SAMPLE.size),) + (((colours, b'PTMRGB01', CHANNELS.size),) if channels else ())
        before = run_analysis(sequence, settings, runner,
                              analysis_command(sequence, settings, samples, region, colours), outputs, progress)
        yield Analysis(samples, before, source.frame_count, source.first_number, region, colours, directory)


@contextmanager
def _metadata_only(sequence, settings, root, runner):
    """A curve directory without a pixel pass, for Exposure ramp alone."""
    source = trimmed_sequence(sequence, settings)
    root = Path(root); root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='exposure-', dir=root) as directory:
        yield Analysis(None, _signature(source, runner._cancelled.is_set), source.frame_count,
                       source.first_number, None, None, Path(directory))


def curve_key(settings):
    """Everything a correction curve depends on beyond its analysis."""
    return (settings.deflicker_strength, settings.deflicker_window, tuple(getattr(settings, 'trim_cuts', ())),
            deflicker_active(settings), ramp_active(settings), settings.ramp_window,
            color_drift_active(settings), settings.color_drift_strength, settings.color_drift_window,
            settings.ramp_nodes, settings.color_drift_nodes, settings.deflicker_weight,
            tuple(item[4] for item in settings.deflicker_regions), settings.deflicker_reject_motion,
            settings.deflicker_passes, settings.color_drift_balance, settings.color_drift_tint,
            settings.color_drift_tint_nodes, settings.color_drift_reference)


class ExposureSession:
    """One worker-owned analysis and curve; close only after its preview readers stop.

    The curve composes Exposure ramp, Deflicker and Colour drift for the enabled tools.
    """
    def __init__(self):
        self._context = self.key = self.analysis = None
        self.curve = None
        self.graph = self.color_graph = self.marks = ()
        self.summary = {}
        self.curve_key = None

    @staticmethod
    def analysis_key(sequence, settings):
        return (sequence, settings.trim_start, settings.trim_end, settings.deflicker_region,
                tuple(item[:4] for item in settings.deflicker_regions))

    def prepare(self, sequence, settings, root, runner, progress=None, *, pixels=None):
        """Analyze (when needed) and write the composed curve.

        ``pixels`` forces (True) or skips (False) the brightness pass; by default it runs unless
        Exposure ramp is the only correction (Deflicker's graph still wants it while bypassed).
        """
        from . import reference_exposure
        validate_deflicker(settings)
        validate_cleanup(settings)
        channels = color_drift_active(settings)
        if pixels is None:
            pixels = deflicker_active(settings) or channels or not ramp_active(settings)
        pixels = pixels or channels
        references = pixels and reference_exposure.detailed(settings)
        key = self.analysis_key(sequence, settings)
        source = trimmed_sequence(sequence, settings)
        if self.key != key or (self.analysis is not None and (
                (pixels and self.analysis.samples is None) or (channels and self.analysis.channels is None)
                or (references and self.analysis.references is None)
                or self.analysis.source_signature != _signature(source, runner._cancelled.is_set))):
            self.close()
        if self.analysis is None:
            if references:
                context = reference_exposure.measure(sequence, settings, root, runner, progress)
            elif pixels:
                context = analyze_sequence(sequence, settings, root, runner, region=settings.deflicker_region,
                                           progress=progress, channels=channels)
            else:
                context = _metadata_only(sequence, settings, root, runner)
            self.analysis = context.__enter__()
            self._context, self.key = context, key
        wanted = curve_key(settings)
        if self.curve_key != wanted:
            # A finished-frame worker can still be snapshotting the old curve.
            # Mark it unavailable before replacing the file, including on failure.
            self.curve_key = None
            self.curve = self.analysis.directory / 'curve.ptm'
            # The analysis spans the contiguous In..Out decode domain; cuts only change the fit.
            cuts = tuple((a - settings.trim_start, b - settings.trim_start) for a, b in wanted[2])
            self.marks = ()
            if self.analysis.references is not None:
                reference_exposure.combine(self.analysis, settings, cuts, runner._cancelled.is_set)
            ramp, report = None, {}
            if ramp_active(settings):
                from .ramp import ramp_corrections
                ramp, report = ramp_corrections(sequence, settings, runner._cancelled.is_set, cuts)
            self.summary = {**write_curve(
                self.curve, self.analysis.frame_count, samples=self.analysis.samples, channels=self.analysis.channels,
                ramp=ramp, cuts=cuts, cancelled=runner._cancelled.is_set, passes=settings.deflicker_passes,
                deflicker=(settings.deflicker_window, settings.deflicker_strength) if deflicker_active(settings) else None,
                color=(settings.color_drift_window, settings.color_drift_strength) if channels else None,
                balance=settings.color_drift_balance, tint=settings.color_drift_tint,
                tint_nodes=ev_anchors(settings.color_drift_tint_nodes, settings.trim_start, self.analysis.frame_count),
                reference=(None if settings.color_drift_reference is None
                           else settings.color_drift_reference - settings.trim_start),
                areas=(self.analysis, settings) if self.analysis.references is not None else None,
                ramp_nodes=ev_anchors(settings.ramp_nodes, settings.trim_start, self.analysis.frame_count)
                if ramp is not None else (),   # no metadata: no ramp, and no hidden node offsets
                color_nodes=ev_anchors(settings.color_drift_nodes, settings.trim_start, self.analysis.frame_count)
                if channels else ()), **report}
            if self.analysis.references is not None:
                self.marks, diagnostics = reference_exposure.review_marks(
                    self.analysis, self.curve, cuts, runner._cancelled.is_set)
                self.summary.update(diagnostics)
            self.graph = read_graph(self.analysis.samples, self.curve) if self.analysis.samples else ()
            self.color_graph = read_color_graph(
                self.analysis.channels, self.curve,
                ev_anchors(settings.color_drift_nodes, settings.trim_start, self.analysis.frame_count)) if channels else ()
            self.curve_key = wanted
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
        self.graph = self.color_graph = self.marks = (); self.summary = {}


def read_graph(samples, curve, limit=1024):
    """Bounded graph points in source coordinates, including both endpoints.

    (decode index, measured stops, corrected stops, confidence); the correction is the
    brightness (green) channel of a PTMEXPO3 curve.
    """
    if type(limit) is not int or not 2 <= limit <= 1024: raise ValueError('Graph limit must be 2–1024')
    magic, curve_count = curve_magic(curve)
    record = GAIN3 if magic == b'PTMEXPO3' else GAIN
    with open(samples, 'rb') as source, open(curve, 'rb') as corrections:
        count = _header(source, b'PTMLUMA1', SAMPLE.size)
        if curve_count != count: raise ValueError('Curve count mismatch')
        points = []
        for j in range(min(count, limit)):
            i = round(j * (count - 1) / max(1, min(count, limit) - 1))
            source.seek(HEADER.size + i * SAMPLE.size); value, confidence = _sample(source)
            corrections.seek(HEADER.size + i * record.size)
            correction = record.unpack(corrections.read(record.size))[1 if record is GAIN3 else 0]
            if not math.isfinite(correction) or abs(correction) > 4: raise ValueError('Invalid exposure value')
            points.append((i, value, value + correction, confidence))
        return tuple(points)


def read_color_graph(channels, curve, nodes=(), limit=1024):
    """Bounded Colour drift graph points in source coordinates, including both endpoints.

    (decode index, measured balance, corrected balance without ``nodes``, confidence, before, after); balance is red
    minus blue in stops (log2 R − log2 B). ``before`` and ``after`` are the frame's (R, G, B) in stops as measured and
    as exported (the curve applied, nodes included), for drawing each frame's colour cast. ``nodes`` (the ``ev_anchors`` that wrote ``curve``) are taken back out, so the Colour
    drift graph can add them live while a node is dragged. Cut rows read as uncorrected.
    """
    if type(limit) is not int or not 2 <= limit <= 1024: raise ValueError('Graph limit must be 2–1024')
    magic, curve_count = curve_magic(curve)
    if magic != b'PTMEXPO3': raise ValueError('Colour drift graph needs a colour curve')
    from .stabilize import node_delta
    with open(channels, 'rb') as source, open(curve, 'rb') as corrections:
        count = _header(source, b'PTMRGB01', CHANNELS.size)
        if curve_count != count: raise ValueError('Curve count mismatch')
        points = []
        for j in range(min(count, limit)):
            i = round(j * (count - 1) / max(1, min(count, limit) - 1))
            source.seek(HEADER.size + i * CHANNELS.size); red, green, blue, confidence = _channels(source)
            corrections.seek(HEADER.size + i * GAIN3.size)
            r, g, b = GAIN3.unpack(corrections.read(GAIN3.size))
            if not all(math.isfinite(v) and abs(v) <= 4 for v in (r, g, b)): raise ValueError('Invalid exposure value')
            measured = red - blue
            corrected = measured + (r - b)
            if corrected != measured and nodes: corrected -= node_delta(nodes, 0, i, count)   # cut rows stay neutral
            points.append((i, measured, corrected, confidence, (red, green, blue), (red + r, green + g, blue + b)))
        return tuple(points)
