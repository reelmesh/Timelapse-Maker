"""Metadata-only package, interrupted transfer and publication checks."""
from concurrent.futures import CancelledError
from dataclasses import replace
import errno
import json
import os
import shutil

import pytest

from timelapse_maker import _scratch, _storage, package
from timelapse_maker._storage import OUTPUT_RESERVE_BYTES
from timelapse_maker.operations import scan_project
from timelapse_maker.package import load_portable, publish_package, review_package
from timelapse_maker.project import Project, SequenceRef, load_project
from timelapse_maker.relink import capture_sources
from test_project_sources import saved_shoot, shoot


@pytest.fixture
def plan(saved_shoot, tmp_path):
    if shutil.disk_usage(tmp_path).free < OUTPUT_RESERVE_BYTES + 1024**2:
        pytest.skip('Storage reserve leaves no space for synthetic copies.')
    session, _, _ = saved_shoot
    return review_package(session.current, session.sequences, tmp_path / 'trip')


def test_moved_package_preserves_same_named_frames_from_two_disconnected_folders(plan, saved_shoot, tmp_path):
    session, first, _ = saved_shoot
    second = shoot(tmp_path / 'second')
    second.frames[1].write_bytes(b'z' * 50)
    selected = (SequenceRef.of(second), *session.current.selected_sequences)
    project = capture_sources(replace(session.current, selected_sequences=selected), [*session.sequences, second])
    project = project.duplicate_edit(selected[0])

    def frame_order(item):
        return [(s.instance_id, [p.read_bytes() for p in s.frames])
                for s in item.ordered_sequences(scan_project(item))]

    expected = frame_order(project)
    assert len(expected) == 3 and expected[0][1] == expected[1][1] != expected[2][1]
    review = review_package(project, scan_project(project), plan.destination)
    assert review.unique_photos == 10
    document = publish_package(review)
    moved = plan.destination.rename(tmp_path / 'moved')
    first.rename(tmp_path / 'unplugged-a')
    second.directory.rename(tmp_path / 'unplugged-b')
    assert frame_order(load_project(moved / document.name)) == expected
    assert sorted(p.name for p in moved.iterdir()) == ['Media', document.name]


@pytest.mark.parametrize('change', ['missing-version', 'nested-envelope', 'media-file', 'proxy-directory'])
def test_portable_envelope_refuses_dishonest_data(plan, change):
    data = json.loads(plan.document)
    document = plan.destination / package.DOCUMENT_NAME
    if change == 'missing-version':
        del data['project']['version']
    elif change == 'nested-envelope':
        data['project']['portable_version'] = 999
    elif change == 'media-file':
        plan.destination.mkdir()
        (plan.destination / 'Media').write_bytes(b'other users file')
    else:
        data['proxies'] = 'medium'
        (plan.destination / 'Proxies' / f'{plan.project.clips[0].id}.ptmproxies').mkdir(parents=True)
    with pytest.raises(ValueError, match='portable'):
        load_portable(document, data)


def test_review_checks_individual_photo_permissions_before_copying(plan, saved_shoot):
    session, _, _ = saved_shoot
    def denied(path):
        if path.name == 'A002.png':
            raise PermissionError('denied photo')
    with pytest.raises(PermissionError, match='denied photo'):
        review_package(session.current, session.sequences, plan.destination, check_write=denied)
    assert not plan.destination.exists()


def test_review_checks_for_hard_link_support_only_when_needed(plan, saved_shoot, tmp_path, monkeypatch):
    session, root, _ = saved_shoot
    link = os.link
    def unsupported(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, 'hard links unavailable')
    monkeypatch.setattr(os, 'link', unsupported)
    review_package(session.current, session.sequences, plan.destination)
    duplicate = root / 'A002.png'
    duplicate.unlink()
    link(root / 'A001.png', duplicate)
    with pytest.raises(ValueError, match='supports hard links'):
        review_package(session.current, session.sequences, plan.destination)
    assert not plan.destination.exists() and not list(tmp_path.glob('.timelapse-check-*'))


def test_review_does_not_authorize_an_incomplete_plan(plan):
    for changed in (replace(plan, photos=plan.photos[:-1]), replace(plan, document='{}'), replace(plan, required=0)):
        with pytest.raises(ValueError, match='Review'):
            publish_package(changed)
    assert not plan.destination.exists()


