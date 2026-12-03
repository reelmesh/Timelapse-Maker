"""Direct-library export planning; no GTK imports or media buffers in Python."""
from __future__ import annotations

import os
from pathlib import Path
from .preferences import runtime_values
import shutil
import uuid

from .engine import CODECS, RenderSettings, Sequence, TimingMap, retime_filter, scale_filter, trimmed_sequence, video_filters


def native_executable() -> Path | None:
    override = os.environ.get("TIMELAPSE_RENDERER")
    if override == "ffmpeg":
        return None
    if override:
        path = Path(override).expanduser()
        if not path.is_file() or not os.access(path, os.X_OK):
            raise ValueError(f"Native renderer is not executable: {path}")
        return path.resolve()
    installed = shutil.which("timelapse-render")
    if installed:
        return Path(installed).resolve()
    development = Path(__file__).resolve().parent.parent / "build-native" / "native" / "timelapse-render"
    return development if development.is_file() and os.access(development, os.X_OK) else None


def native_command(sequence: Sequence, settings: RenderSettings, destination: Path, fallback: list[str], *, exposure=None) -> list[str]:
    from .engine import validate_deflicker
    validate_deflicker(settings)
    correcting = settings.deflicker_enabled and settings.deflicker_strength > 0
    executable = native_executable()
    moving = getattr(settings, 'pan_zoom_enabled', False)
    straightening = getattr(settings, 'straighten_enabled', False)
    warping = getattr(settings, 'warp_enabled', False)
    lensing = getattr(settings, 'lens_profile', None) is not None or getattr(settings, 'lens_manual_enabled', False)
    if (straightening or warping or lensing) and executable is None:
        raise ValueError("Lens, Straighten/perspective and Warp require the native renderer for 16-bit processing")
    if moving:
        from .pan_zoom import validate_pan_zoom
        validate_pan_zoom(settings)
        if executable is None:
            raise ValueError("Pan & Zoom requires the native renderer for 16-bit processing")
    if correcting and (executable is None or exposure is None):
        raise ValueError("Deflicker export requires a prepared native exposure analysis")
    if executable is None:
        if CODECS[settings.codec_id].hardware:
            raise ValueError("Hardware encoding requires the native renderer and GPU memory containment")
        return fallback
    # Measured full exports currently favor CPU; GPU processing remains an explicit choice.
    backend = os.environ["TIMELAPSE_BACKEND"] if "TIMELAPSE_BACKEND" in os.environ else runtime_values()["processing-backend"]
    if backend not in {"auto", "cpu", "cuda", "hip"}:
        raise ValueError("TIMELAPSE_BACKEND must be auto, cpu, cuda or hip")
    source = trimmed_sequence(sequence, settings)
    geometry_arguments = straighten_arguments(settings, source.frames[0]) if straightening or warping or lensing else []
    geometric = bool(geometry_arguments)  # neutral settings emit no geometry and keep the plain path
    # Geometry can run on the CUDA spatial module (auto falls back to CPU); plain Pan & Zoom stays CPU.
    if geometric and backend not in {"auto", "cpu", "cuda"}:
        raise ValueError("Lens, Straighten/perspective and Warp support the CPU or CUDA backend")
    if moving and not geometric and backend not in {"auto", "cpu"}:
        raise ValueError("Pan & Zoom currently requires the CPU backend")
    if moving and not geometric:
        backend = "cpu"
    codec = CODECS[settings.codec_id]
    retime = retime_filter(settings, sequence.frame_count, settings.input_fps)
    filters = video_filters(settings, codec.pix_fmt, retime)
    post_filters = [f for f in filters if not f.startswith(("crop=", "scale="))]
    if moving or geometry_arguments:
        filters = [retime, 'format=gbrp16le']
        post_filters = [part for part in (scale_filter(settings), f'format={codec.pix_fmt}') if part]
    # Each runner owns this private directory, including cleanup after a forced kill.
    temporary = destination.parent / f".ptm-job-{uuid.uuid4().hex}" / destination.name
    gpu_dir = os.environ.get("TIMELAPSE_GPU_DIR")
    if not gpu_dir:
        if (executable.parent / "timelapse-kernels.ptx").exists() or (executable.parent / "timelapse-hip.so").exists():
            gpu_dir = str(executable.parent)
        else:
            prefix = executable.parent.parent
            candidates = [prefix / "lib" / "timelapse-maker", prefix / "lib64" / "timelapse-maker"]
            gpu_dir = str(next((p for p in candidates if p.is_dir()), candidates[0]))
    command = [
        str(executable), "--ptm-native=1", "--input", str(sequence.pattern), "--start", source.start_number,
        "--frames", str(source.frame_count), "--input-fps", str(settings.input_fps), "--output-fps", str(settings.output_fps),
        "--filter", ",".join(filters), "--gpu-filter", ",".join(post_filters),
        "--encoder", codec.codec, "--pixel-format", codec.pix_fmt,
        "--output", str(destination), "--temporary", str(temporary), "--overwrite", "1",
        "--backend", backend, "--gpu-dir", gpu_dir,
        "--crop-x", str(settings.crop_x if settings.crop_enabled else 0),
        "--crop-y", str(settings.crop_y if settings.crop_enabled else 0),
        "--crop-width", str(settings.crop_width if settings.crop_enabled else 0),
        "--crop-height", str(settings.crop_height if settings.crop_enabled else 0),
        "--memory-mib", os.environ.get("TIMELAPSE_MEMORY_MIB", "4096"),
        "--vram-mib", os.environ.get("TIMELAPSE_VRAM_MIB", "1024"),
    ]
    if moving:
        command += pan_zoom_arguments(settings, TimingMap(settings, sequence.frame_count).moving_frames)
    command += geometry_arguments
    if codec.crf is not None:
        command += ["--option", codec.quality, str(settings.crf)]
    if codec.preset:
        command += ["--option", "deadline" if codec.codec == "libvpx-vp9" else "preset", codec.preset]
    for key, value in zip(codec.extra[::2], codec.extra[1::2]):
        command += ["--option", key.lstrip("-").removesuffix(":v"), value]
    if correcting:
        from .deflicker import with_exposure
        if exposure.key != exposure.analysis_key(sequence, settings) or exposure.curve_key != (settings.deflicker_strength, settings.deflicker_window):
            raise ValueError("Exposure analysis does not match the export settings")
        command = with_exposure(command, exposure.curve)
    return command


