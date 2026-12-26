"""Private project versions, disposable history and crash recovery.

Saved versions sit beside their document. Recovery uses the local state folder so
disconnecting a drive cannot prevent the next autosave. Neither overwrites a project.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import UUID

from ._storage import _sync_directory, atomic_write_bytes
from .cache_storage import check_output_folder
from .preferences import SCHEMA_ID, read_preferences
from .project import (PROJECT_VERSION, ClipIdentity, Crop, Lens, PanZoom, Project, Straighten, Timing, Transform, Warp,
                      project_from_payload, project_payload, serialized_project_text)


ARCHIVE_VERSION = 1
HISTORY_VERSION = 1
_HISTORY_MAX_BYTES = 16 * 1024**2
_HISTORY_MAX_INSTANCES = 10_000
_PROJECT_MAX_BYTES = 64 * 1024**2
_OWNER = b'Timelapse Maker versions 1\n'
_ITEM = re.compile(r'(backup|snapshot|recovery)-([0-9]{19,20})-([0-9a-f]{64})\.json')
_SHA = re.compile(r'[0-9a-f]{64}')
EMPTY_HISTORY = ((), ())


@dataclass(frozen=True)
class VersionLimits:
    minutes: int = 3
    backups: int = 10
    storage_mib: int = 256
    history: int = 20

    def __post_init__(self):
        for value, minimum, maximum in ((self.minutes, 0, 120), (self.backups, 0, 100),
                                        (self.storage_mib, 16, 4096), (self.history, 0, 100)):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError('Invalid recovery or history settings.')

    @classmethod
    def read(cls, settings=None):
        values = read_preferences(settings)['values']
        return cls(values['autosave-minutes'], values['backup-count'], values['backup-mib'], values['history-count'])


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def archive_path(document):
    document = Path(document).absolute()
    return document.parent / ('.tlm-' + _digest(os.fsencode(document.name))[:20] + '.versions')


def recovery_root():
    state = os.environ.get('XDG_STATE_HOME')
    folder = Path(state) if state and Path(state).is_absolute() else Path.home() / '.local/state'
    return folder / SCHEMA_ID / 'recovery'


def recovery_path(document=None):
    key = _digest(os.fsencode(Path(document).absolute())) if document is not None else 'untitled'
    return recovery_root() / key


def _check_path(path, check=None):
    if check:
        check(path)
    if path.is_symlink():
        raise ValueError('Project version storage cannot use symbolic links.')
    return path


def _owned(folder, check=None, *, create=False):
    """Recognize only private archives. Never adopt or clear a user's existing folder."""
    marker = folder / '.owner'
    _check_path(folder, check)
    if create:
        check_output_folder(folder.resolve())
        if folder.parent == recovery_root():
            folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            created = folder.lstat()
            try:
                with _archive_lock(folder, created, creating=True) as pin:
                    atomic_write_bytes(pin(_check_path(marker, check)), _OWNER, overwrite=False)
            except BaseException:
                try:
                    if os.path.samestat(created, folder.lstat()):
                        folder.rmdir()  # only this just-created folder and only if still empty
                except OSError:
                    pass
                raise
    try:
        identity = folder.lstat()
    except FileNotFoundError:
        if create:
            raise
        return False
    _check_path(marker, check)
    if (not stat.S_ISDIR(identity.st_mode) or not marker.is_file() or marker.stat().st_size != len(_OWNER)
            or _read(marker, len(_OWNER), check) != _OWNER or not os.path.samestat(identity, folder.lstat())):
        raise ValueError('Project version folder is occupied or damaged. No existing files were replaced.')
    return identity


def _files(folder, kind=None, check=None):
    if not _owned(folder, check):
        return
    for path in folder.iterdir():
        match = _ITEM.fullmatch(path.name)
        if match and (not kind or match[1] == kind) and not path.is_symlink() and path.is_file():
            if check:
                check(path)
            yield path


def protected_files(document):
    """Additional protected inodes, including aliases into a selected render folder."""
    # Unsaved projects have no document path. Their only copies can be in this shared folder.
    folders = [recovery_path()]
    if document is not None:
        folders.extend((archive_path(document), recovery_path(document)))
    for folder in folders:
        try:
            yield from _files(folder)
            for name in ('.owner', 'history.json'):
                path = folder / name
                if path.is_file() and not path.is_symlink():
                    yield path
        except (ValueError, OSError):
            continue


