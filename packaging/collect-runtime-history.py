#!/usr/bin/env python3
"""Capture a small explicit batch of exact Git tags and bounded history segments."""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('runtime_history', ROOT/'packaging/reconcile-runtime-history.py')
history = importlib.util.module_from_spec(spec); spec.loader.exec_module(history)
collector = history.collector
MAX_SOURCES = 16
MAX_OFFSET = 16
MAX_REPO = 32 * 1024**2
MAX_BATCH = 128 * 1024**2
MAX_JSON = 1024**2


def new_path(root, path):
    path = path.absolute()
    if path != path.resolve() or not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError('Output must be a nonsymlink workspace child')
    if path.exists() or path.is_symlink():
        raise FileExistsError('Output must be new')
    return path


def selection(data):
    rows = data['sources']
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_SOURCES:
        raise ValueError('Select between one and sixteen sources')
    seen = set()
    for row in rows:
        url = collector.check_url(row['url']); commit = collector.check_commit(row['commit'])
        tag, offset, parsed = history.parse_ref(row['source_ref'])
        if not tag or parsed != commit or offset > MAX_OFFSET:
            raise ValueError('Expected matching described ref with offset at most sixteen')
        identity = url, row['source_ref']
        if identity in seen: raise ValueError('Duplicate source identity')
        seen.add(identity)
    return rows


def capture(capture_tool, row):
    url, ref, commit = row['url'], row['source_ref'], row['commit']
    tag, offset, _ = history.parse_ref(ref)
    key = hashlib.sha256((url+'\n'+ref).encode()).hexdigest()
    repo = capture_tool.output/(key+'.git')
    repo.mkdir()
    run = lambda *args: capture_tool.run(repo, *args)
    run('init', '--bare', '--template=')
    run('check-ref-format', 'refs/tags/'+tag)
    args = ['fetch', '--no-tags', '--depth='+str(offset+1), '--no-recurse-submodules', url]
    if offset: args.append(commit)
    run(*args, 'refs/tags/'+tag+':refs/tags/'+tag)
    actual = run('rev-parse', '--verify', commit+'^{commit}').decode().strip()
    if actual != commit: raise ValueError('Pinned commit unavailable')
    tag_object = run('rev-parse', '--verify', 'refs/tags/'+tag).decode().strip()
    tag_type = run('cat-file', '-t', tag_object).decode().strip()
    if tag_type not in ('tag', 'commit'): raise ValueError('Tag is not a commit or annotated tag')
    base = run('rev-parse', '--verify', 'refs/tags/'+tag+'^{commit}').decode().strip()
    if not offset:
        if base != commit: raise ValueError('Zero-offset tag does not peel to pinned commit')
    else:
        run('merge-base', '--is-ancestor', base, commit)
        count = int(run('rev-list', '--count', '--max-count='+str(offset+1), base+'..'+commit))
        if count != offset: raise ValueError('Tag-to-tip commit count differs from described ref')
        if run('rev-list', '--merges', '--max-count=1', base+'..'+commit).strip():
            raise ValueError('Merge history requires separate qualification')
    run('fsck', '--full', '--strict')
    tree = run('rev-parse', commit+'^{tree}').decode().strip()
    capture_tool.guard(repo)
    files = {}
    for p in sorted(repo.rglob('*')):
        if p.is_file():
            with p.open('rb') as stream: digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            files[str(p.relative_to(repo))] = {'bytes': p.stat().st_size, 'sha256': digest}
    return {'status': 'verified', 'url': url, 'source_ref': ref, 'commit': commit,
            'tag': tag, 'tag_object': tag_object, 'tag_type': tag_type, 'tag_commit': base,
            'tag_to_tip_linear_commits': offset, 'tree': tree, 'repository': str(repo),
            'repository_bytes': collector.directory_bytes(repo), 'files': files,
            'git_fsck_verified': True, 'bounded_history_segment_verified': True,
            'full_repository_history': False, 'source_cache_ready': False}


def collect(rows, destination, *, factory=None):
    c = (factory or collector.Collector)(destination, timeout=45, max_source=MAX_REPO, max_batch=MAX_BATCH)
    results = []
    for row in rows:
        result = {k: row[k] for k in ('url', 'source_ref', 'commit')}
        if c.budget_stopped:
            results.append(result | {'status': 'skipped-budget', 'error': 'Batch resource bound reached'})
            continue
        try:
            results.append(capture(c, row))
        except (OSError, ValueError, TimeoutError) as error:
            results.append(result | {'status': 'failed', 'error': str(error)[:2000]})
    return {'schema': 1, 'scope': 'Bounded supplemental Git tag/history capture',
            'sources': results, 'counts': dict(Counter(r['status'] for r in results)),
            'limits': {'sources': MAX_SOURCES, 'per_repository_bytes': MAX_REPO,
                       'batch_bytes': MAX_BATCH, 'command_seconds': 45, 'maximum_offset': MAX_OFFSET},
            'complete_corresponding_source': False, 'runtime_rebuild_qualified': False,
            'source_cache_ready': False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--selection', type=Path, required=True)
    p.add_argument('--destination', type=Path, required=True)
    p.add_argument('--report', type=Path, required=True)
    args = p.parse_args()
    destination, report = new_path(ROOT, args.destination), new_path(ROOT, args.report)
    if report.is_relative_to(destination): raise ValueError('Report must be outside capture destination')
    with args.selection.open('rb') as f: raw = f.read(MAX_JSON+1)
    if len(raw) > MAX_JSON: raise ValueError('Selection exceeds JSON byte bound')
    rows = selection(json.loads(raw))
    result = collect(rows, destination)
    result['selection_sha256'] = hashlib.sha256(raw).hexdigest()
    with report.open('x') as f: json.dump(result, f, indent=2); f.write('\n')
    print(json.dumps(result['counts']))
    return 0 if result['counts'].get('verified') == len(rows) else 1


if __name__ == '__main__': raise SystemExit(main())
