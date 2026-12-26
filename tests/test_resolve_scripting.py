"""Simulated Studio only. No test loads a vendor library or contacts an installed application."""
from concurrent.futures import CancelledError
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from timelapse_maker import cli, resolve_scripting as studio


@pytest.fixture
def local_studio(tmp_path, monkeypatch):
    api = Mock()
    contact = Mock(return_value=api)
    monkeypatch.setattr(studio, '_connect', contact)
    installation = tmp_path / 'mock-installation'
    monkeypatch.setattr(studio, '_INSTALLATION', installation)
    monkeypatch.setattr(studio, '_FLATPAK', tmp_path / '.flatpak-info')
    monkeypatch.delenv('FLATPAK_ID', raising=False)
    for name in ('Developer/Scripting/README.txt', 'Developer/Scripting/Modules/DaVinciResolveScript.py',
                 'libs/Fusion/fusionscript.so'):
        path = installation / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('stand-in')
        path.chmod(0o644)
        for parent in path.parents:
            if parent == tmp_path:
                break
            parent.chmod(0o755)
    api.GetProductName.return_value = 'DaVinci Resolve Studio'
    api.GetVersionString.return_value = '21.1'
    project = api.GetProjectManager.return_value.GetCurrentProject.return_value
    project.GetUniqueId.return_value = 'project-1'
    project.GetName.return_value = 'Test project'
    pool = project.GetMediaPool.return_value
    current = pool.GetCurrentFolder.return_value
    current.GetUniqueId.return_value = 'bin-1'
    current.GetName.return_value = 'Empty bin'
    current.GetClipList.return_value = []
    def imported(paths):
        items = [Mock(GetName=Mock(return_value=Path(item).name), GetClipProperty=Mock(return_value=item))
                 for item in paths]
        current.GetClipList.return_value = items
        return items
    pool.ImportMedia.side_effect = imported
    folder = tmp_path / 'folder'
    (folder / 'Masters').mkdir(parents=True)
    name = 'Masters/0001-aabbccdd.mov'
    movie = b'stand-in'
    (folder / name).write_bytes(movie)
    rows = [dict(master=name, master_bytes=len(movie), master_sha256=hashlib.sha256(movie).hexdigest())]
    (folder / 'manifest.json').write_text(json.dumps(dict(version=1, master_codec='prores_mov', assets=rows)))
    return folder, contact, api, project, pool, current


def review(folder):
    return studio.review_import(folder, edition='studio', local_permission=True)


def test_no_contact_until_edition_permission_and_platform_checks_pass(local_studio, monkeypatch):
    folder, contact, *_ = local_studio
    assert not studio.capability()['available']
    with pytest.raises(ValueError, match='Studio'):
        studio.review_import(folder, local_permission=True)
    with pytest.raises(ValueError, match='permission'):
        studio.review_import(folder, edition='studio')
    with pytest.raises(CancelledError):
        studio.review_import(folder, edition='studio', local_permission=True, cancelled=lambda: True)
    monkeypatch.setenv('FLATPAK_ID', 'test')
    with pytest.raises(ValueError, match='Flatpak'):
        review(folder)
    monkeypatch.delenv('FLATPAK_ID')
    (studio._INSTALLATION / 'libs/Fusion/fusionscript.so').chmod(0o666)
    with pytest.raises(ValueError, match='installation'):
        review(folder)
    contact.assert_not_called()


@pytest.mark.parametrize('bad', ['symlink', 'master', 'escape', 'duplicate', 'missing', 'changed', 'version'])
def test_untrusted_or_changed_media_stops_before_querying_studio(local_studio, bad):
    folder, contact, *_ = local_studio
    manifest = folder / 'manifest.json'
    data = json.loads(manifest.read_text())
    movie = folder / data['assets'][0]['master']
    if bad == 'symlink':
        original = folder.rename(folder.with_name('real'))
        folder.symlink_to(original, target_is_directory=True)
    elif bad == 'master':
        actual = movie.rename(folder.parent / 'other.mov')
        movie.symlink_to(actual)
    elif bad == 'escape':
        data['assets'][0]['master'] = 'Masters/../../video.mov'
    elif bad == 'duplicate':
        data['assets'] *= 2
    elif bad == 'changed':
        movie.write_bytes(b'changed!')
    elif bad == 'missing':
        movie.unlink()
    elif bad == 'version':
        data['version'] = 2
    manifest.write_text(json.dumps(data))
    with pytest.raises((ValueError, OSError)):
        review(folder)
    contact.assert_not_called()


@pytest.mark.parametrize('change', ['permission', 'token', 'project', 'bin', 'late-bin', 'content', 'edition',
                                     'movie', 'late-movie', 'late-manifest', 'cancel'])
def test_confirmation_rechecks_target_checksum_and_empty_bin(local_studio, change):
    folder, contact, api, project, pool, current = local_studio
    plan = review(folder)
    assert plan.summary()['project'] == 'Test project' and plan.summary()['bin'] == 'Empty bin'
    pool.ImportMedia.assert_not_called()
    if change == 'project':
        project.GetUniqueId.return_value = 'other'
    elif change == 'bin':
        current.GetUniqueId.return_value = 'other'
    elif change == 'late-bin':
        current.GetUniqueId.side_effect = ['bin-1', 'other']
    elif change in ('late-movie', 'late-manifest'):
        def identity():
            if current.GetUniqueId.call_count == 2:
                path = plan.masters[0] if change == 'late-movie' else 'manifest.json'
                (folder / path).write_bytes(b'changed during final Studio query')
            return 'bin-1'
        current.GetUniqueId.reset_mock()
        current.GetUniqueId.side_effect = identity
    elif change == 'content':
        current.GetClipList.return_value = [Mock()]
    elif change == 'edition':
        api.GetProductName.return_value = 'DaVinci Resolve'
    elif change == 'movie':
        (folder / plan.masters[0]).write_bytes(b'different')
    with pytest.raises((ValueError, CancelledError)):
        studio.import_masters(plan, token='b' * 64 if change == 'token' else plan.token, confirmed=True,
                              local_permission=change != 'permission', cancelled=lambda: change == 'cancel')
    pool.ImportMedia.assert_not_called()


