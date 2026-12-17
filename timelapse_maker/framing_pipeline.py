"""Shared stage selection and coordinate domains for non-destructive framing."""
from dataclasses import replace

# Spots and Stabilize act on the raw source, ahead of Lens (docs/CLEANUP_TOOLS.md).
TOOLS = ('spots', 'stabilize', 'lens', 'crop', 'straighten', 'transform', 'pan_zoom', 'warp')


def stage_settings(settings, tool, *, output=False):
    """Keep preceding edits for Source and include this edit for Output."""
    index = TOOLS.index(tool) + int(output)
    active = set(TOOLS[:index])
    return replace(settings,
        lens_profile=settings.lens_profile if 'lens' in active else None,
        lens_manual_enabled=settings.lens_manual_enabled and 'lens' in active,
        crop_enabled=settings.crop_enabled and 'crop' in active,
        straighten_enabled=settings.straighten_enabled and 'straighten' in active,
        transform_enabled=settings.transform_enabled and 'transform' in active,
        pan_zoom_enabled=settings.pan_zoom_enabled and 'pan_zoom' in active,
        warp_enabled=settings.warp_enabled and 'warp' in active,
        spots_enabled=settings.spots_enabled and 'spots' in active,
        stabilize_enabled=settings.stabilize_enabled and 'stabilize' in active)


def framing_domain(settings, size):
    from .pan_zoom import pan_zoom_domain
    return pan_zoom_domain(settings, size)


def framing_matrix(settings, size):
    from .transform import geometry_matrix
    return geometry_matrix(settings, size)