def straighten_arguments(settings, source):
    """Compose shared Straighten/Warp geometry; native rechecks bounded source dimensions."""
    from .metadata import inspect_file
    from .straighten import inverse_matrix, straighten_matrix
    metadata = inspect_file(source)
    size = metadata['width'], metadata['height']
    matrix = straighten_matrix(settings, size)
    lens_arguments = []
    if getattr(settings, 'lens_profile', None) is not None or getattr(settings, 'lens_manual_enabled', False):
        from .lens import compile_lens
        lens = compile_lens(settings, size, metadata=metadata)
        if lens.active or lens.vignetting or lens.tca:
            import math
            width, height = size
            # The worker accepts vignetting/TCA only with stages; an identity stage maps nothing.
            stages = lens.stages or ((width/2, height/2, 2/math.hypot(width, height), 1., 0., 0., 0., 0.),)
            lens_arguments = ['--lens-stages', ';'.join(','.join(repr(value) for value in stage) for stage in stages)]
            for flag, values in (('--lens-vignetting', lens.vignetting), ('--lens-tca', lens.tca)):
                if values:
                    lens_arguments += [flag, ','.join(repr(float(value)) for value in values)]
    warp_arguments = []
    if getattr(settings, 'warp_enabled', False):
        from .warp import compile_warp
        field = compile_warp(settings, size)
        if field.contraction:
            warp_arguments = ['--warp-grid', f'{settings.warp_columns},{settings.warp_rows}',
                              '--warp-strength', f'{settings.warp_influence!r},{settings.warp_diffusion!r}',
                              '--warp-points', ';'.join(','.join(repr(value) for value in point) for point in field.points)]
    if not lens_arguments and not warp_arguments and matrix == (1., 0., 0., 0., 1., 0., 0., 0., 1.):
        return []
    return ['--geometry-inverse', ','.join(repr(value) for value in inverse_matrix(matrix)),
            '--geometry-source', ','.join(map(str, size)),
            '--geometry-border', 'clamp' if not lens_arguments and (not settings.straighten_enabled or settings.straighten_auto_fill) else 'black',
            *warp_arguments, *lens_arguments]


def pan_zoom_arguments(settings, moving_frames, *, output_frame=None):
    """One bounded motion description; native sampling runs after source retiming."""
    from .pan_zoom import validate_pan_zoom
    validate_pan_zoom(settings)
    arguments = ['--pan-start', ','.join(map(str, settings.pan_zoom_start)),
                 '--pan-end', ','.join(map(str, settings.pan_zoom_end)),
                 '--pan-motion', settings.pan_zoom_motion, '--pan-moving', str(moving_frames)]
    if output_frame is not None:
        arguments += ['--pan-frame', str(output_frame)]
    return arguments


def still_preview_command(source: Path, destination: Path, max_size: int = 1280) -> list[str]:
    """Bounded source-view image; source coordinates remain separate from preview pixels."""
    if type(max_size) is not int or not 2 <= max_size <= 1280:
        raise ValueError("Still preview size must be an integer between 2 and 1280")
    sequence = Sequence(source.parent, "", source.suffix, 0, 1, (source,))
    command = native_command(sequence, RenderSettings(codec_id="ffv1_mkv", input_fps=1, output_fps=1), destination, [])
    if not command:
        raise ValueError("Native renderer is required for color-managed still previews")
    while "--option" in command:
        index = command.index("--option")
        del command[index:index + 3]
    factor = f"min(1,min({max_size}/iw,{max_size}/ih))"
    filters = f"scale=w='max(2,round(iw*{factor}))':h='max(2,round(ih*{factor}))':flags=lanczos,format=rgb48be"
    for flag, value in {"--input": str(source), "--backend": "cpu", "--encoder": "png",
                        "--pixel-format": "rgb48be", "--filter": filters, "--gpu-filter": filters}.items():
        command[command.index(flag) + 1] = value
    # Disposable transport: compression costs more than the decode/scale on real photographs.
    return [*command, "--still-preview", "1", "--option", "compression_level", "0"]


def playback_cache_command(sequence: Sequence, destination: Path, cache_mib: int = 5120, *, indices=None) -> list[str]:
    if type(cache_mib) is not int or not 1 <= cache_mib <= 5120:
        raise ValueError("Playback disk budget must be between 1 and 5120 MiB")
    command = still_preview_command(sequence.frames[0], destination)
    for flag, value in {"--input": str(sequence.pattern), "--start": sequence.start_number,
                        "--frames": str(sequence.frame_count)}.items():
        command[command.index(flag) + 1] = value
    command[command.index("--still-preview")] = "--preview-cache"
    if indices is not None:
        if not (1 <= len(indices) <= 24 and sequence.frame_count <= 24
                and all(type(i) is int and 0 <= i < sequence.frame_count for i in indices)
                and all(a < b for a, b in zip(indices, indices[1:]))):
            raise ValueError("Playback indices must be ordered unique frames within one window")
        command.extend(["--preview-indices", ",".join(map(str, indices))])
    return [*command, "--cache-mib", str(cache_mib)]
