"""Shared sequential export operations for the desktop and headless adapters."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import os
from pathlib import Path

from ._scratch import scratch_directory
from ._storage import check_output_storage
from .preferences import freeze_runtime_preferences
from .combined import combined_path, render_combined, delivery_comment
from .deflicker import ExposureSession
from .engine import TimingMap, ffmpeg_command, output_path, render_settings_from_dict
from .native import native_command
from .playback import DECODE_LOCK
from .project import SequenceRef
from .pan_zoom import validate_pan_zoom
from .straighten import validate_straighten
from .warp import validate_warp
from .lens import validate_lens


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
            timing = TimingMap(settings, sequence.frame_count)
            for frame in sequence.frames[settings.trim_start:timing.last_source + 1]:
                info = inspect_file(frame, cancelled=cancelled)
                validate_lens(settings, (info['width'], info['height']), info)
        if check_files:
            for frame in sequence.frames:
                if not frame.is_file():
                    raise ValueError(f"Source frame is missing: {frame}")
        if dimensions is None or not (settings.deflicker_region or settings.crop_enabled or settings.pan_zoom_enabled or settings.straighten_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount)):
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
        if settings.crop_enabled and settings.crop_width and settings.crop_height:
            if settings.crop_x + settings.crop_width > width or settings.crop_y + settings.crop_height > height:
                raise ValueError(f"The crop for {sequence.frames[0].name} extends beyond its {width} × {height} frame.")


def planned_outputs(project, sequences, output_dir):
    """Return the ordered output paths without starting any decoding or writing."""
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
    paths = ((combined_path(project, directory),) if project.combine_sequences else
             tuple(output_path(sequence, directory, project.settings_for(SequenceRef.of(sequence)))
                   for sequence in ordered))
    if len(set(paths)) != len(paths):
        raise ValueError("Selected sequences would write the same output file.")
    return paths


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


@freeze_runtime_preferences
def render_project(project, sequences, output_dir, runner, cache_root, *, overwrite=False, status=None, log=None,
                   validate_only=False):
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
        outputs = planned_outputs(project, sequences, output_dir)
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
                validate_only=validate_only)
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
                planning = replace(settings, deflicker_enabled=False)
                command = [] if settings.pan_zoom_enabled or settings.straighten_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount) else ffmpeg_command(sequence, directory, planning)[0]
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
                if settings.deflicker_enabled and settings.deflicker_strength > 0 and not native:
                    raise ValueError("Deflicker export requires the native renderer")
                if native:
                    command = _overwrite_command(command, overwrite)
                    report("Checking", index, len(selected), current.name)
                    write_log(f"Checking {current.name}")
                    with DECODE_LOCK:
                        code = runner.run([*command, "--preflight", "1"], on_log=log)
                    if code or runner._cancelled.is_set():
                        return result(f"Export checks failed for {current.name}; see the log.")
                timing = TimingMap(settings, sequence.frame_count)
                jobs.append((sequence, command, current, timing.trimmed_count if native else timing.output_frames))
            if validate_only:
                return RenderResult(message="Native preflight passed.", planned=outputs, unchecked=unchecked)
            for index, (sequence, command, current, total) in enumerate(jobs, 1):
                if runner._cancelled.is_set():
                    return result("Render cancelled.")
                settings = project.settings_for(SequenceRef.of(sequence))
                check_output_storage(directory)
                exposure = ExposureSession()
                try:
                    write_log(f"Rendering {current.name}")
                    report("Rendering", index, len(jobs), current.name)
                    if settings.deflicker_enabled and settings.deflicker_strength > 0:
                        write_log(f"Analyzing brightness for {current.name}")
                        exposure.prepare(sequence, settings, cache_root, runner,
                            lambda frame, total: report("Analyzing", index, len(jobs), current.name, frame, total))
                        exposure.verify(runner)
                        command = native_command(sequence, settings, current, command, exposure=exposure)
                    code = _run_separate(runner, command, current, total, overwrite,
                        lambda frame, total: report("Rendering", index, len(jobs), current.name, frame, total), log)
                finally:
                    exposure.close()
                if code:
                    return result(f"Render failed for {current.name}; see the log.")
                completed.append(current)
                report("Rendering", index, len(jobs), current.name, total, total)
                write_log(f"Completed {index}/{len(jobs)}: {current}")
        return RenderResult(tuple(completed), message="Render queue finished.", planned=outputs)
    except Exception as error:
        return result(f"{'Validation' if validate_only else 'Render'} failed: {error}")
