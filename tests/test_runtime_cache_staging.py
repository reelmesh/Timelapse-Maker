import hashlib
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location('stage_cache', Path(__file__).parents[1]/'packaging/stage-runtime-cache.py')
cache = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cache)


def fixture(tmp_path, kind='tar'):
    payload = b'exact retained bytes'; digest = hashlib.sha256(payload).hexdigest()
    archives = tmp_path/'archives'; archives.mkdir()
    source = archives/(digest+'.source'); source.write_bytes(payload)
    row = {'element': 'sdk.bst:components/example.bst', 'source_index': 0, 'kind': kind,
           'original_url': 'upstream:example-1.tar.gz', 'resolved_url': 'https://example.org/example-1.tar.gz',
           'ref': digest}
    pin = {'url': row['resolved_url'], 'sha256': digest, 'filename': source.name,
           'bytes': len(payload), 'status': 'verified'}
    return {'sources': [row]}, {'archives': [pin]}, archives, source


def run(tmp_path, mapping, inventory, archives, **kw):
    return cache.stage(tmp_path, mapping, inventory, archives, tmp_path/'mirror',
                       ['sdk.bst:components/example.bst'], **kw)


@pytest.mark.parametrize('kind', ['tar', 'zip', 'remote'])
def test_exact_bytes_use_original_alias_and_are_independent(tmp_path, kind):
    mapping, inventory, archives, source = fixture(tmp_path, kind)
    result = run(tmp_path, mapping, inventory, archives)
    target = tmp_path/'mirror'/kind/'upstream_example_1_tar_gz'/mapping['sources'][0]['ref']
    assert target.read_bytes() == source.read_bytes()
    assert target.stat().st_ino != source.stat().st_ino
    target.write_bytes(b'cache changed')
    assert source.read_bytes() == b'exact retained bytes'
    assert result['network_used'] is False
    assert result['source_checkout_verified'] is False


@pytest.mark.parametrize('field,value', [('url', 'https://other.org/a'), ('status', 'missing'),
    ('filename', '../escape'), ('bytes', -1), ('bytes', 999999999)])
def test_inventory_identity_and_bounds_fail_closed(tmp_path, field, value):
    mapping, inventory, archives, _ = fixture(tmp_path)
    inventory['archives'][0][field] = value
    with pytest.raises(ValueError): run(tmp_path, mapping, inventory, archives)
    assert not (tmp_path/'mirror').exists()


def test_checksum_failure_never_publishes_source(tmp_path):
    mapping, inventory, archives, source = fixture(tmp_path)
    source.write_bytes(b'x'*source.stat().st_size)
    with pytest.raises(ValueError, match='checksum'): run(tmp_path, mapping, inventory, archives)
    assert not list((tmp_path/'mirror').rglob('*.partial'))
    assert not any(p.is_file() for p in (tmp_path/'mirror').rglob('*'))


def test_size_change_rejected_before_destination(tmp_path):
    mapping, inventory, archives, source = fixture(tmp_path)
    source.write_bytes(b'short')
    with pytest.raises(ValueError, match='size'): run(tmp_path, mapping, inventory, archives)
    assert not (tmp_path/'mirror').exists()


def test_symlink_input_rejected(tmp_path):
    mapping, inventory, archives, source = fixture(tmp_path)
    other = tmp_path/'other'; source.rename(other); source.symlink_to(other)
    with pytest.raises(ValueError, match='nonsymlink'): run(tmp_path, mapping, inventory, archives)


def test_destination_and_selection_restrictions(tmp_path):
    mapping, inventory, archives, _ = fixture(tmp_path)
    with pytest.raises(ValueError, match='absent'):
        cache.stage(tmp_path,mapping,inventory,archives,tmp_path/'mirror',['missing.bst'])
    with pytest.raises(ValueError, match='workspace child'):
        cache.stage(tmp_path,mapping,inventory,archives,tmp_path.parent/'escape',['sdk.bst:components/example.bst'])
    (tmp_path/'mirror').mkdir(); (tmp_path/'mirror/keep').write_text('keep')
    with pytest.raises(FileExistsError): run(tmp_path,mapping,inventory,archives)
    assert (tmp_path/'mirror/keep').read_text() == 'keep'


def test_duplicate_mirror_is_copied_once_and_git_is_deferred(tmp_path):
    mapping, inventory, archives, _ = fixture(tmp_path)
    mapping['sources'] += [mapping['sources'][0].copy(), mapping['sources'][0] | {'kind':'git','source_index':2}]
    result=run(tmp_path,mapping,inventory,archives)
    assert len(result['archives'])==1
    assert result['bytes']==inventory['archives'][0]['bytes']
    assert result['deferred'][0]['kind']=='git'


def test_aggregate_budget_and_empty_supported_selection(tmp_path):
    mapping, inventory, archives, source = fixture(tmp_path)
    with pytest.raises(ValueError, match='budget'): run(tmp_path,mapping,inventory,archives,maximum=source.stat().st_size-1)
    mapping['sources'][0]['kind']='git'
    with pytest.raises(ValueError, match='no supported'): run(tmp_path,mapping,inventory,archives)


def test_ref_and_original_url_validation():
    for row in [{'kind':'tar','original_url':'x','ref':'../escape'},
                {'kind':'tar','original_url':'x'*241,'ref':'a'*64},
                {'kind':'tar','original_url':'','ref':'a'*64}]:
        with pytest.raises(ValueError): cache.mirror_path(row)


def test_json_input_bound(tmp_path):
    large=tmp_path/'large.json'
    with large.open('wb') as out: out.truncate(16*1024**2+1)
    with pytest.raises(ValueError,match='16 MiB'): cache.read_json(large)
