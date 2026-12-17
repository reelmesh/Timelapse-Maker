#!/usr/bin/env python3
"""Retain local runtime sources as inert hashed blobs and path/link metadata."""
import argparse
from collections import Counter
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile
from uuid import uuid4

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE = 32 * 1024**2
MAX_CONTENT = 128 * 1024**2
MAX_MEMBER = 8 * 1024**2
_spec = importlib.util.spec_from_file_location('source_io', Path(__file__).with_name('collect-cargo-sources.py'))
_io = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_io)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or '..' in path.parts or str(path) != value:
        raise ValueError('Noncanonical relative source path')
    return value


def read_regular(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError('Expected a bounded regular file')
        data = handle.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError('File grew beyond bound')
        return data


class RecipeLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        self.node_count = getattr(self, 'node_count', 0) + 1
        if self.node_count > 100000 or self.check_event(yaml.AliasEvent):
            raise ValueError('Recipe aliases or excessive nodes are unsupported')
        self.recipe_depth = getattr(self, 'recipe_depth', 0) + 1
        if self.recipe_depth > 80:
            raise ValueError('Recipe nesting bound exceeded')
        try:
            return super().compose_node(parent, index)
        finally:
            self.recipe_depth -= 1


class Project:
    def __init__(self, pin, directory):
        self.pin = pin
        name = safe_path(pin['filename'])
        if '/' in name:
            raise ValueError('Archive filename must be a basename')
        raw = read_regular(directory / name, MAX_ARCHIVE)
        if len(raw) != pin['size'] or digest(raw) != pin['sha256']:
            raise ValueError('Project archive integrity mismatch')
        root = safe_path(pin['archive_root'])
        self.members, self.cache = {}, {}
        total = 0
        with tarfile.open(fileobj=io.BytesIO(raw), mode='r|gz') as archive:
            for count, member in enumerate(archive, 1):
                name = safe_path(member.name.rstrip('/'))
                if name == root and member.isdir():
                    continue
                if not name.startswith(root + '/'):
                    raise ValueError('Archive member outside pinned project root')
                name = name[len(root) + 1:]
                total += member.size
                if count > 15000 or total > MAX_CONTENT or member.size > MAX_MEMBER:
                    raise ValueError('Project archive exceeds bounds')
                if name in self.members:
                    raise ValueError('Duplicate archive member')
                entry = {'path': name, 'mode': member.mode}
                if member.isfile():
                    data = archive.extractfile(member).read(MAX_MEMBER + 1)
                    if len(data) != member.size:
                        raise ValueError('Truncated archive member')
                    entry.update(type='file', bytes=len(data), sha256=digest(data), data=data)
                elif member.isdir():
                    entry.update(type='directory')
                elif member.issym():
                    # Links stay inert metadata, including absolute/bootstrap-root targets.
                    entry.update(type='symlink', target=member.linkname,
                                 target_sha256=digest(member.linkname.encode()))
                else:
                    raise ValueError('Unsupported archive member type')
                self.members[name] = entry
        for name in self.members:
            for parent in PurePosixPath(name).parents:
                if str(parent) in self.members and self.members[str(parent)]['type'] != 'directory':
                    raise ValueError('Archive member nested under a non-directory')

    def definitions(self, path, seen=None):
        path = safe_path(path)
        seen = set() if seen is None else seen
        if path in seen:
            return [], set()
        if len(seen) >= 100:
            raise ValueError('Recipe include bound exceeded')
        member = self.members.get(path)
        if member is None:
            return [], set()
        if member['type'] != 'file':
            raise ValueError('Recipe is not a regular file')
        seen.add(path)
        if path not in self.cache:
            self.cache[path] = yaml.load(member['data'], Loader=RecipeLoader)
        found, evidence = [], {path}

        def visit(node, depth=0):
            if depth > 80:
                raise ValueError('Recipe nesting bound exceeded')
            if isinstance(node, list):
                for child in node:
                    visit(child, depth + 1)
            elif isinstance(node, dict):
                if node.get('kind') in ('local', 'patch', 'patch_queue', 'git', 'git_repo'):
                    found.append({'definition': path, 'source': node})
                for key, child in node.items():
                    if key == '(@)':
                        for include in child if isinstance(child, list) else [child]:
                            if not isinstance(include, str) or ':' in include:
                                continue
                            definitions, paths = self.definitions(include, seen)
                            found.extend(definitions)
                            evidence.update(paths)
                    else:
                        visit(child, depth + 1)
        visit(self.cache[path])
        return found, evidence

    def aliases(self):
        aliases, evidence, seen = {}, set(), set()

        def read(path, alias_scope=False):
            if ':' in path:
                return
            safe_path(path)
            key = path, alias_scope
            if key in seen:
                return
            if len(seen) >= 100:
                raise ValueError('Alias include bound exceeded')
            seen.add(key)
            member = self.members.get(path)
            if member is None:
                return
            if member['type'] != 'file':
                raise ValueError('Alias recipe is not a regular file')
            evidence.add(path)
            if path not in self.cache:
                self.cache[path] = yaml.load(member['data'], Loader=RecipeLoader)
            visit(self.cache[path], alias_scope)

        def visit(node, alias_scope):
            if not isinstance(node, dict):
                return
            includes = node.get('(@)', [])
            for path in includes if isinstance(includes, list) else [includes]:
                if isinstance(path, str):
                    read(path, alias_scope)
            if alias_scope:
                for key, value in node.items():
                    if key == '(@)' or not isinstance(value, str):
                        continue
                    if key in aliases and aliases[key] != value:
                        raise ValueError('Conflicting local URL aliases')
                    aliases[key] = value
            else:
                visit(node.get('aliases'), True)

        read('project.conf')
        return aliases, evidence

    def git_identities(self, definitions):
        identities, evidence, unsupported = set(), set(), []
        for entry in definitions:
            source = entry['source']
            if source['kind'] not in ('git', 'git_repo'):
                continue
            url = source.get('url', source.get('repo'))
            ref = source.get('ref', source.get('commit'))
            if not isinstance(url, str) or not isinstance(ref, str):
                unsupported.append(entry)
                continue
            if '://' not in url:
                alias, separator, suffix = url.partition(':')
                aliases, paths = self.aliases()
                evidence.update(paths)
                if not separator or alias not in aliases:
                    unsupported.append(entry)
                    continue
                url = aliases[alias] + suffix
            identities.add((url, ref))
        return identities, evidence, unsupported

    def material(self, path):
        safe_path(path)
        if path not in self.members:
            return []
        return [self.members[name] for name in sorted(self.members)
                if name == path or name.startswith(path + '/')]


def matches(source, definition):
    kind, path = definition.get('kind'), definition.get('path')
    if source['type'] == 'dir':
        return kind == 'local' and path == source['path']
    if kind == 'patch':
        return path == source['path']
    return (kind == 'patch_queue' and isinstance(path, str)
            and str(PurePosixPath(source['path']).parent) == path
            and source['path'].endswith('.patch'))


def retain_blob(data, directory):
    name = digest(data)
    fd = _io.open_directory(directory)
    temporary = None
    try:
        try:
            existing = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            with os.fdopen(existing, 'rb') as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != len(data) or digest(handle.read(MAX_MEMBER + 1)) != name:
                    raise ValueError('Retained blob differs from archive')
            return name
        temporary = '.local-' + uuid4().hex
        output = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644, dir_fd=fd)
        with os.fdopen(output, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.fsync(fd)
        return name
    finally:
        if temporary:
            os.unlink(temporary, dir_fd=fd)
        os.close(fd)


def reconcile(inventory, projects, output):
    records = []
    for row in inventory['other_sources']:
        source = row['source']
        if source['type'] not in ('patch', 'dir'):
            continue
        safe_path(source['path'])
        contexts, rejected = [], []
        for project in projects:
            material = project.material(source['path'])
            if not material:
                continue
            owners, evidence, definitions, git_evidence = [], set(), [], []
            for owner in row['owners']:
                module = safe_path(owner.split(':', 1)[1])
                found, paths = project.definitions('elements/' + module)
                matched = [entry for entry in found if matches(source, entry['source'])]
                if not matched:
                    continue
                expected = {(item['source']['url'], item['source']['commit'])
                            for item in inventory['other_sources']
                            if item['source']['type'] == 'git' and owner in item['owners']}
                identities, alias_paths, unsupported = project.git_identities(found)
                if unsupported or (expected and not identities) or not identities.issubset(expected):
                    rejected.append({'project': project.pin['name'], 'owner': owner,
                                     'reason': 'Owner Git URL/commit evidence missing or different',
                                     'expected_git_identities': sorted(expected),
                                     'recipe_git_identities': sorted(identities),
                                     'unsupported_git_definitions': unsupported})
                    continue
                evidence.update(alias_paths)
                git_evidence.append({'owner': owner, 'matched_recipe_identities': sorted(identities),
                                     'manifest_only_identities_not_validated_here': sorted(expected - identities)})
                owners.append(owner)
                evidence.update(paths)
                for entry in matched:
                    if entry not in definitions:
                        definitions.append(entry)
            if not owners:
                continue
            retained = []
            for member in material:
                entry = {key: value for key, value in member.items() if key != 'data'}
                if member['type'] == 'file':
                    retain_blob(member['data'], output / 'blobs')
                retained.append(entry)
            proof = []
            for path in sorted(evidence):
                member = project.members[path]
                proof.append({'path': path, 'sha256': retain_blob(member['data'], output / 'blobs')})
            contexts.append({'project': project.pin['name'], 'revision': project.pin['revision'],
                             'archive_sha256': project.pin['sha256'], 'owners': owners,
                             'definitions': definitions, 'recipe_evidence': proof, 'git_identity_evidence': git_evidence,
                             'members': retained,
                             'tree_sha256': digest(json.dumps(retained, sort_keys=True, separators=(',', ':')).encode())})
        covered = {owner for context in contexts for owner in context['owners']}
        counts = Counter(owner for context in contexts for owner in context['owners'])
        missing = sorted(set(row['owners']) - covered)
        ambiguous = sorted(owner for owner, count in counts.items() if count > 1)
        records.append({'source': source, 'owners': row['owners'], 'contexts': contexts,
                        'rejected_contexts': rejected, 'unresolved_owners': missing,
                        'multiple_context_owners': ambiguous,
                        'status': 'unresolved' if missing else 'multiple-contexts-retained' if ambiguous else 'verified'})
    return {'schema': 1, 'scope': 'Inert local source materials; not an executable BuildStream graph or complete runtime closure.',
            'complete_corresponding_source': False, 'projects': [project.pin for project in projects],
            'local_directory': str(output), 'sources': records,
            'summary': {'sources': len(records), 'statuses': dict(Counter(row['status'] for row in records)),
                        'contexts': sum(len(row['contexts']) for row in records),
                        'contexts_with_manifest_only_git': sum(
                            any(e['manifest_only_identities_not_validated_here'] for e in context['git_identity_evidence'])
                            for row in records for context in row['contexts'])}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=ROOT / 'packaging/runtime-source-archives.json')
    parser.add_argument('--pins', type=Path, default=ROOT / 'packaging/runtime-source-materials.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'build-native-m7-sources/runtime-local')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if args.report.exists() or args.report.is_symlink():
        parser.error('Report destination must be new')
    pins_raw = read_regular(args.pins, MAX_MEMBER)
    pins = json.loads(pins_raw)
    if len(pins['archives']) > 16:
        raise ValueError('Project count exceeds bound')
    inventory_raw = read_regular(args.inventory, MAX_CONTENT)
    projects = []
    expanded = 0
    for pin in pins['archives']:
        project = Project(pin, ROOT / pins['local_directory'])
        expanded += sum(member.get('bytes', 0) for member in project.members.values())
        if expanded > MAX_CONTENT:
            raise ValueError('Aggregate project content exceeds bound')
        projects.append(project)
    result = reconcile(json.loads(inventory_raw), projects, args.output)
    result['inventory_sha256'] = digest(inventory_raw)
    result['pins_sha256'] = digest(pins_raw)
    result['limits'] = {'max_projects': 16, 'max_archive_bytes': MAX_ARCHIVE,
                        'max_member_bytes': MAX_MEMBER, 'max_total_content_bytes': MAX_CONTENT,
                        'max_archive_members': 15000, 'max_recipe_nodes': 100000,
                        'max_recipe_depth': 80, 'max_includes_per_owner': 100}
    result['yaml_parser'] = {'name': 'PyYAML SafeLoader (aliases rejected)', 'version': yaml.__version__}
    try:
        result['local_directory'] = str(args.output.relative_to(ROOT))
    except ValueError:
        pass
    with args.report.open('x') as handle:
        json.dump(result, handle, indent=2)
        handle.write('\n')
    print(json.dumps(result['summary']))


if __name__ == '__main__':
    main()
