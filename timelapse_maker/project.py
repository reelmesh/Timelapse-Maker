from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
from uuid import UUID, uuid4

from .framing import validate_crop_ratio
from .pan_zoom import normalize_pan_zoom
from .straighten import normalize_straighten
from .transform import normalize_transform
from .warp import normalize_warp
from .lens import LensProfile, normalize_lens, validate_lens
from ._storage import atomic_write_text
from .engine import RetimeNode, RenderSettings, Sequence, render_settings_from_dict


PROJECT_VERSION = 24  # 24: Colour drift nodes (older files load without them)
# 23: Exposure ramp nodes (older files load without them)
# 22: Stabilize nodes (older files load without them)
# 21: clean-up tools in Timing; 20: Transform, Level's manual angle and flips move into it when loaded
# 19: per-clip markers at source frames (older files load without them)
# 18: trim_cuts/trim_splits remove or split portions inside a clip (older files load without them)
# 17: sequence_order keeps excluded clips in their display place (older files load without it)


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
class SourceIdentity:
    frames: tuple[tuple[str, int], ...]
    samples: tuple[tuple[str, str], ...]

    def __post_init__(self):
        if not isinstance(self.frames, tuple) or not self.frames:
            raise ValueError("Source identity must contain immutable frame metadata.")
        names = []
        for entry in self.frames:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError("Invalid source frame metadata.")
            name, size = entry
            if (not isinstance(name, str) or not name or name in {".", ".."}
                    or "/" in name or "\\" in name or "\0" in name or len(name.encode("utf-8")) > 255
                    or type(size) is not int or size < 0):
                raise ValueError("Source frames require plain filenames and non-negative sizes.")
            names.append(name)
        if len(set(names)) != len(names):
            raise ValueError("Duplicate source frame name.")
        expected = tuple(names[index] for index in sorted({0, len(names) // 2, len(names) - 1}))
        if not isinstance(self.samples, tuple) or len(self.samples) != len(expected):
            raise ValueError("Source identity requires first, middle and last sample hashes.")
        for entry, name in zip(self.samples, expected):
            if (not isinstance(entry, tuple) or len(entry) != 2 or entry[0] != name
                    or not isinstance(entry[1], str) or len(entry[1]) != 64
                    or any(char not in "0123456789abcdef" for char in entry[1])):
                raise ValueError("Invalid source sample hash.")


@dataclass(frozen=True)
class ClipIdentity:
    id: str
    reference: SequenceRef
    source: SourceIdentity | None = None


@dataclass(frozen=True)
class Crop:
    crop_enabled: bool = False
    crop_x: int = 0
    crop_y: int = 0
    crop_width: int | None = None
    crop_height: int | None = None
    crop_ratio: tuple[int, int] | None = None

    def __post_init__(self):
        object.__setattr__(self, "crop_ratio", validate_crop_ratio(
            self.crop_enabled, self.crop_width, self.crop_height, self.crop_ratio))

    @classmethod
    def of(cls, settings: RenderSettings) -> Crop:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **asdict(self))


@dataclass(frozen=True)
class PanZoom:
    pan_zoom_enabled: bool = False
    pan_zoom_start: tuple[int, int, int, int] | None = None
    pan_zoom_end: tuple[int, int, int, int] | None = None
    pan_zoom_motion: str = "ease_in_out"

    def __post_init__(self):
        start, end = normalize_pan_zoom(self.pan_zoom_enabled, self.pan_zoom_start,
                                        self.pan_zoom_end, self.pan_zoom_motion)
        object.__setattr__(self, "pan_zoom_start", start)
        object.__setattr__(self, "pan_zoom_end", end)

    @classmethod
    def of(cls, settings: RenderSettings) -> PanZoom:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **asdict(self))


@dataclass(frozen=True)
class Straighten:
    straighten_enabled: bool = False
    straighten_mode: str = "rotation"
    straighten_angle: float = 0.
    straighten_horizon: tuple[float, float, float, float] | None = None
    straighten_edge_a: tuple[float, float, float, float] | None = None
    straighten_edge_b: tuple[float, float, float, float] | None = None
    straighten_auto_fill: bool = True

    def __post_init__(self):
        for name, value in normalize_straighten(self).items():
            object.__setattr__(self, name, value)

    @classmethod
    def of(cls, settings: RenderSettings) -> Straighten:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **asdict(self))


