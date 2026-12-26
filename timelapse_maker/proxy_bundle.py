"""Transfer a complete plain proxy. The bundle contains no paths and never substitutes for the photos."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import tempfile

from . import scrub_cache as cache
from ._storage import OUTPUT_RESERVE_BYTES, _rename_noreplace, publish_file
from .cache_storage import available_locations, direct_cache_path, locations, pinned_folder
from .playback import _chunk_bounds
from .relink import _check, _digest, _stamp


_MAGIC = b'PTMBND01'
# format, pipeline, colour, quality, count, source pair, raster pair, plan pair, original content
_HEADER = struct.Struct('<8sII16s8I32s')
_LENGTH = struct.Struct('<Q')


def _originals(sequence, source, cancelled, progress, check_path=None):
    """Hash every original in order, independently of its mount point or file timestamps."""
    if source is None or len(source.frames) != sequence.frame_count:
        raise ValueError('A recorded source manifest is required for portable proxies.')
    samples, digest = dict(source.samples), hashlib.sha256()
    for index, (path, (name, size)) in enumerate(zip(sequence.frames, source.frames), 1):
        _check(cancelled)
        stamp = _stamp(path, check_path)
        if path.name != name or stamp[2] != size:
            raise ValueError('The photos do not match the recorded source manifest.')
        value = _digest(path, stamp, cancelled, check_path)
        if name in samples and samples[name] != value:
            raise ValueError('A photo has changed since the project recorded it.')
        digest.update(name.encode('utf-8') + b'\0' + str(size).encode() + b'\0' + bytes.fromhex(value))
        if progress:
            progress('Verifying original photos', index, sequence.frame_count)
    return digest.digest()


def _verify_revision(sequence, quality, signature, cancelled, check_path=None):
    _check(cancelled)
    if check_path:
        for path in sequence.frames:
            _check(cancelled)
            check_path(path)
    if cache._identify(sequence, quality)[1] != signature:
        raise ValueError('Source photos changed during the proxy transfer.')
    _check(cancelled)


def _copy(source, target, length, digest, cancelled):
    while length:
        _check(cancelled)
        block = source.read(min(length, 256 * 1024))
        if not block:
            raise ValueError('Incomplete proxy bundle.')
        target.write(block)
        digest.update(block)
        length -= len(block)


@contextmanager
def _lease(folder, *, exclusive=False):
    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise ValueError('Invalid proxy folder.')
    lease = cache._open_file(folder / '.lock')
    try:
        fcntl.flock(lease, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        if not os.path.samestat(os.fstat(lease), (folder / '.lock').lstat()):
            raise ValueError('The proxy folder changed during transfer.')
        yield
    finally:
        os.close(lease)


def _window(sequence, start):
    frames = _chunk_bounds(sequence.frame_count, start)[1] - start
    return f'w{start:06d}.ptmproxy', frames


def _pack(folder, target, sequence, meta, originals, cancelled, progress, check_path):
    header = _HEADER.pack(_MAGIC, cache.FORMAT, cache.PIPELINE, cache.COLOUR.encode(),
                          meta['quality'], sequence.frame_count, *meta['source_size'], meta['width'],
                          meta['height'], *meta['plan'], originals)
    digest = hashlib.sha256(header)
    target.write(header)
    for start in cache.Clip(sequence).starts():
        name, frames = _window(sequence, start)
        if check_path:
            check_path(folder / name)
        with os.fdopen(cache._open_file(folder / name), 'rb') as window:
            fd = window.fileno()
            cache._window_index(fd, frames, meta['width'], meta['height'])
            length = os.fstat(fd).st_size
            prefix = _LENGTH.pack(length)
            target.write(prefix)
            digest.update(prefix)
            _copy(window, target, length, digest, cancelled)
        if progress:
            progress('Exporting proxy frames', start + frames, sequence.frame_count)
    target.write(digest.digest())


def _window_record(folder, sequence, meta, check_path, cancelled):
    """Include the selected drive, geometry and window revisions, even for equal-length replacements."""
    digest = hashlib.sha256(json.dumps(meta, sort_keys=True).encode())
    digest.update(os.fsencode(folder))
    size = _HEADER.size + 32
    for start in cache.Clip(sequence).starts():
        _check(cancelled)
        name, frames = _window(sequence, start)
        path = folder / name
        if check_path:
            check_path(path)
        with os.fdopen(cache._open_file(path), 'rb') as window:
            fd = window.fileno()
            cache._window_index(fd, frames, meta['width'], meta['height'])
            info = os.fstat(fd)
            digest.update(repr((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)).encode())
            size += info.st_size + _LENGTH.size
    return size, digest.hexdigest()


@contextmanager
def _reviewed_proxy(roots, sequence, quality, check_path, cancelled):
    roots = locations(roots)
    if check_path:
        for path in (*roots, *sequence.frames):
            _check(cancelled)
            check_path(path)
    key, signature, _ = cache._identify(sequence, quality)
    # Export only reads existing files. Each root can be a legacy local cache
    # without access to its parent, and no root gains write or eviction rights.
    for location in roots:
        _check(cancelled)
        if not direct_cache_path(location):
            continue
        folder = location / key
        if check_path:
            check_path(folder)
            check_path(folder / '.lock')
            check_path(folder / 'meta.json')
        if folder.is_symlink() or not folder.is_dir():
            continue
        with _lease(folder):
            meta = cache._read_meta(folder, sequence.frame_count)
            if not cache._matches(meta, signature, quality):
                continue
            try:
                record = _window_record(folder, sequence, meta, check_path, cancelled)
            except FileNotFoundError:
                continue
            yield folder, meta, signature, record
            return
    raise ValueError('Build a complete proxy at the current quality before exporting.')


def review_proxy_bundle(roots, sequence, quality, *, check_path=None, cancelled=None):
    """Return the size and identity of a complete portable proxy before reserving package space."""
    with _reviewed_proxy(roots, sequence, cache.QUALITY[quality], check_path, cancelled) as reviewed:
        return reviewed[3]


def export_proxy_bundle(roots, sequence, quality, path, *, source, cancelled=None, progress=None,
                        check_path=None, reviewed=None):
    """Write a new file, never replacing an existing destination, including a raced file."""
    destination = Path(path)
    if destination.suffix != '.ptmproxies' or os.path.lexists(destination):
        raise ValueError('Choose a new file with the .ptmproxies extension.')
    _check(cancelled)
    quality = cache.QUALITY[quality]
    with pinned_folder(destination.parent.resolve()) as parent:
        with _reviewed_proxy(roots, sequence, quality, check_path, cancelled) as (folder, meta, signature, record):
            if reviewed is not None and record != reviewed:
                raise ValueError('The proxy changed after review. Review the project again.')
            if record[0] + OUTPUT_RESERVE_BYTES > shutil.disk_usage(parent).free:
                raise ValueError('The destination needs room for the bundle and 5 GiB of free space.')
            originals = _originals(sequence, source, cancelled, progress, check_path)
            with tempfile.TemporaryDirectory(prefix='.ptm-bundle-', dir=parent) as temp:
                stage = Path(temp) / 'bundle'
                with pinned_folder(folder) as pinned, stage.open('xb') as handle:
                    _pack(pinned, handle, sequence, meta, originals, cancelled, progress, check_path)
                    size = handle.tell()
                    handle.flush()
                    os.fsync(handle.fileno())
                _verify_revision(sequence, quality, signature, cancelled, check_path)
                if check_path:
                    check_path(folder / 'meta.json')
                if (size != record[0] or not direct_cache_path(folder)
                        or not os.path.samestat(parent.stat(), destination.parent.stat())
                        or cache._read_meta(folder, sequence.frame_count) != meta
                        or _window_record(folder, sequence, meta, check_path, cancelled) != record):
                    raise ValueError('The proxy or destination changed during transfer.')
                _check(cancelled)
                publish_file(stage, parent / destination.name, overwrite=False)
                return size


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise ValueError('Incomplete proxy bundle.')
    return data


def _unpack(stream, stage, sequence, quality, signature, source, cancelled, progress):
    header = _read(stream, _HEADER.size)
    (magic, version, pipeline, colour, stored_quality, count, sw, sh, width, height,
     limit, scale, originals) = _HEADER.unpack(header)
    if ((magic, version, pipeline, colour.rstrip(b'\0'), stored_quality, count)
            != (_MAGIC, cache.FORMAT, cache.PIPELINE, cache.COLOUR.encode(), quality, sequence.frame_count)):
        raise ValueError('Proxy version, colour, quality or frame count does not match.')
    if (not 2 <= min(width, height) <= max(width, height) <= limit <= cache.MAX_PREVIEW
            or min(sw, sh) < 1 or max(sw, sh) > 2**31 - 1 or scale not in cache.DECODE_SCALES):
        raise ValueError('Invalid proxy geometry.')
    if originals != _originals(sequence, source, cancelled, progress):
        raise ValueError('The bundle was created from different photos.')
    digest = hashlib.sha256(header)
    for start in cache.Clip(sequence).starts():
        name, frames = _window(sequence, start)
        prefix = _read(stream, _LENGTH.size)
        digest.update(prefix)
        length, = _LENGTH.unpack(prefix)
        minimum = cache.WINDOW.size + frames * cache.ENTRY.size
        if not minimum < length <= minimum + frames * cache.MAX_FRAME_BYTES:
            raise ValueError('Invalid proxy window length.')
        with (stage / name).open('xb') as target:
            _copy(stream, target, length, digest, cancelled)
        if progress:
            progress('Importing proxy frames', start + frames, count)
    if digest.digest() != _read(stream, 32) or stream.read(1):
        raise ValueError('Damaged proxy bundle or unexpected trailing data.')
    for start in cache.Clip(sequence).starts():
        name, frames = _window(sequence, start)
        with (stage / name).open('rb') as window:
            fd = window.fileno()
            for offset, length in cache._window_index(fd, frames, width, height):
                _check(cancelled)
                cache._decode(os.pread(fd, length, offset), width, height)
        if progress:
            progress('Checking proxy frames', start + frames, count)
    meta = dict(version=version, source_size=[sw, sh], width=width, height=height, frame_count=count,
                quality=quality, plan=[limit, scale], source_signature=signature, pipeline=pipeline,
                colour=cache.COLOUR, stage='proxy', recipe=None, requested_plan=None)
    (stage / 'meta.json').write_text(json.dumps(meta))
    (stage / '.lock').touch()
    return meta


def _publish(stage, folder, meta):
    """Publish a complete folder, or add only missing windows to an existing matching proxy."""
    if not os.path.lexists(folder):
        if _rename_noreplace(stage, folder):
            return
        folder.mkdir(mode=0o700)
        (folder / '.lock').touch(exist_ok=False)
    with _lease(folder, exclusive=True):
        stored = cache._read_meta(folder, meta['frame_count'])
        if stored != meta:
            if any(entry.name != '.lock' for entry in folder.iterdir()):
                raise ValueError('A different proxy already occupies this folder. Clear unused proxies first.')
            publish_file(stage / 'meta.json', folder / 'meta.json', overwrite=False)
        for window in stage.glob('*.ptmproxy'):
            destination = folder / window.name
            if not os.path.lexists(destination):
                publish_file(window, destination, overwrite=False)


def import_proxy_bundle(roots, sequence, quality, path, *, source, budget, cancelled=None, progress=None):
    """Verify every photo, index and JPEG in private scratch before adding proxy files."""
    _check(cancelled)
    quality = cache.QUALITY[quality]
    with os.fdopen(cache._open_file(path), 'rb') as stream:
        size = os.fstat(stream.fileno()).st_size
        if size + 8192 + cache.proxy_usage(roots) > budget:
            raise ValueError('The proxy bundle exceeds the remaining proxy budget.')
        key, signature, _ = cache._identify(sequence, quality)
        locations = [root for root in available_locations(roots, create=True)
                     if cache.proxy_budget(root) >= size + 8192 and os.access(root, os.W_OK)]
        if not locations:
            raise ValueError('No proxy drive has enough free space above the reserve.')
        root = next((root for root in locations if (root / key).is_dir()), locations[0])
        with pinned_folder(root) as pinned, tempfile.TemporaryDirectory(prefix='.ptm-import-', dir=pinned) as temp:
            stage = Path(temp) / key
            stage.mkdir(mode=0o700)
            meta = _unpack(stream, stage, sequence, quality, signature, source, cancelled, progress)
            _verify_revision(sequence, quality, signature, cancelled)
            if not direct_cache_path(root) or not os.path.samestat(pinned.stat(), root.stat()):
                raise ValueError('The proxy folder changed during transfer.')
            _publish(stage, pinned / key, meta)
        return size