@contextmanager
def _readable(path, limit, check=None):
    _check_path(path, check)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError('Choose a regular project version within the size limit.')
        yield stream


def _read(path, limit, check=None):
    with _readable(path, limit, check) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Project version exceeds the size limit.')
    return data


def _history_document(project, fingerprint, stacks, limit):
    """Share the saved source registry. Stop at a change of originals or an unavailable identity."""
    registry = {clip.id: clip for clip in project.clips}
    originals = {clip.reference: clip for clip in project.clips if not clip.reference.instance_id}
    instances = {}
    undo, redo = [], []
    budget = _HISTORY_MAX_BYTES - 1024
    pending = [list(stack[-limit:]) if limit else [] for stack in stacks]
    while any(pending) and len(undo) + len(redo) < limit:
        for index, stack in enumerate(pending):
            if not stack or len(undo) + len(redo) >= limit:
                continue
            entry = stack.pop()
            aliases = {}
            for clip in entry.clips:
                if registry.get(clip.id) == clip:
                    continue
                source = originals.get(clip.reference.source_ref)
                if (clip.id in registry or not clip.reference.instance_id or not source or not source.source
                        or source.source != clip.source or instances.get(clip.id, source.id) != source.id):
                    break
                aliases[clip.id] = source.id
            else:
                row = project_payload(entry, include_clips=False)
                size = len(_json(row)) + len(_json(aliases)) + 1
                # Keep the nearest edits usable even when older duplicate edits
                # would take the shared registry beyond the reader's limit.
                new_instances = sum(key not in instances for key in aliases)
                if size <= budget and len(instances) + new_instances <= _HISTORY_MAX_INSTANCES:
                    budget -= size
                    instances.update(aliases)
                    (undo, redo)[index].append(row)
                    continue
            stack.clear()
    body = dict(version=HISTORY_VERSION, schema=PROJECT_VERSION, revision=fingerprint,
                undo=undo[::-1], redo=redo[::-1], instances=instances)
    return _json(dict(body, checksum=_digest(_json(body))))


def save_history(document, project, fingerprint, stacks, limits, check_write=None):
    folder = archive_path(document)
    identity = _owned(folder, check_write, create=bool(limits.history and any(stacks)))
    if not identity:
        return
    with _archive_lock(folder, identity) as pin:
        target = _check_path(folder / 'history.json', check_write)
        if not limits.history or not any(stacks):
            pin(target).unlink(missing_ok=True)
            return
        data = _history_document(project, fingerprint, stacks, limits.history)
        atomic_write_bytes(pin(target), data)


def load_history(document, project, fingerprint, limits, check_read=None):
    folder = archive_path(document)
    if (limits is not None and not limits.history) or not _owned(folder, check_read):
        return EMPTY_HISTORY
    path = _check_path(folder / 'history.json', check_read)
    if not path.exists():
        return EMPTY_HISTORY
    # Headless projects without saved history never need a GSettings lookup.
    limits = limits or VersionLimits.read()
    if not limits.history:
        return EMPTY_HISTORY
    data = json.loads(_read(path, _HISTORY_MAX_BYTES, check_read))
    if (not isinstance(data, dict) or data.pop('checksum', None) != _digest(_json(data))
            or data.get('version') != HISTORY_VERSION or data.get('schema') != PROJECT_VERSION
            or data.get('revision') != fingerprint or not isinstance(data.get('undo'), list)
            or not isinstance(data.get('redo'), list) or len(data['undo']) + len(data['redo']) > 100):
        raise ValueError('History is damaged or belongs to a different project revision.')
    registry = {clip.id: clip for clip in project.clips}
    instances = data.get('instances', {})
    if not isinstance(instances, dict) or len(instances) > _HISTORY_MAX_INSTANCES:
        raise ValueError('Saved history contains invalid edit instances.')
    for identifier, original in instances.items():
        source = registry.get(original) if isinstance(original, str) else None
        if not source or not source.source or source.reference.instance_id or identifier in registry:
            raise ValueError('Saved history references a different source.')
        registry[identifier] = ClipIdentity(identifier, replace(source.reference, instance_id=identifier), source.source)
    undo, redo = data['undo'], data['redo']
    while len(undo) + len(redo) > limits.history:
        (undo if len(undo) > len(redo) else redo).pop(0)
    return tuple(tuple(project_from_payload(item, registry=registry) for item in stack) for stack in (undo, redo))


