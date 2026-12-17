"""Display-independent editing, scanning and guarded project persistence."""
from __future__ import annotations

from contextlib import contextmanager
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import hashlib
from pathlib import Path
import threading
from uuid import uuid4

from . import cuts
from ._storage import PublishedFileError
from .framing import fit_ratio, normalize_ratio, resize_rect
from .straighten import horizon_angle
from .engine import RenderSettings, Sequence, TimingMap, find_sequences, render_settings_from_dict, scan_tree
from .project import (Crop, PanZoom, Straighten, Transform, Warp, Lens, Project, ProjectHistory, SequenceRef, Timing, _sequence_ref_from_dict,
                      load_project, save_project, serialized_project_text)


def lens_catalog(camera=None):
    """List bundled camera/lens choices without inspecting or editing a project."""
    from .lens import camera_choices, camera_lenses
    cameras = camera_choices()
    if camera is None:
        return {"cameras": [{"name": f"{item['maker']} {item['model']}", **item} for item in cameras]}
    if not isinstance(camera, str):
        raise ValueError("Camera must be a catalog camera name.")
    selected = next((item for item in cameras if f"{item['maker']} {item['model']}" == camera), None)
    if selected is None:
        raise ValueError("Unknown camera; choose a name from lens-catalog.")
    return {"camera": camera, "lenses": list(camera_lenses(selected))}


def with_lens_selection(metadata, selection=None):
    """Attach an explicit portable calibration; leave the project unchanged."""
    if selection is None:
        return metadata
    selection = _edit_object(selection, {"camera", "lens", "focal"}, "lens_selection")
    if set(selection) != {"camera", "lens", "focal"}:
        raise ValueError("Lens selection requires camera, lens and focal.")
    if not all(isinstance(selection[key], str) for key in ("camera", "lens")):
        raise ValueError("Camera and lens must be catalog names.")
    from .lens import select_lens_profile
    profile = select_lens_profile(selection["camera"], selection["lens"], selection["focal"],
        (metadata.get("width"), metadata.get("height")), manual=True, aperture=metadata.get("aperture"))
    return {**metadata, "selected_lens_profile": asdict(profile)}


def project_timeline(project, sequences, *, clip_id=None):
    """Use the same checked-clip timeline for GUI and automation navigation."""
    from .timeline import build_timeline
    return build_timeline(project, sequences, clip_id=clip_id)


def preview_target(session, *, clip_id=None, output_frame=0, timeline=False):
    """Resolve a clip or output-clock preview identically for CLI and MCP."""
    if type(timeline) is not bool or timeline == (clip_id is not None):
        raise ValueError("Choose exactly one clip_id or timeline:true for preview.")
    if timeline:
        clock = project_timeline(session.current, session.sequences)
        frame = clock.locate(output_frame)
        position = {"output_frame": output_frame, "output_frames": clock.output_frames,
                    "clip_id": frame.span.clip_id, "local_frame": frame.local_frame,
                    "source_index": frame.source_index, "hold": frame.hold}
        return frame.span.sequence, frame.local_frame, position
    ref = session.resolve_clip(clip_id)
    sequence = next((seq for seq in session.sequences if SequenceRef.of(seq) == ref), None)
    if sequence is None:
        raise ValueError("Clip is offline. Relink and scan before requesting a frame.")
    return sequence, output_frame, None


def timeline_inspect(project, sequences, *, clip_id=None, output_frame=None):
    timeline = project_timeline(project, sequences, clip_id=clip_id)
    result = {
        "mode": "single" if clip_id is not None or not project.combine_sequences else "combined",
        "output_fps": timeline.output_fps, "output_frames": timeline.output_frames,
        "duration": timeline.duration,
        "spans": [{"clip_id": span.clip_id, "reference": asdict(span.reference),
                   "start_frame": span.start_frame, "end_frame": span.end_frame,
                   "moving_frames": span.timing.moving_frames,
                   "hold_frames": span.timing.output_frames - span.timing.moving_frames}
                  for span in timeline.spans],
    }
    if output_frame is not None:
        frame = timeline.locate(output_frame)
        result["position"] = {"output_frame": output_frame, "clip_id": frame.span.clip_id,
                              "local_frame": frame.local_frame, "source_index": frame.source_index,
                              "hold": frame.hold}
    return result


