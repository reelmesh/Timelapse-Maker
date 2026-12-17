#!/usr/bin/env python3
"""Inventory generated runtime sources; collect only exact SHA256-pinned URLs."""
import argparse
from collections import Counter
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import stat
import time
import urllib.parse
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 128 * 1024**2
_spec = importlib.util.spec_from_file_location('cargo_source_io', Path(__file__).with_name('collect-cargo-sources.py'))
_io = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_io)


def check_url(url):
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment):
        raise ValueError('Runtime sources require credential-free HTTPS URLs')


def inventory(paths):
    records, unsupported, manifests, url_hashes = {}, {}, [], {}
    for path in paths:
        raw = Path(path).read_bytes(); data = json.loads(raw)
        kinds = Counter()
        for module in data['modules']:
            for source in module.get('sources', []):
                kind = source['type']; kinds[kind] += 1
                owner = f'{Path(path).name}:{module["name"]}'
                if kind in ('archive', 'file'):
                    url, digest = source['url'], source['sha256']
                    check_url(url)
                    if not re.fullmatch('[0-9a-f]{64}', digest): raise ValueError('Invalid SHA256 pin')
                    if url in url_hashes and url_hashes[url] != digest: raise ValueError('Conflicting URL pins')
                    url_hashes[url] = digest
                    key = url, digest
                    row = records.setdefault(key, {'type': kind, 'url': url, 'sha256': digest,
                        'filename': digest + '.source', 'owners': []})
                else:
                    description = {k: v for k, v in source.items() if k != 'x-cpe'}
                    key = json.dumps(description, sort_keys=True)
                    row = unsupported.setdefault(key, {'source': description, 'owners': [],
                        'status': 'not-collected-by-archive-tool'})
                if owner not in row['owners']: row['owners'].append(owner)
        manifests.append({'filename': Path(path).name, 'sha256': hashlib.sha256(raw).hexdigest(),
            'modules': len(data['modules']), 'source_occurrences': dict(kinds),
            'upstream_note': data.get('//NOTE')})
    return {'scope': 'Generated inventory, not a runnable BuildStream or Flatpak build',
        'complete_corresponding_source': False, 'manifests': manifests,
        'archives': sorted(records.values(), key=lambda r: ('static.crates.io' in r['url'], r['url'])),
        'other_sources': list(unsupported.values())}


class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        check_url(url)
        return super().redirect_request(request, response, code, message, headers, url)


class DownloadBudget:
    def __init__(self, maximum, deadline=None):
        if maximum < 0: raise ValueError('Negative budget')
        self.maximum, self.used, self.deadline = maximum, 0, deadline

    def fetch(self, url):
        if self.deadline is None:
            return self._fetch(url)
        remaining = self.deadline - time.monotonic()
        if remaining <= 0: raise TimeoutError('Collection deadline reached')
        if any(signal.getitimer(signal.ITIMER_REAL)):
            raise RuntimeError('Cannot replace an active process timer')
        def expired(*_): raise TimeoutError('Collection deadline reached')
        previous = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        try:
            return self._fetch(url)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    def _fetch(self, url):
        check_url(url)
        if self.used >= self.maximum: raise ValueError('Aggregate download budget exhausted')
        chunks, size = [], 0
        with urllib.request.build_opener(HTTPSRedirect()).open(url, timeout=25) as response:
            check_url(response.geturl())
            length = response.headers.get('Content-Length')
            if length and int(length) > min(MAX_BYTES, self.maximum - self.used):
                raise ValueError('Declared source size exceeds per-file or remaining transfer budget')
            while True:
                remaining = min(MAX_BYTES - size, self.maximum - self.used)
                if remaining == 0:
                    # Do not read beyond a hard transfer bound, even to probe EOF.
                    raise ValueError('Source reached per-file or aggregate transfer bound')
                try:
                    chunk = response.read(min(1024**2, remaining))
                except http.client.IncompleteRead as error:
                    self.used += len(error.partial)
                    raise
                if not chunk: break
                self.used += len(chunk); size += len(chunk); chunks.append(chunk)
        return b''.join(chunks)


