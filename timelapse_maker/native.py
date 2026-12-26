"""Direct-library export planning; no GTK imports or media buffers in Python."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
from .preferences import runtime_values
import shutil
import uuid

from .engine import Codec, RenderSettings, Sequence, TimingMap, cut_select_filter, delivery_codec, retime_filter, scale_filter, trimmed_sequence, video_filters
from .delivery_options import ENCODER_FIELDS, encoder_options, PASS_FRAME_LIMIT, special_sampling


PHOTO_FORMATS = {
    'png': Codec('png', 'PNG · lossless RGB16', 'png', '.png', 'rgb48be', extra=('-compression_level', '3')),
    'tiff': Codec('tiff', 'TIFF · lossless RGB16', 'tiff', '.tif', 'rgb48le', extra=('-compression_algo', 'deflate')),
    'jpeg': Codec('jpeg', 'JPEG · lossy 8-bit 4:4:4', 'mjpeg', '.jpg', 'yuvj444p'),
    'webp': Codec('webp', 'WebP · lossless after RGB8 conversion', 'libwebp', '.webp', 'bgra',
                  extra=('-lossless', '1', '-quality', '80')),
    'dpx': Codec('dpx', 'DPX · uncompressed RGB16', 'dpx', '.dpx', 'rgb48be'),
    'exr': Codec('exr', 'OpenEXR · linear RGB float32 from tagged SDR', 'exr', '.exr', 'gbrpf32le',
                 extra=('-format', 'float', '-compression', 'zip16')),
}
ANIMATION_FORMATS = {
    'apng': Codec('apng', 'Animated PNG · lossless RGB16', 'apng', '.apng', 'rgb48be',
                  extra=('-compression_level', '3')),
    'animated-webp': Codec('animated-webp', 'Animated WebP · lossless after RGB8 conversion',
                           'libwebp', '.webp', 'bgra', extra=('-lossless', '1', '-quality', '80')),
    'gif': Codec('gif', 'GIF · 256-colour RGB332 palette', 'gif', '.gif', 'rgb8', extra=('-gifflags', '0')),
}
PHOTO_OUTPUTS = PHOTO_FORMATS | ANIMATION_FORMATS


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


def deflicker_active(settings) -> bool:
    return settings.deflicker_enabled and settings.deflicker_strength > 0


def ramp_active(settings) -> bool:
    return getattr(settings, 'ramp_enabled', False)


def color_drift_active(settings) -> bool:
    return getattr(settings, 'color_drift_enabled', False) and settings.color_drift_strength > 0


def exposure_correcting(settings) -> bool:
    """Any per-frame exposure curve: Deflicker, Exposure ramp or Colour drift."""
    return deflicker_active(settings) or ramp_active(settings) or color_drift_active(settings)


def spots_active(settings) -> bool:
    return getattr(settings, 'spots_enabled', False) and bool(settings.spots)


def denoise_active(settings) -> bool:
    from .temporal import active
    return (getattr(settings, 'denoise_enabled', False) and settings.denoise_strength > 0) or active(settings)


def stabilize_active(settings) -> bool:
    return getattr(settings, 'stabilize_enabled', False)


def analysis_free(settings, *, keep_stabilize=False):
    """Settings for planning/preflight before any analysis pass exists."""
    return replace(settings, deflicker_enabled=False, ramp_enabled=False, color_drift_enabled=False,
                   stabilize_enabled=keep_stabilize and settings.stabilize_enabled)


def validate_export_backend(settings, *, executable=None) -> str:
    """Check the original stack before preflight strips effects awaiting their analysis."""
    backend = (os.environ["TIMELAPSE_BACKEND"] if "TIMELAPSE_BACKEND" in os.environ
               else runtime_values().get("processing-backend", "auto"))
    if backend not in {"auto", "cpu", "cuda", "hip"}:
        raise ValueError("TIMELAPSE_BACKEND must be auto, cpu, cuda or hip")
    if stabilize_active(settings):
        if backend not in {"auto", "cpu"}:
            raise ValueError("Stabilize currently requires the CPU backend")
        if executable is None and native_executable() is None:
            raise ValueError("Stabilize requires the native renderer")
        if settings.stabilize_model != 'translation':
            return 'cpu'
    if settings.scale_policy in ("pad", "crop") or special_sampling(settings):
        if backend not in ("auto", "cpu"):
            raise ValueError("Custom framing or resampling requires Automatic or CPU processing.")
        return "cpu"
    return backend


def layout_arguments(settings):
    """Keep the custom output canvas distinct from the spatial sampler's canvas."""
    if settings.scale_policy in ("pad", "crop"):
        return ["--layout-size", f"{settings.custom_width},{settings.custom_height}"]
    if special_sampling(settings):
        return ["--custom-sampler", "1"]
    return []


