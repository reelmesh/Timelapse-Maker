#!/usr/bin/env python3
"""Stage pinned runtime projects without fetching, importing plugins or building."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE = 16 * 1024**2
MAX_EXPANDED = 32 * 1024**2
MAX_MEMBERS = 20000


def sha(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024**2):
            value.update(chunk)
    return value.hexdigest()


def relative(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or '..' in path.parts or str(path) != name:
        raise ValueError('Noncanonical or escaping path')
    return path


def contained(root, name):
    path = root / relative(name)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Path escapes material root')
    return path


def inspect_archive(path, record):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
        raise ValueError('Not a bounded regular archive')
    if path.stat().st_size != record['size'] or sha(path) != record['sha256']:
        raise ValueError('Archive checksum mismatch')
    # Bound PAX/GNU extended headers before tarfile can allocate them.
    with gzip.open(path, 'rb') as stream:
        raw = stream.read(MAX_EXPANDED + 1)
    if len(raw) > MAX_EXPANDED:
        raise ValueError('Archive expanded tar stream exceeds bound')
    prefix = str(relative(record['archive_root']))
    members, expanded = {}, 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for member in archive:
            if len(members) >= MAX_MEMBERS or member.size < 0 or member.issparse():
                raise ValueError('Archive member bound or sparse entry')
            name = member.name.rstrip('/') if member.isdir() else member.name
            relative(name)
            if name != prefix and not name.startswith(prefix + '/'):
                raise ValueError('Archive member outside expected root')
            name = name[len(prefix):].lstrip('/')
            if not name:
                if not member.isdir():
                    raise ValueError('Archive root is not a directory')
                name = '.'
            if name in members or member.mode & 0o7000:
                raise ValueError('Duplicate member or special mode')
            if not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError('Unsupported archive entry')
            expanded += member.size
            if expanded > MAX_EXPANDED or member.size > MAX_ARCHIVE:
                raise ValueError('Archive expanded-size bound')
            members[name] = member
    links = {name for name, member in members.items() if member.issym()}
    for name, member in members.items():
        if any(str(parent) in members and not members[str(parent)].isdir()
               for parent in PurePosixPath(name).parents):
            raise ValueError('Archive writes through a non-directory parent')
        if member.issym():
            target = PurePosixPath(member.linkname)
            if not member.linkname or target.is_absolute():
                raise ValueError('Absolute or empty symlink')
            parts = list(PurePosixPath(name).parent.parts)
            for part in target.parts:
                if part == '..':
                    if not parts:
                        raise ValueError('Symlink escapes project')
                    parts.pop()
                elif part != '.':
                    parts.append(part)
                # shortcut: chained links require a full resolver if future archives use them.
                if '/'.join(parts) in links:
                    raise ValueError('Chained archive symlink is unsupported')
    return raw, members


def extract_project(archive_path, record, destination):
    raw, members = inspect_archive(archive_path, record)
    destination.mkdir()
    for name, member in sorted(members.items(), key=lambda item: (len(PurePosixPath(item[0]).parts), item[0])):
        if member.isdir() and name != '.':
            (destination/name).mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for name, member in members.items():
            path = destination/name
            if member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, path.open('xb') as target:
                    remaining = member.size
                    while remaining:
                        chunk = source.read(min(1024**2, remaining))
                        if not chunk:
                            raise ValueError('Truncated archive member')
                        target.write(chunk); remaining -= len(chunk)
                path.chmod(member.mode & 0o777)
    for name, member in members.items():
        if member.issym():
            path = destination/name; path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(member.linkname)
    for name, member in members.items():
        if member.isdir():
            (destination/name).chmod(member.mode & 0o777)
    return {'archive_sha256': record['sha256'], 'members': len(members),
            'expanded_bytes': sum(m.size for m in members.values()),
            'symlinks': {n: m.linkname for n, m in members.items() if m.issym()}}


def regular(root, name):
    path = contained(root, name)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
        raise ValueError('Expected bounded regular source file')
    for parent in path.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError('Source path traverses symlink')
    return path


def apply_recorded_patches(root, projects, evidence):
    gnome, fd = projects/'gnome-build-meta', projects/'freedesktop-sdk'
    actual = sorted(str(p.relative_to(gnome)) for p in (gnome/'patches/freedesktop-sdk').glob('*.patch'))
    if actual != sorted(p['path'] for p in evidence):
        raise ValueError('Junction patch queue differs from recorded patches')
    for patch in evidence:
        patch_file = regular(gnome, patch['path'])
        if sha(patch_file) != patch['sha256']:
            raise ValueError('Junction patch checksum mismatch')
        raw = patch_file.read_bytes()
        expected = sorted(change['path'] for change in patch['files'])
        headers = {}
        for marker, prefix in ((b'---', b'a/'), (b'+++', b'b/')):
            names = re.findall(rb'^' + re.escape(marker) + rb' (\S+)', raw, re.M)
            if not all(name.startswith(prefix) for name in names):
                raise ValueError('Unsupported junction patch header')
            headers[marker] = [str(relative(name[2:].decode())) for name in names]
            if sorted(headers[marker]) != expected:
                raise ValueError('Junction patch targets differ from receipt')
        for before, after in re.findall(rb'^diff --git (\S+) (\S+)$', raw, re.M):
            if before not in [b'a/'+name.encode() for name in expected] or after not in [b'b/'+name.encode() for name in expected]:
                raise ValueError('Unexpected Git patch path')
        if re.search(rb'^Index:|^diff (?!\-\-git )', raw, re.M):
            raise ValueError('Unsupported alternate patch path')
        for change in patch['files']:
            target = regular(fd, change['path'])
            if sha(target) != change['before_sha256']:
                raise ValueError('Recorded patch before/after mismatch')
        subprocess.run(['/usr/bin/patch', '--batch', '--forward', '--fuzz=0', '--get=0',
                        '--no-backup-if-mismatch', '-p1'], cwd=fd, input=raw,
                       capture_output=True, timeout=10, check=True)
        for change in patch['files']:
            if sha(regular(fd, change['path'])) != change['after_sha256']:
                raise ValueError('Recorded patch after hash mismatch')
    return evidence


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as stream:
        json.dump(value, stream, indent=2); stream.write('\n')


def configure(destination, additional=None):
    projects = destination/'projects'; gnome = projects/'gnome-build-meta'
    mapping = {
        'freedesktop-sdk.bst': 'freedesktop-sdk',
        'plugins/buildstream-plugins.bst': 'buildstream_plugins-2.7.0',
        'plugins/buildstream-plugins-community.bst': 'buildstream_plugins_community-2.4.0',
        'freedesktop-sdk.bst:plugins/buildstream-plugins.bst': 'buildstream-plugins',
        'freedesktop-sdk.bst:plugins/buildstream-plugins-community.bst': 'buildstream_plugins_community-2.4.0',
    }
    if mapping.keys() & (additional or {}).keys():
        raise ValueError('Supplemental workspace replaces an existing junction')
    mapping.update(additional or {})
    for name in {'gnome-build-meta', *mapping.values()}:
        regular(projects/name, 'project.conf')
    workspace_schema = regular(projects/'buildstream', 'src/buildstream/_workspaces.py').read_text()
    if not re.search(r'^BST_WORKSPACE_FORMAT_VERSION = 4$', workspace_schema, re.M):
        raise ValueError('Unexpected pinned workspace format')
    write_json(gnome/'.bst2/workspaces.yml', {'format-version': 4,
        'workspaces': {element: {'path': str(projects/name)} for element, name in mapping.items()}})
    for name in set(mapping.values()):
        write_json(projects/name/'.bstproject.yaml', {'format-version': 1, 'projects': [
            {'project-path': str(gnome), 'element-name': element}
            for element, target in mapping.items() if target == name]})
    config = {name: str(destination/child) for name, child in
              [('cachedir','cache'), ('sourcedir','sources'), ('logdir','logs'), ('workspacedir','workspaces')]}
    config.update({'artifacts': {'override-project-caches': True, 'servers': []},
        'source-caches': {'override-project-caches': True, 'servers': []},
        'scheduler': {'fetchers': 1, 'builders': 1, 'pushers': 1, 'network-retries': 0, 'on-error': 'quit'},
        'build': {'max-jobs': 1}, 'projects': {'gnome': {'options': {'arch': 'x86_64',
            'x86_64_v3': False, 'recc': 'passthrough', 'recc_localcas': False, 'recc_jobserver': False}},
            'freedesktop-sdk': {'options': {'target_arch': 'x86_64', 'x86_64_v3': False,
                                         'bootstrap_build_arch': 'x86_64'}}}})
    write_json(destination/'buildstream.conf', config)
    return mapping


def check_junction_pin(project, path, expected):
    text = regular(project, path).read_text()
    if len(re.findall(r'^\s*(?:-\s+)?ref:.*' + re.escape(expected) + r'\s*$', text, re.M)) != 1:
        raise ValueError('Junction and staged archive pin differ')


def supplemental_junctions(root, manifest, original_names):
    if manifest is None:
        return [], None
    manifest = regular(root, str(manifest.absolute().relative_to(root.resolve())))
    value = json.loads(manifest.read_text())
    items = value['junctions']
    if not isinstance(items, list) or not 1 <= len(items) <= 8:
        raise ValueError('Supplemental junction count exceeds bound')
    directory = contained(root, value['local_directory'])
    names, elements = set(original_names), set()
    for item in items:
        element, record = item['element'], item['archive']
        if ':' in element or not str(relative(element)).endswith('.bst'):
            raise ValueError('Only top-level supplemental junctions are supported')
        if element in elements or record['name'] in names or len(relative(record['name']).parts) != 1:
            raise ValueError('Duplicate or nested supplemental project name')
        if not re.fullmatch('[0-9a-f]{40}', record['revision']):
            raise ValueError('Supplemental junction requires an exact commit')
        inspect_archive(contained(directory, record['filename']), record)
        names.add(record['name']); elements.add(element)
    return items, directory


def check_supplemental_source(gnome, element, record):
    recipe = regular(gnome, 'elements/'+element).read_text()
    if re.findall(r'^\s*-\s*kind:\s*(\S+)\s*$', recipe, re.M) != ['git_repo']:
        raise ValueError('Supplemental junction has unsupported source transformations')
    urls = re.findall(r'^\s*url:\s*(\S+)\s*$', recipe, re.M)
    if len(urls) != 1 or not urls[0].startswith('gitlab:'):
        raise ValueError('Expected one aliased GitLab junction URL')
    aliases = regular(gnome, 'include/aliases.yml').read_text()
    bases = re.findall(r'^\s*gitlab:\s*(\S+)\s*$', aliases, re.M)
    if bases != ['https://gitlab.com/']:
        raise ValueError('Unexpected GitLab alias')
    source = bases[0]+urls[0].removeprefix('gitlab:')
    if record['source_url'] != source:
        raise ValueError('Supplemental source URL differs from junction')
    expected_archive = source.removesuffix('.git')+'/-/archive/'+record['revision']+'/'+record['filename']
    if record['url'] != expected_archive:
        raise ValueError('Supplemental archive URL differs from source identity')
    check_junction_pin(gnome, 'elements/'+element, record['revision'])


def stage(root, destination, junctions=None):
    destination = destination.absolute()
    if destination.exists() or destination.is_symlink() or destination != destination.resolve():
        raise ValueError('Destination must be a new directory without symlink ancestors')
    if not destination.is_relative_to(root.resolve()) or destination == root.resolve():
        raise ValueError('Destination must be an isolated workspace child')
    pins_path = root/'packaging/runtime-source-materials.json'
    pins = json.loads(regular(root, 'packaging/runtime-source-materials.json').read_text())
    records = pins['archives']; names = [r['name'] for r in records]
    if len(records) != 8 or len(set(names)) != len(names):
        raise ValueError('Expected eight unique project archives')
    archive_dir = contained(root, pins['local_directory'])
    for record in records:
        relative(record['name']); inspect_archive(contained(archive_dir, record['filename']), record)
    extra, extra_directory = supplemental_junctions(root, junctions, names)
    destination.mkdir(parents=True, exist_ok=False); projects = destination/'projects'; projects.mkdir()
    evidence = {record['name']: extract_project(contained(archive_dir, record['filename']), record,
                projects/record['name']) for record in records}
    for item in extra:
        record = item['archive']
        check_supplemental_source(projects/'gnome-build-meta', item['element'], record)
        evidence[record['name']] = extract_project(contained(extra_directory, record['filename']), record,
                                                   projects/record['name'])
    git_path = regular(root, 'packaging/runtime-git-sources.json')
    git = json.loads(git_path.read_text())
    by_name = {r['name']: r for r in records}
    check_junction_pin(projects/'gnome-build-meta', 'elements/freedesktop-sdk.bst', by_name['freedesktop-sdk']['revision'])
    for project, archive, suffix in [('gnome-build-meta','buildstream_plugins-2.7.0',''),
            ('freedesktop-sdk','buildstream-plugins',''),
            ('gnome-build-meta','buildstream_plugins_community-2.4.0','-community'),
            ('freedesktop-sdk','buildstream_plugins_community-2.4.0','-community')]:
        pin = by_name[archive]
        check_junction_pin(projects/project, 'elements/plugins/buildstream-plugins'+suffix+'.bst',
                           pin.get('revision', pin['sha256']))
    patches = apply_recorded_patches(root, projects, git['junction_patches'])
    added = {item['element']: item['archive']['name'] for item in extra}
    for item in extra:
        if item['archive']['name'] == 'freedesktop-sdk-extra':
            project = projects/'freedesktop-sdk-extra'
            check_junction_pin(project, 'elements/freedesktop-sdk.bst', by_name['freedesktop-sdk']['revision'])
            upstream = regular(projects/'gnome-build-meta', 'elements/'+item['element']).read_text()
            if len(re.findall(r'^\s+freedesktop-sdk\.bst:\s+freedesktop-sdk\.bst\s*$', upstream, re.M)) != 1:
                raise ValueError('Supplemental FDSDK parent override differs')
            community = 'buildstream_plugins_community-2.4.0'
            check_junction_pin(project, 'elements/plugins/buildstream-plugins-community.bst', by_name[community]['sha256'])
            added[item['element']+':plugins/buildstream-plugins-community.bst'] = community
    mapping = configure(destination, added)
    inputs = {'materials_sha256': sha(pins_path), 'git_configuration_sha256': sha(git_path)}
    if junctions is not None:
        inputs['supplemental_junctions_sha256'] = sha(junctions)
    return {'schema': 1, 'scope': 'Isolated project staging preparation only',
        'destination': str(destination), 'ready_for_runtime_build': False,
        'complete_corresponding_source': False,
        'inputs': inputs, 'supplemental_junctions': extra,
        'projects': evidence, 'junction_patches': patches, 'local_junction_workspaces': mapping,
        'user_configuration': str(destination/'buildstream.conf'),
        'limits': ['No BuildStream import, graph load, source-cache import, sandbox or build qualification performed.',
            'Workspace registrations use pinned format4 but require actual BuildStream loading qualification.',
            'Empty cache-server overrides and recc passthrough disable project remote services; direct source URL network still needs external restriction.',
            'Three local-source project contexts require effective graph resolution.',
            'Installed builds and original archives/recipes remain unchanged.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--junctions', type=Path, help='Explicit supplemental pinned junction manifest')
    args = parser.parse_args()
    if args.report.exists() or args.report.is_symlink():
        parser.error('Report must be new')
    report = stage(args.root.resolve(), args.destination, args.junctions)
    write_json(args.report, report)
    print(json.dumps({'projects': len(report['projects']), 'local_junctions': len(report['local_junction_workspaces']),
                      'ready_for_runtime_build': False}))


if __name__ == '__main__':
    main()
