"""Transform geometry: Position, Zoom, Rotation and Flip after Level, fixed per clip or per piece.

Matrices are forward 3x3 row-major maps from raw source pixels to the corrected
canvas, as in straighten.py (see docs/TRANSFORM.md).
"""
from __future__ import annotations

import math
from typing import NamedTuple

from .straighten import IDENTITY, _finite_number, _multiply, _no_pole, _project, fill_zoom, inverse_matrix, rotation_matrix


class TransformValues(NamedTuple):
    x: float = 0.
    y: float = 0.
    zoom_x: float = 1.
    zoom_y: float = 1.
    rotation: float = 0.
    flip_horizontal: bool = False
    flip_vertical: bool = False
    fill: bool = False


NEUTRAL = TransformValues()
_RANGES = {'x': (-2, 2), 'y': (-2, 2), 'zoom_x': (.05, 20), 'zoom_y': (.05, 20), 'rotation': (-360, 360)}
_LABELS = {'x': 'Position X', 'y': 'Position Y', 'zoom_x': 'Zoom X', 'zoom_y': 'Zoom Y', 'rotation': 'Rotation',
           'flip_horizontal': 'Flip horizontal', 'flip_vertical': 'Flip vertical', 'fill': 'Zoom to fill'}


def checked_values(values) -> TransformValues:
    """Validate one full set of values (a TransformValues or an 8-item sequence)."""
    if not isinstance(values, (tuple, list)) or len(values) != 8:
        raise ValueError("Transform values need x, y, zoom_x, zoom_y, rotation, flip_horizontal, flip_vertical and fill.")
    result = []
    for name, value in zip(TransformValues._fields, values):
        if name in _RANGES:
            low, high = _RANGES[name]
            if not _finite_number(value) or not low <= value <= high:
                raise ValueError(f"Transform {_LABELS[name]} must be a finite number from {low:g} to {high:g}.")
            value = float(value)
        elif type(value) is not bool:
            raise ValueError(f"Transform {_LABELS[name]} must be true or false.")
        result.append(value)
    return TransformValues(*result)


def _pair(value, label):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"Transform {label} must be a pair of numbers.")
    return tuple(value)


def normalize_transform(settings) -> dict:
    """Validated, canonical Transform fields (tuples and floats) for RenderSettings and the Transform group."""
    if type(settings.transform_enabled) is not bool:
        raise ValueError("Transform enabled must be true or false.")
    values = checked_values((*_pair(settings.transform_position, 'position'), *_pair(settings.transform_zoom, 'zoom'),
                             settings.transform_rotation, settings.transform_flip_horizontal,
                             settings.transform_flip_vertical, settings.transform_fill))
    pieces = settings.transform_pieces
    if not isinstance(pieces, (tuple, list)) or len(pieces) > 10000:
        raise ValueError("Transform piece overrides must be a list of at most 10,000 entries.")
    normalized, previous = [], -1
    for entry in pieces:
        if not isinstance(entry, (tuple, list)) or len(entry) != 9:
            raise ValueError("Each Transform piece override needs a piece index and eight values.")
        index = entry[0]
        if type(index) is not int or index <= previous:
            raise ValueError("Transform piece overrides must have sorted, unique, non-negative piece indices.")
        previous = index
        normalized.append((index, *checked_values(entry[1:])))
    return {'transform_position': values[:2], 'transform_zoom': values[2:4], 'transform_rotation': values.rotation,
            'transform_pieces': tuple(normalized)}


def transform_values(settings, piece=None) -> TransformValues:
    """The clip's values, or ``piece``'s override when it has one."""
    if piece is not None:
        for entry in settings.transform_pieces:
            if entry[0] == piece:
                return TransformValues(*entry[1:])
    return TransformValues(*settings.transform_position, *settings.transform_zoom, settings.transform_rotation,
                           settings.transform_flip_horizontal, settings.transform_flip_vertical, settings.transform_fill)


