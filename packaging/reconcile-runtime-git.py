#!/usr/bin/env python3
"""Reconcile manifest Git pins against locally pinned BuildStream configuration.

Requires the host's PyYAML; performs no network requests or BuildStream builds.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
GNOME = 'gnome-build-meta'
FDSDK = 'freedesktop-sdk'
MAX_RECIPE_NODES = 100000
MAX_RECIPE_DEPTH = 80
MAX_OWNER_INCLUDES = 100


class RecipeLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        self.node_count = getattr(self, 'node_count', 0) + 1
        if self.node_count > MAX_RECIPE_NODES or self.check_event(yaml.AliasEvent):
            raise ValueError('Recipe aliases or excessive nodes are unsupported')
        self.recipe_depth = getattr(self, 'recipe_depth', 0) + 1
        if self.recipe_depth > MAX_RECIPE_DEPTH:
            raise ValueError('Recipe nesting bound exceeded')
        try:
            return super().compose_node(parent, index)
        finally:
            self.recipe_depth -= 1


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def immutable_commit(ref):
    if not isinstance(ref, str):
        raise ValueError('Git ref must be a string')
    if re.fullmatch(r'[0-9a-f]{40}', ref):
        return ref
    match = re.fullmatch(r'[^\s]+-[0-9]+-g([0-9a-f]{40})', ref)
    if match:
        return match[1]
    raise ValueError('Expected full lowercase 40-hex commit or full git-describe commit')


def safe_path(path):
    value = PurePosixPath(path)
    if not path or value.is_absolute() or '..' in value.parts or '\\' in path:
        raise ValueError('Unsafe project member path')
    return path


def read_archive(directory, record):
    path = directory / safe_path(record['filename'])
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32 * 1024**2:
        raise ValueError('Invalid or oversized project archive')
    if sha256(path.read_bytes()) != record['sha256']:
        raise ValueError('Project archive checksum mismatch: ' + record['filename'])
    files, size = {}, 0
    prefix = record['archive_root'] + '/'
    with tarfile.open(path) as archive:
        for member in archive:
            if not member.isfile():
                continue
            if not member.name.startswith(prefix):
                raise ValueError('Archive member outside declared root')
            name = safe_path(member.name[len(prefix):])
            size += member.size
            if member.size > 8 * 1024**2 or size > 128 * 1024**2:
                raise ValueError('Project archive expansion bound exceeded')
            if name in files:
                raise ValueError('Duplicate project archive member')
            files[name] = archive.extractfile(member).read()
    return files


def nodes(value, location=(), budget=None):
    budget = [MAX_RECIPE_NODES] if budget is None else budget
    budget[0] -= 1
    if budget[0] < 0 or len(location) > MAX_RECIPE_DEPTH:
        raise ValueError('Recipe traversal bound exceeded')
    if isinstance(value, dict):
        yield location, value
        for key, item in value.items():
            yield from nodes(item, location + (str(key),), budget)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from nodes(item, location + (str(index),), budget)


def source_pin(node):
    kind = node.get('kind')
    if kind in ('git_repo', 'git_module', 'git_tag'):
        return node.get('url'), node.get('ref')
    if kind == 'go_module':
        return node.get('url'), node.get('ref', {}).get('git-ref')
    if kind == 'git' and 'repo' in node and 'commit' in node:
        return node['repo'], node['commit']
    return None


def expand_url(url, aliases):
    if not isinstance(url, str):
        raise ValueError('Missing source URL')
    alias, separator, suffix = url.partition(':')
    if alias in aliases:
        return aliases[alias] + suffix
    if separator and alias in ('https', 'http', 'git', 'ssh'):
        return url
    raise ValueError('Unknown source URL alias: ' + alias)


def apply_junction_patches(projects, junction):
    records = []
    for source in junction.get('sources', []):
        if source.get('kind') != 'patch_queue':
            continue
        prefix = safe_path(source['path']).rstrip('/') + '/'
        patches = sorted((p, raw) for p, raw in projects[GNOME].items()
                         if p.startswith(prefix) and p.endswith('.patch'))
        if not patches:
            raise ValueError('Empty junction patch queue')
        with tempfile.TemporaryDirectory(prefix='m7-runtime-patches-') as work:
            work = Path(work)
            for name, raw in projects[FDSDK].items():
                target = work / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            for name, raw in patches:
                # Reject paths outside the isolated project before invoking patch.
                headers = re.findall(rb'^(?:---|\+\+\+) (\S+)', raw, re.M)
                for header in headers:
                    if not header.startswith((b'a/', b'b/')):
                        raise ValueError('Unsupported patch path')
                    safe_path(header[2:].decode())
                targets = re.findall(rb'^\+\+\+ b/(\S+)', raw, re.M)
                if not targets:
                    raise ValueError('Patch has no supported target')
                paths = [safe_path(p.decode()) for p in targets]
                before = {p: projects[FDSDK].get(p, b'') for p in paths}
                result = subprocess.run(['patch', '--batch', '--forward', '--fuzz=0', '-p1'],
                                        cwd=work, input=raw, capture_output=True, check=True)
                changed = []
                for path in paths:
                    after = (work / path).read_bytes()
                    projects[FDSDK][path] = after
                    changed.append({'path': path, 'before_sha256': sha256(before[path]),
                                    'after_sha256': sha256(after),
                                    'source_pin_text_changed': bool(re.search(rb'^[+-]\s*(?:ref|url|commit|repo|git-ref):', raw, re.M))})
                records.append({'path': name, 'sha256': sha256(raw), 'files': changed,
                                'application': result.stdout.decode().strip()})
    return records


class Configuration:
    def __init__(self, projects):
        self.projects = projects
        self.used = set()
        self.cache = {}
        self.aliases = {
            GNOME: self.load(GNOME, 'include/aliases.yml')['aliases'],
            FDSDK: self.load(FDSDK, 'include/_private/aliases.yml'),
        }
        self.junction = self.load(GNOME, 'elements/freedesktop-sdk.bst')

    def load(self, project, path):
        safe_path(path)
        self.used.add((project, path))
        key = project, path
        if key not in self.cache:
            self.cache[key] = yaml.load(self.projects[project][path], Loader=RecipeLoader)
        return self.cache[key]

    def walk(self, project, path, chain=(), budget=None):
        budget = [MAX_OWNER_INCLUDES, [MAX_RECIPE_NODES]] if budget is None else budget
        budget[0] -= 1
        if budget[0] < 0 or len(chain) >= MAX_RECIPE_DEPTH:
            raise ValueError('Recipe include bound exceeded')
        key = project, path
        if key in chain:
            raise ValueError('Configuration include cycle')
        chain = chain + (key,)
        for location, node in nodes(self.load(project, path), budget=budget[1]):
            pin = source_pin(node)
            if pin:
                yield {'project': project, 'path': path, 'location': '/'.join(location),
                       'include_chain': [p + ':' + f for p, f in chain],
                       'kind': node['kind'], 'config': node,
                       'url': expand_url(pin[0], self.aliases[project]),
                       'ref': pin[1]}
            includes = node.get('(@)', [])
            for include in [includes] if isinstance(includes, str) else includes:
                if not isinstance(include, str):
                    raise ValueError('Unsupported configuration include')
                child_project = project
                if ':' in include:
                    junction, include = include.split(':', 1)
                    if junction != 'freedesktop-sdk.bst':
                        raise ValueError('Unresolved configuration junction: ' + junction)
                    child_project = FDSDK
                yield from self.walk(child_project, include, chain, budget)

    def owner(self, module):
        path = 'elements/' + safe_path(module)
        override = self.junction.get('config', {}).get('overrides', {}).get(module)
        if override:
            return GNOME, 'elements/' + safe_path(override), module
        if path in self.projects[GNOME]:
            return GNOME, path, None
        return FDSDK, path, None


def reconcile(rows, config, snapshots):
    result = []
    for row in rows:
        source = row['source']
        item = {'source': source, 'owners': row['owners'], 'configuration_evidence': [],
                'git_objects_verified': False, 'recursive_submodule_closure_verified': False}
        try:
            item['commit'] = immutable_commit(source['commit'])
        except ValueError as error:
            item.update(status='unresolved', error=str(error)); result.append(item); continue
        for owner in row['owners']:
            evidence = {'owner': owner}
            try:
                project, path, override = config.owner(owner.split(':', 1)[1])
                candidates = list(config.walk(project, path))
                matches = [v for v in candidates if v['url'] == source['url'] and
                           v['ref'] == source['commit']]
                evidence.update(project=project, element=path, override_from=override,
                                status='matched' if matches else 'unresolved', matches=matches)
                evidence['replaces_junction_elements'] = [old for old, new in
                    config.junction.get('config', {}).get('overrides', {}).items()
                    if project == GNOME and path == 'elements/' + new]
                if not matches:
                    evidence['error'] = 'No exact URL/ref match in owner or reachable includes'
            except (ValueError, KeyError, TypeError, yaml.YAMLError) as error:
                evidence.update(status='unresolved', error=str(error))
            item['configuration_evidence'].append(evidence)
        item['status'] = ('configuration-pin-matched' if item['configuration_evidence'] and
                          all(e['status'] == 'matched' for e in item['configuration_evidence']) else 'unresolved')
        item['matching_project_snapshots'] = [s for s in snapshots if s.get('revision') == item['commit']
                                            and s.get('git_url') == source['url']]
        kinds = {m['kind'] for e in item['configuration_evidence'] for m in e.get('matches', [])}
        item['source_kinds'] = sorted(kinds)
        item['submodule_concern'] = ('explicit git_module pin; parent gitlink and nested modules unverified'
                                    if 'git_module' in kinds else
                                    'repository trees not inspected for gitlinks; configuration match is not recursive source closure')
        result.append(item)
    return result


def archive_git_url(url):
    match = re.fullmatch(r'(https://[^/]+/.+)/-/archive/[0-9a-f]{40}/[^/]+', url)
    if match:
        return match[1] + '.git'
    match = re.fullmatch(r'https://codeload.github.com/([^/]+/[^/]+)/tar.gz/[0-9a-f]{40}', url)
    return 'https://github.com/' + match[1] + '.git' if match else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists() or args.output.is_symlink() or args.report.exists() or args.report.is_symlink():
        parser.error('Output directory and report must be new')
    root = args.root
    inventory_path = root / 'packaging/runtime-source-archives.json'
    materials_path = root / 'packaging/runtime-source-materials.json'
    inventory = json.loads(inventory_path.read_bytes())
    materials = json.loads(materials_path.read_bytes())
    # Reconcile inventory against raw manifests instead of trusting stale row counts.
    actual = {}
    for manifest in inventory['manifests']:
        raw = (root / 'build-native-m7-sources/runtime' / safe_path(manifest['filename'])).read_bytes()
        if sha256(raw) != manifest['sha256']:
            raise ValueError('Manifest checksum mismatch')
        for module in json.loads(raw)['modules']:
            for source in module.get('sources', []):
                if source['type'] == 'git':
                    source = {k: v for k, v in source.items() if k != 'x-cpe'}
                    key = json.dumps(source, sort_keys=True)
                    actual.setdefault(key, set()).add(manifest['filename'] + ':' + module['name'])
    rows = [r for r in inventory['other_sources'] if r['source']['type'] == 'git']
    expected = {json.dumps(r['source'], sort_keys=True): set(r['owners']) for r in rows}
    if len(expected) != len(rows) or actual != expected:
        raise ValueError('Manifest Git rows/owners differ from inventory')
    projects, snapshots = {}, []
    for record in materials['archives']:
        files = read_archive(root / materials['local_directory'], record)
        projects[record['name']] = files
        snapshots.append({k: record[k] for k in ('name', 'filename', 'sha256', 'revision') if k in record} |
                         {'git_url': archive_git_url(record['url']),
                          'qualification': 'hash-verified upstream archive, not Git object/tree verification'})
    junction = yaml.load(projects[GNOME]['elements/freedesktop-sdk.bst'], Loader=RecipeLoader)
    fdrecord = next(s for s in snapshots if s['name'] == FDSDK)
    if immutable_commit(junction['sources'][0]['ref']) != fdrecord['revision']:
        raise ValueError('FDSDK snapshot does not match GNOME junction pin')
    patches = apply_junction_patches(projects, junction)
    config = Configuration(projects)
    sources = reconcile(rows, config, snapshots)
    for project in (GNOME, FDSDK):
        config.load(project, 'project.conf')
    plugin_project = 'buildstream_plugins_community-2.4.0'
    plugin_evidence = [p for p in projects[plugin_project] if p.endswith(
        ('/git_repo.py', '/git_module.py', '/go_module.py', '/cargo2.py', '/_git_utils.py'))]
    args.output.mkdir(parents=True)
    evidence = []
    for project, path in sorted(config.used):
        raw = projects[project][path]
        destination = args.output / project / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        evidence.append({'project': project, 'path': path, 'sha256': sha256(raw)})
    for patch in patches:
        destination = args.output / GNOME / patch['path']
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(projects[GNOME][patch['path']])
    for path in plugin_evidence:
        raw = projects[plugin_project][path]
        destination = args.output / plugin_project / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
        evidence.append({'project': plugin_project, 'path': path, 'sha256': sha256(raw)})
    summary = {'git_rows': len(sources), 'manifest_owner_associations': sum(len(r['owners']) for r in sources),
               'statuses': dict(Counter(r['status'] for r in sources)),
               'source_kinds': dict(Counter(k for r in sources for k in r.get('source_kinds', []))),
               'rows_with_project_snapshot': sum(bool(r.get('matching_project_snapshots')) for r in sources),
               'rows_with_inherited_pin': sum(any(len(m['include_chain']) > 1 for e in r['configuration_evidence']
                                                   for m in e.get('matches', [])) for r in sources),
               'rows_replacing_junction_elements': sum(any(e.get('replaces_junction_elements')
                                                   for e in r['configuration_evidence']) for r in sources),
               'configuration_files': len(evidence)}
    report = {'schema': 1, 'scope': 'Exact manifest Git pins matched to reachable project configuration; not a BuildStream evaluation or Git source mirror',
              'complete_corresponding_source': False, 'summary': summary,
              'limits': {'max_recipe_nodes': MAX_RECIPE_NODES, 'max_recipe_depth': MAX_RECIPE_DEPTH,
                         'max_include_visits_per_owner': MAX_OWNER_INCLUDES,
                         'max_traversed_nodes_per_owner': MAX_RECIPE_NODES, 'yaml_aliases': 'rejected'},
              'inputs': {'inventory_sha256': sha256(inventory_path.read_bytes()),
                         'materials_sha256': sha256(materials_path.read_bytes()), 'manifests': inventory['manifests']},
              'project_snapshots': snapshots, 'junction_patches': patches,
              'configuration_files': evidence, 'sources': sources,
              'remaining': ['No Git object fetch, commit/tree verification, source export or offline checkout performed.',
                            'Conditional and composition semantics are recorded as reachable evidence, not fully evaluated.',
                            'Explicit git_module pins do not verify parent gitlinks, nested submodules or LFS.',
                            'Project snapshot archive matches do not replace Git object verification.',
                            'No runtime rebuild, installed application change or release qualification.']}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open('x') as handle:
        json.dump(report, handle, indent=2); handle.write('\n')
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
