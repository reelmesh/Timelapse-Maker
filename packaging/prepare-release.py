#!/usr/bin/env python3
"""Prepare an unpublished application-source snapshot, not a release certification."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile

ROOT_FILES = {'.gitignore', 'AGENTS.md', 'CHANGELOG.md', 'CONTRIBUTING.md', 'LICENSE',
              'README.md', 'icon.png', 'io.github.reelmesh.PyTimelapseMaker.yml',
              'meson.build', 'meson_options.txt', 'pyproject.toml'}
SOURCE_DIRS = {'.github', 'benchmarks', 'data', 'docs', 'native', 'packaging', 'tests', 'timelapse_maker'}
EXCLUDED_DIRS = {'.git', '.flatpak-builder', '__pycache__', '.pytest_cache', 'node_modules',
                 'cache', 'repo', 'timelapse_test_images', 'photos', 'credentials', 'secrets', '.ssh', '.aws'}
EXCLUDED_SUFFIXES = {'.flatpak', '.pyc', '.pyo', '.o', '.so', '.a', '.dll', '.exe', '.pem', '.key'}


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args])


def included(name):
    path = Path(name)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError(f'Unsafe source path: {name}')
    if name not in ROOT_FILES and (len(path.parts) < 2 or path.parts[0] not in SOURCE_DIRS):
        return False
    if any(part in EXCLUDED_DIRS or part.startswith('build') for part in path.parts[:-1]):
        return False
    if path.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    return not any(part.lower().startswith(('.env', 'credentials', 'secrets', 'id_rsa', 'id_ed25519')) for part in path.parts)


def add_bytes(archive, name, data, mode=0o644):
    info = tarfile.TarInfo('timelapse-maker/' + name)
    info.size, info.mode, info.mtime = len(data), mode, 0
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    archive.addfile(info, io.BytesIO(data))


def prepare(root, destination):
    root, destination = Path(root).resolve(), Path(destination).absolute()
    if destination != root and destination.is_relative_to(root) and destination.relative_to(root).parts[0] in SOURCE_DIRS:
        raise ValueError('Snapshot output cannot be inside an included source directory')
    head = git(root, 'rev-parse', 'HEAD').decode().strip()
    dirty = bool(git(root, 'status', '--porcelain', '--untracked-files=normal'))
    tags = git(root, 'tag', '--points-at', 'HEAD').decode().splitlines()
    names = sorted(set(git(root, 'ls-files', '-z', '--cached', '--others', '--exclude-standard').decode().split('\0')) - {''})
    paths = [name for name in names if included(name)]
    if not paths:
        raise ValueError('No application source files selected')
    manifest = {'kind': 'unpublished-development-source-snapshot', 'git_head': head,
                'dirty': dirty, 'head_tags': tags, 'release_ready': False,
                'scope': 'Application source and build recipes only; dependency corresponding source is not bundled.',
                'files': {}}
    destination.mkdir(parents=True, exist_ok=False)
    try:
        archive_path = destination / 'timelapse-maker-source.tar.gz'
        with archive_path.open('xb') as output, gzip.GzipFile(filename='', mode='wb', fileobj=output, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode='w', format=tarfile.PAX_FORMAT) as archive:
                for name in paths:
                    source = root / name
                    if any(part.is_symlink() for part in (source, *source.parents)):
                        raise ValueError(f'Source symlinks are not allowed: {name}')
                    try:
                        info = source.stat()
                    except FileNotFoundError:
                        continue  # A tracked deletion is intentionally absent from this snapshot.
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError(f'Source must be a regular file: {name}')
                    data = source.read_bytes()
                    mode = 0o755 if info.st_mode & 0o111 else 0o644
                    manifest['files'][name] = {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data), 'mode': oct(mode)}
                    add_bytes(archive, name, data, mode)
                manifest_data = (json.dumps(manifest, indent=2, sort_keys=True) + '\n').encode()
                add_bytes(archive, 'SOURCE_SNAPSHOT.json', manifest_data)
        (destination / 'source-manifest.json').write_bytes(manifest_data)
        checksums = ''
        for name in ('timelapse-maker-source.tar.gz', 'source-manifest.json'):
            with (destination / name).open('rb') as handle:
                checksums += f'{hashlib.file_digest(handle, "sha256").hexdigest()}  {name}\n'
        (destination / 'SHA256SUMS').write_text(checksums)
    except BaseException:
        shutil.rmtree(destination)
        raise
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path, required=True, help='New destination directory; existing paths are refused')
    args = parser.parse_args()
    manifest = prepare(args.root, args.output)
    print(json.dumps({'output': str(args.output.absolute()), 'files': len(manifest['files']),
                      'dirty': manifest['dirty'], 'release_ready': False}))


if __name__ == '__main__':
    main()
