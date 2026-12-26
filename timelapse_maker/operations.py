"""Display-independent editing, scanning and guarded project persistence."""
from __future__ import annotations

from contextlib import contextmanager
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
from uuid import uuid4

from . import cuts
from ._storage import PublishedFileError, atomic_write_bytes
from .cache_storage import check_output_folder
from .framing import fit_ratio, normalize_ratio, resize_rect
from .straighten import horizon_angle
from .engine import RenderSettings, Sequence, TimingMap, find_sequences, render_settings_from_dict, scan_tree
from .project import (Crop, PanZoom, Straighten, Transform, Warp, Lens, Project, ProjectHistory, SequenceRef, Timing, _sequence_ref_from_dict,
                      PROJECT_VERSION, clip_records, load_project, migration_backup, save_project, serialized_project_text)
from .relink import capture_sources, recorded_source_matches
from .versions import EMPTY_HISTORY, VersionLimits, backup_document, finish_backup, load_history, save_history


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


class UpgradeRequired(ValueError):
    """A caller must choose Save As or consent to preserving and upgrading the previous file."""

    def __init__(self, version, backup_path):
        self.version, self.backup_path = version, backup_path
        super().__init__(f"Saving upgrades format {version} to {PROJECT_VERSION}. Older versions cannot open the "
                         f"updated project. Save As or approve the upgrade to keep a copy at {backup_path}.")


def _project_refs(project):
    return list(project.known_refs())


def scan_project(project: Project, cancelled=None, *, check_path=None):
    root = project.input_folder
    sequences = scan_tree(root, cancelled) if root else []
    refs = {ref for ref in project.known_refs() if not ref.instance_id}
    external = {Path(ref.directory) for ref in refs} - {Path(root)}
    for folder in sorted(external):
        if not root or folder.parent != Path(root):
            sequences.extend(seq for seq in find_sequences(folder, cancelled) if SequenceRef.of(seq) in refs)
    sequences = catalog_instances(project, _recorded_sequences(project, sequences, cancelled, check_path))
    overrides = project.override_maps()
    for sequence in sequences:
        TimingMap(project.settings_for(SequenceRef.of(sequence), overrides=overrides), sequence.frame_count).output_frames
    return sequences


def catalog_instances(project, sequences):
    """Keep immutable source frame tuples shared while giving each use its own catalog row."""
    instances = {}
    for ref in project.known_refs():
        if ref.instance_id:
            instances.setdefault(ref.source_ref, []).append(ref.instance_id)
    rows = []
    for sequence in sequences:
        ref = SequenceRef.of(sequence)
        if not ref.instance_id:
            rows.append(sequence)
            rows.extend(replace(sequence, instance_id=identifier) for identifier in instances.get(ref, ()))
    return rows


def _recorded_sequences(project, detected, cancelled=None, check_path=None):
    """Keep missing frames offline instead of admitting shortened clips or fragments."""
    recorded = [clip for clip in project.clips if clip.source is not None and not clip.reference.instance_id]
    expected = {(clip.reference.directory, name) for clip in recorded for name, _ in clip.source.frames}
    sequences = [sequence for sequence in detected
                 if not any((str(sequence.directory), frame.name) in expected for frame in sequence.frames)]
    for clip in recorded:
        if recorded_source_matches(clip, cancelled, check_path):
            ref = clip.reference
            frames = tuple(Path(ref.directory) / name for name, _ in clip.source.frames)
            sequences.append(Sequence(Path(ref.directory), ref.prefix, ref.suffix, ref.first_number, ref.digits, frames))
    positions = {SequenceRef.of(sequence): index for index, sequence in enumerate(detected)}
    return sorted(sequences, key=lambda sequence: positions.get(SequenceRef.of(sequence), len(detected)))


def offline_sequences(project: Project, sequences) -> tuple[SequenceRef, ...]:
    """Keep unavailable clips in display order, including ones excluded from export."""
    available = {SequenceRef.of(sequence) for sequence in sequences}
    return tuple(ref for ref in project.display_order if ref not in available)


def missing_source_paths(project, sequences):
    paths = list(dict.fromkeys(ref.directory for ref in offline_sequences(project, sequences)))
    if project.input_folder and project.input_folder not in paths and not Path(project.input_folder).is_dir():
        paths.insert(0, project.input_folder)
    return [path for path in paths if not any(Path(path) != Path(other) and Path(path).is_relative_to(other)
                                            for other in paths)]


def requires_replacement(project: Project, root: Path | str) -> bool:
    """Check a folder choice without reading the filesystem on the UI thread."""
    return bool(project.clips) and (not project.input_folder or Path(root).expanduser() != Path(project.input_folder))


