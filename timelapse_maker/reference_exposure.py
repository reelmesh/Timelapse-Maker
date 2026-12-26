"""Single-decode reference diagnostics and bounded, residual-based exposure fitting."""
from collections import deque
from contextlib import contextmanager, ExitStack
from itertools import islice
import math
from pathlib import Path
import shutil
from statistics import median
import struct
import tempfile

from ._storage import OUTPUT_RESERVE_BYTES
from .deflicker import (Analysis, CHANNELS, GAIN, GAIN3, HEADER, SAMPLE, _channels, _fit, _header, _kept_rows,
                         analysis_command, curve_magic, run_analysis)
from .engine import trimmed_sequence


# Per native reference: log luma, confidence, log R,G,B, clipped fraction, peak linear channel,
# then a 4×4 grid of relative luminance (0 = invalid, 128 = mean, 32 codes per stop).
REFERENCE = struct.Struct('<7d16B')
_ISSUE = struct.Struct('<Bd')
_STATE = struct.Struct('<5d')  # developed luma, confidence, current gain, red gain, blue gain
_SPAN = struct.Struct('<I')
MOTION, UNRELIABLE, CLIPPED, HIGHLIGHTS = 1, 2, 4, 8
MAX_MARKS = 1024


def _check(cancelled):
    if cancelled():
        raise ValueError('Deflicker analysis cancelled')


def detailed(settings):
    return bool(settings.deflicker_regions or settings.deflicker_reject_motion or settings.deflicker_passes > 1)


@contextmanager
def measure(sequence, settings, root, runner, progress):
    """Keep weights, rejection and corrections out of the expensive measurement key."""
    source = trimmed_sequence(sequence, settings)
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stride = REFERENCE.size * (1 + len(settings.deflicker_regions))
    # One measurement file, its fits, two curves (atomic replacement) and issue records.
    required = source.frame_count * (stride + SAMPLE.size + CHANNELS.size + 2 * GAIN3.size
                                     + 2 * _STATE.size + _SPAN.size + _ISSUE.size) + 65536
    if shutil.disk_usage(root).free < required + OUTPUT_RESERVE_BYTES:
        raise ValueError('Not enough storage for Deflicker references. Free space or use a shorter range.')
    with tempfile.TemporaryDirectory(prefix='references-', dir=root) as work:
        work = Path(work)
        destination = work / 'references.ptm'
        command = analysis_command(sequence, settings, destination, settings.deflicker_region)
        boxes = ['primary', *(','.join(map(str, item[:4])) for item in settings.deflicker_regions)]
        command.extend(('--exposure-references', ';'.join(boxes)))
        signature = run_analysis(sequence, settings, runner, command, ((destination, b'PTMREFS1', stride),), progress)
        yield Analysis(work / 'luminance.ptm', signature, source.frame_count, source.first_number,
                       settings.deflicker_region, work / 'channels.ptm', work, destination)


def _record(file):
    data = file.read(REFERENCE.size)
    if len(data) != REFERENCE.size:
        raise ValueError('Incomplete Deflicker reference')
    record = REFERENCE.unpack(data)
    if (not all(-32 <= record[i] <= 0 for i in (0, 2, 3, 4)) or
            not all(0 <= record[i] <= 1 for i in (1, 5, 6))):
        raise ValueError('Invalid Deflicker reference')
    return record


def _baseline(file, row_count, cuts, weights, cancelled):
    """Align references of different brightness so dropping a shaded region does not add flicker."""
    rows = [[] for _ in weights]
    for row in islice(_kept_rows(row_count, cuts), 7):
        _check(cancelled)
        file.seek(HEADER.size + row * REFERENCE.size * len(weights))
        for area in rows:
            sample = _record(file)
            if sample[1] >= .25:
                area.append(sample)
    centres, patterns = [], []
    for area in rows:
        centres.append(tuple(median(item[i] for item in area) for i in (0, 2, 3, 4)) if area else None)
        pattern = []
        for i in range(7, 23):
            valid = [item[i] for item in area if item[i]]
            pattern.append(median(valid) if valid else 0)
        patterns.append(pattern)
    total = sum(w for w, centre in zip(weights, centres) if centre)
    average = tuple(sum(w * centre[i] for w, centre in zip(weights, centres) if centre) / total
                    for i in range(4)) if total else (0.,) * 4
    offsets = [tuple(a - b for a, b in zip(average, centre)) if centre else (0.,) * 4 for centre in centres]
    file.seek(HEADER.size)
    return patterns, offsets


