import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

spec = importlib.util.spec_from_file_location('collect_mcp_sources', Path(__file__).parents[1] / 'packaging/collect-mcp-sources.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def source_bytes(name='demo', version='1.0'):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        data = f'Name: {name}\nVersion: {version}\n'.encode()
        entry = tarfile.TarInfo('demo-1.0/PKG-INFO'); entry.size = len(data)
        archive.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()


def release(data):
    return {'name': 'demo', 'version': '1.0', 'status': 'resolved', 'source': {
        'filename': 'demo-1.0.tar.gz', 'url': 'https://files.pythonhosted.org/demo-1.0.tar.gz',
        'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}}


def test_collect_verifies_identity_hash_and_reuses_exact_cache(tmp_path):
    data = source_bytes(); row = release(data)
    path = collector.collect(row, tmp_path, lambda _: data)
    assert path.read_bytes() == data
    assert collector.collect(row, tmp_path, lambda _: pytest.fail('cache downloaded again')) == path
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('problem', ['hash', 'identity', 'existing', 'symlink'])
def test_failure_never_publishes_or_replaces_destination(tmp_path, problem):
    data = source_bytes(version='2.0' if problem == 'identity' else '1.0')
    row = release(data); destination = tmp_path / row['source']['filename']
    if problem == 'hash': row['source']['sha256'] = '0' * 64
    if problem == 'existing': destination.write_bytes(b'keep')
    if problem == 'symlink': destination.symlink_to(tmp_path / 'absent')
    with pytest.raises(ValueError): collector.collect(row, tmp_path, lambda _: data)
    if problem == 'existing': assert destination.read_bytes() == b'keep'
    elif problem == 'symlink': assert destination.is_symlink() and not destination.exists()
    else: assert not destination.exists()
    assert not list(tmp_path.glob('.source-*'))


@pytest.mark.parametrize('problem', ['missing-sdist', 'wrong-wheel', 'wrong-release'])
def test_resolution_records_exact_release_failure_without_substitution(problem):
    wheel = {'url': 'https://files.pythonhosted.org/demo-1.0-py3-none-any.whl', 'sha256': 'a' * 64}
    metadata = {'info': {'name': 'demo', 'version': '1.0'}, 'urls': [
        {'filename': 'demo-1.0-py3-none-any.whl', 'digests': {'sha256': 'a' * 64}, 'packagetype': 'bdist_wheel'}]}
    if problem == 'wrong-wheel': metadata['urls'][0]['digests']['sha256'] = 'b' * 64
    if problem == 'wrong-release': metadata['info']['version'] = '2.0'
    row = collector.resolve_one(wheel, lambda *_: json.dumps(metadata).encode())
    assert row['status'] == 'unresolved' and 'source' not in row
    assert row['version'] == '1.0' and row['wheel'] == wheel


def test_nonofficial_download_endpoint_rejected():
    with pytest.raises(ValueError, match='official PyPI'):
        collector.fetch('https://example.org/archive.tar.gz')
