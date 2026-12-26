"""Bounded photo-review evidence. Reduced display samples are never used as export pixels."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import struct
import tempfile

from . import analysis_cache
from .engine import split_name_number
from .metadata import inspect_file
from .native import still_preview_command
from .playback import DECODE_LOCK, read_still
from .relink import _check, _digest, _stamp
from .sequence_facts import _captured


VISUAL = frozenset(('exposure', 'colour', 'motion', 'blur', 'obstruction', 'shadow', 'dust', 'hot_pixel'))
_HEADER = struct.Struct('<8sII')
_DIMENSIONS = struct.Struct('<4H')
_MAGIC = b'PTMREV01'
_WINDOW = 128
_MAX_SAMPLE_MEMORY = 64 * 1024**2
_MAX_FINDINGS = 20_000


@dataclass(frozen=True)
class Sample:
    rgb: bytes
    width: int
    height: int
    source: tuple[int, int]

    def __post_init__(self):
        if (min(self.width, self.height, *self.source) < 2 or max(self.source) > 32768
                or max(self.width, self.height) > 96 or len(self.rgb) != self.width * self.height * 3):
            raise ValueError('Invalid photo review sample.')


@dataclass(frozen=True)
class Evidence:
    source_index: int
    rule: str
    reason: str
    confidence: float
    match_index: int | None = None
    curve: tuple[str, float] | None = None
    spot: tuple[float, float, float] | None = None


def _sample(path, target, size, runner):
    scale = 8 if path.suffix.casefold() in ('.jpg', '.jpeg', '.jpe') else 1
    command = still_preview_command(path, target, size, decode_scale=scale, display=True)
    while not DECODE_LOCK.acquire(timeout=.1):
        _check(runner._cancelled.is_set)
    try:
        _check(runner._cancelled.is_set)
        code = runner.run(command)
    finally:
        DECODE_LOCK.release()
    _check(runner._cancelled.is_set)
    if code:
        raise ValueError(f'Cannot decode {path.name} for photo review. Choose metadata rules or inspect the original.')
    try:
        return Sample(*read_still(target, size))
    finally:
        target.unlink(missing_ok=True)


def _cached(samples, paths, stamps, size, root, scratch, runner, progress, check_path):
    """Reuse the existing versioned, checksummed and capacity-limited measurement store."""
    stride = _DIMENSIONS.size + size * size * 3
    count = len(paths)
    signature = json.dumps([_MAGIC.hex(), size, [(str(path), stamp) for path, stamp in zip(paths, stamps)]],
                           separators=(',', ':')).encode()
    file = root / (hashlib.sha256(signature).hexdigest() + '.ptmanalysis') if root else None
    chunk = scratch / 'samples'
    outputs = [(chunk, _MAGIC, stride)]
    cancelled = runner._cancelled.is_set
    if analysis_cache.restore(file, outputs, count, _HEADER):
        try:
            restored = []
            with chunk.open('rb') as handle:
                handle.read(_HEADER.size)
                for _ in paths:
                    _check(cancelled)
                    row = handle.read(stride)
                    w, h, sw, sh = _DIMENSIONS.unpack_from(row)
                    if max(w, h) > size:
                        raise ValueError('Unexpected review dimensions.')
                    restored.append(Sample(row[_DIMENSIONS.size:_DIMENSIONS.size + w * h * 3], w, h, (sw, sh)))
            samples.extend(restored)
            progress(len(samples))
            return
        except (ValueError, struct.error):
            pass
        finally:
            chunk.unlink(missing_ok=True)
    with chunk.open('xb') as handle:
        handle.write(_HEADER.pack(_MAGIC, count, stride))
        for path, stamp in zip(paths, stamps):
            _check(cancelled)
            if _stamp(path, check_path) != stamp:
                raise ValueError('A source photo changed before analysis. Review the sequence again.')
            item = _sample(path, scratch / 'display', size, runner)
            if _stamp(path, check_path) != stamp:
                raise ValueError('A source photo changed during analysis. Review the sequence again.')
            handle.write(_DIMENSIONS.pack(item.width, item.height, *item.source))
            handle.write(item.rgb.ljust(size * size * 3, b'\0'))
            samples.append(item)
            progress(len(samples))
    analysis_cache.store(file, outputs)
    chunk.unlink(missing_ok=True)


def read_samples(sequence, stamps, root, runner, progress, check_path):
    """At most 64 MiB retained for side-by-side previews, regardless of original dimensions."""
    from .rendering import _export_lock
    count = sequence.frame_count
    size = min(96, math.isqrt(_MAX_SAMPLE_MEMORY // (3 * count)))
    if size < 24:
        raise ValueError('Use metadata rules or review a sequence of at most 38,800 photos for visual analysis.')
    root = Path(root) if root else None
    # Keep one small scratch window separate from the optional reusable cache.
    # An unavailable or read-only cache must not prevent a fresh measurement.
    with _export_lock() as released, tempfile.TemporaryDirectory(prefix='review-') as folder:
        if not released:
            raise ValueError('Another export is running or the delivery lock is unavailable.')
        samples = []
        for start in range(0, count, _WINDOW):
            _check(runner._cancelled.is_set)
            group = slice(start, start + _WINDOW)
            _cached(samples, sequence.frames[group], stamps[group], size, root, Path(folder), runner, progress, check_path)
    return tuple(samples)


def _numbering(sequence, catalog):
    # The scanner deliberately makes a new clip at a gap. Report the boundary without merging takes.
    key = sequence.directory, sequence.prefix, sequence.suffix, sequence.digits
    previous = max((other.first_number + other.frame_count - 1 for other in catalog
                    if (other.directory, other.prefix, other.suffix, other.digits) == key
                    and other.first_number < sequence.first_number), default=None)
    for index, path in enumerate(sequence.frames):
        parsed = split_name_number(path.name)
        if parsed:
            current = parsed[1]
            if previous is not None and current > previous + 1:
                yield Evidence(index, 'numbering', f'{current - previous - 1:,} missing numbers before {path.name}. '
                               'This may be a separate take.', 1.)
            previous = current


def _timestamps(times):
    intervals = [(i, then - before) for i, (before, then) in enumerate(zip(times, times[1:]), 1)
                 if before is not None and then is not None]
    positive = [seconds for _, seconds in intervals if seconds > 0]
    normal = median(positive) if len(positive) >= 3 else None
    for index, seconds in intervals:
        if seconds < 0:
            yield Evidence(index, 'interval', 'The camera clock moved backwards. File order is preserved.', 1.)
        elif normal and (seconds > normal * 1.8 or 0 < seconds < normal * .45):
            yield Evidence(index, 'interval', f'{seconds:g} seconds since the previous photo. '
                           f'The usual interval is {normal:g} seconds.', .9)


def _gray(sample):
    rgb = sample.rgb
    return bytes((54 * r + 183 * g + 19 * b + 128) >> 8 for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3]))


def _average_delta(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def _detail(plane, width):
    return (_average_delta(plane[width:], plane[:-width]) + _average_delta(plane[1:], plane[:-1])) * .5


def _aligned(triple):
    return len({(sample.width, sample.height, sample.source) for sample in triple}) == 1


def shadow_trial(before, current, after):
    """Preview only. Require agreement in the same raster on both sides and neutral local darkening."""
    if not _aligned((before, current, after)):
        return None
    initial, source, final = before.rgb, current.rgb, after.rgb
    # Unchanged neighbouring photographs provide the registration and unshadowed reference.
    if sum(abs(a - b) > 10 for a, b in zip(initial, final)) > len(source) * .015:
        return None
    output = bytearray(source)
    mask = set()
    for pos in range(0, len(source), 3):
        earlier, later = initial[pos:pos + 3], final[pos:pos + 3]
        if min(earlier) < 28 or any(abs(a - b) > 7 for a, b in zip(earlier, later)):
            continue
        ratios = [2 * c / (a + b) for c, a, b in zip(source[pos:pos + 3], earlier, later)]
        if min(ratios) >= .28 and max(ratios) <= .84 and max(ratios) - min(ratios) < .1:
            mask.add(pos // 3)
    count = current.width * current.height
    if not .02 * count <= len(mask) <= .68 * count:
        return None
    corrected = 0
    for i in mask:
        if i % current.width in (0, current.width - 1):
            continue
        if sum(other in mask for other in (i - 1, i + 1, i - current.width, i + current.width)) < 3:
            continue
        for offset in range(3 * i, 3 * i + 3):
            output[offset] = (initial[offset] + final[offset]) // 2
        corrected += 1
    if corrected < .015 * count:
        return None
    return replace_pixels(current, bytes(output))


def replace_pixels(sample, pixels):
    return Sample(pixels, sample.width, sample.height, sample.source)


def _spots(samples, cancelled):
    # A proposed spot applies to every source photo, including unsampled frames.
    if len(samples) < 5 or not _aligned(samples):
        return
    chosen = ([i * (len(samples) - 1) // 8 for i in range(9)] if len(samples) > 9 else range(len(samples)))
    planes = [_gray(samples[i]) for i in chosen]
    sample = samples[0]
    w, h = sample.width, sample.height
    strongest = {}
    for y in range(1, h - 1):
        _check(cancelled)
        for x in range(1, w - 1):
            i = y * w + x
            contrasts = []
            for index, plane in zip(chosen, planes):
                around = (plane[i - w], plane[i - 1], plane[i + 1], plane[i + w])
                if max(around) - min(around) > 20:
                    continue
                contrasts.append((index, plane[i] - sum(around) / 4))
            if len(contrasts) < len(planes) * .8:
                continue
            delta = median(c for _, c in contrasts)
            if abs(delta) < 24:
                continue
            matches = [index for index, c in contrasts if c * delta > 0 and abs(c) >= 18]
            rule = 'dust' if delta < 0 else 'hot_pixel'
            if len(matches) >= .8 * len(planes) and abs(delta) > strongest.get(rule, (0,))[0]:
                # Navigate to a measured photo that shows the point, even when the middle photo is clean.
                witness = min(matches, key=lambda index: abs(index - len(samples) // 2))
                strongest[rule] = abs(delta), x, y, witness
    sw, sh = sample.source
    for rule, (_, x, y, witness) in strongest.items():
        spot = (round((x + .5) * sw / w, 2), round((y + .5) * sh / h, 2), min(200., max(.5, sw / w / 2)))
        tone = 'dark' if rule == 'dust' else 'bright'
        yield Evidence(witness, rule, f'Persistent {tone} point around ({spot[0]:g}, {spot[1]:g}) '
                       'in reduced previews. Check the original at 100% before using Spots.', .58, spot=spot)


def _visual(samples, rules, workflow, cancelled):
    """Use a three-photo window. Adjacent trends are left untouched."""
    previous = None
    previous_sample = None
    planes, brightness, balance, detail = [], [], [], []
    changes, rows = [], []
    for i, sample in enumerate(samples):
        _check(cancelled)
        gray = _gray(sample)
        comparable = previous is not None and _aligned((previous_sample, sample))
        delta = _average_delta(previous, gray) if comparable else 0.
        changes.append(round(delta, 5))
        if comparable and delta > (25 if workflow == 'construction' else 34) and 'motion' in rules:
            rows.append(Evidence(i, 'motion', f'Large change from the previous frame ({delta:.0f}/255 mean difference). '
                                 'Check alignment and subject movement.', .75))
        previous, previous_sample = gray, sample
        planes.append(gray)
        brightness.append(math.log2(sum(gray) / len(gray) + 4) * 2.2)
        balance.append(math.log2((sum(sample.rgb[::3]) + len(gray)) / (sum(sample.rgb[2::3]) + len(gray))))
        detail.append(_detail(gray, sample.width))
        if len(planes) < 3:
            continue
        if _aligned(samples[i-2:i+1]):
            left, current, right = planes
            l, m, r = brightness
            correction = (l + r) / 2 - m
            limit = .7 if workflow == 'landscape' else .42
            if 'exposure' in rules and abs(l - r) < .32 and abs(correction) > limit:
                curve = ('ramp_nodes', round(max(-2., min(2., correction)), 3))
                rows.append(Evidence(i - 1, 'exposure', f'Isolated brightness change of about {abs(correction):.2f} EV '
                                     'between similar exposures.', .88, curve=curve))
            a, b, c = balance
            tint = (a + c) / 2 - b
            if 'colour' in rules and abs(a - c) < .12 and abs(tint) > .3:
                curve = ('color_drift_nodes', round(max(-1., min(1., tint)), 3))
                rows.append(Evidence(i - 1, 'colour', 'Red and blue balance jumps between two similar photographs.',
                                     .85, curve=curve))
            low, now, high = detail
            if 'blur' in rules and min(low, high) > 5 and now < .45 * min(low, high):
                rows.append(Evidence(i - 1, 'blur', 'Fine detail falls below half of both neighbouring photographs.', .82))
            if rules & {'obstruction', 'shadow'} and _average_delta(left, right) < 9:
                changed = sum((abs(a - b) > 22 and abs(b - c) > 22) for a, b, c in zip(left, current, right))
                fraction = changed / len(current)
                if fraction > .025:
                    trial = shadow_trial(*samples[i-2:i+1])
                    if trial and 'shadow' in rules:
                        rows.append(Evidence(i - 1, 'shadow', 'A dark patch disappears in the next photograph. '
                                             'Compare the local correction trial before deciding.', .78))
                    elif not trial and 'obstruction' in rules and .06 < fraction < .85:
                        rows.append(Evidence(i - 1, 'obstruction', f'Only this photograph differs across {fraction:.0%} '
                                             'of the scene. Check for an obstruction.', .8))
        for lane in (planes, brightness, balance, detail):
            lane.pop(0)
        if len(rows) > _MAX_FINDINGS:
            raise ValueError('More than 20,000 findings. Choose fewer review rules.')
    if rules & {'dust', 'hot_pixel'}:
        rows.extend(item for item in _spots(samples, cancelled) if item.rule in rules)
    return rows, tuple(changes)


def measure(sequence, catalog, stamps, rules, workflow, runner, root, progress, check_path):
    rules = set(rules)
    cancelled = runner._cancelled.is_set
    findings = list(_numbering(sequence, catalog)) if 'numbering' in rules else []
    timestamps, warnings, samples, changes = [], [], (), ()
    if rules & VISUAL:
        samples = read_samples(sequence, stamps, root, runner, lambda i: progress('Reading photos', i), check_path)
        visual, changes = _visual(samples, rules, workflow, cancelled)
        findings.extend(visual)
    sizes = Counter(stamp[2] for stamp in stamps)
    digests, previews = {}, {}
    for index, (path, stamp) in enumerate(zip(sequence.frames, stamps)):
        _check(cancelled)
        if 'interval' in rules:
            try:
                captured = _captured(inspect_file(path, cancelled=cancelled, check_path=check_path))
            except ValueError:
                captured = None
            timestamps.append((captured.toordinal() * 86400 + captured.hour * 3600 + captured.minute * 60 +
                               captured.second) if captured else None)
        if 'duplicate' in rules:
            identical = None
            if sizes[stamp[2]] > 1:
                digest = _digest(path, stamp, cancelled, check_path)
                identical = digests.setdefault(digest, index)
                if identical != index:
                    findings.append(Evidence(index, 'duplicate', f'Byte-for-byte copy of {sequence.frames[identical].name}.',
                                             1., match_index=identical))
            if samples:
                item = samples[index]
                thumb = (item.source, hashlib.sha256(item.rgb).digest())
                match = previews.setdefault(thumb, index)
                if match != index and identical in (None, index):
                    findings.append(Evidence(index, 'duplicate', f'Reduced image matches {sequence.frames[match].name}. '
                                             'The original files differ.', .65, match_index=match))
        progress('Checking evidence', index + 1)
    if timestamps:
        findings.extend(_timestamps(timestamps))
        if any(value is None for value in timestamps):
            warnings.append('Some camera timestamps are missing. File modification times were ignored.')
        if any(a is not None and b is not None and a >= b for a, b in zip(timestamps, timestamps[1:])):
            warnings.append('Capture times repeat or move backwards. Keep source order and check the camera clock.')
    if len(findings) > _MAX_FINDINGS:
        raise ValueError('More than 20,000 findings. Choose fewer review rules.')
    findings.sort(key=lambda row: row.source_index)
    return tuple(findings), samples, changes, tuple(timestamps), tuple(warnings)
