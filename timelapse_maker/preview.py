"""Bounded native frame inspection using the same timing, crop and exposure edits."""
from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path
import re
import struct
import tempfile
import zlib

from .preferences import freeze_runtime_preferences
from .deflicker import ExposureSession, with_exposure
from .engine import TimingMap, crop_filter, render_settings_from_dict, scale_filter
from .native import (cleanup_arguments, denoise_active, denoise_window, exposure_correcting, pan_zoom_arguments,
                     stabilize_active, still_preview_command, straighten_arguments)
from .stabilize import StabilizeSession, stabilize_offset_arguments
from .playback import DECODE_LOCK
from .project import SequenceRef


# RGB48 at 1152² leaves room for PNG framing under the 8 MiB transport bound.
MAX_PREVIEW_SIZE = 1152
MAX_IMAGE_BYTES = 8 * 1024**2


def validate_region(region):
    if (not isinstance(region, (list, tuple)) or len(region) != 4
            or any(type(value) is not int for value in region)
            or min(region[:2]) < 0 or not all(2 <= value <= MAX_PREVIEW_SIZE for value in region[2:])):
        raise ValueError("Inspection region must be [x, y, width, height] with non-negative coordinates and dimensions from 2 to 1152.")
    return tuple(region)


def preview_region_command(source, destination, region):
    """Inspect bounded stored-source pixels without downsampling or changing edits."""
    x, y, width, height = validate_region(region)
    command = still_preview_command(source, destination, MAX_PREVIEW_SIZE)
    filters = f"crop={width}:{height}:{x}:{y}:exact=1,format=rgb48be"
    for flag, value in (("--filter", filters), ("--gpu-filter", filters),
                        ("--crop-x", x), ("--crop-y", y),
                        ("--crop-width", width), ("--crop-height", height)):
        command[command.index(flag) + 1] = str(value)
    return command


