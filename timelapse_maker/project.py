from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

from .engine import RenderSettings


PROJECT_VERSION = 1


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
    retime_enabled: bool = False
    retime_points: tuple[tuple[float, float], ...] = ((0.0, 1.0), (1.0, 1.0))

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
    payload = {
        "version": PROJECT_VERSION,
        "input_folder": project.input_folder,
        "output_folder": project.output_folder,
        "settings": asdict(project.settings),
        "selected_sequences": [asdict(ref) for ref in project.selected_sequences],
        "retime_enabled": project.retime_enabled,
        "retime_points": project.retime_points,
    }
    Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def load_project(path: Path | str) -> Project:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    settings = RenderSettings(**payload.get("settings", {}))
    refs = tuple(SequenceRef(**item) for item in payload.get("selected_sequences", []))
    points = tuple(tuple(point) for point in payload.get("retime_points", ((0.0, 1.0), (1.0, 1.0))))
    return Project(
        input_folder=payload.get("input_folder", ""),
        output_folder=payload.get("output_folder", ""),
        settings=settings,
        selected_sequences=refs,
        retime_enabled=bool(payload.get("retime_enabled", False)),
        retime_points=_valid_points(points),
    )


def project_from_dict(payload: dict[str, Any]) -> Project:
    settings = RenderSettings(**payload.get("settings", {}))
    refs = tuple(SequenceRef(**item) for item in payload.get("selected_sequences", []))
    return Project(
        input_folder=payload.get("input_folder", ""),
        output_folder=payload.get("output_folder", ""),
        settings=settings,
        selected_sequences=refs,
        retime_enabled=bool(payload.get("retime_enabled", False)),
        retime_points=_valid_points(tuple(tuple(point) for point in payload.get("retime_points", ()))),
    )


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
        retime_enabled=project.retime_enabled,
        retime_points=project.retime_points,
    )


def _valid_points(points: tuple[tuple[float, float], ...]) -> tuple[tuple[float, float], ...]:
    return points if len(points) >= 2 else ((0.0, 1.0), (1.0, 1.0))
