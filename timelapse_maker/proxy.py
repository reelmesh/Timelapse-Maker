from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import subprocess

from .engine import Sequence


@dataclass(frozen=True)
class ProxySpec:
    video_path: Path
    meta_path: Path
    command: list[str]


def proxy_spec(sequence: Sequence, cache_root: Path | str, fps: float, width: int = 1280) -> ProxySpec:
    cache_root = Path(cache_root)
    key = _sequence_key(sequence, fps, width)
    directory = cache_root / key[:2]
    video_path = directory / f"{key}.mp4"
    meta_path = directory / f"{key}.json"
    command = [
        "ffmpeg",
        "-y",
        "-framerate",
        str(fps),
        "-start_number",
        sequence.start_number,
        "-i",
        str(sequence.pattern),
        "-vframes",
        str(sequence.frame_count),
        "-vf",
        f"scale='min({width},iw)':-2:flags=fast_bilinear,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "28",
        "-g",
        "1",
        "-keyint_min",
        "1",
        "-sc_threshold",
        "0",
        "-movflags",
        "+faststart",
        str(video_path),
    ]
    return ProxySpec(video_path, meta_path, command)


def proxy_ready(spec: ProxySpec, sequence: Sequence, fps: float, width: int = 1280) -> bool:
    if not spec.video_path.is_file() or not spec.meta_path.is_file():
        return False
    try:
        return json.loads(spec.meta_path.read_text(encoding="utf-8")) == _metadata(sequence, fps, width)
    except (OSError, json.JSONDecodeError):
        return False


def build_proxy(spec: ProxySpec, sequence: Sequence, fps: float, width: int = 1280) -> None:
    spec.video_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(spec.command, check=True, capture_output=True, text=True)
    spec.meta_path.write_text(json.dumps(_metadata(sequence, fps, width), indent=2), encoding="utf-8")


def _sequence_key(sequence: Sequence, fps: float, width: int) -> str:
    digest = hashlib.sha256(json.dumps(_metadata(sequence, fps, width), sort_keys=True).encode("utf-8")).hexdigest()
    return digest[:24]


def _metadata(sequence: Sequence, fps: float, width: int) -> dict[str, object]:
    return {
        "directory": str(sequence.directory),
        "pattern": str(sequence.pattern),
        "first_number": sequence.first_number,
        "digits": sequence.digits,
        "frame_count": sequence.frame_count,
        "fps": fps,
        "width": width,
        "frames": [[str(path), path.stat().st_mtime_ns, path.stat().st_size] for path in sequence.frames],
    }
