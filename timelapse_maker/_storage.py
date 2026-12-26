from __future__ import annotations

import os
import ctypes
import errno
import shutil
import stat
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory


def _rename_noreplace(source, destination, directory_fd=None):
    if not sys.platform.startswith("linux"):
        return False
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if rename is None:
        return False
    paths = (os.fsencode(source), os.fsencode(destination))
    if any(b"\0" in path for path in paths):
        raise ValueError("embedded null byte")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    directory = -100 if directory_fd is None else directory_fd  # AT_FDCWD
    if rename(directory, paths[0], directory, paths[1], 1) == 0:  # RENAME_NOREPLACE
        return True
    error = ctypes.get_errno()
    if error in (errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP):
        return False
    raise OSError(error, os.strerror(error), str(destination))


def publish_file(temporary, destination, *, overwrite, directory_fd=None):
    """Atomically publish a complete file. An optional parent descriptor anchors both relative paths."""
    relative = {}
    if directory_fd is not None:
        for path in (Path(temporary), Path(destination)):
            if path.is_absolute() or '..' in path.parts:
                raise ValueError("Anchored publication requires paths relative to the reviewed folder.")
        relative = dict(src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    if overwrite:
        os.replace(temporary, destination, **relative)
    elif os.name == "nt":
        os.rename(temporary, destination, **relative)  # Windows rename refuses an existing target.
    elif not _rename_noreplace(temporary, destination, directory_fd):
        # Older kernels/filesystems may support atomic links but not no-replace rename.
        os.link(temporary, destination, **relative)
        os.unlink(temporary, dir_fd=directory_fd)


def atomic_write_text(path: Path | str, text: str, *, overwrite: bool = True) -> None:
    _atomic_write(path, text, overwrite=overwrite)


def atomic_write_bytes(path: Path | str, data: bytes, *, overwrite: bool = True) -> None:
    _atomic_write(path, data, overwrite=overwrite)


class PublishedFileError(OSError):
    """The new contents are visible, but their crash durability is unconfirmed."""


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _atomic_write(path, data, *, overwrite):
    path = Path(path)
    mode = None
    try:
        if overwrite:
            mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        pass
    with TemporaryDirectory(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp") as scratch:
        temporary = Path(scratch) / "contents"
        # A private directory protects the staged file while the kernel applies umask.
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        with os.fdopen(descriptor, "w" if isinstance(data, str) else "wb",
                       encoding="utf-8" if isinstance(data, str) else None) as handle:
            handle.write(data)
            handle.flush()
            if mode is not None:
                os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        publish_file(temporary, path, overwrite=overwrite)
        try:
            _sync_directory(path.parent)
        except OSError as error:
            raise PublishedFileError(
                error.errno,
                "File was published, but directory sync failed; crash durability is unconfirmed. "
                "Do not blindly retry or replace it: " + str(error), str(path)
            ) from error


OUTPUT_RESERVE_BYTES = 5 * 1024**3


def check_output_storage(directory):
    """Check present write access and reserve, without estimating encoded size."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(directory).free < OUTPUT_RESERVE_BYTES:
        raise ValueError("Output storage requires at least 5 GiB free before processing; final encoded size is not reserved.")
    with TemporaryDirectory(prefix=".ptm-write-check-", dir=directory) as scratch:
        with NamedTemporaryFile(dir=scratch, delete=False) as probe:
            probe.write(b"PTM")
            probe.flush()
            os.fsync(probe.fileno())
        publish_file(probe.name, Path(scratch) / "published", overwrite=False)