@dataclass(frozen=True)
class Version:
    path: Path
    kind: str
    created: int
    identifier: str
    label: str
    document: Path | None
    base: str | None
    session: str
    size: int
    successor: str | None = None  # Intended next saved revision, only on previous-save backups.

    def read(self, check_read=None):
        if not _owned(self.path.parent, check_read):
            raise ValueError('The selected version is unavailable.')
        data = _read(self.path, _PROJECT_MAX_BYTES + 8192, check_read)
        body = data.partition(b'\n')[2]
        if _digest(data) != self.identifier or self.successor and _digest(body) != self.base:
            raise ValueError('The selected version is damaged or has changed.')
        return project_from_payload(json.loads(body))

    def needs_save_as(self, document, fingerprint):
        """Compare against both the current binding and the actual file before restoring."""
        if self.document is None or self.document != document or not fingerprint:
            return True
        if self.kind == 'recovery' and self.base != fingerprint:
            return True
        if self.kind != 'recovery' and fingerprint not in (self.base, self.successor):
            # A different project can now occupy exactly the same path. Leave
            # older versions available for copying without adopting their edits.
            return not any(_related_versions((self,), document, None, expected=fingerprint))
        try:
            with _readable(self.document, _PROJECT_MAX_BYTES) as stream:
                return hashlib.file_digest(stream, 'sha256').hexdigest() != fingerprint
        except (OSError, ValueError):
            return True

    def summary(self):
        return dict(id=self.identifier, kind=self.kind, created_ns=self.created, label=self.label, bytes=self.size)


def _entry(path, check=None):
    match = _ITEM.fullmatch(path.name)
    if not match:
        raise ValueError('Unknown version filename.')
    with _readable(path, _PROJECT_MAX_BYTES + 8192, check) as stream:
        header = json.loads(stream.readline(8192))
        size = os.fstat(stream.fileno()).st_size
    if (not isinstance(header, dict) or header.get('version') != ARCHIVE_VERSION
            or type(header.get('created')) is not int or header['created'] != int(match[2])
            or header.get('kind') != match[1] or not isinstance(header.get('label'), str)
            or len(header['label']) > 100 or any(not c.isprintable() for c in header['label'])
            or not isinstance(header.get('session'), str)
            or not isinstance(header.get('document'), str) or '\x00' in header['document']
            or header.get('base') is not None and (
                not isinstance(header['base'], str) or not _SHA.fullmatch(header['base']))):
        raise ValueError('Invalid version header.')
    if match[1] == 'recovery' and str(UUID(header['session'])) != header['session']:
        raise ValueError('Invalid recovery session.')
    successor = header.get('successor')
    if successor is not None and (match[1] != 'backup' or not header.get('base')
                                  or not isinstance(successor, str) or not _SHA.fullmatch(successor)):
        raise ValueError('Invalid backup revision.')
    document = Path(header['document']) if header['document'] else None
    if document and not document.is_absolute():
        raise ValueError('Invalid version source.')
    return Version(path, match[1], header['created'], match[3], header['label'], document,
                   header.get('base'), header['session'], size, successor)


def _document_entries(paths, document, check):
    """Keep normal browsing header-only. A moved sidecar needs proof beyond the file name."""
    uncertain = []
    for path in paths:
        try:
            entry = _entry(path, check)
        except (OSError, ValueError, RecursionError):
            continue
        if entry.document == document:
            yield entry
        elif (document and entry.document and entry.kind != 'recovery'
              and entry.document.name == document.name and path.parent == archive_path(document)):
            uncertain.append(entry)
    if uncertain:
        yield from _related_versions(uncertain, document, check)


