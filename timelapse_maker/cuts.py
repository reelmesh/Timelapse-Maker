"""Blade and remove edits inside one clip, shared by the GUI, CLI and MCP.

Every operation takes and returns ``RenderSettings`` (use ``Timing.of`` /
``Timing.apply`` for per-clip overrides). Frames are zero-based source frame
numbers of the clip; ``frame_count`` is the clip's source frame count. Error
messages number frames from 1, as the interface does.
"""
from __future__ import annotations

from dataclasses import replace

from .engine import RenderSettings, TimingMap


def piece_mapping(before: TimingMap, after: TimingMap, *, keep_order=False):
    """Return each new piece's old index, or None for newly restored material.

    A slip, slide, roll or ripple can move a piece wholly off its previous
    frames. It still owns the same framing. A blade, removal or a replacement
    list of cuts instead follows surviving source ranges, including when a
    trim extends the leading edge before the old first frame.
    """
    old, new = before.pieces, after.pieces
    if keep_order and len(old) == len(new):
        return tuple(range(len(new)))
    result, j = [], 0
    for start, end in new:
        while j < len(old) and old[j][1] <= start:
            j += 1
        result.append(j if j < len(old) and old[j][0] < end else None)
    return tuple(result)


def remap_pieces(values, mapping):
    """Use one piece correspondence for each independent output's own values."""
    if not values:
        return ()
    overrides = {entry[0]: entry[1:] for entry in values}
    return tuple((i, *overrides[j]) for i, j in enumerate(mapping) if j in overrides)


def _piece(timing: TimingMap, source_frame: int) -> int:
    if type(source_frame) is not int:
        raise ValueError("Frame must be an integer source frame.")
    for index, (start, end) in enumerate(timing.pieces):
        if start <= source_frame < end:
            return index
    raise ValueError(f"Frame {source_frame + 1} is not part of the clip's kept frames.")


def _shift_pieces(settings: RenderSettings, after: int, offset: int, drop=()) -> tuple:
    """Transform piece overrides with indices above ``after`` moved by ``offset``; ``drop`` indices removed."""
    return tuple((i + offset if i > after else i, *values) for i, *values in settings.transform_pieces if i not in drop)


def _checked(settings: RenderSettings, frame_count: int) -> RenderSettings:
    TimingMap(settings, frame_count)
    return settings


def split(settings: RenderSettings, frame_count: int, source_frame: int) -> RenderSettings:
    """Start a new piece at ``source_frame`` without removing anything."""
    timing = TimingMap(settings, frame_count)
    if source_frame == settings.trim_start:
        raise ValueError("The clip already starts at this frame; choose a later frame to split.")
    index = _piece(timing, source_frame)
    if timing.pieces[index][0] == source_frame:
        return settings  # already a piece boundary
    # The new piece index+1 copies index's Transform override; later ones shift up.
    pieces = _shift_pieces(settings, index, 1)
    pieces += tuple((index + 1, *values) for i, *values in settings.transform_pieces if i == index)
    return _checked(replace(settings, trim_splits=tuple(sorted((*settings.trim_splits, source_frame))),
                            transform_pieces=tuple(sorted(pieces))), frame_count)


def remove_piece(settings: RenderSettings, frame_count: int, source_frame: int) -> RenderSettings:
    """Remove the piece containing ``source_frame``; a head or tail piece moves In or Out instead."""
    timing = TimingMap(settings, frame_count)
    pieces = timing.pieces
    index = _piece(timing, source_frame)
    if len(pieces) == 1:
        raise ValueError("Cannot remove the only remaining piece of the clip.")
    settings = replace(settings, transform_pieces=_shift_pieces(settings, index, -1, drop=(index,)))
    if index == 0:
        return normalize(replace(settings, trim_start=pieces[1][0]), frame_count)
    if index == len(pieces) - 1:
        return normalize(replace(settings, trim_end=pieces[-2][1] - 1), frame_count)
    start, end = pieces[index]
    cuts = []
    for cut in sorted((*settings.trim_cuts, (start, end))):
        if cuts and cut[0] <= cuts[-1][1]:
            cuts[-1] = (cuts[-1][0], max(cuts[-1][1], cut[1]))
        else:
            cuts.append(cut)
    splits = tuple(s for s in settings.trim_splits if not any(a <= s <= b for a, b in cuts))
    return _checked(replace(settings, trim_cuts=tuple(cuts), trim_splits=splits), frame_count)


