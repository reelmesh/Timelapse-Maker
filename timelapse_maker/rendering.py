"""Shared sequential export operations for the desktop and headless adapters."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
import fcntl
import hashlib
import os
from pathlib import Path
import stat

from . import APP_ID
from ._scratch import scratch_directory
from ._storage import check_output_storage, publish_file
from .cache_storage import check_output_folder
from .size_estimate import RAW_BYTES, check_uncompressed_space, uncompressed_demand
from .preferences import freeze_runtime_preferences
from .combined import combined_path, render_combined, delivery_comment
from .deflicker import ExposureSession
from .engine import Sequence, TimingMap, ffmpeg_command, kept_frames, output_path, render_settings_from_dict, trimmed_sequence
from .native import analysis_free, exposure_correcting, native_command, stabilize_active, validate_export_backend
from .stabilize import StabilizeSession
from .playback import DECODE_LOCK
from .project import Project, SequenceRef, migration_backups
from .pan_zoom import validate_pan_zoom
from .straighten import validate_straighten
from .warp import validate_warp
from .lens import validate_lens
from .naming import disambiguate, resolve_template


_CHECKPOINT = ContextVar('delivery_checkpoint', default=None)


@contextmanager
def publication_checkpoint(checkpoint):
    """Bind the queue journal only to the current synchronous delivery operation."""
    token = _CHECKPOINT.set(checkpoint)
    try:
        yield
    finally:
        _CHECKPOINT.reset(token)


@dataclass(frozen=True)
class RenderResult:
    completed: tuple[Path, ...] = ()
    failed: Path | None = None
    cancelled: bool = False
    message: str = "Render queue finished."
    success: bool = True
    planned: tuple[Path, ...] = ()
    unchecked: tuple[str, ...] = ()


def _output_identity(path):
    """Include the resolved destination so a redirected directory invalidates review too."""
    resolved = path.resolve()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return resolved, None
    return resolved, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory_id(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino


@dataclass(frozen=True)
class OutputReview:
    """Exact destinations and prior files seen when overwrite permission was requested."""
    template: str
    paths: tuple[Path, ...]
    identities: tuple[tuple[Path, tuple[int, ...] | None], ...]
    directory: Path
    directory_id: tuple[int, int] | None
    project_path: Path | None = None

    @property
    def existing(self):
        return tuple(path for path, (_, identity) in zip(self.paths, self.identities) if identity is not None)

    def check(self, index):
        """Return whether this path was an existing file. Never extend permission to a new one."""
        path = self.paths[index]
        if (path.parent.resolve() != self.directory
                or (self.directory_id is not None and _directory_id(self.directory) != self.directory_id)
                or _output_identity(path) != self.identities[index]):
            raise ValueError(f"Destination changed after review. Review the export again: {path}")
        if self.identities[index][1] is not None:
            protect_project_files((path,), self.project_path)
        else:
            check_output_folder(self.directory)
        return self.identities[index][1] is not None


def protect_project_files(paths, project_path):
    """Keep deliveries out of disposable caches and protect project files, backups and aliases."""
    paths = tuple(map(Path, paths))
    for parent in {path.parent for path in paths}:
        check_output_folder(parent.resolve())
    if not paths or project_path is None and not any(os.path.lexists(path) for path in paths):
        return
    from .versions import protected_files
    project = Path(project_path).expanduser().resolve() if project_path is not None else None
    protected = {path.resolve() for path in protected_files(project)}
    if project is not None:
        protected.add(project)
        protected.update(path.resolve() for path in migration_backups(project))
    inodes = {_directory_id(path) for path in protected} - {None}
    for path in paths:
        if path.resolve() in protected or _directory_id(path) in inodes:
            raise ValueError("Export cannot replace the project file or its versioned backups.")


def review_outputs(project, sequences, output_dir, name_template=None, *, project_path=None):
    if project.variants:
        from .variants import active
        if active(project).kind != 'video':
            raise ValueError('This output is a photo sequence. Use export-photos or photo_export, or select a video output.')
    template = resolve_template(name_template)
    paths = planned_outputs(project, sequences, output_dir, template)
    directory = paths[0].parent.resolve()
    identities = tuple(map(_output_identity, paths))
    protected = Path(project_path).expanduser().resolve() if project_path is not None else None
    protect_project_files(paths, protected)
    return OutputReview(template, paths, identities, directory, _directory_id(directory), protected)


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
        tracking = (settings.stabilize_region or settings.stabilize_regions or settings.stabilize_exclusions
                    or settings.stabilize_corners)
        if dimensions is None or not (settings.deflicker_region or settings.deflicker_regions or tracking or settings.spots or settings.crop_enabled or settings.pan_zoom_enabled or settings.straighten_enabled or settings.transform_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount)):
            continue
        size = dimensions(sequence.frames[0])
        if size is None:
            continue
        width, height = size
        validate_pan_zoom(settings, size)
        validate_straighten(settings, size)
        validate_warp(settings, size)
        validate_lens(settings, size)
        for region in (settings.deflicker_region, *settings.deflicker_regions):
            if region is None:
                continue
            x, y, w, h = region[:4]
            if x + w > width or y + h > height:
                raise ValueError(f"The reference area for {sequence.frames[0].name} extends beyond its source frame.")
        for area in (settings.stabilize_region, *settings.stabilize_regions, *settings.stabilize_exclusions):
            if area is None:
                continue
            x, y, w, h = area
            if x + w > width or y + h > height:
                raise ValueError(f"The Stabilize area for {sequence.frames[0].name} extends beyond its source frame.")
        if any(x > width or y > height for x, y in settings.stabilize_corners):
            raise ValueError("A Stabilize canvas corner lies outside its source frame.")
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
        def name(sequence):
            ref = SequenceRef.of(sequence)
            path = output_path(sequence, directory, project.settings_for(ref), name_template)
            return _with_source_id(path, sequence) if ref.instance_id else path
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
    ref = SequenceRef.of(sequence)
    digest = hashlib.sha1((repr(ref) + ref.instance_id).encode("utf-8")).hexdigest()[:6]
    return path.with_name(f"{path.stem} ({digest}){path.suffix}")


def _source_frames(sequences, project=None):
    physical = {SequenceRef.of(sequence).source_ref: sequence.frames for sequence in sequences}
    if project is not None:
        for clip in project.clips:
            ref = clip.reference
            if not ref.instance_id and ref not in physical and clip.source:
                physical[ref] = tuple(Path(ref.directory) / name for name, _ in clip.source.frames)
    for frames in physical.values():
        yield from frames


def _validate_destinations(paths, sequences, project=None):
    sources = set()
    source_inodes = set()
    for frame in _source_frames(sequences, project):
        sources.add(frame.resolve())
        try:
            stat = frame.stat()
        except FileNotFoundError:
            continue  # excluded/offline sources can be partially present
        source_inodes.add((stat.st_dev, stat.st_ino))
    for path in paths:
        target = path.resolve()
        stat = path.stat() if path.exists() else None
        if target in sources or (stat and (stat.st_dev, stat.st_ino) in source_inodes):
            raise ValueError(f"Output would overwrite a source frame: {path}")
        if path.exists() and not path.is_file():
            raise ValueError(f"Output is not a regular file: {path}")


@dataclass(frozen=True)
class _OpenSources:
    project: Project
    sequences: tuple[Sequence, ...]
    document: Path | None
    switching: bool


def protect_open_sources(runner, session, document, *, switching=False):
    """GTK publishes immutable references only. The delivery thread checks the files."""
    project, sequences = session.current, session.sequences
    previous = getattr(runner, '_open_sources', None)
    if (isinstance(previous, _OpenSources) and previous.project.clips is project.clips
            and previous.sequences is sequences and previous.document == document
            and previous.switching == switching):
        return
    runner._open_sources = _OpenSources(project, sequences, document, switching)


def _check_open_sources(runner, destination):
    """A queued movie can predate the project now open in this window."""
    snapshot = getattr(runner, '_open_sources', None)
    if isinstance(snapshot, _OpenSources):
        if snapshot.switching:
            raise ValueError("Wait for the open project to finish loading before replacing an output.")
        protect_project_files((destination,), snapshot.document)
        _validate_destinations((destination,), snapshot.sequences, snapshot.project)
    return snapshot


def _overwrite_command(command, overwrite):
    command = list(command)
    command[command.index("--overwrite") + 1] = "1" if overwrite else "0"
    return command


def _raw_requirements(project, clips, runner):
    from .metadata import inspect_file
    from .preview import output_size
    demands = {}
    for clip in clips:
        ref = SequenceRef.of(clip)
        settings = project.settings_for(ref)
        if settings.codec_id in RAW_BYTES:
            header = inspect_file(clip.frames[settings.trim_start], cancelled=runner._cancelled.is_set)
            size = output_size(settings, (header['width'], header['height']))
            frames = TimingMap(settings, clip.frame_count).output_frames
            demands[ref] = (uncompressed_demand(settings, *size, frames), frames)
    return demands


def _verify_movie(staged, project, clips, runner, full):
    """Derive the expected raster and timeline from the edit, independently of the encoded file."""
    from .metadata import inspect_file
    from .preview import output_size
    from .video_inspect import verify_video
    first = clips[0]
    settings = project.settings_for(SequenceRef.of(first))
    header = inspect_file(first.frames[settings.trim_start], cancelled=runner._cancelled.is_set)
    width, height = output_size(settings, (header['width'], header['height']))
    frames = sum(TimingMap(project.settings_for(SequenceRef.of(clip)), clip.frame_count).output_frames
                 for clip in clips)
    tags = {}
    if header.get('icc_profile') or header.get('color_space') == 'sRGB':
        matrix = 'gbr' if settings.codec_id in ('ffv1_mkv', 'ffvhuff_mkv', 'raw_rgb_mov') else 'bt709'
        if (matrix != 'gbr' and header.get('format') in ('JPEG', 'MPO') and not header.get('icc_profile')
                and settings.output_range == 'auto' and settings.output_colour != 'convert-bt709'):
            # EXIF sRGB declares primaries and transfer. An untouched JPEG can keep
            # its YCbCr matrix, while e.g. deflicker goes through RGB. Compare the
            # staged file to the exact matrix negotiated *before* encoding.
            reported = getattr(runner, 'output_color_space', None)
            if reported is not None:
                if reported not in ('bt470bg', 'bt709'):
                    raise ValueError(f'Unexpected colour matrix for an sRGB JPEG export: {reported}.')
                matrix = reported
        tags = dict(color_transfer='iec61966-2-1', color_primaries='bt709', color_space=matrix)
    if settings.output_colour != 'source':
        tags.update(color_transfer='bt709' if settings.output_colour.endswith('bt709') else 'iec61966-2-1',
                    color_primaries='bt709')
    if settings.output_range != 'auto':
        tags['color_range'] = 'tv' if settings.output_range == 'limited' else 'pc'
    return verify_video(staged, settings, width, height, frames, runner=runner, full=full,
                        expected_comment=delivery_comment(project, clips), expected_tags=tags)


def _delivery_inputs(review, runner, sources):
    yield from sources
    if review.project_path is not None:
        yield review.project_path
    current = getattr(runner, '_open_sources', None)
    if isinstance(current, _OpenSources):
        if current.switching:
            raise ValueError('Wait for the project to finish loading before temporary file cleanup.')
        if current.document is not None:
            yield Path(current.document)
        yield from _source_frames(current.sequences, current.project)


def _run_destination(review, index, runner, execute, *, validate_only=False, verify=None, recheck_sources=None,
                     cleanup_safe=None, validate_staged=None, sources=(), warnings=None):
    """Keep every output private until publication, even while a combined job runs its own preflight."""
    destination = review.directory / review.paths[index].name
    replace_existing = review.check(index)
    if replace_existing:
        _check_open_sources(runner, destination)
    if validate_only:
        code = execute(destination, replace_existing)
        if not code:
            review.check(index)
        return code
    with ExitStack() as stack:
        scratch = stack.enter_context(scratch_directory(review.directory, ".ptm-job-", cleanup_safe=cleanup_safe,
                                                        sources=_delivery_inputs(review, runner, sources)))
        staged = scratch / destination.name
        code = execute(staged, replace_existing)
        if code or runner._cancelled.is_set():
            return code or -15
        if verify:
            identity = _output_identity(staged)
            info = staged.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Verification requires a private regular output file.")
            verify(staged)
            if runner._cancelled.is_set():
                return -15
            if _output_identity(staged) != identity:
                raise ValueError("The staged movie changed during verification.")
        # Pin both paths to the verified directory for the final rename. The worker
        # has already exited, so no additional descriptors cross a process boundary.
        descriptor = os.open(review.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) != review.directory_id:
                raise ValueError(f"Destination changed after review. Review the export again: {destination}")
            review.check(index)
            if runner._cancelled.is_set():
                return -15
            checkpoint = _CHECKPOINT.get()
            if checkpoint is not None:
                if not verify and staged.is_file():
                    raise ValueError("Durable delivery requires verified output from the native renderer.")
                checkpoint.before_publish(staged, destination)
            # A source symlink can be redirected during a long decode or checkpoint
            # checksum without changing the reviewed target's inode or timestamps.
            if replace_existing and recheck_sources:
                recheck_sources(destination)
            if replace_existing:
                opened = _check_open_sources(runner, destination)
            if checkpoint is not None or replace_existing:
                review.check(index)
                if runner._cancelled.is_set():
                    return -15
                if verify and _output_identity(staged) != identity:
                    raise ValueError("The staged movie changed during the final delivery checkpoint.")
                if replace_existing and opened is not getattr(runner, '_open_sources', None):
                    raise ValueError("The open project sources changed during delivery. Review the replacement again.")
            if validate_staged:
                validate_staged(staged)
                if runner._cancelled.is_set():
                    return -15
            publish_file(Path(scratch.name) / staged.name, destination.name, overwrite=replace_existing,
                         directory_fd=descriptor)
            if checkpoint is not None:
                checkpoint.published(destination, descriptor)
        finally:
            os.close(descriptor)
        # Publication and its journal succeeded. A leftover scratch folder cannot undo that.
        try:
            stack.pop_all().close()
        except OSError:
            if warnings is None:
                raise
            if not warnings:
                warnings.append(" Temporary file cleanup failed. Check the output folder.")
        return 0


def _run_separate(runner, command, destination, total, overwrite, progress, log):
    if "--ptm-native=1" in command:
        command = _overwrite_command(command, overwrite)
        # A reviewed output is encoded into a private sibling directory. The native
        # worker's own temporary file must share its output's parent filesystem.
        temporary = command.index("--temporary") + 1
        command[command.index("--output") + 1] = str(destination)
        command[temporary] = str(destination.parent / Path(command[temporary]).parent.name / destination.name)
        with DECODE_LOCK:
            return runner.run(command, total, progress, log)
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
        publish_file(temporary, destination, overwrite=overwrite)
        return 0


def _export_lock_path() -> Path:
    # /run/user/UID/app/APP_ID is the same directory inside and outside the Flatpak sandbox,
    # so the GUI, a host CLI and an MCP server all contend for one lock.
    configured = os.environ.get("XDG_RUNTIME_DIR")
    runtime = Path(configured or f"/run/user/{os.getuid()}")
    if not configured and not runtime.exists():
        # A headless host without a login session still needs one lock for all adapters.
        from .versions import recovery_root
        return recovery_root().parent / "export.lock"
    return runtime / "app" / APP_ID / "export.lock"


@contextmanager
def _export_lock():
    """Yield True while this process holds the machine-wide export lock, False if another export does."""
    path = _export_lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        yield False
        return
    try:
        try:
            info = os.fstat(descriptor)
            valid = stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            if valid:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            valid = False
        yield valid
    finally:
        os.close(descriptor)


@freeze_runtime_preferences
def render_project(project, sequences, output_dir, runner, cache_root, *, validate_only=False, **options):
    """Only one export may run on this machine at a time; validation needs no lock."""
    if validate_only is not True:
        with _export_lock() as acquired:
            if not acquired:
                return RenderResult((), None, False, "Another export is running or the delivery lock is unavailable.",
                                    success=False)
            return _render_project(project, sequences, output_dir, runner, cache_root, validate_only=validate_only, **options)
    return _render_project(project, sequences, output_dir, runner, cache_root, validate_only=validate_only, **options)


def _render_project(project, sequences, output_dir, runner, cache_root, *, overwrite=False, status=None, log=None,
                    validate_only=False, name_template=None, review=None, full_verification=False):
    """Check or render one snapshot; validation never analyzes or publishes media."""
    completed = []
    warnings = []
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

    def verification(clips, index):
        def verify(staged):
            report("Verifying", index, len(outputs), staged.name)
            write_log(f"Verifying {staged.name} ({'full decode' if full_verification else 'sampled decode'})")
            _verify_movie(staged, project, clips, runner, full_verification)
        return verify

    def recheck_sources(destination):
        _validate_destinations((destination,), sequences, project)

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
        if type(full_verification) is not bool:
            raise ValueError("Full verification must be true or false.")
        if runner._cancelled.is_set():
            return result("Render cancelled.")
        if review is None:
            review = review_outputs(project, sequences, output_dir, name_template)
        else:
            if name_template is not None and name_template != review.template:
                raise ValueError("File name template changed after review. Review the export again.")
            if planned_outputs(project, sequences, output_dir, review.template) != review.paths:
                raise ValueError("Output paths changed after review. Review the export again.")
        outputs = review.paths
        selected = project.ordered_sequences(sequences)
        validate_project_sources(project, selected, check_files=True, cancelled=runner._cancelled.is_set)
        _validate_destinations(outputs, sequences, project)
        for index, current in enumerate(outputs):
            if review.check(index) and not overwrite:
                raise FileExistsError(f"Output already exists; explicitly allow overwrite: {current}")
        if validate_only and any(stabilize_active(project.settings_for(SequenceRef.of(seq))) for seq in selected):
            unchecked += ("Stabilize motion analysis and final fill",)
        current = outputs[0]
        directory = review.directory
        check_output_storage(directory)
        raw = _raw_requirements(project, selected, runner)
        check_uncompressed_space(directory, raw.values(), log)
        if review.directory_id is None:
            # The output folder may have been created by storage admission.
            review = replace(review, directory_id=_directory_id(directory))
        if project.combine_sequences:
            def combined(destination, replace_existing):
                return render_combined(project, selected, destination.parent, runner, cache_root, overwrite=replace_existing,
                    status=lambda phase, name, frame, total: report(phase, 1, 1, name, frame, total), log=log,
                    validate_only=validate_only, name_template=review.template,
                    check_destination=lambda: review.check(0))
            code = _run_destination(review, 0, runner, combined, validate_only=validate_only,
                                    verify=verification(selected, 1), recheck_sources=recheck_sources,
                                    sources=_source_frames(sequences, project), warnings=warnings)
            if code or (validate_only and runner._cancelled.is_set()):
                return result("Combined export checks failed; see the log." if validate_only else "Combined export failed; see the log.")
            if validate_only:
                return RenderResult(message="Native preflight passed.", planned=outputs, unchecked=unchecked)
            completed.append(current)
            report("Completed", 1, 1, current.name, 1, 1)
            write_log(f"Completed combined file: {current}")
        else:
            directory.mkdir(parents=True, exist_ok=True)
            jobs = []
            for index, (sequence, current) in enumerate(zip(selected, outputs), 1):
                if runner._cancelled.is_set():
                    return result("Render cancelled.")
                settings = project.settings_for(SequenceRef.of(sequence))
                validate_export_backend(settings)
                planning = analysis_free(settings)
                command = [] if settings.pan_zoom_enabled or settings.straighten_enabled or settings.transform_enabled or settings.warp_enabled or settings.lens_profile or (settings.lens_manual_enabled and settings.lens_manual_amount) else ffmpeg_command(sequence, directory, planning)[0]
                command = native_command(sequence, planning, current, command)
                native = "--ptm-native=1" in command
                comment = delivery_comment(project, [sequence])
                if native and comment:
                    command.extend(('--comment', comment))
                elif not native:
                    command[-1:-1] = ['-metadata', 'comment=' + comment]
                if validate_only and not native:
                    raise ValueError("Standalone validation requires the native renderer.")
                if settings.crop_enabled and not native:
                    raise ValueError("Cropped export requires the native renderer to validate source bounds.")
                if exposure_correcting(settings) and not native:
                    raise ValueError("Deflicker, Exposure ramp and Colour drift export require the native renderer")
                if not native:
                    if full_verification or review.check(index - 1):
                        raise ValueError("Verified replacements and full decoding require the native renderer. "
                                         "Choose a new file to use the unverified legacy exporter.")
                    unchecked = ("Video verification is unavailable with the legacy FFmpeg exporter.",)
                if native:
                    command = _overwrite_command(command, review.check(index - 1))
                    report("Checking", index, len(selected), current.name)
                    write_log(f"Checking {current.name}")
                    with DECODE_LOCK:
                        code = runner.run([*command, "--preflight", "1"], on_log=log)
                    if code or runner._cancelled.is_set():
                        return result(f"Export checks failed for {current.name}; see the log.")
                timing = TimingMap(settings, sequence.frame_count)
                total = trimmed_sequence(sequence, settings).frame_count if native else timing.output_frames
                jobs.append((sequence, command, current, total, comment))
            # A collision during preflight blocks the whole batch before the first publication.
            for index, current in enumerate(outputs):
                review.check(index)
            if validate_only:
                return RenderResult(message="Native preflight passed.", planned=outputs, unchecked=unchecked)
            for index, (sequence, command, current, total, comment) in enumerate(jobs, 1):
                if runner._cancelled.is_set():
                    return result("Render cancelled.")
                settings = project.settings_for(SequenceRef.of(sequence))
                check_output_storage(directory)
                if demand := raw.get(SequenceRef.of(sequence)):
                    check_uncompressed_space(directory, [demand])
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
                        if comment:
                            command.extend(('--comment', comment))
                    def separate(destination, replace_existing):
                        return _run_separate(runner, command, destination, total, replace_existing,
                            lambda frame, total: report("Rendering", index, len(jobs), current.name, frame, total), log)
                    verify = verification([sequence], index) if "--ptm-native=1" in command else None
                    code = _run_destination(review, index - 1, runner, separate, verify=verify,
                                            recheck_sources=recheck_sources, warnings=warnings,
                                            sources=_source_frames(sequences, project))
                finally:
                    exposure.close()
                    stabilize.close()
                if code:
                    return result(f"Render failed for {current.name}; see the log.")
                completed.append(current)
                report("Completed", index, len(jobs), current.name, total, total)
                write_log(f"Completed {index}/{len(jobs)}: {current}")
        message = "Legacy export finished without video verification." if unchecked else "Render queue finished."
        return RenderResult(tuple(completed), message=message + ''.join(warnings), planned=outputs, unchecked=unchecked)
    except Exception as error:
        return result(f"{'Validation' if validate_only else 'Render'} failed: {error}")
