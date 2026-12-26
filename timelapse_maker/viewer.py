"""Transient viewer geometry; projects always retain stored-source coordinates."""
from dataclasses import dataclass
import math

from .framing import fit_image


def result_viewer(window):
    """The same output is shown in three widgets. Timing reuses the source widget."""
    if window.tabs['Export'].get_active():
        return window.export_preview
    if window.tool_settings.mode:
        return window.tool_settings._area()
    if window.tabs['Timing'].get_active() and not window._deflicker_visible():
        return window.preview_area
    return window.output_area


def viewport(window, area, *, create=False):
    """Keep the output centre and zoom across pages without overwriting the source view."""
    key = window.output_area if area is result_viewer(window) else area
    if key in window._viewports:
        return window._viewports[key]
    # Layout reset can clear transient geometry while the quality choice is still active.
    view = Viewport(scale=1 if key is window.output_area and window.proof.quality == '1:1' else 0)
    if create:
        window._viewports[key] = view
    return view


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
        def origin(extent, pixels, center):
            if pixels <= extent:
                return (extent - pixels) / 2
            return min(0, max(extent - pixels, extent / 2 - center * pixels))
        x = origin(width, image_width * scale, self.center_x)
        y = origin(height, image_height * scale, self.center_y)
        # Half-pixel placement on odd-width viewers blends adjacent details at actual size.
        if scale >= 1 and float(scale).is_integer():
            return round(x), round(y), scale
        return x, y, scale

    def zoom(self, factor, width, height, image_width, image_height):
        if width <= 0 or height <= 0:
            return  # A page switch can briefly leave a visible widget without an allocation.
        x, y, scale = self.transform(width, height, image_width, image_height)
        self.center_x = (width / 2 - x) / scale / image_width
        self.center_y = (height / 2 - y) / scale / image_height
        fitted = min(width / image_width, height / image_height)
        self.scale = min(max(8, fitted), max(min(fitted, 1 / 16), scale * factor))
        if math.isclose(self.scale, fitted):
            self.scale = 0

    def pan(self, dx, dy, width, height, image_width, image_height):
        """Return whether the visible region moved. Keep fractional pointer travel between events."""
        if not self.scale or width <= 0 or height <= 0:
            return False
        def move(extent, pixels, center, delta):
            if not delta or pixels <= extent:
                return center
            edge = extent / (2 * pixels)
            center = max(edge, min(1 - edge, center))
            return max(edge, min(1 - edge, center - delta / pixels))
        old = self.transform(width, height, image_width, image_height)
        self.center_x = move(width, image_width * self.scale, self.center_x, dx)
        self.center_y = move(height, image_height * self.scale, self.center_y, dy)
        return old != self.transform(width, height, image_width, image_height)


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
