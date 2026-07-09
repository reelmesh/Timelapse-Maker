from __future__ import annotations

from dataclasses import dataclass, field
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
    preset: str = "medium"
    hwaccel: str = "none"
    scale: str = "original"
    custom_width: int | None = None
    custom_height: int | None = None
    output_basename: str = ""
    crop_enabled: bool = False
    crop_x: int = 0
    crop_y: int = 0
    crop_width: int | None = None
    crop_height: int | None = None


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


def video_filters(settings: RenderSettings, pix_fmt: str) -> list[str]:
    filters = []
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
    name = f"{base}_seq{sequence.first_number:0{sequence.digits}d}_{codec.id}_{settings.input_fps:g}in-{settings.output_fps:g}out_{scale_tag}"
    return Path(output_dir) / f"{name}{codec.extension}"


def ffmpeg_command(sequence: Sequence, output_dir: Path | str, settings: RenderSettings) -> tuple[list[str], Path]:
    codec = CODECS.get(settings.codec_id, CODECS["h264_mp4"])
    destination = output_path(sequence, output_dir, settings)
    command = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(settings.input_fps),
        "-start_number",
        sequence.start_number,
        "-i",
        str(sequence.pattern),
        "-vframes",
        str(sequence.frame_count),
    ]

    filters = video_filters(settings, codec.pix_fmt)
    if filters:
        command.extend(["-vf", ",".join(filters)])

    command.extend(["-c:v", codec.codec])
    if codec.crf is not None:
        command.extend(["-crf", str(settings.crf if settings.codec_id in {"h264_mp4", "h265_mp4", "vp9_webm"} else codec.crf)])
    if codec.preset:
        if codec.codec == "libvpx-vp9":
            command.extend(["-deadline", settings.preset or codec.preset])
        else:
            command.extend(["-preset", settings.preset or codec.preset])
    command.extend(codec.extra)
    command.extend(["-r", str(settings.output_fps), "-pix_fmt", codec.pix_fmt, str(destination)])
    return command, destination


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._")
    return slug or "timelapse"