def _transform_report(settings):
    """A clip's Transform values and its piece overrides, keyed as in transform piece edits."""
    from .transform import transform_values
    return {"enabled": settings.transform_enabled, **transform_values(settings)._asdict(),
            "pieces": [{"piece": entry[0], **transform_values(settings, entry[0])._asdict()}
                       for entry in settings.transform_pieces]}


class ConflictError(ValueError):
    """An edit or save was based on a state that is no longer current."""


def _project_refs(project):
    return list(project.known_refs())


def scan_project(project: Project, cancelled=None):
    root = project.input_folder
    sequences = scan_tree(root, cancelled) if root else []
    refs = set(_project_refs(project))
    external = {Path(ref.directory) for ref in refs} - {Path(root)}
    for folder in sorted(external):
        if not root or folder.parent != Path(root):
            sequences.extend(seq for seq in find_sequences(folder, cancelled) if SequenceRef.of(seq) in refs)
    sequences = _recorded_sequences(project, sequences, cancelled)
    overrides = project.override_maps()
    for sequence in sequences:
        TimingMap(project.settings_for(SequenceRef.of(sequence), overrides=overrides), sequence.frame_count).output_frames
    return sequences


def _recorded_sequences(project, detected, cancelled=None):
    """Keep missing frames offline instead of admitting shortened clips or fragments."""
    recorded = [clip for clip in project.clips if clip.source is not None]
    expected = {(clip.reference.directory, name) for clip in recorded for name, _ in clip.source.frames}
    sequences = [sequence for sequence in detected
                 if not any((str(sequence.directory), frame.name) in expected for frame in sequence.frames)]
    for clip in recorded:
        if cancelled and cancelled():
            raise CancelledError()
        ref = clip.reference
        frames = tuple(Path(ref.directory) / name for name, _ in clip.source.frames)
        try:
            complete = True
            for path, (_, size) in zip(frames, clip.source.frames):
                if cancelled and cancelled():
                    raise CancelledError()
                if not path.is_file() or path.stat().st_size != size:
                    complete = False
                    break
        except OSError:
            complete = False
        if complete:
            sequences.append(Sequence(Path(ref.directory), ref.prefix, ref.suffix, ref.first_number, ref.digits, frames))
    positions = {SequenceRef.of(sequence): index for index, sequence in enumerate(detected)}
    return sorted(sequences, key=lambda sequence: positions.get(SequenceRef.of(sequence), len(detected)))


def missing_source_paths(project, sequences):
    available = {SequenceRef.of(sequence) for sequence in sequences}
    paths = list(dict.fromkeys(ref.directory for ref in project.known_refs() if ref not in available))
    if project.input_folder and project.input_folder not in paths and not Path(project.input_folder).is_dir():
        paths.insert(0, project.input_folder)
    return [path for path in paths if not any(Path(path) != Path(other) and Path(path).is_relative_to(other)
                                            for other in paths)]


def import_folder(project: Project, root: Path | str, cancelled=None):
    root = str(Path(root).expanduser().resolve())
    if not Path(root).is_dir():
        raise ValueError("Choose a readable image folder to scan.")
    if root == project.input_folder:
        return project, scan_project(project, cancelled)
    sequences = scan_tree(root, cancelled)
    project = replace(project, input_folder=root, selected_sequences=tuple(map(SequenceRef.of, sequences)),
                      active_sequence=None, crops=(), timings=(), pan_zooms=(), straightens=(), transforms=(), warps=(), lenses=(), clips=(), sequence_order=(), markers=()).with_clips(map(SequenceRef.of, sequences))
    for sequence in sequences:
        TimingMap(project.settings, sequence.frame_count).output_frames
    return _auto_lens_profiles(project, sequences, cancelled), sequences


