"""Leased export scratch; reclaim only marked, idle directories on the next job."""
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import os
from pathlib import Path
import shutil
import stat
import uuid

_MARKER = '.ptm-scratch-lease'
_MAGIC = b'PyTimelapseMaker scratch v1\n'
_LEASES = ContextVar('scratch_leases', default=())


def scratch_fds():
    """Keep worker-owned files leased even if the supervising Python process dies."""
    return _LEASES.get()


def _owned(info, kind):
    return kind(info.st_mode) and info.st_uid == os.getuid()


def _entries(directory):
    # Btrfs directory handles opened before child creation need rewind to refresh their view.
    os.lseek(directory, 0, os.SEEK_SET)
    return os.listdir(directory)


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


def _sweep(parent, prefix):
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
            _remove_directory(parent, name, directory)
        except OSError:
            # Unmarked, busy, replaced or inaccessible entries are never cleanup candidates.
            continue
        finally:
            if lease is not None:
                os.close(lease)
            if directory is not None:
                os.close(directory)


@contextmanager
def scratch_directory(root, prefix, *, name=None, recoverable=True):
    if prefix not in {'.ptm-job-', 'combined-'}:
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
            _sweep(parent, prefix)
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
                _remove_directory(parent, name, directory)
        finally:
            if lease is not None:
                os.close(lease)
            if directory is not None:
                os.close(directory)
            os.close(parent)
