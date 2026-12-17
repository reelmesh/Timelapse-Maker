"""Exposure ramp (holy-grail): smooth camera-settings steps using photo metadata; no GTK."""
from __future__ import annotations

from array import array
import math
import re

from .engine import trimmed_sequence

_CACHE = {}
CACHE_LIMIT = 50_000  # per-frame camera settings; a few MiB at most


def _number(value):
    """A positive finite number from EXIF-style values: 250, 0.004, '1/250 s', 'f/2.8', [100, 100]."""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else None
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        match = re.search(r'(\d+(?:\.\d*)?(?:e[-+]?\d+)?)\s*(?:/\s*(\d+(?:\.\d*)?))?', value.strip().lower())
        if not match or (match[2] and not float(match[2])):
            return None
        number = float(match[1]) / float(match[2]) if match[2] else float(match[1])
    else:
        return None
    return number if math.isfinite(number) and number > 0 else None


def settings_ev(metadata):
    """S = log2(t · ISO / N²); None when any value is missing or unusable."""
    t, iso, n = (_number(metadata.get(key)) for key in ('exposure_time', 'iso', 'aperture'))
    return None if None in (t, iso, n) else math.log2(t * iso / (n * n))


def _file_ev(path, cancelled=None):
    from .metadata import inspect_file
    info = path.stat()
    key = (str(path), info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_dev, info.st_ino)
    if key not in _CACHE:
        try:
            value = settings_ev(inspect_file(path, cancelled=cancelled))
        except ValueError:
            value = None  # unreadable metadata counts as missing, like a frame without EXIF
        if len(_CACHE) >= CACHE_LIMIT:
            _CACHE.clear()  # shortcut: whole-cache reset past the limit; use an LRU if clips this long get common
        _CACHE[key] = value
    return _CACHE[key]


def moving_average(values, window):
    """Centred moving average with clamped (edge-repeated) ends; O(N) time."""
    count, half = len(values), window // 2
    if not count:
        return array('d')
    at = lambda i: values[min(count - 1, max(0, i))]
    total = sum(at(j) for j in range(-half, half + 1))
    result = array('d', [0.]) * count
    for i in range(count):
        result[i] = total / window
        total += at(i + half + 1) - at(i - half)
    return result


def settings_values(sequence, settings, cancelled=lambda: False):
    """Per-row settings EV over the trimmed decode domain, gaps filled from the previous frame.

    Returns (values or None when no frame has usable metadata, number of frames without metadata).
    shortcut: holds one double per decode row in RAM (80 MB at ten million rows); stream to disk if that matters.
    """
    source = trimmed_sequence(sequence, settings)
    values, missing, previous = array('d'), 0, None
    for path in source.frames:
        if cancelled():
            raise ValueError('Exposure ramp cancelled')
        value = _file_ev(path, cancelled)
        if value is None:
            missing += 1
        else:
            previous = value
        values.append(math.nan if previous is None else previous)
    if previous is None:
        return None, missing
    first = next(v for v in values if not math.isnan(v))
    for i, value in enumerate(values):  # leading frames without metadata take the first known value
        if math.isnan(value):
            values[i] = first
        else:
            break
    return values, missing


def corrections_from(values, window, cuts=()):
    """c_i = smooth(S)_i − S_i in stops per decode row; cut rows get 0.

    Smoothing runs over kept rows only, so a cut never pulls its settings into the output.
    """
    kept = list(_kept(len(values), cuts))
    smooth = moving_average(array('d', (values[i] for i in kept)), window)
    corrections = array('d', [0.]) * len(values)
    for row, value in zip(kept, smooth):
        corrections[row] = value - values[row]
    return corrections


def ramp_corrections(sequence, settings, cancelled=lambda: False, cuts=()):
    """Decode-domain corrections (None when no frame has metadata) and a report."""
    values, missing = settings_values(sequence, settings, cancelled)
    report = {'ramp_missing_frames': missing, 'ramp_available': values is not None}
    return (None if values is None else corrections_from(values, settings.ramp_window, cuts)), report


def _kept(count, cuts):
    position = 0
    for start, end in (*cuts, (count, count)):
        yield from range(position, start)
        position = end


def graph_points(sequence, settings, limit=1024, cancelled=lambda: False):
    """Bounded (decode index, settings EV, ramped EV) points including both ends; () without metadata.

    Decode index 0 is settings.trim_start, as for the Deflicker graph. Run off the GTK thread.
    """
    if type(limit) is not int or not 2 <= limit <= 1024:
        raise ValueError('Graph limit must be 2–1024')
    cuts = tuple((a - settings.trim_start, b - settings.trim_start) for a, b in settings.trim_cuts)
    values, _ = settings_values(sequence, settings, cancelled)
    if values is None:
        return ()
    corrections = corrections_from(values, settings.ramp_window, cuts)
    count = len(values)
    picks = sorted({round(j * (count - 1) / max(1, min(count, limit) - 1)) for j in range(min(count, limit))})
    return tuple((i, values[i], values[i] + corrections[i]) for i in picks)