def import_folder(project: Project, root: Path | str, cancelled=None, *, replace_existing=False, check_path=None):
    """Prepare a scan without publishing changes to the caller's document or history."""
    if type(replace_existing) is not bool:
        raise ValueError("replace_existing must be true or false.")
    if not isinstance(root, (str, Path)) or not str(root).strip():
        raise ValueError("Choose a readable image folder to scan.")
    root = str(Path(root).expanduser().resolve())
    if not Path(root).is_dir():
        raise ValueError("Choose a readable image folder to scan.")
    if root == project.input_folder or (project.input_folder and Path(project.input_folder).resolve() == Path(root)):
        # A saved project can use a symlink alias. Keep its references and recorded frame boundaries.
        return project, scan_project(project, cancelled, check_path=check_path)
    if requires_replacement(project, root) and not replace_existing:
        raise ValueError("Confirm replacement of the current sequences and edits with replace_existing=true.")
    sequences = scan_tree(root, cancelled)
    if not sequences:
        raise ValueError("No image sequences found. Choose a folder with numbered photos.")
    variants = tuple(replace(v, state=replace(v.state, crops=(), pan_zooms=(), transforms=())) if v.state else v
                     for v in project.variants)
    project = replace(project, input_folder=root, selected_sequences=tuple(map(SequenceRef.of, sequences)), variants=variants,
                      active_sequence=None, crops=(), timings=(), pan_zooms=(), straightens=(), transforms=(), warps=(), lenses=(),
                      clips=(), sequence_order=(), markers=(), clip_labels=(),
                      review_decisions=()).with_clips(map(SequenceRef.of, sequences))
    for sequence in sequences:
        TimingMap(project.settings, sequence.frame_count).output_frames
    project = _auto_lens_profiles(project, sequences, cancelled)
    if cancelled and cancelled():
        raise CancelledError()
    return project, sequences


def add_folder(project: Project, root: Path | str, cancelled=None, *, check_path=None):
    """Prepare a single additive edit without replacing, extending or re-selecting known clips."""
    if not isinstance(root, (str, Path)) or not str(root).strip():
        raise ValueError("Choose a readable image folder to add.")
    if check_path:
        check_path(root)
    if not project.clips:
        initial, sequences = import_folder(project, root, cancelled, check_path=check_path)
        return capture_sources(initial, sequences, cancelled, check_path), sequences
    directory = Path(root).expanduser().resolve()
    if not directory.is_dir():
        raise ValueError("Choose a readable image folder to add.")
    incoming = scan_tree(directory, cancelled)
    if not incoming:
        raise ValueError("No image sequences found. Choose a folder with numbered photos.")
    known = set(project.known_refs())
    existing = [seq for seq in scan_project(project, cancelled, check_path=check_path)
                if SequenceRef.of(seq) in known]
    resolved = {}
    def physical(folder):
        if folder not in resolved:
            resolved[folder] = Path(folder).resolve()
        return resolved[folder]
    used = set()
    for clip in project.clips:
        ref = clip.reference
        if ref.instance_id:
            continue
        folder = physical(ref.directory)
        if clip.source:
            used.update((folder, name) for name, _ in clip.source.frames)
        else:
            used.add((folder, f"{ref.prefix}{ref.first_number:0{ref.digits}d}{ref.suffix}"))
    additions = []
    for sequence in incoming:
        if cancelled and cancelled():
            raise CancelledError()
        folder = physical(str(sequence.directory))
        if any((folder, path.name) in used for path in sequence.frames):
            continue
        for path in sequence.frames:
            if check_path:
                check_path(path)
        TimingMap(project.settings, sequence.frame_count).output_frames
        additions.append(sequence)
        used.update((folder, path.name) for path in sequence.frames)
    if not additions:
        return project, existing
    refs = tuple(map(SequenceRef.of, additions))
    updated = replace(project, selected_sequences=project.selected_sequences + refs,
                      sequence_order=project.display_order + refs)
    updated = _auto_lens_profiles(updated, additions, cancelled)
    sequences = [*existing, *additions]
    return capture_sources(updated, sequences, cancelled, check_path), sequences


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
    return replace(project, lenses=project.lenses + tuple(lenses)) if lenses else project


def _boundaries(settings):
    return settings.trim_start, settings.trim_end, settings.trim_cuts, settings.trim_splits


def _piece_mapping(old, updated, frame_count, *, keep_order):
    if frame_count is None:
        # A legacy, offline project can still clear its cuts. An open Out
        # represents one final run beyond every known boundary.
        def extent(s):
            return max(s.trim_start, s.trim_end or 0, s.trim_splits[-1] if s.trim_splits else 0,
                       s.trim_cuts[-1][1] if s.trim_cuts else 0)
        frame_count = max(extent(old), extent(updated)) + 1
        old, updated = (replace(s, temporal_effects=(), gap_repairs=()) for s in (old, updated))
    return cuts.piece_mapping(TimingMap(old, frame_count), TimingMap(updated, frame_count),
                              keep_order=keep_order)


def _remap_rows(rows, default, mappings):
    values = dict(rows)
    for key, mapping in mappings.items():
        transform = values.get(key, default)
        if not transform.transform_pieces:
            continue
        pieces = cuts.remap_pieces(transform.transform_pieces, mapping)
        remapped = replace(transform, transform_pieces=pieces)
        if remapped == default:
            values.pop(key, None)
        else:
            values[key] = remapped
    return tuple(values.items())


