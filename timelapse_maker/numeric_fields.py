"""Existing editor controls, their units and reset values. Navigation sliders stay independent."""
from gi.repository import Gtk

from .engine import CODECS, RenderSettings
from .stabilize_ui import SMOOTH_DEFAULT


def _source_extent(axis, *, crop=False):
    def extent(window):
        if not window._preview_size:
            return None
        offset = (window.crop_x, window.crop_y)[axis].get_value_as_int() if crop else 0
        return max(2, window._preview_size[axis] - offset)
    return extent


def _pair(controls, first, second):
    # Inspector rows have both a parameter label and individual X/Y or W/H labels.
    label = first.get_parent().get_prev_sibling()
    if isinstance(label, Gtk.Label):
        controls.label(label, first, second)


def bind_editor(controls, window):
    bind = controls.bind
    defaults = RenderSettings()
    bind(window.input_fps, 'Input frames per second', defaults.input_fps)
    bind(window.output_fps, 'Output frames per second', defaults.output_fps)
    bind(window.crf, 'Encoding quality', lambda w: CODECS[w.codec_combo.get_active_id()].crf)
    if hasattr(window, 'delivery_options'):
        for key, title in (('bitrate_kbps', 'Average bitrate in kb/s'), ('target_mib', 'Target video size in MiB'),
                           ('sharpen', 'Output sharpening percentage')):
            bind(window.delivery_options.controls[key], title, getattr(defaults, key))
    bind(window.retime_speed, 'Overall speed multiplier', defaults.retime_speed)
    bind(window.crop_x, 'Crop left in source pixels', 0)
    bind(window.crop_y, 'Crop top in source pixels', 0)
    for axis, name in enumerate(('width', 'height')):
        bind(getattr(window, 'crop_' + name), f'Crop {name} in source pixels',
             _source_extent(axis, crop=True), entry=(2, 32768, 1, 0))
        bind(getattr(window, 'custom_' + name), f'Delivery {name} in pixels',
             _source_extent(axis), entry=(2, 32768, 1, 0))

    transform = window.transform_editor.fields
    for axis in ('x', 'y'):
        bind(transform[axis], f'Position {axis.upper()} in canvas pixels', 0)
        bind(transform['zoom_' + axis], f'Zoom {axis.upper()} multiplier', 1)
    _pair(controls, transform['x'], transform['y'])
    _pair(controls, transform['zoom_x'], transform['zoom_y'])
    bind(transform['rotation'], 'Rotation in degrees', 0)

    pan = window.pan_zoom_editor
    for i, key in enumerate(('x', 'y', 'width', 'height')):
        bind(pan.fields[key], f'Pan and zoom {key} in source pixels',
             lambda w, i=i: w.pan_zoom_editor.domain()[i])
    _pair(controls, pan.fields['x'], pan.fields['y'])
    _pair(controls, pan.fields['width'], pan.fields['height'])
    bind(pan.zoom, 'Pan and zoom multiplier', 1)

    warp = window.warp_editor
    for key, entry in warp.counts.items():
        bind(entry, f'Warp grid {key}', getattr(defaults, 'warp_' + key), entry=(2, 16, 1, 0))
    for key, scale in warp.sliders.items():
        bind(scale, f'Warp {key} percent', getattr(defaults, 'warp_' + key) * 100, digits=0)

    lens = window.lens_editor
    for key, scale in lens.strengths.items():
        bind(scale, key.replace('_', ' ').capitalize(), getattr(defaults, key), digits=2)
    bind(lens.slider, 'Manual lens correction', defaults.lens_manual_amount, digits=3)
    bind(lens.amount, 'Manual lens correction', defaults.lens_manual_amount, entry=(-.25, .25, .005, 3))
    bind(lens.focal, 'Focal length in mm', lambda w: (w._preview_metadata or {}).get('focal_length_mm'),
         entry=(.01, 10000, .1, 2))

    trim = window.trim_editor
    bind(trim.first, 'First source frame', 1)
    bind(trim.last, 'Last source frame', lambda w: w.trim_editor.sequence.frame_count if w.trim_editor.sequence else None)
    bind(trim.speed, 'Speed multiplier', defaults.retime_speed)
    bind(trim.speed_percent, 'Speed percent', defaults.retime_speed * 100)
    bind(trim.duration, 'Moving duration in seconds',
         lambda w: w._preview_timing.trimmed_count / w.input_fps.get_value() if w._preview_timing else None)
    bind(trim.hold, 'End hold duration in the selected unit', defaults.hold_seconds)
    retime = window.retime_editor
    bind(retime.frame, 'Selected node source frame')
    bind(retime.speed, 'Selected node speed multiplier', 1)
    for side, (frame, speed) in retime.handle_fields.items():
        bind(frame, f'{side.title()} handle source frame')
        bind(speed, f'{side.title()} handle speed multiplier', 1)

    exposure = window.deflicker_editor
    for index, field in enumerate(exposure.fields):
        key = ('left', 'top', 'width', 'height')[index]
        bind(field, f'Brightness reference {key} in source pixels', 0 if index < 2 else _source_extent(index - 2))
    bind(exposure.window, 'Deflicker window in frames', defaults.deflicker_window)
    bind(exposure.references.passes, 'Deflicker maximum passes', defaults.deflicker_passes)
    bind(exposure.references.weight, 'Deflicker area weight', defaults.deflicker_weight)
    bind(exposure.strength, 'Deflicker strength percent', defaults.deflicker_strength * 100,
         digits=0, readout=exposure.percent)
    cleanup = window.cleanup_editors
    bind(cleanup['ramp'].window, 'Exposure ramp window in frames', defaults.ramp_window)
    bind(cleanup['color_drift'].window, 'Colour drift window in frames', defaults.color_drift_window)
    bind(cleanup['color_drift'].balance, 'White balance in stops', defaults.color_drift_balance)
    bind(cleanup['color_drift'].tint, 'Tint in stops', defaults.color_drift_tint)
    bind(cleanup['stabilize'].smoothing, 'Stabilize smoothing in frames', SMOOTH_DEFAULT)
    tracking = cleanup['stabilize'].tracking
    bind(tracking.limit, 'Stabilize fill limit', defaults.stabilize_zoom_limit)
    for axis, field in zip('XY', tracking.coords):
        bind(field, f'Canvas corner {axis} in source pixels')
    bind(cleanup['spots'].size, 'New spot radius in source pixels', 8)
    for key, title in (('color_drift', 'Colour drift'), ('denoise', 'Denoise')):
        tool = cleanup[key]
        bind(tool.strength, f'{title} strength percent', getattr(defaults, key + '_strength') * 100,
             digits=0, readout=tool.percent)
