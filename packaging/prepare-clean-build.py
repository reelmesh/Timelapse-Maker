#!/usr/bin/env python3
"""Prepare offline CPU build inputs; never build, install or alter existing runtimes."""
import argparse
import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
from urllib.parse import unquote, urlsplit


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def unpack_snapshot(snapshot, destination):
    manifest_path = snapshot / 'source-manifest.json'
    archive_path = snapshot / 'timelapse-maker-source.tar.gz'
    checksums = dict(line.split('  ', 1)[::-1] for line in (snapshot / 'SHA256SUMS').read_text().splitlines())
    for path in (manifest_path, archive_path):
        if checksums.get(path.name) != digest(path):
            raise ValueError(f'Snapshot checksum mismatch: {path.name}')
    manifest = json.loads(manifest_path.read_text())
    expected = manifest['files']
    seen = set()
    with tarfile.open(archive_path) as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if (not member.isfile() or path.is_absolute() or '..' in path.parts
                    or not path.parts or path.parts[0] != 'timelapse-maker'):
                raise ValueError(f'Unsafe snapshot member: {member.name}')
            name = str(path.relative_to('timelapse-maker'))
            if name in seen:
                raise ValueError(f'Duplicate snapshot member: {name}')
            seen.add(name)
            if name == 'SOURCE_SNAPSHOT.json':
                if member.size != manifest_path.stat().st_size or archive.extractfile(member).read() != manifest_path.read_bytes():
                    raise ValueError('Embedded source manifest mismatch')
                continue
            record = expected.get(name)
            if record is None or member.size != record['bytes'] or record['mode'] not in ('0o644', '0o755'):
                raise ValueError(f'Snapshot member differs from manifest: {name}')
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open('xb') as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
            if digest(target) != record['sha256']:
                raise ValueError(f'Snapshot content mismatch: {name}')
            target.chmod(int(record['mode'], 8))
    if seen != set(expected) | {'SOURCE_SNAPSHOT.json'}:
        raise ValueError('Snapshot does not contain all manifested files')
    return manifest


def modules(manifest):
    for module in manifest.get('modules', []):
        if not isinstance(module, dict):
            raise ValueError('Manifest modules must be fully resolved objects')
        yield from modules(module)
        yield module


def localize(manifest, application, artifact_roots, destination):
    manifest = copy.deepcopy(manifest)
    app = next(module for module in modules(manifest) if module['name'] == 'timelapse-maker')
    if not {'-Dnative_renderer=enabled', '-Dcuda=disabled', '-Dhip=disabled'} <= set(app.get('config-opts', [])):
        raise ValueError('Expected native CPU build with CUDA and HIP disabled')
    provenance = []
    for module in modules(manifest):
        for source in module.get('sources', []):
            original = dict(source)
            kind = source.get('type')
            if kind == 'dir' and module['name'] == 'timelapse-maker' and source.get('path') == '.':
                source['path'] = 'application'
            elif kind in ('archive', 'file') and 'url' in source:
                checksum = source.get('sha256', '')
                if not re.fullmatch('[0-9a-f]{64}', checksum):
                    raise ValueError('Every downloaded input must have a SHA256 pin')
                filename = unquote(Path(urlsplit(source['url']).path).name)
                if not filename or filename != Path(filename).name or filename in ('.', '..'):
                    raise ValueError('Invalid downloaded input filename')
                candidates = [path for directory in artifact_roots for path in sorted(directory.rglob(filename))
                              if path.is_file() and not any(parent.is_symlink() for parent in (path, *path.parents))]
                found = next((path for path in candidates if digest(path) == checksum), None)
                if found is None:
                    raise ValueError(f'Missing or mismatched pinned input: {filename}')
                target = destination / 'inputs' / checksum / filename
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    shutil.copyfile(found, target)
                if digest(target) != checksum:
                    raise ValueError(f'Input changed while copying: {filename}')
                source.pop('url')
                source.pop('mirror-urls', None)
                source['path'] = str(target.relative_to(destination))
            elif kind in ('file', 'patch') and 'path' in source and 'url' not in source:
                name = PurePosixPath(source['path'])
                if not name.name or name.is_absolute() or '..' in name.parts:
                    raise ValueError('Local source must be inside the application snapshot')
                candidates = [path for path in application.rglob(name.name)
                              if path.is_file() and path.relative_to(application).parts[-len(name.parts):] == name.parts]
                if len(candidates) != 1:
                    raise ValueError(f'Local source must resolve uniquely: {name}')
                source['path'] = str(candidates[0].relative_to(destination))
            else:
                raise ValueError(f'Unsupported source for offline preparation: {source}')
            provenance.append({'module': module['name'], 'original': original, 'local': dict(source)})
    return manifest, provenance