def remap_outputs(project, mappings):
    """Prepare inactive rows for the same atomic replacement as the active framing.

    Linked proxies inherit their parent's framing, including while the proxy
    itself is selected. Never publish an intermediate, divergent parent.
    """
    def remap(output):
        state = output.state
        if not state or output.parent:
            return output
        options = dict(state.options)
        if not state.transforms and not options['transform_pieces']:
            return output
        default = Transform(**{key: options[key] for key in Transform.__dataclass_fields__})
        rows = _remap_rows(state.transforms, default, mappings)
        if rows == state.transforms:
            return output
        return replace(output, state=replace(state, transforms=rows))

    return tuple(map(remap, project.variants))


def _timing_change(project, ref, settings, frame_count, *, explicit=False, keep_order=True, live_only=False,
                   previous=None):
    """Always derive from the committed snapshot, even after several drag previews."""
    if previous is None:
        previous = project.settings_for(ref)
    inactive = project.variants and not live_only
    if (_boundaries(previous) == _boundaries(settings)
            or not inactive and (explicit or not previous.transform_pieces)):
        return settings, project.variants
    clip = (next((clip for clip in project.clips if clip.reference == ref), None)
            if inactive or frame_count is None else None)
    if frame_count is None and clip and clip.source:
        frame_count = len(clip.source.frames)
    mapping = _piece_mapping(previous, settings, frame_count, keep_order=keep_order)
    if not explicit:
        settings = replace(settings, transform_pieces=cuts.remap_pieces(previous.transform_pieces, mapping))
    variants = remap_outputs(project, {clip.id: mapping}) if inactive and clip else project.variants
    return settings, variants


def timing_settings(project, ref, settings, frame_count):
    """Supply the live trim preview with the committed piece framing."""
    return _timing_change(project, ref, settings, frame_count, live_only=True)[0]


def with_timing(project, ref, settings, frame_count, *, keep_order=True, explicit_transform=False):
    """Apply a timeline change without activating the target clip or changing inclusion."""
    settings = render_settings_from_dict(asdict(settings))
    if frame_count is not None:
        TimingMap(settings, frame_count).output_frames
    settings, variants = _timing_change(project, ref, settings, frame_count, keep_order=keep_order,
                                        explicit=explicit_transform)
    updates = {}
    for name, model in (('timings', Timing), ('transforms', Transform)):
        rows = dict(getattr(project, name))
        value = model.of(settings)
        if value == model.of(project.settings):
            rows.pop(ref, None)
        else:
            rows[ref] = value
        updates[name] = tuple(rows.items())
    return replace(project, **updates, variants=variants)


def _edit_defaults(project, fields, sequences, *, deferred=None):
    """A default trim affects only clips which inherit the project's timing."""
    old = project.settings
    settings = _edited_settings(old, fields)
    if (_boundaries(old) == _boundaries(settings)
            or not (project.variants or project.transforms or old.transform_pieces)):
        return replace(project, settings=settings)
    counts = {SequenceRef.of(seq): seq.frame_count for seq in sequences}
    fixed = dict(project.timings)
    mapped, by_ref, by_id = {}, {}, {}
    explicit = "transform_pieces" in fields
    overridden = dict(project.transforms)
    for clip in project.clips:
        ref = clip.reference
        if ref in fixed or ref == deferred:
            continue
        count = counts.get(ref, len(clip.source.frames) if clip.source else None)
        if count not in mapped:
            mapped[count] = _piece_mapping(old, settings, count, keep_order=False)
        by_id[clip.id] = mapped[count]
        if not explicit or ref in overridden:
            by_ref[ref] = mapped[count]
    return replace(project, settings=settings, variants=remap_outputs(project, by_id),
                   transforms=_remap_rows(project.transforms, Transform.of(settings), by_ref))


def project_from_editor(base: Project, settings: RenderSettings, known_refs, checked_refs,
                        active_ref, input_folder: str, output_folder: str, combine_sequences: bool, *,
                        frame_count=None) -> Project:
    """Collect one UI edit without dropping offline, deselected or reordered clips."""
    settings = render_settings_from_dict(asdict(settings))
    known_refs = tuple(known_refs)
    known = set(known_refs)
    variants = base.variants
    if frame_count is not None and active_ref in known:
        settings, variants = _timing_change(base, active_ref, settings, frame_count)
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
    defaults, changes = {}, {}
    for field, model in (('crops', Crop), ('timings', Timing), ('pan_zooms', PanZoom),
                         ('straightens', Straighten), ('transforms', Transform), ('warps', Warp), ('lenses', Lens)):
        default = model.of(settings if model is Timing and active_ref is None else base.settings)
        defaults.update(vars(default))
        if active_ref is None or (active_ref not in known and model is not Timing):
            continue
        value = model.of(settings)
        overrides = dict(getattr(base, field))
        # A later default can coincide with a saved override. Keep its ownership
        # until this edit actually changes the tool back to its default.
        if value == overrides.get(active_ref, default):
            continue
        if value == default:
            del overrides[active_ref]
        else:
            overrides[active_ref] = value
        changes[field] = tuple(overrides.items())
    return replace(base, input_folder=input_folder, output_folder=output_folder, settings=replace(settings, **defaults),
                   selected_sequences=tuple(selected), active_sequence=active_ref, combine_sequences=combine_sequences,
                   # Keep unchecked clips in their display slot (normalisation drops an order with none excluded).
                   sequence_order=base.sequence_order or display, variants=variants, **changes).with_clips(known_refs)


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


