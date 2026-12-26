"""Cheap per-sequence facts for the Media table and cards: header-only, never decodes pixels."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache

from .engine import split_name_number
from .metadata import inspect_file


@lru_cache(maxsize=256)
def _dimensions(path: str, mtime_ns: int) -> tuple[int, int] | None:
    try:
        info = inspect_file(path)  # header-only parser; never decodes pixels
    except Exception:
        return None
    return info['width'], info['height']


def resolution(sequence) -> tuple[int, int] | None:
    """(width, height) of the first frame from its header, or None when unreadable."""
    try:
        path = sequence.frames[0]
        return _dimensions(str(path), path.stat().st_mtime_ns)
    except (IndexError, OSError, AttributeError):
        return None


def missing_frames(sequence) -> int:
    """Numbers absent between the first and last frame name; 0 when numbering is unclear."""
    keys, numbers = set(), []
    try:
        for path in sequence.frames:
            prefix, number, _digits, suffix = split_name_number(path.name)
            keys.add((prefix, suffix))
            numbers.append(number)
    except (TypeError, ValueError):  # None (unparseable) unpacks as TypeError
        return 0
    if len(keys) != 1:
        return 0
    numbers = set(numbers)
    return max(numbers) - min(numbers) + 1 - len(numbers)


def status_text(sequence) -> tuple[str, bool]:
    """("Complete", False) or ("N missing frame(s)", True); the bool asks for a warning look."""
    count = missing_frames(sequence)
    if not count:
        return "Complete", False
    return f"{count} missing frame{'s' if count != 1 else ''}", True


# Extensions whose friendly name is not just the upper-cased extension (DNG, CR3, NEF, ... are).
_FORMAT_NAMES = {'jpg': 'JPEG', 'jpeg': 'JPEG', 'jpe': 'JPEG', 'tif': 'TIFF', 'tiff': 'TIFF', 'webp': 'WebP'}


def format_count(count: int) -> str:
    return f"{count:,}"


def format_size(size: int) -> str:
    if size < 1000:
        return f"{size} B"
    if size < 1e6:
        return f"{size / 1000:.1f} kB"
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"


def format_duration(seconds: float) -> str:
    if 0 < seconds < 1:
        return f"{seconds * 1000:.0f} ms" if seconds >= .001 else "<1 ms"
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{seconds // 60} min {seconds % 60:02d} s"
    return f"{seconds // 3600} h {seconds % 3600 // 60:02d} min"


def format_interval(seconds: float) -> str:
    if 0 < seconds < 1:
        return "every " + format_duration(seconds)
    return f"every {seconds:.1f}".removesuffix('.0') + " s"


_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')  # the UI is English; %b follows the locale

def format_span(start: datetime, end: datetime) -> str:
    if start == end:
        return f"{start.day} {_MONTHS[start.month - 1]} {start:%H:%M:%S}"
    if start.date() == end.date():
        clock = '%H:%M:%S' if (end - start).total_seconds() < 60 else '%H:%M'
        return f"{start.day} {_MONTHS[start.month - 1]} {start:{clock}}–{end:{clock}}"
    return f"{start.day} {_MONTHS[start.month - 1]} {start:%H:%M} – {end.day} {_MONTHS[end.month - 1]} {end:%H:%M}"


def _header(path: str) -> dict:
    try:
        return inspect_file(path)
    except Exception:  # unreadable or unsupported: callers drop the parts it would give
        return {}


def _captured(info: dict) -> datetime | None:
    try:
        return datetime.strptime(str(info['captured_at'])[:19], '%Y:%m:%d %H:%M:%S')
    except (KeyError, ValueError):
        return None


@lru_cache(maxsize=256)
def _card_facts(frames: tuple, first_mtime: int, last_mtime: int) -> tuple:
    """Raw facts keyed by the frame list and its end frames' mtimes, so rebinding a card is free."""
    first, last = _header(str(frames[0])), _header(str(frames[-1]))
    names = dict.fromkeys(_FORMAT_NAMES.get(ext, ext.upper()) for path in frames
                          if (ext := path.suffix.lower().lstrip('.')))
    # Cameras write MPO (multi-picture JPEG) for ordinary shots; people know these as JPEG, so it is shown as JPEG.
    size = 0
    for path in frames:
        try:
            size += path.stat().st_size
        except OSError:
            pass
    resolution = (first['width'], first['height']) if 'width' in first else None
    model = first.get('camera_model') or first.get('camera')
    return len(frames), tuple(names), resolution, _captured(first), _captured(last), size, model


_BY_FRAMES = {}   # frames -> facts of the last full read, for I/O-free lookups on the GTK thread


def card_details(sequence, fps: float | None = None, *, cached: bool = False) -> tuple[str, str]:
    """Two short lines for a sequence card, e.g.
       ("720 frames · JPEG · 4592×2584", "30 s at 24 fps · every 5 s · 12 Mar 14:02–15:02 · 6.1 GB · DMC-G7").
    Unknown parts are dropped. Header reads of the first and last frame only, off the GTK thread; ``cached`` does
    no file I/O at all (the GTK thread): facts a background read already found, else the frame count only."""
    try:
        frames = tuple(sequence.frames)
    except Exception:
        return "", ""
    if not frames:
        return "0 frames", ""
    if cached:
        facts = _BY_FRAMES.get(frames)
        if facts is None:
            return f"{format_count(len(frames))} frame{'s' if len(frames) != 1 else ''}", ""
    else:
        mtimes = []
        for path in (frames[0], frames[-1]):
            try:
                mtimes.append(path.stat().st_mtime_ns)
            except OSError:
                mtimes.append(0)
        facts = _BY_FRAMES[frames] = _card_facts(frames, *mtimes)
        while len(_BY_FRAMES) > 512:
            _BY_FRAMES.pop(next(iter(_BY_FRAMES)))
    count, names, resolution, start, end, size, model = facts
    line1 = [f"{format_count(count)} frame{'s' if count != 1 else ''}"]
    if names:
        line1.append(" + ".join(names))
    if resolution:
        line1.append(f"{resolution[0]}×{resolution[1]}")
    line2 = []
    if fps:
        line2.append(f"{format_duration(count / fps)} at {fps:g} fps")
    if start and end and end >= start:
        if count > 1 and end > start:
            line2.append(format_interval((end - start).total_seconds() / (count - 1)))
        line2.append(format_span(start, end))
    if size:
        line2.append(format_size(size))
    if model:
        line2.append(model)
    return " · ".join(line1), " · ".join(line2)
