import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile

import pytest

spec = importlib.util.spec_from_file_location('prep', Path(__file__).resolve().parents[1]/'packaging/prepare-runtime-rebuild.py')
prep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prep)


def archive(tmp_path, *, symlink=False, duplicate=False):
    (tmp_path/'materials').mkdir()
    path = tmp_path/'materials/project.tar.gz'
    with tarfile.open(path, 'w:gz') as tar:
        member = tarfile.TarInfo('project/project.conf')
        data = b'min-version: 2.6\n'
        if symlink:
            member.type = tarfile.SYMTYPE; member.linkname = '/etc/passwd'
        else:
            member.size = len(data)
        tar.addfile(member, None if symlink else io.BytesIO(data))
        if duplicate:
            tar.addfile(member, io.BytesIO(data))
    return {'local_directory': 'materials', 'archives': [{'name': 'fixture', 'filename': path.name,
        'archive_root': 'project', 'size': path.stat().st_size, 'sha256': prep.digest(path.read_bytes())}]}


def receipts(status='verified'):
    inv = json.dumps({'sources': [{'source': {'url': 'https://example.test/repo'}, 'commit': 'a'*40},
                                  {'source': {'url': 'https://example.test/repo'}, 'commit': 'a'*40}]}).encode()
    cap = json.dumps({'inventory_sha256': prep.digest(inv), 'sources': [
        {'url': 'https://example.test/repo', 'commit': 'a'*40, 'status': status,
         'git_objects_verified': status == 'verified'}]}).encode()
    mods = {'inputs': {'inventory_sha256': prep.digest(inv), 'capture_sha256': prep.digest(cap)}, 'summary': {}}
    return inv, cap, mods


def test_rehashes_archive_and_reads_only_selected_regular_member(tmp_path, monkeypatch):
    pins = archive(tmp_path); monkeypatch.setitem(prep.SELECTED, 'fixture', ['project.conf'])
    evidence, texts = prep.archive_evidence(tmp_path, pins)
    assert texts['fixture', 'project.conf'] == 'min-version: 2.6\n'
    assert evidence[0]['sha256'] == pins['archives'][0]['sha256']


@pytest.mark.parametrize('kind', ['checksum', 'symlink', 'duplicate', 'oversized'])
def test_rejects_untrusted_archive_material(tmp_path, monkeypatch, kind):
    pins = archive(tmp_path, symlink=kind=='symlink', duplicate=kind=='duplicate')
    monkeypatch.setitem(prep.SELECTED, 'fixture', ['project.conf'])
    if kind == 'checksum': pins['archives'][0]['sha256'] = '0'*64
    if kind == 'oversized': monkeypatch.setattr(prep, 'MAX_MEMBER', 1)
    with pytest.raises(ValueError):prep.archive_evidence(tmp_path, pins)


@pytest.mark.parametrize('path', ['../outside', '/etc/passwd'])
def test_rejects_material_escape(tmp_path, path):
    with pytest.raises(ValueError):prep.contained(tmp_path, path)


def test_rejects_symlink_escape(tmp_path):
    (tmp_path/'link').symlink_to('/etc')
    with pytest.raises(ValueError):prep.contained(tmp_path, 'link/passwd')


def test_alias_records_count_separately_from_git_identity():
    result = prep.check_receipts(*receipts())
    assert result['inventory_records'] == result['covered_records'] == 2
    assert result['verified_identities'] == 1


def test_failed_capture_never_becomes_verified():
    result = prep.check_receipts(*receipts('failed'))
    assert result['covered_records'] == 0 and result['unverified_identities'] == 1


@pytest.mark.parametrize('field', ['capture_sha256', 'inventory_sha256'])
def test_rejects_stale_module_relationships(field):
    inv, cap, mods = receipts(); mods['inputs'][field] = '0'*64
    with pytest.raises(ValueError):prep.check_receipts(inv, cap, mods)


def test_rejects_duplicate_capture_identity():
    inv, cap, mods = receipts(); data = json.loads(cap); data['sources'] *= 2
    cap = json.dumps(data).encode(); mods['inputs']['capture_sha256'] = prep.digest(cap)
    with pytest.raises(ValueError):prep.check_receipts(inv, cap, mods)


def test_scalar_does_not_accept_ambiguous_versions():
    with pytest.raises(ValueError):prep.scalar('ref: one\nref: two\n', 'ref')


def test_preparation_refuses_existing_workspace(tmp_path):
    with pytest.raises(ValueError, match='new workspace child'):
        prep.prepare(tmp_path, tmp_path/'capture', tmp_path/'modules', tmp_path)


def test_segmented_receipt_is_hash_bound_without_reading_objects(tmp_path):
    p = tmp_path/'segments.json'; p.write_text(json.dumps({'identity': {'url': 'https://example.test/repo', 'commit': 'a'*40}, 'git_objects_verified': True}))
    capture = {'sources': [{'representation': 'segmented-git', 'status': 'verified', 'url': 'https://example.test/repo', 'commit': 'a'*40,
        'segmented_evidence': {'path': p.name, 'sha256': prep.digest(p.read_bytes())}}]}
    assert prep.segmented_evidence(tmp_path, capture)[0]['sha256'] == prep.digest(p.read_bytes())
    p.write_bytes(b'changed')
    with pytest.raises(ValueError, match='checksum'):
        prep.segmented_evidence(tmp_path, capture)