def native_command(sequence: Sequence, settings: RenderSettings, destination: Path, fallback: list[str], *,
                   exposure=None, stabilize=None, numbered_png=False, photo_format=None, delivery_frames=None) -> list[str]:
    """``exposure`` is a prepared ExposureSession; ``stabilize`` a StabilizeSession or StabilizePlan."""
    from .engine import validate_cleanup, validate_deflicker
    if type(numbered_png) is not bool:
        raise ValueError("Numbered PNG selection must be true or false.")
    if photo_format is not None and (numbered_png or not isinstance(photo_format, str) or photo_format not in PHOTO_OUTPUTS):
        raise ValueError("Choose one supported photo or animation format.")
    if numbered_png:
        photo_format = 'png'
    codec = PHOTO_OUTPUTS[photo_format] if photo_format else delivery_codec(settings)
    if photo_format and (settings.output_colour != "source" or settings.output_range != "auto"):
        raise ValueError("Photo outputs use source colour. Choose automatic range and source colour.")
    validate_deflicker(settings)
    validate_cleanup(settings)
    correcting = exposure_correcting(settings)
    stabilizing = stabilize_active(settings)
    cleaning = spots_active(settings) or denoise_active(settings) or stabilizing
    executable = native_executable()
    moving = getattr(settings, 'pan_zoom_enabled', False)
    straightening = getattr(settings, 'straighten_enabled', False)
    warping = getattr(settings, 'warp_enabled', False)
    lensing = getattr(settings, 'lens_profile', None) is not None or getattr(settings, 'lens_manual_enabled', False)
    transforming = getattr(settings, 'transform_enabled', False)
    if (straightening or warping or lensing or transforming) and executable is None:
        raise ValueError("Lens, Straighten/perspective, Transform and Warp require the native renderer for 16-bit processing")
    if moving:
        from .pan_zoom import validate_pan_zoom
        validate_pan_zoom(settings)
        if executable is None:
            raise ValueError("Pan & Zoom requires the native renderer for 16-bit processing")
    if correcting and (executable is None or exposure is None):
        raise ValueError("Deflicker, Exposure ramp and Colour drift export require a prepared native exposure analysis")
    if cleaning and executable is None:
        raise ValueError("Spots, Stabilize and Denoise require the native renderer")
    if stabilizing and stabilize is None:
        raise ValueError("Stabilize export requires a prepared motion analysis")
    if executable is None:
        if photo_format:
            raise ValueError("Numbered photo export requires the native renderer.")
        if codec.hardware:
            raise ValueError("Hardware encoding requires the native renderer and GPU memory containment")
        if settings.two_pass or settings.output_colour != "source" or settings.output_range != "auto" or settings.enc_level:
            raise ValueError("Two passes, explicit colour and level checking require the native renderer.")
        return fallback
    # Measured full exports currently favor CPU; GPU processing remains an explicit choice.
    backend = validate_export_backend(settings, executable=executable)
    from .hardware import gpu_allowed, worker_limits
    if backend == "auto" and not gpu_allowed("auto"):
        backend = "cpu"   # Automatic never fails for want of a GPU memory limit; Preferences explains why
    limits = worker_limits()
    source = trimmed_sequence(sequence, settings)
    if stabilizing:
        from .stabilize import analysis_key, offsets_key
        if stabilize.path is None:
            raise ValueError("Stabilize export requires a prepared motion analysis")
        if stabilize.key != analysis_key(sequence, settings) or stabilize.offsets_key != offsets_key(settings):
            raise ValueError("Motion analysis does not match the export settings")
    geometry_arguments = (straighten_arguments(settings, source.frames[0], frame_count=sequence.frame_count,
                                               stabilize_zoom=(stabilize.zoom if settings.stabilize_fill else 1.) if stabilizing else None)
                          if straightening or warping or lensing or transforming or stabilizing else [])
    geometric = bool(geometry_arguments)  # neutral settings emit no geometry and keep the plain path
    # Geometry can run on the CUDA spatial module (auto falls back to CPU); plain Pan & Zoom stays CPU.
    if geometric and backend not in {"auto", "cpu", "cuda"}:
        raise ValueError("Lens, Straighten/perspective, Transform and Warp support the CPU or CUDA backend")
    if moving and not geometric and backend not in {"auto", "cpu"}:
        raise ValueError("Pan & Zoom currently requires the CPU backend")
    if moving and not geometric:
        backend = "cpu"
    retime = retime_filter(settings, sequence.frame_count, settings.input_fps)
    # Native decodes the contiguous In..Out slice (pts = decode index) and applies deflicker per
    # decode index before --filter, so the exposure curve stays in that contiguous domain. Cuts
    # drop frames here, ahead of setpts, so N, fps, Pan & Zoom progress (counted on --filter
    # output) and --pan-moving all see only kept frames. Geometry is per frame and index-free.
    cuts = cut_select_filter(settings)
    if cuts:
        retime = f"{cuts},{retime}"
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
        "--frames", str(source.frame_count), "--input-fps", str(settings.input_fps),
        "--output-fps", settings.rate or str(settings.output_fps),
        "--filter", ",".join(filters), "--gpu-filter", ",".join(post_filters),
        "--encoder", codec.codec, "--pixel-format", codec.pix_fmt,
        "--output", str(destination), "--temporary", str(temporary), "--overwrite", "0" if photo_format else "1",
        "--backend", backend, "--gpu-dir", gpu_dir,
        "--crop-x", str(settings.crop_x if settings.crop_enabled else 0),
        "--crop-y", str(settings.crop_y if settings.crop_enabled else 0),
        "--crop-width", str(settings.crop_width if settings.crop_enabled else 0),
        "--crop-height", str(settings.crop_height if settings.crop_enabled else 0),
        "--memory-mib", limits[0], "--vram-mib", limits[1],
    ]
    if photo_format:
        command += ["--animation" if photo_format in ANIMATION_FORMATS else
                    "--numbered-png" if photo_format == 'png' else "--numbered-images",
                    str(TimingMap(settings, sequence.frame_count).output_frames)]
    elif settings.timecode:
        command += ["--timecode", settings.timecode]
    if not photo_format:
        if delivery_frames is None and (settings.rate_control == "size" or settings.two_pass):
            delivery_frames = TimingMap(settings, sequence.frame_count).output_frames
        if settings.two_pass:
            if not 1 <= delivery_frames <= PASS_FRAME_LIMIT:
                raise ValueError(f"Two-pass statistics support at most {PASS_FRAME_LIMIT:,} output frames.")
            command += ["--two-pass", str(delivery_frames)]
        if settings.output_colour != "source":
            command += ["--output-colour", settings.output_colour]
        if settings.output_range != "auto":
            command += ["--output-range", settings.output_range]
    command += layout_arguments(settings)
    if moving:
        command += pan_zoom_arguments(settings, TimingMap(settings, sequence.frame_count).moving_frames)
    command += geometry_arguments
    if stabilizing:
        from .stabilize import stabilize_arguments
        command += stabilize_arguments(stabilize)
    command += cleanup_arguments(settings, sequence.frame_count)
    options = codec.options(settings.crf) if photo_format else encoder_options(settings, codec, delivery_frames)
    for key, value in zip(options[::2], options[1::2]):
        command += ["--option", key.lstrip("-").removesuffix(":v"), value]
    if correcting:
        from .deflicker import curve_key, with_exposure
        if (exposure.analysis is None or exposure.key != exposure.analysis_key(sequence, settings)
                or exposure.curve_key != curve_key(settings)):
            raise ValueError("Exposure analysis does not match the export settings")
        command = with_exposure(command, exposure.curve)
    return command


