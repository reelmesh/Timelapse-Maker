"""Portable proxy files, with synthetic photos and bounded raw proxy windows."""
from concurrent.futures import CancelledError
from dataclasses import replace
import hashlib
import shutil

import pytest

from timelapse_maker import proxy_bundle, scrub_cache as cache
from timelapse_maker.engine import Sequence
from timelapse_maker.project import Project
from timelapse_maker.relink import capture_sources
from test_scrub_cache import _drain, _grey, _manager, _replace_same_date, _sequence


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    if cache.proxy_budget(tmp_path) < 1024**2:
        pytest.skip('Cache storage reserve leaves no space for the synthetic cache.')
    fake = _sequence(tmp_path, 'A', 25)
    photos = Sequence(fake.directory, fake.prefix, fake.suffix, 0, 4, fake.frames)
    source = capture_sources(Project(), [photos]).clips[0].source
    manager, _ = _manager(tmp_path, monkeypatch)
    try:
        manager.set_clips([('a', photos)], 'a')
        _drain(manager)
    finally:
        manager.close()
    path = tmp_path / 'take.ptmproxies'
    assert proxy_bundle.export_proxy_bundle(manager.root, photos, 'medium', path, source=source) == path.stat().st_size
    return photos, source, path


def test_portable_proxy_rebinds_only_to_the_same_originals_and_does_not_change_photos(bundle, tmp_path, monkeypatch):
    photos, source, path = bundle
    moved = tmp_path / 'new-disk'
    shutil.copytree(photos.directory, moved)
    replacement = replace(photos, directory=moved, frames=tuple(moved / frame.name for frame in photos.frames))
    cache_root = tmp_path / 'imported'
    amount = proxy_bundle.import_proxy_bundle(cache_root, replacement, 'medium', path, source=source, budget=10**8)
    assert amount == path.stat().st_size
    manager, built = _manager(tmp_path, monkeypatch, roots=cache_root)
    try:
        manager.set_clips([('a', replacement)], 'a')
        _drain(manager)
        assert not built and _grey(manager.frame('a', 24), 24) and _grey(manager.frame('a', 0), 0)
        assert all(frame.read_bytes() == b'x' for frame in replacement.frames)
        with pytest.raises(BlockingIOError):
            proxy_bundle.import_proxy_bundle(cache_root, replacement, 'medium', path, source=source, budget=10**8)
    finally:
        manager.close()


def test_proxy_bundle_rejects_unsampled_same_size_replacement_and_no_baseline(bundle, tmp_path):
    photos, source, path = bundle
    root = tmp_path / 'imported'
    with pytest.raises(ValueError, match='manifest'):
        proxy_bundle.import_proxy_bundle(root, photos, 'medium', path, source=None, budget=10**8)
    _replace_same_date(photos.frames[1])
    with pytest.raises(ValueError, match='different photos'):
        proxy_bundle.import_proxy_bundle(root, photos, 'medium', path, source=source, budget=10**8)
    assert not list(root.iterdir())


@pytest.mark.parametrize('fault', ['truncated', 'appended', 'body', 'index', 'oversized', 'pipeline', 'quality'])
def test_proxy_bundle_validates_all_bytes_before_publication(bundle, tmp_path, fault):
    photos, source, path = bundle
    raw = bytearray(path.read_bytes())
    if fault == 'truncated':
        del raw[-17:]
    elif fault == 'appended':
        raw += b'unknown'
    elif fault == 'body':
        raw[-40] ^= 1
    elif fault == 'index':
        raw[proxy_bundle._HEADER.size + proxy_bundle._LENGTH.size + cache.WINDOW.size] ^= 1
        raw[-32:] = hashlib.sha256(raw[:-32]).digest()
    elif fault == 'oversized':
        proxy_bundle._LENGTH.pack_into(raw, proxy_bundle._HEADER.size, 2**63)
    elif fault == 'pipeline':
        raw[12] ^= 1
    path.write_bytes(raw)
    root = tmp_path / 'imported'
    with pytest.raises(ValueError):
        proxy_bundle.import_proxy_bundle(root, photos, 'high' if fault == 'quality' else 'medium', path,
                                         source=source, budget=10**8)
    assert not list(root.iterdir())


def test_budget_cancellation_and_no_overwrite(bundle, tmp_path, monkeypatch):
    photos, source, path = bundle
    cache_root = tmp_path / 'imported'
    with pytest.raises(ValueError, match='budget'):
        proxy_bundle.import_proxy_bundle(cache_root, photos, 'medium', path, source=source, budget=0)
    with pytest.raises(CancelledError):
        proxy_bundle.import_proxy_bundle(cache_root, photos, 'medium', path, source=source, budget=10**8,
                                         cancelled=lambda: True)
    assert not cache_root.exists()
    existing = tmp_path / 'other.ptmproxies'
    existing.write_bytes(b'keep')
    with pytest.raises(ValueError):
        proxy_bundle.export_proxy_bundle(tmp_path / 'proxies', photos, 'medium', existing, source=source)
    assert existing.read_bytes() == b'keep'
    real_decode = cache._decode
    cancelled = []
    def cancel_after_first(*args):
        cancelled.append(True)
        return real_decode(*args)
    monkeypatch.setattr(cache, '_decode', cancel_after_first)
    with pytest.raises(CancelledError):
        proxy_bundle.import_proxy_bundle(cache_root, photos, 'medium', path, source=source, budget=10**8,
                                         cancelled=lambda: bool(cancelled))
    assert not list(cache_root.iterdir())


