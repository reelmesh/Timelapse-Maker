#!/usr/bin/env python3
"""Inspect pinned runtime rebuild prerequisites without extracting or executing them."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
MAX_INPUT = 16 * 1024**2
MAX_MEMBER = 1024**2
SELECTED = {
    'gnome-build-meta': ['project.conf', 'elements/freedesktop-sdk.bst',
        'elements/sdk.bst', 'elements/sdk-platform.bst', 'elements/flatpak/runtimes-repo.bst',
        'elements/flatpak/platform/manifest.bst', 'elements/flatpak/sdk/manifest.bst',
        '.gitlab-ci/arch.yml', '.gitlab-ci/scripts/build_elements.sh'],
    'freedesktop-sdk': ['project.conf', 'elements/components/buildstream2.bst',
        'elements/components/buildbox.bst', 'elements/bootstrap/base-sdk/binary-seed-x86_64.bst'],
    'freedesktop-sdk-docker-images': ['elements/freedesktop-sdk.bst'],
    'buildstream': ['pyproject.toml', 'requirements/requirements.txt'],
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def bounded(path, limit=MAX_INPUT):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f'Not a bounded regular file: {path}')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Input grew beyond bound')
    return data


def file_hash(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_INPUT:
        raise ValueError('Not a bounded archive file')
    value, size = hashlib.sha256(), 0
    with path.open('rb') as stream:
        while chunk := stream.read(1024**2):
            size += len(chunk)
            if size > MAX_INPUT:
                raise ValueError('Archive grew beyond input budget')
            value.update(chunk)
    return size, value.hexdigest()


def contained(root, relative):
    p = PurePosixPath(relative)
    if p.is_absolute() or '..' in p.parts or not p.parts:
        raise ValueError('Unsafe material path')
    result = root / relative
    if not result.resolve().is_relative_to(root.resolve()):
        raise ValueError('Material escapes workspace')
    return result


def archive_evidence(root, pins):
    evidence, texts = [], {}
    directory = contained(root, pins['local_directory'])
    for record in pins['archives']:
        path = contained(directory, record['filename'])
        size, checksum = file_hash(path)
        if size != record['size'] or checksum != record['sha256']:
            raise ValueError(f'Project archive checksum mismatch: {record["name"]}')
        members = {}
        wanted = SELECTED.get(record['name'], [])
        with tarfile.open(path) as archive:
            all_members = []
            unpacked_bytes = 0
            for member in archive:
                all_members.append(member)
                if member.size < 0 or member.issparse():
                    raise ValueError('Invalid or sparse archive member')
                unpacked_bytes += member.size
                if unpacked_bytes > 32 * 1024**2:
                    raise ValueError('Archive expanded-size budget exceeded')
                if len(all_members) > 20000:
                    raise ValueError('Archive member budget exceeded')
            for relative in wanted:
                name = record['archive_root'] + '/' + relative
                found = [m for m in all_members if m.name == name]
                if len(found) != 1 or not found[0].isfile() or found[0].size > MAX_MEMBER:
                    raise ValueError(f'Invalid or ambiguous recipe member: {name}')
                value = archive.extractfile(found[0]).read(MAX_MEMBER + 1)
                if len(value) > MAX_MEMBER:
                    raise ValueError('Recipe member byte budget exceeded')
                texts[(record['name'], relative)] = value.decode('utf-8')
                members[relative] = {'sha256': digest(value), 'bytes': len(value)}
        evidence.append({'name': record['name'], 'revision': record.get('revision'),
                         'sha256': checksum, 'bytes': size, 'members': members})
    return evidence, texts


def scalar(text, key):
    found = re.findall(r'^\s*' + re.escape(key) + r':\s*([^\n#]+)', text, re.M)
    if len(found) != 1:
        raise ValueError(f'Expected one {key} declaration')
    return found[0].strip().strip('\"\'')


def check_receipts(inventory_raw, captures_raw, modules):
    inventory = json.loads(inventory_raw)
    captures = json.loads(captures_raw)
    if captures.get('inventory_sha256') != digest(inventory_raw):
        raise ValueError('Git capture inventory checksum mismatch')
    if modules['inputs']['inventory_sha256'] != digest(inventory_raw) or modules['inputs']['capture_sha256'] != digest(captures_raw):
        raise ValueError('Module relationship receipt is stale')
    expected = {(r['source']['url'], r['commit']) for r in inventory['sources']}
    results = {(r['url'], r['commit']): r for r in captures['sources']}
    if len(results) != len(captures['sources']) or results.keys() - expected:
        raise ValueError('Duplicate or unknown capture identity')
    verified = {k for k, r in results.items() if r['status'] == 'verified' and r['git_objects_verified']}
    return {'inventory_records': len(inventory['sources']), 'distinct_identities': len(expected),
            'verified_identities': len(verified), 'unverified_identities': len(expected - verified),
            'covered_records': sum((r['source']['url'], r['commit']) in verified for r in inventory['sources']),
            'module_relationships': modules['summary'],
            'verification_scope': 'Receipt binding only; Git objects are not rehashed by this preparation audit.'}


def segmented_evidence(root, captures):
    records = []
    for row in captures['sources']:
        if row.get('representation') != 'segmented-git':
            continue
        evidence = row['segmented_evidence']
        raw = bounded(contained(root, evidence['path']))
        if digest(raw) != evidence['sha256']:
            raise ValueError('Segmented Git evidence checksum mismatch')
        receipt = json.loads(raw)
        if any(receipt.get('identity', {}).get(key) != row[key] for key in ('url', 'commit')):
            raise ValueError('Segmented Git evidence identity mismatch')
        if row.get('status') == 'verified' and receipt.get('git_objects_verified') is not True:
            raise ValueError('Segmented Git evidence is not verified')
        records.append({'url': row['url'], 'commit': row['commit'], **evidence,
                        'scope': 'Bound receipt only; object graph not reevaluated by preparation audit.'})
    return records


def prepare(root, captures_path, modules_path, workspace):
    workspace = workspace.resolve()
    if workspace.exists() or not workspace.is_relative_to(root.resolve()) or workspace == root.resolve():
        raise ValueError('Planned rebuild directory must be a new workspace child')
    inputs = {}
    def load(path):
        raw = bounded(path); inputs[str(path.relative_to(root))] = digest(raw)
        return json.loads(raw), raw
    pins, _ = load(root/'packaging/runtime-source-materials.json')
    evidence, texts = archive_evidence(root, pins)
    archives, _ = load(root/'packaging/runtime-source-archives.json')
    local, _ = load(root/'packaging/runtime-local-sources.json')
    oci, _ = load(root/'packaging/runtime-oci-materials.json')
    _, git_raw = load(root/'packaging/runtime-git-sources.json')
    _, capture_raw = load(captures_path)
    modules, _ = load(modules_path)
    coverage = check_receipts(git_raw, capture_raw, modules)
    segmented = segmented_evidence(root, json.loads(capture_raw))
    bootstrap = next(i for i in oci['images'] if i['name'] == 'bootstrap')
    expected_bootstrap = scalar(texts['freedesktop-sdk', 'elements/bootstrap/base-sdk/binary-seed-x86_64.bst'], 'ref')
    if bootstrap['resolved_manifest'] != 'sha256:' + expected_bootstrap or expected_bootstrap != pins['bootstrap_x86_64']['oci_ref_sha256']:
        raise ValueError('Bootstrap recipe and OCI manifest pin disagree')
    bootstrap_evidence = []
    for hash_value in (bootstrap['resolved_manifest'].removeprefix('sha256:'), bootstrap['config']['digest'].removeprefix('sha256:')):
        if not re.fullmatch('[0-9a-f]{64}', hash_value):
            raise ValueError('Invalid OCI digest')
        path = root/'build-native-m7-sources/runtime-oci'/(hash_value+'.json')
        value = bounded(path)
        if digest(value) != hash_value:
            raise ValueError('OCI metadata digest mismatch')
        bootstrap_evidence.append({'path': str(path.relative_to(root)), 'sha256': hash_value})
        if hash_value == expected_bootstrap:
            manifest = json.loads(value)
            if manifest['config'] != bootstrap['config'] or manifest['layers'] != bootstrap['layers']:
                raise ValueError('Bootstrap OCI descriptors disagree with receipt')
    layer = contained(root, bootstrap['layer_material'])
    layer_present = not layer.is_symlink() and layer.is_file() and layer.stat().st_size == bootstrap['layer_bytes']
    tools = {name: shutil.which(name) for name in ('bst', 'buildbox-run', 'buildbox-casd', 'bwrap', 'git', 'patch')}
    blockers = ['Effective BuildStream graph and source staging have not been evaluated.',
                'Captured Git/archive/local materials are not imported into an isolated BuildStream source cache.',
                'Bootstrap layer bytes must be reverified before unpacking or executing the image.',
                'Pinned build tool environment and sandbox capabilities have not been qualified under existing guards.']
    if modules['summary'].get('statuses', {}).get('unresolved', 0):
        blockers.append('Explicit module parent relationships remain unresolved.')
    if coverage['unverified_identities']:
        blockers.append(f'{coverage["unverified_identities"]} Git source identities remain unverified.')
    if local['summary']['statuses'].get('multiple-contexts-retained'):
        blockers.append(f'{local["summary"]["statuses"]["multiple-contexts-retained"]} local source records have unresolved project contexts.')
    if not layer_present:
        blockers.append('Pinned bootstrap layer is absent or has the wrong size.')
    if any(not tools[t] for t in ('bst', 'buildbox-run', 'buildbox-casd')):
        blockers.append('BuildStream/BuildBox executables are missing from the current PATH.')
    return {'schema': 1, 'scope': 'Read-only runtime rebuild preparation; no extraction, graph evaluation, build or installation',
        'ready_for_runtime_build': False, 'complete_corresponding_source': False,
        'inputs': inputs, 'project_archives': evidence,
        'tool_recipe': {'gnome_minimum': scalar(texts['gnome-build-meta', 'project.conf'], 'min-version'),
            'freedesktop_minimum': scalar(texts['freedesktop-sdk', 'project.conf'], 'min-version'),
            'buildstream_ref': scalar(texts['freedesktop-sdk', 'elements/components/buildstream2.bst'], 'ref'),
            'buildbox_ref': scalar(texts['freedesktop-sdk', 'elements/components/buildbox.bst'], 'ref'),
            'python_requirement': tomllib.loads(texts['buildstream', 'pyproject.toml'])['project']['requires-python'],
            'build_requirements': tomllib.loads(texts['buildstream', 'pyproject.toml'])['build-system']['requires'],
            'runtime_requirements_lock': texts['buildstream', 'requirements/requirements.txt'].splitlines(),
            'plugin_sources': [e['name'] for e in evidence if e['name'].startswith('buildstream_plugin') or e['name']=='buildstream-plugins'],
            'host_python': sys.version.split()[0], 'host_paths_only_not_version_qualification': tools,
            'historical_ci_image_proven': False},
        'source_coverage': coverage, 'segmented_git_receipts': segmented, 'archive_collection_prior_receipt': archives['collection'],
        'local_source_summary': local['summary'],
        'bootstrap': {'metadata_verified': bootstrap_evidence, 'layer_size_present': layer_present,
            'layer_hash_rechecked': False, 'prior_layer_hash_verification': bootstrap.get('layer_hashes_verified', False),
            'note': 'Large layer is not rehashed, unpacked or run by this bounded preparation audit.'},
        'isolated_plan': {'root': str(workspace), 'created': False,
            'directories': ['project', 'toolchain', 'config', 'cache', 'logs', 'artifacts'],
            'environment': {key: str(workspace/name) for key, name in [('XDG_CONFIG_HOME','config'),('XDG_CACHE_HOME','cache')]},
            'architecture': 'x86_64', 'x86_64_v3': False,
            'source_graph_targets': ['sdk-platform.bst', 'sdk.bst'],
            'manifest_targets': ['flatpak/platform/manifest.bst', 'flatpak/sdk/manifest.bst'],
            'packaging_target_later': 'flatpak/runtimes-repo.bst',
            'sequence': ['Qualify pinned isolated BuildStream/BuildBox environment and resource admission.',
                'Stage exact GNOME/FDSDK projects, junction patches and plugin sources without modifying originals.',
                'Disable remote execution and artifact push; explicitly control source/cache network access.',
                'Evaluate effective graph/options and resolve local contexts before source-cache import.',
                'Check offline source staging and bootstrap integrity, then admit one guarded build target at a time.',
                'Compare generated module manifests and qualify an isolated result; do not install or publish.']},
        'blockers': blockers,
        'limits': ['Generated Platform/SDK manifests are inventories, not runnable BuildStream or Flatpak-builder projects.',
            'This audit is not a complete BuildStream evaluator or dependency solver.',
            'Historical CI image/toolchain and bootstrap source-to-binary reproducibility remain unproven.',
            'Installed foundation/development builds, GUI/CLI/MCP behavior and user settings are untouched.']}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--git-captures', type=Path, default=ROOT/'packaging/runtime-git-captures.json')
    p.add_argument('--git-modules', type=Path, default=ROOT/'packaging/runtime-git-modules.json')
    p.add_argument('--workspace', type=Path, default=ROOT/'build-native-m7-runtime-rebuild')
    p.add_argument('--report', type=Path, required=True)
    args = p.parse_args()
    report = prepare(ROOT, args.git_captures.resolve(), args.git_modules.resolve(), args.workspace)
    with args.report.open('x') as stream:
        json.dump(report, stream, indent=2); stream.write('\n')
    print(json.dumps({'ready_for_runtime_build': False, 'blockers': report['blockers']}))


if __name__ == '__main__':
    main()