def _related_versions(entries, document, check, *, expected=None):
    # Never open the path recorded in an archive. Only the chosen document and
    # its revision-checked local history can establish the link after a move.
    errors = (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError)
    try:
        data = _read(document, _PROJECT_MAX_BYTES, check)
        fingerprint = _digest(data)
        if expected is not None and fingerprint != expected:
            return
        current = project_from_payload(json.loads(data))
        del data
    except errors:
        return
    clips = {clip.id for clip in current.clips}
    history = None
    for entry in entries:
        try:
            if fingerprint in (entry.base, entry.successor):
                if _intact(entry, check):
                    yield entry
                continue
            saved = entry.read(check)
            if saved == current or any(clip.id in clips for clip in saved.clips):
                yield entry
                continue
            if history is None:
                try:
                    history = load_history(document, current, fingerprint, VersionLimits(history=100), check)
                except errors:
                    history = EMPTY_HISTORY
            if any(saved in stack for stack in history):
                yield entry
        except errors:
            continue


def list_versions(document, *, recovery=False, check_read=None):
    document = Path(document).absolute() if document is not None else None
    entries = []
    if document:
        paths = _files(archive_path(document), check=check_read)
        entries.extend(entry for entry in _document_entries(paths, document, check_read) if entry.kind != 'recovery')
    if recovery or not document:
        paths = _files(recovery_path(document), 'recovery' if document else None, check_read)
        entries.extend(_document_entries(paths, document, check_read))
    return sorted(entries, key=lambda row: row.created, reverse=True)


def _intact(entry, check=None):
    with _readable(entry.path, _PROJECT_MAX_BYTES + 8192, check) as stream:
        if entry.successor is None:
            return hashlib.file_digest(stream, 'sha256').hexdigest() == entry.identifier
        whole = hashlib.sha256(stream.readline(8192))
        payload = hashlib.sha256()
        while chunk := stream.read(256 * 1024):
            whole.update(chunk)
            payload.update(chunk)
        return whole.hexdigest() == entry.identifier and payload.hexdigest() == entry.base


def previous_recoveries(document, session):
    """Find interrupted sessions, including saved work before a project is opened at startup."""
    root = recovery_root()
    folders = [recovery_path(document)]
    if document is None and root.is_dir():
        folders.extend(folder for folder in root.iterdir()
                       if _SHA.fullmatch(folder.name) and not folder.is_symlink() and folder.is_dir())
    items = {}
    for folder in folders:
        try:
            for path in _files(folder, 'recovery'):
                try:
                    entry = _entry(path)
                    if entry.session != session and folder == recovery_path(entry.document):
                        items.setdefault((entry.document, entry.session), []).append(entry)
                except (OSError, ValueError, RecursionError):
                    continue
        except (OSError, ValueError):
            continue
    available = []
    for choices in items.values():
        for entry in sorted(choices, key=lambda row: row.created, reverse=True):
            try:
                if _intact(entry):
                    available.append(entry)
                    break
            except (OSError, ValueError):
                continue
    return sorted(available, key=lambda row: row.created, reverse=True)


@contextmanager
def _archive_lock(folder, identity, *, wait=True, creating=False):
    """Keep publication and cleanup on the checked directory even if an ancestor moves."""
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(descriptor), identity):
            raise ValueError('The project version folder changed during the operation.')
        locked = Path(f'/proc/self/fd/{descriptor}')
        def pin(path):
            if path.parent != folder or not os.path.samestat(identity, folder.lstat()):
                raise ValueError('The project version folder changed during the operation.')
            if not creating and _read(locked / '.owner', len(_OWNER)) != _OWNER:
                raise ValueError('The project version folder is no longer marked for project versions.')
            return locked / path.name
        yield pin
    finally:
        os.close(descriptor)


def _retirements(latest, keep, size_limit, check_write):
    """Reserve each other window's last valid copy before budgeting older versions."""
    paths = list(_files(latest.path.parent, latest.kind, check_write))
    size = latest.size
    if len(paths) < keep and size + sum(path.stat().st_size for path in paths) <= size_limit:
        return []
    sessions = {latest.session}
    previous = []
    entries = _document_entries(paths, latest.document, check_write)
    for entry in sorted(entries, key=lambda row: row.created, reverse=True):
        if entry.successor:
            continue  # These require a confirmed document save, handled by finish_backup.
        try:
            # Damaged files stay available for inspection but never displace a valid fallback.
            if not _intact(entry, check_write):
                continue
        except (FileNotFoundError, ValueError, RecursionError):
            continue
        if latest.kind != 'recovery' or entry.session in sessions:
            previous.append(entry)
            continue
        sessions.add(entry.session)
        size += entry.size
        if len(sessions) > keep or size > size_limit:
            raise ValueError('Other sessions need their last recovery copies. Save this project or '
                             'increase the backup count and storage limit in Preferences.')
    remaining = keep - len(sessions)
    expired = []
    for entry in previous:
        if remaining and size + entry.size <= size_limit:
            size += entry.size
            remaining -= 1
        else:
            expired.append(entry)
    if expired and latest.kind == 'backup' and latest.base:
        # Inspect source identities only for files we might remove. Reconstructing
        # the entire archive on every Save would repeatedly parse all photo lists.
        return list(_related_versions(expired, latest.document, check_write, expected=latest.base))
    return expired


