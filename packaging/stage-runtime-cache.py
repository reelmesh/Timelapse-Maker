#!/usr/bin/env python3
"""Seed a new BuildStream download mirror from exact retained archive identities."""
import argparse
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 64 * 1024**2
KINDS = {'tar', 'zip', 'remote'}


def regular(root, path):
    path = path.absolute()
    if path != path.resolve() or not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Input must be a regular nonsymlink workspace file')
    return path


def read_json(path):
    with path.open('rb') as source:
        raw = source.read(16 * 1024**2 + 1)
    if len(raw) > 16 * 1024**2:
        raise ValueError('JSON input exceeds 16 MiB bound')
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def mirror_path(row):
    kind, original, ref = row['kind'], row['original_url'], row['ref']
    if kind not in KINDS or not isinstance(ref, str) or not re.fullmatch('[0-9a-f]{64}', ref):
        raise ValueError('Unsupported source kind or SHA256 ref')
    if not isinstance(original, str) or not original or len(original) > 240:
        raise ValueError('Invalid or oversized original URL')
    # BuildStream 2.8.1 utils.url_directory_name uses this exact ASCII mapping.
    directory = re.sub('[^a-zA-Z0-9%]', '_', original)
    return Path(kind) / directory / ref


def stage(root, mapping, inventory, archives, destination, elements, maximum=MAX_BYTES):
    root = root.resolve()
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink():
        raise FileExistsError('Source destination must be new')
    if destination != destination.resolve() or not destination.is_relative_to(root) or destination == root:
        raise ValueError('Source destination must be a nonsymlink workspace child')
    if not elements or not 0 < maximum <= MAX_BYTES:
        raise ValueError('Select elements and use a positive budget no greater than 64 MiB')
    rows = mapping['sources']
    found = {row['element'] for row in rows}
    if set(elements) - found:
        raise ValueError('Selected element absent from mapping')
    records = {}
    for entry in inventory['archives']:
        identity = entry['url'], entry['sha256']
        if identity in records and records[identity] != entry:
            raise ValueError('Conflicting archive inventory identity')
        records[identity] = entry
    planned, deferred, total = {}, [], 0
    for row in rows:
        if row['element'] not in elements:
            continue
        if row['kind'] not in KINDS:
            deferred.append({'element': row['element'], 'source_index': row['source_index'],
                             'kind': row['kind'], 'reason': 'not an archive mirror source'})
            continue
        relative = mirror_path(row)
        pin = records.get((row['resolved_url'], row['ref']))
        if pin is None or pin.get('status') != 'verified':
            raise ValueError('Source has no exact verified URL/hash inventory identity')
        size = pin['bytes']
        if type(size) is not int or size < 0 or size > maximum:
            raise ValueError('Archive exceeds byte budget')
        if pin['filename'] != pin['sha256'] + '.source':
            raise ValueError('Invalid retained archive filename')
        source = regular(root, archives / pin['filename'])
        if source.stat().st_size != size:
            raise ValueError('Retained archive size changed')
        if relative in planned:
            # URL directory normalization can collide: identical bytes are harmless.
            planned[relative]['elements'].append(row['element'])
            continue
        total += size
        if total > maximum:
            raise ValueError('Selected archive aggregate exceeds byte budget')
        planned[relative] = {'source': source, 'bytes': size, 'sha256': pin['sha256'],
                             'resolved_url': row['resolved_url'], 'original_url': row['original_url'],
                             'kind': row['kind'], 'elements': [row['element']]}
    if not planned:
        raise ValueError('Selection contains no supported archive sources')
    # A failed copy leaves only verified entries; no report means the run is incomplete.
    destination.mkdir(parents=True)
    staged = []
    for relative, item in planned.items():
        source = item.pop('source'); target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + '.partial')
        digest, size = hashlib.sha256(), 0
        try:
            with source.open('rb') as incoming, temporary.open('xb') as outgoing:
                while chunk := incoming.read(min(1024**2, item['bytes'] - size + 1)):
                    size += len(chunk)
                    if size > item['bytes']:
                        raise ValueError('Retained archive grew during copy')
                    digest.update(chunk); outgoing.write(chunk)
            if size != item['bytes'] or digest.hexdigest() != item['sha256']:
                raise ValueError('Retained archive checksum changed')
            temporary.rename(target)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        staged.append(item | {'path': str(relative), 'source': str(source.relative_to(root))})
    return {'schema': 1, 'scope': 'Bounded offline archive plugin mirror preparation',
            'destination': str(destination), 'selected_elements': sorted(set(elements)),
            'archives': staged, 'bytes': total, 'deferred': deferred,
            'network_used': False, 'source_checkout_verified': False,
            'runtime_rebuild_qualified': False, 'complete_corresponding_source': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--mapping', type=Path, required=True)
    parser.add_argument('--inventory', type=Path, default=ROOT/'packaging/runtime-source-archives.json')
    parser.add_argument('--archives', type=Path, default=ROOT/'build-native-m7-sources/runtime-archives')
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--element', action='append', required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args(); root = args.root.resolve()
    report = args.report.absolute()
    if report != report.resolve() or not report.is_relative_to(root) or report.exists():
        raise ValueError('Report must be a new nonsymlink workspace file')
    mapping_path, inventory_path = regular(root, args.mapping), regular(root, args.inventory)
    mapping, mapping_sha = read_json(mapping_path); inventory, inventory_sha = read_json(inventory_path)
    result = stage(root, mapping, inventory, args.archives, args.destination, args.element)
    result['mapping_sha256'] = mapping_sha
    result['inventory_sha256'] = inventory_sha
    with report.open('x') as out:
        json.dump(result, out, indent=2); out.write('\n')
    print(json.dumps({'archives': len(result['archives']), 'bytes': result['bytes'],
                      'deferred_sources': len(result['deferred'])}))


if __name__ == '__main__':
    main()
