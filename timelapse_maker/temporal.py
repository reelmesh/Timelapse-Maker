"""Photo windows, prepared after exposure correction and reset at piece boundaries."""
from __future__ import annotations

EFFECTS = {
    'blend': 'Trailing blend',
    'average': 'Temporal average',
    'median': 'Temporal median',
    'exposure': 'Long exposure',
    'blur': 'Motion blur',
    'trails': 'Light trails',
}
REPAIRS = {'previous': 'Hold previous', 'next': 'Use next', 'blend': 'Blend neighbours'}


def validate_effects(effects, repairs, count=None):
    if not isinstance(effects, tuple) or len(effects) > len(EFFECTS):
        raise ValueError('Use each temporal effect at most once.')
    seen = set()
    for entry in effects:
        if not isinstance(entry, tuple) or len(entry) != 3:
            raise ValueError('Each temporal effect needs a name, window and strength.')
        name, window, strength = entry
        if not isinstance(name, str) or name not in EFFECTS or name in seen:
            raise ValueError('Choose distinct, supported temporal effects.')
        seen.add(name)
        if type(window) is not int or not (2 <= window <= 10000 if name == 'trails' else window in (3, 5, 7)):
            raise ValueError('Use 3, 5 or 7 photos, or reset light trails after 2–10,000 photos.')
        if type(strength) not in (int, float) or not 0 <= strength <= 1:
            raise ValueError('Temporal strength must be between 0 and 1.')
    if not isinstance(repairs, tuple) or len(repairs) > 4096:
        raise ValueError('Use at most 4,096 photo replacements per edit.')
    previous = -1
    for entry in repairs:
        if not isinstance(entry, tuple) or len(entry) != 4:
            raise ValueError('A photo replacement needs a target, a method and two source indices.')
        i, method, left, right = entry
        if (any(type(n) is not int or n < 0 or count is not None and n >= count for n in (i, left, right))
                or i <= previous or not isinstance(method, str) or method not in REPAIRS
                or left != i + (1 if method == 'next' else -1)
                or right != i + (-1 if method == 'previous' else 1)):
            raise ValueError('Photo replacements need sorted, unique targets and valid adjacent photos.')
        previous = i


def active_repairs(timing):
    if not timing.settings.gap_repairs:
        return ()
    result = []
    pieces = iter(timing.pieces)
    start, end = next(pieces)
    for entry in timing.settings.gap_repairs:
        i, _, left, right = entry
        while i >= end:
            start, end = next(pieces, (timing.source_count, timing.source_count + 1))
        if i >= start:
            if left < start or right >= end:
                raise ValueError(f'Photo {i+1} needs a neighbour across a cut. Restore or change the replacement.')
            result.append(entry)
    return tuple(result)


def active(settings):
    return bool(getattr(settings, 'gap_repairs', ()) or
                any(v > 0 for _, _, v in getattr(settings, 'temporal_effects', ())))


def radius(settings):
    denoise = settings.denoise_frames if settings.denoise_enabled and settings.denoise_strength else 3
    return max([denoise] + [n for name, n, v in settings.temporal_effects if v and name != 'trails']) // 2


def trail_period(settings):
    return next((n for name, n, strength in settings.temporal_effects if name == 'trails' and strength), 0)


def shutter_widths(timing, first, count):
    """Two samples at normal speed. Open up to seven for a group quantized onto one output tick."""
    if count > 100000:
        raise ValueError('Motion blur supports up to 100,000 photos per pass. Trim this edit or use Long exposure.')
    widths = bytearray(b'1' * count)
    kept = 0
    for start, end in timing.pieces:
        if start >= first + count:
            break
        low, high = max(start, first - 6), min(end, first + count + 6)
        previous = None
        for index in range(low, high + 1):
            tick = timing.source_tick(kept + index - start) if index < high else None
            if previous != tick:
                if previous is not None:
                    left, right = max(first, group), min(index, first + count)
                    if left < right:
                        width = min(7, 1 + index - group)
                        widths[left-first:right-first] = bytes([48 + width]) * (right-left)
                group, previous = index, tick
        kept += end - start
    return widths.decode('ascii')


def arguments(timing, first, count, source_index=None):
    settings = timing.settings
    options = []
    steps = [(key, n, v) for key, n, v in settings.temporal_effects if v]
    if steps:
        options += ['--temporal', ';'.join(f'{key},{n},{float(v)!r}' for key, n, v in steps)]
    if any(key == 'blur' for key, _, _ in steps):
        options += ['--shutter', shutter_widths(timing, first, count)]
    if source_index is not None and (period := trail_period(settings)):
        start = next((a for a, b in timing.pieces if a <= source_index < b), source_index)
        options += ['--trail-offset', str((first - start) % period)]
    repairs = [f'{i-first},{method}' for i, method, left, right in active_repairs(timing)
               if first <= left and right < first + count and first <= i < first + count]
    if repairs:
        options += ['--replace-frames', ';'.join(repairs)]
    if options and settings.denoise_enabled and settings.denoise_strength and settings.denoise_frames < radius(settings)*2+1:
        options += ['--denoise-inner', str(settings.denoise_frames)]
    return options
