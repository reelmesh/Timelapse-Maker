"""Small offline fixtures for bounded runtime Git material acquisition."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('runtime_capture', ROOT/'packaging/collect-runtime-git.py')
capture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(capture)
PIN = 'a'*40


@pytest.mark.parametrize('url', ['http://example.org/a', 'file:///tmp/a', 'git://example.org/a',
                               'https://user@example.org/a', 'https://example.org/a?token=x',
                               'https://example.org/a#fragment', 'https://example.org/a\n'])
def test_url_rejection(url):
    with pytest.raises(ValueError):
        capture.check_url(url)


def test_identity_and_inherited_git_environment(monkeypatch):
    assert capture.repo_key('https://example.org/a', PIN) != capture.repo_key('https://example.org/b', PIN)
    monkeypatch.setenv('GIT_CONFIG_COUNT', '1')
    monkeypatch.setenv('GIT_OBJECT_DIRECTORY', '/bad')
    env = capture.git_environment()
    assert 'GIT_CONFIG_COUNT' not in env and 'GIT_OBJECT_DIRECTORY' not in env
    assert env['GIT_ALLOW_PROTOCOL'] == 'https'
    with pytest.raises(ValueError):
        capture.check_commit('main')


def test_submodule_relative_url_and_unsafe_scheme():
    raw = b'submodule.x.path\na/b\0submodule.x.url\n../child.git\0submodule.y.path\ny\0submodule.y.url\nfile:///tmp/bad\0'
    modules = capture.parse_modules(raw, 'https://example.org/group/parent.git')
    assert modules['a/b']['url'] == 'https://example.org/group/child.git'
    assert modules['y']['url'] is None and modules['y']['error']


@pytest.mark.parametrize('raw', [b'submodule.x.path\n../bad\0submodule.x.url\nhttps://example.org/a\0',
                               b'submodule.x.path\na\0submodule.x.path\nb\0',
                               b'submodule.x.path\na\0submodule.x.url\nhttps://example.org/a\0submodule.y.path\na\0submodule.y.url\nhttps://example.org/b\0'])
def test_ambiguous_or_unsafe_submodule_definitions(raw):
    with pytest.raises(ValueError):
        capture.parse_modules(raw, 'https://example.org/main.git')


def fixture_repo(tmp_path):
    work = tmp_path/'work'; work.mkdir()
    env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
               GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
               GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')
    def git(*args):
        return subprocess.check_output(['/usr/bin/git', '-C', str(work), *args], env=env, stderr=subprocess.DEVNULL)
    git('init', '--template=')
    (work/'file').write_text('source fixture\n')
    (work/'.gitmodules').write_text('[submodule "child"]\n path = child\n url = ../child.git\n')
    (work/'large.pointer').write_text('version https://git-lfs.github.com/spec/v1\noid sha256:'+'b'*64+'\nsize 1234\n')
    git('add', '.')
    git('update-index', '--add', '--cacheinfo', '160000,'+PIN+',child')
    git('commit', '-m', 'fixture')
    commit = git('rev-parse', 'HEAD').decode().strip()
    out = tmp_path/'objects'; out.mkdir()
    url = 'https://example.org/group/parent.git'
    repo = out/(capture.repo_key(url, commit)+'.git')
    subprocess.run(['/usr/bin/git', 'clone', '--bare', '--no-local', str(work), str(repo)],
                   env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    capture.atomic_json(repo/'capture-identity.json', {'url': url, 'commit': commit})
    row = {'source': {'url': url, 'commit': commit}, 'commit': commit, 'owners': ['fixture:parent']}
    return out, repo, row


def test_offline_objects_gitlinks_and_lfs_are_truthful(tmp_path):
    out, repo, row = fixture_repo(tmp_path)
    collector = capture.Collector(out, offline=True, disk_reserve=0)
    result = collector.capture(row)
    assert result['status'] == 'verified'
    assert result['git_objects_verified']
    assert result['gitlinks'] == [{'path': 'child', 'commit': PIN,
                                   'declared_url': '../child.git', 'url': 'https://example.org/group/child.git'}]
    assert result['possible_lfs_paths'] and not result['recursive_submodule_closure_verified']
    assert not (repo/'child').exists()
    assert collector.capture(row)['status'] == 'verified'


def test_wrong_cached_identity_and_external_alternates_rejected(tmp_path):
    out, repo, row = fixture_repo(tmp_path)
    collector = capture.Collector(out, offline=True, disk_reserve=0)
    marker = repo/'capture-identity.json'; original = marker.read_bytes()
    marker.write_text('{}')
    assert collector.capture(row)['status'] == 'failed'
    marker.write_bytes(original)
    (repo/'objects/info/alternates').write_text('/outside')
    assert 'Alternate' in collector.capture(row)['error']


def test_symlink_config_rejected_before_write(tmp_path):
    out, repo, row = fixture_repo(tmp_path)
    outside = tmp_path/'outside'; outside.write_text('keep')
    (repo/'config').unlink(); (repo/'config').symlink_to(outside)
    # Initial collector inventory also rejects symlinks, before any Git execution.
    with pytest.raises(ValueError, match='symlink'):
        capture.Collector(out, offline=True, disk_reserve=0)
    assert outside.read_text() == 'keep'


def test_missing_offline_and_budget_stops(tmp_path):
    out = tmp_path/'objects'
    row = {'source': {'url': 'https://example.org/a', 'commit': PIN}, 'commit': PIN}
    collector = capture.Collector(out, offline=True, disk_reserve=0, max_batch=1)
    assert collector.capture(row)['status'] == 'failed'
    (out/'growth').write_bytes(b'xx')
    with pytest.raises(ValueError, match='Batch byte'):
        collector.guard(out/'absent')
    assert collector.budget_stopped


def test_atomic_receipt_and_source_byte_limit(tmp_path):
    path = tmp_path/'receipt.json'; capture.atomic_json(path, {'result': 1})
    capture.atomic_json(path, {'result': 2})
    assert json.loads(path.read_text()) == {'result': 2}
    collector = capture.Collector(tmp_path/'objects', disk_reserve=0, max_source=1)
    repo = collector.output/'repo'; repo.mkdir(); (repo/'bytes').write_bytes(b'xx')
    with pytest.raises(ValueError, match='Per-source'):
        collector.guard(repo)


def test_command_timeout_kills_child(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    spawned = []
    def sleeping_child(command, **kwargs):
        process = real_popen([sys.executable, '-c', 'import time;time.sleep(30)'], **kwargs)
        spawned.append(process)
        return process
    monkeypatch.setattr(capture.subprocess, 'Popen', sleeping_child)
    collector = capture.Collector(tmp_path/'objects', disk_reserve=0, timeout=.01)
    with pytest.raises(TimeoutError):
        collector.run(collector.output/'repo', 'status')
    assert spawned[0].poll() is not None


def test_invalid_source_persists_failure(tmp_path):
    collector = capture.Collector(tmp_path/'objects', disk_reserve=0)
    row = {'source': {'url': 'file:///bad', 'commit': PIN}, 'commit': PIN}
    assert collector.capture(row)['status'] == 'failed'


def test_config_symlink_added_after_initial_inventory_is_rejected(tmp_path):
    out, repo, row = fixture_repo(tmp_path)
    collector = capture.Collector(out, offline=True, disk_reserve=0)
    outside = tmp_path/'outside'; outside.write_text('keep')
    (repo/'config').unlink(); (repo/'config').symlink_to(outside)
    assert collector.capture(row)['status'] == 'failed'
    assert outside.read_text() == 'keep'


def test_repository_symlink_added_after_initial_inventory_is_rejected(tmp_path):
    collector = capture.Collector(tmp_path/'objects', offline=True, disk_reserve=0)
    row = {'source': {'url': 'https://example.org/a', 'commit': PIN}, 'commit': PIN}
    repo = collector.output/(capture.repo_key(row['source']['url'], PIN)+'.git')
    outside = tmp_path/'outside'; outside.mkdir(); (outside/'config').write_text('keep')
    repo.symlink_to(outside, target_is_directory=True)
    assert collector.capture(row)['status'] == 'failed'
    assert (outside/'config').read_text() == 'keep'


def test_signal_handler_raises_for_cleanup():
    with pytest.raises(KeyboardInterrupt):
        capture.interrupted(15, None)


def test_size_sampling_tolerates_git_temporary_rename(tmp_path, monkeypatch):
    original = Path.stat
    vanished = tmp_path/'vanished'; vanished.write_text('temporary')
    def stat(path, *args, **kwargs):
        if path == vanished:
            raise FileNotFoundError(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'stat', stat)
    assert capture.directory_bytes(tmp_path) == 0


def test_duplicate_pin_aliases_preserve_associations_and_coverage():
    url = 'https://example.org/shared.git'
    rows = [
        {'source': {'url': url, 'commit': 'tag-a-0-g'+PIN}, 'commit': PIN, 'owners': ['a', 'shared']},
        {'source': {'url': url, 'commit': 'tag-b-0-g'+PIN}, 'commit': PIN, 'owners': ['b', 'shared']},
        {'source': {'url': url, 'commit': 'b'*40}, 'commit': 'b'*40, 'owners': ['c']},
    ]
    # Normalization upgrades an existing receipt whose last alias overwrote owners.
    results = {(url, PIN): {'url': url, 'commit': PIN, 'source_ref': 'old',
                            'owners': ['b'], 'status': 'verified'}}
    report = {}
    capture.refresh_report(report, rows, results)
    source, = report['sources']
    assert source['source_refs'] == ['tag-a-0-g'+PIN, 'tag-b-0-g'+PIN]
    assert source['source_ref'] == rows[0]['source']['commit']
    assert source['owners'] == ['a', 'b', 'shared'] and source['inventory_row_count'] == 2
    assert report['inventory_sources'] == 3 and report['inventory_git_identities'] == 2
    assert report['not_attempted'] == report['unattempted_inventory_rows'] == 1
    assert report['attempted_inventory_rows'] == report['covered_inventory_rows'] == 2
    results[(url, 'b'*40)] = {'url': url, 'commit': 'b'*40, 'status': 'failed'}
    capture.refresh_report(report, rows, results)
    assert report['not_attempted'] == report['unattempted_inventory_rows'] == 0
    assert report['attempted_inventory_rows'] == 3 and report['covered_inventory_rows'] == 2
    assert report['summary'] == {'verified': 1, 'failed': 1}


def test_resume_rejects_record_outside_inventory():
    with pytest.raises(ValueError, match='absent from inventory'):
        capture.refresh_report({}, [], {('https://example.org/unknown', PIN): {'status': 'verified'}})
