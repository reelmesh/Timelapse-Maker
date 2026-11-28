from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

from .engine import RenderSettings, Sequence, crop_filter, retime_filter, trimmed_sequence, validate_deflicker
from .runner import FFmpegRunner


PREVIEW_WIDTH = 1280
PREVIEW_SCALER = "fast_bilinear"
# shortcut: one active preview may exceed this cap, switch to a video proxy if that becomes common.
PREVIEW_CACHE_MAX_BYTES = 5 * 1024**3


@dataclass(frozen=True)
class PreviewSpec:
    directory: Path
    meta_path: Path
    command: list[str]
    frame_glob: str


def preview_spec(sequence: Sequence, settings: RenderSettings, cache_root: Path | str) -> PreviewSpec:
    validate_deflicker(settings)
    if settings.deflicker_enabled and settings.deflicker_strength > 0:
        raise ValueError("Deflicker requires native playback; legacy PNG proxies do not support correction")
    source = trimmed_sequence(sequence, settings)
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
    if not rf:
        filters.append(f"fps={settings.output_fps:g}")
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
        source.start_number,
        "-t",
        str(source.frame_count / settings.input_fps),
        "-i",
        str(sequence.pattern),
    ]
    if filters:
        command += ["-vf", ",".join(filters)]
    command.append(str(pattern))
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
    validate_deflicker(settings)
    if settings.deflicker_enabled and settings.deflicker_strength > 0:
        raise ValueError("Deflicker requires native playback; legacy PNG proxies do not support correction")
    spec.directory.mkdir(parents=True, exist_ok=True)
    key = spec.meta_path.stem
    temp_glob = f".{key}.tmp_*.png"
    temp_pattern = spec.directory / f".{key}.tmp_%05d.png"
    temp_meta = spec.directory / f".{key}.tmp.json"
    backup_id = uuid.uuid4().hex
    backups: list[tuple[Path, Path]] = []
    installed: list[Path] = []
    committed = False
    for stale in [*spec.directory.glob(temp_glob), temp_meta]:
        stale.unlink(missing_ok=True)
    runner = FFmpegRunner()
    command = [*spec.command[:-1], str(temp_pattern)]
    try:
        return_code = runner.run(command, sequence.frame_count, on_progress=on_progress, on_log=on_log)
        if return_code != 0:
            raise subprocess.CalledProcessError(return_code, command)
        temp_frames = sorted(spec.directory.glob(temp_glob))
        if not temp_frames:
            raise OSError("FFmpeg produced no preview frames.")

        current_frames = set(preview_frames(spec))
        prefix = f".{key}.tmp_"
        metadata = _meta(spec, sequence, settings)
        temp_meta.write_text(json.dumps(metadata), encoding="utf-8")
        for frame in current_frames:
            backup = frame.with_name(f".{frame.name}.{backup_id}.bak")
            frame.replace(backup)
            backups.append((frame, backup))
        for frame in temp_frames:
            target = spec.directory / f"{key}_{frame.name.removeprefix(prefix)}"
            frame.replace(target)
            installed.append(target)
        temp_meta.replace(spec.meta_path)
        committed = True
    finally:
        if not committed:
            for frame in installed:
                try:
                    frame.unlink(missing_ok=True)
                except OSError:
                    pass
            for frame, backup in reversed(backups):
                try:
                    backup.replace(frame)
                except OSError:
                    pass
        for stale in [*spec.directory.glob(temp_glob), temp_meta]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass
        if committed:
            for _, backup in backups:
                try:
                    backup.unlink(missing_ok=True)
                except OSError:
                    pass

    _prune_cache(spec, metadata)


def _key(sequence: Sequence, settings: RenderSettings) -> str:
    digest = hashlib.sha256(json.dumps(_meta_for(sequence, settings), sort_keys=True).encode("utf-8")).hexdigest()
    return digest[:24]


def _meta(spec: PreviewSpec, sequence: Sequence, settings: RenderSettings) -> dict[str, object]:
    return _meta_for(sequence, settings)


def _meta_for(sequence: Sequence, settings: RenderSettings) -> dict[str, object]:
    settings_data = asdict(settings)
    settings_data['retime_nodes'] = list(settings_data['retime_nodes'])
    return {
        "directory": str(sequence.directory),
        "pattern": str(sequence.pattern),
        "first_number": sequence.first_number,
        "digits": sequence.digits,
        "frame_count": sequence.frame_count,
        "settings": settings_data,
        "crop_filter": crop_filter(settings),
        "frames": [[str(path), path.stat().st_mtime_ns, path.stat().st_size] for path in sequence.frames],
    }


def _prune_cache(spec: PreviewSpec, current_meta: dict[str, object]) -> None:
    cache_root = spec.directory.parent
    identity_fields = ("directory", "pattern", "first_number", "digits")
    for meta_path in cache_root.glob("*/*.json"):
        if meta_path == spec.meta_path:
            continue
        try:
            cached_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(cached_meta, dict) and all(cached_meta.get(field) == current_meta[field] for field in identity_fields):
            _remove_entry(meta_path)
    _prune_to_size(cache_root, spec)


def _remove_entry(meta_path: Path) -> None:
    files = [meta_path, *meta_path.parent.glob(f"{meta_path.stem}_*.png")]
    for path in files:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _prune_to_size(cache_root: Path, protected: PreviewSpec) -> None:
    entries: dict[tuple[Path, str], list[Path]] = {}
    for path in cache_root.glob("*/*"):
        if not path.is_file() or path.suffix not in {".json", ".png"}:
            continue
        key = path.stem if path.suffix == ".json" else path.name.split("_", 1)[0]
        entries.setdefault((path.parent, key), []).append(path)

    measured = []
    total = 0
    for entry, paths in entries.items():
        try:
            size = sum(path.stat().st_size for path in paths)
            modified = max(path.stat().st_mtime_ns for path in paths)
        except OSError:
            continue
        total += size
        measured.append((modified, entry, paths, size))

    protected_entry = (protected.directory, protected.meta_path.stem)
    for _, entry, paths, size in sorted(measured, key=lambda item: item[0]):
        if total <= PREVIEW_CACHE_MAX_BYTES:
            break
        if entry == protected_entry:
            continue
        for path in sorted(paths, key=lambda item: item.suffix != ".json"):
            try:
                path.unlink()
            except OSError:
                pass
        total -= size
