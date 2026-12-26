"""Corrected photographs. One native graph per clip, one atomic publication per batch."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import csv
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import struct
import sys
import uuid
import zlib

from ._scratch import only_created_folders
from ._storage import _sync_directory, atomic_write_text, check_output_storage
from .animation import animation_rate, verify_animation
from .deflicker import ExposureSession, _signature
from .engine import RenderSettings, Sequence, TimingMap, trimmed_sequence
from .metadata import inspect_file
from .native import (ANIMATION_FORMATS, PHOTO_FORMATS, PHOTO_OUTPUTS, analysis_free, exposure_correcting,
                     native_command, stabilize_active, validate_export_backend)
from .playback import DECODE_LOCK
from .preferences import freeze_runtime_preferences
from .preview import output_size
from .project import SequenceRef
from .rendering import (OutputReview, RenderResult, _directory_id, _export_lock, _output_identity,
                        _run_destination, _source_frames, protect_project_files, validate_project_sources)
from .runner import FFmpegRunner
from .size_estimate import check_dpx_space, dpx_bytes
from .stabilize import StabilizeSession
from .temporal import active as temporal_active, active_repairs
from .transform import uniform


@dataclass(frozen=True)
class PhotoClip:
    id: str
    directory: str
    sequence: Sequence
    settings: RenderSettings
    retained: int
    ticks: int
    count: int

    def pattern(self, format):
        prefix = self.directory if format in ANIMATION_FORMATS else f'{self.directory}/frame-%08d'
        return prefix + PHOTO_OUTPUTS[format].extension

    def target(self, format):
        return self.pattern(format) if format in ANIMATION_FORMATS else self.directory

    def summary(self, format):
        return dict(clip_id=self.id, folder='.' if format in ANIMATION_FORMATS else self.directory,
                    pattern=self.pattern(format),
                    retained=self.retained, ticks=self.ticks, count=self.count)


@dataclass(frozen=True)
class PhotoReview:
    location: OutputReview
    mode: str
    clips: tuple[PhotoClip, ...]
    format: str = 'png'

    @property
    def paths(self):
        return self.location.paths

    @property
    def count(self):
        return sum(clip.count for clip in self.clips)

    @property
    def files(self):
        return len(self.clips) if self.format in ANIMATION_FORMATS else self.count

    def summary(self):
        """A portable plan with relative names only, suitable for an interchange manifest."""
        codec = PHOTO_OUTPUTS[self.format]
        return dict(mode=self.mode, format=self.format, pixel_format=codec.pix_fmt, label=codec.label,
                    count=self.count, files=self.files, clips=[clip.summary(self.format) for clip in self.clips])


def requires_ticks(settings):
    return ((settings.pan_zoom_enabled and settings.pan_zoom_start != settings.pan_zoom_end)
            or not uniform(settings) or temporal_active(settings))


def review_photo_output(project, sequences, destination, *, mode=None, format=None, project_path=None):
    """Use the selected output for omitted CLI, MCP and live GUI choices."""
    from .variants import active
    output = active(project)
    if format is None:
        format = output.format if output.kind == 'photos' else 'png'
    if mode is None:
        mode = output.mode if output.kind == 'photos' else 'ticks'
        if isinstance(format, str) and format in ANIMATION_FORMATS:
            mode = 'ticks'
    return review_photos(project, sequences, destination, mode=mode, format=format, project_path=project_path)


def review_photos(project, sequences, destination, *, mode='ticks', format='png', project_path=None):
    if not isinstance(format, str) or format not in PHOTO_OUTPUTS:
        raise ValueError('Choose a supported photo or animation format.')
    if mode not in ('ticks', 'retained'):
        raise ValueError('Photo mode must be ticks or retained.')
    if format in ANIMATION_FORMATS and mode != 'ticks':
        raise ValueError('Animation requires output ticks to preserve timing and holds.')
    if not str(destination).strip():
        raise ValueError('Choose a new folder for the corrected photos.')
    path = Path(destination).expanduser().absolute()
    protected = Path(project_path).expanduser().resolve() if project_path is not None else None
    protect_project_files((path,), protected)
    identity = _output_identity(path)
    if identity[1] is not None or path.name in ('', '.', '..'):
        raise ValueError('Choose a new folder. Corrected photos never replace or merge into an existing destination.')
    parent = path.parent.resolve()
    location = OutputReview('', (path,), (identity,), parent, _directory_id(parent), protected)
    selected = project.ordered_sequences(sequences)
    if not 1 <= len(selected) <= 10000:
        raise ValueError('Choose between 1 and 10,000 clips for photo export.')
    ids = {clip.reference: clip.id for clip in project.clips}
    overrides = project.override_maps()
    clips = []
    for index, sequence in enumerate(selected, 1):
        ref = SequenceRef.of(sequence)
        settings = project.settings_for(ref, overrides=overrides)
        timing = TimingMap(settings, sequence.frame_count)
        retained, ticks = timing.trimmed_count, timing.output_frames
        if format in ANIMATION_FORMATS:
            animation_rate(settings, format, ticks)
        if mode == 'retained':
            if requires_ticks(settings):
                raise ValueError('Animated framing, per-piece Transform, temporal effects and photo replacements '
                                 'require output ticks. Choose Output ticks to keep these edits.')
            settings = replace(settings, output_fps=settings.input_fps, rate='', timecode='', retime_enabled=False, retime_speed=1.,
                               retime_nodes=(), retime_preset='linear', hold_seconds=0.)
        count = retained if mode == 'retained' else ticks
        clips.append(PhotoClip(ids[ref], f'{index:04}', sequence, settings, retained, ticks, count))
    review = PhotoReview(location, mode, tuple(clips), format)
    if review.count > 10_000_000:
        raise ValueError('A photo batch supports at most ten million output images.')
    return review


def _cancelled(cancelled):
    if cancelled():
        raise ValueError('Photo export cancelled.')


def _stamp(info, directory=False):
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not valid:
        raise ValueError('A staged photo or folder changed during export.')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _record_photo(digest, path):
    """Keep the identity of every verified frame in constant space, in frame order."""
    digest.update(repr(_stamp(path.lstat())).encode('ascii'))


def _check_count(directory, expected, cancelled):
    with os.scandir(directory) as entries:
        for _ in entries:
            _cancelled(cancelled)
            expected -= 1
            if expected < 0:
                break
    if expected:
        raise ValueError('Numbered photo count differs from the reviewed plan.')


def _check_numbered(directory, format, count, expected, cancelled, *, other_files=0):
    """Recheck names and identities after callbacks without decoding or hashing the images again."""
    _stamp(directory.lstat(), directory=True)
    _check_count(directory, count + other_files, cancelled)
    digest = hashlib.sha256()
    extension = PHOTO_FORMATS[format].extension
    for number in range(1, count + 1):
        _cancelled(cancelled)
        _record_photo(digest, directory / f'frame-{number:08}{extension}')
    if digest.digest() != expected:
        raise ValueError('A verified numbered photo changed before publication.')


def _verify_png(path, size, cancelled):
    """Verify every chunk in bounded blocks. Never decompress a whole photo in Python."""
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not 58 <= info.st_size <= size[0] * size[1] * 8 + 1024**2):
            raise ValueError(f'Invalid numbered photo file: {path.name}')

        def read(n):
            data = stream.read(n)
            if len(data) != n:
                raise ValueError(f'Incomplete numbered photo: {path.name}')
            digest.update(data)
            return data

        if read(8) != b'\x89PNG\r\n\x1a\n':
            raise ValueError(f'Invalid PNG signature: {path.name}')
        tags = {}
        data_size = 0
        while True:
            _cancelled(cancelled)
            n, kind = struct.unpack('>I4s', read(8))
            crc = zlib.crc32(kind)
            if kind == b'IDAT' and 'IHDR' in tags:
                data_size += n
                while n:
                    _cancelled(cancelled)
                    block = read(min(n, 1024**2))
                    crc = zlib.crc32(block, crc)
                    n -= len(block)
            else:
                lengths = {b'IHDR': 13, b'sRGB': 1, b'cHRM': 32, b'gAMA': 4, b'cICP': 4,
                           b'pHYs': 9, b'IEND': 0}
                if (lengths.get(kind) != n or kind.decode('ascii') in tags or
                        (not tags and kind != b'IHDR') or (data_size and kind != b'IEND')):
                    raise ValueError(f'Unexpected PNG metadata or chunk order: {path.name}')
                payload = read(n)
                tags[kind.decode('ascii')] = payload
                crc = zlib.crc32(payload, crc)
            if crc != int.from_bytes(read(4), 'big'):
                raise ValueError(f'PNG checksum failed: {path.name}')
            if kind == b'IEND':
                break
        if not data_size or stream.read(1) or struct.unpack('>IIBBBBB', tags['IHDR']) != (*size, 16, 2, 0, 0, 0):
            raise ValueError(f'Expected a complete {size[0]} × {size[1]} RGB16 PNG: {path.name}')
    colour = dict(srgb='sRGB' in tags,
                  gamma=int.from_bytes(tags['gAMA'], 'big') / 100000 if 'gAMA' in tags else None)
    if 'cICP' in tags:
        colour['cicp'] = list(tags['cICP'])
    if 'cHRM' in tags:
        colour['chromaticities'] = [v / 100000 for v in struct.unpack('>8I', tags['cHRM'])]
    return colour, digest.hexdigest(), info.st_size


@contextmanager
def _journal(directory, format, size, count):
    """For non-PNG formats the native worker decodes each packet and records its digest."""
    if format == 'png':
        yield None, None
        return
    path = directory / '.ptm-verified'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Expected a private photo verification record.')
        line = stream.readline(192)
        parts = line.decode('ascii').split()
        if (len(parts) != 7 or parts[:3] != ['PTM1', str(size[0]), str(size[1])]
                or not line.endswith(b'\n') or info.st_size != len(line) + count * 32):
            raise ValueError('The verified photo dimensions or frame count differ from the plan.')
        colour = dict(zip(('primaries', 'transfer', 'matrix', 'range'), parts[3:]))
        if format == 'exr' and (colour['primaries'] != 'bt709' or colour['transfer'] != 'linear'):
            raise ValueError('OpenEXR requires linear samples with BT.709 primaries.')
        yield stream, colour
        if stream.read(1) or not os.path.samestat(info, path.lstat()):
            raise ValueError('The verification record changed while reading.')
    path.unlink()
    _sync_directory(directory)


def _verify_digest(path, size, journal, cancelled):
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or not 1 <= info.st_size <= size[0] * size[1] * 16 + 1024**2):
            raise ValueError(f'Invalid numbered photo file: {path.name}')
        while chunk := stream.read(1024**2):
            _cancelled(cancelled)
            digest.update(chunk)
        if digest.digest() != journal.read(32) or not os.path.samestat(info, path.lstat()):
            raise ValueError(f'Numbered photo differs from the verified packet: {path.name}')
    return digest.hexdigest(), info.st_size


class _PhotoStage:
    """Track only the private batch folder, one record per clip and the two sidecars."""
    def __init__(self, review, cancelled):
        self.review = review
        self.cancelled = cancelled
        self.folder = None
        self.folders = {}
        self.files = set()
        self.targets = {}
        self.numbered = {}

    def create(self, folder):
        self.folder = folder
        self.folders[folder.parent] = _stamp(folder.parent.lstat(), directory=True)[:2]
        folder.mkdir(mode=0o700)
        self.folders[folder] = _stamp(folder.lstat(), directory=True)[:2]

    def check_root(self):
        for path in (self.folder.parent, self.folder):
            if _stamp(path.lstat(), directory=True)[:2] != self.folders[path]:
                raise ValueError('The staged photo folder changed during export.')

    def observe(self, target, *, published=True):
        """The native worker atomically exposes each clip before its final progress callback."""
        self.check_root()
        directory = self.review.format not in ANIMATION_FORMATS
        stamp = _stamp(target.lstat(), directory)
        if self.targets.setdefault(target, stamp) != stamp:
            raise ValueError('A staged photo sequence changed during export.')
        # A conflicting folder can also appear while the worker is still running.
        # Only a successful no-replace publication proves that we own it.
        if published:
            if directory:
                self.folders[target] = stamp[:2]
            else:
                self.files.add(stamp[:2])

    def verified(self, directory, digest):
        # Removing the private verification journal changes the directory timestamps.
        stamp = _stamp(directory.lstat(), directory=True)
        if stamp[:2] != self.folders[directory]:
            raise ValueError('The staged photo sequence changed during verification.')
        self.targets[directory] = stamp
        self.numbered[directory] = digest.digest()

    def unchanged(self, *, cleanup=False):
        self.check_root()
        for path, stamp in self.targets.items():
            if not cleanup:
                _cancelled(self.cancelled)
            if _stamp(path.lstat(), path in self.folders) != stamp:
                raise ValueError('A verified photo or folder changed before publication.')

    def validate(self, folder):
        self.unchanged()
        _check_count(folder, len(self.review.clips) + 2, self.cancelled)
        for clip in self.review.clips:
            _cancelled(self.cancelled)
            if self.review.format not in ANIMATION_FORMATS:
                directory = folder / clip.directory
                _check_numbered(directory, self.review.format, clip.count, self.numbered[directory], self.cancelled)
        self.unchanged()

    def cleanup_safe(self, descriptor):
        if not only_created_folders(descriptor, set(self.folders.values())):
            return False
        # A regular file moved into an otherwise owned folder must also survive later sweeps.
        if self.folder in self.folders and os.path.lexists(self.folder):
            try:
                self.unchanged(cleanup=True)
                # Another file may have claimed a future sidecar or animation name first.
                with os.scandir(self.folder) as entries:
                    for entry in entries:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) not in self.files:
                            return False
            except (OSError, ValueError):
                return False
        return True


def _verify_bundle(folder, review, sizes, cancelled, report, stage):
    manifest = review.summary()
    animated = review.format in ANIMATION_FORMATS
    manifest.update(version=1, frame_map='frames.csv', first_number=1, source_index_base=0)
    stage.unchanged()
    with (folder / 'frames.csv').open('x', encoding='utf-8', newline='') as stream:
        stage.files.add(_stamp(os.fstat(stream.fileno()))[:2])
        stage.targets[folder] = _stamp(folder.lstat(), directory=True)
        rows = csv.writer(stream)
        rows.writerow(('path', 'clip_id', 'source_index', 'frame', 'delay_seconds') if animated else
                      ('path', 'clip_id', 'source_index', 'bytes', 'sha256'))
        for index, (clip, record, size) in enumerate(zip(review.clips, manifest['clips'], sizes), 1):
            stage.observe(folder / clip.target(review.format))
            record.update(width=size[0], height=size[1], output_fps=clip.settings.output_fps)
            if clip.settings.rate:
                record['rate'] = clip.settings.rate
            if clip.settings.timecode:
                record['timecode'] = clip.settings.timecode
            timing = TimingMap(clip.settings, clip.sequence.frame_count)
            if temporal_active(clip.settings):
                record['temporal_effects'] = [
                    dict(effect=effect, window=window, strength=strength)
                    for effect, window, strength in clip.settings.temporal_effects if strength > 0]
                record['photo_replacements'] = [
                    dict(source_index=target, method=method, inputs=sorted({left, right}))
                    for target, method, left, right in active_repairs(timing)]
            if animated:
                path = folder / clip.target(review.format)
                def on_tick(number, delay):
                    rows.writerow((path.name, clip.id, timing.source_index(number - 1), number, str(delay)))
                    report('Verifying', index, clip, number, clip.count)
                record.update(verify_animation(path, review.format, size, clip, cancelled, on_tick))
                continue
            directory = folder / clip.directory
            _check_count(directory, clip.count + (review.format != 'png'), cancelled)
            extension = PHOTO_FORMATS[review.format].extension
            digest = hashlib.sha256()
            with _journal(directory, review.format, size, clip.count) as (journal, colour):
                for tick in range(clip.count):
                    name = f'frame-{tick + 1:08}{extension}'
                    _record_photo(digest, directory / name)
                    if journal is None:
                        colour, checksum, length = _verify_png(directory / name, size, cancelled)
                    else:
                        checksum, length = _verify_digest(directory / name, size, journal, cancelled)
                    if record.setdefault('colour', colour) != colour:
                        raise ValueError('Photo colour declarations changed within a sequence.')
                    rows.writerow((f'{clip.directory}/{name}', clip.id, timing.source_index(tick), length, checksum))
                    report('Verifying', index, clip, tick + 1, clip.count)
                stage.observe(directory)
            stage.verified(directory, digest)
        stream.flush()
        os.fsync(stream.fileno())
        stage.targets[folder / 'frames.csv'] = _stamp(os.fstat(stream.fileno()))
    stage.unchanged()
    # Creating the manifest legitimately changes the batch directory, even on a failed write.
    del stage.targets[folder]
    atomic_write_text(folder / 'manifest.json', json.dumps(manifest, indent=2, allow_nan=False) + '\n', overwrite=False)
    manifest_path = folder / 'manifest.json'
    stage.targets[manifest_path] = _stamp(manifest_path.lstat())
    stage.files.add(stage.targets[manifest_path][:2])
    stage.targets[folder] = _stamp(folder.lstat(), directory=True)


def _render_clip(clip, folder, runner, cache, report, log, format, stage):
    settings, sequence = clip.settings, clip.sequence
    exposure, motion = ExposureSession(), StabilizeSession()
    try:
        progress = lambda frame, total: report('Analyzing', frame, total)
        if stabilize_active(settings):
            motion.prepare(sequence, settings, cache, runner, progress)
            motion.verify(runner)
        if exposure_correcting(settings):
            exposure.prepare(sequence, settings, cache, runner, progress)
            exposure.verify(runner)
        target = folder / clip.target(format)
        command = native_command(sequence, settings, target, [], photo_format=format,
                                 exposure=exposure, stabilize=motion)
        count = trimmed_sequence(sequence, settings).frame_count
        report('Rendering', 0, count)
        stage.check_root()
        if os.path.lexists(target):
            raise ValueError('A photo sequence appeared before rendering.')

        def callback(function, *args):
            if os.path.lexists(target):
                stage.observe(target, published=False)
            function(*args)

        with DECODE_LOCK:
            if runner.run(command, count, lambda frame, total: callback(report, 'Rendering', frame, total),
                          (lambda message: callback(log, message)) if log else None):
                raise ValueError(f'Could not render photo sequence {clip.directory}. Check the worker log.')
        stage.observe(target)
        _cancelled(runner._cancelled.is_set)
    finally:
        exposure.close()
        motion.close()


@freeze_runtime_preferences
def render_photos(project, sequences, destination, runner, cache_root, *, review=None, mode='ticks', format='png',
                  project_path=None, validate_only=False, status=None, log=None):
    """Reject changed reviews and mixed results. A directory is published only on complete success."""
    paths = ()
    cancelled = runner._cancelled.is_set
    try:
        if type(validate_only) is not bool:
            raise ValueError('Validation mode must be true or false.')
        _cancelled(cancelled)
        if review is not None and project_path is None:
            project_path = review.location.project_path
        current = review_photos(project, sequences, destination, mode=mode, format=format, project_path=project_path)
        if review is not None and current != review:
            raise ValueError('Photo destination or settings changed. Review the export again.')
        review, paths = current, current.paths
        location = review.location
        if Path(cache_root).expanduser().resolve().is_relative_to(paths[0].resolve()):
            raise ValueError('Keep the analysis cache outside the new photo folder.')
        selected = tuple(clip.sequence for clip in review.clips)
        validate_project_sources(project, selected, check_files=True, cancelled=cancelled)
        sizes, signatures = [], []
        stage = _PhotoStage(review, cancelled)

        def report(phase, index, clip, frame=0, total=None):
            if status:
                status(phase, index, len(review.clips), clip.directory, frame, total)
                if not validate_only:
                    if phase == 'Verifying':
                        stage.observe(stage.folder / clip.target(format))
                    else:
                        stage.check_root()
            # The runner handles cancellation on its own progress callback. Let it return
            # the publication result before deciding whether the new clip is ours to remove.
            if phase != 'Rendering' or not frame:
                _cancelled(cancelled)

        def execute(folder, overwrite):
            if overwrite:
                raise ValueError('Photo export requires a new folder.')
            if not validate_only:
                stage.create(folder)
            for index, clip in enumerate(review.clips, 1):
                report('Checking', index, clip)
                location.check(0)
                validate_export_backend(clip.settings)
                source = trimmed_sequence(clip.sequence, clip.settings)
                signatures.append(_signature(source, cancelled))
                header = inspect_file(source.frames[0], cancelled=cancelled)
                sizes.append(output_size(clip.settings, (header['width'], header['height'])))
                target = folder if validate_only else folder / clip.target(format)
                if validate_only and format in ANIMATION_FORMATS:
                    target = folder.parent / f'.ptm-check-{uuid.uuid4().hex}{PHOTO_OUTPUTS[format].extension}'
                command = native_command(clip.sequence, analysis_free(clip.settings), target, [], photo_format=format)
                with DECODE_LOCK:
                    if runner.run([*command, '--preflight', '1'], on_log=log):
                        raise ValueError(f'{format.upper()} encoder checks failed for sequence {clip.directory}. Check the worker log.')
            if format == 'dpx':
                total = sum(dpx_bytes(*size, clip.count) for size, clip in zip(sizes, review.clips))
                check_dpx_space(location.directory, total, review.count, log)
            if not validate_only:
                for index, clip in enumerate(review.clips, 1):
                    _cancelled(cancelled)
                    location.check(0)
                    check_output_storage(location.directory)
                    progress = lambda phase, frame, total: report(phase, index, clip, frame, total)
                    _render_clip(clip, folder, runner, cache_root, progress, log, format, stage)
                _verify_bundle(folder, review, sizes, cancelled, report, stage)
            for clip, before in zip(review.clips, signatures):
                if _signature(trimmed_sequence(clip.sequence, clip.settings), cancelled) != before:
                    raise ValueError('Source photos changed during export. Review them before trying again.')
            protect_project_files(paths, project_path)
            _cancelled(cancelled)
            return 0

        with (nullcontext(True) if validate_only else _export_lock()) as acquired:
            if not acquired:
                raise ValueError('Another export is running or the delivery lock is unavailable.')
            check_output_storage(location.directory)
            if location.directory_id is None:
                location = replace(location, directory_id=_directory_id(location.directory))
            warnings = []
            code = _run_destination(location, 0, runner, execute, validate_only=validate_only,
                                    validate_staged=stage.validate, cleanup_safe=stage.cleanup_safe,
                                    sources=_source_frames(sequences, project), warnings=warnings)
            if code:
                raise ValueError('Photo export did not finish.')
        noun = 'file' if review.files == 1 else 'files'
        label = f'{review.files:,} {noun} · {PHOTO_OUTPUTS[format].label}'
        if validate_only:
            return RenderResult(planned=paths, message=f'Checked {label}.',
                                unchecked=('Full-source decoding and analyses', 'Final compressed size and future free space'))
        try:
            _sync_directory(location.directory)
        except OSError:
            warnings.append(' Folder sync failed and crash durability is unconfirmed.')
        return RenderResult(paths, planned=paths, message=f'Exported {label}.' + ''.join(warnings))
    except Exception as error:
        return RenderResult(failed=paths[0] if paths else None, planned=paths, success=False, cancelled=cancelled(),
                            message='Photo export cancelled.' if cancelled() else f'Photo export failed: {error}')


def add_arguments(commands):
    command = commands.add_parser('export-photos', help='Export corrected photographs or animations into a new folder.')
    command.add_argument('path', type=Path, help='Project file (.tlmaker).')
    command.add_argument('--output', type=Path, required=True, help='New folder. Never merges or overwrites.')
    command.add_argument('--format', choices=tuple(PHOTO_OUTPUTS),
                         help='Active photo format or RGB16 PNG for a video output. Animations loop. GIF up to 50 fps.')
    command.add_argument('--mode', choices=('ticks', 'retained'),
                         help='Active photo mode or ticks for video and animations. Retained writes each kept photo once.')
    command.add_argument('--validate-only', action='store_true', help='Check settings and show both counts without exporting.')
    command.add_argument('--cache-dir', type=Path, help='Analysis scratch folder.')
    command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)


def dispatch(args, session, path, emit):
    review = review_photo_output(session.current, session.sequences, args.output, mode=args.mode,
                                 format=args.format, project_path=path)
    cache = args.cache_dir or Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'timelapse-maker' / 'export-analysis'
    runner = FFmpegRunner()
    previous = signal.signal(signal.SIGINT, lambda *_: runner.cancel())
    try:
        result = render_photos(session.current, session.sequences, args.output, runner, cache.expanduser().resolve(),
                               review=review, mode=review.mode, format=review.format, project_path=path, validate_only=args.validate_only,
                               log=lambda message: print(message, file=sys.stderr))
    finally:
        signal.signal(signal.SIGINT, previous)
    emit(dict(success=result.success, completed=list(map(str, result.completed)), planned=list(map(str, result.planned)),
              failed=str(result.failed) if result.failed else None, cancelled=result.cancelled, message=result.message,
              unchecked=result.unchecked, photos=review.summary()), args.json, validation=args.validate_only)
    if args.validate_only and not args.json:
        for clip in review.clips:
            files = 1 if review.format in ANIMATION_FORMATS else clip.count
            noun = 'file' if files == 1 else 'files'
            print(f'{clip.pattern(review.format)} · {clip.retained:,} retained photos · '
                  f'{clip.ticks:,} output ticks · {files:,} {review.format.upper()} {noun}')
    return 130 if result.cancelled else (0 if result.success else 1)