def duplicate_edit(session: ProjectSession, ref: SequenceRef, expected_revision=None) -> Project:
    """Duplicate an online or offline clip as one undoable edit."""
    with session._lock:
        session._check_revision(expected_revision)
        project = session.current.duplicate_edit(ref)
        rows = catalog_instances(project, session.sequences)
        session.commit(project)
        session.sequences = tuple(rows)
        return session.current


def apply_pacing(project: Project, catalog, clip_id, **kwargs) -> Project:
    """Prepare a timing change without mutating the caller's session or history."""
    from .pacing import apply_timing
    catalog = tuple(catalog)
    clip = next((row for row in project.clips if row.id == clip_id), None)
    sequence = next((item for item in catalog if clip and SequenceRef.of(item) == clip.reference), None)
    if not sequence:
        raise ValueError('Choose an online clip before changing its timing.')
    old = project.settings_for(clip.reference)
    new = apply_timing(old, sequence.frame_count, **kwargs)
    if old == new:
        return project
    before = asdict(Timing.of(old))
    fields = {key: value for key, value in asdict(Timing.of(new)).items() if value != before[key]}
    patch = {'clip': clip_id, 'timing': fields}
    if old.transform_pieces != new.transform_pieces:
        patch['transform'] = {'transform_pieces': new.transform_pieces}
    isolated = ProjectSession(project)
    isolated.set_catalog(catalog)
    return apply_edit(isolated, patch)


def pacing_plan(session, clip_id, *, check_path=None, token=None, expected_revision=None, **options):
    """Preview drops, repeats and source replacements before committing the exact proposal."""
    from .frame_review import _context, _fingerprint
    from .pacing import timing_summary
    with session._lock:
        session._check_revision(expected_revision)
        project, catalog = session.current, session.sequences
        sequence, _, identity = _context(project, catalog, clip_id, None, check_path, samples=True)
        ref = SequenceRef.of(sequence)
        proposed = apply_pacing(project, catalog, clip_id, **options)
        before, after = project.settings_for(ref), proposed.settings_for(ref)
        signature = _fingerprint([identity, options, asdict(after)])
        if token is not None:
            if token != signature or _context(project, catalog, clip_id, None, check_path)[2] != identity:
                raise ValueError('Timing settings or photographs changed. Review the timing again.')
            session.commit(proposed, expected_revision=expected_revision)
            return None
        return dict(token=signature, clip_id=clip_id, before=timing_summary(before, sequence.frame_count),
                    after=timing_summary(after, sequence.frame_count), adjustments=asdict(Timing.of(after)))


