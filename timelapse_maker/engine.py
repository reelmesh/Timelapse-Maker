from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import re


IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}


@dataclass(frozen=True)
class Sequence:
    directory: Path
    prefix: str
    suffix: str
    first_number: int
    digits: int
    frames: tuple[Path, ...]

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def pattern(self) -> Path:
        return self.directory / f"{self.prefix}%0{self.digits}d{self.suffix}"

    @property
    def start_number(self) -> str:
        return str(self.first_number)


@dataclass(frozen=True)
class RenderSettings:
    input_fps: float = 24.0
    output_fps: float = 24.0
    codec_id: str = "h264_mp4"
    crf: int = 23
    scale: str = "original"
    custom_width: int | None = None
    custom_height: int | None = None
    output_basename: str = ""
    crop_enabled: bool = False
    crop_x: int = 0
    crop_y: int = 0
    crop_width: int | None = None
    crop_height: int | None = None
    retime_enabled: bool = False
    retime_speed: float = 1.0
    retime_preset: str = "linear"


def render_settings_from_dict(data: dict) -> RenderSettings:
    """Build RenderSettings, dropping unknown keys for forward-compat."""
    allowed = RenderSettings.__dataclass_fields__.keys()
    settings = RenderSettings(**{key: value for key, value in data.items() if key in allowed})
    if not _positive_number(settings.input_fps) or not _positive_number(settings.output_fps):
        raise ValueError("FPS values must be positive numbers.")
    if not isinstance(settings.crf, int) or isinstance(settings.crf, bool) or not 0 <= settings.crf <= 63:
        raise ValueError("CRF must be an integer from 0 to 63.")
    if not isinstance(settings.codec_id, str) or settings.codec_id not in CODECS:
        raise ValueError(f"Unknown codec: {settings.codec_id}")
    if not isinstance(settings.output_basename, str):
        raise ValueError("Output base name must be text.")
    for name in ("custom_width", "custom_height", "crop_width", "crop_height"):
        value = getattr(settings, name)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 2):
            raise ValueError(f"{name} must be null or an integer of at least 2.")
    for name in ("crop_x", "crop_y"):
        value = getattr(settings, name)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer.")
    if not isinstance(settings.crop_enabled, bool) or not isinstance(settings.retime_enabled, bool):
        raise ValueError("Crop and retime flags must be true or false.")
    if not _positive_number(settings.retime_speed):
        raise ValueError("Retime speed must be a positive number.")
    if not isinstance(settings.retime_preset, str) or settings.retime_preset not in RETIME_PRESETS:
        raise ValueError(f"Unknown retime preset: {settings.retime_preset}")
    scale_filter(settings)
    crop_filter(settings)
    return settings


def _positive_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


@dataclass(frozen=True)
class Codec:
    id: str
    label: str
    codec: str
    extension: str
    pix_fmt: str = "yuv420p"
    crf: int | None = None
    preset: str | None = None
    extra: tuple[str, ...] = field(default_factory=tuple)


CODECS = {
    "h264_mp4": Codec("h264_mp4", "H.264 MP4", "libx264", ".mp4", crf=23, preset="medium"),
    "h265_mp4": Codec("h265_mp4", "H.265 MP4", "libx265", ".mp4", crf=28, preset="medium"),
    "vp9_webm": Codec("vp9_webm", "VP9 WebM", "libvpx-vp9", ".webm", crf=31, preset="good", extra=("-b:v", "0", "-cpu-used", "1")),
    "prores_mov": Codec("prores_mov", "ProRes 422 HQ MOV", "prores_ks", ".mov", "yuv422p10le", extra=("-profile:v", "3")),
    "dnxhr_mov": Codec("dnxhr_mov", "DNxHR HQ MOV", "dnxhd", ".mov", extra=("-profile:v", "dnxhr_hq")),
}


def split_name_number(name: str) -> tuple[str, int, int, str] | None:
    match = re.match(r"^(.*?)(\d+)(\.[^.]+)$", name)
    if not match:
        return None
    prefix, number, suffix = match.groups()
    if suffix.lower() not in IMAGE_SUFFIXES:
        return None
    return prefix, int(number), len(number), suffix