@dataclass(frozen=True)
class Transform:
    transform_enabled: bool = False
    transform_position: tuple[float, float] = (0., 0.)
    transform_zoom: tuple[float, float] = (1., 1.)
    transform_rotation: float = 0.
    transform_flip_horizontal: bool = False
    transform_flip_vertical: bool = False
    transform_fill: bool = False
    transform_pieces: tuple[tuple[int, float, float, float, float, float, bool, bool, bool], ...] = ()

    def __post_init__(self):
        for name, value in normalize_transform(self).items():
            object.__setattr__(self, name, value)

    @classmethod
    def of(cls, settings: RenderSettings) -> Transform:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **{name: getattr(self, name) for name in self.__dataclass_fields__})


def migrate_level(data: dict) -> tuple[dict, dict]:
    """Version 19 and older: move Level's manual angle and flips to Transform with an identical picture.

    Returns the Straighten data without the moved values and the Transform fields that received them.
    """
    data = dict(data)
    flips = {"transform_flip_horizontal": data.pop("straighten_flip_horizontal", False),
             "transform_flip_vertical": data.pop("straighten_flip_vertical", False)}
    moved = {name: value for name, value in flips.items() if value is not False}
    mode, horizon = data.get("straighten_mode", "rotation"), data.get("straighten_horizon")
    angle = data.get("straighten_angle", 0.)
    if mode == "rotation" and horizon is None and angle != 0:
        moved.update(transform_rotation=angle, transform_fill=data.get("straighten_auto_fill", True))
        data["straighten_angle"] = 0.
    if moved:
        moved["transform_enabled"] = data.get("straighten_enabled", False)
        level = horizon is not None if mode == "rotation" else (
            data.get("straighten_edge_a") is not None and data.get("straighten_edge_b") is not None)
        if not level:
            data["straighten_enabled"] = False
    return data, moved


@dataclass(frozen=True)
class Warp:
    warp_enabled: bool = False
    warp_columns: int = 4
    warp_rows: int = 4
    warp_influence: float = .3
    warp_diffusion: float = .65
    warp_points: tuple[tuple[float, float, float, float], ...] = ()

    def __post_init__(self):
        object.__setattr__(self, "warp_points", normalize_warp(self))

    @classmethod
    def of(cls, settings: RenderSettings) -> Warp:
        return cls(**{name: getattr(settings, name) for name in cls.__dataclass_fields__})

    def apply(self, settings: RenderSettings) -> RenderSettings:
        return replace(settings, **asdict(self))