@pytest.mark.parametrize('change', ['corrupt-document', 'cancel-after-write', 'interrupt-rename'])
def test_failure_at_publication_preserves_originals(plan, tmp_path, monkeypatch, change):
    before = [photo.source.read_bytes() for photo in plan.photos]
    cancelled = False
    write = package.atomic_write_text
    def writing(path, data, **options):
        nonlocal cancelled
        write(path, data, **options)
        if change == 'corrupt-document':
            path.write_text('{}')
        cancelled = change == 'cancel-after-write'
    def interrupted(*args):
        raise InterruptedError('project publication interrupted')
    monkeypatch.setattr(package, 'atomic_write_text', writing)
    monkeypatch.setattr(package, '_rename_noreplace', interrupted)
    error = {'corrupt-document': ValueError, 'cancel-after-write': CancelledError,
             'interrupt-rename': InterruptedError}[change]
    with pytest.raises(error):
        publish_package(plan, cancelled=lambda: cancelled)
    assert not plan.destination.exists() and not list(tmp_path.glob('.timelapse-copy-*'))
    assert [photo.source.read_bytes() for photo in plan.photos] == before


@pytest.mark.parametrize('change', ['redirect', 'replace-same-size'])
def test_changed_source_after_its_own_copy_stops_publication(plan, tmp_path, change):
    source = plan.photos[1].source
    def change_original(_phase, index, total):
        if index != total:
            return
        if change == 'redirect':
            detached = source.parent.rename(tmp_path / 'detached')
            source.parent.symlink_to(detached, target_is_directory=True)
        else:
            before = source.stat()
            other = tmp_path / 'new'
            other.write_bytes(b'v' * before.st_size)
            os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
            other.replace(source)
    with pytest.raises(ValueError, match='changed|symbolic'):
        publish_package(plan, progress=change_original)
    assert not plan.destination.exists() and not list(tmp_path.glob('.timelapse-copy-*'))
    if change == 'replace-same-size':
        assert source.read_bytes() == b'v' * 50


@pytest.mark.parametrize('redirect', ['sequence', 'package'])
def test_stage_redirect_cannot_create_files_in_another_folder(plan, tmp_path, redirect):
    outside = tmp_path / 'keep'
    outside.mkdir()
    (outside / 'personal').write_bytes(b'private')
    def redirect_next_write(_phase, index, total):
        if index != (1 if redirect == 'sequence' else total):
            return
        root = next(tmp_path.glob('.timelapse-copy-*/package'))
        folder = next((root / 'Media').iterdir()) if redirect == 'sequence' else root
        folder.rename(folder.with_name('old'))
        folder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match='folder changed'):
        publish_package(plan, progress=redirect_next_write)
    assert not plan.destination.exists() and not list(tmp_path.glob('.timelapse-copy-*'))
    assert [(file.name, file.read_bytes()) for file in outside.iterdir()] == [('personal', b'private')]


def test_replaced_scratch_root_is_never_cleaned_as_our_own(plan, tmp_path):
    def replace_workspace(_phase, index, _total):
        if index == 1:
            folder = next(tmp_path.glob('.timelapse-copy-*'))
            folder.rename(tmp_path / 'detached')
            folder.mkdir()
            (folder / 'personal').write_bytes(b'keep')
    with pytest.raises(ValueError, match='folder changed'):
        publish_package(plan, progress=replace_workspace)
    assert not plan.destination.exists()
    existing, = tmp_path.glob('.timelapse-copy-*')
    assert (existing / 'personal').read_bytes() == b'keep'


@pytest.mark.parametrize('cancel', [True, False])
def test_swapped_in_folder_survives_failed_copy_and_next_sweep(plan, tmp_path, cancel):
    personal = tmp_path / 'personal'
    personal.mkdir()
    (personal / 'photo').write_bytes(b'keep')
    moved = None
    def replace_clip(_phase, index, _total):
        nonlocal moved
        if index == 1:
            clip = next(tmp_path.glob('.timelapse-copy-*/package/Media/*'))
            clip.rename(tmp_path / 'detached')
            moved = personal.rename(clip)
    with pytest.raises(CancelledError if cancel else ValueError):
        publish_package(plan, progress=replace_clip, cancelled=lambda: cancel and moved is not None)
    assert not plan.destination.exists()
    marker = moved.parents[2] / _scratch._MARKER
    assert not marker.exists() or marker.read_bytes() != _scratch._MAGIC
    assert (moved / 'photo').read_bytes() == b'keep'
    assert publish_package(plan).is_file()
    assert [(file.name, file.read_bytes()) for file in moved.iterdir()] == [('photo', b'keep')]


def test_media_redirect_during_final_read_check_cannot_be_published(plan, tmp_path):
    detached = tmp_path / 'detached'
    def redirect(path):
        if path == plan.photos[-1].source and not detached.exists():
            document = next(tmp_path.glob('.timelapse-copy-*/package/project.tlmaker'), None)
            if document:
                media = document.parent / 'Media'
                media.rename(detached)
                media.symlink_to(detached, target_is_directory=True)
    with pytest.raises(ValueError, match='folder changed'):
        publish_package(plan, check_read=redirect)
    assert detached.is_dir() and not plan.destination.exists()


