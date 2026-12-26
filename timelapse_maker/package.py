"""Plan, verify and publish self-contained timelapse projects without replacing any files."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory

from ._scratch import only_created_folders, scratch_directory
from ._storage import (OUTPUT_RESERVE_BYTES, PublishedFileError, _rename_noreplace, _sync_directory,
                       atomic_write_text)
from .cache_storage import check_output_folder, direct_cache_path
from .project import Project, SequenceRef, project_from_payload, project_payload, serialized_project_text
from .relink import _check, _digest, _stamp, relocate_references
from .variants import clear_destinations


PORTABLE_VERSION = 1
DOCUMENT_NAME = 'project.tlmaker'
_SCRATCH_PREFIX = '.timelapse-copy-'


def explicit_proxy_roots(value, *, check_read=None):
    """CLI and MCP accept direct read-only paths. Preserve their spelling until after scope checks."""
    if value is None:
        return ()
    if isinstance(value, (str, Path)):
        value = [value]
    if not isinstance(value, (tuple, list)) or not 1 <= len(value) <= 9:
        raise ValueError('Choose between one and nine proxy cache directories.')
    roots = []
    for path in value:
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise ValueError('Choose a non-empty proxy cache path.')
        if check_read:
            check_read(path)
        root = Path(path).expanduser().absolute()
        if not direct_cache_path(root):
            raise ValueError('Choose proxy directories without symbolic links or parent references.')
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def _no_links(folder, path, *, directory=True):
    if path.is_symlink() or not path.resolve().is_relative_to(folder):
        raise ValueError('Portable media must stay in the package. Symbolic links are not allowed.')
    if path.exists() and not (path.is_dir() if directory else path.is_file()):
        raise ValueError('A portable media path is occupied by the wrong kind of file.')


def _mapping(project):
    originals = {clip.reference: clip for clip in project.clips if not clip.reference.instance_id}
    if not originals or any(clip.source is None for clip in originals.values()):
        raise ValueError('Each sequence needs a recorded photo list. Locate and verify missing originals first.')
    return {clip.reference: f'Media/{originals[clip.reference.source_ref].id}' for clip in project.clips}


def _rebase(project, mapping, root=None):
    references = {ref: replace(ref, directory=str(root / name) if root is not None else name)
                  for ref, name in mapping.items()}
    return relocate_references(project, references, '')


def load_portable(path, payload):
    """Only deterministic, relative source directories are valid. Missing photos stay offline."""
    if (not isinstance(payload, dict) or set(payload) != {'portable_version', 'project', 'proxies'}
            or type(payload['portable_version']) is not int or payload['portable_version'] != PORTABLE_VERSION
            or not isinstance(payload['project'], dict) or 'version' not in payload['project']
            or 'portable_version' in payload['project']
            or payload['proxies'] not in ('', 'low', 'medium', 'high')):
        raise ValueError('Unsupported portable project format.')
    project = project_from_payload(payload['project'])
    if project.input_folder or project != clear_destinations(project):
        raise ValueError('A portable project cannot specify input or output folders.')
    root = Path(path).resolve().parent
    mapping = _mapping(project)
    _no_links(root, root / 'Media')
    for clip in project.clips:
        ref = clip.reference
        if ref.directory != mapping[ref]:
            raise ValueError('Portable sequence paths must stay inside their recorded media folders.')
        if ref.instance_id:
            continue
        folder = root / ref.directory
        _no_links(root, folder)
        if folder.is_dir():
            with os.scandir(folder) as entries:
                if any(entry.is_symlink() for entry in entries):
                    raise ValueError('Portable media folders cannot contain symbolic links.')
        if payload['proxies']:
            _no_links(root, root / 'Proxies')
            _no_links(root, root / 'Proxies' / f'{clip.id}.ptmproxies', directory=False)
    return _rebase(project, mapping, root)


@dataclass(frozen=True)
class _Photo:
    source: Path
    name: str
    stamp: tuple
    sample: str | None


@dataclass(frozen=True)
class PackagePlan:
    destination: Path
    parent_id: tuple
    portable: bool
    project: Project
    document: str
    photos: tuple
    bundles: tuple
    roots: tuple
    quality: str
    required: int
    unique_photos: int
    token: str

    def summary(self):
        return dict(token=self.token, portable=self.portable, clips=len(self.project.clips),
                    photos=len(self.photos), unique_photos=self.unique_photos, proxy_bundles=len(self.bundles),
                    required_bytes=self.required, project_path=str(self.destination / DOCUMENT_NAME))

    def _fingerprint(self):
        digest = hashlib.sha256(self.document.encode())
        digest.update(repr((self.destination, self.parent_id, self.portable, self.roots, self.quality,
                            self.required, self.unique_photos)).encode())
        for photo in self.photos:
            digest.update(repr(photo).encode())
        for sequence, clip, record in self.bundles:
            digest.update(repr((SequenceRef.of(sequence), clip.id, record)).encode())
        return digest.hexdigest()


def _destination(path, check_write):
    path = Path(path).expanduser().absolute()
    if not path.name or '..' in path.parts or any(part.is_symlink() for part in path.parents):
        raise ValueError('Choose a new folder below an existing folder without symbolic links.')
    if check_write:
        check_write(path.parent)
        check_write(path)
    check_output_folder(path)
    if os.path.lexists(path):
        raise FileExistsError('The destination already exists. Choose a new folder.')
    parent = path.parent
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise PermissionError('Choose a writable parent folder.')
    info = parent.stat()
    return path, (info.st_dev, info.st_ino)


def _space(parent, required):
    if shutil.disk_usage(parent).free < required + OUTPUT_RESERVE_BYTES:
        raise ValueError('The destination needs room for all photos and proxies plus 5 GiB of free space.')


def _check_source_folders(references, check_read):
    folders = {Path(ref.directory) for ref in references}
    for folder in folders:
        if check_read:
            check_read(folder)
        if not direct_cache_path(folder):
            raise ValueError('Choose original photo folders without symbolic links or parent references.')
    return folders


def _can_sweep(parent, folders):
    # A user can choose photos from an interrupted transfer as their recovery source.
    for folder in folders:
        path = folder.absolute()
        if path.is_relative_to(parent):
            parts = path.relative_to(parent).parts
            if parts and parts[0].startswith(_SCRATCH_PREFIX):
                return False
    return True


def review_package(project, sequences, destination, *, portable=True, proxy_roots=(), quality='medium',
                   cancelled=None, check_read=None, check_write=None):
    """Inspect every original and reject stale identities or incomplete proxies before any copying."""
    _check(cancelled)
    if type(portable) is not bool or quality not in ('low', 'medium', 'high'):
        raise ValueError('Choose a valid package mode and proxy quality.')
    destination, parent_id = _destination(destination, check_write)
    roots = tuple(Path(root) for root in proxy_roots)
    if check_read:
        for root in roots:
            check_read(root)
    available = {SequenceRef.of(sequence): sequence for sequence in sequences}
    mapping = _mapping(project)
    _check_source_folders(mapping, check_read)
    rebased = _rebase(clear_destinations(project), mapping, None if portable else destination)
    if portable:
        data = dict(portable_version=PORTABLE_VERSION, project=project_payload(rebased), proxies=quality if roots else '')
        contents = json.dumps(data, indent=2, allow_nan=False)
    else:
        contents = serialized_project_text(rebased)
    photos, bundles, unique = [], [], set()
    required = len(contents.encode()) + 8192 + (4096 if roots else 0)
    for clip in project.clips:
        ref = clip.reference
        if ref.instance_id:
            continue
        _check(cancelled)
        sequence = available.get(ref)
        if sequence is None or sequence.frame_count != len(clip.source.frames):
            raise ValueError(f'Locate all original photos before copying. Unavailable sequence {ref.prefix}.')
        if check_write:
            check_write(destination / mapping[ref])
        required += 4096
        samples = dict(clip.source.samples)
        for frame, (filename, size) in zip(sequence.frames, clip.source.frames):
            _check(cancelled)
            source = Path(ref.directory) / filename
            name = mapping[ref] + '/' + filename
            if frame != source:
                raise ValueError('The selected photos differ from the recorded sequence. Reopen or relink first.')
            if check_read:
                check_read(source)
            if check_write:
                check_write(destination / name)
            if source.is_symlink() or not source.is_file() or not os.access(source, os.R_OK):
                raise ValueError(f'Locate a readable original photo without symbolic links. {source}')
            stamp = _stamp(source, check_read)
            sample = samples.get(filename)
            if not size or stamp[2] != size or sample and _digest(source, stamp, cancelled, check_read) != sample:
                raise ValueError(f'A recorded photo has changed. Review it before copying. {source}')
            required += 4096
            if stamp not in unique:
                required += size
                unique.add(stamp)
            photos.append(_Photo(source, name, stamp, sample))
        if roots:
            from .proxy_bundle import review_proxy_bundle
            if check_write:
                check_write(destination / 'Proxies' / f'{clip.id}.ptmproxies')
            record = review_proxy_bundle(roots, sequence, quality, check_path=check_read, cancelled=cancelled)
            required += record[0] + 4096
            bundles.append((sequence, clip, record))
    if check_write:
        check_write(destination / DOCUMENT_NAME)
    _check(cancelled)
    if _destination(destination, check_write)[1] != parent_id:
        raise ValueError('The destination folder changed during review.')
    _space(destination.parent, required)
    with TemporaryDirectory(prefix='.timelapse-check-', dir=destination.parent) as probe:
        if len(unique) < len(photos):
            # The space estimate counts shared photo data once. Test the destination drive only.
            first = Path(probe) / 'photo'
            first.touch(exist_ok=False)
            try:
                os.link(first, first.with_name('duplicate'), follow_symlinks=False)
            except OSError as error:
                raise ValueError('These photos share data. Choose a destination that supports hard links.') from error
    plan = PackagePlan(destination, parent_id, portable, project, contents, tuple(photos), tuple(bundles), roots,
                       quality, required, len(unique), '')
    return replace(plan, token=plan._fingerprint())


def _check_source(photo, check_read):
    if photo.source.is_symlink() or _stamp(photo.source, check_read) != photo.stamp:
        raise ValueError(f'An original changed after review. Review again. {photo.source}')


def _copy_verified(photo, target, cancelled, check_read):
    """Bound memory, verify the opened inode and read back every completed copy."""
    digest = hashlib.sha256()
    fd = os.open(photo.source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as original:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns) != photo.stamp:
            raise ValueError('Source identity changed while opening a photo.')
        with target.open('xb') as copy:
            remaining = info.st_size
            while remaining:
                _check(cancelled)
                block = original.read(min(remaining, 1024**2))
                if not block:
                    raise ValueError('A photo was truncated while copying.')
                copy.write(block)
                digest.update(block)
                remaining -= len(block)
            copy.flush()
            os.utime(copy.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
            os.fsync(copy.fileno())
    _check_source(photo, check_read)
    signature = digest.hexdigest()
    if (photo.sample and photo.sample != signature) or _digest(target, _stamp(target, None), cancelled, None) != signature:
        raise ValueError('A copied photo failed verification. The project was not published.')
    return signature


def _copy_identity(target):
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('A staged file changed during copying.')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _staged_folder(folder, identity):
    """Keep the next write on the private directory we created, even across callbacks."""
    try:
        descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (FileNotFoundError, NotADirectoryError):
        raise ValueError('A package folder changed during copying.') from None
    try:
        if not os.path.samestat(os.fstat(descriptor), identity):
            raise ValueError('A package folder changed during copying.')
        yield Path(f'/proc/self/fd/{descriptor}')
    finally:
        os.close(descriptor)


def _create_folder(folder, folders, mode=0o777):
    with _staged_folder(folder.parent, folders[folder.parent]) as pinned:
        child = pinned / folder.name
        child.mkdir(mode=mode)
        folders[folder] = child.lstat()


def _check_folder(folder, identity, count, cancelled):
    with _staged_folder(folder, identity) as pinned:
        _sync_directory(pinned)
        with os.scandir(pinned) as entries:
            for _ in entries:
                _check(cancelled)
                count -= 1
                if count < 0:
                    raise ValueError('An unexpected file appeared in the package.')
        if count:
            raise ValueError('A file disappeared from the package.')


def publish_package(plan, *, cancelled=None, progress=None, check_read=None, check_write=None):
    """Publish a complete folder using one no-replace rename. Cancellation never touches the originals."""
    _check(cancelled)
    if not isinstance(plan, PackagePlan) or plan.token != plan._fingerprint():
        raise ValueError('Review the package before copying.')
    names = {clip.id: clip.reference for clip in plan.project.clips if not clip.reference.instance_id}
    sources = _check_source_folders(names.values(), check_read)
    for photo in plan.photos:
        parts = photo.name.split('/')
        if (len(parts) != 3 or parts[0] != 'Media' or parts[1] not in names or parts[2] in ('', '.', '..')
                or parts[2] != photo.source.name or photo.source.parent != Path(names[parts[1]].directory)):
            raise ValueError('Package media paths must stay inside their recorded folders.')
    destination, parent_id = _destination(plan.destination, check_write)
    if parent_id != plan.parent_id:
        raise ValueError('The destination folder changed after review.')
    _space(destination.parent, plan.required)
    descriptor = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    published = False
    try:
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != plan.parent_id:
            raise ValueError('The destination folder changed after review.')
        # A reviewed photo may since have been moved into an interrupted transfer.
        for photo in plan.photos:
            _check(cancelled)
            _check_source(photo, check_read)
        _check(cancelled)
        recoverable = _can_sweep(destination.parent, (*sources, *plan.roots))
        folders = {}

        def cleanup_safe(directory):
            return only_created_folders(directory, {(item.st_dev, item.st_ino) for item in folders.values()})

        with scratch_directory(f'/proc/self/fd/{descriptor}', _SCRATCH_PREFIX,
                               recoverable=recoverable, cleanup_safe=cleanup_safe) as directory:
            folders[directory] = directory.lstat()
            stage = directory / 'package'
            _create_folder(stage, folders, mode=0o700)
            photos = stage / 'Media'
            _create_folder(photos, folders)
            copied, subfolders, bundles = {}, {}, {}
            remaining = plan.required
            for index, photo in enumerate(plan.photos, 1):
                _check(cancelled)
                _check_source(photo, check_read)
                if check_write:
                    check_write(destination / photo.name)
                target = stage / photo.name
                if target.parent not in subfolders:
                    _create_folder(target.parent, folders)
                    subfolders[target.parent] = 0
                    remaining -= 4096
                subfolders[target.parent] += 1
                with _staged_folder(target.parent, folders[target.parent]) as pinned:
                    output = pinned / target.name
                    if photo.stamp in copied:
                        previous, stamp = copied[photo.stamp]
                        if _copy_identity(previous) != stamp:
                            raise ValueError('A verified copy changed before it could be shared.')
                        os.link(previous, output, follow_symlinks=False)
                    else:
                        _space(pinned, remaining)
                        _copy_verified(photo, output, cancelled, check_read)
                        remaining -= photo.stamp[2]
                    # Creating a link inside the package advances the shared inode's ctime.
                    copied[photo.stamp] = target, _copy_identity(output)
                    remaining -= 4096
                if progress:
                    progress('Copying and verifying photos', index, len(plan.photos))
            if plan.bundles:
                from .proxy_bundle import export_proxy_bundle
                proxies = stage / 'Proxies'
                _create_folder(proxies, folders)
                for sequence, clip, record in plan.bundles:
                    _check(cancelled)
                    _space(stage, remaining)
                    filename = f'{clip.id}.ptmproxies'
                    if check_write:
                        check_write(destination / 'Proxies' / filename)
                    with _staged_folder(proxies, folders[proxies]) as pinned:
                        size = export_proxy_bundle(plan.roots, sequence, plan.quality, pinned / filename,
                                                   source=clip.source, cancelled=cancelled, progress=progress,
                                                   check_path=check_read, reviewed=record)
                        bundles[proxies / filename] = _copy_identity(pinned / filename)
                    remaining -= size + 4096
            _check(cancelled)
            _space(stage, remaining)
            if check_write:
                check_write(destination / DOCUMENT_NAME)
            with _staged_folder(stage, folders[stage]) as pinned:
                path = pinned / DOCUMENT_NAME
                try:
                    atomic_write_text(path, plan.document, overwrite=False)
                except PublishedFileError as error:
                    raise OSError(error.errno, 'Could not sync the private project. The package was not published.') from error
                document = _copy_identity(path)
                if _digest(path, document, cancelled, None) != hashlib.sha256(plan.document.encode()).hexdigest():
                    raise ValueError('The copied project failed verification.')
            # Finish permission callbacks before verifying the tree that will be published.
            _check_source_folders(names.values(), check_read)
            for photo in plan.photos:
                _check(cancelled)
                _check_source(photo, check_read)
            if _destination(destination, check_write)[1] != parent_id:
                raise ValueError('The destination folder changed during copying.')
            _check_folder(stage, folders[stage], 3 if bundles else 2, cancelled)
            _check_folder(photos, folders[photos], len(subfolders), cancelled)
            for folder, count in subfolders.items():
                _check_folder(folder, folders[folder], count, cancelled)
            if bundles:
                _check_folder(proxies, folders[proxies], len(bundles), cancelled)
                for target, stamp in bundles.items():
                    _check(cancelled)
                    if _copy_identity(target) != stamp:
                        raise ValueError('A verified proxy bundle changed before publication.')
            for photo in plan.photos:
                _check(cancelled)
                if _copy_identity(stage / photo.name) != copied[photo.stamp][1]:
                    raise ValueError('A verified photo changed before publication.')
            if _copy_identity(stage / DOCUMENT_NAME) != document:
                raise ValueError('The copied project changed before publication.')
            _check(cancelled)
            if (not os.path.samestat(destination.parent.lstat(), info)
                    or any(not os.path.samestat(path.lstat(), identity) for path, identity in folders.items())):
                raise ValueError('A package folder changed during copying.')
            if not _rename_noreplace(directory.name + '/package', destination.name, descriptor):
                raise OSError('This filesystem cannot publish a new package safely.')
            published = True
            os.fsync(descriptor)
    except OSError as error:
        if published:
            raise PublishedFileError(error.errno, 'Package published, but final sync or cleanup failed. Verify the copy.',
                                     str(destination)) from error
        raise
    finally:
        os.close(descriptor)
    return destination / DOCUMENT_NAME