@dataclass(frozen=True)
class Lens:
    lens_profile: LensProfile | None = None
    lens_manual_enabled: bool = False
    lens_manual_amount: float = 0.
    lens_distortion_strength: float = 1.
    lens_vignetting_enabled: bool = True
    lens_vignetting_strength: float = 1.
    lens_tca_enabled: bool = True
    lens_tca_strength: float = 1.
    lens_auto_scale: bool = False

    def __post_init__(self):
        object.__setattr__(self, "lens_profile", normalize_lens(self))
        validate_lens(self)

    @classmethod
    def of(cls, settings: RenderSettings) -> Lens:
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
    trim_cuts: tuple[tuple[int, int], ...] = ()
    trim_splits: tuple[int, ...] = ()
    hold_seconds: float = 0.0
    hold_saved_seconds: float = 1.0
    deflicker_enabled: bool = False
    deflicker_strength: float = .7
    deflicker_window: int = 25
    deflicker_region: tuple[int, int, int, int] | None = None
    # Clean-up tools (docs/CLEANUP_TOOLS.md) share Deflicker's per-clip group; older files load the defaults.
    ramp_enabled: bool = False
    ramp_window: int = 31
    ramp_nodes: tuple[tuple[int, float], ...] = ()
    color_drift_enabled: bool = False
    color_drift_strength: float = 1.
    color_drift_window: int = 25
    color_drift_nodes: tuple[tuple[int, float], ...] = ()
    spots_enabled: bool = False
    spots: tuple[tuple[float, float, float], ...] = ()
    stabilize_enabled: bool = False
    stabilize_smoothing: int = 0
    stabilize_region: tuple[int, int, int, int] | None = None
    stabilize_fill: bool = True
    stabilize_nodes: tuple[tuple[int, int, float], ...] = ()
    denoise_enabled: bool = False
    denoise_frames: int = 3
    denoise_strength: float = .5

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

    clips: tuple[ClipIdentity, ...] = ()
    pan_zooms: tuple[tuple[SequenceRef, PanZoom], ...] = ()
    straightens: tuple[tuple[SequenceRef, Straighten], ...] = ()
    warps: tuple[tuple[SequenceRef, Warp], ...] = ()
    lenses: tuple[tuple[SequenceRef, Lens], ...] = ()
    sequence_order: tuple[SequenceRef, ...] = ()  # display order of included and excluded clips; () = not materialised
    # Source frame indices, so a marker stays on its picture when the clip is trimmed or cut; not a render setting.
    markers: tuple[tuple[SequenceRef, tuple[int, ...]], ...] = ()
    transforms: tuple[tuple[SequenceRef, Transform], ...] = ()

    def __post_init__(self):
        _validate_markers(self.markers)
        if self.sequence_order:
            self._normalise_sequence_order()
        if not isinstance(self.clips, tuple):
            raise ValueError("Clip identities must be an immutable tuple.")
        ids, refs = set(), set()
        for clip in self.clips:
            if not isinstance(clip, ClipIdentity) or not isinstance(clip.id, str):
                raise ValueError("Invalid clip identity.")
            try:
                valid_id = str(UUID(clip.id)) == clip.id
            except ValueError:
                valid_id = False
            if not valid_id:
                raise ValueError("Clip identity must be a canonical UUID.")
            if not isinstance(clip.reference, SequenceRef):
                raise ValueError("Invalid clip reference.")
            _sequence_ref_from_dict(asdict(clip.reference))
            if clip.source is not None:
                if not isinstance(clip.source, SourceIdentity):
                    raise ValueError("Invalid clip source identity.")
                ref = clip.reference
                if any(name != f"{ref.prefix}{ref.first_number + index:0{ref.digits}d}{ref.suffix}"
                       for index, (name, _) in enumerate(clip.source.frames)):
                    raise ValueError("Source filenames do not match their clip reference.")
            if clip.id in ids or clip.reference in refs:
                raise ValueError("Duplicate clip identity or reference; clips cannot be merged.")
            ids.add(clip.id)
            refs.add(clip.reference)
        additions = []
        for ref in self._referenced_clips():
            if ref not in refs:
                _sequence_ref_from_dict(asdict(ref))
                additions.append(ClipIdentity(str(uuid4()), ref))
                refs.add(ref)
        if additions:
            object.__setattr__(self, "clips", self.clips + tuple(additions))

    def _normalise_sequence_order(self):
        order = list(self.sequence_order)
        if len(order) > 10000:
            raise ValueError("Sequence order supports at most 10,000 clips.")
        if len(set(order)) != len(order):
            raise ValueError("Sequence order must not contain duplicates.")
        if len(set(self.selected_sequences)) != len(self.selected_sequences):
            raise ValueError("Selected sequences must not contain duplicates.")
        for ref in order:
            if not isinstance(ref, SequenceRef):
                raise ValueError("Invalid sequence order reference.")
            _sequence_ref_from_dict(asdict(ref))
        present = set(order)
        order.extend(ref for ref in self.selected_sequences if ref not in present)
        # Selected order is authoritative for included clips; excluded clips keep their slots.
        selected, refill = set(self.selected_sequences), iter(self.selected_sequences)
        order = [next(refill) if ref in selected else ref for ref in order]
        if len(order) > 10000:
            raise ValueError("Sequence order supports at most 10,000 clips.")
        # Canonical form: with nothing excluded the order adds nothing, so GUI, CLI and MCP edits stay equal.
        object.__setattr__(self, "sequence_order", tuple(order) if len(order) > len(selected) else ())

    @property
    def display_order(self) -> tuple[SequenceRef, ...]:
        if self.sequence_order:
            # Clips discovered after the order was saved (rescan, relink) follow it, excluded.
            ordered = set(self.sequence_order)
            return (*self.sequence_order, *(clip.reference for clip in self.clips if clip.reference not in ordered))
        selected = set(self.selected_sequences)
        return (*self.selected_sequences, *(clip.reference for clip in self.clips if clip.reference not in selected))

    @property
    def excluded_sequences(self) -> tuple[SequenceRef, ...]:
        selected = set(self.selected_sequences)
        return tuple(ref for ref in self.display_order if ref not in selected)

    def with_included(self, ref: SequenceRef, included: bool) -> Project:
        order = list(self.display_order)
        known = ref in order
        if not known:
            order.append(ref)
        wanted = set(self.selected_sequences) | {ref} if included else set(self.selected_sequences) - {ref}
        selected = tuple(item for item in order if item in wanted)
        if known and selected == self.selected_sequences:
            return self
        return replace(self, sequence_order=tuple(order), selected_sequences=selected)

    def _referenced_clips(self):
        return (*self.selected_sequences, *self.sequence_order, *(ref for ref, _ in self.crops),
                *(ref for ref, _ in self.timings), *(ref for ref, _ in self.pan_zooms), *(ref for ref, _ in self.straightens),
                *(ref for ref, _ in self.transforms),
                *(ref for ref, _ in self.warps), *(ref for ref, _ in self.lenses), *(ref for ref, _ in self.markers),
                *((self.active_sequence,) if self.active_sequence is not None else ()))

    def markers_for(self, ref: SequenceRef) -> tuple[int, ...]:
        return dict(self.markers).get(ref, ())

    def with_markers(self, ref: SequenceRef, frames) -> Project:
        markers = dict(self.markers)
        frames = tuple(sorted(set(frames)))
        if frames:
            markers[ref] = frames
        else:
            markers.pop(ref, None)
        return replace(self, markers=tuple(markers.items()))

    def known_refs(self) -> tuple[SequenceRef, ...]:
        return tuple(clip.reference for clip in self.clips)

    def with_clips(self, refs) -> Project:
        known = set(self.known_refs())
        additions = []
        for ref in refs:
            if ref not in known:
                additions.append(ClipIdentity(str(uuid4()), ref))
                known.add(ref)
        return replace(self, clips=self.clips + tuple(additions)) if additions else self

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
        order = list(self.display_order)
        index = order.index(ref)
        target = index + offset
        if not 0 <= target < len(order): return self
        order[index], order[target] = order[target], order[index]
        selected = set(self.selected_sequences)
        return replace(self, sequence_order=tuple(order),
                       selected_sequences=tuple(item for item in order if item in selected))

    def move_sequence_to(self, ref: SequenceRef, index: int) -> Project:
        """Drag-reorder in display order (excluded and offline clips included) as one rebuild."""
        order = list(self.display_order)
        order.remove(ref)
        order.insert(max(0, min(int(index), len(order))), ref)
        selected = set(self.selected_sequences)
        return replace(self, sequence_order=tuple(order),
                       selected_sequences=tuple(item for item in order if item in selected))

    def override_maps(self):
        return tuple(map(dict, (self.crops, self.timings, self.pan_zooms,
                               self.straightens, self.transforms, self.warps, self.lenses)))

    def settings_for(self, ref: SequenceRef, *, overrides=None) -> RenderSettings:
        settings = self.settings
        for values in self.override_maps() if overrides is None else overrides:
            override = values.get(ref)
            if override is not None:
                settings = override.apply(settings)
        return settings