def test_unselected_archive_member_expansion_is_bounded(tmp_path, monkeypatch):
    pins = archive(tmp_path); monkeypatch.setitem(prep.SELECTED, 'fixture', ['project.conf'])
    original = tarfile.TarFile.__iter__
    def huge_members(self):
        for m in original(self):
            m.size = 33 * 1024**2
            yield m
    monkeypatch.setattr(tarfile.TarFile, '__iter__', huge_members)
    with pytest.raises(ValueError, match='expanded-size'):
        prep.archive_evidence(tmp_path, pins)


@pytest.mark.parametrize('field,value', [('url','https://wrong.test/repo'),('commit','b'*40),('git_objects_verified',False)])
def test_segmented_evidence_rejects_wrong_identity_or_unverified(tmp_path, field, value):
    receipt = {'identity': {'url': 'https://example.test/repo', 'commit': 'a'*40}, 'git_objects_verified': True}
    if field == 'git_objects_verified': receipt[field] = value
    else: receipt['identity'][field] = value
    p = tmp_path/'segments.json'; p.write_text(json.dumps(receipt))
    capture = {'sources': [{'representation': 'segmented-git', 'status': 'verified',
        'url': 'https://example.test/repo', 'commit': 'a'*40,
        'segmented_evidence': {'path': p.name, 'sha256': prep.digest(p.read_bytes())}}]}
    with pytest.raises(ValueError): prep.segmented_evidence(tmp_path, capture)


def test_full_preparation_reports_blockers_without_creating_workspace(tmp_path, monkeypatch):
    packaging = tmp_path/'packaging'; packaging.mkdir()
    oci_dir = tmp_path/'build-native-m7-sources/runtime-oci'; oci_dir.mkdir(parents=True)
    config = b'{}'; config_hash = prep.digest(config)
    config_descriptor = {'digest': 'sha256:'+config_hash, 'size': len(config)}
    layer = b'x'; layer_hash = prep.digest(layer); layer_descriptor = {'digest': 'sha256:'+layer_hash, 'size': 1}
    manifest = json.dumps({'config': config_descriptor, 'layers': [layer_descriptor]}).encode()
    manifest_hash = prep.digest(manifest)
    (oci_dir/(config_hash+'.json')).write_bytes(config)
    (oci_dir/(manifest_hash+'.json')).write_bytes(manifest)
    layer_path = oci_dir/(layer_hash+'.blob'); layer_path.write_bytes(layer)
    inv, capture, modules = receipts()
    inputs = {
        'runtime-source-materials.json': {'archives': [], 'bootstrap_x86_64': {'oci_ref_sha256': manifest_hash}},
        'runtime-source-archives.json': {'collection': {'verified_url_hash_records': 1}},
        'runtime-local-sources.json': {'summary': {'statuses': {'multiple-contexts-retained': 3}}},
        'runtime-oci-materials.json': {'images': [{'name': 'bootstrap', 'resolved_manifest': 'sha256:'+manifest_hash,
            'config': config_descriptor, 'layers': [layer_descriptor], 'layer_bytes': 1,
            'layer_material': str(layer_path.relative_to(tmp_path)), 'layer_hashes_verified': True}]},
        'runtime-git-sources.json': json.loads(inv), 'runtime-git-captures.json': json.loads(capture),
        'runtime-git-modules.json': modules,
    }
    # Preserve exact receipt bytes so the intended digest-binding checks also run.
    for name, data in inputs.items(): (packaging/name).write_text(json.dumps(data))
    texts = {
        ('gnome-build-meta','project.conf'): 'min-version: 2.6',
        ('freedesktop-sdk','project.conf'): 'min-version: 2.5',
        ('freedesktop-sdk','elements/components/buildstream2.bst'): 'ref: buildstream-pin',
        ('freedesktop-sdk','elements/components/buildbox.bst'): 'ref: buildbox-pin',
        ('freedesktop-sdk','elements/bootstrap/base-sdk/binary-seed-x86_64.bst'): 'ref: '+manifest_hash,
        ('buildstream','pyproject.toml'): '[project]\nrequires-python=">=3.10"\n[build-system]\nrequires=["setuptools>=77"]',
        ('buildstream','requirements/requirements.txt'): 'click==8.3.3',
    }
    monkeypatch.setattr(prep, 'archive_evidence', lambda *args: ([],texts))
    monkeypatch.setattr(prep.shutil, 'which', lambda name: None)
    target = tmp_path/'rebuild'
    result = prep.prepare(tmp_path, packaging/'runtime-git-captures.json', packaging/'runtime-git-modules.json', target)
    assert result['tool_recipe']['buildbox_ref'] == 'buildbox-pin'
    assert result['ready_for_runtime_build'] is False and result['blockers']
    assert result['source_coverage']['covered_records'] == 2
    assert result['bootstrap']['layer_hash_rechecked'] is False
    assert not target.exists() and layer_path.read_bytes() == layer
