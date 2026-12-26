"""Reviewed delivery snapshots and a crash-recoverable, one-worker queue.

The mutable index contains lightweight job state. Source manifests and output approvals
live in separate checksummed snapshots. A publication intent is durable before rename.
"""
from __future__ import annotations

from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import threading
import time
from uuid import UUID, uuid4

from ._storage import OUTPUT_RESERVE_BYTES, PublishedFileError, atomic_write_bytes, check_output_storage
from .cache_storage import check_output_folder
from .engine import CODECS, Sequence, TimingMap
from .metadata import inspect_file
from .native import ANIMATION_FORMATS, PHOTO_OUTPUTS
from .photo_export import render_photos, review_photos
from .preferences import runtime_values, use_runtime_preferences
from .preview import output_size
from .project import PROJECT_VERSION, SequenceRef, project_from_payload, project_payload
from .relink import _check, _stamp, capture_sources, recorded_source_matches
from .rendering import (_directory_id, _output_identity, _validate_destinations, publication_checkpoint,
                        protect_project_files, render_project, review_outputs)
from .variants import active, select
from .versions import recovery_root


QUEUE_VERSION = 1
MAX_JOBS = 100
MAX_HISTORY = 40
MAX_INDEX = 16 * 1024**2
MAX_RECORD = 32 * 1024**2
MAX_STORAGE = 512 * 1024**2
RUNNING = {'checking', 'rendering', 'verifying'}
RETRY = {'paused', 'failed', 'cancelled', 'interrupted'}
STATES = RUNNING | RETRY | {'queued', 'completed'}
_PREFERENCES = ('resource-profile', 'worker-threads', 'worker-memory-mib', 'worker-vram-mib', 'worker-priority',
                'processing-backend', 'render-on-battery', 'export-name-template')
_MARKER = b'Timelapse Maker delivery queue 1\n'


