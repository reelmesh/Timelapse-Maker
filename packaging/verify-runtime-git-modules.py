#!/usr/bin/env python3
"""Relate explicit runtime git_module pins to captured parent gitlinks, offline."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tarfile

ROOT = Path(__file__).resolve().parents[1]
HEX = re.compile(r'[0-9a-f]{40}\Z')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify_inventory_digest(inventory_path, capture):
    if capture.get('inventory_sha256') != sha(inventory_path):
        raise ValueError('Capture receipt inventory checksum mismatch')


def identity(row):
    source = row.get('source', row)
    commit = row['commit']
    if not HEX.fullmatch(commit):
        raise ValueError('Expected exact commit')
    return source['url'], commit


def module_paths(row, owner):
    found = set()
    for evidence in row['configuration_evidence']:
        if evidence['owner'] != owner:
            continue
        for match in evidence['matches']:
            if match['kind'] == 'git_module':
                config = match['config']
                path = config.get('path', '')
                # shortcut: staging directories need effective source-order evaluation.
                if config.get('directory') or not path or path.startswith('/') or '..' in path.split('/'):
                    raise ValueError('Unsupported module staging path')
                if str(PurePosixPath(path)) != path:
                    raise ValueError('Noncanonical module staging path')
                found.add(path)
    if len(found) != 1:
        raise ValueError('Missing or ambiguous module path')
    return found.pop()


def parents_for(rows, owner):
    parents = []
    for row in rows:
        if owner not in row['owners'] or 'git_repo' not in row['source_kinds']:
            continue
        matches = [m for e in row['configuration_evidence'] if e['owner'] == owner
                   for m in e['matches'] if m['kind'] == 'git_repo']
        if not matches or any(m['config'].get('directory') for m in matches):
            continue
        parents.append(row)
    return parents


def reconcile(inventory, capture):
    rows = inventory['sources']
    captures = {}
    for row in capture['sources']:
        key = identity(row)
        if key in captures:
            raise ValueError('Duplicate captured source identity')
        captures[key] = row
    results = []
    declared_links = set()
    for row in rows:
        if 'git_module' not in row['source_kinds']:
            continue
        for owner in row['owners']:
            result = {'url': identity(row)[0], 'commit': row['commit'], 'owner': owner,
                      'status': 'unresolved'}
            results.append(result)
            try:
                path = module_paths(row, owner)
                result['path'] = path
                parents = parents_for(rows, owner)
                if len(parents) != 1:
                    raise ValueError('Missing or ambiguous primary git_repo parent')
                parent = parents[0]
                parent_key = identity(parent)
                result['parent'] = {'url': parent_key[0], 'commit': parent_key[1]}
                declared_links.add((parent_key, path))
                parent_capture = captures.get(parent_key, {})
                child_capture = captures.get(identity(row), {})
                if parent_capture.get('status') != 'verified' or not parent_capture.get('git_objects_verified'):
                    raise ValueError('Parent Git objects not verified')
                if child_capture.get('status') != 'verified' or not child_capture.get('git_objects_verified'):
                    raise ValueError('Explicit module Git objects not verified')
                links = [link for link in parent_capture.get('gitlinks', []) if link['path'] == path]
                if len(links) != 1 or not HEX.fullmatch(links[0]['commit']):
                    raise ValueError('Parent gitlink missing or ambiguous')
                link = links[0]
                result['gitlink_commit'] = link['commit']
                result['declared_gitmodules_url'] = link.get('declared_url')
                result['resolved_gitmodules_url'] = link.get('url')
                result['url_relationship'] = ('matches' if link.get('url') == identity(row)[0]
                                              else 'explicit-recipe-url')
                result['status'] = ('gitlink-matched' if link['commit'] == row['commit']
                                    else 'explicit-ref-differs-from-gitlink')
            except ValueError as exc:
                result['reason'] = str(exc)
    unstaged = []
    for row in rows:
        key = identity(row)
        captured = captures.get(key, {})
        if captured.get('status') != 'verified' or not captured.get('git_objects_verified'):
            continue
        for link in captured.get('gitlinks', []):
            if (key, link['path']) not in declared_links:
                unstaged.append({'url': key[0], 'commit': key[1], 'gitlink': link,
                                 'source_kinds': row['source_kinds'],
                                 'status': 'not-an-explicit-git-module-source'})
    return {'schema': 1, 'scope': 'Explicit git_module parent relationships from qualified capture receipts',
            'complete_corresponding_source': False,
            'summary': {'explicit_module_records': sum('git_module' in r['source_kinds'] for r in rows),
                        'owner_relationships': len(results), 'statuses': dict(Counter(r['status'] for r in results)),
                        'other_gitlinks': len(unstaged)},
            'relationships': results, 'other_gitlinks': unstaged,
            'limits': ['This consumes capture receipts; it does not independently re-run Git object verification.',
                       'git_repo and git_module plugins do not recursively fetch/stage gitlinks.',
                       'git_module stages its explicit ref; a different parent gitlink is reported, not silently substituted.',
                       'Other gitlinks are not evidence that builds need their contents; no complete BuildStream evaluation or recursive source closure is claimed.',
                       'Unknown source ordering, staging directories, ambiguous parents and missing captures remain unresolved.']}


def plugin_evidence():
    manifest = json.loads((ROOT / 'packaging/runtime-source-materials.json').read_text())
    archive, = [a for a in manifest['archives'] if a['filename'] == 'buildstream_plugins_community-2.4.0.tar.gz']
    path = ROOT / manifest['local_directory'] / archive['filename']
    if sha(path) != archive['sha256']:
        raise ValueError('Pinned plugin archive checksum mismatch')
    members = {}
    with tarfile.open(path) as tar:
        for name in ('git_repo.py', '_git_utils.py', 'git_module.py', 'git_tag.py'):
            member = tar.getmember('buildstream_plugins_community-2.4.0/src/buildstream_plugins_community/sources/' + name)
            if not member.isfile() or member.size > 1024 * 1024:
                raise ValueError('Unexpected plugin source member')
            members[member.name] = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
    return {'archive': str(path.relative_to(ROOT)), 'sha256': archive['sha256'], 'members': members}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=ROOT / 'packaging/runtime-git-sources.json')
    parser.add_argument('--capture', required=True, type=Path)
    parser.add_argument('--report', required=True, type=Path)
    args = parser.parse_args()
    capture = json.loads(args.capture.read_text())
    verify_inventory_digest(args.inventory, capture)
    report = reconcile(json.loads(args.inventory.read_text()), capture)
    report['inputs'] = {'inventory_sha256': sha(args.inventory), 'capture_sha256': sha(args.capture)}
    report['plugin_evidence'] = plugin_evidence()
    with args.report.open('x') as stream:
        json.dump(report, stream, indent=2)
        stream.write('\n')
    print(json.dumps(report['summary']))


if __name__ == '__main__':
    main()
