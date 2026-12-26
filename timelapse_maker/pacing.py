"""Apply a reviewed pacing proposal to the same retained-frame clock used by export."""
from dataclasses import replace
from math import floor, isfinite
from statistics import median

from .engine import TimingMap
from .cuts import piece_mapping, remap_pieces
from .frame_review import _cuts
from .retime import MIN_SPEED, MAX_SPEED, RetimeNode
from .temporal import REPAIRS, active_repairs, validate_effects


def _number(value):
    return type(value) in (float, int) and -1e100 < value < 1e100 and isfinite(value)


def _samples(timing, changes, mode):
    if (not isinstance(changes, (list, tuple)) or len(changes) != timing.source_count
            or not all(_number(v) for v in changes)):
        raise ValueError('Provide one finite measurement per source photo.')
    if mode == 'interval':
        if any(a >= b for a, b in zip(changes, changes[1:])):
            raise ValueError('Camera times repeat or run backwards. Keep source order or correct the clock data.')
    elif any(value < 0 for value in changes):
        raise ValueError('Photo differences must be non-negative.')
    samples = {}
    for start, end in timing.pieces:
        samples[start] = None
        for i in range(start + 1, end):
            samples[i] = changes[i] - changes[i-1] if mode == 'interval' else changes[i]
    return samples


def paced_timing(settings, frame_count, changes, *, mode='progress'):
    """Higher change or a longer capture interval receives more time. Never interpolate across cuts."""
    if mode not in ('interval', 'progress'):
        raise ValueError('Choose progress or capture interval pacing.')
    timing = TimingMap(settings, frame_count)
    samples = _samples(timing, changes, mode)
    valid = [v for v in samples.values() if v is not None and v > 0]
    if not valid:
        raise ValueError('No measurable change within a kept section. Choose a different pacing method.')
    typical = median(valid)
    weights = [max(1 / MAX_SPEED, min(1 / MIN_SPEED, value / typical))
               if value is not None else 1. for value in samples.values()]
    mean = sum(weights) / len(weights)
    # Summarize consecutive intervals so short, noisy motion cannot create an unbounded curve.
    n = min(32, len(weights))
    nodes = []
    for i in range(n):
        low, high = i * len(weights) // n, (i + 1) * len(weights) // n
        speed = mean * (high - low) / sum(weights[low:high])
        nodes.append(RetimeNode(i / (n - 1), max(MIN_SPEED, min(MAX_SPEED, speed))))
    result = replace(settings, retime_enabled=True, retime_preset='linear', retime_nodes=tuple(nodes))
    TimingMap(result, frame_count).moving_frames
    return result


def fit_duration(settings, frame_count, seconds):
    if not _number(seconds) or not 0 < seconds <= 86400:
        raise ValueError('Choose a target duration of up to 24 hours.')
    base = replace(settings, retime_enabled=True, retime_speed=1.)
    if not settings.retime_enabled:
        base = replace(base, retime_preset='linear', retime_nodes=())
    timing = TimingMap(base, frame_count)
    target = floor(seconds * settings.output_fps + .5) - timing.hold_frames
    if target < 1:
        raise ValueError('Leave at least one moving frame after the fixed hold, or shorten the hold.')
    rate = settings.output_fps / settings.input_fps
    ticks = timing.trimmed_count * rate
    if curve := timing.curve:
        tail = settings.retime_nodes[-1 if timing.trimmed_count > 1 else 0]
        ticks = curve.ticks[-1] + rate / tail.speed
    speed = max(MIN_SPEED, min(MAX_SPEED, ticks / target))
    result = replace(base, retime_speed=speed)
    if TimingMap(result, frame_count).moving_frames != target:
        raise ValueError('This duration exceeds the speed limits. Change the target or adjust the curve.')
    return result


def _selection(settings, count, exclude, restore):
    changes, old, updated = _cuts(settings, count, exclude, restore)
    pieces = remap_pieces(settings.transform_pieces, piece_mapping(old, updated)) if settings.transform_pieces else ()
    return replace(settings, **changes, transform_pieces=pieces)


def _adaptive(settings, count, changes, keep):
    timing = TimingMap(settings, count)
    samples = _samples(timing, changes, 'adaptive')
    chosen = {frame for start, end in timing.pieces for frame in (start, end - 1)}
    if type(keep) is not int or not len(chosen) <= keep <= len(samples):
        raise ValueError(f'Keep between {len(chosen)} and {len(samples)} photos to preserve section endpoints.')
    candidates = sorted(samples.keys() - chosen, key=lambda i: (-samples[i], i))
    chosen.update(candidates[:keep - len(chosen)])
    return _selection(settings, count, samples.keys() - chosen, set())


def _repair(settings, count, frame, method):
    if type(frame) is not int or not 0 <= frame < count:
        raise ValueError('Choose a valid source photo.')
    timing = TimingMap(settings, count)
    repairs = {row[0]: row for row in settings.gap_repairs}
    repairs.pop(frame, None)
    if method in ('skip', 'restore'):
        settings = replace(settings, gap_repairs=tuple(repairs.values()))
        if method == 'skip':
            return _selection(settings, count, {frame}, set())
        if any(a <= frame < b for a, b in settings.trim_cuts):
            return _selection(settings, count, set(), {frame})
        return settings
    if not isinstance(method, str) or method not in REPAIRS:
        raise ValueError('Choose previous, next, blend, skip or restore.')
    left = frame + (1 if method == 'next' else -1)
    right = frame + (-1 if method == 'previous' else 1)
    if not any(start <= min(left, frame) and max(right, frame) < end for start, end in timing.pieces):
        raise ValueError('Choose a kept photo with the required neighbours in the same section.')
    repairs[frame] = (frame, method, left, right)
    return replace(settings, gap_repairs=tuple(sorted(repairs.values())))


def apply_timing(settings, frame_count, *, mode='manual', changes=(), target_seconds=None, keep=None,
                 frame=None, method=None, effects=None):
    if mode in ('progress', 'interval'):
        settings = paced_timing(settings, frame_count, changes, mode=mode)
    elif mode == 'adaptive':
        settings = _adaptive(settings, frame_count, changes, keep)
    elif mode == 'repair':
        settings = _repair(settings, frame_count, frame, method)
    elif mode != 'manual':
        raise ValueError('Unknown timing operation.')
    if target_seconds is not None:
        settings = fit_duration(settings, frame_count, target_seconds)
    if effects is not None:
        if not isinstance(effects, (list, tuple)):
            raise ValueError('Provide a list of temporal effects.')
        values = tuple(tuple(item) if isinstance(item, list) else item for item in effects)
        validate_effects(values, settings.gap_repairs, frame_count)
        settings = replace(settings, temporal_effects=values)
    TimingMap(settings, frame_count).output_frames
    return settings


def timing_summary(settings, frame_count):
    timing = TimingMap(settings, frame_count)
    moving = timing.moving_frames
    unique, previous = 0, -1
    for i in range(timing.trimmed_count):
        tick = timing.source_tick(i)
        if tick >= moving:
            break
        if tick != previous:
            unique += 1
            previous = tick
    return dict(frames=timing.output_frames, seconds=timing.duration, hold_frames=timing.hold_frames,
                retained=timing.trimmed_count, dropped=timing.trimmed_count - unique, repeated=moving - unique,
                excluded=frame_count - timing.trimmed_count, replaced=len(active_repairs(timing)),
                effects=[item[0] for item in settings.temporal_effects if item[2]])