def _moved(pattern, sample):
    # Uniform lighting changes cancel in the normalized grid. Require several reliable cells.
    differences = [abs(a - b) for a, b in zip(pattern, sample[7:]) if a and b]
    return len(differences) >= 4 and sum(d > 8 for d in differences) >= max(2, len(differences) // 4)


def usable_colour(rgb, confidence):
    """A missing/dark channel gives a meaningless logarithmic colour ratio."""
    return confidence >= .25 and min(rgb) >= -16


def match_frames(channels, count, cuts, reference, strength, stats, cancelled, areas=None):
    """Per-frame (R/G, B/G) gains in stops, using only areas reliable in *both* frames.

    The aggregate of two different sets of surviving areas can have very different colour
    with no real change in illumination. Compare each pair before weighting instead.
    """
    path = channels if areas is None else areas[0].references
    with open(path, 'rb') as file:
        if areas is None:
            stride = CHANNELS.size
            _header(file, b'PTMRGB01', stride)
            weights = (1.,)

            def read(_area):
                return _channels(file)
        else:
            _, settings = areas
            weights = (settings.deflicker_weight, *(item[4] for item in settings.deflicker_regions))
            stride = REFERENCE.size * len(weights)
            _header(file, b'PTMREFS1', stride)
            patterns, _ = _baseline(file, count, cuts, weights, cancelled)

            def read(area):
                sample = _record(file)
                return *sample[2:5], (0. if settings.deflicker_reject_motion and _moved(patterns[area], sample)
                                      else sample[1])

        def ratios(row):
            file.seek(HEADER.size + row * stride)
            result = []
            for area in range(len(weights)):
                red, green, blue, confidence = read(area)
                result.append((red - green, blue - green, confidence)
                              if usable_colour((red, green, blue), confidence) else None)
            return result

        valid = 0 <= reference < count and not any(a <= reference < b for a, b in cuts)
        target = ratios(reference) if valid else ()
        stats['colour_reference_available'] = any(target)
        for row in _kept_rows(count, cuts):
            _check(cancelled)
            red = blue = total = 0.
            if stats['colour_reference_available']:
                for weight, goal, current in zip(weights, target, ratios(row)):
                    if goal is None or current is None:
                        continue
                    weight *= min(goal[2], current[2])
                    red += weight * (goal[0] - current[0])
                    blue += weight * (goal[1] - current[1])
                    total += weight
            if not total:
                stats['skipped'] += 2
                yield 0., 0.
            else:
                yield (max(-1., min(1., strength * red / total)),
                       max(-1., min(1., strength * blue / total)))


def combine(analysis, settings, cuts, cancelled):
    """Recombine cached measurements without reading the original photographs again."""
    weights = (settings.deflicker_weight, *(item[4] for item in settings.deflicker_regions))
    count = analysis.frame_count
    with (analysis.references.open('rb') as refs, analysis.samples.open('wb') as luma,
          analysis.channels.open('wb') as channels, (analysis.directory / 'issues').open('wb') as issues):
        if _header(refs, b'PTMREFS1', len(weights) * REFERENCE.size) != count:
            raise ValueError('Incorrect Deflicker reference count')
        patterns, offsets = _baseline(refs, count, cuts, weights, cancelled)
        luma.write(HEADER.pack(b'PTMLUMA1', count, SAMPLE.size))
        channels.write(HEADER.pack(b'PTMRGB01', count, CHANNELS.size))
        for _ in range(count):
            _check(cancelled)
            flags, peak = 0, 0.
            totals = [0.] * 4
            used = possible = 0.
            for weight, pattern, offset in zip(weights, patterns, offsets):
                sample = _record(refs)
                peak = max(peak, sample[6])
                if sample[5] > 0:
                    flags |= CLIPPED
                if sample[1] < .25:
                    flags |= UNRELIABLE
                    continue
                if settings.deflicker_reject_motion and _moved(pattern, sample):
                    flags |= MOTION
                    continue
                possible += weight
                used += weight * sample[1]
                for i, index in enumerate((0, 2, 3, 4)):
                    totals[i] += weight * sample[1] * (sample[index] + offset[i])
            if used:
                values = [min(0., max(-32., value / used)) for value in totals]
                confidence = used / possible
            else:
                flags |= UNRELIABLE
                values, confidence = [0.] * 4, 0.
            luma.write(SAMPLE.pack(values[0], confidence))
            channels.write(CHANNELS.pack(*values[1:], confidence))
            issues.write(_ISSUE.pack(flags, peak))


def review_marks(analysis, curve, cuts, cancelled):
    """Return bounded frame markers and full counts. The peak is a conservative clipping warning."""
    magic, count = curve_magic(curve)
    gain = GAIN3 if magic == b'PTMEXPO3' else GAIN
    marks, motion, clipped, affected = [], 0, 0, 0
    with (analysis.directory / 'issues').open('rb') as file, curve.open('rb') as corrections:
        for index in _kept_rows(count, cuts):
            _check(cancelled)
            file.seek(index * _ISSUE.size)
            flags, peak = _ISSUE.unpack(file.read(_ISSUE.size))
            corrections.seek(HEADER.size + index * gain.size)
            maximum = max(gain.unpack(corrections.read(gain.size)))
            if peak * 2.**maximum > 1.:
                flags |= HIGHLIGHTS
            if flags:
                affected += 1
                motion += bool(flags & MOTION)
                clipped += bool(flags & (CLIPPED | HIGHLIGHTS))
                if len(marks) < MAX_MARKS:
                    marks.append((index, flags))
    return tuple(marks), {'flagged_frames': affected, 'motion_frames': motion, 'clipping_frames': clipped}


def _step(window):
    """Protect a sustained lighting change between two stable four-frame averages.

    Two-frame means cancel alternating flicker. A single obstruction fails the stability test.
    """
    if not all(weight for _, weight in window):
        return False
    a, b, c, d = ((window[i][0] + window[i + 1][0]) / 2 for i in range(0, 8, 2))
    return abs(a - b) <= .12 and abs(c - d) <= .12 and abs(c - b) >= .35


def _spans(file):
    file.seek(0)
    while raw := file.read(_SPAN.size):
        yield _SPAN.unpack(raw)[0]


def _pass(source, output, spans, window, strength, cancelled):
    """Fit the residual independently on either side of stable light changes, in O(window) RAM."""
    before = after = 0.
    measured = limited = skipped = 0
    source.seek(0)
    output.seek(0)
    for count in _spans(spans):
        pending = deque()

        def developed():
            for _ in range(count):
                row = _STATE.unpack(source.read(_STATE.size))
                pending.append(row)
                yield row[0] + row[2], row[1]

        previous = deque(maxlen=3)
        stats = dict(skipped=0, limited=0)
        for delta in _fit(developed(), count, window, strength, cancelled, stats):
            value, weight, current, red, blue = pending.popleft()
            updated = max(-1., min(1., current + delta))
            output.write(_STATE.pack(value, weight, updated, red, blue))
            limited += abs(updated) >= 1
            if not weight:
                previous.clear()
                continue
            previous.append((value + current, value + updated))
            if len(previous) == 3:
                a, b, c = previous
                before += (b[0] - (a[0] + c[0]) / 2) ** 2
                after += (b[1] - (a[1] + c[1]) / 2) ** 2
                measured += 1
        skipped += stats['skipped']
    return math.sqrt(before / max(1, measured)), math.sqrt(after / max(1, measured)), skipped, limited


def residual_fit(rows, count, window, strength, passes, directory, cancelled, stats):
    """Two private on-disk buffers bound the total correction to ±1 EV across all passes."""
    with ExitStack() as stack:
        source, output, spans = (stack.enter_context(tempfile.TemporaryFile(dir=directory)) for _ in range(3))
        recent = deque(maxlen=8)
        start = 0
        stats.update(passes_applied=0, protected_changes=0)
        for i, (value, weight, red, blue) in enumerate(rows):
            _check(cancelled)
            if not math.isfinite(value):
                raise ValueError('Invalid brightness after exposure adjustments')
            source.write(_STATE.pack(value, weight, 0., red, blue))
            recent.append((value, weight))
            if len(recent) == 8 and _step(recent):
                spans.write(_SPAN.pack(i - 3 - start))
                stats['protected_changes'] += 1
                start = i - 3
                recent.clear()
        if source.tell() != count * _STATE.size:
            raise ValueError('Incomplete developed brightness measurements')
        spans.write(_SPAN.pack(count - start))
        for index in range(passes):
            before, after, skipped, limited = _pass(source, output, spans, window, strength, cancelled)
            if not index:
                stats.update(residual_before_ev=before, residual_after_ev=before, skipped=skipped)
            if before - after < max(.0001, .001 * before):
                break
            source, output = output, source
            stats.update(residual_after_ev=after, passes_applied=index + 1, limited=limited)
        source.seek(0)
        for _ in range(count):
            _check(cancelled)
            _, _, d, r, b = _STATE.unpack(source.read(_STATE.size))
            yield d, r, b
