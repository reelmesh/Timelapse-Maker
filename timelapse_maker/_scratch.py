"""Leased export scratch; reclaim only marked, idle directories on the next job."""
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import os
from pathlib import Path
import shutil
import stat
import uuid

from ._storage import publish_file

_MARKER = '.ptm-scratch-lease'
_MAGIC = b'PyTimelapseMaker scratch v1\n'
_LEASES = ContextVar('scratch_leases', default=())
_STAGED = ContextVar('staged_output', default=None)
_PREFIXES = ('.ptm-job-', 'combined-', '.timelapse-copy-')


@contextmanager
def staged_output(directory):
    """A nested delivery can write to one private folder under its enclosing job's lease."""
    leases = scratch_fds()
    if not leases:
        raise ValueError('Missing delivery staging lease.')
    if directory.resolve(strict=True) != directory:
        raise ValueError('The delivery staging folder changed.')
    token = _STAGED.set((directory, directory.lstat(), os.fstat(leases[-1])))
    try:
        yield
    finally:
        _STAGED.reset(token)


def inside_scratch(directory):
    """Names alone cannot distinguish a temporary tree from a user's folder."""
    staged = _STAGED.get()
    expected = staged if staged and directory == staged[0] else None
    for folder in (directory, *directory.parents):
        if not folder.name.casefold().startswith(_PREFIXES):
            continue
        marker = folder / _MARKER
        try:
            if not stat.S_ISREG(marker.lstat().st_mode):
                continue
            fd = os.open(marker, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        with os.fdopen(fd, 'rb') as handle:
            if handle.read(len(_MAGIC) + 1) == _MAGIC:
                if (expected and os.path.samestat(directory.lstat(), expected[1])
                        and os.path.samestat(os.fstat(fd), expected[2])):
                    expected = None
                else:
                    return True
    # A missing or replaced marker cannot turn a temporary job into a durable destination.
    return expected is not None


def check_input_folder(path):
    if inside_scratch(path.parent) or inside_scratch(path.resolve().parent):
        raise ValueError('Move the recovered source out of the temporary delivery folder before exporting.')


def scratch_fds():
    """Keep worker-owned files leased even if the supervising Python process dies."""
    return _LEASES.get()


def _owned(info, kind):
    return kind(info.st_mode) and info.st_uid == os.getuid()


def _entries(directory):
    # Btrfs directory handles opened before child creation need rewind to refresh their view.
    os.lseek(directory, 0, os.SEEK_SET)
    return os.listdir(directory)


def only_created_folders(directory, owned=()):
    """A real folder moved into the transfer must survive cancellation and later sweeps."""
    with os.scandir(f'/proc/self/fd/{directory}') as entries:
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False):
                continue
            child = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                info = os.fstat(child)
                if (info.st_dev, info.st_ino) not in owned or not only_created_folders(child, owned):
                    return False
            finally:
                os.close(child)
    return True


def _remove_directory(parent, name, directory):
    # Traverse the verified inode, never a replacement installed at its former path.
    for child in sorted(_entries(directory), key=lambda child: child == _MARKER):
        try:
            info = os.stat(child, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                shutil.rmtree(child, dir_fd=directory)
            else:
                os.unlink(child, dir_fd=directory)
        except FileNotFoundError:
            pass
    try:
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        original = os.fstat(directory)
        if (current.st_dev, current.st_ino) == (original.st_dev, original.st_ino):
            # shortcut: same-UID swaps can remove an empty replacement; use inode-bound unlink if supported.
            os.rmdir(name, dir_fd=parent)
    except FileNotFoundError:
        pass


def _sweep(parent, prefix, sources=()):
    for name in _entries(parent):
        if not name.startswith(prefix):
            continue
        directory = lease = None
        try:
            directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            if not _owned(os.fstat(directory), stat.S_ISDIR):
                continue
            lease = os.open(_MARKER, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            info = os.fstat(lease)
            if not _owned(info, stat.S_ISREG) or info.st_nlink != 1 or info.st_size != len(_MAGIC):
                continue
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.read(lease, len(_MAGIC) + 1) != _MAGIC:
                continue
            # Only inspect every input when an idle job would actually be reclaimed.
            try:
                for path in sources:
                    check_input_folder(path)
            except OSError as error:
                raise ValueError('Cannot check the delivery inputs before temporary file cleanup.') from error
            sources = ()
            _remove_directory(parent, name, directory)
        except OSError:
            # Unmarked, busy, replaced or inaccessible entries are never cleanup candidates.
            continue
        finally:
            if lease is not None:
                os.close(lease)
            if directory is not None:
                os.close(directory)


def _lease_current(parent, name, directory, lease):
    """Keep a replaced marker and its contents out of subsequent recovery sweeps."""
    try:
        marker = os.stat(_MARKER, dir_fd=directory, follow_symlinks=False)
        if os.path.samestat(marker, os.fstat(lease)):
            return True
        if os.path.samestat(os.stat(name, dir_fd=parent, follow_symlinks=False), os.fstat(directory)):
            publish_file(name, '.ptm-preserved-' + uuid.uuid4().hex, overwrite=False, directory_fd=parent)
    except FileNotFoundError:
        pass
    return False


@contextmanager
def scratch_directory(root, prefix, *, name=None, recoverable=True, cleanup_safe=None, sources=()):
    if prefix not in _PREFIXES:
        raise ValueError('Unknown scratch directory kind')
    name = name or prefix + uuid.uuid4().hex
    if not name.startswith(prefix) or Path(name).name != name:
        raise ValueError('Invalid scratch directory name')
    root = Path(root)
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    directory = lease = None
    token = None
    try:
        # Lock the parent inode: sweep cannot see a new folder before its lease is held.
        fcntl.flock(parent, fcntl.LOCK_EX)
        if recoverable:
            _sweep(parent, prefix, sources)
        os.mkdir(name, mode=0o700, dir_fd=parent)
        directory = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        if recoverable:
            lease = os.open(_MARKER, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                            0o600, dir_fd=directory)
            fcntl.flock(lease, fcntl.LOCK_EX)
            os.write(lease, _MAGIC)
        fcntl.flock(parent, fcntl.LOCK_UN)
        if lease is not None:
            token = _LEASES.set((*scratch_fds(), lease))
        yield root / name
    finally:
        if token is not None:
            _LEASES.reset(token)
        try:
            if directory is not None:
                safe = False
                try:
                    current = lease is None or _lease_current(parent, name, directory, lease)
                    # The native worker removes its temporary subfolders. A left-over tree needs an owner.
                    safe = current and (cleanup_safe or only_created_folders)(directory)
                except OSError:
                    pass
                finally:
                    if not safe and lease is not None:
                        # A replaced child must survive future sweeps as well as this one.
                        os.ftruncate(lease, 0)
                if safe:
                    _remove_directory(parent, name, directory)
        finally:
            if lease is not None:
                os.close(lease)
            if directory is not None:
                os.close(directory)
            os.close(parent)
