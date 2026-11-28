"""Crop gestures in original image pixels. Screen scaling never enters a project file."""

Rect = tuple[int, int, int, int]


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
              bounds: tuple[int, int]) -> Rect:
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
