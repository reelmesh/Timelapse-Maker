#!/usr/bin/env python3
"""Collect pinned runtime Git objects without checkout, hooks or source execution."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import tempfile
import time
from urllib.parse import urljoin, urlsplit

MIB = 1024**2
ROOT = Path(__file__).resolve().parents[1]


def check_url(url):
    p = urlsplit(url)
    if (p.scheme != 'https' or not p.hostname or p.username or p.password
            or p.query or p.fragment or any(ord(c) < 33 for c in url)):
        raise ValueError('Expected credential-free HTTPS repository URL')
    return url


def check_commit(commit):
    if not isinstance(commit, str) or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('Expected exact lowercase 40-hex commit')
    return commit


def repo_key(url, commit):
    return hashlib.sha256((check_url(url) + '\n' + check_commit(commit)).encode()).hexdigest()


def directory_bytes(path):
    total = 0
    for base, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            p = Path(base) / name
            if p.is_symlink():
                raise ValueError(f'Unexpected symlink in object storage: {p}')
        for name in files:
            try:
                total += (Path(base) / name).stat().st_size
            except FileNotFoundError:
                # Git atomically renames temporary objects while the size guard samples.
                pass
    return total


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        json.dump(data, f, indent=2)
        f.write('\n'); f.flush(); os.fsync(f.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def git_environment():
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null',
               GIT_CONFIG_NOSYSTEM='1', GIT_TERMINAL_PROMPT='0', GIT_NO_REPLACE_OBJECTS='1',
               GIT_ALLOW_PROTOCOL='https', LC_ALL='C')
    return env


class Collector:
    def __init__(self, output, *, offline=False, timeout=90, max_source=500*MIB,
                 max_batch=500*MIB, disk_reserve=5*1024*MIB):
        self.output = Path(output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.offline, self.timeout = offline, timeout
        self.max_source, self.max_batch, self.disk_reserve = max_source, max_batch, disk_reserve
        self.initial_bytes = directory_bytes(self.output)
        self.budget_stopped = False

    def guard(self, repo):
        if repo.is_symlink():
            raise ValueError('Unexpected symlink repository')
        size = directory_bytes(repo) if repo.exists() else 0
        if size > self.max_source:
            raise ValueError('Per-source byte limit exceeded')
        if directory_bytes(self.output) - self.initial_bytes > self.max_batch:
            self.budget_stopped = True
            raise ValueError('Batch byte limit exceeded')
        if shutil.disk_usage(self.output).free < self.disk_reserve:
            self.budget_stopped = True
            raise ValueError('Disk reserve reached')

    def run(self, repo, *args, acceptable=(0,)):
        self.guard(repo)
        command = ['/usr/bin/git', '--no-lazy-fetch', '-c', 'credential.helper=',
                   '-c', 'core.hooksPath=/dev/null', '-c', 'gc.auto=0',
                   '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
                   '-c', 'http.followRedirects=false', '-c', 'fetch.fsckObjects=true',
                   '-c', 'transfer.fsckObjects=true', '--git-dir=' + str(repo), *args]
        with tempfile.TemporaryFile(dir=self.output) as stdout, tempfile.TemporaryFile(dir=self.output) as stderr:
            process = subprocess.Popen(command, env=git_environment(), stdout=stdout,
                                       stderr=stderr, start_new_session=True)
            started = time.monotonic()
            try:
                while process.poll() is None:
                    self.guard(repo)
                    if stdout.tell() + stderr.tell() > 64*MIB:
                        raise ValueError('Git diagnostic/output byte limit exceeded')
                    if time.monotonic() - started > self.timeout:
                        raise TimeoutError('Git command timeout')
                    time.sleep(0.1)
                self.guard(repo)
                stdout.seek(0); stderr.seek(0)
                data = stdout.read(64*MIB + 1); error = stderr.read(64*MIB + 1)
                if len(data) + len(error) > 64*MIB:
                    raise ValueError('Git diagnostic/output byte limit exceeded')
                if process.returncode not in acceptable:
                    raise ValueError(error.decode('utf-8', 'replace')[-2000:] or f'Git exit {process.returncode}')
                return data
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()

    def capture(self, row):
        url, commit = row['source']['url'], row['commit']
        result = {'url': url, 'commit': commit, 'source_ref': row['source']['commit'],
                  'owners': row.get('owners', []),
                  'git_objects_verified': False, 'recursive_submodule_closure_verified': False}
        try:
            repo = self.output / (repo_key(url, commit) + '.git')
            result['repository'] = str(repo)
            self.guard(repo)
            marker = repo / 'capture-identity.json'
            identity = {'url': url, 'commit': commit}
            if repo.exists():
                self.guard(repo)
                if not marker.is_file() or json.loads(marker.read_text()) != identity:
                    raise ValueError('Existing repository has no matching capture identity')
                # Local configuration is collector-owned; reject injected object stores or hooks.
                if (repo/'objects/info/alternates').exists() or (repo/'objects/info/http-alternates').exists():
                    raise ValueError('Alternate object stores are not self-contained')
            else:
                if self.offline:
                    raise ValueError('Repository unavailable offline')
                self.run(repo, 'init', '--bare', '--template=', str(repo))
                atomic_json(marker, identity)
            # Ignore any repository configuration persisted by earlier commands.
            (repo/'config').write_text('[core]\n\tbare = true\n\trepositoryformatversion = 0\n')
            try:
                actual = self.run(repo, 'rev-parse', '--verify', commit+'^{commit}').decode().strip()
            except ValueError:
                if self.offline:
                    raise
                self.run(repo, 'fetch', '--depth=1', '--no-tags', '--no-recurse-submodules', url, commit)
                actual = self.run(repo, 'rev-parse', 'FETCH_HEAD^{commit}').decode().strip()
            if actual != commit:
                raise ValueError('Fetched commit differs from pin')
            self.run(repo, 'update-ref', 'refs/heads/material', commit)
            self.run(repo, 'symbolic-ref', 'HEAD', 'refs/heads/material')
            self.run(repo, 'fsck', '--strict', '--full')
            tree = self.run(repo, 'rev-parse', commit+'^{tree}').decode().strip()
            entries = self.run(repo, 'ls-tree', '-rz', commit)
            links = []
            for item in entries.split(b'\0'):
                if not item:
                    continue
                header, path = item.split(b'\t', 1)
                mode, kind, oid = header.decode().split()
                if mode == '160000':
                    links.append({'path': os.fsdecode(path), 'commit': oid})
            if links:
                try:
                    raw = self.run(repo, 'config', '--no-includes', '--null', '--blob',
                                   commit+':.gitmodules', '--get-regexp', r'^submodule\..*\.(path|url)$')
                    modules = parse_modules(raw, url)
                    for link in links:
                        link.update(modules.get(link['path'], {'error': 'No unambiguous .gitmodules URL'}))
                except ValueError as exc:
                    for link in links:
                        link['error'] = str(exc)
            lfs = self.run(repo, 'grep', '-I', '-l', '-z', '-F',
                           'version https://git-lfs.github.com/spec/v1', commit, '--', acceptable=(0, 1))
            result.update(status='verified', tree=tree, gitlinks=links,
                          possible_lfs_paths=[os.fsdecode(p) for p in lfs.split(b'\0') if p],
                          git_objects_verified=True,
                          recursive_submodule_closure_verified=not links and not lfs,
                          repository_bytes=directory_bytes(repo))
        except (ValueError, OSError, TimeoutError) as exc:
            result.update(status='failed', error=str(exc))
        return result


def parse_modules(raw, parent_url):
    sections = {}
    for item in raw.split(b'\0'):
        if not item:
            continue
        key, value = item.decode('utf-8').split('\n', 1)
        section, field = key.rsplit('.', 1)
        values = sections.setdefault(section, {})
        if field in values:
            raise ValueError('Duplicate submodule path/URL definition')
        values[field] = value
    result = {}
    for values in sections.values():
        path, declared = values.get('path'), values.get('url')
        if not path or not declared:
            continue
        if PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts or path in result:
            raise ValueError('Unsafe or duplicate submodule path')
        url = urljoin(parent_url.rstrip('/')+'/', declared) if declared.startswith(('./', '../')) else declared
        item = {'declared_url': declared}
        try:
            item['url'] = check_url(url)
        except ValueError as exc:
            item.update(url=None, error=str(exc))
        result[path] = item
    return result


def refresh_report(report, rows, results):
    """Keep inventory aliases/owners while counting captured URL/commit identities."""
    groups = {}
    for row in rows:
        key = (row['source']['url'], row['commit'])
        groups.setdefault(key, []).append(row)
    unknown = results.keys() - groups.keys()
    if unknown:
        raise ValueError('Capture receipt contains identities absent from inventory')
    for key, result in results.items():
        aliases = groups[key]
        result['source_ref'] = aliases[0]['source']['commit']
        result['source_refs'] = sorted({row['source']['commit'] for row in aliases})
        result['owners'] = sorted({owner for row in aliases for owner in row.get('owners', [])})
        result['inventory_row_count'] = len(aliases)
    report['sources'] = list(results.values())
    report['summary'] = dict(Counter(r['status'] for r in results.values()))
    report['inventory_sources'] = len(rows)
    report['inventory_git_identities'] = len(groups)
    report['not_attempted'] = len(groups) - len(results)
    report['attempted_inventory_rows'] = sum(len(groups[key]) for key in results)
    report['covered_inventory_rows'] = sum(len(groups[key]) for key, result in results.items()
                                           if result['status'] == 'verified')
    report['unattempted_inventory_rows'] = len(rows) - report['attempted_inventory_rows']


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=ROOT/'packaging/runtime-git-sources.json')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--start', type=int, default=0)
    parser.add_argument('--limit', type=int, default=348)
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--timeout', type=int, default=90)
    parser.add_argument('--max-source-mib', type=int, default=500)
    parser.add_argument('--max-batch-mib', type=int, default=500)
    args = parser.parse_args()
    if args.start < 0 or args.limit < 1 or not 1 <= args.timeout <= 600 or not 1 <= args.max_source_mib <= 500 or not 1 <= args.max_batch_mib <= 500:
        parser.error('Invalid range or limits exceed 500 MiB/600 seconds')
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    raw = args.inventory.read_bytes(); inventory = json.loads(raw)
    digest = hashlib.sha256(raw).hexdigest()
    rows = inventory['sources']
    if args.report.exists():
        report = json.loads(args.report.read_text())
        if report['inventory_sha256'] != digest:
            raise ValueError('Cannot resume against changed inventory')
    else:
        report = {'schema': 1, 'inventory_sha256': digest, 'complete_corresponding_source': False,
                  'sources': [], 'policy': 'Capture listed pins only; inspect gitlinks without executing or recursively fetching them. Explicit recipe module policy is verified separately.'}
    results = {(r['url'], r['commit']): r for r in report['sources']}
    refresh_report(report, rows, results)
    collector = Collector(args.output, offline=args.offline, timeout=args.timeout,
                          max_source=args.max_source_mib*MIB, max_batch=args.max_batch_mib*MIB)
    for row in rows[args.start:args.start+args.limit]:
        try:
            result = collector.capture(row)
        except KeyboardInterrupt:
            report['interrupted'] = True
            report['interrupted_source'] = row['source']
            atomic_json(args.report, report)
            return 130
        results[(result['url'], result['commit'])] = result
        refresh_report(report, rows, results)
        report['batch_budget_stopped'] = collector.budget_stopped
        atomic_json(args.report, report)
        print(json.dumps({k: result[k] for k in ('url', 'commit', 'status')}), flush=True)
        if collector.budget_stopped:
            break
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