def collect(row, output, fetcher):
    digest = row['sha256']; name = row['filename']
    if not re.fullmatch('[0-9a-f]{64}', digest) or name != digest + '.source':
        raise ValueError('Invalid source filename/hash')
    check_url(row['url'])
    descriptor = _io.open_directory(output); temporary = None
    try:
        try: existing = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
        except FileNotFoundError: existing = None
        if existing is not None:
            with os.fdopen(existing, 'rb') as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
                    raise ValueError('Existing source is not a bounded regular file')
                if hashlib.file_digest(handle, 'sha256').hexdigest() != digest:
                    raise ValueError('Cached source checksum mismatch')
                return info.st_size, 'cached'
        data = fetcher(row['url'])
        if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('Downloaded source checksum mismatch')
        temporary = '.runtime-source-' + uuid4().hex
        staged = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o644, dir_fd=descriptor)
        with os.fdopen(staged, 'wb') as handle:
            handle.write(data); handle.flush(); os.fsync(handle.fileno())
        os.link(temporary, name, src_dir_fd=descriptor, dst_dir_fd=descriptor, follow_symlinks=False)
        os.fsync(descriptor)
        return len(data), 'downloaded'
    finally:
        if temporary is not None: os.unlink(temporary, dir_fd=descriptor)
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifests', nargs='+', type=Path, default=[ROOT/'build-native-m7-sources/runtime'/f'org.gnome.{name}-manifest.json' for name in ('Platform', 'Sdk')])
    parser.add_argument('--output', type=Path, default=ROOT/'build-native-m7-sources/runtime-archives')
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--max-download-mib', type=int, default=500)
    parser.add_argument('--max-attempts', type=int, default=2000)
    parser.add_argument('--seconds', type=int, default=180)
    parser.add_argument('--continue-report', type=Path, help='Retain previous unresolved entries; verify cache and attempt deferred pins')
    args = parser.parse_args()
    if args.report.exists() or args.report.is_symlink(): parser.error('Report destination must be new')
    if args.max_attempts < 0 or not 1 <= args.seconds <= 600 or not 0 <= args.max_download_mib <= 500: parser.error('Invalid collection bounds')
    result = inventory(args.manifests)
    previous = {}
    if args.continue_report:
        prior = json.loads(args.continue_report.read_text())
        if prior['manifests'] != result['manifests']: raise ValueError('Continuation inventory differs')
        previous = {(row['url'], row['sha256']): row for row in prior['archives']}
        if set(previous) != {(row['url'], row['sha256']) for row in result['archives']}:
            raise ValueError('Continuation source pins differ')
    attempted = 0; started = time.monotonic()
    budget = DownloadBudget(args.max_download_mib * 1024**2, started + args.seconds)
    for row in result['archives']:
        old = previous.get((row['url'], row['sha256']), {})
        if old.get('status') == 'unresolved' and not (args.output/row['filename']).exists():
            row.update(status='unresolved', error=old['error'], retained_from_previous_report=True)
            continue
        if not (args.output/row['filename']).exists() and (attempted >= args.max_attempts or budget.used >= budget.maximum or time.monotonic()-started >= args.seconds):
            row.update(status='deferred', error='Transfer, time or attempt bound'); continue
        try:
            attempted += 1
            size, mode = collect(row, args.output, budget.fetch)
            row.update(status='verified', bytes=size, verification=mode)
        except (OSError, ValueError, http.client.HTTPException) as error:
            status = 'deferred' if time.monotonic() >= budget.deadline else 'unresolved'
            row.update(status=status, error=str(error))
    result['collection'] = {'max_download_bytes': budget.maximum, 'downloaded_bytes': budget.used,
        'max_file_bytes': MAX_BYTES, 'max_attempts': args.max_attempts, 'attempted': attempted, 'seconds_limit': args.seconds,
        'elapsed_seconds': time.monotonic()-started,
        'statuses': dict(Counter(row['status'] for row in result['archives']))}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with args.report.open('x') as f: json.dump(result, f, indent=2); f.write('\n')
    print(json.dumps(result['collection']))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
