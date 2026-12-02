#!/usr/bin/env python3
"""Reconcile evaluated sources with retained identities; never fetch or stage."""
import argparse
from collections import Counter
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import stat
import tarfile

import yaml

ROOT = Path(__file__).resolve().parents[1]


def helper(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


stager = helper('stage-runtime-projects')
mapper = helper('map-runtime-cache')
recipes = helper('reconcile-runtime-git')
capture = helper('collect-runtime-git')
ALIAS_FILES = ('include/aliases.yml', 'include/_private/aliases.yml', 'project.conf')


def project_archive(path, record):
    raw, members = stager.inspect_archive(path, record)
    result = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for name, member in members.items():
            entry = {'mode': member.mode & 0o777}
            if member.isfile():
                data = archive.extractfile(member).read()
                entry.update(kind='file', sha256=hashlib.sha256(data).hexdigest(), bytes=member.size)
                if name in ALIAS_FILES:
                    entry['text'] = data.decode()
            elif member.isdir(): entry['kind'] = 'directory'
            else: entry.update(kind='symlink', target=member.linkname)
            result[name] = entry
    aliases = {}
    for name in ALIAS_FILES:
        if name in result:
            values = yaml.load(result[name]['text'], Loader=recipes.RecipeLoader)
            values = values.get('aliases', {} if name == 'project.conf' else values)
            aliases.update({k: v for k, v in values.items() if isinstance(v, str)})
    return {'sha256': record['sha256'], 'members': result, 'aliases': aliases}


def translate(url, aliases):
    if not isinstance(url, str): return None
    if url.startswith(('https://', 'http://', 'git://')): return url
    alias, separator, suffix = url.partition(':')
    return aliases[alias] + suffix if separator and alias in aliases else None


def local_proof(project, path, material):
    stager.relative(path)
    members = {n: r for n, r in material['members'].items() if n == path or n.startswith(path + '/')}
    if not members: return None
    target = project/path
    observed = {path}
    if target.is_dir() and not target.is_symlink():
        observed.update(str(p.relative_to(project)) for p in target.rglob('*'))
    if observed != set(members): return None
    for name, entry in members.items():
        p = project/name
        if not p.parent.resolve().is_relative_to(project.resolve()): return None
        if entry['kind'] == 'symlink':
            if not p.is_symlink() or str(p.readlink()) != entry['target']: return None
        elif p.is_symlink(): return None
        elif entry['kind'] == 'directory':
            if not p.is_dir(): return None
        elif not p.is_file() or p.stat().st_size != entry['bytes'] or stager.sha(p) != entry['sha256']:
            return None
        if not p.is_symlink() and stat.S_IMODE(p.stat().st_mode) != entry['mode']: return None
    return {'archive_sha256': material['sha256'], 'member_count': len(members),
            'tree_sha256': hashlib.sha256(json.dumps(members, sort_keys=True).encode()).hexdigest()}


def reconcile(mapping, projects, archives, git, modules, oci, stage_root):
    archive_index = {(r['url'], r['sha256']) for r in archives['archives'] if r.get('status') == 'verified'}
    git_index = {(r['url'], r['commit']) for r in git['sources'] if r.get('status') == 'verified'}
    module_index = {(r['url'], r['commit'], r['path']) for r in modules['relationships'] if r['status'] == 'gitlink-matched'}
    records = []
    for source in mapping['sources']:
        if source['status'] != 'unmapped': continue
        project = Path(source['project_directory'])
        if project.resolve().parent != (stage_root/'projects').resolve(): raise ValueError('Project outside staged root')
        material = projects.get(project.name); aliases = material['aliases'] if material else {}
        row = {k: source[k] for k in ('element', 'source_index', 'kind', 'ref')}
        row.update(status='unresolved', reason='No exact retained identity match')
        kind, config, ref = source['kind'], source['config'], source['ref']
        url = source.get('resolved_url') or translate(config.get('url'), aliases)
        identities = []
        if kind in ('local', 'patch', 'patch_queue'):
            row['path'] = config['path']
            proof = local_proof(project, config['path'], material) if material else None
            if proof: row.update(status='project-archive-bytes-verified', proof=proof, reason='Exact retained project members and staged modes/bytes/links match')
            else: row['reason'] = 'Local tree absent or differs from retained project archive'
        elif kind in ('git_repo', 'git_module', 'go_module'):
            pin = ref.get('git-ref') if isinstance(ref, dict) else ref
            commit = recipes.immutable_commit(pin)
            row['identity'] = {'url': url, 'commit': commit}
            if (url, commit) in git_index:
                row.update(status='git-record-matched', reason='Exact Git identity; tag/history and plugin staging still required')
                if kind == 'git_module':
                    row['candidate_relationship_retained'] = (url, commit, config['path']) in module_index
                    row['parent_relationship_verified'] = False
                    row['path'] = config['path']
            else: row['reason'] = 'Evaluated Git identity absent from retained capture inventory'
        elif kind == 'docker':
            row['identity'] = {'url': url, 'manifest': ref}
            match = next((x for x in oci['images'] if x['reference'] == 'sha256:'+ref and url and url.endswith('/'+x['repository'])), None)
            if match: row.update(status='oci-record-matched', reason='Manifest/repository identity matches; layer rehash and staging deferred')
        elif kind == 'cargo2':
            for item in ref:
                if item.get('kind', 'registry') == 'registry':
                    base = translate(config['url'], aliases)
                    identities.append({'url': base.rstrip('/')+'/'+item['name']+'/'+item['name']+'-'+item['version']+'.crate' if base else None, 'sha256': item['sha']})
                else:
                    identities.append({'git_url': item.get('repo'), 'commit': item.get('commit')})
            missing = [x for x in identities if not ((x.get('url'), x.get('sha256')) in archive_index if 'url' in x else (x['git_url'], x['commit']) in git_index)]
            matched = len(identities) - len(missing)
            row.update(identities=identities, matched_identities=matched, total_identities=len(identities), missing_identities=missing)
            if matched == len(identities) and identities: row.update(status='plugin-records-matched', reason='All Cargo registry/Git identities matched; plugin staging deferred')
            else: row['reason'] = 'Some Cargo identities absent from retained archive/Git inventories'
        else:
            digest = ref
            if kind in ('cpan', 'pypi'):
                base = translate(config.get('index') if kind == 'cpan' else config.get('url'), aliases)
                url = base + ref['suffix'] if base else None; digest = ref['sha256sum']
            elif kind == 'anitya':
                # shortcut: only literal version templates are supported; extend if the graph adds semantic placeholders.
                url = translate(config['url'].replace('{version}', ref['version']), aliases); digest = ref['sha256sum']
            row['identity'] = {'url': url, 'sha256': digest}
            if isinstance(digest, str) and (url, digest) in archive_index:
                row.update(status='archive-record-matched', reason='Exact derived URL and checksum match; plugin staging deferred')
        records.append(row)
    return {'schema': 1, 'scope': 'Unmapped source identity reconciliation, not cache readiness',
            'complete_corresponding_source': False, 'runtime_rebuild_qualified': False,
            'input_unmapped': len(records), 'counts': dict(Counter(r['status'] for r in records)),
            'remaining_by_kind': dict(Counter(r['kind'] for r in records if r['status'] == 'unresolved')),
            'records': records}


def supplemental_git(data):
    records = []
    for row in data['sources']:
        if row.get('status') != 'verified':
            continue
        if row.get('git_fsck_verified') is not True:
            raise ValueError('Supplemental verified Git record lacks object verification')
        capture.check_url(row['url']); capture.check_commit(row['commit'])
        records.append(row)
    return records


def report_path(root, path):
    path = path.absolute()
    if path != path.resolve() or not path.is_relative_to(root.resolve()) or path.exists() or path.is_symlink():
        raise ValueError('Report must be a new nonsymlink workspace file')
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=ROOT)
    p.add_argument('--mapping', type=Path, default=ROOT/'build-native-m7-offline/qualification/mapping-v2.json')
    p.add_argument('--stage-root', type=Path, default=ROOT/'build-native-m7-runtime-rebuild/project-v3')
    p.add_argument('--report', type=Path, required=True)
    p.add_argument('--git-supplement', type=Path)
    args = p.parse_args(); root = args.root.resolve()
    report = report_path(root, args.report)
    materials = mapper.read_json(root/'packaging/runtime-source-materials.json')
    supplemental = mapper.read_json(root/'packaging/runtime-staging-junctions.json')
    projects = {}
    inputs = [args.mapping, root/'packaging/runtime-source-materials.json', root/'packaging/runtime-staging-junctions.json']
    wanted = {Path(r['project_directory']).name for r in mapper.read_json(args.mapping)['sources'] if r['status'] == 'unmapped'}
    for record, directory in [(r, materials['local_directory']) for r in materials['archives']] + [(j['archive'], supplemental['local_directory']) for j in supplemental['junctions']]:
        if record['name'] in wanted:
            projects[record['name']] = project_archive(stager.contained(root/directory, record['filename']), record)
    data = []
    for name in ('runtime-source-archives', 'runtime-git-captures', 'runtime-git-modules', 'runtime-oci-materials'):
        path = root/'packaging'/f'{name}.json'; inputs.append(path); data.append(mapper.read_json(path))
    if args.git_supplement:
        inputs.append(args.git_supplement)
        data[1]['sources'].extend(supplemental_git(mapper.read_json(args.git_supplement)))
    result = reconcile(mapper.read_json(args.mapping), projects, *data, args.stage_root)
    result['inputs'] = {str(path): stager.sha(path) for path in inputs}
    mapper.write_json(report, result)
    print(json.dumps({'counts': result['counts'], 'remaining_by_kind': result['remaining_by_kind']}))


if __name__ == '__main__': main()