def _auto_lens_profiles(project: Project, sequences, cancelled=None) -> Project:
    """Apply an unambiguous detected lens profile to each new clip, like darktable; a preference turns this off."""
    from .preferences import runtime_values
    if not runtime_values().get("lens-auto-apply", True):
        return project
    from .lens import detected_lens_profile
    from .metadata import inspect_file
    lenses = []
    for sequence in sequences:
        if cancelled and cancelled():
            raise CancelledError()
        try:
            metadata = inspect_file(sequence.frames[0])
            last = inspect_file(sequence.frames[-1]) if len(sequence.frames) > 1 else metadata
            profile = detected_lens_profile(metadata, (metadata["width"], metadata["height"]))
        except (OSError, ValueError, KeyError):
            continue  # detection is a convenience; unreadable metadata never blocks an import
        identity = ("camera_make", "camera_model", "lens", "focal_length_mm", "width", "height")
        if profile is None or any(metadata.get(key) != last.get(key) for key in identity):
            continue  # zooming or changing lens during the shoot: export validation would reject one profile
        if metadata.get("aperture") != last.get("aperture"):
            profile = replace(profile, vignetting=None, aperture=None)  # vignetting depends on the f-number
        lenses.append((SequenceRef.of(sequence), replace(Lens.of(project.settings), lens_profile=profile)))
    return replace(project, lenses=tuple(lenses)) if lenses else project


def project_from_editor(base: Project, settings: RenderSettings, known_refs, checked_refs,
                        active_ref, input_folder: str, output_folder: str, combine_sequences: bool) -> Project:
    """Collect one UI edit without dropping offline, deselected or reordered clips."""
    settings = render_settings_from_dict(asdict(settings))
    known_refs = tuple(known_refs)
    known = set(known_refs)
    checked = tuple(checked_refs)
    checked_set = set(checked)
    selected = [ref for ref in base.selected_sequences if ref not in known or ref in checked_set]
    selected_set = set(selected)
    selected.extend(ref for ref in checked if ref not in selected_set)
    # Newly checked clips land at their display slot, not at the end.
    display = base.display_order
    final = set(selected)
    displayed = set(display)
    selected = [ref for ref in display if ref in final] + [ref for ref in selected if ref not in displayed]
    crops = dict(base.crops)
    default_crop = Crop.of(base.settings)
    if active_ref in known:
        crop = Crop.of(settings)
        if crop == default_crop:
            crops.pop(active_ref, None)
        else:
            crops[active_ref] = crop
    timings = dict(base.timings)
    default_timing = Timing.of(base.settings if active_ref is not None else settings)
    if active_ref is not None:
        timing = Timing.of(settings)
        if timing == default_timing:
            timings.pop(active_ref, None)
        else:
            timings[active_ref] = timing
    pan_zooms = dict(base.pan_zooms)
    default_pan_zoom = PanZoom.of(base.settings)
    if active_ref in known:
        pan_zoom = PanZoom.of(settings)
        if pan_zoom == default_pan_zoom:
            pan_zooms.pop(active_ref, None)
        else:
            pan_zooms[active_ref] = pan_zoom
    straightens = dict(base.straightens)
    default_straighten = Straighten.of(base.settings)
    if active_ref in known:
        straighten = Straighten.of(settings)
        if straighten == default_straighten:
            straightens.pop(active_ref, None)
        else:
            straightens[active_ref] = straighten
    transforms = dict(base.transforms)
    default_transform = Transform.of(base.settings)
    if active_ref in known:
        transform = Transform.of(settings)
        if transform == default_transform:
            transforms.pop(active_ref, None)
        else:
            transforms[active_ref] = transform
    warps = dict(base.warps)
    default_warp = Warp.of(base.settings)
    if active_ref in known:
        warp = Warp.of(settings)
        if warp == default_warp:
            warps.pop(active_ref, None)
        else:
            warps[active_ref] = warp
    lenses = dict(base.lenses)
    default_lens = Lens.of(base.settings)
    if active_ref in known:
        lens = Lens.of(settings)
        if lens == default_lens:
            lenses.pop(active_ref, None)
        else:
            lenses[active_ref] = lens
    defaults = default_lens.apply(default_warp.apply(default_transform.apply(default_straighten.apply(default_pan_zoom.apply(default_timing.apply(default_crop.apply(settings)))))))
    return Project(input_folder, output_folder, defaults,
                   tuple(selected), tuple(crops.items()), active_ref, tuple(timings.items()),
                   combine_sequences, base.clips, tuple(pan_zooms.items()), tuple(straightens.items()), tuple(warps.items()), tuple(lenses.items()),
                   # Keep unchecked clips in their display slot (normalisation drops an order with none excluded).
                   sequence_order=base.sequence_order or display, markers=base.markers,
                   transforms=tuple(transforms.items())).with_clips(known_refs)


