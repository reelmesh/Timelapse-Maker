"""Crop gestures in original image pixels. Screen scaling never enters a project file."""

from math import gcd

Rect = tuple[int, int, int, int]
Ratio = tuple[int, int]


def normalize_ratio(value) -> Ratio | None:
    """Ratios are reduced positive integer pairs; null means free framing."""
    if value is None:
        return None
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or any(type(part) is not int or not 1 <= part <= 32768 for part in value)):
        raise ValueError("Crop ratio must be null or two integers from 1 to 32768.")
    divisor = gcd(*value)
    return value[0] // divisor, value[1] // divisor


def validate_crop_ratio(enabled, width, height, ratio) -> Ratio | None:
    ratio = normalize_ratio(ratio)
    if ratio is None:
        return None
    for value in (width, height):
        if value is not None and (type(value) is not int or value < 2):
            raise ValueError("Locked crop dimensions must be integers of at least 2 pixels.")
    if width is None or height is None:
        if enabled:
            raise ValueError("An enabled ratio-locked crop requires explicit width and height.")
    elif 2 * abs(width * ratio[1] - height * ratio[0]) > max(ratio):
        raise ValueError("Crop dimensions do not match the locked ratio to the nearest pixel.")
    return ratio


def _rounded(numerator: int, denominator: int) -> int:
    return (2 * numerator + denominator) // (2 * denominator)


def _ratio_size(axis: str, value: int, ratio: Ratio) -> tuple[int, int]:
    rw, rh = ratio
    return (value, _rounded(value * rh, rw)) if axis == "width" else (_rounded(value * rw, rh), value)


def fit_ratio(rect: Rect | None, bounds: tuple[int, int], ratio: Ratio | None) -> Rect:
    """Largest centered crop inside rect (or bounds), rounded to source pixels."""
    ratio = normalize_ratio(ratio)
    x, y, width, height = rect if rect is not None else (0, 0, *bounds)
    if (any(type(v) is not int for v in (x, y, width, height, *bounds))
            or min(x, y) < 0 or min(width, height) < 2
            or x + width > bounds[0] or y + height > bounds[1]):
        raise ValueError("Crop rectangle must fit within the source bounds.")
    if ratio is None:
        return x, y, width, height
    rw, rh = ratio
    axis, value = ("width", width) if width * rh <= height * rw else ("height", height)
    fitted_width, fitted_height = _ratio_size(axis, value, ratio)
    if min(fitted_width, fitted_height) < 2:
        raise ValueError("The crop ratio cannot fit within these bounds.")
    return x + (width - fitted_width) // 2, y + (height - fitted_height) // 2, fitted_width, fitted_height


def resize_rect(rect: Rect, bounds: tuple[int, int] | None, axis: str, value: int,
                ratio: Ratio | None = None) -> Rect:
    """Resize a numeric dimension at the top-left; None bounds supports offline edits."""
    if axis not in {"width", "height"} or type(value) is not int or value < 2:
        raise ValueError("Crop size must name width or height and an integer of at least 2.")
    ratio = normalize_ratio(ratio)
    x, y, width, height = rect
    if ratio is None:
        width, height = (value, height) if axis == "width" else (width, value)
    else:
        width, height = _ratio_size(axis, value, ratio)
    if min(width, height) < 2:
        raise ValueError("The crop ratio requires both dimensions to be at least 2 pixels.")
    if bounds is not None:
        available = bounds[0] - x, bounds[1] - y
        if min(x, y) < 0 or min(available) < 2:
            raise ValueError("Crop origin must be within the source bounds.")
        if width > available[0] or height > available[1]:
            _, _, width, height = fit_ratio(None, (min(width, available[0]), min(height, available[1])), ratio)
    return x, y, width, height