@pytest.mark.parametrize('prefix', ['.ptm-job-', '.timelapse-copy-', 'combined-'])
def test_package_rejects_marked_scratch_ancestors_even_after_review(plan, saved_shoot, tmp_path, prefix):
    session, _, _ = saved_shoot
    scratch = tmp_path / (prefix + 'old')
    nested = scratch / 'nested'
    nested.mkdir(parents=True)
    destination = nested / plan.destination.name
    review = review_package(session.current, session.sequences, destination)
    (scratch / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    with pytest.raises(ValueError, match='temporary Timelapse Maker'):
        publish_package(review)
    with pytest.raises(ValueError, match='temporary Timelapse Maker'):
        review_package(session.current, session.sequences, destination)
    assert not list(nested.iterdir())


def test_successful_package_with_scratch_like_name_survives_next_copy(plan, saved_shoot, tmp_path):
    session, _, _ = saved_shoot
    previous = tmp_path / '.timelapse-copy-family'
    first = publish_package(review_package(session.current, session.sequences, previous))
    expected = first.read_bytes()
    assert publish_package(plan).is_file()
    assert first.read_bytes() == expected
    assert [(previous / item.name).read_bytes() for item in plan.photos] == [
        item.source.read_bytes() for item in plan.photos]


def test_original_moved_into_abandoned_scratch_is_detected_before_sweep(plan, tmp_path):
    stale = tmp_path / '.timelapse-copy-old'
    stale.mkdir()
    (stale / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    source = plan.photos[-1].source
    before = source.read_bytes()
    moved = source.rename(stale / source.name)
    source.write_bytes(b'v' * len(before))
    with pytest.raises(ValueError, match='changed'):
        publish_package(plan)
    assert moved.read_bytes() == before and not plan.destination.exists()


def test_package_sweeps_only_marked_interrupted_copies(plan, tmp_path):
    stale, personal = tmp_path / '.timelapse-copy-stale', tmp_path / '.timelapse-copy-personal'
    for folder in (stale, personal):
        folder.mkdir()
        (folder / 'partial').write_bytes(b'keep unless marked')
    (stale / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    document = publish_package(plan)
    assert document.is_file() and not stale.exists()
    assert (personal / 'partial').read_bytes() == b'keep unless marked'
    assert not list(plan.destination.rglob(_scratch._MARKER))


def test_stale_transfer_used_as_source_is_excluded_from_cleanup(plan, tmp_path):
    previous = tmp_path / '.timelapse-copy-interrupted'
    sequence = shoot(previous / 'package/Media/photos')
    (previous / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    original = [path.read_bytes() for path in sequence.frames]
    project = capture_sources(Project(selected_sequences=(SequenceRef.of(sequence),)), [sequence])
    document = publish_package(review_package(project, [sequence], plan.destination))
    result, = scan_project(load_project(document))
    assert [path.read_bytes() for path in result.frames] == original
    assert [path.read_bytes() for path in sequence.frames] == original


def test_destination_parent_replaced_during_final_source_check(plan, saved_shoot, tmp_path):
    session, _, _ = saved_shoot
    parent, detached = tmp_path / 'drive', tmp_path / 'detached'
    parent.mkdir()
    review = review_package(session.current, session.sequences, parent / plan.destination.name)
    def replace_parent(_):
        if not detached.exists() and next(parent.glob('.timelapse-copy-*/package/project.tlmaker'), None):
            parent.rename(detached)
            parent.mkdir()
            (parent / 'personal').write_bytes(b'keep')
    with pytest.raises(ValueError, match='folder changed'):
        publish_package(review, check_read=replace_parent)
    assert not list(detached.iterdir())
    assert [(file.name, file.read_bytes()) for file in parent.iterdir()] == [('personal', b'keep')]


@pytest.mark.parametrize('published', [False, True])
def test_sync_failure_reports_whether_the_copy_is_visible(plan, tmp_path, monkeypatch, published):
    def fail(_):
        raise OSError(errno.EIO, 'test sync failure')
    if published:
        rename = package._rename_noreplace
        def finish(*args):
            result = rename(*args)
            monkeypatch.setattr(os, 'fsync', fail)
            return result
        monkeypatch.setattr(package, '_rename_noreplace', finish)
    else:
        monkeypatch.setattr(_storage, '_sync_directory', fail)
    with pytest.raises(OSError) as exc:
        publish_package(plan)
    assert isinstance(exc.value, _storage.PublishedFileError) == published
    assert plan.destination.exists() == published
    assert not list(tmp_path.glob('.timelapse-copy-*'))
    if published:
        sequence, = scan_project(load_project(plan.destination / package.DOCUMENT_NAME))
        assert [p.read_bytes() for p in sequence.frames] == [photo.source.read_bytes() for photo in plan.photos]
    else:
        assert 'not published' in str(exc.value)
