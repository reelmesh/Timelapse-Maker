"""Tiny offline object stores exercise segmented closure, without source execution."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('segmented', ROOT/'packaging/collect-segmented-git.py')
segmented = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(segmented)


def fixture(tmp_path, monkeypatch):
    source = tmp_path/'source'; source.mkdir()
    env = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
               GIT_AUTHOR_NAME='Fixture', GIT_COMMITTER_NAME='Fixture',
               GIT_AUTHOR_EMAIL='fixture@example.invalid', GIT_COMMITTER_EMAIL='fixture@example.invalid')
    def git(*args):
        return subprocess.check_output(['/usr/bin/git', '-C', str(source), *args], env=env,
                                       stderr=subprocess.DEVNULL).decode().strip()
    git('init', '--template=')
    (source/'file').write_text('exact source fixture\n')
    git('add', 'file'); git('commit', '-m', 'fixture')
    commit, tree, blob = git('rev-parse', 'HEAD'), git('rev-parse', 'HEAD^{tree}'), git('rev-parse', 'HEAD:file')
    monkeypatch.setattr(segmented, 'COMMIT', commit)
    monkeypatch.setattr(segmented, 'IDENTITY', dict(segmented.IDENTITY, commit=commit))
    collector = segmented.Segmented(tmp_path/'capture', disk_reserve=0)
    collector.initialize(collector.meta)
    shard = collector.output/'shard-0000.git'; collector.initialize(shard)
    for oid, target in ((commit, collector.meta), (tree, collector.meta), (blob, shard)):
        p = target/'objects'/oid[:2]/oid[2:]; p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source/'.git/objects'/oid[:2]/oid[2:], p)
    collector.runner.run(collector.meta, 'update-ref', 'refs/heads/material', commit)
    collector.runner.run(collector.meta, 'symbolic-ref', 'HEAD', 'refs/heads/material')
    (collector.meta/'shallow').write_text(commit+'\n')
    # A promise marker must not be allowed to hide a missing final blob.
    (collector.meta/'objects/pack/fixture.promisor').write_text('')
    collector.report.update(blobs=[blob], gitlinks=[], tree=tree,
                            shallow_boundary=[commit], metadata_files=segmented.files(collector.meta),
                            shards=[{'repository': shard.name, 'blobs': [blob],
                                     'bytes': segmented.capture.directory_bytes(shard),
                                     'files': segmented.files(shard)}])
    collector.save()
    return collector, shard, blob


def test_complete_graph_uses_relative_alternates_without_promises(tmp_path, monkeypatch):
    c, shard, blob = fixture(tmp_path, monkeypatch)
    c.verify()
    assert c.report['git_objects_verified'] and c.report['remaining_blobs'] == 0
    verification = c.output/c.report['verification_repository']
    assert not list(verification.rglob('*.promisor'))
    assert (verification/'objects/info/alternates').read_text() == '../../shard-0000.git/objects\n'
    assert c.runner.run(verification, 'cat-file', '-p', blob) == b'exact source fixture\n'
    assert not (c.output/'file').exists()


def test_missing_shard_fails_before_closure(tmp_path, monkeypatch):
    c, shard, blob = fixture(tmp_path, monkeypatch)
    c.report['shards'] = []
    with pytest.raises(ValueError, match='Missing blob'):
        c.verify()
    assert not c.report['git_objects_verified']


def test_mutated_shard_rejected(tmp_path, monkeypatch):
    c, shard, blob = fixture(tmp_path, monkeypatch)
    (shard/'objects'/blob[:2]/blob[2:]).write_bytes(b'changed')
    with pytest.raises(ValueError, match='Shard bytes'):
        c.verify()


def test_final_connectivity_does_not_trust_promises(tmp_path, monkeypatch):
    c, shard, blob = fixture(tmp_path, monkeypatch)
    (shard/'objects'/blob[:2]/blob[2:]).unlink()
    c.report['shards'][0]['files'] = segmented.files(shard)
    with pytest.raises(ValueError):
        c.verify()
    assert not c.report['git_objects_verified']


@pytest.mark.parametrize('name', ['../other.git', '/tmp/other.git', 'shard-1.git', 'shard-0000.git/objects'])
def test_shard_path_rejected(tmp_path, name):
    c = segmented.Segmented(tmp_path/'capture', disk_reserve=0)
    with pytest.raises(ValueError, match='Invalid shard'):
        c.shard_path(name)


def test_identity_and_symlink_rejection(tmp_path):
    c = segmented.Segmented(tmp_path/'capture', disk_reserve=0)
    c.report['identity'] = {}; c.save()
    with pytest.raises(ValueError, match='identity'):
        segmented.Segmented(c.output, disk_reserve=0)
    (c.output/'link').symlink_to(tmp_path/'outside')
    with pytest.raises(ValueError, match='symlink'):
        segmented.Segmented(c.output, disk_reserve=0)


def test_tree_inventory_rejects_invalid_ids_and_records_links():
    pin = 'a'*40
    blobs, links = segmented.tree_blobs(f'100644 blob {pin}\tfile\0'.encode()+f'160000 commit {pin}\tmodule\0'.encode())
    assert blobs == [pin] and links == [{'path': 'module', 'commit': pin}]
    with pytest.raises(ValueError):
        segmented.tree_blobs(b'100644 blob BAD\tfile\0')


def test_batch_failure_preserves_retryable_missing_set(tmp_path, monkeypatch):
    c = segmented.Segmented(tmp_path/'capture', disk_reserve=0)
    pin = 'a'*40; c.report['blobs'] = [pin]
    real_run = c.runner.run
    def run(repo, *args, **kwargs):
        if args[0] == 'fetch':
            raise ValueError('Per-source byte limit exceeded')
        return real_run(repo, *args, **kwargs)
    monkeypatch.setattr(c.runner, 'run', run)
    c.batch(1)
    assert c.report['remaining_blobs'] == 1 and not c.report['shards']
    assert c.report['failures'][0]['blobs'] == [pin]
    assert not c.report['git_objects_verified']


def test_batch_limits_and_completed_state(tmp_path):
    c = segmented.Segmented(tmp_path/'capture', disk_reserve=0)
    c.report['blobs'] = []
    for count in (0, 65):
        with pytest.raises(ValueError):
            c.batch(count)
    c.report['git_objects_verified'] = True
    with pytest.raises(ValueError):
        c.batch(1)


def test_interrupted_verification_can_retry(tmp_path, monkeypatch):
    c, shard, blob = fixture(tmp_path, monkeypatch)
    original = segmented.files(c.meta)
    real_run = c.runner.run
    def interrupted(repo, *args, **kwargs):
        if '--connectivity-only' in args:
            raise KeyboardInterrupt
        return real_run(repo, *args, **kwargs)
    monkeypatch.setattr(c.runner, 'run', interrupted)
    with pytest.raises(KeyboardInterrupt):
        c.verify()
    assert segmented.files(c.meta) == original
    assert not c.report['git_objects_verified']
    monkeypatch.setattr(c.runner, 'run', real_run)
    c.verify()
    assert c.report['git_objects_verified']
    assert c.report['verification_repository'] == 'verify-0001.git'