def straighten_arguments(settings, source, *, frame_count=None, output_frame=None, stabilize_zoom=None, metadata=None,
                         exact_output=False):
    """Compose shared Straighten/Transform/Warp geometry; native rechecks bounded source dimensions.

    Export passes ``frame_count``: a Transform with per-piece overrides then adds a
    ``--geometry-pieces`` schedule keyed by output tick. A single-frame preview passes
    ``output_frame`` (and ``frame_count``) and gets only the matrix of the piece showing it.
    ``exact_output`` keeps the export sampler when that piece alone is neutral.
    ``stabilize_zoom`` (Stabilize on; 1 = no fill) always emits geometry, because the native
    stabilize shift is applied after ``--geometry-inverse``; a fill zoom >1 about the source
    centre is folded into that inverse, ahead of the rest of the geometry.
    """
    from .metadata import inspect_file
    from .straighten import inverse_matrix, straighten_matrix
    if metadata is None:
        metadata = inspect_file(source)
    size = metadata['width'], metadata['height']
    identity = (1., 0., 0., 0., 1., 0., 0., 0., 1.)
    schedule = ((0, 0),)  # (first output tick, TimingMap piece index)
    if getattr(settings, 'transform_enabled', False):
        from .transform import geometry_matrix, piece_ticks, uniform
        if not uniform(settings):
            if frame_count is None:
                raise ValueError("Per-piece Transform geometry requires the clip frame count")
            ticks = {}
            for tick, piece in piece_ticks(settings, frame_count):
                ticks[tick] = piece  # FFmpeg fps keeps the last input when pieces share a tick
            schedule = tuple(sorted(ticks.items()))
            if output_frame is not None and not exact_output:
                schedule = ((0, [piece for tick, piece in schedule if tick <= output_frame][-1]),)
        matrices = [geometry_matrix(settings, size, piece=piece) for _, piece in schedule]
        # Only changes of matrix need a schedule entry; pieces without overrides share the clip's.
        kept = [i for i, matrix in enumerate(matrices) if i == 0 or matrix != matrices[i - 1]]
        schedule, matrices = tuple(schedule[i] for i in kept), [matrices[i] for i in kept]
    else:
        matrices = [straighten_matrix(settings, size)]
    inverses = [inverse_matrix(matrix) for matrix in matrices]
    if stabilize_zoom is not None:
        if not (isinstance(stabilize_zoom, (int, float)) and 1 <= stabilize_zoom <= 2):
            raise ValueError("Camera motion is too large for Stabilize zoom to fill; use Smooth or turn off Zoom to fill")
        # The subject tracker stores its optimal fill centre and scale in
        # the per-frame homography. The translation tracker uses this matrix.
        k = 1 / stabilize_zoom if settings.stabilize_model == 'translation' else 1.
        cx, cy = size[0] / 2, size[1] / 2
        # Inverse fill: q -> c + (q - c)/zoom, applied after the other inverse geometry.
        fill = (k, 0., cx*(1-k), 0., k, cy*(1-k), 0., 0., 1.)
        inverses = [tuple(sum(fill[3*r + j] * inverse[3*j + c] for j in range(3)) for r in range(3) for c in range(3))
                    for inverse in inverses]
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
    if stabilize_zoom is None and not lens_arguments and not warp_arguments and all(matrix == identity for matrix in matrices):
        return []
    if output_frame is not None and len(schedule) > 1:
        # Export uses the same spatial sampler for every piece, even those with an
        # identity matrix. Switching to swscale for these would change edge pixels.
        index = max(i for i, (tick, _) in enumerate(schedule) if tick <= output_frame)
        schedule, inverses = (schedule[index],), [inverses[index]]
    clamp = not lens_arguments and (not settings.straighten_enabled or settings.straighten_auto_fill)
    if stabilize_zoom is not None and not settings.stabilize_fill:
        clamp = False  # moving edges stay visible as black rather than smeared
    if clamp and getattr(settings, 'transform_enabled', False):
        # Clip-wide rule, so a preview's single piece samples edges exactly as the export does.
        from .transform import geometry_border
        clamp = geometry_border(settings, size) == 'clamp'
    pieces = (['--geometry-pieces', ';'.join(f'{tick}:' + ','.join(repr(value) for value in inverse)
                                            for (tick, _), inverse in zip(schedule, inverses))]
              if len(schedule) > 1 else [])
    if pieces and len(pieces[1]) > 120_000:  # one argv string is capped at 128 KiB on Linux
        raise ValueError("Too many Transform piece overrides for one export; reduce the per-piece overrides")
    return ['--geometry-inverse', ','.join(repr(value) for value in inverses[0]),
            '--geometry-source', ','.join(map(str, size)),
            '--geometry-border', 'clamp' if clamp else 'black',
            *pieces, *warp_arguments, *lens_arguments]


