from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path

from ._storage import atomic_write_text
from .engine import RetimeNode, RenderSettings, Sequence, render_settings_from_dict


PROJECT_VERSION = 7


@dataclass(frozen=True)
class SequenceRef:
    directory: str
    prefix: str
    suffix: str
    first_number: int
    digits: int

    @classmethod
    def of(cls, sequence: Sequence) -> SequenceRef:
        return cls(str(sequence.directory), sequence.prefix, sequence.suffix, sequence.first_number, sequence.digits)


@dataclass(frozen=True)
class Crop:
    crop_enabled: bool = False
    crop_x: int = 0
    crop_y: int = 0
    crop_width: int | None = None
    crop_height: int | None = None

    @classmethod
    def of(cls, settings: RenderSettings) -> Crop:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **asdict(self))


@dataclass(frozen=True)
class Timing:
    input_fps: float = 24.0
    retime_enabled: bool = False
    retime_speed: float = 1.0
    retime_preset: str = "linear"
    retime_nodes: tuple[RetimeNode, ...] = ()
    trim_start: int = 0
    trim_end: int | None = None
    hold_seconds: float = 0.0
    deflicker_enabled: bool = False
    deflicker_strength: float = .7
    deflicker_window: int = 25
    deflicker_region: tuple[int, int, int, int] | None = None

    @classmethod
    def of(cls, settings: RenderSettings) -> Timing:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **{name: getattr(self, name) for name in self.__dataclass_fields__})


@dataclass(frozen=True)
class Project:
    input_folder: str = ""
    output_folder: str = ""
    settings: RenderSettings = field(default_factory=RenderSettings)
    selected_sequences: tuple[SequenceRef, ...] = ()
    crops: tuple[tuple[SequenceRef, Crop], ...] = ()
    active_sequence: SequenceRef | None = None
    timings: tuple[tuple[SequenceRef, Timing], ...] = ()
    combine_sequences: bool = False

    def ordered_sequences(self, sequences) -> list[Sequence]:
        available = {SequenceRef.of(sequence): sequence for sequence in sequences}
        missing = [ref for ref in self.selected_sequences if ref not in available]
        if missing:
            raise ValueError(f"Selected sequence is missing: {missing[0].directory}/{missing[0].prefix}. Relink or rescan before exporting.")
        if len(set(self.selected_sequences)) != len(self.selected_sequences):
            raise ValueError("Selected sequences must not contain duplicates.")
        return [available[ref] for ref in self.selected_sequences]

    def move_sequence(self, ref: SequenceRef, offset: int) -> Project:
        if offset not in (-1, 1):
            raise ValueError("Sequence move must be one position up or down.")
        order = list(self.selected_sequences)
        index = order.index(ref)
        target = index + offset
        if not 0 <= target < len(order): return self
        order[index], order[target] = order[target], order[index]
        return replace(self, selected_sequences=tuple(order))

    def settings_for(self, ref: SequenceRef) -> RenderSettings:
        crop = dict(self.crops).get(ref)
        settings = crop.apply(self.settings) if crop else self.settings
        timing = dict(self.timings).get(ref)
        return timing.apply(settings) if timing else settings

    def missing_paths(self) -> list[str]:
        paths = [self.input_folder, self.output_folder]
        paths.extend(ref.directory for ref in self.selected_sequences)
        paths.extend(ref.directory for ref, _ in self.crops)
        paths.extend(ref.directory for ref, _ in self.timings)
        if self.active_sequence:
            paths.append(self.active_sequence.directory)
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
    if type(project.combine_sequences) is not bool:
        raise ValueError("Combined output mode must be true or false.")
    settings = asdict(project.settings)
    render_settings_from_dict(settings)
    for _, crop in project.crops:
        render_settings_from_dict(asdict(crop))
    for _, timing in project.timings:
        render_settings_from_dict(asdict(timing))
    payload = {
        "version": PROJECT_VERSION,
        "combine_sequences": project.combine_sequences,
        "active_sequence": asdict(project.active_sequence) if project.active_sequence else None,
        "crops": [{"sequence": asdict(ref), "crop": asdict(crop)} for ref, crop in project.crops],
        "timings": [{"sequence": asdict(ref), "timing": asdict(timing)} for ref, timing in project.timings],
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
    entries = payload.get("crops", [])
    if not isinstance(entries, list):
        raise ValueError("Sequence crops must be an array.")
    crops = {}
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("crop"), dict):
            raise ValueError("Invalid sequence crop.")
        ref = _sequence_ref_from_dict(item.get("sequence"))
        crops[ref] = Crop.of(render_settings_from_dict(item["crop"]))
    active = payload.get("active_sequence")
    entries = payload.get("timings", [])
    if not isinstance(entries, list):
        raise ValueError("Sequence timings must be an array.")
    timings = {}
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("timing"), dict):
            raise ValueError("Invalid sequence timing.")
        ref = _sequence_ref_from_dict(item.get("sequence"))
        timings[ref] = Timing.of(render_settings_from_dict(item["timing"]))
    combined = payload.get("combine_sequences", False) if version >= 7 else False
    if type(combined) is not bool:
        raise ValueError("Combined output mode must be true or false.")
    if len(set(refs)) != len(refs):
        raise ValueError("Selected sequences must not contain duplicates.")
    return Project(
        combine_sequences=combined,
        active_sequence=_sequence_ref_from_dict(active) if active is not None else None,
        crops=tuple(crops.items()),
        timings=tuple(timings.items()),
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
    def relocated(ref: SequenceRef) -> SequenceRef:
        return replace(ref, directory=new_path) if ref.directory == old_path else ref

    return replace(
        project,
        input_folder=new_path if project.input_folder == old_path else project.input_folder,
        output_folder=new_path if project.output_folder == old_path else project.output_folder,
        selected_sequences=tuple(map(relocated, project.selected_sequences)),
        active_sequence=relocated(project.active_sequence) if project.active_sequence else None,
        crops=tuple((relocated(ref), crop) for ref, crop in project.crops),
        timings=tuple((relocated(ref), timing) for ref, timing in project.timings),
    )