def _drag_size(axis: str, value: int, available: tuple[int, int], ratio: Ratio) -> tuple[int, int]:
    rw, rh = ratio
    numerator, denominator = (rw, rh) if axis == "width" else (rh, rw)
    minimum = max(2, (3 * numerator + 2 * denominator - 1) // (2 * denominator))
    return resize_rect((0, 0, 2, 2), available, axis, max(minimum, value), ratio)[2:]


def _locked_drag(mode: str, rect: Rect | None, start: tuple[int, int], end: tuple[int, int],
                 bounds: tuple[int, int], ratio: Ratio) -> Rect:
    bw, bh = bounds
    dx, dy = end[0] - start[0], end[1] - start[1]
    if mode == "draw" or rect is None:
        ax, ay = max(0, min(bw, start[0])), max(0, min(bh, start[1]))
        sx, sy = (-1 if dx < 0 else 1), (-1 if dy < 0 else 1)
        if (bw - ax if sx > 0 else ax) < 2:
            sx = -sx
        if (bh - ay if sy > 0 else ay) < 2:
            sy = -sy
        axis, value = ("width", abs(dx)) if abs(dx) * ratio[1] >= abs(dy) * ratio[0] else ("height", abs(dy))
        width, height = _drag_size(axis, value, (bw - ax if sx > 0 else ax, bh - ay if sy > 0 else ay), ratio)
        return ax - width if sx < 0 else ax, ay - height if sy < 0 else ay, width, height
    x, y, width, height = rect
    if mode == "move":
        return max(0, min(bw - width, x + dx)), max(0, min(bh - height, y + dy)), width, height
    horizontal, vertical = ("w" in mode or "e" in mode), ("n" in mode or "s" in mode)
    sx, sy = (-1 if "w" in mode else 1), (-1 if "n" in mode else 1)
    ax, ay = (x + width if sx < 0 else x), (y + height if sy < 0 else y)
    cx2, cy2 = 2 * x + width, 2 * y + height
    available = (bw - ax if sx > 0 else ax, bh - ay if sy > 0 else ay)
    if horizontal and vertical:
        axis = "width" if abs(dx) * ratio[1] >= abs(dy) * ratio[0] else "height"
    elif horizontal:
        axis = "width"
        available = available[0], min(cy2, 2 * bh - cy2)
    elif vertical:
        axis = "height"
        available = min(cx2, 2 * bw - cx2), available[1]
    else:
        raise ValueError("Unknown crop drag handle.")
    value = width + sx * dx if axis == "width" else height + sy * dy
    width, height = _drag_size(axis, value, available, ratio)
    x = (ax - width if sx < 0 else ax) if horizontal else (cx2 - width) // 2
    y = (ay - height if sy < 0 else ay) if vertical else (cy2 - height) // 2
    return x, y, width, height


def fit_image(width: int, height: int, image_width: int, image_height: int) -> tuple[float, float, float]:
    scale = min(width / image_width, height / image_height)
    return (width - image_width * scale) / 2, (height - image_height * scale) / 2, scale


def hit_test(rect: Rect | None, x: float, y: float, tolerance: float) -> str:
    if rect is None:
        return "draw"
    left, top, width, height = rect
    right, bottom = left + width, top + height
    if not (left - tolerance <= x <= right + tolerance and top - tolerance <= y <= bottom + tolerance):
        return "draw"
    horizontal = min(("w", "e"), key=lambda side: abs(x - (left if side == "w" else right)))
    vertical = min(("n", "s"), key=lambda side: abs(y - (top if side == "n" else bottom)))
    edges = horizontal if min(abs(x - left), abs(x - right)) <= tolerance else ""
    if min(abs(y - top), abs(y - bottom)) <= tolerance:
        edges += vertical
    return edges or "move"


def drag_rect(mode: str, rect: Rect | None, start: tuple[int, int], end: tuple[int, int],
              bounds: tuple[int, int], ratio: Ratio | None = None) -> Rect:
    ratio = normalize_ratio(ratio)
    if ratio is not None:
        return _locked_drag(mode, rect, start, end, bounds, ratio)
    w, h = bounds
    x, y = start
    dx, dy = end[0] - x, end[1] - y
    if mode == "draw" or rect is None:
        x2, y2 = max(0, min(w, end[0])), max(0, min(h, end[1]))
        left, top = min(x, x2, w - 2), min(y, y2, h - 2)
        return left, top, max(2, abs(x2 - x)), max(2, abs(y2 - y))
    left, top, width, height = rect
    right, bottom = left + width, top + height
    if mode == "move":
        return max(0, min(w - width, left + dx)), max(0, min(h - height, top + dy)), width, height
    if "w" in mode:
        left = max(0, min(right - 2, left + dx))
    if "e" in mode:
        right = max(left + 2, min(w, right + dx))
    if "n" in mode:
        top = max(0, min(bottom - 2, top + dy))
    if "s" in mode:
        bottom = max(top + 2, min(h, bottom + dy))
    return left, top, right - left, bottom - top
