"""Reusable native measurements only. Fitted curves and transforms remain private to a job."""
from contextlib import contextmanager, suppress
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat

from ._storage import atomic_write_bytes
from .cache_storage import _pinned_descriptor, direct_cache_path
from .resources import disk_budgets


_VERSION = 1  # bump on changes to native input, colour handling or measurement algorithms
_LIMIT = 16 * 1024**2
_CAP = 256 * 1024**2
_NAME = re.compile(r'[0-9a-f]{64}\.ptmanalysis')


def analysis_path(root, signature, command, outputs):
    """Source revision covers the contiguous trimmed domain. Framing and smoothing are downstream."""
    if not root or not any(mode in command for mode in ('--analyze-motion', '--analyze-luminance')):
        return None
    area = [str(command[command.index('--crop-' + field) + 1]) for field in ('x', 'y', 'width', 'height')]
    if '--exposure-references' in command:
        area.append(str(command[command.index('--exposure-references') + 1]))
    if '--motion-features' in command:
        area.append(str(command[command.index('--motion-features') + 1]))
    formats = [(magic.hex(), stride) for _, magic, stride in outputs]
    key = json.dumps([_VERSION, signature, area, formats]).encode()
    return Path(root) / (hashlib.sha256(key).hexdigest() + '.ptmanalysis')


@contextmanager
def _lock(root, mode):
    """Keep reads, eviction and publication on the inode that holds the lock."""
    with _pinned_descriptor(root) as fd:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield Path(f'/proc/self/fd/{fd}')


def restore(path, outputs, count, header):
    """Copy the measured rows to fresh job scratch before releasing the read lock."""
    sizes = [header.size + count * stride for _, _, stride in outputs]
    if path is None or not _NAME.fullmatch(path.name) or sum(sizes) > _LIMIT:
        return False
    written = []
    try:
        with _lock(path.parent, fcntl.LOCK_SH) as root:
            path = root / path.name
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, 'rb') as handle:
                status = os.fstat(fd)
                if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1 or status.st_size != sum(sizes) + 32:
                    return False
                digest, payload = handle.read(32), handle.read(sum(sizes))
            if len(payload) != sum(sizes) or hashlib.sha256(path.name.encode() + payload).digest() != digest:
                return False
            offset = 0
            for (_, magic, stride), size in zip(outputs, sizes):
                if header.unpack_from(payload, offset) != (magic, count, stride):
                    return False
                offset += size
            offset = 0
            for (target, _, _), size in zip(outputs, sizes):
                with Path(target).open('xb') as handle:
                    written.append((Path(target), os.fstat(handle.fileno())))
                    handle.write(memoryview(payload)[offset:offset + size])
                offset += size
            with suppress(OSError):
                if os.path.samestat(status, path.lstat()):
                    os.utime(path, follow_symlinks=False)
            return True
    except OSError:
        for target, original in written:
            with suppress(OSError):
                if os.path.samestat(original, target.lstat()):
                    target.unlink()
        return False


def store(path, outputs):
    """An unavailable or busy cache never fails a successful analysis."""
    if path is None or not _NAME.fullmatch(path.name) or not direct_cache_path(path.parent):
        return
    try:
        size = 32 + sum(Path(target).stat().st_size for target, _, _ in outputs)
        if size > _LIMIT + 32:
            return
        root = path.parent
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        with _lock(root, fcntl.LOCK_EX) as root:
            path = root / path.name
            if os.path.lexists(path):
                current = path.lstat()
                if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                    return
            volume = shutil.disk_usage(root)
            if disk_budgets(volume.free, volume.total)[1] < size:
                return
            entries = []
            with os.scandir(root) as files:
                for entry in files:
                    if _NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False) and entry.name != path.name:
                        info = entry.stat(follow_symlinks=False)
                        if info.st_nlink == 1:
                            entries.append((info.st_mtime_ns, info.st_size, entry.path))
            used = sum(item[1] for item in entries)
            for _, length, old in sorted(entries):
                if used + size <= _CAP:
                    break
                Path(old).unlink(missing_ok=True)
                used -= length
            payload = b''.join(Path(target).read_bytes() for target, _, _ in outputs)
            atomic_write_bytes(path, hashlib.sha256(path.name.encode() + payload).digest() + payload)
    except OSError:
        return