def denoise_breaks(settings, frame_count):
    """Decode indices (In = 0) where a piece or a cut starts; Denoise never averages across them."""
    timing = TimingMap(settings, frame_count)
    first = settings.trim_start
    return sorted(({start - first for start, _ in timing.pieces} | {a - first for a, _ in settings.trim_cuts}) - {0})


def denoise_window(settings, frame_count, source_index):
    """(first source index, frame count, centre) of a single-frame Denoise window, clipped at
    the sequence ends, cuts and piece boundaries."""
    from .temporal import active_repairs, radius, trail_period
    half = radius(settings)
    timing = TimingMap(settings, frame_count)
    start, end = next(((a, b) for a, b in timing.pieces if a <= source_index < b), (source_index, source_index + 1))
    history = (source_index - start) % period if (period := trail_period(settings)) else 0
    first, last = max(start, source_index - history - half), min(end, source_index + half + 1)
    # A repaired sample on either edge needs one more original, never a chain of replacements.
    repairs = active_repairs(timing)
    left = any(i == first and a < first for i, _, a, _ in repairs)
    right = any(i == last - 1 and b >= last for i, _, _, b in repairs)
    first -= left
    last += right
    return first, last - first, source_index - first


def cleanup_arguments(settings, frame_count, *, source_index=None):
    """Spots and Denoise flags; a single-frame preview passes ``source_index`` (Denoise then needs
    the caller to decode ``denoise_window``) and gets ``--denoise-centre`` instead of breaks."""
    arguments = []
    if spots_active(settings):
        arguments += ['--spots', ';'.join(','.join(repr(float(v)) for v in spot) for spot in settings.spots)]
    if denoise_active(settings):
        from .temporal import arguments as temporal_arguments, radius
        timing = TimingMap(settings, frame_count)
        strength = settings.denoise_strength if settings.denoise_enabled else 0.
        arguments += ['--denoise-frames', str(radius(settings) * 2 + 1),
                      '--denoise-strength', repr(float(strength))]
        first, count = settings.trim_start, timing.last_source - settings.trim_start + 1
        if source_index is not None:
            first, count, centre = denoise_window(settings, frame_count, source_index)
            arguments += ['--denoise-centre', str(centre)]
        elif breaks := denoise_breaks(settings, frame_count):
            arguments += ['--denoise-breaks', ','.join(map(str, breaks))]
        arguments += temporal_arguments(timing, first, count, source_index)
    return arguments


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


