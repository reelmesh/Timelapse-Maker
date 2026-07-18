from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import subprocess

from .engine import RenderSettings, Sequence, crop_filter, retime_filter
from .runner import FFmpegRunner


PREVIEW_WIDTH = 1280
PREVIEW_SCALER = "fast_bilinear"


@dataclass(frozen=True)
class PreviewSpec:
    directory: Path
    meta_path: Path
    command: list[str]
    frame_glob: str


def preview_spec(sequence: Sequence, settings: RenderSettings, cache_root: Path | str) -> PreviewSpec:
    cache_root = Path(cache_root)
    key = _key(sequence, settings)
    directory = cache_root / key[:2]
    pattern = directory / f"{key}_%05d.png"
    meta_path = directory / f"{key}.json"
    frame_glob = f"{key}_*.png"

    filters = []
    rf = retime_filter(settings, sequence.frame_count, settings.input_fps)
    if rf:
        filters.append(rf)
    cf = crop_filter(settings)
    if cf:
        filters.append(cf)
    filters.append(f"scale='min({PREVIEW_WIDTH},iw)':-2:flags={PREVIEW_SCALER}")
    filters.append("format=rgb24")

    command = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(settings.input_fps),
        "-start_number",
        sequence.start_number,
        "-i",
        str(sequence.pattern),
    ]
    if filters:
        command += ["-vf", ",".join(filters)]
    command += ["-r", str(settings.output_fps), str(pattern)]
    return PreviewSpec(directory, meta_path, command, frame_glob)


def preview_frames(spec: PreviewSpec) -> list[Path]:
    return sorted(spec.directory.glob(spec.frame_glob))


def preview_ready(spec: PreviewSpec, sequence: Sequence, settings: RenderSettings) -> bool:
    if not preview_frames(spec) or not spec.meta_path.is_file():
        return False
    try:
        return json.loads(spec.meta_path.read_text(encoding="utf-8")) == _meta(spec, sequence, settings)
    except (OSError, json.JSONDecodeError):
        return False


def build_preview(
    spec: PreviewSpec,
    sequence: Sequence,
    settings: RenderSettings,
    on_progress: Callable[[int, int | None], None] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> None:
    spec.directory.mkdir(parents=True, exist_ok=True)
    for stale in spec.directory.glob(spec.frame_glob):
        stale.unlink()
    runner = FFmpegRunner()
    return_code = runner.run(spec.command, sequence.frame_count, on_progress=on_progress, on_log=on_log)
    if return_code != 0:
        raise subprocess.CalledProcessError(return_code, spec.command)
    spec.meta_path.write_text(json.dumps(_meta(spec, sequence, settings)), encoding="utf-8")


def _key(sequence: Sequence, settings: RenderSettings) -> str:
    digest = hashlib.sha256(json.dumps(_meta_for(sequence, settings), sort_keys=True).encode("utf-8")).hexdigest()
    return digest[:24]


def _meta(spec: PreviewSpec, sequence: Sequence, settings: RenderSettings) -> dict[str, object]:
    return _meta_for(sequence, settings)


def _meta_for(sequence: Sequence, settings: RenderSettings) -> dict[str, object]:
    return {
        "directory": str(sequence.directory),
        "pattern": str(sequence.pattern),
        "first_number": sequence.first_number,
        "digits": sequence.digits,
        "frame_count": sequence.frame_count,
        "settings": asdict(settings),
        "frames": [[str(path), path.stat().st_mtime_ns, path.stat().st_size] for path in sequence.frames],
    }
