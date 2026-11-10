from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path

from ._storage import atomic_write_text
from .engine import RenderSettings, render_settings_from_dict


PROJECT_VERSION = 2


@dataclass(frozen=True)
class SequenceRef:
    directory: str
    prefix: str
    suffix: str
    first_number: int
    digits: int


@dataclass(frozen=True)
class Project:
    input_folder: str = ""
    output_folder: str = ""
    settings: RenderSettings = field(default_factory=RenderSettings)
    selected_sequences: tuple[SequenceRef, ...] = ()

    def missing_paths(self) -> list[str]:
        paths = [self.input_folder, self.output_folder]
        paths.extend(ref.directory for ref in self.selected_sequences)
        return [path for path in dict.fromkeys(paths) if path and not Path(path).exists()]


class ProjectHistory:
    def __init__(self, project: Project | None = None) -> None:
        self._undo: list[Project] = []
        self._redo: list[Project] = []
        self.current = project or Project()

    def commit(self, project: Project) -> None:
        if project == self.current:
            return
        self._undo.append(self.current)
        self.current = project
        self._redo.clear()

    def undo(self) -> Project:
        if self._undo:
            self._redo.append(self.current)
            self.current = self._undo.pop()
        return self.current

    def redo(self) -> Project:
        if self._redo:
            self._undo.append(self.current)
            self.current = self._redo.pop()
        return self.current

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)


def save_project(project: Project, path: Path | str) -> None:
    settings = asdict(project.settings)
    render_settings_from_dict(settings)
    payload = {
        "version": PROJECT_VERSION,
        "input_folder": project.input_folder,
        "output_folder": project.output_folder,
        "settings": settings,
        "selected_sequences": [asdict(ref) for ref in project.selected_sequences],
    }
    atomic_write_text(path, json.dumps(payload, indent=2))


def load_project(path: Path | str) -> Project:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Project must contain a JSON object.")
    version = payload.get("version", PROJECT_VERSION)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("Project version must be a positive integer.")
    if version > PROJECT_VERSION:
        raise ValueError(f"Project file version {version} is newer than supported ({PROJECT_VERSION}).")
    for key in ("input_folder", "output_folder"):
        if not isinstance(payload.get(key, ""), str):
            raise ValueError(f"{key} must be text.")
    settings_data = payload.get("settings", {})
    if not isinstance(settings_data, dict):
        raise ValueError("Project settings must be a JSON object.")
    settings_data = dict(settings_data)
    if version < 2 and "retime_enabled" not in settings_data:
        # v1 stored retime at the top level; fold it into settings as a constant speed.
        settings_data["retime_enabled"] = payload.get("retime_enabled", False)
        points = payload.get("retime_points") or ()
        speeds = [float(p[1]) for p in points if isinstance(p, (list, tuple)) and len(p) >= 2]
        settings_data["retime_speed"] = speeds[len(speeds) // 2] if speeds else 1.0
    settings = render_settings_from_dict(settings_data)
    ref_data = payload.get("selected_sequences", [])
    if not isinstance(ref_data, list):
        raise ValueError("Selected sequences must be a JSON array.")
    refs = tuple(_sequence_ref_from_dict(item) for item in ref_data)
    return Project(
        input_folder=payload.get("input_folder", ""),
        output_folder=payload.get("output_folder", ""),
        settings=settings,
        selected_sequences=refs,
    )


def _sequence_ref_from_dict(item: object) -> SequenceRef:
    if not isinstance(item, dict):
        raise ValueError("Each selected sequence must be a JSON object.")
    try:
        ref = SequenceRef(**item)
    except TypeError as error:
        raise ValueError(f"Invalid selected sequence: {error}") from error
    if not all(isinstance(value, str) for value in (ref.directory, ref.prefix, ref.suffix)):
        raise ValueError("Sequence directory, prefix, and suffix must be text.")
    if any(not isinstance(value, int) or isinstance(value, bool) for value in (ref.first_number, ref.digits)) or ref.digits < 1:
        raise ValueError("Sequence numbers must be integers and digits must be positive.")
    return ref


def relink_path(project: Project, old_path: str, new_path: str) -> Project:
    refs = tuple(
        SequenceRef(new_path if ref.directory == old_path else ref.directory, ref.prefix, ref.suffix, ref.first_number, ref.digits)
        for ref in project.selected_sequences
    )
    return Project(
        input_folder=new_path if project.input_folder == old_path else project.input_folder,
        output_folder=new_path if project.output_folder == old_path else project.output_folder,
        settings=project.settings,
        selected_sequences=refs,
    )