def _validate_markers(markers) -> None:
    if not isinstance(markers, tuple):
        raise ValueError("Markers must be an immutable tuple.")
    refs = set()
    for entry in markers:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError("Invalid marker entry.")
        ref, frames = entry
        if not isinstance(ref, SequenceRef) or ref in refs:
            raise ValueError("Marker clip references must be unique sequence references.")
        refs.add(ref)
        if (not isinstance(frames, tuple) or not frames
                or any(type(frame) is not int or frame < 0 for frame in frames)
                or any(a >= b for a, b in zip(frames, frames[1:]))):
            raise ValueError("Markers must be a nonempty, sorted, unique tuple of non-negative source frames.")


class ProjectHistory:
    def __init__(self, project: Project | None = None, *, max_history: int = 100) -> None:
        if type(max_history) is not int or max_history < 1:
            raise ValueError("History limit must be a positive integer.")
        self.max_history = max_history
        self._undo: list[Project] = []
        self._redo: list[Project] = []
        self.current = project or Project()
        self._group = None  # None, or whether the open group has already pushed its undo step

    def begin_group(self) -> None:
        """Commits until end_group() form one undo step (a whole drag of a number field)."""
        self._group = False

    def end_group(self) -> None:
        self._group = None

    def commit(self, project: Project) -> None:
        if project == self.current:
            return
        if not self._group:
            self._undo.append(self.current)
            del self._undo[:-self.max_history]
            if self._group is False: self._group = True
        self.current = project
        self._redo.clear()

    def undo(self) -> Project:
        self._group = None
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


