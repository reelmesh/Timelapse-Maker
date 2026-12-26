"""Exposure ramp (holy-grail): smooth camera-settings steps using photo metadata; no GTK."""
from __future__ import annotations

from array import array
from itertools import islice, repeat
import math
import re

from .engine import RenderSettings, TimingMap, trimmed_sequence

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


def moving_average(values, window, *, kept=None, cancelled=lambda: False):
    """Centred average over retained photos. Repeat the end values and leave cut rows neutral."""
    if len(values) == 0:
        return array('d')
    if kept is None:
        kept = ((0, len(values)),)

    def samples():
        yield from repeat(values[kept[0][0]], window // 2)
        for start, end in kept:
            for index in range(start, end):
                yield values[index]
        yield from repeat(values[kept[-1][1] - 1])

    # Two cursors avoid a second copy of the input and a list of millions of retained indices.
    left, right = samples(), samples()
    total = sum(islice(right, window))
    result = array('d', [0.]) * len(values)
    for start, end in kept:
        for index in range(start, end):
            if index % 4096 == 0 and cancelled():
                raise ValueError('Smoothing cancelled')
            result[index] = total / window
            total += next(right) - next(left)
    return result


def _relative_cuts(settings):
    return tuple((a - settings.trim_start, b - settings.trim_start) for a, b in settings.trim_cuts)


def settings_values(sequence, settings, cancelled=lambda: False, *, cuts=None):
    """Per-row settings EV over the trimmed decode domain, gaps filled from retained photos only.

    Returns (values or None when no retained photo has usable metadata, number missing among retained photos).
    shortcut: holds one double per decode row in RAM (80 MB at ten million rows); stream to disk if that matters.
    """
    source = trimmed_sequence(sequence, settings)
    rows = _kept(source.frame_count, _relative_cuts(settings) if cuts is None else cuts)
    kept = next(rows, None)
    values, missing, previous = array('d'), 0, None
    for index, path in enumerate(source.frames):
        if cancelled():
            raise ValueError('Exposure ramp cancelled')
        if index == kept:
            value = _file_ev(path, cancelled)
            if value is None:
                missing += 1
            else:
                previous = value
            kept = next(rows, None)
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


def corrections_from(values, window, cuts=(), *, cancelled=lambda: False):
    """c_i = smooth(S)_i − S_i in stops per decode row; cut rows get 0.

    Smoothing runs over kept rows only, so a cut never pulls its settings into the output.
    """
    kept = TimingMap(RenderSettings(trim_cuts=cuts), len(values)).kept_ranges if cuts else ((0, len(values)),)
    corrections = moving_average(values, window, kept=kept, cancelled=cancelled)
    for start, end in kept:
        for row in range(start, end):
            corrections[row] -= values[row]
    return corrections


def ramp_corrections(sequence, settings, cancelled=lambda: False, cuts=None):
    """Decode-domain corrections (None without retained metadata) and a report."""
    cuts = _relative_cuts(settings) if cuts is None else cuts
    values, missing = settings_values(sequence, settings, cancelled, cuts=cuts)
    report = {'ramp_missing_frames': missing, 'ramp_available': values is not None}
    return (None if values is None else corrections_from(values, settings.ramp_window, cuts, cancelled=cancelled)), report


def _kept(count, cuts):
    position = 0
    for start, end in (*cuts, (count, count)):
        yield from range(position, start)
        position = end


def graph_points(sequence, settings, limit=1024, cancelled=lambda: False):
    """Bounded (decode index, settings EV, ramped EV) points. Empty without retained metadata.

    Decode index 0 is settings.trim_start, as for the Deflicker graph. Run off the GTK thread.
    """
    if type(limit) is not int or not 2 <= limit <= 1024:
        raise ValueError('Graph limit must be 2–1024')
    timing = TimingMap(settings, sequence.frame_count)
    cuts = _relative_cuts(settings)
    values, _ = settings_values(sequence, settings, cancelled, cuts=cuts)
    if values is None:
        return ()
    corrections = corrections_from(values, settings.ramp_window, cuts, cancelled=cancelled)
    # The editor uses the final decode index for implicit node anchors, even when Out is cut.
    trailing = timing.kept_ranges[-1][1] <= timing.last_source
    count = timing.trimmed_count
    samples = min(count, limit - int(trailing))
    picks = [timing.kept_source(round(j * (count - 1) / max(1, samples - 1))) - settings.trim_start
             for j in range(samples)]
    if trailing:
        picks.append(len(values) - 1)
    return tuple((i, values[i], values[i] + corrections[i]) for i in picks)