def apply_edit(session: ProjectSession, patch, *, expected_revision=None) -> Project:
    """Apply one validated semantic edit atomically, using the initial clip list."""
    with session._lock:
        session._check_revision(expected_revision)
        patch = _edit_object(patch, {"settings", "output_folder", "combine_sequences", "select", "view",
                                     "clip", "notes", "label", "colour", "crop", "timing", "pan_zoom",
                                     "straighten", "transform", "warp", "lens", "markers", "framing_transfer",
                                     "tool_transfer", "duplicate_edit", "variant"}, "edit")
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

        if "variant" in patch:
            if set(patch) != {"variant"}:
                raise ValueError("Editing a delivery variant must be a separate edit.")
            from .variants import edit_variant
            session.commit(edit_variant(session.current, patch["variant"]))
            return session.current

        if "duplicate_edit" in patch:
            if set(patch) != {"duplicate_edit"}:
                raise ValueError("Duplicating a clip must be a separate edit.")
            return duplicate_edit(session, clip(patch["duplicate_edit"]))

        if "framing_transfer" in patch or "tool_transfer" in patch:
            action = "framing_transfer" if "framing_transfer" in patch else "tool_transfer"
            title = "Framing transfer" if action == "framing_transfer" else "Tool transfer"
            if set(patch) != {action}:
                raise ValueError(f"{title} must be a separate edit.")
            transfer = _edit_object(patch[action], {"source", "targets", "tools"}, action)
            if set(transfer) != {"source", "targets", "tools"}:
                raise ValueError(f"{title} requires source, targets and tools.")
            if not isinstance(transfer["targets"], list):
                raise ValueError(f"{title} targets must be an array of clip selectors.")
            tools = transfer["tools"]
            if (not isinstance(tools, list) or not all(isinstance(tool, str) for tool in tools)
                    or len(set(tools)) != len(tools)):
                raise ValueError(f"{title} tools must be an array of unique tool names.")
            from .framing_transfer import transfer_framing
            from .tool_settings import transfer_tools
            operation = transfer_framing if action == "framing_transfer" else transfer_tools
            candidate = operation(session.current, clip(transfer["source"]),
                [clip(value) for value in transfer["targets"]], tools, session.sequences)
            session.commit(candidate)
            return session.current

        if "clip" in patch and not (CLIP_EDITS & patch.keys()):
            raise ValueError("clip is only used with crop, timing, pan_zoom, straighten, transform, warp, lens, markers, label or colour edits.")
        project = session.current
        deferred = None
        if "notes" in patch:
            project = replace(project, notes=patch["notes"])
        if "settings" in patch:
            settings = _edit_object(patch["settings"], RenderSettings.__dataclass_fields__.keys(), "settings")
            # A local trim can replace the default changed in this same patch.
            # Map that clip directly from its original ranges to the final ones.
            trim = {"trim_start", "trim_end", "trim_cuts", "trim_splits"}
            if (settings.keys() & trim and "transform_pieces" not in settings and "clip" in patch
                    and isinstance(patch.get("timing"), dict) and patch["timing"].keys() & trim):
                deferred = clip(patch["clip"])
            project = _edit_defaults(project, settings, session.sequences, deferred=deferred)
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
                raise ValueError("Crop, timing, Pan & Zoom, Straighten, Transform, Warp, Lens, markers, label and colour edits require a clip.")
            ref = clip(patch["clip"])
            models = (("timing", Timing, "timings"), ("crop", Crop, "crops"), ("pan_zoom", PanZoom, "pan_zooms"),
                      ("straighten", Straighten, "straightens"), ("transform", Transform, "transforms"),
                      ("warp", Warp, "warps"), ("lens", Lens, "lenses"))
            fields = {}
            current_settings = candidate.current.settings_for(ref)
            frame_count = _frame_count(candidate, ref)
            piece_edit = None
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
                    edit = _cut_action(edit, current_settings, frame_count)
                    fields["transform_pieces"] = edit.pop("transform_pieces")  # overrides follow their pieces
                if name == "transform" and isinstance(edit, dict) and "piece" in edit:
                    piece_edit = edit
                    continue
                fields.update(_edit_object(edit, model.__dataclass_fields__.keys(), name))
            if fields.keys() & {"trim_start", "trim_end"} and not fields.keys() & {"trim_cuts", "trim_splits"}:
                # Moving In/Out keeps existing cuts valid instead of rejecting the edit.
                moved = _edited_settings(replace(current_settings, trim_cuts=(), trim_splits=()), fields)
                fitted = cuts.normalize(replace(moved, trim_cuts=current_settings.trim_cuts,
                                                trim_splits=current_settings.trim_splits), frame_count)
                fields.update(trim_cuts=fitted.trim_cuts, trim_splits=fitted.trim_splits)
            settings = _edited_settings(current_settings, fields)
            settings, variants = _timing_change(
                candidate.current, ref, settings, frame_count, explicit="transform_pieces" in fields,
                previous=session.current.settings_for(ref) if ref == deferred else current_settings,
                keep_order=not (patch.get("timing", {}).keys() & {"trim_cuts", "trim_splits"}))
            if piece_edit is not None:
                # When a single patch cuts and reframes, piece numbers refer to the resulting edit.
                settings = _edited_settings(settings, _transform_piece(piece_edit, settings, frame_count))
            candidate._validate_edit(ref, settings)
            updates = {"variants": variants}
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
            if {"label", "colour"} & patch.keys():
                label, colour = candidate.current.label_for(ref)
                candidate.commit(candidate.current.with_label(ref, patch.get("label", label), patch.get("colour", colour)))
        candidate.view(viewed)
        candidate.select(selected)
        candidate._validate_catalog()
        session.commit(candidate.current)
        return session.current


CLIP_EDITS = {"crop", "timing", "pan_zoom", "straighten", "transform", "warp", "lens", "markers", "label", "colour"}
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
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError('Choose a regular project file.')
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return None