def test_proxy_package_verifies_one_bundle_per_source_and_reopens_after_relocation(bundle, tmp_path):
    from timelapse_maker.access import FileScope
    from timelapse_maker.operations import scan_project
    from timelapse_maker.package import publish_package, review_package
    from timelapse_maker.project import SequenceRef, load_project
    photos, _, _ = bundle
    ref = SequenceRef.of(photos)
    project = capture_sources(Project(selected_sequences=(ref,)), [photos]).duplicate_edit(ref)
    scope = FileScope([], [tmp_path])
    target = tmp_path / 'package'
    plan = review_package(project, project.ordered_sequences([photos]), target, proxy_roots=(tmp_path / 'proxies',),
                          check_read=scope.read, check_write=scope.write)
    assert len(plan.bundles) == 1
    reads = []
    def checked(path):
        reads.append(scope.read(path))
    document = publish_package(plan, check_read=checked, check_write=scope.write)
    assert any(item.suffix == '.ptmproxy' for item in reads)
    assert set(photos.frames) <= set(reads)
    relocated = target.rename(tmp_path / 'moved')
    photos.directory.rename(tmp_path / 'offline')
    reopened = load_project(relocated / document.name)
    sequence, duplicate = reopened.ordered_sequences(scan_project(reopened))
    assert sequence.frames == duplicate.frames
    proxy, = (relocated / 'Proxies').glob('*.ptmproxies')
    size = proxy_bundle.import_proxy_bundle(tmp_path / 'imported', sequence, 'medium', proxy,
                                            source=reopened.clips[0].source, budget=10**8)
    assert size == proxy.stat().st_size


def test_cli_and_scoped_package_search_separate_drives_and_reject_redirects(bundle, tmp_path, monkeypatch, capsys):
    import json
    from timelapse_maker.automation import AutomationService
    from timelapse_maker.cli import main
    from timelapse_maker.project import SequenceRef, save_project
    first, _, _ = bundle
    fake = _sequence(tmp_path, 'B', 25)
    second = Sequence(fake.directory, fake.prefix, fake.suffix, 0, 4, fake.frames)
    roots = [str(tmp_path / name) for name in ('proxies', 'other-drive')]
    manager, _ = _manager(tmp_path, monkeypatch, roots=tmp_path / 'other-drive')
    try:
        manager.set_clips([('b', second)], 'b')
        _drain(manager)
    finally:
        manager.close()
    project = Project(input_folder=str(first.directory), selected_sequences=tuple(map(SequenceRef.of, (first, second))))
    document = tmp_path / 'two.tlmaker'
    save_project(capture_sources(project, [first, second]), document)
    target = tmp_path / 'package'
    cmd = ['package', str(document), '--destination', str(target), '--json', '--proxy-root', roots[0]]
    assert main(cmd) == 1
    assert 'complete proxy' in json.loads(capsys.readouterr().out)['error']['message']
    cmd.extend(['--proxy-root', roots[1]])
    assert main(cmd) == 0
    review = json.loads(capsys.readouterr().out)
    assert review['proxy_bundles'] == 2 and not target.exists()
    alias = tmp_path / 'redirected'
    alias.symlink_to(tmp_path, target_is_directory=True)
    service = AutomationService([], [tmp_path], tmp_path / 'work')
    try:
        state = service.project_open(document)
        args = dict(session_id=state['session_id'], expected_revision=state['revision'], destination=str(target))
        with pytest.raises(ValueError, match='complete proxy'):
            service.project_package(**args, proxy_root=roots[0])
        with pytest.raises(ValueError, match='symbolic'):
            service.project_package(**args, proxy_root=[str(alias / 'proxies'), roots[1]])
        with pytest.raises(PermissionError):
            service.project_package(**args, proxy_root=[*roots, str(tmp_path.parent)])
        plan = service.project_package(**args, proxy_root=roots)
        assert plan['proxy_bundles'] == 2 and plan['token'] == review['token']
    finally:
        service.close()
    assert main([*cmd, '--token', review['token']]) == 0
    assert len(list((target / 'Proxies').glob('*.ptmproxies'))) == 2


def test_proxy_package_detects_equal_length_window_replacement_after_review(bundle, tmp_path):
    from timelapse_maker.package import publish_package, review_package
    photos, _, _ = bundle
    project = capture_sources(Project(), [photos])
    root, target = tmp_path / 'proxies', tmp_path / 'package'
    def review():
        return review_package(project, [photos], target, proxy_roots=(root,))
    plan = review()
    window = next(root.glob('*/*.ptmproxy'))
    other = tmp_path / 'new'
    other.write_bytes(window.read_bytes())
    other.replace(window)
    assert review().token != plan.token
    with pytest.raises(ValueError, match='changed after review'):
        publish_package(plan)
    assert not target.exists()


def test_import_rejects_redirected_root_at_publication_without_touching_replacement(bundle, tmp_path):
    photos, source, path = bundle
    drive, replacement = tmp_path / 'drive', tmp_path / 'replacement'
    (drive / 'cache').mkdir(parents=True)
    (replacement / 'cache').mkdir(parents=True)
    detached = tmp_path / 'detached'
    def redirect(phase, _index, _count):
        if phase == 'Checking proxy frames' and not detached.exists():
            drive.rename(detached)
            drive.symlink_to(replacement, target_is_directory=True)
    with pytest.raises(ValueError, match='folder changed'):
        proxy_bundle.import_proxy_bundle(drive / 'cache', photos, 'medium', path,
                                         source=source, budget=10**8, progress=redirect)
    assert not list((detached / 'cache').iterdir())
    assert not list((replacement / 'cache').iterdir())