def _retire(entry, pin, check=None):
    """Recheck the file in the locked directory immediately before removal."""
    try:
        target = pin(_check_path(entry.path, check))
        with _readable(target, _PROJECT_MAX_BYTES + 8192) as stream:
            if (hashlib.file_digest(stream, 'sha256').hexdigest() == entry.identifier
                    and os.path.samestat(os.fstat(stream.fileno()), target.lstat())):
                pin(entry.path).unlink()
    except FileNotFoundError:
        pass


def store_version(project, document, *, kind, limits, label='', base=None, session='', check_write=None,
                  successor=None):
    if kind not in ('backup', 'recovery', 'snapshot'):
        raise ValueError('Unknown version type.')
    if kind == 'backup' and not limits.backups:
        raise ValueError('Previous-save backups are disabled.')
    if kind == 'recovery' and str(UUID(session)) != session:
        raise ValueError('Choose a valid recovery session.')
    if kind == 'snapshot':
        if (not isinstance(label, str) or not 1 <= len(label.strip()) <= 100
                or any(not character.isprintable() for character in label)):
            raise ValueError('Snapshot names require 1 to 100 printable characters.')
        label = label.strip()
    if document is not None:
        document = Path(document).absolute()
    folder = recovery_path(document) if kind == 'recovery' or document is None else archive_path(document)
    created = time.time_ns()
    metadata = dict(version=ARCHIVE_VERSION, kind=kind, created=created, label=label, session=session,
                    document=str(document) if document else '', base=base)
    payload = project if isinstance(project, bytes) else serialized_project_text(project).encode()
    if successor is not None:
        if (kind != 'backup' or not document or not isinstance(successor, str)
                or not _SHA.fullmatch(successor) or _digest(payload) != base):
            raise ValueError('Invalid backup revision.')
        metadata['successor'] = successor
    header = _json(metadata)
    data = header + b'\n' + payload
    limit = limits.storage_mib * 1024**2
    if len(header) >= 8192 or len(payload) > _PROJECT_MAX_BYTES or len(data) > limit:
        raise ValueError('Project version is too large. Increase the storage limit or save a separate copy.')
    identity = _owned(folder, check_write, create=True)
    with _archive_lock(folder, identity) as pin:
        identifier = _digest(data)
        path = _check_path(folder / f'{kind}-{created}-{identifier}.json', check_write)
        latest = Version(path, kind, created, identifier, label, document, base, session, len(data), successor)
        expired = []
        if successor:
            # A failed document save leaves the verified prior bytes in place.
            # Reuse an exact retry, or replace only redundant copies of those same bytes.
            for item in _files(folder, 'backup', check_write):
                try:
                    prior = _entry(item, check_write)
                    if (prior.document != document or prior.base != base or not prior.successor
                            or not _intact(prior, check_write)):
                        continue
                except (FileNotFoundError, ValueError, RecursionError):
                    continue
                if prior.successor == successor:
                    _sync_directory(pin(item).parent)
                    return prior
                expired.append(prior)
        elif kind == 'snapshot':
            previous = list(_files(folder, kind, check_write))
            if len(previous) >= 100 or sum(item.stat().st_size for item in previous) + len(data) > limit:
                raise ValueError('Named snapshots are full. Increase version storage or save a separate copy.')
        else:
            count = limits.backups if kind == 'backup' else max(limits.backups, 3)
            expired = _retirements(latest, count, limit, check_write)
        atomic_write_bytes(pin(path), data, overwrite=False)
        if _entry(path, check_write) != latest or not _intact(latest, check_write):
            raise ValueError('Could not verify the new project version. Earlier copies have been kept.')
        pin(path)
        for entry in expired:
            _retire(entry, pin, check_write)
        return latest


