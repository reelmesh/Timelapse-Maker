"""Small inert-archive checks; no network, BuildStream, native build or media."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'packaging/reconcile-runtime-local.py'
spec = importlib.util.spec_from_file_location('runtime_local', SCRIPT)
local = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local)


def project(tmp_path, files, name='project', extra=()):
    path = tmp_path / (name + '.tar.gz')
    with tarfile.open(path, 'w:gz') as tar:
        for key, value in files.items():
            info = tarfile.TarInfo('root/' + key)
            data = value.encode()
            info.size = len(data)
            info.mode = 0o755 if key.endswith('.sh') else 0o644
            tar.addfile(info, io.BytesIO(data))
        for info in extra:
            tar.addfile(info)
    pin = {'name': name, 'revision': name, 'filename': path.name, 'archive_root': 'root',
           'size': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    return local.Project(pin, tmp_path)


def inventory(path='patches/a.patch', kind='patch'):
    return {'other_sources': [{'source': {'type': kind, 'path': path},
                              'owners': ['manifest.json:components/a.bst']}]}


def test_included_patch_queue_material_and_integrity(tmp_path):
    p = project(tmp_path, {'elements/components/a.bst': '(@): [include/a.yml]\n',
                          'include/a.yml': 'sources:\n- kind: patch_queue\n  path: patches\n',
                          'patches/a.patch': 'actual patch bytes'})
    result = local.reconcile(inventory(), [p], tmp_path / 'output')
    row = result['sources'][0]
    assert row['status'] == 'verified'
    context = row['contexts'][0]
    assert len(context['recipe_evidence']) == 2
    member = context['members'][0]
    blob = tmp_path / 'output/blobs' / member['sha256']
    assert blob.read_text() == 'actual patch bytes'
    assert local.reconcile(inventory(), [p], tmp_path / 'output') == result
    blob.write_text('corrupt')
    with pytest.raises(ValueError, match='differs'):
        local.reconcile(inventory(), [p], tmp_path / 'output')


def test_ambiguous_projects_remain_separate(tmp_path):
    files = {'elements/components/a.bst': 'sources:\n- kind: patch\n  path: patches/a.patch\n',
             'patches/a.patch': 'a'}
    a = project(tmp_path, files, 'a')
    b = project(tmp_path, {**files, 'patches/a.patch': 'b'}, 'b')
    row = local.reconcile(inventory(), [a, b], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'multiple-contexts-retained'
    assert len(row['contexts']) == 2
    assert row['contexts'][0]['tree_sha256'] != row['contexts'][1]['tree_sha256']


def test_owner_git_pin_rejects_stale_context(tmp_path):
    files = {'elements/components/a.bst': 'sources:\n- kind: git_repo\n  url: https://example.org/repo.git\n  ref: old\n- kind: patch\n  path: patches/a.patch\n',
             'patches/a.patch': 'a'}
    p = project(tmp_path, files)
    inv = inventory()
    inv['other_sources'].append({'source': {'type': 'git', 'url': 'https://example.org/repo.git', 'commit': 'new'},
                                 'owners': ['manifest.json:components/a.bst']})
    row = local.reconcile(inv, [p], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'unresolved'
    assert row['rejected_contexts'][0]['recipe_git_identities'] == [('https://example.org/repo.git', 'old')]
    assert not (tmp_path / 'output').exists()


def test_inert_symlinks_preserve_targets_and_modes(tmp_path):
    links = []
    for name, target in [('absolute', '/etc/passwd'), ('relative', '../outside')]:
        entry = tarfile.TarInfo('root/files/' + name)
        entry.type = tarfile.SYMTYPE
        entry.linkname = target
        entry.mode = 0o777
        links.append(entry)
    directory = tarfile.TarInfo('root/files')
    directory.type = tarfile.DIRTYPE
    p = project(tmp_path, {'elements/components/a.bst': 'sources:\n- kind: local\n  path: files\n',
                          'files/run.sh': 'do not execute'}, extra=[directory, *links])
    context = local.reconcile(inventory('files', 'dir'), [p], tmp_path / 'output')['sources'][0]['contexts'][0]
    assert {m['target'] for m in context['members'] if m['type'] == 'symlink'} == {'/etc/passwd', '../outside'}
    assert next(m for m in context['members'] if m['path'] == 'files/run.sh')['mode'] == 0o755
    assert all(not path.is_symlink() for path in (tmp_path / 'output').rglob('*'))


@pytest.mark.parametrize('name', ['../escape', '/absolute', 'root/../escape'])
def test_unsafe_archive_paths_rejected(tmp_path, name):
    entry = tarfile.TarInfo(name)
    with pytest.raises(ValueError):
        project(tmp_path, {}, extra=[entry])


def test_duplicate_and_symlink_parent_rejected(tmp_path):
    with pytest.raises(ValueError, match='Duplicate'):
        project(tmp_path, {'file': 'one'}, extra=[tarfile.TarInfo('root/file')])
    link = tarfile.TarInfo('root/files')
    link.type = tarfile.SYMTYPE
    link.linkname = '/tmp'
    with pytest.raises(ValueError, match='non-directory'):
        project(tmp_path, {'files/child': 'no'}, extra=[link])


def test_recipe_path_alone_does_not_prove_owner(tmp_path):
    p = project(tmp_path, {'elements/components/a.bst': 'kind: import', 'patches/a.patch': 'a'})
    row = local.reconcile(inventory(), [p], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'unresolved'
    assert row['contexts'] == []


def test_aliases_and_unsafe_yaml_tags_rejected(tmp_path):
    for index, text in enumerate(['sources: &a [*a]', 'sources: !!python/object/apply:os.system [false]']):
        p = project(tmp_path, {'elements/components/a.bst': text}, str(index))
        with pytest.raises((ValueError, local.yaml.YAMLError)):
            p.definitions('elements/components/a.bst')


def test_existing_symlink_blob_cannot_be_followed(tmp_path):
    output = tmp_path / 'blobs'
    output.mkdir()
    data = b'data'
    (output / local.digest(data)).symlink_to(tmp_path / 'outside')
    with pytest.raises(OSError):
        local.retain_blob(data, output)
    assert not (tmp_path / 'outside').exists()


def test_project_checksum_and_bound_rejected(tmp_path, monkeypatch):
    p = project(tmp_path, {'file': 'one'})
    pin = {**p.pin, 'sha256': '0' * 64}
    with pytest.raises(ValueError, match='integrity'):
        local.Project(pin, tmp_path)
    monkeypatch.setattr(local, 'MAX_MEMBER', 2)
    with pytest.raises(ValueError, match='bounds'):
        local.Project(p.pin, tmp_path)


@pytest.mark.parametrize('git_source', [
    '',
    '- kind: git_repo\n  url: https://wrong.example/repo.git\n  ref: exact\n',
    '- kind: git_repo\n  url: unknown:repo.git\n  ref: exact\n',
    '- kind: git_repo\n  url: https://example.org/repo.git\n',
])
def test_git_identity_requires_url_and_ref(tmp_path, git_source):
    p = project(tmp_path, {'elements/components/a.bst': 'sources:\n' + git_source +
                          '- kind: patch\n  path: patches/a.patch\n', 'patches/a.patch': 'a'})
    inv = inventory()
    inv['other_sources'].append({'source': {'type': 'git', 'url': 'https://example.org/repo.git',
                                           'commit': 'exact'}, 'owners': ['manifest.json:components/a.bst']})
    row = local.reconcile(inv, [p], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'unresolved'
    assert row['contexts'] == []


def test_exact_git_identity_from_included_project_alias(tmp_path):
    p = project(tmp_path, {'elements/components/a.bst':
        'sources:\n- kind: git_repo\n  url: source:repo.git\n  ref: exact\n'
        '- kind: patch\n  path: patches/a.patch\n', 'patches/a.patch': 'a',
        'project.conf': '(@): [aliases.yml]',
        'aliases.yml': 'aliases:\n  (@): urls.yml', 'urls.yml': 'source: https://example.org/'})
    inv = inventory()
    inv['other_sources'].append({'source': {'type': 'git', 'url': 'https://example.org/repo.git',
                                           'commit': 'exact'}, 'owners': ['manifest.json:components/a.bst']})
    row = local.reconcile(inv, [p], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'verified'
    assert {entry['path'] for entry in row['contexts'][0]['recipe_evidence']} == {
        'elements/components/a.bst', 'project.conf', 'aliases.yml', 'urls.yml'}



def test_cargo_git_identity_is_preserved(tmp_path):
    p = project(tmp_path, {'elements/components/a.bst':
        'sources:\n- kind: cargo2\n  ref:\n  - kind: git\n    repo: https://example.org/repo.git\n'
        '    commit: exact\n- kind: patch\n  path: patches/a.patch\n', 'patches/a.patch': 'a'})
    inv = inventory()
    inv['other_sources'].append({'source': {'type': 'git', 'url': 'https://example.org/repo.git',
                                           'commit': 'exact'}, 'owners': ['manifest.json:components/a.bst']})
    assert local.reconcile(inv, [p], tmp_path / 'output')['sources'][0]['status'] == 'verified'



def test_manifest_only_git_identities_are_explicit_not_claimed(tmp_path):
    p = project(tmp_path, {'elements/components/a.bst':
        'sources:\n- kind: git_repo\n  url: https://example.org/repo.git\n  ref: exact\n'
        '- kind: patch\n  path: patches/a.patch\n', 'patches/a.patch': 'a'})
    inv = inventory()
    for url, commit in [('https://example.org/repo.git', 'exact'), ('https://example.org/sub.git', 'other')]:
        inv['other_sources'].append({'source': {'type': 'git', 'url': url, 'commit': commit},
                                     'owners': ['manifest.json:components/a.bst']})
    row = local.reconcile(inv, [p], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'verified'
    proof = row['contexts'][0]['git_identity_evidence'][0]
    assert proof['matched_recipe_identities'] == [('https://example.org/repo.git', 'exact')]
    assert proof['manifest_only_identities_not_validated_here'] == [('https://example.org/sub.git', 'other')]



def test_good_primary_does_not_hide_unresolved_declared_git(tmp_path):
    p = project(tmp_path, {'elements/components/a.bst':
        'sources:\n- kind: git_repo\n  url: https://example.org/repo.git\n  ref: exact\n'
        '- kind: git_repo\n  url: unknown:repo.git\n  ref: other\n'
        '- kind: patch\n  path: patches/a.patch\n', 'patches/a.patch': 'a'})
    inv = inventory()
    inv['other_sources'].append({'source': {'type': 'git', 'url': 'https://example.org/repo.git',
                                           'commit': 'exact'}, 'owners': ['manifest.json:components/a.bst']})
    row = local.reconcile(inv, [p], tmp_path / 'output')['sources'][0]
    assert row['status'] == 'unresolved'
    assert row['rejected_contexts'][0]['unsupported_git_definitions']