def still_preview_command(source: Path, destination: Path, max_size: int = 1280, *, decode_scale: int = 1,
                          display: bool = False) -> list[str]:
    """Bounded source-view image; source coordinates remain separate from preview pixels.

    decode_scale > 1 asks the renderer for a reduced JPEG (IDCT) decode; the reported
    source size stays the full stored raster. Uncropped, geometry-free views only.
    display writes one 8-bit playback-cache frame (read with playback.read_still) instead of a 16-bit PNG:
    the same 8-bit pixels as a playback-cache frame, without the PNG encode and decode (about half a still's time).
    """
    if type(max_size) is not int or not 2 <= max_size <= 1280:
        raise ValueError("Still preview size must be an integer between 2 and 1280")
    if type(decode_scale) is not int or decode_scale not in {1, 2, 4, 8}:
        raise ValueError("Decode scale must be 1, 2, 4 or 8")
    sequence = Sequence(source.parent, "", source.suffix, 0, 1, (source,))
    command = native_command(sequence, RenderSettings(codec_id="ffv1_mkv", input_fps=1, output_fps=1), destination, [])
    if not command:
        raise ValueError("Native renderer is required for color-managed still previews")
    while "--option" in command:
        index = command.index("--option")
        del command[index:index + 3]
    factor = f"min(1,min({max_size}/iw,{max_size}/ih))"
    filters = f"scale=w='max(2,round(iw*{factor}))':h='max(2,round(ih*{factor}))':flags=lanczos,format=rgb48be"
    for flag, value in {"--input": str(source), "--backend": "cpu", "--encoder": "ptm-display" if display else "png",
                        "--pixel-format": "rgb48be", "--filter": filters, "--gpu-filter": filters}.items():
        command[command.index(flag) + 1] = value
    # Disposable transport: compression costs more than the decode/scale on real photographs.
    scaled = ["--decode-scale", str(decode_scale)] if decode_scale != 1 else []
    if scaled:
        from .hardware import decode_device
        device = decode_device(runtime_values().get('processing-backend', 'auto'))
        scaled += ["--hw-decode", device] if device else []
    return [*command, "--still-preview", "1", *scaled, *([] if display else ["--option", "compression_level", "0"])]