def _encode(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _check_file(path, maximum):
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError('Unexpected delivery queue storage. No files were replaced.')
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError('Delivery queue storage exceeded its limit.')
    return data


def _check_paths(paths, existing=()):
    """Catch aliases, names differing only in case and folder/file nesting across jobs."""
    targets, inodes = set(), set()
    for path in (*existing, *paths):
        target = Path(path)
        key = str(target.resolve()).casefold()
        identity = _directory_id(target)
        if key in targets or identity and identity in inodes:
            raise ValueError(f'Two deliveries would write the same output. Choose a different name or folder. {path}')
        targets.add(key)
        if identity:
            inodes.add(identity)
    if any(str(folder) in targets for key in targets for folder in Path(key).parents):
        raise ValueError('A queued destination cannot be inside another queued output.')


def _paths(data):
    return [entry['path'] for entry in data['outputs']]


def _outputs(location):
    return [dict(path=str(path), resolved=str(target), identity=list(identity) if identity else None)
            for path, (target, identity) in zip(location.paths, location.identities)]


def _signature(clips, cancelled, scope, *, samples=False):
    signatures = {}
    for clip in clips:
        _check(cancelled)
        digest = hashlib.sha256()
        if not clip.source:
            raise ValueError('Locate and verify each selected photo sequence before queueing.')
        if samples and not recorded_source_matches(clip, cancelled, scope.read if scope else None):
            raise ValueError('Source photos do not match the saved sequence. Review and locate the originals first.')
        for name, size in clip.source.frames:
            _check(cancelled)
            path = Path(clip.reference.directory) / name
            stamp = _stamp(path, scope.read if scope else None)
            if stamp[2] != size:
                raise ValueError('A source photo changed size. Review this clip before delivery.')
            digest.update(_encode((str(path.resolve()), stamp)))
        signatures[clip.id] = digest.hexdigest()
    return signatures


def _selected_originals(project):
    selected = {ref.source_ref for ref in project.selected_sequences}
    return {clip.reference: clip for clip in project.clips if clip.reference in selected}


def _catalog(project, identifiers):
    """Use exactly the reviewed catalog, including excluded clips that disambiguate output names."""
    clips = {clip.id: clip for clip in project.clips}
    if not isinstance(identifiers, list) or not 1 <= len(identifiers) <= 10000 or len(set(identifiers)) != len(identifiers):
        raise ValueError('The delivery catalog is invalid.')
    frames, sequences = {}, []
    for identifier in identifiers:
        clip = clips.get(identifier)
        if clip is None or not clip.source:
            raise ValueError('The delivery catalog is missing a source identity.')
        ref = clip.reference
        folder = Path(ref.directory)
        if not folder.is_absolute():
            raise ValueError('Queued source paths must be absolute.')
        if ref.source_ref not in frames:
            frames[ref.source_ref] = tuple(folder / name for name, _ in clip.source.frames)
        sequences.append(Sequence(folder, ref.prefix, ref.suffix, ref.first_number, ref.digits,
                                  frames[ref.source_ref], instance_id=ref.instance_id))
    return tuple(sequences)


def _timing(project, sequences, retained):
    result = []
    ids = {clip.reference: clip.id for clip in project.clips}
    for sequence in project.ordered_sequences(sequences):
        ref = SequenceRef.of(sequence)
        timing = TimingMap(project.settings_for(ref), sequence.frame_count)
        result.append(dict(clip_id=ids[ref], pieces=[list(piece) for piece in timing.pieces],
                           frames=timing.trimmed_count if retained else timing.output_frames,
                           moving=timing.moving_frames, holds=timing.hold_frames))
    return result


def _canvases(project, sequences, cancelled, scope, headers):
    """Use the same In point as the renderer. Delivery still validates the entire sequence."""
    sizes, unknown = {}, 0
    for sequence in project.ordered_sequences(sequences):
        _check(cancelled)
        settings = project.settings_for(SequenceRef.of(sequence))
        path = sequence.frames[settings.trim_start]
        if path not in headers:
            try:
                header = inspect_file(path, cancelled=cancelled, check_path=scope.read if scope else None)
            except ValueError:
                # The bounded metadata reader supports fewer inputs than the renderer.
                headers[path] = None
            else:
                headers[path] = (header['width'], header['height'])
        if headers[path] is None:
            unknown += 1
        else:
            sizes[output_size(settings, headers[path])] = None
    return dict(sizes=list(sizes)[:3], size_count=len(sizes), unknown_sizes=unknown)


def _profile(data):
    settings, variant, timing = data['project']['settings'], data['variant'], data['timing']
    video = variant['kind'] == 'video'
    animation = not video and variant['format'] in ANIMATION_FORMATS
    retained = not video and variant['mode'] == 'retained'
    codec = CODECS[settings['codec_id']] if video else PHOTO_OUTPUTS[variant['format']]
    frames = sum(item['frames'] for item in timing)
    if video:
        verification = 'full' if data['full_verification'] else 'representative'
    else:
        verification = 'timing-and-checksums' if animation else 'checksums'
    advice = []
    if video and codec.id.startswith(('h264', 'h265', 'av1')):
        advice.append('Check decoder support for Resolve on Linux. ProRes and DNxHR are editing alternatives.')
    if retained:
        advice.append('One image per retained photo. Playback speed and holds do not apply.')
    elif animation and codec.id != 'apng':
        advice.append('Frame delays round to the nearest supported tick while preserving cumulative timing.')
    if data['canvas']['unknown_sizes']:
        advice.append('Some dimensions are unavailable from headers. Delivery will check them before publication.')
    if video and data['project']['combine_sequences'] and data['canvas']['size_count'] > 1:
        advice.append('Combined clips have different dimensions. Choose a shared canvas before delivery.')
    return dict(codec=codec.id, label=codec.label, pixel_format=codec.pix_fmt, scale=settings['scale'],
                mode='video' if video else variant['mode'], animation=animation, verification=verification,
                rate=None if retained else settings.get('rate') or settings['output_fps'],
                duration_seconds=None if retained else frames / settings['output_fps'],
                hold_frames=0 if retained else sum(item['holds'] for item in timing),
                files=len(data['outputs']) if video else len(timing) if animation else frames,
                clips=len(timing), advice=advice, **data['canvas'])


def profile_text(settings):
    """Compact shared description for terminal reviews and the desktop queue."""
    if 'mode' not in settings:  # Existing v1 records did not distinguish retained photos from output ticks.
        return settings['codec']
    sizes = [f'{width} × {height}' for width, height in settings['sizes']]
    if len(sizes) < settings['size_count']:
        sizes.append(f"+{settings['size_count'] - len(sizes)}")
    if settings['unknown_sizes']:
        sizes.append('size pending')
    if settings['mode'] == 'retained':
        timing = 'retained photos'
    else:
        rate = settings['rate']
        label = rate if isinstance(rate, str) else f'{rate:g}'
        timing = f"{label} fps · {settings['duration_seconds']:.2f} s"
        if settings['hold_frames']:
            timing += f" · {settings['hold_frames']:,} hold frames"
    return f"{settings['label']} · {', '.join(sizes)} · {timing}"


def verification_text(settings):
    if 'mode' not in settings:
        return ''
    return {'checksums': 'Check every image and checksum', 'timing-and-checksums': 'Check every delay and checksum',
            'full': 'Decode every frame', 'representative': 'Decode representative frames'}[settings['verification']]


def _folder_record(folder):
    parent = folder
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise PermissionError(f'The output folder is unavailable or not writable. {folder}')
    if shutil.disk_usage(parent).free < OUTPUT_RESERVE_BYTES:
        raise ValueError('Delivery requires at least 5 GiB free before processing.')
    return {'path': str(parent.resolve()), 'identity': list(_directory_id(parent))}


def _check_folder(anchor):
    path = Path(anchor['path'])
    if path.resolve() != path or _directory_id(path) != tuple(anchor['identity']):
        raise ValueError('The output volume or folder changed. Reconnect it or queue a new destination.')


def _review(project, sequences, variant, destination, template, path):
    if variant['kind'] == 'photos':
        reviewed = review_photos(project, sequences, destination, mode=variant['mode'],
                                 format=variant['format'], project_path=path)
        return reviewed, reviewed.location
    location = review_outputs(project, sequences, destination, template, project_path=path)
    return location, location


def _scope_paths(scope, project, sequences, document, outputs):
    if not scope:
        return
    scope.project(project)
    scope.sequences(sequences)
    if document:
        scope.read(document)
    for path in outputs:
        scope.write(path)
        scope.write(Path(path).parent)


def _freeze(project, sequences, document, revision, full, scope, cancelled, *, template=None, variant=None,
            linked_master=None, headers=None):
    if not project.output_folder:
        raise ValueError('Choose an output folder for each delivery before adding it to the queue.')
    if type(full) is not bool or type(revision) is not int or revision < 0:
        raise ValueError('Choose a valid project revision and verification setting.')
    destination = Path(project.output_folder).expanduser().absolute()
    if destination.resolve() != destination or destination.is_symlink():
        raise ValueError('Choose an output location without symbolic links or parent references.')
    document = Path(document).resolve() if document else None
    _scope_paths(scope, project, sequences, document, ())
    if scope:
        scope.write(destination)
    if variant is None:
        output = active(project)
        variant = {key: getattr(output, key) for key in ('id', 'name', 'parent', 'mode', 'format', 'kind')}
    frozen = replace(project, variants=(), active_variant='master', output_folder=str(destination))
    frozen = capture_sources(frozen, sequences, cancelled, scope.read if scope else None)
    ids = {clip.reference: clip.id for clip in frozen.clips}
    catalog = [ids[SequenceRef.of(item)] for item in sequences]
    sequences = _catalog(frozen, catalog)
    signature = _signature(_selected_originals(frozen).values(), cancelled, scope, samples=True)
    timing = _timing(frozen, sequences, variant['kind'] == 'photos' and variant['mode'] == 'retained')
    _, location = _review(frozen, sequences, variant, destination, template, document)
    canvas = _canvases(frozen, sequences, cancelled, scope, headers if headers is not None else {})
    _scope_paths(scope, frozen, sequences, document, location.paths)
    _validate_destinations(location.paths, sequences, frozen)
    if any(path.is_symlink() for path in location.paths):
        raise ValueError('Queued outputs cannot replace symbolic links.')
    values = runtime_values()
    preferences = {key: values[key] for key in _PREFERENCES}
    body = dict(version=QUEUE_VERSION, schema=PROJECT_VERSION, project=project_payload(frozen),
                document=str(document) if document else None, revision=revision, variant=variant,
                catalog=catalog, source_signature=signature, timing=timing, canvas=canvas, preferences=preferences,
                full_verification=full and variant['kind'] == 'video', outputs=_outputs(location), template=location.template,
                folder=_folder_record(location.directory))
    if linked_master:
        body['linked_master'] = linked_master
    data = _encode(body)
    if len(data) > MAX_RECORD:
        raise ValueError('This delivery snapshot exceeds 32 MiB. Queue a smaller project.')
    return data


@dataclass(frozen=True)
class QueueBatch:
    snapshots: tuple[bytes, ...]

    @property
    def token(self):
        return _digest(_encode([_digest(item) for item in self.snapshots]))

    def with_verification(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('Choose a verification mode for these movies.')
        snapshots = []
        for raw in self.snapshots:
            data = json.loads(raw)
            if data['variant']['kind'] == 'video' and enabled != data['full_verification']:
                data['full_verification'] = enabled
                raw = _encode(data)
            snapshots.append(raw)
        return QueueBatch(tuple(snapshots))

    def summary(self):
        jobs = []
        for raw in self.snapshots:
            data = json.loads(raw)
            jobs.append(dict(variant=data['variant'], document=data['document'], revision=data['revision'],
                             frames=sum(item['frames'] for item in data['timing']), paths=_paths(data), settings=_profile(data),
                             existing=[row['path'] for row in data['outputs'] if row['identity'] is not None],
                             full_verification=data['full_verification']))
        return dict(token=self.token, jobs=jobs)


def _new_row(data, raw, identifier, dependencies):
    output = data['variant']
    return dict(id=identifier, name=output['name'], kind=output['kind'], variant_id=output['id'],
                document=data['document'], project_revision=data['revision'], created_ns=time.time_ns(),
                state='queued', request='', message='Waiting for delivery.', paths=_paths(data),
                overwrite=[entry['path'] for entry in data['outputs'] if entry['identity'] is not None],
                settings=_profile(data),
                frames=sum(item['frames'] for item in data['timing']), seconds=0., fps=0.,
                dependencies=dependencies, completed=[], pending=None, directory_id=None,
                digest=_digest(raw), bytes=len(raw))


def _trim_history(index, *, preserve=None, incoming=()):
    """Keep immutable outputs and all resumable intents. Forget old job records only."""
    jobs = index['jobs']
    history = sorted((row for row in jobs if row['state'] in {'completed', 'cancelled'}
                      and row['pending'] is None), key=lambda row: row['created_ns'])
    usage = sum(row['bytes'] for row in (*jobs, *incoming))
    discarded = []
    while (len(history) > MAX_HISTORY or len(jobs) + len(incoming) > MAX_JOBS or usage > MAX_STORAGE):
        parents = {key for row in (*jobs, *incoming) for key in row['dependencies']}
        victim = next((row for row in history if row['id'] != preserve and row['id'] not in parents), None)
        if victim is None:
            break
        history.remove(victim)
        jobs.remove(victim)
        usage -= victim['bytes']
        discarded.append(victim)
    return discarded


class QueueStore:
    """Atomic index transactions and immutable jobs shared by desktop, CLI and automation."""
    def __init__(self, root=None, *, scope=None):
        self.scope = scope
        self.root = Path(root).expanduser().absolute() if root is not None else recovery_root().parent / 'delivery-queue'
        if scope:
            scope.write(self.root)
        if self.root.resolve() != self.root:
            raise ValueError('Choose a dedicated queue folder without symbolic links.')
        check_output_folder(self.root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.index = self.root / 'queue.json'
        self._folder = _directory_id(self.root)
        with self._lock():
            marker = self.root / '.owner'
            if not os.path.lexists(marker):
                if any(self.root.iterdir()):
                    raise ValueError('Select a new or empty delivery queue folder.')
                atomic_write_bytes(marker, _MARKER, overwrite=False)
            if _check_file(marker, len(_MARKER)) != _MARKER:
                raise ValueError('The queue folder belongs to a different application or version.')

    @contextmanager
    def _lock(self):
        if self.scope:
            self.scope.write(self.root)
        descriptor = os.open(self.root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            info = os.fstat(descriptor)
            if (info.st_dev, info.st_ino) != self._folder or _directory_id(self.root) != self._folder:
                raise ValueError('Delivery queue folder changed. Reopen the queue.')
            yield
        finally:
            os.close(descriptor)

    @contextmanager
    def _worker(self, *, index_locked=False):
        with nullcontext() if index_locked else self._lock():
            path = self.root / '.worker'
            if self.scope:
                self.scope.write(path)
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError('Invalid queue worker lock.')
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
        finally:
            os.close(descriptor)

    def _read(self):
        if not os.path.lexists(self.index):
            return {'version': QUEUE_VERSION, 'revision': 0, 'jobs': []}
        try:
            data = json.loads(_check_file(self.index, MAX_INDEX))
            if (not isinstance(data, dict) or data.pop('checksum', None) != _digest(_encode(data))
                    or data['version'] != QUEUE_VERSION or type(data['revision']) is not int
                    or not isinstance(data['jobs'], list) or len(data['jobs']) > MAX_JOBS):
                raise ValueError
            ids = set()
            for row in data['jobs']:
                if (str(UUID(row['id'])) != row['id'] or row['id'] in ids or row['state'] not in STATES
                        or not isinstance(row['paths'], list) or not row['paths']
                        or any(not isinstance(path, str) or not Path(path).is_absolute() for path in row['paths'])
                        or row['request'] not in ('', 'pause', 'cancel')
                        or type(row['created_ns']) is not int
                        or not isinstance(row['dependencies'], list) or len(row['dependencies']) > 1
                        or any(parent not in ids for parent in row['dependencies'])
                        or type(row['bytes']) is not int or not 0 < row['bytes'] <= MAX_RECORD):
                    raise ValueError
                paths = set(row['paths'])
                if (len(paths) != len(row['paths']) or not isinstance(row['completed'], list)
                        or not isinstance(row['overwrite'], list) or not paths.issuperset(row['overwrite'])):
                    raise ValueError
                checkpoints = row['completed'].copy()
                if row['pending'] is not None:
                    checkpoints.append(row['pending'])
                for checkpoint in checkpoints:
                    paths.remove(checkpoint['path'])
                    identity = checkpoint['identity']
                    if (not isinstance(identity, list) or len(identity) != (4 if checkpoint is row['pending'] else 5)
                            or any(type(item) is not int for item in identity)
                            or len(bytes.fromhex(checkpoint['checksum'])) != 32):
                        raise ValueError
                if row['state'] == 'completed' and (paths or row['pending'] is not None):
                    raise ValueError
                ids.add(row['id'])
                if self.scope:
                    if row['document']:
                        self.scope.read(row['document'])
                    for path in row['paths']:
                        self.scope.write(path)
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError) as error:
            raise ValueError('The delivery queue is damaged or from a newer version. Its files were left intact.') from error
        return data

    def _write(self, index):
        index['revision'] += 1
        raw = _encode(dict(index, checksum=_digest(_encode(index))))
        if len(raw) > MAX_INDEX:
            raise ValueError('The queue index is full. Remove finished jobs first.')
        if self.index.is_symlink() or self.root.is_symlink() or _directory_id(self.root) != self._folder:
            raise ValueError('Queue storage changed during the operation.')
        atomic_write_bytes(self.index, raw)

    def _snapshot(self, row):
        raw = _check_file(self.root / (row['id'] + '.json'), MAX_RECORD)
        if _digest(raw) != row['digest']:
            raise ValueError('The saved delivery settings are damaged. Review a new job.')
        data = json.loads(raw)
        if (data.get('version') != QUEUE_VERSION or data.get('schema') != PROJECT_VERSION
                or data['project']['version'] != PROJECT_VERSION or _paths(data) != row['paths']
                or data.get('linked_master') and row['dependencies'] != [data['linked_master']]
                or [item['path'] for item in data['outputs'] if item['identity'] is not None] != row['overwrite']):
            raise ValueError('Incompatible delivery settings or output permissions. Review a new job.')
        project = project_from_payload(data['project'])
        sequences = _catalog(project, data['catalog'])
        _scope_paths(self.scope, project, sequences, data['document'], row['paths'])
        return data, project, sequences

    @staticmethod
    def _row(index, identifier):
        for row in index['jobs']:
            if row['id'] == identifier:
                return row
        raise ValueError('Choose an existing delivery job.')

    @staticmethod
    def _expect(index, revision):
        if revision is not None and (type(revision) is not int or revision != index['revision']):
            raise ValueError('The delivery queue changed. Review it again.')

    def _remove_snapshots(self, discarded):
        for row in discarded:
            path = self.root / (row['id'] + '.json')
            try:
                if _digest(_check_file(path, MAX_RECORD)) == row['digest']:
                    path.unlink()
            except (OSError, ValueError):
                continue

    def _authorize_jobs(self, index):
        # A mutation returns the whole index, including other jobs' diagnostic
        # messages. Use the same access checks as a list before changing it.
        if self.scope:
            for row in index['jobs']:
                self._snapshot(row)

    def _read_recovered(self, *, have_worker=False):
        """Under the index lock, recover a crashed run even when no list preceded this operation."""
        index = self._read()
        running = [row for row in index['jobs'] if row['state'] in RUNNING]
        # Routine refreshes must not reserve the worker. A live worker is never waited on.
        if running:
            with (nullcontext(True) if have_worker else self._worker(index_locked=True)) as idle:
                if idle:
                    self._authorize_jobs(index)
                    for row in running:
                        row.update(state='interrupted', request='',
                                   message='Delivery was interrupted. Verify and resume.')
                    self._write(index)
        return index

    def inspect(self):
        with self._lock():
            index = self._read_recovered()
            self._authorize_jobs(index)
            return index

    @contextmanager
    def completed_guard(self, revision):
        """Keep new jobs and competing workers out until a completion action is dispatched."""
        with self._worker() as idle, self._lock():
            state = self._read()
            yield (idle and type(revision) is int and state['revision'] == revision
                   and bool(state['jobs']) and all(row['state'] == 'completed' for row in state['jobs']))

    def review(self, projects, sequences, *, project_path=None, revision=0, full_verification=False,
               name_template=None, cancelled=None):
        projects, sequences = tuple(projects), tuple(sequences)
        if not projects or len(projects) > 64:
            raise ValueError('Choose between 1 and 64 outputs.')
        snapshots, size, headers = [], 0, {}
        for project in projects:
            raw = _freeze(project, sequences, project_path, revision, full_verification, self.scope,
                          cancelled, template=name_template, headers=headers)
            size += len(raw)
            if size > MAX_STORAGE:
                raise ValueError('These deliveries exceed queue storage. Review fewer outputs together.')
            snapshots.append(raw)
        batch = QueueBatch(tuple(snapshots))
        self._collisions(batch, self.inspect())
        return batch

    def review_session(self, session, *, variant_ids=None, output_folder=None, full_verification=False,
                       name_template=None):
        project = session.current
        if self.scope:
            self.scope.project(project)
        if variant_ids is None:
            variant_ids = [project.active_variant]
        if (not isinstance(variant_ids, (list, tuple)) or not 1 <= len(variant_ids) <= 64
                or not all(isinstance(value, str) and value for value in variant_ids)
                or len(set(variant_ids)) != len(variant_ids)):
            raise ValueError('Choose each output variant once.')
        projects = [select(project, value) for value in variant_ids]
        if output_folder is not None:
            if len(projects) != 1 or not str(output_folder).strip():
                raise ValueError('Provide a folder override for one output variant at a time.')
            if self.scope:
                self.scope.write(output_folder)
            projects[0] = replace(projects[0], output_folder=str(Path(output_folder).expanduser().absolute()))
        return self.review(projects, session.sequences, project_path=session.file.path if session.file else None,
                           revision=session.revision, full_verification=full_verification, name_template=name_template)

    def submit(self, batch, *, token=None, overwrite=False, expected_revision=None):
        if token is None:
            return batch.summary()
        if token != batch.token:
            raise ValueError('Sources, settings or outputs changed. Review the delivery again.')
        return self.enqueue(batch, overwrite=overwrite, expected_revision=expected_revision)

    def _collisions(self, batch, index):
        reserved = [path for row in index['jobs'] if row['state'] not in {'completed', 'cancelled', 'failed'}
                    for path in row['paths']]
        paths = [path for item in batch.summary()['jobs'] for path in item['paths']]
        if any(Path(path).resolve().is_relative_to(self.root) or self.root.is_relative_to(Path(path).resolve())
               for path in paths):
            raise ValueError('Keep delivered files outside the queue folder.')
        _check_paths(paths, reserved)
        # A previous project may own a hard link with a completely different name.
        # Check both directions before granting any replacement, including offline originals.
        new_paths = tuple(map(Path, paths))
        existing = tuple(Path(path) for path in reserved if Path(path).exists())
        replaces = any(path.exists() for path in new_paths)
        for row in index['jobs']:
            protect_project_files(new_paths, row['document'])
            if replaces or row['state'] not in {'completed', 'cancelled', 'failed'}:
                _data, project, sequences = self._snapshot(row)
                _validate_destinations(new_paths, sequences, project)
            elif self.scope:
                self._snapshot(row)
        if existing:
            for raw in batch.snapshots:
                data = json.loads(raw)
                protect_project_files(existing, data['document'])
                _validate_destinations(existing, (), project_from_payload(data['project']))

    def _recheck_replacements(self, identifier, remaining, cancelled):
        """A project opened later may have adopted one of the files approved for replacement."""
        replacements = [Path(item['path']) for item in remaining if item['identity']]
        if not replacements:
            return
        with self._lock():
            index = self._read()
        for row in index['jobs']:
            _check(cancelled)
            if row['id'] == identifier:
                continue
            protect_project_files(replacements, row['document'])
            _data, project, sequences = self._snapshot(row)
            _validate_destinations(replacements, sequences, project)

    def duplicate_review(self, identifier, destination, *, cancelled=None):
        index = self.inspect()
        row = self._row(index, identifier)
        data, project, sequences = self._snapshot(row)
        if not isinstance(destination, (str, Path)) or not str(destination).strip():
            raise ValueError('Choose a new destination for the duplicate.')
        project = replace(project, output_folder=str(Path(destination).expanduser().absolute()))
        with use_runtime_preferences(data['preferences']):
            raw = _freeze(project, sequences, data['document'], data['revision'], data['full_verification'],
                          self.scope, cancelled, template=data['template'], variant=data['variant'],
                          linked_master=row['dependencies'][0] if row['dependencies'] else None)
        if row['dependencies'] and json.loads(raw)['source_signature'] != data['source_signature']:
            raise ValueError('The photos changed since the linked master was reviewed. Queue the master and proxy again.')
        batch = QueueBatch((raw,))
        self._collisions(batch, index)
        return batch

    def enqueue(self, batch, *, overwrite=False, expected_revision=None):
        if type(overwrite) is not bool or not isinstance(batch, QueueBatch) or not batch.snapshots:
            raise ValueError('Choose reviewed delivery jobs and explicit replacement permission.')
        if sum(map(len, batch.snapshots)) > MAX_STORAGE:
            raise ValueError('These deliveries exceed queue storage. Review fewer outputs together.')
        # A project may have many large snapshots. Never expand all of them into Python objects at once.
        job_bytes = {}
        checked = {}
        for raw in batch.snapshots:
            data = json.loads(raw)
            project = project_from_payload(data['project'])
            # The confirmation dialog can stay open while a camera continues to write.
            # Recheck shared sources once per batch, before taking the index lock.
            for clip in _selected_originals(project).values():
                signature = data['source_signature'][clip.id]
                if checked.get(clip.id) != (clip.reference, signature):
                    if _signature((clip,), None, self.scope)[clip.id] != signature:
                        raise ValueError('A source photo changed after review. Review the delivery again.')
                    checked[clip.id] = (clip.reference, signature)
            job_bytes[data['variant']['id']] = raw
        ids = {identifier: str(uuid4()) for identifier in job_bytes}
        if len(ids) != len(batch.snapshots):
            raise ValueError('Choose each output only once.')
        records = []
        with self._lock():
            index = self._read_recovered()
            self._expect(index, expected_revision)
            self._collisions(batch, index)
            for raw in batch.snapshots:
                data = json.loads(raw)
                _check_folder(data['folder'])
                if not overwrite and any(item['identity'] for item in data['outputs']):
                    raise FileExistsError('Review and approve the listed replacements before queueing.')
                for output in data['outputs']:
                    path = Path(output['path'])
                    if self.scope:
                        self.scope.write(path)
                    target, identity = _output_identity(path)
                    if str(target) != output['resolved'] or (list(identity) if identity else None) != output['identity']:
                        raise ValueError('An output changed after review. Review the delivery again.')
                parent = data['variant']['parent']
                dependencies = []
                if linked := data.get('linked_master'):
                    master = self._row(index, linked)
                    if not parent or master['variant_id'] != parent:
                        raise ValueError('The linked master changed. Review the proxy again.')
                    dependencies.append(linked)
                elif parent and parent in ids:
                    dependencies.append(ids[parent])
                records.append(_new_row(data, raw, ids[data['variant']['id']], dependencies))
            records.sort(key=lambda row: bool(row['dependencies']))
            discarded = _trim_history(index, incoming=records)
            if (len(index['jobs']) + len(records) > MAX_JOBS
                    or sum(row['bytes'] for row in index['jobs'] + records) > MAX_STORAGE):
                raise ValueError('Delivery queue storage is full. Remove finished jobs before adding more.')
            created = []
            try:
                for row in records:
                    atomic_write_bytes(self.root / (row['id'] + '.json'), job_bytes[row['variant_id']], overwrite=False)
                    created.append(row)
                index['jobs'].extend(records)
                self._write(index)
            except PublishedFileError as error:
                # The index may already reference these immutable jobs. Only remove
                # snapshots when we can prove the index was never published.
                if error.filename and Path(error.filename) != self.index:
                    self._remove_snapshots(created + [row])
                raise
            except Exception:
                self._remove_snapshots(created)
                raise
            self._remove_snapshots(discarded)
        return index

    def change(self, action, identifier, *, index=None, expected_revision=None):
        with self._lock():
            state = self._read_recovered()
            self._expect(state, expected_revision)
            row = self._row(state, identifier)
            jobs = state['jobs']
            self._authorize_jobs(state)
            if action in ('pause', 'cancel'):
                if row['state'] in RUNNING:
                    row['request'] = action
                elif row['state'] == 'queued' or action == 'cancel' and row['state'] in RETRY:
                    row.update(state='paused' if action == 'pause' else 'cancelled', request='',
                               message='Paused before delivery.' if action == 'pause' else 'Cancelled before delivery.')
                else:
                    raise ValueError('This job is no longer waiting or running.')
            elif row['state'] in RUNNING:
                raise ValueError('Stop an active job before changing it.')
            elif action == 'remove':
                if any(identifier in item['dependencies'] for item in jobs):
                    raise ValueError('Remove dependent deliveries first.')
                jobs.remove(row)
            elif action == 'move':
                if type(index) is not int or not 0 <= index < len(jobs):
                    raise ValueError('Choose an available position in the delivery queue.')
                jobs.remove(row)
                jobs.insert(index, row)
                order = {item['id']: i for i, item in enumerate(jobs)}
                if any(order[parent] >= order[item['id']] for item in jobs for parent in item['dependencies']):
                    raise ValueError('Keep master deliveries ahead of linked proxies.')
            elif action == 'resume' and row['state'] in RETRY:
                _check_paths(row['paths'], [p for other in jobs if other is not row and
                                            other['state'] not in {'completed', 'cancelled', 'failed'} for p in other['paths']])
                row.update(state='queued', request='', message='Waiting for checkpoint verification.')
            else:
                raise ValueError('Choose a valid action for this queue item.')
            discarded = _trim_history(state, preserve=identifier)
            self._write(state)
            self._remove_snapshots([row, *discarded] if action == 'remove' else discarded)
            return state

    def _update(self, identifier, **fields):
        with self._lock():
            index = self._read()
            row = self._row(index, identifier)
            # A stop can arrive after the final rename, even after the monitor exits.
            # Read it under the same lock as the terminal write that clears it.
            request = row['request']
            row.update(fields)
            discarded = _trim_history(index, preserve=identifier) if row['state'] in ('completed', 'cancelled') else []
            self._write(index)
            self._remove_snapshots(discarded)
            return row, index['revision'], request

    def _claim(self, identifier):
        with self._lock():
            index = self._read()
            row = self._row(index, identifier)
            if row['state'] != 'queued':
                raise ValueError('Resume this delivery or choose a waiting job before running it.')
            if any(self._row(index, parent)['state'] != 'completed' for parent in row['dependencies']):
                raise ValueError('Finish this delivery’s master before starting the proxy.')
            if self.scope:
                self._snapshot(row)
            row.update(state='checking', request='', message='Checking sources, outputs and available storage.')
            self._write(index)
            return row

    def run(self, runner, *, identifier=None, expected_revision=None, status=None, log=None):
        """Start explicitly. A job added while running waits for the next run."""
        with self._worker() as acquired:
            if not acquired:
                raise ValueError('The delivery queue is already running.')
            with self._lock():
                index = self._read_recovered(have_worker=True)
                self._expect(index, expected_revision)
                if identifier is not None:
                    targets = [self._row(index, identifier)['id']]
                else:
                    targets = [row['id'] for row in index['jobs'] if row['state'] == 'queued']
            if not targets:
                raise ValueError('There are no waiting deliveries.')
            completed, states, revision = [], [], None
            for key in targets:
                if runner._cancelled.is_set():
                    break
                try:
                    row = self._claim(key)
                except (OSError, ValueError) as error:
                    return dict(success=False, cancelled=False, completed=completed, jobs=states, message=str(error))
                worker = _Delivery(self, row, runner, status, log)
                try:
                    row = worker.run()
                    revision = worker.revision
                except (OSError, ValueError) as error:
                    # The last index update may already have reached disk. Do not retry
                    # it or a publication blindly. Reopening reconciles stored intents.
                    revision = None
                    row = dict(state='interrupted', message='Could not confirm the final queue update. '
                               f'Check the delivered files and reopen the queue before resuming. {error}')
                states.append(dict(id=key, state=row['state'], message=row['message']))
                completed.extend(path for path in worker.row['paths'] if path in worker.confirmed)
                if row['state'] != 'completed':
                    break
            success = len(states) == len(targets) and all(row['state'] == 'completed' for row in states)
            interrupted = bool(states) and states[-1]['state'] == 'interrupted'
            return dict(success=success, cancelled=not (success or interrupted) and runner._cancelled.is_set(),
                        queue_revision=revision,
                        completed=completed, jobs=states, message='Delivery queue finished.' if success else
                        states[-1]['message'] if states and states[-1]['state'] != 'completed' else 'Queue stopped.')


def _proof(path, cancelled=None, *, sync=False):
    """Fingerprint a verified movie or numbered image tree, without following links."""
    path = Path(path)
    digest = hashlib.sha256()
    def visit(item):
        _check(cancelled)
        before = item.lstat()
        digest.update(_encode((str(item.relative_to(path)), before.st_size)))
        if stat.S_ISDIR(before.st_mode):
            for child in sorted(item.iterdir()):
                visit(child)
            if sync:
                directory = os.open(item, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
            descriptor = os.open(item, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, before):
                    raise ValueError('The verified output changed before publication.')
                while True:
                    _check(cancelled)
                    block = stream.read(1024**2)
                    if not block:
                        break
                    digest.update(block)
                if sync:
                    os.fsync(descriptor)
        else:
            raise ValueError('Queue checkpoints require private regular files.')
        after = item.lstat()
        if (not os.path.samestat(before, after) or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
            raise ValueError('The output changed during verification.')
    visit(path)
    return digest.hexdigest()


def _identity(path):
    resolved, identity = _output_identity(Path(path))
    if resolved != Path(path).absolute() or Path(path).is_symlink():
        raise ValueError(f'The output location changed. Review it again. {path}')
    return list(identity) if identity else None


class _Delivery:
    def __init__(self, store, row, runner, status, log):
        self.store, self.row, self.runner = store, row, runner
        self.status, self.log = status, log
        self.identifier = row['id']
        self.confirmed = set()
        self.stop = threading.Event()
        self.cancelled = runner._cancelled.is_set
        self.request = ''
        self.started = time.monotonic()

    def _write(self, **fields):
        self.row, self.revision, request = self.store._update(self.identifier, **fields)
        if request:
            self.request = request
            # Preserve a completed output while stopping later jobs and any power action.
            self.runner.cancel()

    def _monitor(self):
        while not self.stop.wait(.35):
            try:
                with self.store._lock():
                    row = self.store._row(self.store._read(), self.identifier)
                if row['request']:
                    self.request = row['request']
                    self.runner.cancel()
                    return
            except (OSError, ValueError):
                self.runner.cancel()
                return

    def _progress(self, phase, index, count, name, frame=0, total=None):
        state = 'checking' if phase == 'Checking' else 'verifying' if phase == 'Verifying' else 'rendering'
        if phase != 'Completed' and self.row['state'] != state:
            self._write(state=state, message=str(phase)[:100] + ' · ' + str(name)[:255])
        if self.status:
            self.status(phase, index, count, name, frame, total)

    def before_publish(self, stage, destination):
        destination = Path(destination)
        if str(destination) not in self.row['paths'] or self.row['pending'] is not None:
            raise ValueError('This destination is outside the reviewed queue job.')
        signature = _identity(stage)
        checksum = _proof(stage, self.cancelled, sync=True)
        # A long verification can outlive a source edit or a redirected symlink
        # in a different queued project without changing the destination inode.
        if self.store.scope:
            self.store.scope.write(destination)
        if str(destination) in self.row['overwrite']:
            entries = [item for item in self.data['outputs'] if item['path'] == str(destination)]
            self.store._recheck_replacements(self.identifier, entries, self.cancelled)
        originals = self.by_destination[str(destination)]
        expected = {clip.id: self.data['source_signature'][clip.id] for clip in originals}
        if _signature(originals, self.cancelled, self.store.scope) != expected:
            raise ValueError('Original photos changed during delivery. Review the project before publishing.')
        master = self.linked_masters.get(str(destination))
        if master and _identity(master['path']) != master['identity']:
            raise ValueError('The linked master changed during proxy delivery. Review the master and proxy again.')
        if not signature or _identity(stage) != signature:
            raise ValueError('The verified output changed before publication.')
        _check(self.cancelled)
        self._write(state='verifying', message='Publishing the verified output.',
                    pending=dict(path=str(destination), identity=signature[:4], checksum=checksum))

    def published(self, destination, descriptor):
        """The verified inode is now public. A late cancellation must preserve this result."""
        record = self.row['pending']
        identity = _identity(destination)
        if not record or record['path'] != str(destination) or not identity or identity[:4] != record['identity']:
            raise ValueError('The published file no longer matches the verified output. Check it before retrying.')
        try:
            os.fsync(descriptor)
        except OSError as error:
            raise PublishedFileError(error.errno, 'Published output. Directory sync failed and durability is unconfirmed.',
                                     str(destination)) from error
        # A durable file remains reportable even if its queue checkpoint cannot be saved.
        self.confirmed.add(str(destination))
        complete = [*self.row['completed'], dict(record, identity=identity)]
        self._write(pending=None, completed=complete, message='Output verified and published.')

    def _reconcile(self):
        expected = {item['path']: item for item in self.data['outputs']}
        if self.row['pending']:
            pending = self.row['pending']
            path = Path(pending['path'])
            if str(path) not in expected:
                raise ValueError('A pending publication does not belong to this job.')
            observed = _identity(path)
            if observed and observed[:4] == pending['identity']:
                if _proof(path, self.cancelled) != pending['checksum']:
                    raise ValueError('A published output changed before recovery. Inspect the file before retrying.')
                descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    self.published(path, descriptor)
                finally:
                    os.close(descriptor)
            elif observed == expected[str(path)]['identity']:
                self._write(pending=None)
            else:
                raise ValueError('A destination changed while the queue was interrupted. Review a new job.')
        completed = set()
        for item in self.row['completed']:
            name = item['path']
            if (name not in expected or name in completed or _identity(name) != item['identity']
                    or _proof(name, self.cancelled) != item['checksum']):
                raise ValueError('A completed output changed. Review a new job. Existing files are preserved.')
            completed.add(name)
            self.confirmed.add(name)
        return completed

    def _verify_master(self):
        if not self.row['dependencies']:
            return {}
        key, = self.row['dependencies']
        with self.store._lock():
            parent = self.store._row(self.store._read(), key)
        if parent['state'] != 'completed' or len(parent['completed']) != len(parent['paths']):
            raise ValueError('The linked master has unfinished outputs.')
        master = self.store._snapshot(parent)[0]
        if (master['source_signature'] != self.data['source_signature'] or master['timing'] != self.data['timing']
                or len(parent['paths']) != len(self.row['paths'])):
            raise ValueError('This proxy no longer matches the linked master. Queue both deliveries again.')
        checkpoints = {entry['path']: entry for entry in parent['completed']}
        for path, entry in checkpoints.items():
            if _identity(path) != entry['identity'] or _proof(path, self.cancelled) != entry['checksum']:
                raise ValueError('A linked master changed after delivery. Review the master and proxy again.')
        return {output: checkpoints[path] for output, path in zip(self.row['paths'], parent['paths'])}

    def _execute(self):
        data, project, sequences = self.store._snapshot(self.row)
        self.data, self.project, self.sequences = data, project, sequences
        _check(self.cancelled)
        variant = data['variant']
        timing = _timing(project, sequences, variant['kind'] == 'photos' and variant['mode'] == 'retained')
        if timing != data['timing']:
            raise ValueError('The saved time map is no longer reproducible. Queue a new delivery.')
        _check_folder(data['folder'])
        done = self._reconcile()
        if len(done) == len(self.row['paths']):
            return
        originals = _selected_originals(project)
        if _signature(originals.values(), self.cancelled, self.store.scope, samples=True) != data['source_signature']:
            raise ValueError('A source photo changed after queueing. Review a new delivery.')
        if project.combine_sequences or variant['kind'] == 'photos':
            self.by_destination = {self.row['paths'][0]: tuple(originals.values())}
        else:
            self.by_destination = {path: (originals[ref.source_ref],)
                                   for ref, path in zip(project.selected_sequences, self.row['paths'])}
        self.linked_masters = self._verify_master()
        if done:
            if project.combine_sequences or variant['kind'] == 'photos':
                raise ValueError('A combined delivery has an inconsistent checkpoint.')
            project = replace(project, selected_sequences=tuple(
                ref for ref, name in zip(project.selected_sequences, self.row['paths']) if name not in done))
        remaining = [entry for entry in data['outputs'] if entry['path'] not in done]
        self.store._recheck_replacements(self.identifier, remaining, self.cancelled)
        destination = Path(project.output_folder)
        with use_runtime_preferences(data['preferences']), publication_checkpoint(self):
            delivery, location = _review(project, sequences, variant, destination, data['template'], data['document'])
            if _outputs(location) != remaining:
                raise ValueError('A destination changed after review. Keep the existing outputs and queue a new job.')
            if self.row['directory_id'] and tuple(self.row['directory_id']) != location.directory_id:
                raise ValueError('The output folder changed since the last attempt.')
            _validate_destinations(location.paths, sequences, project)
            check_output_storage(location.directory)
            folder_id = _directory_id(location.directory)
            if not folder_id or location.directory_id is not None and location.directory_id != folder_id:
                raise ValueError('The output folder changed during delivery checks.')
            if not self.row['directory_id']:
                self._write(directory_id=list(folder_id))
            if location.directory_id is None:
                location = replace(location, directory_id=tuple(self.row['directory_id']))
                delivery = replace(delivery, location=location) if variant['kind'] == 'photos' else location
            _check(self.cancelled)
            with tempfile.TemporaryDirectory(prefix='.analysis-', dir=self.store.root) as scratch:
                options = dict(review=delivery, status=self._progress, log=self.log)
                if variant['kind'] == 'photos':
                    result = render_photos(project, sequences, destination, self.runner, Path(scratch),
                                           mode=variant['mode'], format=variant['format'], **options)
                else:
                    result = render_project(project, sequences, destination, self.runner, Path(scratch),
                                            overwrite=bool(self.row['overwrite']), name_template=data['template'],
                                            full_verification=data['full_verification'], **options)
            if len(self.row['completed']) != len(self.row['paths']):
                if result.success:
                    raise ValueError('The renderer did not confirm every verified publication.')
                raise ValueError(result.message)
            return result.message

    def run(self):
        monitor = threading.Thread(target=self._monitor, daemon=True, name='delivery-stop')
        monitor.start()
        try:
            message = self._execute() or 'All outputs verified and published.'
            state = 'completed'
        except Exception as error:
            # The stop request may arrive between persisting the intent and
            # the final rename. Drop only intents proven to be unpublished.
            if self.row['pending'] and self.cancelled() and hasattr(self, 'data'):
                path = self.row['pending']['path']
                expected = {item['path']: item['identity'] for item in self.data['outputs']}
                try:
                    if path in expected and _identity(path) == expected[path]:
                        self._write(pending=None)
                except (OSError, ValueError):
                    pass  # Keep the intent for reconciliation on explicit resume.
            if self.row['pending']:
                state = 'interrupted'
                message = f'Publication needs reconciliation. {error}'
            elif self.request == 'pause':
                state, message = 'paused', 'Paused. Completed outputs are preserved. Resume restarts the unfinished output.'
            elif self.cancelled() or isinstance(error, CancelledError):
                state, message = 'cancelled', 'Delivery cancelled. Completed outputs are preserved.'
            else:
                state, message = 'failed', str(error) or 'Delivery failed.'
        finally:
            self.stop.set()
            monitor.join(timeout=1)
        elapsed = self.row['seconds'] + time.monotonic() - self.started
        fps = self.row['frames'] / max(elapsed, .001) if state == 'completed' else 0.
        self._write(state=state, request='', message=message[:2048], seconds=elapsed, fps=fps)
        return self.row
