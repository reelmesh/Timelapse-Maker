import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('cache_map', Path(__file__).parents[1]/'packaging/map-runtime-cache.py')
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)


def fixture(tmp_path, sources):
    project = tmp_path/'projects'/'test-project'
    project.mkdir(parents=True)
    return project, {'elements': [{'name': 'component.bst', 'project_directory': str(project), 'sources': sources}]}


def source(kind, ref=None, **config):
    return {'kind': kind, 'ref': ref, 'config': config, 'original_url': config.get('url'),
            'resolved_url': config.get('url')}


def test_exact_archive_url_and_hash(tmp_path):
    _, graph = fixture(tmp_path, [source('tar', 'a'*64, url='https://example.test/a')])
    record = {'url': 'https://example.test/a', 'sha256': 'a'*64, 'status': 'verified'}
    args = ({'archives': [record]}, {'sources': []}, {'sources': []}, tmp_path)
    result = m.map_sources(graph, *args)
    assert result['counts'] == {'archive-record-matched': 1}
    graph['elements'][0]['sources'][0]['resolved_url'] += '/different'
    assert m.map_sources(graph, *args)['counts'] == {'unmapped': 1}
    graph['elements'][0]['sources'][0]['resolved_url'] = record['url']
    record['status'] = 'pending'
    assert m.map_sources(graph, *args)['counts'] == {'unmapped': 1}


@pytest.mark.parametrize('kind', ['git', 'git_repo'])
def test_git_describe_ref_requires_full_identity(tmp_path, kind):
    _, graph = fixture(tmp_path, [source(kind, 'v1-0-g'+'a'*40, url='https://example.test/git')])
    record = {'url': 'https://example.test/git', 'commit': 'a'*40, 'status': 'verified'}
    args = ({'archives': []}, {'sources': [record]}, {'sources': []}, tmp_path)
    result = m.map_sources(graph, *args)['sources'][0]
    assert result['status'] == 'git-record-matched' and result['git_staging_requires_review']
    graph['elements'][0]['sources'][0]['ref'] = 'v1-0-gaaaa'
    assert m.map_sources(graph, *args)['counts'] == {'unmapped': 1}


def context(project, path, payload):
    return {'project': project, 'revision': 'revision', 'members': [
        {'path': path, 'type': 'file', 'mode': 0o644, 'bytes': len(payload),
         'sha256': hashlib.sha256(payload).hexdigest()}]}


def test_local_context_disambiguates_and_rehashes(tmp_path):
    project, graph = fixture(tmp_path, [source('patch', path='fix.patch')])
    (project/'fix.patch').write_bytes(b'patch')
    (project/'fix.patch').chmod(0o644)
    local = {'sources': [{'source': {'type': 'patch', 'path': 'fix.patch'}, 'contexts': [
        context('other-project', 'fix.patch', b'wrong'), context('test-project', 'fix.patch', b'patch')]}]}
    args = ({'archives': []}, {'sources': []}, local, tmp_path)
    result = m.map_sources(graph, *args)['sources'][0]
    assert result['status'] == 'local-context-verified'
    assert result['local_context']['candidate_contexts'] == 2
    (project/'fix.patch').write_bytes(b'bad!!')
    assert m.map_sources(graph, *args)['counts'] == {'local-context-mismatch': 1}


def test_local_mode_and_inventory_changes_reject(tmp_path):
    project, _ = fixture(tmp_path, [])
    path = project/'input';path.mkdir();(path/'file').write_bytes(b'hi')
    path.chmod(0o755);(path/'file').chmod(0o644)
    c = context('test-project', 'input/file', b'hi')
    c['members'].insert(0, {'path': 'input', 'type': 'directory', 'mode': 0o755})
    assert m.verify_local(project, 'input', c)
    (path/'file').chmod(0o755)
    assert not m.verify_local(project, 'input', c)
    (path/'file').chmod(0o644);(path/'extra').write_text('extra')
    assert not m.verify_local(project, 'input', c)


@pytest.mark.parametrize('path', ['../escape', '/absolute', 'a/../b', ''])
def test_unsafe_local_path_rejects(tmp_path, path):
    with pytest.raises(ValueError): m.verify_local(tmp_path, path, {'members': []})


def test_local_symlink_parent_escape_rejects(tmp_path):
    project, _ = fixture(tmp_path, [])
    (project/'link').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match='escapes'):
        m.verify_local(project, 'link/file', context('test-project', 'link/file', b'hi'))


def test_local_link_inventory(tmp_path):
    project, _ = fixture(tmp_path, [])
    (project/'link').symlink_to('destination')
    c = {'members': [{'path': 'link', 'type': 'symlink', 'target': 'destination'}]}
    assert m.verify_local(project, 'link', c)
    c['members'][0]['target'] = 'wrong'
    assert not m.verify_local(project, 'link', c)


def test_foreign_project_rejected(tmp_path):
    _, graph = fixture(tmp_path, [])
    graph['elements'][0]['project_directory'] = '/tmp'
    with pytest.raises(ValueError, match='outside'): m.map_sources(graph, {'archives': []}, {'sources': []}, {'sources': []}, tmp_path)


def test_bounded_json_and_new_report(tmp_path, monkeypatch):
    monkeypatch.setattr(m, 'MAX_JSON', 10)
    p=tmp_path/'data';p.write_text(' '*11)
    with pytest.raises(ValueError, match='size'): m.read_json(p)
    with pytest.raises(ValueError, match='size'): m.write_json(tmp_path/'large', {'large': 'a'*20})
    with pytest.raises(FileExistsError): m.write_json(p, {})


def test_local_byte_limit(tmp_path, monkeypatch):
    project, _ = fixture(tmp_path, []);(project/'file').write_bytes(b'hello');(project/'file').chmod(0o644)
    monkeypatch.setattr(m, 'MAX_LOCAL_BYTES', 4)
    with pytest.raises(ValueError, match='bytes limit'): m.verify_local(project, 'file', context('test-project', 'file', b'hello'))