def find_sequences(directory: Path | str) -> list[Sequence]:
    directory = Path(directory)
    if not directory.is_dir():
        return []

    grouped: dict[tuple[str, str, int], list[tuple[int, Path]]] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        parsed = split_name_number(path.name)
        if parsed is None:
            continue
        prefix, number, digits, suffix = parsed
        grouped.setdefault((prefix, suffix, digits), []).append((number, path))

    sequences: list[Sequence] = []
    for (prefix, suffix, digits), numbered_paths in grouped.items():
        numbered_paths.sort()
        batch: list[tuple[int, Path]] = []
        previous: int | None = None
        for number, path in numbered_paths:
            if previous is not None and number != previous + 1:
                sequences.append(_sequence(directory, prefix, suffix, digits, batch))
                batch = []
            batch.append((number, path))
            previous = number
        if batch:
            sequences.append(_sequence(directory, prefix, suffix, digits, batch))

    return sorted(sequences, key=lambda item: (item.directory.name, item.prefix, item.first_number))


def scan_tree(parent: Path | str) -> list[Sequence]:
    parent = Path(parent)
    if not parent.is_dir():
        return []
    sequences = find_sequences(parent)
    for child in sorted(parent.iterdir()):
        if child.is_dir():
            sequences.extend(find_sequences(child))
    return sequences


def _sequence(directory: Path, prefix: str, suffix: str, digits: int, batch: list[tuple[int, Path]]) -> Sequence:
    first = batch[0][0]
    return Sequence(directory, prefix, suffix, first, digits, tuple(path for _, path in batch))


def scale_filter(settings: RenderSettings) -> str:
    if settings.scale == "original":
        return ""
    if settings.scale == "6k":
        return "scale=6016:-2:flags=lanczos"
    if settings.scale == "4k":
        return "scale=3840:-2:flags=lanczos"
    if settings.scale == "1080p":
        return "scale=1920:-2:flags=lanczos"
    if settings.scale == "720p":
        return "scale=1280:-2:flags=lanczos"
    if settings.scale == "custom":
        width = settings.custom_width
        height = settings.custom_height
        if width is None and height is None:
            return ""
        if not width or not height or width < 2 or height < 2:
            raise ValueError("Custom scale requires width and height of at least 2 pixels.")
        return f"scale={width}:{height}:flags=lanczos"
    raise ValueError(f"Unknown scale option: {settings.scale}")


def crop_filter(settings: RenderSettings) -> str:
    if not settings.crop_enabled:
        return ""
    width = settings.crop_width
    height = settings.crop_height
    if not width or not height or width < 2 or height < 2:
        raise ValueError("Crop requires width and height of at least 2 pixels.")
    return f"crop={width}:{height}:{max(settings.crop_x, 0)}:{max(settings.crop_y, 0)}"


# Retime curve presets: id -> (label, viewer map g(output_pos in [0,1]) -> source position in [0,1]).
# The slider scrubs the OUTPUT timeline; g picks which source frame to show.
# Math from the canonical easing functions (easings.net); "bullet_time" is a mid-freeze.
# ponytail: audio atempo skipped; image-sequence timelapses have no audio track.
RETIME_PRESETS: dict[str, tuple[str, Callable[[float], float]]] = {
    "linear": ("Constant", lambda x: x),
    "ease_in": ("Ease In", lambda x: x * x),
    "ease_out": ("Ease Out", lambda x: 1 - (1 - x) ** 2),
    "ease_in_out": ("Ease In/Out", lambda x: 4 * x ** 3 if x < 0.5 else 1 - (-2 * x + 2) ** 3 / 2),
    "bullet_time": ("Bullet Time", lambda x: 0.5 + 0.5 * (2 * x - 1) ** 3),
}

_RETIME_SAMPLES = 16


def retime_filter(settings: RenderSettings, frame_count: int, input_fps: float) -> str:
    if not settings.retime_enabled:
        return ""
    speed = settings.retime_speed
    if settings.retime_preset == "linear":
        return "" if speed == 1.0 else f"setpts=PTS/{speed:g}"
    output_frames = max(1, math.floor(frame_count * settings.output_fps / input_fps / speed + 0.5))
    last_output_time = (output_frames - 1) / settings.output_fps
    output_duration = output_frames / settings.output_fps
    setpts = _retime_setpts(settings.retime_preset, frame_count, last_output_time)
    return (
        f"settb=AVTB,setpts={setpts},"
        f"tpad=stop_mode=clone:stop_duration={output_duration:.15g},"
        f"fps={settings.output_fps:g},trim=end_frame={output_frames}"
    )


