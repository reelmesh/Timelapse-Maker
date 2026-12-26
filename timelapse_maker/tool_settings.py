"""Path-free tool snapshots, checked multi-clip edits and preview-only comparisons."""
from __future__ import annotations

from concurrent.futures import CancelledError
from dataclasses import asdict, dataclass, replace
import json

from . import presets
from .engine import RenderSettings, TimingMap, render_settings_from_dict
from .framing_transfer import FRAMING_TOOLS
from .metadata import inspect_file
from .project import Project, SequenceRef, Timing
from .rendering import validate_project_sources
from .timeline import EDIT_KINDS


ALL_TOOLS = EDIT_KINDS
_MODELS = {**FRAMING_TOOLS, 'timing': ('timings', Timing)}
_GROUP = {tool: tool if tool in FRAMING_TOOLS else 'timing' for tool in ALL_TOOLS}
TOOL_FIELDS = {
    tool: tuple(key for key in _MODELS[group][1].__dataclass_fields__
                if key == tool or key.startswith(tool + '_') or tool == 'trim' and key.startswith('hold_'))
    for tool, group in _GROUP.items()
}
_DEFAULTS = RenderSettings()
_CUTS = ('trim_start', 'trim_end', 'trim_splits', 'trim_cuts')
_REFERENCE_FIELDS = ('deflicker_region', 'deflicker_regions', 'deflicker_weight', 'deflicker_reject_motion')


def _tools(value, allowed=ALL_TOOLS):
    if (not isinstance(value, (tuple, list)) or not value
            or any(not isinstance(tool, str) or tool not in allowed for tool in value)
            or len(set(value)) != len(value)):
        raise ValueError('Choose one or more distinct tools from the copied settings.')
    return tuple(value)


def modified_values(settings, tool):
    """Include changed parameters even when the tool is currently bypassed."""
    return tuple(name for name in TOOL_FIELDS[tool] if getattr(settings, name) != getattr(_DEFAULTS, name))


def _fields(tools, *, piece_boundaries=False):
    names = {name for tool in tools for name in TOOL_FIELDS[tool]}
    if piece_boundaries and 'transform' in tools:
        names.update(_CUTS)  # compatibility only. They are never applied unless Trim is selected.
    return names


@dataclass(frozen=True)
class ToolSnapshot:
    settings: RenderSettings
    dimensions: tuple[int, int]
    frame_count: int
    tools: tuple[str, ...] = ALL_TOOLS

    def __post_init__(self):
        if not isinstance(self.settings, RenderSettings):
            raise ValueError('Expected validated tool settings.')
        if (not isinstance(self.dimensions, (tuple, list)) or len(self.dimensions) != 2 or
                any(type(side) is not int or not 2 <= side <= 32768 for side in self.dimensions)):
            raise ValueError('Tool settings require valid source dimensions.')
        object.__setattr__(self, 'dimensions', tuple(self.dimensions))
        object.__setattr__(self, 'tools', _tools(self.tools))
        TimingMap(self.settings, self.frame_count)

    def to_dict(self):
        fields = _fields(self.tools, piece_boundaries=bool(self.settings.transform_pieces))
        return {'version': 1, 'dimensions': self.dimensions, 'frame_count': self.frame_count, 'tools': self.tools,
                'values': {key: value for key, value in asdict(self.settings).items() if key in fields}}

    @classmethod
    def from_dict(cls, data):
        if (not isinstance(data, dict) or set(data) != {'version', 'dimensions', 'frame_count', 'tools', 'values'}
                or type(data['version']) is not int or data['version'] != 1 or not isinstance(data['values'], dict)):
            raise ValueError('Expected Timelapse Maker tool settings (version 1).')
        tools, values = _tools(data['tools']), data['values']
        if set(values) != _fields(tools, piece_boundaries=bool(values.get('transform_pieces'))):
            raise ValueError('Unexpected or missing parameters in the selected tools.')
        try:
            return cls(render_settings_from_dict(values), data['dimensions'], data['frame_count'], tools)
        except (OverflowError, TypeError, RecursionError, KeyError) as error:
            raise ValueError('Invalid tool settings.') from error