def backup_document(document, fingerprint, limits, check_write=None, *, successor=None):
    """Keep the previous saved bytes. Never archive arbitrary files overwritten through Save As."""
    if not limits.backups:
        return
    original = _read(document, _PROJECT_MAX_BYTES, check_write)
    if _digest(original) != fingerprint:
        raise ValueError('The project changed while backing it up. Save a separate copy.')
    try:
        payload = json.loads(original)
        if not isinstance(payload, dict) or payload.get('version') != PROJECT_VERSION:
            return  # the exact pre-upgrade file is already protected separately
        project_from_payload(payload)
    except (ValueError, TypeError, RecursionError, KeyError, OverflowError):
        return
    return store_version(original, document, kind='backup', base=fingerprint, limits=limits,
                         check_write=check_write, successor=successor)


def finish_backup(document, fingerprint, limits, check_write=None):
    """Prune predecessor revisions only after the new document is durably published."""
    if not limits.backups:
        return
    document = Path(document).absolute()
    folder = archive_path(document)
    identity = _owned(folder, check_write)
    if not identity:
        return
    with _archive_lock(folder, identity) as pin:
        paths = list(_files(folder, 'backup', check_write))
        limit = limits.storage_mib * 1024**2
        if len(paths) <= limits.backups and sum(path.stat().st_size for path in paths) <= limit:
            return
        linked, legacy = [], []
        parents = {}
        for path in paths:
            try:
                entry = _entry(path, check_write)
                if not entry.document or entry.document.name != document.name or not _intact(entry, check_write):
                    continue
            except (FileNotFoundError, ValueError, RecursionError):
                continue
            if entry.successor:
                parents.setdefault(entry.successor, []).append(entry.base)
                linked.append(entry)
            elif entry.document == document:
                legacy.append(entry)
        if fingerprint not in parents:
            return
        # Follow the verified content chain even when the clock changed, a
        # revision recurs or another project has occupied this same location.
        distances = {fingerprint: 0}
        pending = deque([fingerprint])
        while pending:
            revision = pending.popleft()
            for prior in parents.get(revision, ()):
                if prior not in distances:
                    distances[prior] = distances[revision] + 1
                    pending.append(prior)
        rows = [entry for entry in linked if entry.successor in distances]
        if legacy:
            rows.extend(_related_versions(legacy, document, check_write, expected=fingerprint))
        with _readable(document, _PROJECT_MAX_BYTES, check_write) as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != fingerprint:
                raise ValueError('The project changed after saving. Earlier copies have been kept.')
        rows.sort(key=lambda row: (distances.get(row.successor, len(distances)), -row.created))
        keep = 0
        for entry in rows:
            if keep >= limits.backups or entry.size > limit:
                break
            keep += 1
            limit -= entry.size
        # Keep a contiguous chain even if interrupted halfway through cleanup.
        for entry in reversed(rows[keep:]):
            _retire(entry, pin, check_write)


def clear_recoveries(document, session, *, through=None, identifier=None, wait=True):
    """Retire only copies covered by a save or discard. Another window may still be writing."""
    document = Path(document).absolute() if document is not None else None
    folder = recovery_path(document)
    identity = _owned(folder)
    if not identity:
        return
    with _archive_lock(folder, identity, wait=wait) as pin:
        for path in _files(folder, 'recovery'):
            try:
                entry = _entry(path)
                if (entry.session == session and entry.document == document
                        and (identifier is None or entry.identifier == identifier)
                        and (through is None or entry.created <= through)):
                    _retire(entry, pin)
            except (FileNotFoundError, ValueError, RecursionError):
                continue


_GROUPS = {'crop': ('crops', Crop), 'pan_zoom': ('pan_zooms', PanZoom), 'straighten': ('straightens', Straighten),
           'transform': ('transforms', Transform), 'warp': ('warps', Warp), 'lens': ('lenses', Lens),
           'timing': ('timings', Timing)}
GROUP_LABELS = {'crop': 'Crop', 'pan_zoom': 'Pan & Zoom', 'straighten': 'Straighten', 'transform': 'Transform',
                'warp': 'Warp', 'lens': 'Lens', 'timing': 'Timing and shared corrections', 'markers': 'Markers',
                'label': 'Sequence label and colour', 'review': 'Photo decisions and notes only'}


