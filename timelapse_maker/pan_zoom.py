"""Pan & Zoom geometry in stored-raster pixels, independent of UI and decoding."""
from math import floor

from .framing import Rect, validate_crop_ratio


PAN_ZOOM_MOTIONS = ("linear", "ease_in_out")


def _rectangle(value, name):
    if value is None:
        return None
    if (not isinstance(value, (list, tuple)) or len(value) != 4
            or any(type(part) is not int for part in value)
            or min(value[:2]) < 0 or min(value[2:]) < 2
            or value[0] + value[2] > 32768 or value[1] + value[3] > 32768):
        raise ValueError(f"Pan & Zoom {name} must be a source-pixel rectangle within 32768 pixels.")
    return tuple(value)


def normalize_pan_zoom(enabled, start, end, motion):
    if type(enabled) is not bool:
        raise ValueError("Pan & Zoom enabled must be true or false.")
    if not isinstance(motion, str) or motion not in PAN_ZOOM_MOTIONS:
        raise ValueError("Pan & Zoom motion must be linear or ease_in_out.")
    start, end = _rectangle(start, "Start"), _rectangle(end, "End")
    if enabled and (start is None or end is None):
        raise ValueError("Enabled Pan & Zoom requires both Start and End rectangles.")
    if start is not None and end is not None:
        # Each box can independently round half a pixel from the eventual canvas ratio.
        error = abs(start[2] * end[3] - start[3] * end[2])
        if 2 * error > max(start[2:]) + max(end[2:]):
            raise ValueError("Pan & Zoom Start and End must share the same aspect ratio.")
    return start, end


def pan_zoom_domain(settings, source_size: tuple[int, int]) -> Rect:
    if (not isinstance(source_size, (list, tuple)) or len(source_size) != 2
            or any(type(value) is not int or not 2 <= value <= 32768 for value in source_size)):
        raise ValueError("Pan & Zoom requires valid source dimensions.")
    if settings.crop_enabled:
        rect = _rectangle((settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height), "crop")
        if rect[0] + rect[2] > source_size[0] or rect[1] + rect[3] > source_size[1]:
            raise ValueError("The crop extends beyond the Pan & Zoom source frame.")
        return rect
    return 0, 0, *source_size


def pan_zoom_canvas(settings, source_size: tuple[int, int]) -> tuple[int, int]:
    """The motion never changes the existing crop/source output canvas."""
    return pan_zoom_domain(settings, source_size)[2:]


def validate_pan_zoom(settings, source_size: tuple[int, int] | None = None) -> None:
    start, end = normalize_pan_zoom(settings.pan_zoom_enabled, settings.pan_zoom_start,
                                    settings.pan_zoom_end, settings.pan_zoom_motion)
    if not settings.pan_zoom_enabled:
        return
    if source_size is not None:
        domain = pan_zoom_domain(settings, source_size)
    elif settings.crop_enabled:
        domain = _rectangle((settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height), "crop")
    else:
        return  # Offline model edits cannot discover source dimensions.
    x, y, width, height = domain
    for name, rect in (("Start", start), ("End", end)):
        if rect[0] < x or rect[1] < y or rect[0] + rect[2] > x + width or rect[1] + rect[3] > y + height:
            raise ValueError(f"Pan & Zoom {name} extends beyond the effective crop/source frame.")
        try:
            validate_crop_ratio(True, rect[2], rect[3], (width, height))
        except ValueError as error:
            raise ValueError(f"Pan & Zoom {name} must match the effective crop/source aspect ratio.") from error


def pan_zoom_rect(settings, output_index: int, moving_frames: int) -> Rect | None:
    """Interpolate edges on the output clock; one moving frame and end holds use End."""
    if type(output_index) is not int or output_index < 0 or type(moving_frames) is not int or moving_frames < 1:
        raise ValueError("Pan & Zoom requires a non-negative output index and positive moving frame count.")
    start, end = normalize_pan_zoom(settings.pan_zoom_enabled, settings.pan_zoom_start,
                                    settings.pan_zoom_end, settings.pan_zoom_motion)
    if not settings.pan_zoom_enabled:
        return None
    t = min(output_index / (moving_frames - 1), 1.0) if moving_frames > 1 else 1.0
    if settings.pan_zoom_motion == "ease_in_out":
        t = t * t * (3 - 2 * t)
    start_edges = start[0], start[1], start[0] + start[2], start[1] + start[3]
    end_edges = end[0], end[1], end[0] + end[2], end[1] + end[3]
    left, top, right, bottom = (floor(a + (b - a) * t + .5) for a, b in zip(start_edges, end_edges))
    return left, top, right - left, bottom - top