def _library(directory):
    return presets.preset_dir().parent / 'tool-presets' if directory is None else directory


def save_tool_preset(name, snapshot, directory=None, *, overwrite=False, check_path=None):
    """Use the existing bounded preset library's path checks, lock and atomic publication."""
    contents = json.dumps(snapshot.to_dict(), allow_nan=False, indent=2) + '\n'
    if len(contents.encode('utf-8')) > presets.MAX_PRESET_BYTES:
        raise ValueError('This preset exceeds 64 KiB. Save fewer tools or use Copy settings instead.')
    ToolSnapshot.from_dict(json.loads(contents))
    return presets._write_export(name, contents, _library(directory), overwrite, check_path)


def list_tool_presets(directory=None, *, check_path=None):
    return [path.stem for path in presets._files(presets._directory(_library(directory), check_path))]


def load_tool_preset(name, directory=None, *, check_path=None):
    path = presets._export_path(name, _library(directory), check_path)
    try:
        return ToolSnapshot.from_dict(json.loads(presets._read(path, check_path)))
    except RecursionError as error:
        raise ValueError('Invalid nested tool preset.') from error


def remove_tool_preset(name, expected, directory=None, *, check_path=None):
    path = presets._export_path(name, _library(directory), check_path)
    with presets._mutation_lock(path.parent, check_path):
        if load_tool_preset(name, directory, check_path=check_path).to_dict() != expected.to_dict():
            raise ValueError('This preset changed. Review it again before deleting it.')
        path.unlink()


@dataclass(frozen=True)
class TargetReview:
    ref: SequenceRef
    changed: tuple[str, ...] = ()
    error: str = ''
    warning: str = ''


@dataclass(frozen=True)
class TransferReview:
    rows: tuple[TargetReview, ...]
    candidate: Project | None

    def require(self):
        if self.candidate is None:
            raise ValueError(next(row.error for row in self.rows if row.error))
        return self.candidate


def _dimensions(sequence, cancelled):
    info = inspect_file(sequence.frames[0], cancelled=cancelled)
    return info['width'], info['height']


def _size_sensitive(snapshot, tools):
    settings = snapshot.settings
    return (any(tool in {'crop', 'pan_zoom', 'straighten', 'transform', 'warp'} and modified_values(settings, tool)
                for tool in tools) or 'spots' in tools and settings.spots
            or 'lens' in tools and settings.lens_profile is not None
            or 'deflicker' in tools and (settings.deflicker_region is not None or settings.deflicker_regions)
            or 'stabilize' in tools and (settings.stabilize_region or settings.stabilize_nodes
                                        or settings.stabilize_regions or settings.stabilize_exclusions
                                        or settings.stabilize_corners))


def _merge(current, source, tools):
    return replace(current, **{name: getattr(source, name) for name in _fields(tools)})


def _review_target(current, snapshot, sequence, tools, cancelled):
    size = _dimensions(sequence, cancelled)
    if size != snapshot.dimensions and _size_sensitive(snapshot, tools):
        raise ValueError(f'Source dimensions differ ({size[0]} × {size[1]} vs '
                         f'{snapshot.dimensions[0]} × {snapshot.dimensions[1]}). Leave out geometry and source regions.')
    merged = _merge(current, snapshot.settings, tools)
    timing = TimingMap(merged, sequence.frame_count)
    if merged.transform_pieces and {'trim', 'transform'}.intersection(tools):
        original = (TimingMap(snapshot.settings, snapshot.frame_count) if 'transform' in tools
                    else TimingMap(current, sequence.frame_count))
        if original.pieces != timing.pieces or merged.transform_pieces[-1][0] >= len(timing.pieces):
            raise ValueError('Piece transforms need matching cuts. Choose Trim and Transform together or omit them.')
    for tool in ('ramp', 'color_drift', 'stabilize'):
        if tool in tools and any(node[0] >= sequence.frame_count for node in getattr(merged, tool + '_nodes')):
            raise ValueError('A correction node lies beyond the target clip. Leave out its graph.')
    if 'color_drift' in tools and any(frame >= sequence.frame_count for frame, _ in merged.color_drift_tint_nodes):
        raise ValueError('A tint node lies beyond the target clip. Leave out Colour drift.')
    if ('color_drift' in tools and merged.color_drift_reference is not None
            and timing.kept_position(merged.color_drift_reference) is None):
        raise ValueError('The colour reference is missing or cut from the target clip. Leave out Colour drift.')
    if ('stabilize' in tools and merged.stabilize_model != 'translation' and merged.stabilize_reference is not None
            and timing.kept_position(merged.stabilize_reference) is None):
        raise ValueError('The Stabilize reference is missing or cut from the target clip. Leave out Stabilize.')
    validate_project_sources(Project(settings=merged), (sequence,), lambda _: size,
                             check_files=merged.lens_profile is not None, cancelled=cancelled)
    return merged


