#!/usr/bin/env python3
"""Collect exact pinned wheel source releases; never install or execute them."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from email.parser import BytesParser
import hashlib
import json
from pathlib import Path
import re
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 128 * 1024**2


def canonical(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def fetch(url, limit=MAX_BYTES):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname not in {'pypi.org', 'files.pythonhosted.org'}:
        raise ValueError('Only official PyPI HTTPS endpoints are permitted')
    with urllib.request.urlopen(url, timeout=30) as response:
        final = urllib.parse.urlparse(response.geturl())
        if final.scheme != 'https' or final.hostname not in {'pypi.org', 'files.pythonhosted.org'}:
            raise ValueError('Unexpected download redirect')
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Source material exceeds download bound')
    return data


def resolve_one(wheel, fetcher=fetch):
    filename = urllib.parse.unquote(wheel['url'].rsplit('/', 1)[-1])
    name, version = filename.split('-')[:2]
    metadata_url = f'https://pypi.org/pypi/{name}/{version}/json'
    row = {'name': canonical(name), 'version': version, 'wheel': wheel,
           'metadata_url': metadata_url}
    try:
        raw = fetcher(metadata_url, 4 * 1024**2)
        metadata = json.loads(raw)
        if canonical(metadata['info']['name']) != canonical(name) or metadata['info']['version'] != version:
            raise ValueError('PyPI release identity differs from pinned wheel')
        matching = [f for f in metadata['urls'] if f['filename'] == filename]
        if len(matching) != 1 or matching[0]['digests']['sha256'] != wheel['sha256']:
            raise ValueError('Pinned wheel hash is absent or different in PyPI release metadata')
        sdists = [f for f in metadata['urls'] if f['packagetype'] == 'sdist']
        if len(sdists) != 1:
            raise ValueError(f'Expected one exact-version source archive; found {len(sdists)}')
        source = sdists[0]
        if Path(source['filename']).name != source['filename'] or source['filename'] in {'.', '..'}:
            raise ValueError('Invalid source filename')
        row.update(status='resolved', metadata_sha256=hashlib.sha256(raw).hexdigest(),
                   source={'filename': source['filename'], 'url': source['url'],
                           'sha256': source['digests']['sha256'], 'size': source['size']})
    except (OSError, ValueError, KeyError, TypeError) as error:
        row.update(status='unresolved', error=str(error))
    return row


def check_identity(path, name, version):
    def top_info(value):
        parts = Path(value).parts
        return len(parts) == 2 and parts[-1] == 'PKG-INFO'
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            entries = [e for e in archive.infolist() if top_info(e.filename)]
            if len(entries) != 1 or entries[0].file_size > 2 * 1024**2:
                raise ValueError('Source archive needs one bounded root PKG-INFO')
            raw = archive.read(entries[0])
    else:
        with tarfile.open(path) as archive:
            entries = [e for e in archive.getmembers() if top_info(e.name) and e.isfile()]
            if len(entries) != 1 or entries[0].size > 2 * 1024**2:
                raise ValueError('Source archive needs one bounded root PKG-INFO')
            raw = archive.extractfile(entries[0]).read()
    metadata = BytesParser().parsebytes(raw)
    if canonical(metadata.get('Name', '')) != canonical(name) or metadata.get('Version') != version:
        raise ValueError('Source archive package identity does not match the pinned release')


def collect(row, output, fetcher=fetch):
    if row['status'] != 'resolved':
        raise ValueError(f"Unresolved source release: {row['name']}")
    source = row['source']
    name = source['filename']
    if Path(name).name != name or name in {'.', '..'}:
        raise ValueError('Invalid source filename')
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    destination = output / name
    if destination.is_symlink():
        raise ValueError('Source destination cannot be a symlink')
    if destination.exists():
        if not destination.is_file() or hashlib.sha256(destination.read_bytes()).hexdigest() != source['sha256']:
            raise ValueError('Existing source material differs; it was not overwritten')
        check_identity(destination, row['name'], row['version'])
        return destination
    data = fetcher(source['url'])
    if len(data) != source['size'] or hashlib.sha256(data).hexdigest() != source['sha256']:
        raise ValueError('Downloaded source size/hash differs from manifest')
    with tempfile.TemporaryDirectory(dir=output, prefix='.source-') as temporary:
        staged = Path(temporary) / name
        staged.write_bytes(data)
        check_identity(staged, row['name'], row['version'])
        # Publish only complete verified bytes and refuse a competing destination.
        from os import link
        link(staged, destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=ROOT / 'packaging/mcp-source-materials.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'build-native-m7-sources/python')
    parser.add_argument('--resolve', action='store_true', help='Write a new exact-release manifest; existing manifests are refused')
    args = parser.parse_args()
    if args.resolve:
        if args.manifest.exists():
            parser.error('Manifest already exists; review a new output path instead of replacing pins')
        wheels = json.loads((ROOT / 'packaging/mcp-dependencies.json').read_text())['sources']
        with ThreadPoolExecutor(max_workers=4) as pool:
            releases = list(pool.map(resolve_one, wheels))
        manifest = {'kind': 'exact-pinned-wheel-source-releases', 'complete_corresponding_source': False,
                    'scope': 'Release sdists only; native bundled libraries/toolchains and runtime sources require separate review.',
                    'releases': releases}
        with args.manifest.open('x') as handle:
            json.dump(manifest, handle, indent=2); handle.write('\n')
    else:
        manifest = json.loads(args.manifest.read_text())
    results = []
    for row in manifest['releases']:
        try:
            path = collect(row, args.output)
            results.append({'name': row['name'], 'status': 'verified', 'file': str(path)})
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as error:
            results.append({'name': row['name'], 'status': 'failed', 'error': str(error)})
    print(json.dumps(results, indent=2))
    return int(any(row['status'] != 'verified' for row in results))


if __name__ == '__main__':
    raise SystemExit(main())