def serialized_project_text(project: Project) -> str:
    if type(project.combine_sequences) is not bool:
        raise ValueError("Combined output mode must be true or false.")
    settings = asdict(project.settings)
    render_settings_from_dict(settings)
    for _, crop in project.crops:
        render_settings_from_dict(asdict(crop))
    for _, timing in project.timings:
        render_settings_from_dict(asdict(timing))
    for _, pan_zoom in project.pan_zooms:
        render_settings_from_dict(asdict(pan_zoom))
    for _, straighten in project.straightens:
        render_settings_from_dict(asdict(straighten))
    for _, transform in project.transforms:
        render_settings_from_dict(asdict(transform))
    for _, lens in project.lenses:
        render_settings_from_dict(asdict(lens))
    for _, warp in project.warps:
        render_settings_from_dict(asdict(warp))
    payload = {
        "version": PROJECT_VERSION,
        "clips": [asdict(clip) for clip in project.clips],
        "combine_sequences": project.combine_sequences,
        "active_sequence": asdict(project.active_sequence) if project.active_sequence else None,
        "crops": [{"sequence": asdict(ref), "crop": asdict(crop)} for ref, crop in project.crops],
        "timings": [{"sequence": asdict(ref), "timing": asdict(timing)} for ref, timing in project.timings],
        "pan_zooms": [{"sequence": asdict(ref), "pan_zoom": asdict(pan_zoom)} for ref, pan_zoom in project.pan_zooms],
        "straightens": [{"sequence": asdict(ref), "straighten": asdict(straighten)} for ref, straighten in project.straightens],
        "transforms": [{"sequence": asdict(ref), "transform": asdict(transform)} for ref, transform in project.transforms],
        "lenses": [{"sequence": asdict(ref), "lens": asdict(lens)} for ref, lens in project.lenses],
        "warps": [{"sequence": asdict(ref), "warp": asdict(warp)} for ref, warp in project.warps],
        "input_folder": project.input_folder,
        "output_folder": project.output_folder,
        "settings": settings,
        "selected_sequences": [asdict(ref) for ref in project.selected_sequences],
    }
    if project.markers:
        payload["markers"] = [{"sequence": asdict(ref), "frames": list(frames)} for ref, frames in project.markers]
    if project.sequence_order:
        payload["sequence_order"] = [asdict(ref) for ref in project.sequence_order]
    return json.dumps(payload, indent=2)


