#!/usr/bin/env python3
"""Export the pinned evaluated graph and map sources to retained material (no fetch)."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat

MAX_JSON = 16 * 1024 * 1024
MAX_LOCAL_BYTES = 32 * 1024 * 1024


def read_json(path):
    with Path(path).open('rb') as stream:
        data = stream.read(MAX_JSON + 1)
    if len(data) > MAX_JSON:
        raise ValueError('JSON exceeds size limit')
    return json.loads(data)


def write_json(path, data):
    encoded = json.dumps(data, indent=2) + '\n'
    if len(encoded.encode()) > MAX_JSON:
        raise ValueError('report exceeds size limit')
    with Path(path).open('x') as stream:
        stream.write(encoded)


def export_graph(report, arguments):
    from importlib.metadata import version
    if version('BuildStream') != '2.8.1':
        raise ValueError('private graph exporter requires BuildStream 2.8.1')
    from buildstream._frontend import cli
    from buildstream._frontend.widget import LogLine

    def capture(self, dependencies, format_):
        elements = []
        for element in dependencies:
            if len(elements) >= 2000:
                raise ValueError('element limit exceeded')
            sources = []
            for source in element.sources():
                config = source._Source__config.strip_node_info()
                original = config.get('url')
                kind = source.get_kind()
                resolved = source.translate_url(original) if original and kind in ('git', 'git_repo', 'tar', 'zip', 'remote') else None
                sources.append({'kind': source.get_kind(), 'config': config,
                                'ref': source.get_ref(), 'original_url': original,
                                'resolved_url': resolved})
                if len(sources) > 10000:
                    raise ValueError('source limit exceeded')
            elements.append({'name': element._get_full_name(),
                             'project_directory': str(element._get_project().directory),
                             'sources': sources})
        write_json(report, {'schema': 1, 'buildstream_version': '2.8.1', 'elements': elements})
        return ''

    LogLine.show_pipeline = capture
    cli.main(args=arguments, standalone_mode=False)


def relative_path(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(p in ('..', '.') for p in value.split('/')):
        raise ValueError('unsafe relative source path')
    return path


def verify_local(project, source_path, context):
    """Verify the context's exact file/link inventory, without following links."""
    relative_path(source_path)
    members = context['members']
    if len(members) > 10000:
        raise ValueError('local member limit exceeded')
    wanted = set()
    total = 0
    for member in members:
        name = str(relative_path(member['path']))
        if name != source_path and not name.startswith(source_path + '/'):
            raise ValueError('context member outside source')
        if name in wanted:
            raise ValueError('duplicate local member')
        wanted.add(name)
        path = project / name
        if not path.parent.resolve().is_relative_to(project):
            raise ValueError('local member parent escapes project')
        kind = member['type']
        try:
            mode = stat.S_IMODE(path.lstat().st_mode)
        except FileNotFoundError:
            return False
        if kind != 'symlink' and mode != member['mode']:
            return False
        if kind == 'symlink':
            if not path.is_symlink() or str(path.readlink()) != member['target']:
                return False
        elif path.is_symlink():
            return False
        elif kind == 'directory':
            if not path.is_dir():
                return False
        elif kind == 'file':
            total += member['bytes']
            if total > MAX_LOCAL_BYTES:
                raise ValueError('local bytes limit exceeded')
            if not path.is_file() or path.stat().st_size != member['bytes']:
                return False
            with path.open('rb') as stream:
                data = stream.read(member['bytes'] + 1)
            if len(data) != member['bytes'] or hashlib.sha256(data).hexdigest() != member['sha256']:
                return False
        else:
            raise ValueError('unsupported local member')
    start = project / source_path
    actual = {source_path}
    if start.is_dir() and not start.is_symlink():
        # pathlib does not recurse through directory symlinks by default.
        for path in start.rglob('*'):
            actual.add(path.relative_to(project).as_posix())
            if len(actual) > 10000:
                raise ValueError('local member limit exceeded')
    return actual == wanted


def map_sources(graph, archives, git, local, stage_root):
    projects = (Path(stage_root).resolve() / 'projects')
    archive_index = {(r['url'], r['sha256']): r for r in archives['archives'] if r['status'] == 'verified'}
    git_index = {(r['url'], r['commit']): r for r in git['sources'] if r['status'] == 'verified'}
    local_index = {}
    for row in local['sources']:
        local_index.setdefault((row['source']['type'], row['source']['path']), []).extend(row['contexts'])
    records = []
    for element in graph['elements']:
        project = Path(element['project_directory']).resolve()
        if not project.is_relative_to(projects) or project.parent != projects:
            raise ValueError('graph project outside staged projects')
        for number, source in enumerate(element['sources']):
            kind, config, ref = source['kind'], source['config'], source['ref']
            row = {'element': element['name'], 'project_directory': str(project),
                   'source_index': number, **source, 'status': 'unmapped'}
            material = None
            if kind in ('tar', 'zip', 'remote') and isinstance(ref, str):
                material = archive_index.get((source['resolved_url'], ref))
                if material:
                    row['status'] = 'archive-record-matched'
            elif kind in ('git', 'git_repo') and isinstance(ref, str):
                commit = re.sub(r'^.*-g([0-9a-f]{40})$', r'\1', ref)
                material = git_index.get((source['resolved_url'], commit))
                if material:
                    row['status'] = 'git-record-matched'
                    row['git_staging_requires_review'] = True
            elif kind in ('local', 'patch'):
                path = config['path']
                candidates = local_index.get(('dir' if kind == 'local' else 'patch', path), [])
                matches = [c for c in candidates if c['project'] == project.name]
                if len(matches) == 1:
                    row['status'] = 'local-context-verified' if verify_local(project, path, matches[0]) else 'local-context-mismatch'
                    row['local_context'] = {'project': project.name, 'path': path,
                                            'candidate_contexts': len(candidates),
                                            'revision': matches[0]['revision']}
            if material:
                row['material'] = material
            records.append(row)
            if len(records) > 10000:
                raise ValueError('source count limit exceeded')
    return {'schema': 1, 'scope': 'Evaluated source mapping, not source-cache readiness',
            'runtime_rebuild_qualified': False, 'complete_corresponding_source': False,
            'element_count': len(graph['elements']), 'source_count': len(records),
            'counts': dict(Counter(r['status'] for r in records)),
            'kind_counts': dict(Counter(r['kind'] for r in records)), 'sources': records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--export', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--graph', type=Path)
    parser.add_argument('--stage-root', type=Path)
    parser.add_argument('--archives', type=Path, default=Path('packaging/runtime-source-archives.json'))
    parser.add_argument('--git', type=Path, default=Path('packaging/runtime-git-captures.json'))
    parser.add_argument('--local', type=Path, default=Path('packaging/runtime-local-sources.json'))
    args, extra = parser.parse_known_args()
    if args.export:
        export_graph(args.report, extra[1:] if extra[:1] == ['--'] else extra)
    else:
        if extra or not args.graph or not args.stage_root:
            parser.error('mapping requires --graph and --stage-root without extra arguments')
        graph = read_json(args.graph)
        result = map_sources(graph, read_json(args.archives), read_json(args.git), read_json(args.local), args.stage_root)
        result['graph_sha256'] = hashlib.sha256(args.graph.read_bytes()).hexdigest()
        write_json(args.report, result)


if __name__ == '__main__':
    main()