def _read_png(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Preview exceeds the 8 MiB image result limit.")
    if (len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[8:16] != b"\0\0\0\rIHDR"
            or zlib.crc32(data[12:29]) != struct.unpack(">I", data[29:33])[0]):
        raise ValueError("Preview worker did not produce a valid PNG header.")
    width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if (not 2 <= width <= MAX_PREVIEW_SIZE or not 2 <= height <= MAX_PREVIEW_SIZE
            or (depth, color, compression, filtering, interlace) != (16, 2, 0, 0, 0)):
        raise ValueError("Preview worker exceeded the RGB48 image size/format limit.")
    return data, width, height


@freeze_runtime_preferences
def frame_preview(project, sequence, cache_root, runner, *, output_frame=0, view="output", region=None, status=None, log=None, source_index=None):
    """Return (metadata, PNG bytes); the private native artifacts are always removed."""
    if view not in {"source", "output"}:
        raise ValueError("Preview view must be source or output.")
    if region is not None:
        region = validate_region(region)
        if view != "source":
            raise ValueError("Full-resolution region inspection requires the source view.")
    settings = project.settings_for(SequenceRef.of(sequence))
    render_settings_from_dict(asdict(settings))
    timing = TimingMap(settings, sequence.frame_count)
    sampled_source = timing.source_index(output_frame)
    if source_index is None:
        source_index = sampled_source
    elif type(source_index) is not int or not settings.trim_start <= source_index <= timing.last_source:
        raise ValueError("Preview source override must be an included source frame.")
    elif view == "output" and timing.kept_position(source_index) is None:
        # Cut frames stay inspectable in the source view but never appear in the output.
        raise ValueError("Preview source override is cut from the output.")
    source = sequence.frames[source_index]
    if not source.is_file():
        raise ValueError(f"Source frame is missing: {source}")
    if runner._cancelled.is_set():
        raise ValueError("Preview cancelled.")
    root = Path(cache_root)
    root.mkdir(parents=True, exist_ok=True)
    source_size = None
    last_log = ""

    def report(phase, frame=0, total=1):
        if status:
            status(phase, 1, 1, source.name, frame, total)

    def receive_log(text):
        nonlocal source_size, last_log
        match = re.search(r"source_size=(\d+)x(\d+)", text)
        if match:
            source_size = tuple(map(int, match.groups()))
        last_log = text[-2048:]
        if log:
            log(text)

    with tempfile.TemporaryDirectory(prefix="frame-", dir=root) as directory:
        destination = Path(directory) / "frame.png"
        exposure, stabilize = ExposureSession(), StabilizeSession()
        try:
            command = (preview_region_command(source, destination, region) if region is not None
                       else still_preview_command(source, destination, MAX_PREVIEW_SIZE))
            if view == "output":
                analyzing = lambda frame, total: report("Analyzing", frame, total)
                stabilizing = stabilize_active(settings)
                if stabilizing:
                    report("Analyzing", 0, timing.last_source - settings.trim_start + 1)
                    stabilize.prepare(sequence, settings, Path(directory) / "motion", runner, analyzing)
                    stabilize.verify(runner)
                filters = [crop_filter(settings), scale_filter(settings), command[command.index("--filter") + 1]]
                command[command.index("--filter") + 1] = ",".join(part for part in filters if part)
                geometry_arguments = straighten_arguments(
                    settings, source, frame_count=sequence.frame_count, output_frame=output_frame,
                    stabilize_zoom=(stabilize.zoom if settings.stabilize_fill else 1.) if stabilizing else None) if (
                    getattr(settings, 'straighten_enabled', False) or getattr(settings, 'transform_enabled', False)
                    or getattr(settings, 'warp_enabled', False) or getattr(settings, 'lens_profile', None) is not None
                    or getattr(settings, 'lens_manual_enabled', False) or stabilizing) else []
                if settings.pan_zoom_enabled or geometry_arguments:
                    from .pan_zoom import validate_pan_zoom
                    validate_pan_zoom(settings)
                    command[command.index('--filter') + 1] = 'format=gbrp16le'
                    command[command.index('--gpu-filter') + 1] = ','.join(part for part in filters[1:] if part)
                    if settings.pan_zoom_enabled:
                        command += pan_zoom_arguments(settings, timing.moving_frames, output_frame=output_frame)
                    command += geometry_arguments
                if stabilizing:
                    command += stabilize_offset_arguments(stabilize, source)
                if settings.crop_enabled:
                    for flag, value in (("--crop-x", settings.crop_x), ("--crop-y", settings.crop_y),
                                        ("--crop-width", settings.crop_width), ("--crop-height", settings.crop_height)):
                        command[command.index(flag) + 1] = str(value)
                first = source_index
                if denoise_active(settings):
                    # Decode the clipped neighbour window; --denoise-centre selects the shown frame.
                    first, count, _ = denoise_window(settings, sequence.frame_count, source_index)
                    window = replace(sequence, first_number=sequence.first_number + first,
                                     frames=sequence.frames[first:first + count])
                    for flag, value in (("--input", str(window.pattern)), ("--start", window.start_number),
                                        ("--frames", str(count))):
                        command[command.index(flag) + 1] = value
                command += cleanup_arguments(settings, sequence.frame_count, source_index=source_index)
                if exposure_correcting(settings):
                    report("Analyzing", 0, timing.last_source - settings.trim_start + 1)
                    exposure.prepare(sequence, settings, Path(directory) / "analysis", runner, analyzing)
                    exposure.verify(runner)
                    offset = exposure.index_of(source)
                    if offset is None:
                        raise ValueError("Preview frame is outside its exposure analysis.")
                    command = with_exposure(command, exposure.curve, start=offset - (source_index - first))
            report("Previewing")
            with DECODE_LOCK:
                code = runner.run(command, 1, lambda frame, total: report("Previewing", frame, total), receive_log)
            if code or runner._cancelled.is_set():
                raise ValueError("Preview cancelled." if runner._cancelled.is_set() else
                                 last_log or "Native preview failed; see the job log.")
            data, width, height = _read_png(destination)
            if source_size is None:
                raise ValueError("Preview worker did not report source dimensions.")
            if region is not None and ((width, height) != region[2:]
                    or region[0] + width > source_size[0] or region[1] + height > source_size[1]):
                raise ValueError("Preview worker returned an invalid inspection region.")
            metadata = {"source_path": str(source), "source_index": source_index, "output_frame": output_frame,
                        "output_frames": timing.output_frames, "view": view,
                        "source_width": source_size[0], "source_height": source_size[1],
                        "width": width, "height": height, "mime_type": "image/png",
                        "pixel_format": "rgb48be", "bit_depth": 16, "bytes": len(data)}
            if region is not None:
                metadata.update(region=list(region), sampling="source-pixels")
            return metadata, data
        finally:
            exposure.close()
            stabilize.close()