VERIFY_SCRIPT = '''#!/usr/bin/env python3
import hashlib,json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parent
record=json.loads((root/'input-hashes.json').read_text())
actual={str(path.relative_to(root)) for path in root.rglob('*') if path.is_file() or path.is_symlink()}
if actual!=set(record['files'])|{'input-hashes.json'}: raise SystemExit('Build input file set changed')
for name,expected in record['files'].items():
    path=root/name
    if path.is_symlink(): raise SystemExit('Build input became a symlink: '+name)
    with path.open('rb') as handle:
        actual=hashlib.file_digest(handle,'sha256').hexdigest()
    if actual!=expected: raise SystemExit('Build input changed: '+name)
for ref,expected in record['runtime_commits'].items():
    actual=subprocess.check_output(['flatpak','info','--user',ref,'--show-commit'],text=True).strip()
    if actual!=expected: raise SystemExit('Runtime/SDK differs from pinned commit: '+ref)
print('Pinned source inputs and installed runtime/SDK commits verified.')
'''

BUILD_SCRIPT = '''#!/bin/sh
set -eu
# Run inside the project's resource guards; no application installation is performed.
cd -- "$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
python3 verify-inputs.py
test ! -e build
test ! -e state
exec flatpak-builder --user --disable-rofiles-fuse --disable-download --disable-cache \\
  --disable-tests --jobs=2 --state-dir="$PWD/state" "$PWD/build" "$PWD/manifest.json"
'''


def prepare(snapshot, artifact_roots, destination, *, resolve=None, platform_commit=None, sdk_commit=None):
    explicit = platform_commit is not None or sdk_commit is not None
    if explicit and not all(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)
                            for value in (platform_commit, sdk_commit)):
        raise ValueError('Specify both Platform and SDK commits as full lowercase SHA-256 values.')
    snapshot = Path(snapshot).resolve()
    artifact_roots = [Path(path).resolve() for path in artifact_roots]
    destination = Path(destination).absolute()
    destination.mkdir(parents=True, exist_ok=False)
    try:
        application = destination / 'application'
        source = unpack_snapshot(snapshot, application)
        if resolve is None:
            resolved = json.loads(subprocess.check_output(['flatpak-builder', '--show-manifest',
                                  'io.github.reelmesh.TimelapseMaker.yml'], cwd=application))
        else:
            resolved = resolve(application)
        manifest, provenance = localize(resolved, application, artifact_roots, destination)
        baseline = json.loads((application / 'packaging/runtime-baseline.json').read_text())
        arch, version = baseline['architecture'], baseline['branch']
        if manifest['runtime-version'] != version:
            raise ValueError('Manifest runtime branch differs from recorded baseline')
        platform, sdk = (f"{manifest[key]}/{arch}/{version}" for key in ('runtime', 'sdk'))
        historical = {platform: baseline['platform_commit'], sdk: baseline['sdk_commit']}
        runtime_commits = {platform: platform_commit, sdk: sdk_commit} if explicit else historical
        (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        (destination / 'verify-inputs.py').write_text(VERIFY_SCRIPT)
        (destination / 'BUILD.sh').write_text(BUILD_SCRIPT)
        (destination / 'BUILD.sh').chmod(0o755)
        record = {'kind': 'offline-clean-cpu-build-inputs', 'release_ready': False,
                  'application_snapshot': {'git_head': source['git_head'], 'dirty': source['dirty'],
                                           'head_tags': source['head_tags']},
                  'runtime_pin_source': 'explicit-qualification' if explicit else 'historical-baseline',
                  'historical_runtime_commits': historical, 'runtime_commits': runtime_commits,
                  'sources': provenance,
                  'files': {str(path.relative_to(destination)): digest(path)
                            for path in sorted(destination.rglob('*')) if path.is_file()},
                  'limits': ['Preparation only; build, install/update and release qualification not performed.',
                             'CPU processing manifest; NVENC retained, inherited CUDA/HIP payload not reproduced.',
                             'Pinned wheel inputs are not a complete corresponding-source/rebuild package.']}
        (destination / 'input-hashes.json').write_text(json.dumps(record, indent=2) + '\n')
        return record
    except BaseException:
        shutil.rmtree(destination)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path, action='append', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--platform-commit', help='Qualify this exact Platform commit together with --sdk-commit.')
    parser.add_argument('--sdk-commit', help='Qualify this exact SDK commit together with --platform-commit.')
    args = parser.parse_args()
    record = prepare(args.snapshot, args.artifacts, args.output,
                     platform_commit=args.platform_commit, sdk_commit=args.sdk_commit)
    print(json.dumps({'output': str(args.output.absolute()), 'sources': len(record['sources']),
                      'files': len(record['files']), 'runtime_commits': record['runtime_commits'],
                      'runtime_pin_source': record['runtime_pin_source'], 'release_ready': False}))


if __name__ == '__main__':
    main()
