"""Transient viewer geometry; projects always retain stored-source coordinates."""
from dataclasses import dataclass
import math

from .framing import fit_image


@dataclass
class Viewport:
    scale: float = 0.0  # Zero follows Fit when the window changes size.
    center_x: float = .5
    center_y: float = .5

    def transform(self, width, height, image_width, image_height, *, top=False):
        x, y, fitted = fit_image(width, height, image_width, image_height)
        if not self.scale:
            return x, 0 if top else y, fitted
        scale = self.scale
        x = min(0, max(width - image_width * scale, width / 2 - self.center_x * image_width * scale)) if image_width * scale > width else x
        y = min(0, max(height - image_height * scale, height / 2 - self.center_y * image_height * scale)) if image_height * scale > height else (height - image_height * scale) / 2
        if image_width * scale <= width:
            x = (width - image_width * scale) / 2
        return x, y, scale

    def zoom(self, factor, width, height, image_width, image_height):
        x, y, scale = self.transform(width, height, image_width, image_height)
        self.center_x = (width / 2 - x) / scale / image_width
        self.center_y = (height / 2 - y) / scale / image_height
        fitted = min(width / image_width, height / image_height)
        self.scale = min(max(8, fitted), max(min(fitted, 1 / 16), scale * factor))
        if math.isclose(self.scale, fitted):
            self.scale = 0

    def pan(self, dx, dy, width, height, image_width, image_height):
        x, y, scale = self.transform(width, height, image_width, image_height)
        self.center_x = (width / 2 - x - dx) / scale / image_width
        self.center_y = (height / 2 - y - dy) / scale / image_height


def visible_tiles(width, height, image_width, image_height, transform, limit=1152):
    """At source scale or larger, cover the viewport with at most four bounded tiles."""
    x, y, scale = transform
    if scale < 1 or width <= 0 or height <= 0:
        return ()
    left, top = max(0, math.floor(-x / scale)), max(0, math.floor(-y / scale))
    right, bottom = min(image_width, math.ceil((width - x) / scale)), min(image_height, math.ceil((height - y) / scale))
    if right - left < 2 or bottom - top < 2:
        return ()
    columns, rows = math.ceil((right - left) / limit), math.ceil((bottom - top) / limit)
    if columns * rows > 4:
        return ()
    # Equal partitions avoid a final one-pixel crop, which the worker cannot encode.
    xs = [left + (right - left) * i // columns for i in range(columns + 1)]
    ys = [top + (bottom - top) * i // rows for i in range(rows + 1)]
    return tuple((a, c, b - a, d - c) for c, d in zip(ys, ys[1:]) for a, b in zip(xs, xs[1:]))
