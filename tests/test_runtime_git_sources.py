"""Offline, bounded checks for Git manifest/configuration reconciliation."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('runtime_git', ROOT / 'packaging/reconcile-runtime-git.py')
git = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(git)
PIN = 'a' * 40


@pytest.mark.parametrize('ref', [PIN, 'v1.2-0-g' + PIN, 'release/name-17-g' + PIN])
def test_immutable_commit(ref):
    assert git.immutable_commit(ref) == PIN


@pytest.mark.parametrize('ref', ['main', 'v1.2', 'v1.2-0-gabcdef0', PIN + '-dirty', 'A' * 40,
                               'v1.2-0-g' + PIN + '-dirty', None, {'git-ref': PIN}])
def test_reject_mutable_abbreviated_or_malformed_ref(ref):
    with pytest.raises(ValueError):
        git.immutable_commit(ref)


def config(extra=None):
    projects = {
        git.GNOME: {'include/aliases.yml': b'aliases: {test: "https://example.org/"}',
                    'elements/freedesktop-sdk.bst': b'config:\n  overrides: {components/overridden.bst: sdk/override.bst}',
                    'elements/sdk/override.bst': f'sources:\n- kind: git_repo\n  url: test:override\n  ref: {PIN}\n'.encode()},
        git.FDSDK: {'include/_private/aliases.yml': b'test: https://example.org/',
                   'elements/test.bst': b'(@): elements/source.yml',
                   'elements/source.yml': f'sources:\n- kind: git_repo\n  url: test:repo\n  ref: {PIN}\n'.encode()}}
    if extra:
        projects[git.FDSDK].update(extra)
    return git.Configuration(projects)


def row(url='https://example.org/repo', commit=PIN, owner='test.bst'):
    return {'source': {'type': 'git', 'url': url, 'commit': commit},
            'owners': ['manifest.json:' + owner]}


def test_inheritance_requires_both_exact_url_and_ref():
    results = git.reconcile([row(), row(url='https://other.org/repo'), row(commit='b'*40)], config(), [])
    assert [r['status'] for r in results] == ['configuration-pin-matched', 'unresolved', 'unresolved']
    match = results[0]['configuration_evidence'][0]['matches'][0]
    assert match['include_chain'] == ['freedesktop-sdk:elements/test.bst',
                                      'freedesktop-sdk:elements/source.yml']
    assert not results[0]['git_objects_verified']


def test_override_uses_gnome_owner():
    result = git.reconcile([row(url='https://example.org/override', owner='components/overridden.bst')], config(), [])[0]
    assert result['status'] == 'configuration-pin-matched'
    assert result['configuration_evidence'][0]['override_from'] == 'components/overridden.bst'


def test_missing_include_and_cycle_are_unresolved():
    for raw in [b'(@): absent.yml', b'(@): elements/test.bst']:
        result = git.reconcile([row()], config({'elements/test.bst': raw}), [])[0]
        assert result['status'] == 'unresolved'


def test_go_and_cargo_pins():
    assert git.source_pin({'kind': 'go_module', 'url': 'test:r', 'ref': {'git-ref': PIN}}) == ('test:r', PIN)
    assert git.source_pin({'kind': 'git', 'repo': 'test:r', 'commit': PIN}) == ('test:r', PIN)
    with pytest.raises(ValueError):
        git.expand_url('unconfigured:r', {})


def test_invalid_pin_is_unresolved():
    result = git.reconcile([row(commit='main')], config(), [])[0]
    assert result['status'] == 'unresolved'


def test_snapshot_requires_url_and_revision():
    snapshots = [{'git_url': 'https://example.org/repo', 'revision': PIN},
                 {'git_url': 'https://other.org/repo', 'revision': PIN}]
    result = git.reconcile([row()], config(), snapshots)[0]
    assert result['matching_project_snapshots'] == snapshots[:1]


def test_archive_hash_and_member_traversal(tmp_path):
    path = tmp_path / 'project.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        member = tarfile.TarInfo('project/../escaped')
        member.size = 1
        archive.addfile(member, io.BytesIO(b'x'))
    record = {'filename': path.name, 'archive_root': 'project',
              'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    with pytest.raises(ValueError, match='Unsafe'):
        git.read_archive(tmp_path, record)
    record['sha256'] = '0'*64
    with pytest.raises(ValueError, match='checksum'):
        git.read_archive(tmp_path, record)


def test_checked_in_inventory_covers_every_git_row():
    inventory = json.loads((ROOT / 'packaging/runtime-source-archives.json').read_text())
    report = json.loads((ROOT / 'packaging/runtime-git-sources.json').read_text())
    expected = [row for row in inventory['other_sources'] if row['source']['type'] == 'git']
    assert len(report['sources']) == len(expected) == 348
    assert [(r['source'], r['owners']) for r in report['sources']] == [(r['source'], r['owners']) for r in expected]
    assert all(git.immutable_commit(r['source']['commit']) == r['commit'] for r in report['sources'])
    assert all(r['status'] == 'configuration-pin-matched' for r in report['sources'])
    assert not report['complete_corresponding_source']
    assert all(not r['git_objects_verified'] for r in report['sources'])


def test_junction_patch_changes_are_applied_and_recorded():
    before = f'ref: {PIN}\n'.encode()
    after = f'ref: {"b"*40}\n'.encode()
    patch = b'--- a/element.bst\n+++ b/element.bst\n@@ -1 +1 @@\n-' + before + b'+' + after
    projects = {git.GNOME: {'patches/sdk/update.patch': patch}, git.FDSDK: {'element.bst': before}}
    records = git.apply_junction_patches(projects, {'sources': [{'kind': 'patch_queue', 'path': 'patches/sdk'}]})
    assert projects[git.FDSDK]['element.bst'] == after
    assert records[0]['files'][0]['source_pin_text_changed']
    assert records[0]['files'][0]['after_sha256'] == hashlib.sha256(after).hexdigest()


def test_junction_patch_traversal_is_rejected():
    patch = b'--- a/../../outside\n+++ b/../../outside\n@@ -1 +1 @@\n-old\n+new\n'
    projects = {git.GNOME: {'patches/sdk/update.patch': patch}, git.FDSDK: {}}
    with pytest.raises(ValueError, match='Unsafe'):
        git.apply_junction_patches(projects, {'sources': [{'kind': 'patch_queue', 'path': 'patches/sdk'}]})


@pytest.mark.parametrize('raw', [b'sources: &a [*a]', b'sources: [&a {kind: git_repo}, *a, *a]'])
def test_yaml_aliases_fail_closed(raw):
    result = git.reconcile([row()], config({'elements/test.bst': raw}), [])[0]
    assert result['status'] == 'unresolved'
    assert 'aliases' in result['configuration_evidence'][0]['error']


def test_yaml_node_and_depth_budgets(monkeypatch):
    monkeypatch.setattr(git, 'MAX_RECIPE_NODES', 10)
    with pytest.raises(ValueError, match='nodes'):
        git.yaml.load('values: [' + ','.join('x' for _ in range(20)) + ']', Loader=git.RecipeLoader)
    monkeypatch.setattr(git, 'MAX_RECIPE_NODES', 1000)
    monkeypatch.setattr(git, 'MAX_RECIPE_DEPTH', 10)
    with pytest.raises(ValueError, match='nesting'):
        git.yaml.load('['*20 + 'x' + ']'*20, Loader=git.RecipeLoader)


def test_repeated_include_visits_are_bounded(monkeypatch):
    monkeypatch.setattr(git, 'MAX_OWNER_INCLUDES', 3)
    raw = b'(@): [elements/source.yml, elements/source.yml, elements/source.yml]'
    result = git.reconcile([row()], config({'elements/test.bst': raw}), [])[0]
    assert result['status'] == 'unresolved'
    assert 'include bound' in result['configuration_evidence'][0]['error']


def test_include_node_traversal_budget_is_shared(monkeypatch):
    configuration = config({'elements/test.bst': b'(@): [elements/source.yml, elements/source.yml]'})
    # Load each valid document before constraining aggregate owner traversal.
    configuration.load(git.FDSDK, 'elements/test.bst')
    configuration.load(git.FDSDK, 'elements/source.yml')
    monkeypatch.setattr(git, 'MAX_RECIPE_NODES', 12)
    result = git.reconcile([row()], configuration, [])[0]
    assert result['status'] == 'unresolved'
    assert 'traversal bound' in result['configuration_evidence'][0]['error']
