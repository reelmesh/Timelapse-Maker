"""Resolve user-selected cache drives without treating a media folder as disposable."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import uuid

from . import APP_ID
from ._scratch import inside_scratch
from ._storage import _sync_directory, publish_file


_NAMESPACE = ".timelapse-maker-cache"
_MARK = b"Timelapse Maker cache v1\n"


def parse_cache_roots(value: str) -> tuple[Path, ...]:
    """Validate preferences without probing slow or disconnected drives on the GTK thread."""
    if not isinstance(value, str) or "\0" in value or len(value) > 32768:
        raise ValueError("Cache folders must be a list of absolute paths, one per line.")
    folders = []
    for line in value.splitlines():
        if not line.strip():
            continue
        folder = Path(line.strip())
        if not folder.is_absolute() or ".." in folder.parts or _NAMESPACE in folder.parts:
            raise ValueError("Choose absolute cache folders without parent references or nested caches.")
        if folder not in folders:
            folders.append(folder)
            if len(folders) > 8:
                raise ValueError("Choose up to eight cache folders.")
    return tuple(folders)


def cache_locations(local_root, settings):
    """Candidate roots in preference order. The application's own folder is the fallback."""
    local = Path(local_root)
    configured = parse_cache_roots(settings.get("cache-roots", ""))
    return tuple(base / _NAMESPACE / local.name for base in configured) + (local,)


def locations(root):
    """Older callers supply a single folder."""
    if isinstance(root, (str, os.PathLike)):
        return (Path(root),)
    paths = tuple(map(Path, root))
    if not paths:
        raise ValueError("A local cache folder is required.")
    return paths


def _directory(path):
    return stat.S_ISDIR(path.lstat().st_mode)


def direct_cache_path(path):
    """Worker-only. Reject redirected ancestors as well as a symbolic link at the leaf."""
    try:
        path = Path(path).absolute()
        return '..' not in path.parts and path.resolve() == path
    except (OSError, RuntimeError):
        return False


@contextmanager
def _pinned_descriptor(path):
    path = Path(path).absolute()
    if not direct_cache_path(path):
        raise OSError('Choose a cache folder without symbolic links.')
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if not direct_cache_path(path) or not os.path.samestat(os.fstat(fd), path.lstat()):
            raise OSError('Cache folder changed during transfer.')
        yield fd
    finally:
        os.close(fd)


@contextmanager
def pinned_folder(path):
    """Keep cleanup and publication on the checked directory even if an ancestor moves."""
    with _pinned_descriptor(path) as fd:
        yield Path(f'/proc/self/fd/{fd}')


def detach_local_cache(path):
    """Rename a local cache now. Return a cleanup callback for the worker, or None if absent."""
    from ._scratch import _remove_directory

    path = Path(path).absolute()
    if path.parts[-2:] != ('timelapse-maker', 'previews') and path.parts[-3:] != ('timelapse-maker', 'renders', 'recipes'):
        raise OSError('Unrecognized preview or effects cache folder.')
    old = path.with_name(f'{path.name}.clearing-{uuid.uuid4().hex}')
    try:
        with _pinned_descriptor(path.parent) as parent, _pinned_descriptor(path) as child:
            owner, contents = os.fstat(parent), os.fstat(child)
            if not os.path.samestat(contents, os.stat(path.name, dir_fd=parent, follow_symlinks=False)):
                raise OSError('Cache folder changed before cleanup.')
            publish_file(path.name, old.name, overwrite=False, directory_fd=parent)
    except FileNotFoundError:
        return None

    def remove():
        # A fresh preview may already exist. Never traverse a replacement at either path.
        with _pinned_descriptor(old.parent) as parent, _pinned_descriptor(old) as child:
            if not (os.path.samestat(owner, os.fstat(parent)) and os.path.samestat(contents, os.fstat(child))):
                raise OSError('Cache folder changed during cleanup.')
            _remove_directory(parent, old.name, child)

    return remove


def _owned_namespace(namespace, *, pinned=False):
    marker = namespace / ".owner"
    try:
        if not pinned and not _directory(namespace):
            return False
        info = marker.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        fd = os.open(marker, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, 'rb') as handle:
        return os.path.samestat(info, os.fstat(fd)) and handle.read(len(_MARK) + 1) == _MARK


def _local_cache_alias(folder, expected):
    if str(folder).casefold() != str(expected).casefold():
        return False
    # Case alone cannot distinguish folders on removable storage. Compare
    # existing inodes and reserve ambiguous spellings of a cache yet to be made.
    while folder != expected:
        try:
            return folder.samefile(expected)
        except FileNotFoundError:
            if folder.exists() or expected.exists():
                return False
            folder, expected = folder.parent, expected.parent
    return True