def restore_cut(settings: RenderSettings, frame_count: int, source_frame: int) -> RenderSettings:
    """Re-include the cut containing or ending at ``source_frame``; its edges stay as splits."""
    timing = TimingMap(settings, frame_count)
    if type(source_frame) is not int:
        raise ValueError("Frame must be an integer source frame.")
    cut = next((c for c in settings.trim_cuts if c[0] <= source_frame <= c[1]), None)
    if cut is None:
        raise ValueError(f"No cut contains or ends at frame {source_frame + 1}.")
    edges = {edge for edge in cut if settings.trim_start < edge <= timing.last_source}
    restored = replace(settings, trim_cuts=tuple(c for c in settings.trim_cuts if c != cut),
                       trim_splits=tuple(sorted({*settings.trim_splits, *edges})))
    # Re-included frames join pieces as splits, so only indices after the cut move.
    added = len(TimingMap(restored, frame_count).pieces) - len(timing.pieces)
    after = next((i for i, (start, _) in enumerate(timing.pieces) if start >= cut[1]), len(timing.pieces)) - 1
    return _checked(replace(restored, transform_pieces=_shift_pieces(settings, after, added)), frame_count)


def clear_cuts(settings: RenderSettings) -> RenderSettings:
    """Re-include every cut and remove every split."""
    return replace(settings, trim_cuts=(), trim_splits=(),
                   transform_pieces=tuple(entry for entry in settings.transform_pieces if entry[0] == 0))


def normalize(settings: RenderSettings, frame_count: int | None) -> RenderSettings:
    """Fit cuts and splits to the current In..Out after a trim edit.

    Cuts are clipped and dropped outside the range, splits outside it or on a cut
    are dropped, and if no frame would remain kept every cut is dropped.
    ``frame_count`` None (offline source) leaves an open Out unclamped.
    """
    first = settings.trim_start
    last = settings.trim_end if settings.trim_end is not None else None if frame_count is None else frame_count - 1
    high = float("inf") if last is None else last + 1
    cuts = tuple((max(a, first), min(b, high)) for a, b in settings.trim_cuts if max(a, first) < min(b, high))
    if last is not None and sum(b - a for a, b in cuts) > last - first:
        cuts = ()
    splits = tuple(s for s in settings.trim_splits
                   if first < s < high and not any(a <= s <= b for a, b in cuts))
    pieces = settings.transform_pieces
    if frame_count is not None and pieces:
        count = len(TimingMap(replace(settings, trim_cuts=cuts, trim_splits=splits), frame_count).pieces)
        pieces = tuple(entry for entry in pieces if entry[0] < count)
    if (cuts, splits, pieces) == (settings.trim_cuts, settings.trim_splits, settings.transform_pieces):
        return settings
    return replace(settings, trim_cuts=cuts, trim_splits=splits, transform_pieces=pieces)


# -- trim at edit points ------------------------------------------------------
# Edit point 0 is the clip's In edge, n (= piece count) its Out edge, and b in
# 1..n-1 the gap [pieces[b-1][1], pieces[b][0]) between two pieces (empty: a split).
# Deltas are clamped to the nearest valid value so a drag stays smooth.

def edit_point_count(settings: RenderSettings, frame_count: int) -> int:
    return len(TimingMap(settings, frame_count).pieces) + 1


def _edit_point(timing: TimingMap, boundary, delta, inner: bool) -> tuple[tuple[int, int], ...]:
    pieces = timing.pieces
    if type(boundary) is not int or type(delta) is not int:
        raise ValueError("Edit point and delta must be integers.")
    if not (1 if inner else 0) <= boundary <= len(pieces) - (1 if inner else 0):
        raise ValueError(f"Edit point {boundary} is not {'between two pieces' if inner else 'part'} of the clip.")
    return pieces


def _regap(settings: RenderSettings, frame_count: int, old: tuple[int, int], new: tuple[int, int]) -> RenderSettings:
    """Replace one inner gap (cut, or split when empty) with another."""
    cuts_ = [c for c in settings.trim_cuts if c != old]
    splits = [s for s in settings.trim_splits if old[0] < old[1] or s != old[1]]
    if new[0] < new[1]:
        cuts_.append(new)
    else:
        splits.append(new[1])
    return _checked(replace(settings, trim_cuts=tuple(sorted(cuts_)), trim_splits=tuple(sorted(splits))), frame_count)


