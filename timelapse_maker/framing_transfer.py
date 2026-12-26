"""Copy selected framing overrides atomically between checked sequences."""
from dataclasses import replace

from .metadata import inspect_file
from .project import Crop, Lens, PanZoom, SequenceRef, Straighten, Transform, Warp
from .rendering import validate_project_sources


FRAMING_TOOLS = {
    'crop': ('crops', Crop),
    'pan_zoom': ('pan_zooms', PanZoom),
    'straighten': ('straightens', Straighten),
    'transform': ('transforms', Transform),
    'warp': ('warps', Warp),
    'lens': ('lenses', Lens),
}


def transfer_framing(project, source, targets, tools, sequences, *, source_settings=None):
    """Return a validated project; leave its history and all files untouched."""
    targets, tools = tuple(targets), tuple(tools)
    if not tools or any(tool not in FRAMING_TOOLS for tool in tools):
        raise ValueError('Choose valid framing tools to paste.')
    if not targets or len(set(targets)) != len(targets) or source in targets:
        raise ValueError('Choose other sequences to receive framing settings.')
    refs = (source, *targets)
    if any(ref not in project.selected_sequences for ref in refs):
        raise ValueError('Framing source and targets must be checked sequences.')
    available = {SequenceRef.of(sequence): sequence for sequence in sequences}
    if any(ref not in available for ref in refs):
        raise ValueError('Framing source and targets must be online.')
    metadata = {available[ref].frames[0]: inspect_file(available[ref].frames[0]) for ref in refs}

    def dimensions(path):
        info = metadata[path]
        return info['width'], info['height']

    if any(tool != 'lens' for tool in tools):
        source_size = dimensions(available[source].frames[0])
        if any(dimensions(available[ref].frames[0]) != source_size for ref in targets):
            raise ValueError('Geometry settings require matching source dimensions; no scaling is applied.')
    if source_settings is None:
        source_settings = project.settings_for(source)
    changes = {}
    for tool in tools:
        field, model = FRAMING_TOOLS[tool]
        copied = model.of(source_settings)
        default = model.of(project.settings)
        values = dict(getattr(project, field))
        for ref in targets:
            # The clipboard represents clip framing. Each target's pieces
            # belong to its own cut list, including any inherited overrides.
            value = (replace(copied, transform_pieces=values.get(ref, default).transform_pieces)
                     if model is Transform else copied)
            if value == default:
                values.pop(ref, None)
            else:
                values[ref] = value
        changes[field] = tuple(values.items())
    candidate = replace(project, **changes)
    target_sequences = [available[ref] for ref in targets]
    validate_project_sources(candidate, target_sequences, dimensions,
        check_files=any(candidate.settings_for(ref).lens_profile is not None for ref in targets))
    return candidate