def review_transfer(project, snapshot, targets, tools, sequences, *, cancelled=None):
    """Probe target headers off the GUI thread. All selected edits pass or no candidate is returned."""
    tools, targets = _tools(tools, snapshot.tools), tuple(targets)
    if not targets or len(set(targets)) != len(targets):
        raise ValueError('Choose one or more distinct target sequences.')
    available = {SequenceRef.of(sequence): sequence for sequence in sequences}
    known = set(project.known_refs())
    linked = any(output.id == project.active_variant and output.parent for output in project.variants)
    clip_ids = {clip.reference: clip.id for clip in project.clips}
    updates, rows = {}, []
    for ref in targets:
        if cancelled and cancelled():
            raise CancelledError()
        sequence = available.get(ref)
        if ref not in known or sequence is None:
            rows.append(TargetReview(ref, error='Sequence unavailable. Locate its photos first.'))
            continue
        current = project.settings_for(ref)
        try:
            merged = _review_target(current, snapshot, sequence, tools, cancelled)
        except (ValueError, OSError, OverflowError) as error:
            rows.append(TargetReview(ref, error=str(error)))
            continue
        changed = tuple(tool for tool in tools if any(
            getattr(current, name) != getattr(merged, name) for name in TOOL_FIELDS[tool]))
        if linked and {'crop', 'pan_zoom', 'transform'}.intersection(changed):
            rows.append(TargetReview(ref, error='Edit framing on the master output or detach this proxy first.'))
            continue
        warnings = []
        if project.variants and 'trim' in changed:
            from .frame_review import remap_variants
            before, after = (TimingMap(s, sequence.frame_count) for s in (current, merged))
            if before.pieces != after.pieces:
                updated = remap_variants(project, clip_ids[ref], before, after)
                if updated.variants != project.variants:
                    warnings.append('Shared cuts will remap piece transforms in other outputs.')
                project = updated
        for group in dict.fromkeys(_GROUP[tool] for tool in changed):
            attr, model = _MODELS[group]
            if attr not in updates:
                updates[attr] = dict(getattr(project, attr))
            value = model.of(merged)
            if value == model.of(project.settings):
                updates[attr].pop(ref, None)
            else:
                updates[attr][ref] = value
        if sequence.frame_count != snapshot.frame_count and {'trim', 'ramp', 'color_drift', 'stabilize'}.intersection(changed):
            warnings.append('Photo count differs. Source frame numbers stay fixed.')
        if merged.color_drift_enabled:
            if 'color_drift' in changed and 'deflicker' not in tools:
                warnings.append('Colour drift will use this clip’s Deflicker reference areas.')
            elif 'color_drift' not in tools and any(
                    getattr(current, name) != getattr(merged, name) for name in _REFERENCE_FIELDS):
                warnings.append('Deflicker will change the reference areas used by Colour drift.')
        rows.append(TargetReview(ref, changed, warning=' '.join(warnings)))
    candidate = None if any(row.error for row in rows) else replace(
        project, **{attr: tuple(items.items()) for attr, items in updates.items()})
    return TransferReview(tuple(rows), candidate)