def _edit_object(value, allowed, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object.")
    unknown = value.keys() - allowed
    if unknown:
        raise ValueError(f"Unknown {label} fields: {', '.join(sorted(unknown))}.")
    return value


def _edited_settings(settings: RenderSettings, fields: dict) -> RenderSettings:
    values = {**asdict(settings), **fields}
    if 'straighten_horizon' in fields and fields['straighten_horizon'] is not None and 'straighten_angle' not in fields:
        values['straighten_angle'] = horizon_angle(fields['straighten_horizon'])
    elif 'straighten_angle' in fields and 'straighten_horizon' not in fields:
        values['straighten_horizon'] = None
    ratio = normalize_ratio(values["crop_ratio"])
    dimensions = fields.keys() & {"crop_width", "crop_height"}
    if ratio is not None:
        for name in ("crop_x", "crop_y", "crop_width", "crop_height"):
            value = values[name]
            minimum = 0 if name in {"crop_x", "crop_y"} else 2
            if (value is None and minimum == 0) or (value is not None and (type(value) is not int or value < minimum)):
                raise ValueError(f"{name} must be an integer of at least {minimum}.")
        x, y = values["crop_x"], values["crop_y"]
        width, height = values["crop_width"], values["crop_height"]
        rect = None
        if len(dimensions) == 1:
            name = next(iter(dimensions))
            if values[name] is not None:
                rect = resize_rect((x, y, width or 2, height or 2), None,
                                   name.removeprefix("crop_"), values[name], ratio)
        elif not dimensions and "crop_ratio" in fields and ratio != settings.crop_ratio:
            if width is not None and height is not None:
                rect = fit_ratio((x, y, width, height), (x + width, y + height), ratio)
        if rect is not None:
            values.update(zip(("crop_x", "crop_y", "crop_width", "crop_height"), rect))
    values["crop_ratio"] = ratio
    return render_settings_from_dict(values)


def apply_edit(session: ProjectSession, patch, *, expected_revision=None) -> Project:
    """Apply one validated semantic edit atomically, using the initial clip list."""
    with session._lock:
        session._check_revision(expected_revision)
        patch = _edit_object(patch, {"settings", "output_folder", "combine_sequences", "select", "view", "clip", "crop", "timing", "pan_zoom", "straighten", "transform", "warp", "lens", "markers", "framing_transfer"}, "edit")
        refs = session._known_refs()
        known = set(refs)
        identities = {clip.id: clip.reference for clip in session.current.clips}

        def clip(value):
            if type(value) is int:
                if 1 <= value <= len(refs):
                    return refs[value - 1]
                raise ValueError("Clip index is outside the displayed 1-based clip list.")
            if isinstance(value, dict):
                ref = _sequence_ref_from_dict(value)
                if ref in known:
                    return ref
                raise ValueError("Clip reference is not present in this project or catalog.")
            if isinstance(value, str):
                if value not in identities:
                    raise ValueError("Unknown clip ID in this project.")
                return identities[value]
            raise ValueError("A clip must be a 1-based index, a complete reference object or a persisted clip ID.")

        if "framing_transfer" in patch:
            if set(patch) != {"framing_transfer"}:
                raise ValueError("Framing transfer must be a separate edit.")
            transfer = _edit_object(patch["framing_transfer"], {"source", "targets", "tools"}, "framing_transfer")
            if set(transfer) != {"source", "targets", "tools"}:
                raise ValueError("Framing transfer requires source, targets and tools.")
            if not isinstance(transfer["targets"], list):
                raise ValueError("Framing transfer targets must be an array of clip selectors.")
            tools = transfer["tools"]
            if (not isinstance(tools, list) or not all(isinstance(tool, str) for tool in tools)
                    or len(set(tools)) != len(tools)):
                raise ValueError("Framing transfer tools must be an array of unique tool names.")
            from .framing_transfer import transfer_framing
            candidate = transfer_framing(session.current, clip(transfer["source"]),
                [clip(value) for value in transfer["targets"]], tools, session.sequences)
            session.commit(candidate)
            return session.current

        if "clip" in patch and not (CLIP_EDITS & patch.keys()):
            raise ValueError("clip is only used with crop, timing, pan_zoom, straighten, transform, warp, lens or markers edits.")
        project = session.current
        if "settings" in patch:
            settings = _edit_object(patch["settings"], RenderSettings.__dataclass_fields__.keys(), "settings")
            project = replace(project, settings=_edited_settings(project.settings, settings))
        if "output_folder" in patch:
            if not isinstance(patch["output_folder"], str):
                raise ValueError("output_folder must be text.")
            output = patch["output_folder"]
            project = replace(project, output_folder=str(Path(output).expanduser().resolve()) if output else "")
        if "combine_sequences" in patch:
            if type(patch["combine_sequences"]) is not bool:
                raise ValueError("combine_sequences must be true or false.")
            project = replace(project, combine_sequences=patch["combine_sequences"])
        selected = project.selected_sequences
        if "select" in patch:
            if not isinstance(patch["select"], list):
                raise ValueError("select must be an array of clip indices or reference objects, in export order.")
            selected = tuple(clip(value) for value in patch["select"])
        viewed = project.active_sequence
        if "view" in patch:
            viewed = None if patch["view"] is None else clip(patch["view"])
        candidate = ProjectSession(project, max_history=1)
        candidate.sequences = session.sequences
        if CLIP_EDITS & patch.keys():
            if "clip" not in patch:
                raise ValueError("Crop, timing, Pan & Zoom, Straighten, Transform, Warp, Lens and markers edits require a clip.")
            ref = clip(patch["clip"])
            models = (("timing", Timing, "timings"), ("crop", Crop, "crops"), ("pan_zoom", PanZoom, "pan_zooms"),
                      ("straighten", Straighten, "straightens"), ("transform", Transform, "transforms"),
                      ("warp", Warp, "warps"), ("lens", Lens, "lenses"))
            fields = {}
            current_settings = candidate.current.settings_for(ref)
            for name, model, _ in models:
                if name not in patch:
                    continue
                edit = patch[name]
                if name == "pan_zoom" and isinstance(edit, dict) and "swap" in edit:
                    if set(edit) != {"swap"} or edit["swap"] is not True:
                        raise ValueError("Pan & Zoom swap must be true and cannot accompany other Pan & Zoom fields.")
                    edit = {"pan_zoom_start": current_settings.pan_zoom_end,
                            "pan_zoom_end": current_settings.pan_zoom_start}
                if name == "timing" and isinstance(edit, dict) and edit.keys() & CUT_ACTIONS:
                    edit = _cut_action(edit, current_settings, _frame_count(candidate, ref))
                    fields["transform_pieces"] = edit.pop("transform_pieces")  # overrides follow their pieces
                if name == "transform" and isinstance(edit, dict) and "piece" in edit:
                    edit = _transform_piece(edit, current_settings, _frame_count(candidate, ref))
                fields.update(_edit_object(edit, model.__dataclass_fields__.keys(), name))
            if fields.keys() & {"trim_start", "trim_end"} and not fields.keys() & {"trim_cuts", "trim_splits"}:
                # Moving In/Out keeps existing cuts valid instead of rejecting the edit.
                moved = _edited_settings(replace(current_settings, trim_cuts=(), trim_splits=()), fields)
                fitted = cuts.normalize(replace(moved, trim_cuts=current_settings.trim_cuts,
                                                trim_splits=current_settings.trim_splits), _frame_count(candidate, ref))
                fields.update(trim_cuts=fitted.trim_cuts, trim_splits=fitted.trim_splits,
                              transform_pieces=fitted.transform_pieces)
            settings = _edited_settings(current_settings, fields)
            candidate._validate_edit(ref, settings)
            updates = {}
            for name, model, attribute in models:
                if name in patch or (name == "transform" and "timing" in patch):
                    overrides = dict(getattr(candidate.current, attribute))
                    value = model.of(settings)
                    if value == model.of(candidate.current.settings):
                        overrides.pop(ref, None)
                    else:
                        overrides[ref] = value
                    updates[attribute] = tuple(overrides.items())
            candidate.commit(replace(candidate.current, **updates))
            if "markers" in patch:
                candidate.commit(candidate.current.with_markers(
                    ref, _marker_action(patch["markers"], candidate.current.markers_for(ref), _frame_count(candidate, ref))))
        candidate.view(viewed)
        candidate.select(selected)
        candidate._validate_catalog()
        session.commit(candidate.current)
        return session.current


CLIP_EDITS = {"crop", "timing", "pan_zoom", "straighten", "transform", "warp", "lens", "markers"}
CUT_ACTIONS = {"split", "remove_piece", "restore_cut", "clear_cuts", "ripple", "roll", "slip", "slide"}
_TRIM_KEYS = {"ripple": {"boundary", "side", "delta"}, "roll": {"boundary", "delta"},
              "slip": {"piece", "delta"}, "slide": {"piece", "delta"}}


def _frame_count(session, ref):
    """Source frame count of an online clip, or None when it is offline."""
    return next((seq.frame_count for seq in session.sequences if SequenceRef.of(seq) == ref), None)


def _marker_action(edit, current, frame_count):
    """Resolve one exclusive markers action to the clip's new zero-based source frames."""
    if not isinstance(edit, dict) or len(edit) != 1 or not edit.keys() <= {"add", "remove", "set", "clear"}:
        raise ValueError("markers takes exactly one action: add, remove or set (arrays of zero-based source frames) or clear:true.")
    (action, frames), = edit.items()
    if action == "clear":
        if frames is not True:
            raise ValueError("markers clear must be true.")
        return ()
    if not isinstance(frames, list) or any(type(frame) is not int for frame in frames):
        raise ValueError(f"markers {action} takes an array of zero-based source frame numbers.")
    if action == "remove":
        frames = set(frames)
        return tuple(frame for frame in current if frame not in frames)
    if frame_count is None:
        raise ValueError("Adding or setting markers requires the clip's source frames to be online.")
    outside = [frame for frame in frames if not 0 <= frame < frame_count]
    if outside:
        raise ValueError(f"Marker frame {outside[0]} is outside the clip's source frames 0..{frame_count - 1}.")
    return (*current, *frames) if action == "add" else tuple(frames)


def _cut_action(edit, settings, frame_count):
    """Translate an exclusive timing cut action into the timing fields it changes."""
    if len(edit) != 1:
        raise ValueError("A timing cut action (split, remove_piece, restore_cut, clear_cuts, ripple, roll, slip, slide) must be the only timing field.")
    (action, frame), = edit.items()
    if action == "clear_cuts":
        if frame is not True:
            raise ValueError("clear_cuts must be true.")
        result = cuts.clear_cuts(settings)
    elif action in _TRIM_KEYS:
        if frame_count is None:
            raise ValueError("Cut editing requires the clip's source frames to be online.")
        if type(frame) is not dict or set(frame) != _TRIM_KEYS[action]:
            raise ValueError(f"{action} takes an object with exactly: {', '.join(sorted(_TRIM_KEYS[action]))}.")
        result = getattr(cuts, action)(settings, frame_count, **frame)
    else:
        if frame_count is None:
            raise ValueError("Cut editing requires the clip's source frames to be online.")
        if type(frame) is not int:
            raise ValueError(f"{action} takes a zero-based source frame number.")
        result = getattr(cuts, action)(settings, frame_count, frame)
    return {name: getattr(result, name) for name in ("trim_start", "trim_end", "trim_cuts", "trim_splits", "transform_pieces")}


_PIECE_VALUES = {"x", "y", "zoom_x", "zoom_y", "rotation", "flip_horizontal", "flip_vertical", "fill"}


def _transform_piece(edit, settings, frame_count):
    """Translate a Transform piece override (values) or reset into the clip's transform_pieces."""
    from .engine import TimingMap
    from .transform import transform_values, with_piece
    if set(edit) not in ({"piece", "values"}, {"piece", "reset"}):
        raise ValueError("A Transform piece edit takes exactly piece with values (an object) or reset:true.")
    piece = edit["piece"]
    if frame_count is None:
        raise ValueError("Transform piece overrides require the clip's source frames to be online.")
    count = len(TimingMap(settings, frame_count).pieces)
    if type(piece) is not int or not 0 <= piece < count:
        raise ValueError(f"Transform piece must be a zero-based piece index from 0 to {count - 1}.")
    if "reset" in edit:
        if edit["reset"] is not True:
            raise ValueError("Transform piece reset must be true.")
        return {"transform_pieces": with_piece(settings, piece, None)}
    values = _edit_object(edit["values"], _PIECE_VALUES, "Transform piece values")
    current = transform_values(settings, piece)._asdict()
    return {"transform_pieces": with_piece(settings, piece, tuple({**current, **values}.values()))}


def _fingerprint(path):
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return None


@contextmanager
def _project_lock(path):
    # shortcut: flock coordinates local Linux writers; add a platform lock before non-Linux releases.
    import fcntl
    with (path.parent / f".{path.name}.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class ProjectFile:
    """Track one loaded/saved file; unrelated writers are checked by content hash."""

    def __init__(self, path: Path | str):
        self.path = Path(path).expanduser().resolve()
        self.fingerprint = None
        self.loaded = False

    def load(self) -> Project:
        before = _fingerprint(self.path)
        project = load_project(self.path)
        if before != _fingerprint(self.path):
            raise ConflictError("Project changed while opening; reopen it before editing.")
        self.fingerprint, self.loaded = before, True
        return project

    def save(self, project: Project, *, overwrite: bool = False) -> None:
        if type(overwrite) is not bool:
            raise ValueError("Overwrite permission must be true or false.")
        if self.path.suffix != ".tlmaker":
            raise ValueError("Project files must use the .tlmaker extension.")
        with _project_lock(self.path):
            current = _fingerprint(self.path)
            if self.loaded:
                if current is not None and current != self.fingerprint:
                    raise ConflictError("Project changed on disk; reopen it or save to a new file.")
            elif current is not None and not overwrite:
                raise FileExistsError(f"Project already exists: {self.path}. Explicit overwrite is required.")
            # Non-cooperating external writers can still race a checked replacement.
            try:
                save_project(project, self.path, overwrite=current is not None)
            except PublishedFileError:
                # Track our published bytes, never a later writer's replacement.
                self.fingerprint = hashlib.sha256(serialized_project_text(project).encode("utf-8")).hexdigest()
                self.loaded = True
                raise
            self.fingerprint, self.loaded = _fingerprint(self.path), True


class ProjectSession(ProjectHistory):
    """One editor session with persisted clip IDs and session-local revisions."""

    def __init__(self, project: Project | None = None, *, max_history: int = 100):
        super().__init__(project, max_history=max_history)
        self.session_id = str(uuid4())
        self.revision = 0
        self.sequences = ()
        self.file: ProjectFile | None = None
        self._lock = threading.RLock()

    @classmethod
    def open(cls, path):
        file = ProjectFile(path)
        session = cls(file.load())
        session.file = file
        return session

    def _check_revision(self, expected_revision):
        if expected_revision is not None:
            if type(expected_revision) is not int or expected_revision != self.revision:
                raise ConflictError(f"Stale project revision: expected {expected_revision}, current {self.revision}.")

    def commit(self, project, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if project != self.current:
                Crop.of(project.settings)
                PanZoom.of(project.settings)
                Straighten.of(project.settings)
                Lens.of(project.settings)
                for _, lens in project.lenses:
                    Lens(**asdict(lens))
                Warp.of(project.settings)
                for _, warp in project.warps:
                    Warp(**asdict(warp))
                for _, straighten in project.straightens:
                    Straighten(**asdict(straighten))
                Transform.of(project.settings)
                for _, transform in project.transforms:
                    Transform(**asdict(transform))
                for _, pan_zoom in project.pan_zooms:
                    PanZoom(**asdict(pan_zoom))
                for _, crop in project.crops:
                    Crop(**asdict(crop))
                super().commit(project)
                self.revision += 1

    def undo(self, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if self.can_undo:
                super().undo()
                self.revision += 1
            return self.current

    def redo(self, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if self.can_redo:
                super().redo()
                self.revision += 1
            return self.current

    def set_catalog(self, sequences):
        with self._lock:
            sequences = tuple(sequences)
            if len({SequenceRef.of(seq) for seq in sequences}) != len(sequences):
                raise ValueError("Sequence catalog must not contain duplicates.")
            self.commit(self.current.with_clips(SequenceRef.of(seq) for seq in sequences))
            self.sequences = sequences

    def _known_refs(self):
        return _project_refs(self.current)

    def _require_ref(self, ref):
        if ref not in self._known_refs():
            raise ValueError("Unknown clip; scan its folder or open a project containing it first.")

    def clip_id(self, ref):
        with self._lock:
            self._require_ref(ref)
            return next(clip.id for clip in self.current.clips if clip.reference == ref)

    def resolve_clip(self, identifier):
        with self._lock:
            for clip in self.current.clips:
                if clip.id == identifier:
                    return clip.reference
            raise ValueError("Unknown clip ID in this project.")

    def inspect(self):
        with self._lock:
            available = {SequenceRef.of(seq): seq for seq in self.sequences}
            selected = set(self.current.selected_sequences)
            return {
                "session_id": self.session_id, "revision": self.revision,
                "project": asdict(self.current),
                "clips": [{"id": clip.id, "reference": asdict(clip.reference),
                           "selected": clip.reference in selected,
                           "active": clip.reference == self.current.active_sequence,
                           "available": clip.reference in available,
                           "frame_count": available[clip.reference].frame_count if clip.reference in available else None,
                           "markers": list(self.current.markers_for(clip.reference)),
                           "transform": _transform_report(self.current.settings_for(clip.reference))}
                          for clip in self.current.clips],
            }

    def select(self, refs, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            refs = tuple(refs)
            known = set(self._known_refs())
            for ref in refs:
                if ref not in known:
                    raise ValueError("Unknown clip; scan its folder or open a project containing it first.")
            if len(set(refs)) != len(refs):
                raise ValueError("Selected sequences must not contain duplicates.")
            # Deselected clips keep their display slot, exactly as the GUI's Export checkbox does.
            current = self.current
            self.commit(replace(current, selected_sequences=refs, sequence_order=current.sequence_order or current.display_order))

    def view(self, ref, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if ref is not None:
                self._require_ref(ref)
            self.commit(replace(self.current, active_sequence=ref))

    @staticmethod
    def _validate_settings(settings, sequence=None):
        render_settings_from_dict(asdict(settings))
        if sequence is not None:
            TimingMap(settings, sequence.frame_count).output_frames

    def _validate_edit(self, ref, settings):
        self._require_ref(ref)
        sequence = next((seq for seq in self.sequences if SequenceRef.of(seq) == ref), None)
        self._validate_settings(settings, sequence)

    def _validate_catalog(self):
        known = set(self.current.known_refs())
        overrides = self.current.override_maps()
        for sequence in self.sequences:
            ref = SequenceRef.of(sequence)
            if ref in known:
                self._validate_settings(self.current.settings_for(ref, overrides=overrides), sequence)

    def set_crop(self, ref, crop: Crop, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            self._validate_edit(ref, crop.apply(self.current.settings_for(ref)))
            crops = dict(self.current.crops)
            if crop == Crop.of(self.current.settings):
                crops.pop(ref, None)
            else:
                crops[ref] = crop
            self.commit(replace(self.current, crops=tuple(crops.items())))


    def set_pan_zoom(self, ref, pan_zoom: PanZoom, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            self._validate_edit(ref, pan_zoom.apply(self.current.settings_for(ref)))
            pan_zooms = dict(self.current.pan_zooms)
            if pan_zoom == PanZoom.of(self.current.settings):
                pan_zooms.pop(ref, None)
            else:
                pan_zooms[ref] = pan_zoom
            self.commit(replace(self.current, pan_zooms=tuple(pan_zooms.items())))

    def swap_pan_zoom(self, ref, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            self._require_ref(ref)
            pan_zoom = PanZoom.of(self.current.settings_for(ref))
            self.set_pan_zoom(ref, replace(pan_zoom, pan_zoom_start=pan_zoom.pan_zoom_end,
                                           pan_zoom_end=pan_zoom.pan_zoom_start))


    def save(self, path=None, *, overwrite=False, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if path is None:
                if self.file is None:
                    raise ValueError("Choose a project filename before saving.")
                file = self.file
            else:
                resolved = Path(path).expanduser().resolve()
                file = self.file if self.file and self.file.path == resolved else ProjectFile(resolved)
            self._validate_catalog()
            try:
                file.save(self.current, overwrite=overwrite)
            except PublishedFileError:
                self.file = file
                raise
            self.file = file