def with_piece(settings, piece: int, values) -> tuple:
    """``transform_pieces`` with ``piece`` overridden (``values`` None removes the override)."""
    entries = {entry[0]: entry for entry in settings.transform_pieces}
    if values is None:
        entries.pop(piece, None)
    else:
        entries[piece] = (piece, *checked_values(values))
    return tuple(entries[index] for index in sorted(entries))


def _domain(settings, size):
    from .pan_zoom import pan_zoom_domain
    return pan_zoom_domain(settings, size)


def transform_matrix(settings, size, piece=None) -> tuple:
    """T alone: identity when the Transform is off or neutral."""
    domain = _domain(settings, size)
    if not settings.transform_enabled:
        return IDENTITY
    values = transform_values(settings, piece)
    if values == NEUTRAL:
        return IDENTITY
    ox, oy, width, height = domain
    cx, cy = ox + width / 2, oy + height / 2
    fill = fill_zoom(rotation_matrix(values.rotation, width / 2, height / 2), width, height) if values.fill else 1.
    c, s = math.cos(math.radians(values.rotation)), math.sin(math.radians(values.rotation))
    fx, fy = -1. if values.flip_horizontal else 1., -1. if values.flip_vertical else 1.
    sx, sy = values.zoom_x * fill, values.zoom_y * fill
    # Flip · Rotate · Scale, about the domain centre, then moved by the Position.
    a, b, d, e = fx*c*sx, -fx*s*sy, fy*s*sx, fy*c*sy
    matrix = (a, b, cx + values.x*width - a*cx - b*cy, d, e, cy + values.y*height - d*cx - e*cy, 0., 0., 1.)
    if max(abs(p - q) for p, q in zip(matrix, IDENTITY)) < 1e-12:
        return IDENTITY
    return matrix


def geometry_matrix(settings, size, piece=None) -> tuple:
    """The full geometry: T · straighten_matrix."""
    from .straighten import straighten_matrix
    level = straighten_matrix(settings, size)
    transform = transform_matrix(settings, size, piece)
    if transform == IDENTITY:
        return level
    matrix = _multiply(transform, level)
    ox, oy, width, height = _domain(settings, size)
    _no_pole(inverse_matrix(matrix), ((ox, oy), (ox+width, oy), (ox+width, oy+height), (ox, oy+height)))
    return matrix


def piece_ticks(settings, frame_count) -> tuple:
    """(first output tick, piece index) for each piece, as the timeline places its sections."""
    from .engine import TimingMap
    timing = TimingMap(settings, frame_count)
    return tuple((0 if index == 0 else timing.source_tick(timing.kept_position(start)), index)
                 for index, (start, _) in enumerate(timing.pieces))


def uniform(settings) -> bool:
    """True when no piece override differs from the clip, so one matrix serves every frame."""
    if not settings.transform_enabled:
        return True
    clip = transform_values(settings)
    return all(TransformValues(*entry[1:]) == clip for entry in settings.transform_pieces)


def _covered(settings, size, piece) -> bool:
    ox, oy, width, height = _domain(settings, size)
    inverse = inverse_matrix(geometry_matrix(settings, size, piece))
    tolerance = 1e-6 * max(width, height)
    for corner in ((ox, oy), (ox+width, oy), (ox+width, oy+height), (ox, oy+height)):
        x, y = _project(inverse, corner)
        if not (ox - tolerance <= x <= ox + width + tolerance and oy - tolerance <= y <= oy + height + tolerance):
            return False
    return True


def geometry_border(settings, size) -> str:
    """'black' while an active Transform leaves canvas uncovered (any piece); otherwise Level's rule."""
    pieces = (None, *(entry[0] for entry in settings.transform_pieces)) if settings.transform_enabled else ()
    if any(transform_matrix(settings, size, piece) != IDENTITY for piece in pieces):
        if not all(_covered(settings, size, piece) for piece in pieces):
            return 'black'
    return 'clamp' if not settings.straighten_enabled or settings.straighten_auto_fill else 'black'