def transfer_tools(project, source, targets, tools, sequences):
    """Shared project_edit / gui_edit variant of a settings transfer from an online clip."""
    targets, tools = tuple(targets), _tools(tools)
    available = {SequenceRef.of(sequence): sequence for sequence in sequences}
    if source in targets or source not in available or source not in project.known_refs():
        raise ValueError('Choose an online source and different targets for tool settings.')
    sequence = available[source]
    snapshot = ToolSnapshot(project.settings_for(source), _dimensions(sequence, None), sequence.frame_count, tools)
    return review_transfer(project, snapshot, targets, tools, sequences).require()


def reset_parameter(project, sequence, dimensions, tool, name):
    """Reset one parameter using the same linked-dimension and cut rules as a direct editor change."""
    ref = SequenceRef.of(sequence)
    if tool not in TOOL_FIELDS or name not in TOOL_FIELDS[tool]:
        raise ValueError('Choose a parameter in this tool.')
    current = project.settings_for(ref)
    fields = {name: getattr(_DEFAULTS, name)}
    if current.crop_enabled and name in ('crop_width', 'crop_height'):
        fields[name] = (dimensions[0] - current.crop_x if name == 'crop_width' else dimensions[1] - current.crop_y)
    if name in ('pan_zoom_start', 'pan_zoom_end'):
        fields['pan_zoom_enabled'] = False
    return apply_parameters(project, sequence, dimensions, tool, fields)


def apply_parameters(project, sequence, dimensions, tool, fields):
    """Use the shared typed edit and the already loaded source dimensions, without reading files on GTK."""
    from .operations import ProjectSession, apply_edit

    ref = SequenceRef.of(sequence)
    if tool not in TOOL_FIELDS or not fields or set(fields).difference(TOOL_FIELDS[tool]):
        raise ValueError('Choose parameters from one tool.')
    candidate = ProjectSession(project, max_history=1)
    candidate.sequences = (sequence,)
    updated = apply_edit(candidate, {'clip': asdict(ref), _GROUP[tool]: fields})
    validate_project_sources(updated, (sequence,), lambda _: dimensions)
    return updated


def comparison_settings(settings, mode, tool=None, saved=None, *, source_size=None):
    """Derive a temporary display stack. No mode touches the project or delivery defaults."""
    if mode == 'current':
        return settings
    if mode in ('A', 'B'):
        if not isinstance(saved, ToolSnapshot):
            raise ValueError(f'Store settings in {mode} first.')
        values = _merge(settings, saved.settings, saved.tools)
        # A/B snapshots belong to this clip. Its generated photos and temporal effects can be
        # auditioned here, but do not belong in reusable presets for a different shoot.
        if saved.tools == ALL_TOOLS:
            values = replace(values, temporal_effects=saved.settings.temporal_effects,
                             gap_repairs=saved.settings.gap_repairs)
        return values
    if mode not in ('before', 'solo', 'bypass'):
        raise ValueError('Choose a comparison mode.')
    if mode != 'bypass':
        _tools((tool,))
    # Colour drift and Deflicker measure the same source areas, even when only
    # one correction is active. Turning off brightness must not move the sample.
    references = {field: getattr(settings, field) for field in _REFERENCE_FIELDS}
    if mode == 'before':
        values = _merge(settings, _DEFAULTS, (tool,))
        if tool == 'trim':
            return replace(values, transform_pieces=())
        if tool == 'deflicker' and settings.color_drift_enabled:
            return replace(values, **references)
        if tool == 'crop' and settings.crop_enabled and settings.pan_zoom_enabled and source_size:
            from .pan_zoom import validate_pan_zoom
            try:
                validate_pan_zoom(values, source_size)
            except ValueError:
                # The motion rectangles may require the crop's aspect ratio.
                return replace(values, pan_zoom_enabled=False)
        return values
    # Keep the source clock and cut boundaries. Transform pieces refer to those boundaries.
    # Geometry is expressed in the crop's canvas, including normalized warp coordinates.
    keep = {'trim', 'retime'}
    if mode == 'solo':
        keep.add(tool)
        if tool in ('straighten', 'transform', 'pan_zoom', 'warp'):
            keep.add('crop')
    values = replace(_merge(settings, _DEFAULTS, set(ALL_TOOLS) - keep), temporal_effects=(), gap_repairs=())
    return replace(values, **references) if 'color_drift' in keep else values
