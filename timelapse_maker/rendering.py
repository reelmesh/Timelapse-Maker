"""Shared sequential export operations for the desktop and headless adapters."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import fcntl
import hashlib
import os
from pathlib import Path

from . import APP_ID
from ._scratch import scratch_directory
from ._storage import check_output_storage
from .preferences import freeze_runtime_preferences
from .combined import combined_path, render_combined, delivery_comment
from .deflicker import ExposureSession
from .engine import TimingMap, ffmpeg_command, kept_frames, output_path, render_settings_from_dict, trimmed_sequence
from .native import analysis_free, exposure_correcting, native_command, stabilize_active
from .stabilize import StabilizeSession
from .playback import DECODE_LOCK
from .project import SequenceRef
from .pan_zoom import validate_pan_zoom
from .straighten import validate_straighten
from .warp import validate_warp
from .lens import validate_lens
from .naming import disambiguate, resolve_template


@dataclass(frozen=True)
class RenderResult:
    completed: tuple[Path, ...] = ()
    failed: Path | None = None
    cancelled: bool = False
    message: str = "Render queue finished."
    success: bool = True
    planned: tuple[Path, ...] = ()
    unchecked: tuple[str, ...] = ()


def validate_project_sources(project, sequences, dimensions=None, *, check_files=False, cancelled=None):
    """Validate saved edits; optional metadata probing stays outside GTK-free code."""
    render_settings_from_dict(asdict(project.settings))
    for sequence in sequences:
        settings = project.settings_for(SequenceRef.of(sequence))
        render_settings_from_dict(asdict(settings))
        TimingMap(settings, sequence.frame_count).output_frames
        validate_pan_zoom(settings)
        validate_straighten(settings)
        validate_warp(settings)
        validate_lens(settings)
        if check_files and settings.lens_profile is not None:
            from .metadata import inspect_file
            # Calibrations are fixed for a clip. Every consumed photo must match;
            # headers only, cancellable, before an output file is created.
            for frame in kept_frames(sequence, settings):
                info = inspect_file(frame, cancelled=cancelled)
                validate_lens(settings, (info['width'], info['height']), info)
        if check_files:
            for frame in sequence.frames:
                if not frame.is_file():
                    raise ValueError(f"Source frame is missing: {frame}")
        if dimensions is None or not (settings.deflicker_region or settings.stabilize_region or settings.spots or settings.crop_enabled or settings.pan_zoom_enabled or settings.straighten_enabled or settings.transform_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount)):
            continue
        size = dimensions(sequence.frames[0])
        if size is None:
            continue
        width, height = size
        validate_pan_zoom(settings, size)
        validate_straighten(settings, size)
        validate_warp(settings, size)
        validate_lens(settings, size)
        if settings.deflicker_region is not None:
            x, y, w, h = settings.deflicker_region
            if x + w > width or y + h > height:
                raise ValueError(f"The reference area for {sequence.frames[0].name} extends beyond its source frame.")
        if settings.stabilize_region is not None:
            x, y, w, h = settings.stabilize_region
            if x + w > width or y + h > height:
                raise ValueError(f"The Stabilize area for {sequence.frames[0].name} extends beyond its source frame.")
        if any(x > width or y > height for x, y, _ in settings.spots):
            raise ValueError(f"A spot for {sequence.frames[0].name} lies outside its source frame.")
        if settings.crop_enabled and settings.crop_width and settings.crop_height:
            if settings.crop_x + settings.crop_width > width or settings.crop_y + settings.crop_height > height:
                raise ValueError(f"The crop for {sequence.frames[0].name} extends beyond its {width} × {height} frame.")


def planned_outputs(project, sequences, output_dir, name_template=None):
    """Return the ordered output paths without starting any decoding or writing.

    name_template None reads the export-name-template preference. A name shared by
    several scanned sequences gets a short stable source id; any remaining repeat
    gets " (2)", " (3)"… in order. Existing files are not renamed.
    """
    name_template = resolve_template(name_template)
    if not str(output_dir).strip():
        raise ValueError("Choose an output folder.")
    if type(project.combine_sequences) is not bool:
        raise ValueError("Combined output mode must be true or false.")
    ordered = project.ordered_sequences(sequences)
    if not ordered:
        raise ValueError("No sequences selected.")
    for sequence in ordered:
        settings = project.settings_for(SequenceRef.of(sequence))
        render_settings_from_dict(asdict(settings))
        TimingMap(settings, sequence.frame_count).output_frames
    directory = Path(output_dir).expanduser()
    if project.combine_sequences:
        paths = (combined_path(project, directory, name_template),)
    else:
        name = lambda sequence: output_path(sequence, directory, project.settings_for(SequenceRef.of(sequence)), name_template)
        planned = [(sequence, name(sequence)) for sequence in ordered]
        # A name shared by any scanned sequence gets a short source id, so it doesn't depend on what is selected.
        counts = {}
        for sequence in sequences:
            key = str(name(sequence)).casefold()
            counts[key] = counts.get(key, 0) + 1
        paths = tuple(_with_source_id(path, sequence) if counts.get(str(path).casefold(), 0) > 1 else path
                      for sequence, path in planned)
    paths = disambiguate(paths)
    if len(set(paths)) != len(paths):
        raise ValueError("Selected sequences would write the same output file.")
    return paths


def _with_source_id(path, sequence):
    digest = hashlib.sha1(repr(SequenceRef.of(sequence)).encode("utf-8")).hexdigest()[:6]
    return path.with_name(f"{path.stem} ({digest}){path.suffix}")


def _validate_destinations(paths, sequences):
    sources = {frame.resolve() for sequence in sequences for frame in sequence.frames}
    source_inodes = set()
    for sequence in sequences:
        for frame in sequence.frames:
            stat = frame.stat()
            source_inodes.add((stat.st_dev, stat.st_ino))
    for path in paths:
        target = path.resolve()
        stat = path.stat() if path.exists() else None
        if target in sources or (stat and (stat.st_dev, stat.st_ino) in source_inodes):
            raise ValueError(f"Output would overwrite a source frame: {path}")
        if path.exists() and not path.is_file():
            raise ValueError(f"Output is not a regular file: {path}")


def _overwrite_command(command, overwrite):
    command = list(command)
    command[command.index("--overwrite") + 1] = "1" if overwrite else "0"
    return command


def _run_separate(runner, command, destination, total, overwrite, progress, log):
    if "--ptm-native=1" in command:
        with DECODE_LOCK:
            return runner.run(_overwrite_command(command, overwrite), total, progress, log)
    # Legacy FFmpeg also publishes only a completed file, including on cancellation.
    with scratch_directory(destination.parent, ".ptm-job-") as scratch:
        temporary = Path(scratch) / destination.name
        command = list(command)
        command[-1] = str(temporary)
        command[command.index("-y")] = "-n"
        with DECODE_LOCK:
            code = runner.run(command, total, progress, log)
        if code or runner._cancelled.is_set():
            return code or -15
        from ._storage import publish_file
        publish_file(temporary, destination, overwrite=overwrite)
        return 0


def _export_lock_path() -> Path:
    # /run/user/UID/app/APP_ID is the same directory inside and outside the Flatpak sandbox,
    # so the GUI, a host CLI and an MCP server all contend for one lock.
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    return runtime / "app" / APP_ID / "export.lock"


@contextmanager
def _export_lock():
    """Yield True while this process holds the machine-wide export lock, False if another export does."""
    path = _export_lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    except OSError:
        # shortcut: without a writable runtime dir there is no cross-process lock; per-process guards still apply.
        yield True
        return
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


@freeze_runtime_preferences
def render_project(project, sequences, output_dir, runner, cache_root, *, validate_only=False, **options):
    """Only one export may run on this machine at a time; validation needs no lock."""
    if validate_only is not True:
        with _export_lock() as acquired:
            if not acquired:
                return RenderResult((), None, False, "Another export is running. Wait for it to finish, then export again.",
                                    success=False)
            return _render_project(project, sequences, output_dir, runner, cache_root, validate_only=validate_only, **options)
    return _render_project(project, sequences, output_dir, runner, cache_root, validate_only=validate_only, **options)


def _render_project(project, sequences, output_dir, runner, cache_root, *, overwrite=False, status=None, log=None,
                    validate_only=False, name_template=None):
    """Check or render one snapshot; validation never analyzes or publishes media."""
    completed = []
    outputs = ()
    current = None
    unchecked = ("Full-source decoding", "Deflicker analysis and reference-area bounds",
                 "Final encoded size and future output writability/free space") if validate_only is True else ()

    def report(phase, index, count, name, frame=0, total=None):
        if status:
            status(phase, index, count, name, frame, total)

    def write_log(message):
        if log:
            log(message)

    def result(message):
        cancelled = runner._cancelled.is_set()
        return RenderResult(tuple(completed), current, cancelled,
                            ("Validation cancelled." if validate_only else "Render cancelled.") if cancelled else message,
                            success=False, planned=outputs, unchecked=unchecked)

    try:
        if type(validate_only) is not bool:
            raise ValueError("Validation mode must be true or false.")
        if type(overwrite) is not bool:
            raise ValueError("Overwrite permission must be true or false.")
        if runner._cancelled.is_set():
            return result("Render cancelled.")
        name_template = resolve_template(name_template)
        outputs = planned_outputs(project, sequences, output_dir, name_template)
        selected = project.ordered_sequences(sequences)
        validate_project_sources(project, selected, check_files=True, cancelled=runner._cancelled.is_set)
        _validate_destinations(outputs, selected)
        for current in outputs:
            if not overwrite and os.path.lexists(current):
                raise FileExistsError(f"Output already exists; explicitly allow overwrite: {current}")
        current = outputs[0]
        directory = Path(output_dir).expanduser()
        check_output_storage(directory)
        if project.combine_sequences:
            code = render_combined(project, selected, directory, runner, cache_root, overwrite=overwrite,
                status=lambda phase, name, frame, total: report(phase, 1, 1, name, frame, total), log=log,
                validate_only=validate_only, name_template=name_template)
            if code or (validate_only and runner._cancelled.is_set()):
                return result("Combined export checks failed; see the log." if validate_only else "Combined export failed; see the log.")
            if validate_only:
                return RenderResult(message="Native preflight passed.", planned=outputs, unchecked=unchecked)
            completed.append(current)
            write_log(f"Completed combined file: {current}")
        else:
            directory.mkdir(parents=True, exist_ok=True)
            jobs = []
            for index, (sequence, current) in enumerate(zip(selected, outputs), 1):
                if runner._cancelled.is_set():
                    return result("Render cancelled.")
                settings = project.settings_for(SequenceRef.of(sequence))
                planning = analysis_free(settings)
                command = [] if settings.pan_zoom_enabled or settings.straighten_enabled or settings.transform_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount) else ffmpeg_command(sequence, directory, planning)[0]
                command = native_command(sequence, planning, current, command)
                native = "--ptm-native=1" in command
                comment = delivery_comment(project, [sequence])
                if native:
                    command.extend(('--comment', comment))
                else:
                    command[-1:-1] = ['-metadata', 'comment=' + comment]
                if validate_only and not native:
                    raise ValueError("Standalone validation requires the native renderer.")
                if settings.crop_enabled and not native:
                    raise ValueError("Cropped export requires the native renderer to validate source bounds.")
                if exposure_correcting(settings) and not native:
                    raise ValueError("Deflicker, Exposure ramp and Colour drift export require the native renderer")
                if native:
                    command = _overwrite_command(command, overwrite)
                    report("Checking", index, len(selected), current.name)
                    write_log(f"Checking {current.name}")
                    with DECODE_LOCK:
                        code = runner.run([*command, "--preflight", "1"], on_log=log)
                    if code or runner._cancelled.is_set():
                        return result(f"Export checks failed for {current.name}; see the log.")
                timing = TimingMap(settings, sequence.frame_count)
                jobs.append((sequence, command, current, trimmed_sequence(sequence, settings).frame_count if native else timing.output_frames))
            if validate_only:
                return RenderResult(message="Native preflight passed.", planned=outputs, unchecked=unchecked)
            for index, (sequence, command, current, total) in enumerate(jobs, 1):
                if runner._cancelled.is_set():
                    return result("Render cancelled.")
                settings = project.settings_for(SequenceRef.of(sequence))
                check_output_storage(directory)
                exposure, stabilize = ExposureSession(), StabilizeSession()
                try:
                    write_log(f"Rendering {current.name}")
                    report("Rendering", index, len(jobs), current.name)
                    analyzing = lambda frame, total: report("Analyzing", index, len(jobs), current.name, frame, total)
                    if exposure_correcting(settings):
                        write_log(f"Analyzing exposure for {current.name}")
                        exposure.prepare(sequence, settings, cache_root, runner, analyzing)
                        exposure.verify(runner)
                    if stabilize_active(settings):
                        write_log(f"Analyzing camera motion for {current.name}")
                        stabilize.prepare(sequence, settings, cache_root, runner, analyzing)
                        stabilize.verify(runner)
                    if exposure_correcting(settings) or stabilize_active(settings):
                        command = native_command(sequence, settings, current, command,
                                                 exposure=exposure if exposure_correcting(settings) else None,
                                                 stabilize=stabilize if stabilize_active(settings) else None)
                        command.extend(('--comment', delivery_comment(project, [sequence])))
                    code = _run_separate(runner, command, current, total, overwrite,
                        lambda frame, total: report("Rendering", index, len(jobs), current.name, frame, total), log)
                finally:
                    exposure.close()
                    stabilize.close()
                if code:
                    return result(f"Render failed for {current.name}; see the log.")
                completed.append(current)
                report("Rendering", index, len(jobs), current.name, total, total)
                write_log(f"Completed {index}/{len(jobs)}: {current}")
        return RenderResult(tuple(completed), message="Render queue finished.", planned=outputs)
    except Exception as error:
        return result(f"{'Validation' if validate_only else 'Render'} failed: {error}")
