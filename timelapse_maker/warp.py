"""Pinned smooth Warp field on the corrected full-source canvas; no image I/O."""
from dataclasses import dataclass
import math

MAX_POINTS = 256
MAX_CONTRACTION = .5
INVERSE_ITERATIONS = 48
INVERSE_TOLERANCE = 1e-7
KERNEL_GRADIENT_MAX = 96 / (25 * math.sqrt(5))


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def normalize_warp(settings):
    if type(settings.warp_enabled) is not bool:
        raise ValueError("Warp enabled must be true or false.")
    for name in ('warp_columns', 'warp_rows'):
        value = getattr(settings, name)
        if type(value) is not int or not 2 <= value <= 16:
            raise ValueError("Warp columns and rows must be integers from 2 to 16 cells.")
    for name in ('warp_influence', 'warp_diffusion'):
        value = getattr(settings, name)
        if not _number(value) or not 0 <= value <= 1:
            raise ValueError("Warp influence and diffusion must be finite numbers from 0 to 1.")
    points = settings.warp_points
    if not isinstance(points, (tuple, list)) or len(points) > MAX_POINTS:
        raise ValueError(f"Warp points must contain at most {MAX_POINTS} edited anchors.")
    seen, normalized = set(), []
    for point in points:
        if (not isinstance(point, (tuple, list)) or len(point) != 4
                or any(not _number(value) for value in point)):
            raise ValueError("Each Warp point requires four finite normalized coordinates: u, v, dx, dy.")
        u, v, dx, dy = map(float, point)
        if not (0 < u < 1 and 0 < v < 1 and -.5 <= dx <= .5 and -.5 <= dy <= .5):
            raise ValueError("Warp anchors must be inside the canvas and offsets must be between -0.5 and 0.5.")
        if (u, v) in seen:
            raise ValueError("Warp anchor coordinates must be unique.")
        seen.add((u, v))
        if dx or dy:
            normalized.append((u, v, dx, dy))
    return tuple(normalized)


def _point(x, y):
    if not _number(x) or not _number(y):
        raise ValueError("Warp evaluation requires finite pixel coordinates.")


@dataclass(frozen=True)
class WarpField:
    size: tuple[int, int]
    points: tuple[tuple[float, float, float, float], ...]
    anchors: tuple[tuple[float, ...], ...]
    contraction: float

    def displacement(self, x, y):
        _point(x, y)
        if x <= 0 or y <= 0 or x >= self.size[0] or y >= self.size[1]:
            return 0., 0.
        dx = dy = 0.
        for ax, ay, vx, vy, left, right, up, down in self.anchors:
            u, v = (x-ax)/(left if x < ax else right), (y-ay)/(up if y < ay else down)
            fade = 1-u*u-v*v
            if fade > 0:
                weight = fade * fade * fade
                dx += weight * vx
                dy += weight * vy
        return dx, dy

    def evaluate(self, x, y):
        """Return displacement and full forward Jacobian, in source pixel units."""
        _point(x, y)
        if x <= 0 or y <= 0 or x >= self.size[0] or y >= self.size[1]:
            return 0., 0., 1., 0., 0., 1.
        dx = dy = j01 = j10 = 0.
        j00 = j11 = 1.
        for ax, ay, vx, vy, left, right, up, down in self.anchors:
            rx, ry = left if x < ax else right, up if y < ay else down
            u, v = (x-ax)/rx, (y-ay)/ry
            fade = 1-u*u-v*v
            if fade > 0:
                weight = fade * fade * fade
                gx, gy = -6*u*fade*fade, -6*v*fade*fade
                dx += weight * vx; dy += weight * vy
                j00 += (vx/rx)*gx; j01 += (vx/ry)*gy
                j10 += (vy/rx)*gx; j11 += (vy/ry)*gy
        return dx, dy, j00, j01, j10, j11

    def map_point(self, x, y):
        dx, dy = self.displacement(x, y)
        return x+dx, y+dy

    def jacobian(self, x, y):
        return self.evaluate(x, y)[2:]

    def inverse(self, x, y):
        _point(x, y)
        px, py = x, y
        for _ in range(INVERSE_ITERATIONS):
            dx, dy = self.displacement(px, py)
            rx, ry = px+dx-x, py+dy-y
            if math.hypot(rx, ry) <= INVERSE_TOLERANCE:
                return px, py
            px, py = x-dx, y-dy
        raise ValueError("Warp inverse did not converge within the bounded iteration limit.")


def compile_warp(settings, size):
    points = normalize_warp(settings)
    if (not isinstance(size, (tuple, list)) or len(size) != 2
            or any(type(value) is not int or not 2 <= value <= 32768 for value in size)):
        raise ValueError("Warp requires supported source dimensions.")
    if getattr(settings, 'crop_enabled', False):
        from .pan_zoom import pan_zoom_domain
        size = pan_zoom_domain(settings, size)[2:]
    width, height = size
    if not settings.warp_enabled or not settings.warp_influence or not points:
        return WarpField(tuple(size), points, (), 0.)
    radius = min(size) * (.15 + .85 * settings.warp_diffusion)
    anchors = []
    contraction = 0.
    for u, v, dx, dy in points:
        x, y = u*width, v*height
        left, right = min(radius, x), min(radius, width-x)
        up, down = min(radius, y), min(radius, height-y)
        vx, vy = dx*width*settings.warp_influence, dy*height*settings.warp_influence
        minimum = min(left, right, up, down)
        if minimum <= 0:
            raise ValueError("Warp anchor is too close to the canvas boundary for stable evaluation.")
        contraction += math.hypot(vx, vy) * KERNEL_GRADIENT_MAX / minimum
        anchors.append((x,y,vx,vy,left,right,up,down))
    # The sum bounds the operator norm everywhere, including between mesh vertices.
    if not math.isfinite(contraction) or contraction > MAX_CONTRACTION:
        raise ValueError("Warp strength exceeds the no-fold contraction bound; reduce Influence or point movement, or increase Diffusion.")
    return WarpField(tuple(size), points, tuple(anchors), contraction)


def validate_warp(settings, size=None):
    if size is None:
        normalize_warp(settings)  # Offline edits cannot determine the pixel-radius aspect dependence.
    else:
        compile_warp(settings, size)
