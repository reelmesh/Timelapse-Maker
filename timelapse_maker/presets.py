from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, replace
import fcntl
import json
import os
from pathlib import Path
import stat

from ._storage import atomic_write_text
from .delivery_options import ADVANCED_FIELDS
from .engine import RenderSettings, render_settings_from_dict


EXPORT_FIELDS = ("codec_id", "crf", "scale", "custom_width", "custom_height", "scale_policy",
                 "output_fps", "rate", "timecode", *ADVANCED_FIELDS)
EXPORT_BUILTINS = {
    "ProRes master": RenderSettings(codec_id="prores_mov"),
    "MP4 for sharing": RenderSettings(crf=20, scale="1080p"),
}


def export_values(settings: RenderSettings) -> dict:
    return {name: getattr(settings, name) for name in EXPORT_FIELDS}


def apply_export_preset(current: RenderSettings, preset: RenderSettings) -> RenderSettings:
    return render_settings_from_dict(asdict(replace(current, **export_values(preset))))


MAX_PRESET_BYTES = 65536
MAX_PRESETS = 256


def preset_dir() -> Path:
    """Look up the library without creating configuration during reads."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "timelapse-maker" / "presets"


def _export_name(name):
    if (not isinstance(name, str) or name != name.strip() or not 1 <= len(name) <= 64
            or name in {".", ".."} or any(not (c.isalnum() or c in " ._-") for c in name)):
        raise ValueError("Use 1–64 letters, numbers, spaces, dots, underscores or hyphens for the preset name.")
    if name.casefold() in {n.casefold() for n in EXPORT_BUILTINS}:
        raise ValueError("Built-in presets cannot be replaced or removed.")
    return name


def _guard(path, check_path):
    if check_path:
        check_path(path)
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Linked preset files or directories are not supported.")


def _directory(directory, check_path):
    folder = Path(directory if directory is not None else preset_dir()).expanduser().absolute()
    _guard(folder, check_path)
    if folder.exists() and not folder.is_dir():
        raise ValueError("Preset directory is not a folder.")
    return folder


def _files(folder):
    if not folder.exists():
        return []
    entries = []
    for path in folder.iterdir():
        if path.suffix == ".json":
            entries.append(path)
            if len(entries) > MAX_PRESETS:
                raise ValueError("Preset library exceeds the 256-preset limit.")
    return sorted(entries, key=lambda path: (path.stem.casefold(), path.stem))


def _export_path(name, directory=None, check_path=None):
    name = _export_name(name)
    folder = _directory(directory, check_path)
    path = folder / f"{name}.json"
    _guard(path, check_path)
    if any(other.stem.casefold() == name.casefold() and other != path for other in _files(folder)):
        raise ValueError("A preset with that name already exists using different capitalization.")
    return path


@contextmanager
def _mutation_lock(folder, check_path):
    # shortcut: directory flock coordinates Linux writers; qualify other platforms/filesystems before release there.
    _guard(folder, check_path)
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError("Preset library is busy; retry this change.") from None
        _guard(folder, check_path)
        current, opened = folder.stat(), os.fstat(descriptor)
        if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError("Preset library changed while opening it.")
        yield
    finally:
        os.close(descriptor)


def _read(path, check_path=None):
    _guard(path, check_path)
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Presets must be regular JSON files.")
        contents = os.read(descriptor, MAX_PRESET_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(contents) > MAX_PRESET_BYTES:
        raise ValueError("Preset exceeds the 64 KiB limit.")
    _guard(path, check_path)
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("Preset changed while reading it.")
    return contents.decode("utf-8")


def _decode(contents):
    if not isinstance(contents, str) or len(contents.encode("utf-8")) > MAX_PRESET_BYTES:
        raise ValueError("Preset must be UTF-8 JSON no larger than 64 KiB.")
    data = json.loads(contents)
    if not isinstance(data, dict):
        raise ValueError("Preset must contain a JSON object.")
    return render_settings_from_dict(_migrate_legacy_preset(data))


def _write_export(name, contents, directory, overwrite, check_path):
    if type(overwrite) is not bool:
        raise ValueError("Preset overwrite must be true or false.")
    path = _export_path(name, directory, check_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _mutation_lock(path.parent, check_path):
        path = _export_path(name, path.parent, check_path)
        if not path.exists() and len(_files(path.parent)) >= MAX_PRESETS:
            raise ValueError("Preset library already contains 256 presets.")
        if path.exists() and not path.is_file():
            raise ValueError("Presets must be regular JSON files.")
        atomic_write_text(path, contents, overwrite=overwrite)
    return path


def save_export_preset(name: str, settings: RenderSettings, directory=None, *,
                       overwrite: bool = False, check_path=None) -> Path:
    values = export_values(settings)
    render_settings_from_dict(values)
    return _write_export(name, json.dumps(values, indent=2), directory, overwrite, check_path)


def remove_export_preset(name: str, directory=None, *, check_path=None) -> str:
    path = _export_path(name, directory, check_path)
    with _mutation_lock(path.parent, check_path):
        path = _export_path(name, path.parent, check_path)
        contents = _read(path, check_path)
        _decode(contents)
        _guard(path, check_path)
        path.unlink()
    return contents


def restore_export_preset(name: str, contents: str, directory=None, *, check_path=None) -> Path:
    _decode(contents)
    return _write_export(name, contents, directory, False, check_path)


def list_export_presets(directory=None, *, check_path=None):
    folder = _directory(directory, check_path)
    rows, names = [], set()
    for path in _files(folder):
        name = _export_name(path.stem)
        if name.casefold() in names:
            raise ValueError("Preset names differ only by capitalization.")
        names.add(name.casefold())
        settings = _decode(_read(path, check_path))
        rows.append({"name": name, "settings": export_values(settings), "path": str(path)})
    return rows


def load_export_preset(name, directory=None, *, check_path=None) -> RenderSettings:
    if isinstance(name, str) and name in EXPORT_BUILTINS:
        return EXPORT_BUILTINS[name]
    return _decode(_read(_export_path(name, directory, check_path), check_path))


def apply_delivery_preset(session, name, directory=None, *, expected_revision=None,
                          check_path=None):
    with session._lock:
        session._check_revision(expected_revision)
        revision = session.revision
        current = session.current
        preset = load_export_preset(name, directory, check_path=check_path)
        session.commit(replace(current, settings=apply_export_preset(current.settings, preset)),
                       expected_revision=revision)
        return session.current


def save_delivery_preset(session, name, directory=None, *, expected_revision=None,
                         overwrite=False, check_path=None) -> Path:
    with session._lock:
        session._check_revision(expected_revision)
        return save_export_preset(name, session.current.settings, directory,
                                  overwrite=overwrite, check_path=check_path)


def import_legacy_presets(root: Path | str = ".") -> None:
    legacy = Path(root) / "timelapse_presets"
    if not legacy.is_dir():
        return
    try:
        for source in legacy.glob("*.json"):
            try:
                restore_export_preset(source.stem, _read(source))
            except (OSError, ValueError):
                continue
    except OSError:
        return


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