def test_single_import_only_after_preview_and_confirmation(local_studio):
    folder, contact, api, project, pool, _ = local_studio
    plan = review(folder)
    with pytest.raises(ValueError, match='Confirm'):
        studio.import_masters(plan, token=plan.token, local_permission=True)
    pool.ImportMedia.assert_not_called()
    result = studio.import_masters(plan, token=plan.token, local_permission=True, confirmed=True)
    assert result['success'] and result['count'] == 1
    pool.ImportMedia.assert_called_once_with([str(folder / plan.masters[0])])
    api.GetProjectManager.return_value.SaveProject.assert_not_called()
    project.SetCurrentTimeline.assert_not_called()


def test_relocated_import_requires_review_at_the_new_folder(local_studio):
    folder, _, _, _, pool, _ = local_studio
    previous = review(folder)
    moved = folder.rename(folder.with_name('Moved take #1'))
    with pytest.raises(ValueError, match='changed'):
        studio.import_masters(moved, token=previous.token, local_permission=True, confirmed=True)
    pool.ImportMedia.assert_not_called()
    current = review(moved)
    result = studio.import_masters(current, token=current.token, local_permission=True, confirmed=True)
    assert result['success']
    pool.ImportMedia.assert_called_once_with([str(moved / previous.masters[0])])


def test_replacing_manifest_with_identical_bytes_invalidates_confirmation(local_studio):
    folder, _, _, _, pool, _ = local_studio
    plan = review(folder)
    manifest = folder / 'manifest.json'
    replacement = folder / 'replacement.json'
    replacement.write_bytes(manifest.read_bytes())
    replacement.replace(manifest)
    with pytest.raises(ValueError, match='changed'):
        studio.import_masters(plan, token=plan.token, local_permission=True, confirmed=True)
    pool.ImportMedia.assert_not_called()


@pytest.mark.parametrize('change', ['old-copy', 'unavailable-path', 'other-bin', 'missing-in-bin', 'moved-during-call'])
def test_same_basename_is_not_proof_of_a_successful_studio_import(local_studio, change):
    folder, _, _, _, pool, current = local_studio
    plan = review(folder)
    imported = pool.ImportMedia.side_effect
    def partial(paths):
        items = imported(paths)
        if change == 'old-copy':
            items[0].GetClipProperty.return_value = str(folder.parent / 'old' / plan.masters[0])
        elif change == 'unavailable-path':
            items[0].GetClipProperty.return_value = ''
        elif change == 'other-bin':
            current.GetUniqueId.return_value = 'other-bin'
        elif change == 'missing-in-bin':
            current.GetClipList.return_value = []
        else:
            folder.rename(folder.with_name('moved'))
        return items
    pool.ImportMedia.side_effect = partial
    with pytest.raises(RuntimeError, match='Inspect the bin'):
        studio.import_masters(plan, token=plan.token, local_permission=True, confirmed=True)
    pool.ImportMedia.assert_called_once_with([str(folder / plan.masters[0])])
    pool.DeleteClips.assert_not_called()


def test_cancellation_after_import_does_not_discard_a_complete_receipt(local_studio):
    folder, _, _, _, pool, current = local_studio
    plan = review(folder)
    result = studio.import_masters(plan, token=plan.token, local_permission=True, confirmed=True,
                                   cancelled=lambda: pool.ImportMedia.called)
    assert result['success'] and result['count'] == 1
    current.GetClipList.return_value[0].GetClipProperty.assert_called_with('File Path')
    assert pool.ImportMedia.call_count == 1


def test_partial_results_never_trigger_retry_or_rollback(local_studio):
    folder, _, _, _, pool, _ = local_studio
    plan = review(folder)
    pool.ImportMedia.side_effect = None
    pool.ImportMedia.return_value = []
    with pytest.raises(RuntimeError, match='Inspect the bin'):
        studio.import_masters(plan, token=plan.token, local_permission=True, confirmed=True)
    assert pool.ImportMedia.call_count == 1
    pool.DeleteClips.assert_not_called()


def test_cli_requires_explicit_platform_and_fresh_token(local_studio, capsys):
    folder, contact, _, _, pool, _ = local_studio
    args = ['resolve-import', str(folder), '--json']
    assert cli.main(args) == 1
    contact.assert_not_called()
    capsys.readouterr()
    args.extend(['--edition', 'studio', '--local-permission'])
    assert cli.main(args) == 0
    data = json.loads(capsys.readouterr().out)
    args.extend(['--token', data['token']])
    assert cli.main(args) == 1
    pool.ImportMedia.assert_not_called()
    capsys.readouterr()
    assert cli.main([*args, '--confirm']) == 0
    assert json.loads(capsys.readouterr().out)['success']
    assert pool.ImportMedia.call_count == 1