def _retime_setpts(preset_id: str, frame_count: int, last_output_time: float) -> str:
    # presets are the viewer map g (output->source); build its inverse f (source->output)
    # for setpts by sampling g at uniform output positions and swapping axes.
    g = RETIME_PRESETS.get(preset_id, RETIME_PRESETS["linear"])[1]
    pts = [(g(i / _RETIME_SAMPLES), i / _RETIME_SAMPLES) for i in range(_RETIME_SAMPLES + 1)]
    p = f"N/{max(frame_count - 1, 1)}"
    expr = _retime_seg(pts[-2], pts[-1], p)
    for i in range(len(pts) - 3, -1, -1):
        expr = f"if(lt({p},{pts[i + 1][0]:.15g}),{_retime_seg(pts[i], pts[i + 1], p)},{expr})"
    graph = f"({expr}*{last_output_time:.15g})/TB"
    return graph.replace(",", "\\,")


def _retime_seg(a: tuple[float, float], b: tuple[float, float], p: str) -> str:
    (p0, q0), (p1, q1) = a, b
    slope = (q1 - q0) / (p1 - p0)
    return f"({q0:.15g}+{slope:.15g}*({p}-{p0:.15g}))"


def retime_source_position(preset_id: str, output_pos: float) -> float:
    """Viewer map: output (scrub) position [0,1] -> source frame position [0,1]."""
    if preset_id == "linear":
        return output_pos
    g = RETIME_PRESETS.get(preset_id, RETIME_PRESETS["linear"])[1]
    return g(max(0.0, min(1.0, output_pos)))


def video_filters(settings: RenderSettings, pix_fmt: str, retime: str = "") -> list[str]:
    filters = []
    if retime:
        filters.append(retime)
    if not (settings.retime_enabled and settings.retime_preset != "linear"):
        filters.append(f"fps={settings.output_fps:g}")
    cf = crop_filter(settings)
    if cf:
        filters.append(cf)
    sf = scale_filter(settings)
    if sf:
        filters.append(sf)
    if pix_fmt:
        filters.append(f"format={pix_fmt}")
    return filters


def output_path(sequence: Sequence, output_dir: Path | str, settings: RenderSettings) -> Path:
    codec = CODECS.get(settings.codec_id, CODECS["h264_mp4"])
    base = _safe_slug(settings.output_basename or sequence.directory.name)
    scale_tag = settings.scale if settings.scale != "custom" or not settings.custom_width or not settings.custom_height else f"{settings.custom_width}x{settings.custom_height}"
    name = f"{base}_src{_source_id(sequence)}_seq{sequence.first_number:0{sequence.digits}d}_{codec.id}_{settings.input_fps:g}in-{settings.output_fps:g}out_{scale_tag}"
    if settings.retime_enabled and (settings.retime_preset != "linear" or settings.retime_speed != 1.0):
        tag = settings.retime_preset if settings.retime_preset != "linear" else f"{settings.retime_speed:g}"
        name += f"_rt{tag}"
    return Path(output_dir) / f"{name}{codec.extension}"


def ffmpeg_command(sequence: Sequence, output_dir: Path | str, settings: RenderSettings) -> tuple[list[str], Path]:
    codec = CODECS.get(settings.codec_id, CODECS["h264_mp4"])
    destination = output_path(sequence, output_dir, settings)
    input_duration = sequence.frame_count / settings.input_fps
    command = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(settings.input_fps),
        "-start_number",
        sequence.start_number,
        "-t",
        str(input_duration),
        "-i",
        str(sequence.pattern),
    ]

    filters = video_filters(settings, codec.pix_fmt, retime_filter(settings, sequence.frame_count, settings.input_fps))
    if filters:
        command.extend(["-vf", ",".join(filters)])

    command.extend(["-c:v", codec.codec])
    if codec.crf is not None:
        command.extend(["-crf", str(settings.crf if settings.codec_id in {"h264_mp4", "h265_mp4", "vp9_webm"} else codec.crf)])
    if codec.preset:
        if codec.codec == "libvpx-vp9":
            command.extend(["-deadline", codec.preset])
        else:
            command.extend(["-preset", codec.preset])
    command.extend(codec.extra)
    command.extend(["-pix_fmt", codec.pix_fmt, str(destination)])
    return command, destination


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._")
    return slug or "timelapse"


def _source_id(sequence: Sequence) -> str:
    source = "\0".join(
        (
            str(sequence.directory.resolve()),
            sequence.prefix,
            sequence.suffix,
            str(sequence.digits),
            str(sequence.first_number),
        )
    )
    return hashlib.sha256(source.encode()).hexdigest()[:12]