def _matching_output(current, saved):
    from .variants import rows
    return next((item for item in rows(saved) if item.id == current.active_variant), None)


def _comparison(current, saved, clip_id):
    from .variants import FRAMING, active, select
    # Framing lives in the currently selected output's live fields. Compare the
    # same output in both documents, even if a different one was being viewed.
    matching = _matching_output(current, saved)
    projected = select(saved, matching.id) if matching else saved
    differences = []
    for name in Project.__dataclass_fields__:
        previous = saved if name == 'active_variant' else projected
        if getattr(current, name) != getattr(previous, name):
            differences.append(name)
    result = dict(changed=differences, clips=len(saved.clips), included=len(saved.selected_sequences), parameters=[])
    if not clip_id:
        return result, projected
    target = next((clip for clip in current.clips if clip.id == clip_id), None)
    previous = next((clip for clip in saved.clips if clip.id == clip_id), None)
    if (target is None or previous is None or target.source != previous.source
            or target.source is None and target.reference != previous.reference):
        return result, projected
    now, old = current.settings_for(target.reference), projected.settings_for(previous.reference)
    framing = matching is not None and not active(current).parent
    groups = [name for name, (field, model) in _GROUPS.items()
              if (framing or field not in FRAMING) and model.of(now) != model.of(old)]
    if current.markers_for(target.reference) != saved.markers_for(previous.reference):
        groups.append('markers')
    if current.label_for(target.reference) != saved.label_for(previous.reference):
        groups.append('label')
    if ([row for row in current.review_decisions if row.clip_id == clip_id]
            != [row for row in saved.review_decisions if row.clip_id == clip_id]):
        groups.append('review')
    return dict(result, parameters=groups), projected


def compare_versions(current, saved, clip_id=None):
    return _comparison(current, saved, clip_id)[0]


def restore_parameters(current, saved, clip_id, parameters):
    """Rebuild only explicitly selected groups for one matching edit. Leave the playhead and other edits alone."""
    comparison, saved = _comparison(current, saved, clip_id)
    available = comparison['parameters']
    if (not isinstance(parameters, (list, tuple)) or not parameters or any(item not in available for item in parameters)
            or len(set(parameters)) != len(parameters)):
        raise ValueError('Choose changed parameters for an edit with matching source photos.')
    clip = next(clip for clip in current.clips if clip.id == clip_id)
    ref = clip.reference
    previous = next(clip.reference for clip in saved.clips if clip.id == clip_id)
    settings = saved.settings_for(previous)
    count = len(clip.source.frames) if clip.source else None
    if 'transform' in parameters and 'timing' not in parameters and settings.transform_pieces:
        from .engine import TimingMap
        from .operations import _boundaries
        target = current.settings_for(ref)
        # A piece number can refer to different photographs after a cut or trim.
        if (_boundaries(target) != _boundaries(settings) and
                (count is None or TimingMap(target, count).pieces != TimingMap(settings, count).pieces)):
            raise ValueError('Piece boundaries changed. Restore Timing and Transform together to keep framing on the same photographs.')
    updates = {}
    for name in parameters:
        if name == 'markers':
            current = current.with_markers(ref, saved.markers_for(previous))
            continue
        if name == 'label':
            current = current.with_label(ref, *saved.label_for(previous))
            continue
        if name == 'review':
            updates['review_decisions'] = (tuple(row for row in current.review_decisions if row.clip_id != clip_id)
                                           + tuple(row for row in saved.review_decisions if row.clip_id == clip_id))
            continue
        field, model = _GROUPS[name]
        values = dict(getattr(current, field))
        old = model.of(settings)
        if old == model.of(current.settings):
            values.pop(ref, None)
        else:
            values[ref] = old
        updates[field] = tuple(values.items())
    if 'timing' in parameters:
        from .operations import with_timing
        restored = Timing.of(settings).apply(current.settings_for(ref))
        updates.pop('timings')
        if 'transform' in parameters:
            restored = Transform.of(settings).apply(restored)
            updates.pop('transforms')
        current = with_timing(current, ref, restored, count, keep_order=False,
                              explicit_transform='transform' in parameters)
    return replace(current, **updates)