def ripple(settings: RenderSettings, frame_count: int, boundary: int, side: str, delta: int) -> RenderSettings:
    """Move one side of an edit point; the clip's length changes.

    ``side`` 'in' moves the start of the piece after the point, 'out' the end of the
    piece before it. Point 0 takes only 'in' (the clip's In), point n only 'out'.
    """
    timing = TimingMap(settings, frame_count)
    pieces = _edit_point(timing, boundary, delta, inner=False)
    n = len(pieces)
    if side not in ("in", "out") or (boundary == 0 and side != "in") or (boundary == n and side != "out"):
        raise ValueError(f"Edit point {boundary} has no '{side}' side.")
    if boundary == 0:
        first = min(max(pieces[0][0] + delta, 0), pieces[0][1] - 1)
        leading = tuple(c for c in settings.trim_cuts if c[1] > pieces[0][0])  # drop cuts before the first piece
        return _checked(normalize(replace(settings, trim_start=first, trim_cuts=leading), frame_count), frame_count)
    if boundary == n:
        last = min(max(pieces[-1][1] - 1 + delta, pieces[-1][0]), frame_count - 1)
        kept = tuple(c for c in settings.trim_cuts if c[0] < pieces[-1][1])  # drop cuts after the last piece
        moved = replace(settings, trim_end=None if last == frame_count - 1 else last, trim_cuts=kept)
        return _checked(normalize(moved, frame_count), frame_count)
    left, right = pieces[boundary - 1], pieces[boundary]
    e, s = left[1], right[0]
    if side == "out":
        new = (min(max(e + delta, left[0] + 1), s), s)
    else:
        new = (e, min(max(s + delta, e), right[1] - 1))
    return _regap(settings, frame_count, (e, s), new)


def roll(settings: RenderSettings, frame_count: int, boundary: int, delta: int) -> RenderSettings:
    """Shift an inner edit point's gap by ``delta`` frames; the clip's length is unchanged."""
    timing = TimingMap(settings, frame_count)
    pieces = _edit_point(timing, boundary, delta, inner=True)
    left, right = pieces[boundary - 1], pieces[boundary]
    e, s = left[1], right[0]
    d = min(max(delta, left[0] + 1 - e), right[1] - 1 - s)
    return _regap(settings, frame_count, (e, s), (e + d, s + d))


# -- slip and slide a whole piece ---------------------------------------------
# Both keep the clip's length. Pieces are numbered 0..n-1; deltas are clamped.

def _piece_index(pieces, piece, delta) -> None:
    if type(piece) is not int or type(delta) is not int:
        raise ValueError("Piece and delta must be integers.")
    if not 0 <= piece < len(pieces):
        raise ValueError(f"Piece {piece} is not part of the clip (it has {len(pieces)}).")


def _from_pieces(settings: RenderSettings, frame_count: int, pieces) -> RenderSettings:
    """Settings whose kept pieces are exactly ``pieces`` (In, Out, cuts and splits rebuilt)."""
    gaps = [(a[1], b[0]) for a, b in zip(pieces, pieces[1:])]
    last = pieces[-1][1] - 1
    return _checked(replace(settings, trim_start=pieces[0][0], trim_end=None if last == frame_count - 1 else last,
                            trim_cuts=tuple(g for g in gaps if g[0] < g[1]),
                            trim_splits=tuple(s for e, s in gaps if e == s)), frame_count)


def slip(settings: RenderSettings, frame_count: int, piece: int, delta: int) -> RenderSettings:
    """Show other source frames in a piece without moving it: [s,e) becomes [s+d,e+d).

    The gaps on either side (In/Out for the first/last piece) absorb the shift.
    """
    pieces = list(TimingMap(settings, frame_count).pieces)
    _piece_index(pieces, piece, delta)
    s, e = pieces[piece]
    low = (pieces[piece - 1][1] if piece else 0) - s
    high = (pieces[piece + 1][0] if piece < len(pieces) - 1 else frame_count) - e
    d = min(max(delta, low), high)
    if d == 0:
        return settings
    pieces[piece] = (s + d, e + d)
    return _from_pieces(settings, frame_count, pieces)


def slide(settings: RenderSettings, frame_count: int, piece: int, delta: int) -> RenderSettings:
    """Move a piece along the timeline: the previous piece's end and the next piece's start shift by d."""
    pieces = list(TimingMap(settings, frame_count).pieces)
    _piece_index(pieces, piece, delta)
    if piece == 0 or piece == len(pieces) - 1:
        raise ValueError("Slide needs pieces on both sides; split or cut the clip around this piece first.")
    (ps, pe), (s, e), (ns, ne) = pieces[piece - 1:piece + 2]
    d = min(max(delta, ps + 1 - pe, e - ns), s - pe, ne - 1 - ns)
    if d == 0:
        return settings
    pieces[piece - 1], pieces[piece + 1] = (ps, pe + d), (ns + d, ne)
    return _from_pieces(settings, frame_count, pieces)