@contextmanager
def _project_lock(path):
    # shortcut: flock coordinates local Linux writers; add a platform lock before non-Linux releases.
    import fcntl
    fd = os.open(path.parent / f".{path.name}.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class ProjectFile:
    """Track one loaded/saved file; unrelated writers are checked by content hash."""

    def __init__(self, path: Path | str):
        self.path = Path(path).expanduser().resolve()
        self._parent = None
        self.fingerprint = None
        self.loaded = False
        self.backup_path = None
        self._current_format = False
        self.history = EMPTY_HISTORY
        self.warning = None

    def _check_location(self):
        parent = self.path.parent.stat()
        if (self.path.resolve() != self.path
                or self._parent is not None and not os.path.samestat(parent, self._parent)):
            raise ConflictError('The project folder changed. Reopen the project or save to a new file.')
        self._parent = parent

    def load(self, *, check_read=None, limits=None) -> Project:
        if check_read:
            check_read(self.path)
        self._check_location()
        before = _fingerprint(self.path)
        project = load_project(self.path)
        self.warning, self.history = None, EMPTY_HISTORY
        try:
            self.history = load_history(self.path, project, before, limits, check_read)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError):
            self.warning = "Saved history is damaged, unavailable or out of date. The project opened without it."
        self._check_location()
        if before != _fingerprint(self.path):
            raise ConflictError("Project changed while opening; reopen it before editing.")
        self.fingerprint, self.loaded = before, True
        self._current_format = False
        return project

    def check_bound_save(self, *, allow_upgrade=False):
        """Check an intended in-place save before committing expensive, separate media."""
        self._check_location()
        check_output_folder(self.path.parent)
        if not self.loaded or self.fingerprint is None or self.fingerprint != _fingerprint(self.path):
            raise ConflictError('The project changed on disk. Reopen it before continuing.')
        if not self._current_format:
            self._preserve_legacy(self.fingerprint, allow_upgrade, None, check_only=True)

    def _preserve_legacy(self, current, allow_upgrade, check_write, *, check_only=False):
        contents = self.path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != current:
            raise ConflictError("Project changed while preparing a backup. Reopen or save to a new file.")
        try:
            data = json.loads(contents)
        except (ValueError, UnicodeError):
            return  # unrelated file, already covered by the caller's explicit overwrite approval
        if isinstance(data, dict) and "portable_version" in data:
            raise ConflictError("This project is part of a portable package. Use Save As to keep the package intact.")
        version = data.get("version") if isinstance(data, dict) else None
        if type(version) is not int or version < 1 or version == PROJECT_VERSION:
            return
        if version > PROJECT_VERSION:
            raise ConflictError("A newer project format cannot be replaced. Save to a new file.")
        if self.path.name.endswith(f".v{version}-{current[:12]}.tlmaker"):
            raise ConflictError("This is a preserved project copy. Use Save As to keep the original version intact.")
        backup = migration_backup(self.path, version, current)
        if not allow_upgrade:
            raise UpgradeRequired(version, backup)
        if check_only:
            if os.path.lexists(backup) and (backup.is_symlink() or not backup.is_file() or _fingerprint(backup) != current):
                raise ConflictError("The versioned backup path is already in use. Save to a new file.")
            return
        if check_write:
            check_write(backup)
        try:
            atomic_write_bytes(backup, contents, overwrite=False)
        except FileExistsError:
            if backup.is_symlink() or not backup.is_file() or _fingerprint(backup) != current:
                raise ConflictError("The versioned backup path is already in use. Save to a new file.") from None
        except PublishedFileError as error:
            raise OSError("Backup durability could not be confirmed. The original project was kept.") from error
        self.backup_path = backup
        if _fingerprint(self.path) != current:
            raise ConflictError("Project changed during backup. Reopen or save to a new file.")

    def save(self, project: Project, *, overwrite: bool = False, allow_upgrade=False, check_write=None,
             history=None, limits=None) -> None:
        if type(overwrite) is not bool:
            raise ValueError("Overwrite permission must be true or false.")
        if type(allow_upgrade) is not bool:
            raise ValueError("Upgrade permission must be true or false.")
        if self.path.suffix != ".tlmaker":
            raise ValueError("Project files must use the .tlmaker extension.")
        if check_write:
            check_write(self.path)
        self._check_location()
        check_output_folder(self.path.parent)
        self.warning = None
        limits = limits or VersionLimits.read()
        intended = hashlib.sha256(serialized_project_text(project).encode()).hexdigest()
        with _project_lock(self.path):
            self._check_location()
            current = _fingerprint(self.path)
            if self.loaded:
                if current is not None and current != self.fingerprint:
                    raise ConflictError("Project changed on disk; reopen it or save to a new file.")
            elif current is not None and not overwrite:
                raise FileExistsError(f"Project already exists: {self.path}. Explicit overwrite is required.")
            if current is not None and not self._current_format:
                self._preserve_legacy(current, allow_upgrade, check_write)
            archived = None
            if current is not None and current != intended and limits.backups:
                try:
                    archived = backup_document(self.path, current, limits, check_write, successor=intended)
                except PublishedFileError as error:
                    raise OSError("Backup durability could not be confirmed. The previous project was kept.") from error
                if _fingerprint(self.path) != current:
                    raise ConflictError("Project changed during backup. Reopen or save to a new file.")
            self._check_location()
            # Non-cooperating external writers can still race a checked replacement.
            try:
                save_project(project, self.path, overwrite=current is not None)
            except PublishedFileError:
                # Track our published bytes, never a later writer's replacement.
                self.fingerprint = intended
                self.loaded = True
                raise
            self.fingerprint, self.loaded = intended, True
            self._current_format = True
            if archived is not None:
                try:
                    finish_backup(self.path, intended, limits, check_write)
                except (OSError, ValueError) as error:
                    self.warning = f"Project saved. Could not retire older backups. {error}"
            if history is not None:
                try:
                    save_history(self.path, project, intended, history, limits, check_write)
                except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError) as error:
                    self.warning = f"{self.warning or 'Project saved.'} Could not retain undo history. {error}"


