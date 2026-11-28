from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path

from ._storage import atomic_write_text
from .engine import RenderSettings, render_settings_from_dict


EXPORT_FIELDS = ("codec_id", "crf", "scale", "custom_width", "custom_height", "output_fps")
EXPORT_BUILTINS = {
    "ProRes master": RenderSettings(codec_id="prores_mov"),
    "MP4 for sharing": RenderSettings(crf=20, scale="1080p"),
}


def export_values(settings: RenderSettings) -> dict:
    return {name: getattr(settings, name) for name in EXPORT_FIELDS}


def apply_export_preset(current: RenderSettings, preset: RenderSettings) -> RenderSettings:
    return render_settings_from_dict(asdict(replace(current, **export_values(preset))))


def _export_path(name: str) -> Path:
    if not name.strip() or len(name) > 64 or any(not (c.isalnum() or c in " ._-") for c in name):
        raise ValueError("Use 1–64 letters, numbers, spaces, dots, underscores or hyphens for the preset name.")
    if name.casefold() in {n.casefold() for n in EXPORT_BUILTINS}:
        raise ValueError("Built-in presets cannot be replaced or removed.")
    return preset_dir() / f"{name}.json"


def save_export_preset(name: str, settings: RenderSettings, *, overwrite: bool = False) -> Path:
    path = _export_path(name)
    values = export_values(settings)
    render_settings_from_dict(values)
    atomic_write_text(path, json.dumps(values, indent=2), overwrite=overwrite)
    return path


def remove_export_preset(name: str) -> str:
    path = _export_path(name)
    if path.is_symlink():
        raise ValueError("Cannot remove a linked preset file.")
    contents = path.read_text(encoding="utf-8")
    path.unlink()
    return contents


def restore_export_preset(name: str, contents: str) -> None:
    # Do not replace a preset created after removal, even from another window.
    atomic_write_text(_export_path(name), contents, overwrite=False)


def preset_dir() -> Path:
    try:
        from gi.repository import GLib

        base = Path(GLib.get_user_config_dir())
    except Exception:
        base = Path.home() / ".config"
    path = base / "timelapse-maker" / "presets"
    path.mkdir(parents=True, exist_ok=True)
    return path


def import_legacy_presets(root: Path | str = ".") -> None:
    legacy = Path(root) / "timelapse_presets"
    if not legacy.is_dir():
        return
    target = preset_dir()
    for source in legacy.glob("*.json"):
        destination = target / source.name
        if not destination.exists():
            atomic_write_text(destination, source.read_text(encoding="utf-8"))


def save_preset(name: str, settings: RenderSettings) -> Path:
    path = preset_dir() / f"{_safe_name(name)}.json"
    data = asdict(settings)
    render_settings_from_dict(data)
    atomic_write_text(path, json.dumps(data, indent=2))
    return path


def load_preset(path: Path | str) -> RenderSettings:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Preset must contain a JSON object.")
    return render_settings_from_dict(_migrate_legacy_preset(data))


def _migrate_legacy_preset(data: dict) -> dict:
    migrated = {}
    codec_index = data.get("codec_choice_idx")
    codecs = (
        "h264_mp4", "h265_mp4", "h265_mp4", "vp9_webm", "vp9_webm",
        "prores_mov", "prores_mov", "dnxhr_mov", "dnxhr_mov",
    )
    if isinstance(codec_index, int) and not isinstance(codec_index, bool) and 0 <= codec_index < len(codecs):
        migrated["codec_id"] = codecs[codec_index]

    quality = data.get("quality_spin_value")
    if (
        data.get("hwaccel_choice_idx", 0) == 0
        and isinstance(codec_index, int)
        and not isinstance(codec_index, bool)
        and 0 <= codec_index < 5
    ):
        if isinstance(quality, int) and not isinstance(quality, bool) and 0 <= quality <= 63:
            migrated["crf"] = quality

    scale_index = data.get("scale_type_combo_idx")
    scales = {0: "original", 2: "6k", 3: "4k", 4: "1080p", 5: "720p"}
    if isinstance(scale_index, int) and not isinstance(scale_index, bool) and scale_index in scales:
        migrated["scale"] = scales[scale_index]
    elif scale_index == 6:
        width = _legacy_dimension(data.get("scale_custom_width_text"))
        height = _legacy_dimension(data.get("scale_custom_height_text"))
        if width is not None and height is not None:
            migrated.update(scale="custom", custom_width=width, custom_height=height)

    # Only portable legacy choices migrate; hardware, preset, profile, and percentage details use current defaults.
    current_keys = RenderSettings.__dataclass_fields__
    migrated.update((key, value) for key, value in data.items() if key in current_keys)
    return migrated


def _legacy_dimension(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        dimension = value
    elif isinstance(value, str) and value.strip().isdecimal():
        dimension = int(value)
    else:
        return None
    return dimension if dimension >= 2 else None


def find_preset(name: str) -> Path | None:
    path = preset_dir() / f"{_safe_name(name)}.json"
    return path if path.is_file() else None


def list_presets() -> list[Path]:
    return sorted(preset_dir().glob("*.json"))


def _safe_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name.strip()) or "preset"