IDENTITY_GEOMETRY = '1.0,0.0,0.0,0.0,1.0,0.0,0.0,0.0,1.0'


def _recipe_files(parts, inputs, files, cancelled):
    """Hash exactly the analysis bytes published for a recipe. A partial copy is never visible to a reader."""
    from contextlib import ExitStack, nullcontext, suppress
    import hashlib
    import json

    snapshots = {}
    with ExitStack() as stack:
        def directory(name, parent=None):
            if parent is not None:
                with suppress(FileExistsError):
                    os.mkdir(name, 0o700, dir_fd=parent)
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        root_fd = None
        if files is not None and inputs:
            root = Path(files)
            root.parent.mkdir(parents=True, exist_ok=True)
            root_fd = directory(root.name, directory(root.parent))

        def discard(name, temporary):
            if snapshots[name] == temporary:
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=root_fd)

        for name, source in inputs.items():
            staging = nullcontext()
            if root_fd is not None:
                temporary = f'.recipe-{uuid.uuid4().hex}'
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root_fd)
                snapshots[name] = temporary
                stack.callback(discard, name, temporary)
                staging = os.fdopen(fd, 'wb')
            else:
                snapshots[name] = source
            digest = hashlib.sha256()
            with staging as copy, open(source, 'rb') as raw:
                while block := raw.read(256 * 1024):
                    if cancelled():
                        raise ValueError('Viewer recipe cancelled')
                    digest.update(block)
                    if copy is not None:
                        copy.write(block)
            parts[name] = digest.hexdigest()
        key = hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]
        if root_fd is not None:
            folder = root / key
            folder_fd = directory(key, root_fd)

            def check_folder():
                if (not os.path.samestat(root.lstat(), os.fstat(root_fd))
                        or not os.path.samestat(folder.lstat(), os.fstat(folder_fd))):
                    raise ValueError('Viewer cache folder changed while saving effects')

            # Anchor both sides of the rename. A concurrent folder replacement
            # cannot redirect writes, and must not yield a recipe for a stale path.
            check_folder()
            for name in inputs:
                os.replace(snapshots[name], name, src_dir_fd=root_fd, dst_dir_fd=folder_fd)
                snapshots[name] = folder / name
            check_folder()
        return key, snapshots