class ProjectSession(ProjectHistory):
    """One editor session with persisted clip IDs and session-local revisions."""

    def __init__(self, project: Project | None = None, *, max_history: int = 100):
        super().__init__(project, max_history=max_history)
        self.session_id = str(uuid4())
        self.revision = 0
        self.sequences = ()
        self._scanned_catalog = ()
        self.file: ProjectFile | None = None
        self._lock = threading.RLock()
        self._identity_index = None

    @classmethod
    def open(cls, path, *, check_read=None, limits=None):
        file = ProjectFile(path)
        session = cls(file.load(check_read=check_read, limits=limits))
        session.restore_history(file.history)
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

    def cancel_group(self, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            previous = self.current
            restored = super().cancel_group()
            if restored != previous:
                self.revision += 1
            return restored

    def undo(self, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if self.can_undo:
                before = self.current.clips
                super().undo()
                if before != self.current.clips:
                    self._restore_catalog()
                self.revision += 1
            return self.current

    def redo(self, *, expected_revision=None):
        with self._lock:
            self._check_revision(expected_revision)
            if self.can_redo:
                before = self.current.clips
                super().redo()
                if before != self.current.clips:
                    self._restore_catalog()
                self.revision += 1
            return self.current

    def _restore_catalog(self):
        """Restore known frame boundaries immediately, before adapters rescan changed folders."""
        registered = {clip.reference: clip for clip in self.current.clips if not clip.reference.instance_id}
        sources = []
        for sequence in self._scanned_catalog or self.sequences:
            clip = registered.get(SequenceRef.of(sequence))
            if clip is None:
                continue
            if clip.source:
                count = len(clip.source.frames)
                if sequence.frame_count < count:
                    continue
                if sequence.frame_count > count:
                    sequence = replace(sequence, frames=sequence.frames[:count])
            sources.append(sequence)
        self.sequences = tuple(catalog_instances(self.current, sources))

    def set_catalog(self, sequences, *, project=None, expected_revision=None):
        """Publish the catalog and its source identities in a single validated history step."""
        with self._lock:
            sequences = tuple(sequences)
            refs = tuple(map(SequenceRef.of, sequences))
            if len(set(refs)) != len(sequences):
                raise ValueError("Sequence catalog must not contain duplicates.")
            target = self.current if project is None else project
            self.commit(target.with_clips(refs), expected_revision=expected_revision)
            self.sequences = self._scanned_catalog = sequences

    def _known_refs(self):
        return _project_refs(self.current)

    def _identities(self):
        clips = self.current.clips
        if self._identity_index is None or self._identity_index[0] is not clips:
            ids = {clip.reference: clip.id for clip in clips}
            self._identity_index = clips, ids, {value: key for key, value in ids.items()}
        return self._identity_index

    def _require_ref(self, ref):
        if ref not in self._identities()[1]:
            raise ValueError("Unknown clip; scan its folder or open a project containing it first.")

    def clip_id(self, ref):
        with self._lock:
            self._require_ref(ref)
            return self._identities()[1][ref]

    def resolve_clip(self, identifier):
        with self._lock:
            ref = self._identities()[2].get(identifier) if isinstance(identifier, str) else None
            if ref is not None:
                return ref
            raise ValueError("Unknown clip ID in this project.")

    def inspect(self):
        from .variants import describe
        with self._lock:
            available = {SequenceRef.of(seq): seq for seq in self.sequences}
            selected = set(self.current.selected_sequences)
            source_ids = self._identities()[1]
            if any(clip.reference.instance_id for clip in self.current.clips):
                compact = tuple(replace(clip, source=None) for clip in self.current.clips)
                project = asdict(replace(self.current, clips=compact))
                project["clips"] = tuple(clip_records(self.current))
            else:
                project = asdict(self.current)
            return {
                "session_id": self.session_id, "revision": self.revision,
                "project": project,
                "variants": describe(self.current), "active_variant": self.current.active_variant,
                "review_decisions": [asdict(row) for row in self.current.review_decisions],
                "clips": [{"id": clip.id, "reference": asdict(clip.reference),
                           "source_id": source_ids[clip.reference.source_ref],
                           "selected": clip.reference in selected,
                           "active": clip.reference == self.current.active_sequence,
                           "available": clip.reference in available,
                           "frame_count": available[clip.reference].frame_count if clip.reference in available else None,
                           "markers": list(self.current.markers_for(clip.reference)),
                           "label": self.current.label_for(clip.reference)[0],
                           "colour": self.current.label_for(clip.reference)[1],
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


    def _bind_saved_file(self, file):
        if self.file is not None and self.file.path != file.path:
            # A caller holding the prior revision must not mutate the new file or its archive.
            self.revision += 1
        self.file = file

    def save(self, path=None, *, overwrite=False, expected_revision=None, allow_upgrade=False, check_write=None,
             limits=None):
        with self._lock:
            self._check_revision(expected_revision)
            if path is None:
                if self.file is None:
                    raise ValueError("Choose a project filename before saving.")
                file = self.file
            else:
                requested = Path(path).expanduser().absolute()
                resolved = requested.resolve()
                file = self.file if self.file and self.file.path in (requested, resolved) else ProjectFile(resolved)
            self._validate_catalog()
            try:
                file.save(self.current, overwrite=overwrite, allow_upgrade=allow_upgrade, check_write=check_write,
                          history=self.history_snapshot(), limits=limits)
            except PublishedFileError:
                self._bind_saved_file(file)
                raise
            self._bind_saved_file(file)


def version_copy(session, save_as, document, scope=None):
    """Prepare a separate binding and undo stack without touching the live project."""
    if not isinstance(save_as, (str, Path)):
        raise ValueError('Save As requires a new .tlmaker file.')
    if scope:
        scope.write(save_as)
    requested = Path(save_as).expanduser().absolute()
    destination = ProjectFile(requested)
    if (destination.path != requested or destination.path == document
            or os.path.lexists(requested) or requested.suffix != '.tlmaker'):
        raise ValueError('Choose a new .tlmaker file without symbolic links for Save As.')
    destination._check_location()
    copy = ProjectSession(session.current, max_history=session.max_history)
    copy.restore_history(session.history_snapshot())
    copy.file = destination
    return copy


def project_version(session, action, *, name=None, version_id=None, clip_id=None, parameters=None,
                    expected_revision=None, scope=None, save_as=None):
    """Restore one edit. An explicit Save As publishes a fresh copy before rebinding the session."""
    from .versions import compare_versions, list_versions, restore_parameters, store_version
    with session._lock:
        session._check_revision(expected_revision)
        if session.file is None:
            raise ValueError('Save this project before working with its version archive.')
        document = session.file.path
        read = scope.read if scope else None
        if scope:
            scope.read(document)
            scope.project(session.current)
        if action not in ('list', 'snapshot', 'compare', 'restore'):
            raise ValueError('Choose list, snapshot, compare or restore.')
        if (action != 'snapshot' and name is not None
                or action in ('snapshot', 'list') and (version_id is not None or clip_id is not None)
                or action != 'restore' and (parameters is not None or save_as is not None)):
            raise ValueError('Unexpected arguments for the selected version action.')
        copy = version_copy(session, save_as, document, scope) if save_as is not None else None
        destination = copy.file if copy else None
        if action == 'snapshot':
            session.file._check_location()
            entry = store_version(session.current, document, kind='snapshot', label=name,
                                  session=session.session_id, limits=VersionLimits.read(),
                                  base=session.file.fingerprint, check_write=scope.write if scope else None)
            return {'snapshot': entry.summary(), 'revision': session.revision}
        entries = list_versions(document, check_read=read)
        if action == 'list':
            undo, redo = session.history_snapshot()
            return {'revision': session.revision, 'versions': [entry.summary() for entry in entries],
                    'undo': len(undo), 'redo': len(redo)}
        entry = next((entry for entry in entries if entry.identifier == version_id), None)
        if entry is None:
            raise ValueError('Select an available version from this project.')
        if scope and entry.size > 8 * 1024**2 + 8192:
            raise ValueError('This version exceeds the automation project size limit.')
        saved = entry.read(read)
        if scope:
            scope.project(saved)
            if len(saved.clips) > 10000:
                raise ValueError('This version exceeds the automation clip limit.')
        if clip_id is not None:
            session.resolve_clip(clip_id)
        conflict = entry.needs_save_as(document, session.file.fingerprint)
        if action == 'compare':
            return {'comparison': compare_versions(session.current, saved, clip_id),
                    'save_as_required': conflict, 'revision': session.revision}
        if conflict and destination is None:
            raise ConflictError('The project changed on disk. Save a separate copy or reopen before restoring.')
        if (parameters is None) != (clip_id is None):
            raise ValueError('For a selective restore supply both clip_id and parameters.')
        project = restore_parameters(session.current, saved, clip_id, parameters) if parameters is not None else saved
        if scope:
            scope.scan(project)
        known = set(project.known_refs())
        sequences = [seq for seq in scan_project(project, check_path=read) if SequenceRef.of(seq) in known]
        if scope:
            scope.sequences(sequences)
        result = {'restored': entry.summary()}
        if copy:
            copy.set_catalog(sequences, project=project)
            if scope and len(serialized_project_text(copy.current).encode()) > 8 * 1024**2:
                raise ValueError('This version exceeds the automation project size limit.')
            copy.save(check_write=scope.write if scope else None)
            project = copy.current
            result['path'] = str(destination.path)
            if destination.warning:
                result['warning'] = destination.warning
        before = session.revision
        session.set_catalog(sequences, project=project, expected_revision=expected_revision)
        if destination:
            session.file = destination
            if before == session.revision:
                session.revision += 1  # stale callers must not save against a new binding
        return {**result, 'revision': session.revision}
