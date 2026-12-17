#!/usr/bin/env python3
"""Capture one pinned large Git tree in bounded, independently verified stores."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal

SPEC = importlib.util.spec_from_file_location('capture', Path(__file__).with_name('collect-runtime-git.py'))
capture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capture)
URL = 'https://sourceware.org/git/libabigail.git'
COMMIT = '768011858b2f4742ca41cda5808ed88678f0eca6'
LIMIT = 128 * capture.MIB
IDENTITY = {'url': URL, 'commit': COMMIT, 'store_limit_bytes': LIMIT}


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
        os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    return digest.hexdigest()


def files(repo):
    capture.directory_bytes(repo)
    return {str(p.relative_to(repo)): {'sha256': file_hash(p), 'bytes': p.stat().st_size}
            for p in sorted(repo.rglob('*')) if p.is_file()}


def tree_blobs(raw):
    blobs, links = set(), []
    for entry in raw.split(b'\0'):
        if not entry:
            continue
        header, path = entry.split(b'\t', 1)
        mode, kind, oid = header.decode('ascii').split()
        capture.check_commit(oid)
        if mode == '160000' and kind == 'commit':
            links.append({'path': os.fsdecode(path), 'commit': oid})
        elif kind == 'blob':
            blobs.add(oid)
        else:
            raise ValueError('Unexpected recursive tree entry')
    if len(blobs) > 100000:
        raise ValueError('Tree blob inventory exceeds bound')
    return sorted(blobs), links


class Segmented:
    def __init__(self, output, timeout=90, disk_reserve=5*1024**3):
        self.output = Path(output).resolve()
        self.runner = capture.Collector(self.output, timeout=timeout, max_source=LIMIT,
                                        max_batch=LIMIT, disk_reserve=disk_reserve)
        self.path = self.output/'capture.json'
        self.meta = self.output/'metadata.git'
        if self.path.exists():
            self.report = json.loads(self.path.read_text())
            if self.report.get('identity') != IDENTITY:
                raise ValueError('Segmented source identity mismatch')
        else:
            self.report = {'schema': 1, 'identity': IDENTITY, 'shards': [], 'failures': [],
                           'git_objects_verified': False, 'complete_corresponding_source': False}

    def save(self):
        done = {oid for shard in self.report['shards'] for oid in shard['blobs']}
        expected = set(self.report.get('blobs', []))
        if not done <= expected:
            raise ValueError('Unexpected blob in accepted shard')
        self.report['remaining_blobs'] = len(expected - done)
        self.report['accepted_shards'] = len(self.report['shards'])
        capture.atomic_json(self.path, self.report)

    def initialize(self, repo):
        if repo.exists():
            raise ValueError('New object store required')
        self.runner.run(repo, 'init', '--bare', '--template=', str(repo))
        self.clean_config(repo)

    def clean_config(self, repo):
        self.runner.guard(repo)
        (repo/'config').write_text('[core]\n\tbare = true\n\trepositoryformatversion = 0\n')

    def metadata(self):
        if self.path.exists():
            raise ValueError('Metadata capture already initialized')
        self.initialize(self.meta)
        self.runner.run(self.meta, 'fetch', '--depth=1', '--filter=blob:none', '--no-tags',
                        '--no-recurse-submodules', URL, COMMIT)
        actual = self.runner.run(self.meta, 'rev-parse', 'FETCH_HEAD^{commit}').decode().strip()
        if actual != COMMIT:
            raise ValueError('Metadata commit differs from pin')
        self.runner.run(self.meta, 'update-ref', 'refs/heads/material', COMMIT)
        self.runner.run(self.meta, 'symbolic-ref', 'HEAD', 'refs/heads/material')
        # Promisor-aware fsck verifies present metadata only; final verification removes promises.
        self.runner.run(self.meta, 'fsck', '--strict', '--full', '--no-dangling')
        blobs, links = tree_blobs(self.runner.run(self.meta, 'ls-tree', '-rz', COMMIT))
        shallow = (self.meta/'shallow').read_text().splitlines()
        if shallow != [COMMIT]:
            raise ValueError('Unexpected metadata shallow boundary')
        self.report.update(blobs=blobs, gitlinks=links, shallow_boundary=shallow,
                           tree=self.runner.run(self.meta, 'rev-parse', COMMIT+'^{tree}').decode().strip(),
                           metadata_files=files(self.meta))
        self.save()

    def shard_path(self, name):
        if not re.fullmatch(r'shard-[0-9]{4}\.git', name):
            raise ValueError('Invalid shard path')
        repo = self.output/name
        self.runner.guard(repo)
        return repo

    def batch(self, count):
        if not 1 <= count <= 64 or 'blobs' not in self.report or self.report['git_objects_verified']:
            raise ValueError('Invalid batch state/count')
        done = {oid for shard in self.report['shards'] for oid in shard['blobs']}
        wanted = [oid for oid in self.report['blobs'] if oid not in done][:count]
        if not wanted:
            return
        index = len(list(self.output.glob('shard-*.git')))
        if index >= 4096:
            raise ValueError('Shard attempt count exceeds bound')
        name = f'shard-{index:04d}.git'
        repo = self.shard_path(name)
        try:
            self.initialize(repo)
            self.runner.run(repo, 'fetch', '--keep', '--no-tags', '--no-recurse-submodules',
                            '--no-write-fetch-head', URL, *wanted)
            kinds = dict(line.split() for line in self.runner.run(
                repo, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname) %(objecttype)').decode().splitlines())
            if any(kinds.get(oid) != 'blob' for oid in wanted):
                raise ValueError('Requested object is not a blob')
            if list(repo.rglob('*.promisor')):
                raise ValueError('Blob shard unexpectedly contains promises')
            self.runner.run(repo, 'fsck', '--strict', '--full', '--no-reflogs', '--no-dangling')
            self.report['shards'].append({'repository': name, 'blobs': wanted,
                                          'bytes': capture.directory_bytes(repo), 'files': files(repo)})
        except (ValueError, OSError, TimeoutError) as error:
            self.report['failures'].append({'repository': name, 'blobs': wanted, 'error': str(error)})
        self.save()

    def verify(self):
        if 'blobs' not in self.report:
            raise ValueError('Metadata not captured')
        done = {oid for shard in self.report['shards'] for oid in shard['blobs']}
        if done != set(self.report['blobs']):
            raise ValueError('Missing blob shards')
        if files(self.meta) != self.report['metadata_files']:
            raise ValueError('Metadata files changed')
        alternates = []
        for shard in self.report['shards']:
            repo = self.shard_path(shard['repository'])
            if files(repo) != shard['files']:
                raise ValueError('Shard bytes differ from accepted integrity receipt')
            alternates.append('../../'+shard['repository']+'/objects')
        attempt = len(list(self.output.glob('verify-*.git')))
        if attempt >= 4096:
            raise ValueError('Verification attempt count exceeds bound')
        verification = self.output/f'verify-{attempt:04d}.git'
        self.initialize(verification)
        # A fresh view leaves capture metadata intact if verification fails or is interrupted.
        for source in sorted((self.meta/'objects').rglob('*')):
            if source.is_file() and source.suffix != '.promisor':
                target = verification/source.relative_to(self.meta)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                self.runner.guard(verification)
        (verification/'shallow').write_text(COMMIT+'\n')
        (verification/'objects/info/alternates').write_text(''.join(s+'\n' for s in alternates))
        self.runner.run(verification, 'update-ref', 'refs/heads/material', COMMIT)
        self.runner.run(verification, 'symbolic-ref', 'HEAD', 'refs/heads/material')
        self.runner.run(verification, 'fsck', '--strict', '--connectivity-only', '--no-dangling', COMMIT)
        self.report.update(git_objects_verified=True,
                           recursive_submodule_closure_verified=not self.report['gitlinks'],
                           verification_repository=verification.name,
                           verification_files=files(verification),
                           integrity='Full per-store fsck plus SHA256 recheck; final offline connectivity with no promisor markers',
                           representation='Metadata plus bounded kit-relative blob stores; no checkout or source execution',
                           lfs_payloads_verified=False,
                           accepted_store_bytes=capture.directory_bytes(self.meta)+capture.directory_bytes(verification)+sum(s['bytes'] for s in self.report['shards']))
        self.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=90)
    parser.add_argument('phase', choices=('metadata', 'batch', 'verify'))
    parser.add_argument('--count', type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.timeout <= 600:
        parser.error('Timeout out of bounds')
    signal.signal(signal.SIGTERM, capture.interrupted)
    signal.signal(signal.SIGINT, capture.interrupted)
    collector = Segmented(args.output, args.timeout)
    if args.phase == 'batch':
        collector.batch(args.count)
    else:
        getattr(collector, args.phase)()
    print(json.dumps({k: collector.report[k] for k in ('remaining_blobs', 'accepted_shards', 'git_objects_verified')}))


if __name__ == '__main__':
    main()