def check_output_folder(directory):
    """Keep durable files outside disposable trees. The caller resolves the output parent."""
    if inside_scratch(directory):
        raise ValueError("Choose an output folder outside temporary Timelapse Maker files.")
    parts = {part.casefold() for part in directory.parts}
    if "timelapse-maker" in parts:
        home = Path.home()
        # A host CLI and the Flatpak can see each other's default cache folders.
        roots = {Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache"),
                 home / ".cache", home / ".var/app" / APP_ID / "cache"}
        for folder in (directory, *directory.parents):
            if (folder.name.casefold() == "timelapse-maker"
                    and any(_local_cache_alias(folder, root.resolve() / "timelapse-maker") for root in roots)):
                raise ValueError("Choose an output folder outside the Timelapse Maker cache.")
    if _NAMESPACE in parts:
        for folder in (directory, *directory.parents):
            if folder.name.casefold() == _NAMESPACE and _owned_namespace(folder):
                raise ValueError("Choose an output folder outside the Timelapse Maker cache.")


def _drive_claim(base):
    """Remember the selected path across restarts, separately from disposable cache data."""
    state = os.environ.get('XDG_STATE_HOME')
    root = Path(state) if state and Path(state).is_absolute() else Path.home() / '.local/state'
    private = root / APP_ID / 'cache-drives'
    if not direct_cache_path(private):
        raise OSError('Cache drive state cannot use symbolic links.')
    return private / hashlib.sha256(os.fsencode(base)).hexdigest()


def _registered(claim):
    try:
        parent = claim.parent.stat()
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid()
                or stat.S_IMODE(parent.st_mode) != 0o700):
            raise OSError('Cache drive state must be a private folder.')
        entry = claim.lstat()
    except FileNotFoundError:
        # A first-use probe must not create state just to report availability.
        existing = next(folder for folder in claim.parents if folder.exists())
        if not os.access(existing, os.W_OK | os.X_OK):
            raise PermissionError('Cannot record a new cache drive.')
        return False
    if (not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.getuid() or entry.st_nlink != 1
            or stat.S_IMODE(entry.st_mode) != 0o600 or entry.st_size):
        raise OSError('Unexpected cache drive state.')
    return True


def _initialize_namespace(namespace):
    with pinned_folder(namespace.parent) as base:
        target = base / _NAMESPACE
        try:
            target.mkdir(mode=0o700)
        except FileExistsError:
            return _owned_namespace(target)
        with pinned_folder(namespace) as created:
            if not os.path.samestat(created.stat(), target.lstat()):
                raise OSError('Cache drive changed during setup.')
            with (created / '.owner').open('xb') as handle:
                handle.write(_MARK)
            return _owned_namespace(created, pinned=True)


def _register_drive(namespace):
    claim = _drive_claim(namespace.parent)
    if _registered(claim):
        return  # A bare folder here may be the mount point of a disconnected drive.
    claim.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with pinned_folder(claim.parent) as private:
        claim = private / claim.name
        if _registered(claim):
            return
        # Reserve the private record before touching the drive. Publish only after
        # verifying either our new namespace or an existing installation's marker.
        with TemporaryDirectory(dir=private) as scratch:
            pending = Path(scratch) / 'claim'
            pending.touch(mode=0o600, exist_ok=False)
            if not _initialize_namespace(namespace):
                return
            try:
                publish_file(pending, claim, overwrite=False)
            except FileExistsError:
                if not _registered(claim):
                    raise
            _sync_directory(private)


def _external(folder, create):
    """Claim only a new namespace on an existing drive. Never recreate a lost mount point."""
    namespace = folder.parent
    if namespace.name != _NAMESPACE or not _directory(namespace.parent):
        return False
    if create:
        _register_drive(namespace)
    if not _owned_namespace(namespace):
        return False
    if create:
        with pinned_folder(namespace) as claimed:
            if not _owned_namespace(claimed, pinned=True):
                return False
            (claimed / folder.name).mkdir(mode=0o700, exist_ok=True)
    return _directory(folder)


def check_cache_drive(root):
    """Recheck a previously selected location before reading, publishing or deleting."""
    if root.parent.name == _NAMESPACE and not _owned_namespace(root.parent):
        raise OSError('The cache drive is missing or its ownership marker changed.')


def cache_drive_ready(root):
    """Worker-only, non-creating check. A new writable drive has no namespace yet."""
    try:
        if not direct_cache_path(root):
            return False
        base = root.parent.parent
        registered = _registered(_drive_claim(base))
        if not os.path.lexists(root.parent):
            return not registered and _directory(base) and os.access(base, os.W_OK)
        check_cache_drive(root)
        target = root if os.path.lexists(root) else root.parent
        return _directory(target) and os.access(target, os.W_OK)
    except OSError:
        return False


def available_locations(root, *, create=False):
    """Run on a worker. Ignore absent, redirected, unmarked or duplicate directories."""
    paths, seen, available = locations(root), set(), []
    for index, folder in enumerate(paths):
        try:
            if not direct_cache_path(folder):
                continue
            if index < len(paths) - 1:
                if not _external(folder, create):
                    continue
            elif create:
                folder.mkdir(parents=True, exist_ok=True)
            info = folder.lstat()
            identity = info.st_dev, info.st_ino
            if not stat.S_ISDIR(info.st_mode) or identity in seen or not direct_cache_path(folder):
                continue
            available.append(folder)
            seen.add(identity)
        except OSError:
            continue
    return tuple(available)