def save_project(project: Project, path: Path | str, *, overwrite: bool = True) -> None:
    atomic_write_text(path, serialized_project_text(project), overwrite=overwrite)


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
    if version < 15:
        settings_data.pop("hold_saved_seconds", None)
    if version < 18:
        settings_data.pop("trim_cuts", None)
        settings_data.pop("trim_splits", None)
    if version < 10:
        settings_data.pop("crop_ratio", None)
    if version < 11:
        for name in PanZoom.__dataclass_fields__:
            settings_data.pop(name, None)
    if version < 12:
        for name in Straighten.__dataclass_fields__:
            settings_data.pop(name, None)
    if version < 14:
        for name in Lens.__dataclass_fields__:
            settings_data.pop(name, None)
    if version < 13:
        for name in Warp.__dataclass_fields__:
            settings_data.pop(name, None)
    if version < 20:
        settings_data, moved = migrate_level(settings_data)
        settings_data.update(moved)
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
    order_data = payload.get("sequence_order", []) if version >= 17 else []
    if not isinstance(order_data, list):
        raise ValueError("Sequence order must be a JSON array.")
    sequence_order = tuple(_sequence_ref_from_dict(item) for item in order_data)
    entries = payload.get("crops", [])
    if not isinstance(entries, list):
        raise ValueError("Sequence crops must be an array.")
    crops = {}
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("crop"), dict):
            raise ValueError("Invalid sequence crop.")
        ref = _sequence_ref_from_dict(item.get("sequence"))
        if ref in crops:
            raise ValueError("Duplicate sequence crop settings.")
        crop_data = dict(item["crop"])
        if version < 10:
            crop_data.pop("crop_ratio", None)
        crops[ref] = Crop.of(render_settings_from_dict(crop_data))
    active = payload.get("active_sequence")
    entries = payload.get("timings", [])
    if not isinstance(entries, list):
        raise ValueError("Sequence timings must be an array.")
    timings = {}
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("timing"), dict):
            raise ValueError("Invalid sequence timing.")
        ref = _sequence_ref_from_dict(item.get("sequence"))
        if ref in timings:
            raise ValueError("Duplicate sequence timing settings.")
        timing_data = dict(item["timing"])
        if version < 15:
            timing_data.pop("hold_saved_seconds", None)
        if version < 18:
            timing_data.pop("trim_cuts", None)
            timing_data.pop("trim_splits", None)
        timings[ref] = Timing.of(render_settings_from_dict(timing_data))
    entries = payload.get("pan_zooms", []) if version >= 11 else []
    if not isinstance(entries, list):
        raise ValueError("Sequence Pan & Zoom settings must be an array.")
    pan_zooms = {}
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"sequence", "pan_zoom"} or not isinstance(item["pan_zoom"], dict):
            raise ValueError("Invalid sequence Pan & Zoom settings.")
        ref = _sequence_ref_from_dict(item["sequence"])
        if ref in pan_zooms or item["pan_zoom"].keys() - PanZoom.__dataclass_fields__.keys():
            raise ValueError("Duplicate or invalid sequence Pan & Zoom settings.")
        pan_zooms[ref] = PanZoom(**item["pan_zoom"])
    entries = payload.get("straightens", []) if version >= 12 else []
    if not isinstance(entries, list):
        raise ValueError("Sequence Straighten settings must be an array.")
    straightens, transforms = {}, {}
    legacy = {"straighten_flip_horizontal", "straighten_flip_vertical"} if version < 20 else set()
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"sequence", "straighten"} or not isinstance(item["straighten"], dict):
            raise ValueError("Invalid sequence Straighten settings.")
        ref = _sequence_ref_from_dict(item["sequence"])
        if ref in straightens or item["straighten"].keys() - Straighten.__dataclass_fields__.keys() - legacy:
            raise ValueError("Duplicate or invalid sequence Straighten settings.")
        data = item["straighten"]
        if version < 20:
            # The clip's old Straighten replaced every default Level value, its flips and angle included.
            data, moved = migrate_level(data)
            transform = Transform(**moved)
            if transform != Transform.of(settings):
                transforms[ref] = transform
        straightens[ref] = Straighten(**data)
    entries = payload.get("transforms", []) if version >= 20 else []
    if not isinstance(entries, list):
        raise ValueError("Sequence Transform settings must be an array.")
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"sequence", "transform"} or not isinstance(item["transform"], dict):
            raise ValueError("Invalid sequence Transform settings.")
        ref = _sequence_ref_from_dict(item["sequence"])
        if ref in transforms or item["transform"].keys() - Transform.__dataclass_fields__.keys():
            raise ValueError("Duplicate or invalid sequence Transform settings.")
        transforms[ref] = Transform(**item["transform"])
    entries = payload.get("warps", []) if version >= 13 else []
    if not isinstance(entries, list):
        raise ValueError("Sequence Warp settings must be an array.")
    warps = {}
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"sequence", "warp"} or not isinstance(item["warp"], dict):
            raise ValueError("Invalid sequence Warp settings.")
        ref = _sequence_ref_from_dict(item["sequence"])
        if ref in warps or item["warp"].keys() - Warp.__dataclass_fields__.keys():
            raise ValueError("Duplicate or invalid sequence Warp settings.")
        warps[ref] = Warp(**item["warp"])
    entries = payload.get("lenses", []) if version >= 14 else []
    if not isinstance(entries, list):
        raise ValueError("Sequence Lens settings must be an array.")
    lenses = {}
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"sequence", "lens"} or not isinstance(item["lens"], dict):
            raise ValueError("Invalid sequence Lens settings.")
        ref = _sequence_ref_from_dict(item["sequence"])
        if ref in lenses or item["lens"].keys() - Lens.__dataclass_fields__.keys():
            raise ValueError("Duplicate or invalid sequence Lens settings.")
        lenses[ref] = Lens(**item["lens"])
    entries = payload.get("markers", []) if version >= 19 else []
    if not isinstance(entries, list):
        raise ValueError("Sequence markers must be an array.")
    markers = []
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"sequence", "frames"} or not isinstance(item["frames"], list):
            raise ValueError("Invalid sequence markers.")
        markers.append((_sequence_ref_from_dict(item["sequence"]), tuple(item["frames"])))
    combined = payload.get("combine_sequences", False) if version >= 7 else False
    if type(combined) is not bool:
        raise ValueError("Combined output mode must be true or false.")
    if len(set(refs)) != len(refs):
        raise ValueError("Selected sequences must not contain duplicates.")
    active_ref = _sequence_ref_from_dict(active) if active is not None else None
    clips = ()
    if version >= 8:
        entries = payload.get("clips")
        if not isinstance(entries, list):
            raise ValueError("Clip identities must be an array.")
        identities = []
        for item in entries:
            required_fields = {"id", "reference", "source"} if version >= 9 else {"id", "reference"}
            if not isinstance(item, dict) or set(item) != required_fields:
                raise ValueError("Invalid clip identity entry.")
            source = item.get("source")
            if source is not None:
                if (not isinstance(source, dict) or set(source) != {"frames", "samples"}
                        or not isinstance(source["frames"], list) or not isinstance(source["samples"], list)
                        or any(not isinstance(entry, list) for entry in source["frames"] + source["samples"])):
                    raise ValueError("Invalid source identity entry.")
                source = SourceIdentity(tuple(map(tuple, source["frames"])), tuple(map(tuple, source["samples"])))
            identities.append(ClipIdentity(item["id"], _sequence_ref_from_dict(item["reference"]), source))
        clips = tuple(identities)
        registered = {clip.reference for clip in clips}
        required = {*refs, *sequence_order, *crops, *timings, *pan_zooms, *straightens, *transforms, *warps, *lenses,
                    *(ref for ref, _ in markers)}
        if active_ref is not None:
            required.add(active_ref)
        if not required <= registered:
            raise ValueError("Clip identities are missing project references.")
    return Project(
        clips=clips,
        combine_sequences=combined,
        active_sequence=active_ref,
        crops=tuple(crops.items()),
        timings=tuple(timings.items()),
        pan_zooms=tuple(pan_zooms.items()),
        straightens=tuple(straightens.items()),
        transforms=tuple(transforms.items()),
        warps=tuple(warps.items()),
        lenses=tuple(lenses.items()),
        input_folder=payload.get("input_folder", ""),
        output_folder=payload.get("output_folder", ""),
        settings=settings,
        selected_sequences=refs,
        sequence_order=sequence_order,
        markers=tuple(markers),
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
    if any(type(value) is not int for value in (ref.first_number, ref.digits)) or not 1 <= ref.digits <= 255:
        raise ValueError("Sequence numbers must be integers and digits must be between 1 and 255.")
    if any(char in value for value in (ref.prefix, ref.suffix) for char in ("/", "\\", "\0")):
        raise ValueError("Sequence filenames must not contain paths.")
    filename_bytes = len(ref.prefix.encode("utf-8")) + len(ref.suffix.encode("utf-8"))
    if filename_bytes + max(ref.digits, len(str(ref.first_number))) > 255:
        raise ValueError("Sequence filenames exceed the 255-byte filename limit.")
    return ref
