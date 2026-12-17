#!/usr/bin/env python3
"""Collect checksum-pinned Cargo archives without extracting or executing source."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import tomllib
import urllib.parse
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 32 * 1024**2
REGISTRY = 'registry+https://github.com/rust-lang/crates.io-index'


def pinned_crates(manifest):
    unique = {}
    for owner in manifest['native_source_inventory']:
        for crate in owner.get('registry_crates', []):
            name, version, checksum = (crate[key] for key in ('name', 'version', 'checksum'))
            if (crate['source'] != REGISTRY or not re.fullmatch(r'[A-Za-z0-9_-]+', name)
                    or not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.+-]+)?', version)
                    or not re.fullmatch(r'[a-f0-9]{64}', checksum)):
                raise ValueError('Invalid Cargo registry pin')
            key = name, version
            row = unique.setdefault(key, {'name': name, 'version': version, 'sha256': checksum,
                'filename': f'{name}-{version}.crate',
                'url': f'https://static.crates.io/crates/{name}/{name}-{version}.crate', 'owners': []})
            if row['sha256'] != checksum:
                raise ValueError(f'Conflicting Cargo checksum: {name} {version}')
            if owner['name'] not in row['owners']:
                row['owners'].append(owner['name'])
    if not unique:
        raise ValueError('No pinned Cargo registry sources')
    return [unique[key] for key in sorted(unique)]


def check_url(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc != 'static.crates.io' or parsed.query or parsed.fragment:
        raise ValueError('Only official static.crates.io HTTPS downloads are permitted')


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        check_url(url)
        return super().redirect_request(request, response, code, message, headers, url)


def fetch(url):
    check_url(url)
    with urllib.request.build_opener(OfficialRedirect()).open(url, timeout=30) as response:
        check_url(response.geturl())
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('Crate exceeds download bound')
    return data


def verify(data, row):
    if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != row['sha256']:
        raise ValueError('Crate hash differs from Cargo lock pin')
    expected = f"{row['name']}-{row['version']}"
    found = None
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode='r|gz') as archive:
        for count, member in enumerate(archive, 1):
            path = PurePosixPath(member.name)
            total += member.size
            if (count > 10000 or total > 256 * 1024**2 or path.is_absolute()
                    or '..' in path.parts or not path.parts or path.parts[0] != expected
                    or not (member.isfile() or member.isdir())):
                raise ValueError('Unsafe or oversized crate archive')
            if path == PurePosixPath(expected) / 'Cargo.toml':
                if found is not None or not member.isfile() or member.size > 2 * 1024**2:
                    raise ValueError('Expected one bounded root Cargo.toml')
                found = tomllib.loads(archive.extractfile(member).read().decode('utf-8'))
    package = (found or {}).get('package', {})
    if package.get('name') != row['name'] or package.get('version') != row['version']:
        raise ValueError('Crate package identity differs from Cargo lock pin')


def open_directory(path):
    """Anchor output to descriptors; never follow a symlink in its parent chain."""
    path = Path(path).absolute()
    descriptor = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            if part in ('.', '..'):
                raise ValueError('Output must not contain parent traversal')
            try:
                os.mkdir(part, dir_fd=descriptor)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def collect(row, output, fetcher=fetch):
    name = row['filename']
    if name != f"{row['name']}-{row['version']}.crate" or Path(name).name != name:
        raise ValueError('Invalid crate filename')
    descriptor = open_directory(output)
    temporary = None
    try:
        try:
            existing = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            with os.fdopen(existing, 'rb') as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    raise ValueError('Existing crate is not a regular file')
                verify(handle.read(MAX_BYTES + 1), row)
            return Path(output) / name
        data = fetcher(row['url'])
        verify(data, row)
        temporary = '.crate-' + uuid4().hex
        staged = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o644, dir_fd=descriptor)
        with os.fdopen(staged, 'wb') as handle:
            handle.write(data); handle.flush(); os.fsync(handle.fileno())
        os.link(temporary, name, src_dir_fd=descriptor, dst_dir_fd=descriptor, follow_symlinks=False)
        os.fsync(descriptor)
        return Path(output) / name
    finally:
        if temporary is not None:
            os.unlink(temporary, dir_fd=descriptor)
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=ROOT / 'packaging/mcp-source-materials.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'build-native-m7-sources/cargo')
    args = parser.parse_args()
    results = []
    for row in pinned_crates(json.loads(args.manifest.read_text())):
        try:
            path = collect(row, args.output)
            results.append({**row, 'status': 'verified', 'size': path.stat().st_size})
        except (OSError, ValueError, tarfile.TarError) as error:
            results.append({**row, 'status': 'failed', 'error': str(error)})
    print(json.dumps(results, indent=2))
    return int(any(row['status'] != 'verified' for row in results))


if __name__ == '__main__':
    raise SystemExit(main())
