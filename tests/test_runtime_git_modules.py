import copy
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('runtime_git_modules', Path(__file__).parents[1] / 'packaging/verify-runtime-git-modules.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture():
    def source(kind, url, commit):
        config = {'kind': kind}
        if kind == 'git_module':
            config['path'] = 'vendor/module'
        return {'source': {'url': url}, 'commit': commit, 'source_kinds': [kind], 'owners': ['owner'],
                'configuration_evidence': [{'owner': 'owner', 'matches': [{'kind': kind, 'config': config}]}]}
    rows = [source('git_repo', 'https://example.com/parent', 'a' * 40),
            source('git_module', 'https://example.com/child', 'b' * 40)]
    captures = [{'url': row['source']['url'], 'commit': row['commit'], 'status': 'verified',
                 'git_objects_verified': True, 'gitlinks': []} for row in rows]
    captures[0]['gitlinks'] = [{'path': 'vendor/module', 'commit': 'b' * 40,
                              'url': 'https://example.com/child', 'declared_url': '../child'}]
    return {'sources': rows}, {'sources': captures}


def test_exact_module_pin():
    report = module.reconcile(*fixture())
    assert report['summary']['statuses'] == {'gitlink-matched': 1}
    assert not report['complete_corresponding_source']
    assert report['relationships'][0]['url_relationship'] == 'matches'


def test_explicit_ref_and_url_override_remain_visible():
    inventory, capture = fixture()
    capture['sources'][0]['gitlinks'][0].update(commit='c' * 40, url='https://example.com/old')
    row = module.reconcile(inventory, capture)['relationships'][0]
    assert row['status'] == 'explicit-ref-differs-from-gitlink'
    assert row['commit'] == 'b' * 40 and row['gitlink_commit'] == 'c' * 40
    assert row['url_relationship'] == 'explicit-recipe-url'


@pytest.mark.parametrize('index', [0, 1])
def test_missing_capture_is_unresolved(index):
    inventory, capture = fixture()
    del capture['sources'][index]
    assert module.reconcile(inventory, capture)['summary']['statuses'] == {'unresolved': 1}


def test_wrong_identity_does_not_match():
    inventory, capture = fixture()
    capture['sources'][1]['url'] += '-wrong'
    assert module.reconcile(inventory, capture)['summary']['statuses'] == {'unresolved': 1}


def test_missing_parent_gitlink_is_unresolved():
    inventory, capture = fixture()
    capture['sources'][0]['gitlinks'] = []
    assert module.reconcile(inventory, capture)['summary']['statuses'] == {'unresolved': 1}


def test_ambiguous_parent_is_unresolved():
    inventory, capture = fixture()
    parent = copy.deepcopy(inventory['sources'][0]); parent['source']['url'] += '-other'
    inventory['sources'].append(parent)
    assert module.reconcile(inventory, capture)['summary']['statuses'] == {'unresolved': 1}


@pytest.mark.parametrize('path', ['../escape', '/absolute', 'vendor//module', ''])
def test_unsupported_path_is_unresolved(path):
    inventory, capture = fixture()
    inventory['sources'][1]['configuration_evidence'][0]['matches'][0]['config']['path'] = path
    assert module.reconcile(inventory, capture)['summary']['statuses'] == {'unresolved': 1}


def test_other_gitlink_is_not_claimed_required_or_collected():
    inventory, capture = fixture()
    capture['sources'][1]['gitlinks'] = [{'path': 'nested', 'commit': 'd' * 40}]
    report = module.reconcile(inventory, capture)
    assert report['summary']['other_gitlinks'] == 1
    assert report['other_gitlinks'][0]['status'] == 'not-an-explicit-git-module-source'


def test_duplicate_capture_rejected():
    inventory, capture = fixture()
    capture['sources'].append(capture['sources'][0])
    with pytest.raises(ValueError, match='Duplicate'):
        module.reconcile(inventory, capture)


def test_pinned_plugin_evidence():
    if not (module.ROOT / 'build-native-m7-sources').is_dir():
        pytest.skip('needs the locally collected M7 source archives')
    assert len(module.plugin_evidence()['members']) == 4


@pytest.mark.parametrize('digest', [None, '0' * 64])
def test_missing_or_stale_inventory_digest_rejected(tmp_path, digest):
    path = tmp_path / 'inventory.json'; path.write_text('{}')
    with pytest.raises(ValueError, match='inventory checksum mismatch'):
        module.verify_inventory_digest(path, {'inventory_sha256': digest})


def test_matching_inventory_digest(tmp_path):
    path = tmp_path / 'inventory.json'; path.write_text('{}')
    module.verify_inventory_digest(path, {'inventory_sha256': module.sha(path)})