_FINISHED_DEFAULTS = {
    name: RenderSettings.__dataclass_fields__[name].default for name in (
        'codec_id', 'crf', 'output_basename', 'metadata_mode', 'metadata_comment', *ENCODER_FIELDS,
        'input_fps', 'output_fps', 'rate', 'timecode', 'hold_seconds', 'hold_saved_seconds',
        'retime_enabled', 'retime_speed', 'retime_preset', 'retime_nodes',
    ) if name != 'output_range'
}


def finished_pixel_settings(settings: RenderSettings) -> RenderSettings:
    """Keep an in-flight per-photo window when only encoding or presentation timing changes.

    Cuts can affect exposure and stabilisation. Keep them, all sampling and colour options
    (including output range), and unknown future fields in the memo by default.
    """
    if all(getattr(settings, name) == default for name, default in _FINISHED_DEFAULTS.items()):
        return settings
    return replace(settings, **_FINISHED_DEFAULTS)


def finished_window_recipe(sequence: Sequence, settings, *, exposure=None, stabilize=None, files=None,
                           cancelled=lambda: False):
    """(key, plan, hook) that turns a playback cache window of ``sequence`` into finished viewer frames, or None.

    ``sequence`` is the trimmed clip (decode index 0 = In), the domain of the exposure and motion analyses.
    ``hook(command, start)`` edits a ``playback_cache_command`` for the window starting at ``start``. Analysis
    files are copied into ``files`` (a directory) so a later re-analysis cannot change a window mid-build.
    None when the stack changes no pixels (proxies already show it) or cannot be cached per source frame:
    animated Pan & Zoom (its progress is an output tick), per-piece Transform, Denoise (temporal).
    """
    from .deflicker import _signature, curve_key
    from .engine import scale_filter
    from .metadata import inspect_file
    from .stabilize import analysis_key as motion_key, offsets_key
    if cancelled() or getattr(settings, 'pan_zoom_enabled', False) or denoise_active(settings):
        return None
    if getattr(settings, 'transform_enabled', False):
        from .transform import uniform
        if not uniform(settings):
            return None
    stabilizing, correcting = stabilize_active(settings), exposure_correcting(settings)
    artifacts = {}
    if stabilizing:
        motion, offsets = getattr(stabilize, 'analysis', None), getattr(stabilize, 'offsets_key', None)
        analysis_key = getattr(stabilize, 'key', None)
        if (motion is None or offsets != offsets_key(settings) or stabilize.path is None
                or not analysis_key or analysis_key[1:] != motion_key(sequence, settings)[1:]):
            return None
        artifacts['offsets.ptm'] = stabilize.path
    if correcting:
        brightness, curve = getattr(exposure, 'analysis', None), getattr(exposure, 'curve_key', None)
        analysis_key = getattr(exposure, 'key', None)
        if (brightness is None or curve != curve_key(settings) or exposure.curve is None
                or not analysis_key or analysis_key[1:] != exposure.analysis_key(sequence, settings)[1:]):
            return None
        artifacts['exposure.ptm'] = exposure.curve
    metadata = inspect_file(sequence.frames[0])
    geometry = straighten_arguments(settings, sequence.frames[0], metadata=metadata, stabilize_zoom=(
        (stabilize.zoom if settings.stabilize_fill else 1.) if stabilizing else None))
    spots = cleanup_arguments(settings, sequence.frame_count) if spots_active(settings) else []
    crop = settings.crop_enabled
    layout = layout_arguments(settings)
    if not (geometry or spots or crop or stabilizing or correcting or layout):
        return None
    # These are worker-side stats over the exact In..Out domain. The key is shared by
    # the GTK texture, the process RAM cache and the on-disk finished windows.
    signature = _signature(sequence, cancelled)
    if ((stabilizing and motion.source_signature != signature)
            or (correcting and brightness.source_signature != signature)):
        return None
    size = metadata['width'], metadata['height']
    if not geometry:  # a reduced decode samples crops through the geometry stage
        geometry = ['--geometry-inverse', IDENTITY_GEOMETRY, '--geometry-source', f'{size[0]},{size[1]}',
                    '--geometry-border', 'clamp']
    delivery = scale_filter(settings)
    region = max(settings.crop_width, settings.crop_height) if crop else max(size)
    scale = next((s for s in (8, 4, 2, 1) if region / s >= 1024), 1)
    plan = (max(2, min(1280, -(-region // scale))), scale)
    crop_flags = [(flag, str(value)) for flag, value in (
        ('--crop-x', settings.crop_x), ('--crop-y', settings.crop_y),
        ('--crop-width', settings.crop_width), ('--crop-height', settings.crop_height))] if crop else []
    parts = {'v': 2, 'source': signature, 'geometry': geometry, 'spots': spots,
             'crop': crop_flags, 'delivery': delivery, 'plan': plan}
    if layout:
        # A custom sampler can use the full edited canvas even at original scale,
        # where the filter text alone is identical to the single-pass resize.
        parts['layout'] = layout
    key, snapshots = _recipe_files(parts, artifacts, files, cancelled)
    # A worker may have changed a curve while we copied it. An old generation must
    # never serve a new correction, even when both target the same photographs.
    if (cancelled() or (stabilizing and (stabilize.analysis is not motion or stabilize.offsets_key is not offsets))
            or (correcting and (exposure.analysis is not brightness or exposure.curve_key is not curve))):
        return None

    # Geometry runs on the NVIDIA card when the hardware policy allows it (probe passed, memory limit in force).
    # Cache windows need an explicit backend; a window that fails is not retried and the viewer keeps the mesh.
    from .hardware import gpu_allowed
    backend = os.environ.get('TIMELAPSE_PREVIEW_BACKEND') or (
        'cuda' if gpu_allowed(runtime_values().get('processing-backend', 'auto')) else 'cpu')
    if stabilizing and settings.stabilize_model != 'translation':
        backend = 'cpu'

    state = {'backend': backend}

    def fallback():
        """After a failed window: render on the CPU from now on (this recipe only); True when that changed."""
        if state['backend'] == 'cpu':
            return False
        state['backend'] = 'cpu'
        return True

    def hook(command, start):
        command = list(command)
        viewer = command[command.index('--filter') + 1]
        command[command.index('--filter') + 1] = 'format=gbrp16le'
        command[command.index('--gpu-filter') + 1] = ','.join(part for part in (delivery, viewer) if part)
        command[command.index('--backend') + 1] = state['backend']
        for flag, value in crop_flags:
            command[command.index(flag) + 1] = value
        command += geometry + spots + layout
        if stabilizing:
            command += ['--stabilize-file', str(snapshots['offsets.ptm']), '--stabilize-start', str(start)]
        if correcting:
            from .deflicker import with_exposure
            command = with_exposure(command, snapshots['exposure.ptm'], start=start)
        return command
    hook.fallback = fallback   # Recipe.fallback; the (key, plan, hook) shape stays for callers
    hook.source_signature = signature   # reject a changed source between recipe preparation and window building
    return key, plan, hook


def playback_cache_command(sequence: Sequence, destination: Path, cache_mib: int = 5120, *, indices=None,
                           max_size: int = 1280, decode_scale: int = 1) -> list[str]:
    if type(cache_mib) is not int or not 1 <= cache_mib <= 5120:
        raise ValueError("Playback disk budget must be between 1 and 5120 MiB")
    command = still_preview_command(sequence.frames[0], destination, max_size, decode_scale=decode_scale)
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
