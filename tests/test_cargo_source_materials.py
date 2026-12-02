import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile

import pytest

spec = importlib.util.spec_from_file_location('cargo_sources', Path(__file__).parents[1] / 'packaging/collect-cargo-sources.py')
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def archive(version='1.0.0', member='demo-1.0.0/Cargo.toml'):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as output:
        data = f'[package]\nname = "demo"\nversion = "{version}"\n'.encode()
        item = tarfile.TarInfo(member); item.size = len(data)
        output.addfile(item, io.BytesIO(data))
    return buffer.getvalue()


def pin(data):
    return {'name': 'demo', 'version': '1.0.0', 'checksum': hashlib.sha256(data).hexdigest(),
            'source': collector.REGISTRY}


def rows(data):
    return collector.pinned_crates({'native_source_inventory': [
        {'name': 'owner', 'registry_crates': [pin(data)]}]})


def test_verified_cache_reuse(tmp_path):
    data = archive(); row, = rows(data)
    destination = collector.collect(row, tmp_path, lambda _: data)
    assert destination.read_bytes() == data
    assert collector.collect(row, tmp_path, lambda _: pytest.fail('re-downloaded')) == destination
    assert list(tmp_path.iterdir()) == [destination]


@pytest.mark.parametrize('problem', ['hash', 'identity', 'path', 'existing', 'symlink', 'parent-symlink'])
def test_bad_material_or_destination_preserved(tmp_path, problem):
    data = archive(version='2.0.0' if problem == 'identity' else '1.0.0',
                   member='../Cargo.toml' if problem == 'path' else 'demo-1.0.0/Cargo.toml')
    row, = rows(data)
    output = tmp_path / 'output'; output.mkdir()
    target = output / row['filename']
    if problem == 'hash': row['sha256'] = '0' * 64
    if problem == 'existing': target.write_bytes(b'keep')
    if problem == 'symlink': target.symlink_to(tmp_path / 'missing')
    if problem == 'parent-symlink':
        alias = tmp_path / 'alias'; alias.symlink_to(output, target_is_directory=True); output = alias
    with pytest.raises((OSError, ValueError)):
        collector.collect(row, output, lambda _: data)
    if problem == 'existing': assert target.read_bytes() == b'keep'
    elif problem == 'symlink': assert target.is_symlink()
    else: assert not target.exists()
    assert not list(output.glob('.crate-*'))


def test_competing_publication_preserved(tmp_path):
    data = archive(); row, = rows(data)
    target = tmp_path / row['filename']
    def fetch(_):
        target.write_bytes(b'competitor')
        return data
    with pytest.raises(FileExistsError): collector.collect(row, tmp_path, fetch)
    assert target.read_bytes() == b'competitor' and list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize('problem', ['link', 'duplicate', 'alias'])
def test_archive_links_and_duplicate_identity_rejected(tmp_path, problem):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as output:
        for i in range(2):
            item = tarfile.TarInfo('demo-1.0.0/Cargo.toml')
            if problem == 'alias' and i == 1:
                item.name = 'demo-1.0.0/./Cargo.toml'
            data = b'[package]\nname="demo"\nversion="1.0.0"\n'
            if problem == 'link' and i == 1:
                item.type = tarfile.SYMTYPE; item.linkname = '/etc/passwd'; data = b''
            item.size = len(data)
            output.addfile(item, io.BytesIO(data))
    data = buffer.getvalue(); row, = rows(data)
    with pytest.raises(ValueError): collector.collect(row, tmp_path, lambda _: data)
    assert not list(tmp_path.iterdir())


def test_shared_pins_deduplicate_and_conflicts_rejected():
    p = pin(archive())
    manifest = {'native_source_inventory': [{'name': 'one', 'registry_crates': [p]},
                                           {'name': 'two', 'registry_crates': [dict(p)]}]}
    row, = collector.pinned_crates(manifest)
    assert row['owners'] == ['one', 'two']
    manifest['native_source_inventory'][1]['registry_crates'][0]['checksum'] = '0' * 64
    with pytest.raises(ValueError, match='Conflicting'): collector.pinned_crates(manifest)


@pytest.mark.parametrize('url', ['http://static.crates.io/test', 'https://example.org/test',
                               'https://user@static.crates.io/test', 'https://static.crates.io:443/test'])
def test_noncanonical_endpoint_rejected(url):
    with pytest.raises(ValueError): collector.fetch(url)
