from __future__ import annotations

import json
from pathlib import Path

from .engine import RenderSettings, render_settings_from_dict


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
            destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def save_preset(name: str, settings: RenderSettings) -> Path:
    path = preset_dir() / f"{_safe_name(name)}.json"
    path.write_text(json.dumps(settings.__dict__, indent=2), encoding="utf-8")
    return path


def load_preset(path: Path | str) -> RenderSettings:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return render_settings_from_dict(data)


def find_preset(name: str) -> Path | None:
    path = preset_dir() / f"{_safe_name(name)}.json"
    return path if path.is_file() else None


def list_presets() -> list[Path]:
    return sorted(preset_dir().glob("*.json"))


def _safe_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name.strip()) or "preset"

