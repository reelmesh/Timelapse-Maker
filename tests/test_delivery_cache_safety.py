"""Disposable cache directories must never become delivery destinations."""
from pathlib import Path

import pytest

from timelapse_maker import APP_ID, cache_storage, rendering, video_convert
from timelapse_maker.photo_export import review_photos
from timelapse_maker.resolve_handoff import review_handoff
from test_rendering import Runner, snapshot


@pytest.mark.parametrize('operation', ['movie', 'photos', 'conversion', 'handoff'])
def test_cache_refused_before_any_media_work(snapshot, tmp_path, monkeypatch, operation):
    project, clips = snapshot
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    previews = tmp_path / 'cache/timelapse-maker/previews'
    previews.mkdir(parents=True)
    target = previews / 'finished'
    source = tmp_path / 'camera.mov'
    source.write_bytes(b'video fixture')
    monkeypatch.setattr(video_convert, 'inspect_video', lambda *args, **kwargs: pytest.fail('read video'))
    with pytest.raises(ValueError, match='outside the Timelapse Maker cache'):
        if operation == 'movie':
            rendering.review_outputs(project, clips, target)
        elif operation == 'photos':
            review_photos(project, clips, target)
        elif operation == 'conversion':
            video_convert.review_conversion(source, target)
        else:
            review_handoff(project, clips, target)
    assert not list(previews.iterdir())
    assert source.read_bytes() == b'video fixture'


@pytest.mark.parametrize('root', ['.cache', f'.var/app/{APP_ID}/cache', 'custom-cache'])
def test_host_and_flatpak_cache_aliases_are_protected(snapshot, tmp_path, monkeypatch, root):
    project, clips = snapshot
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'custom-cache'))
    folder = tmp_path / root / 'timelapse-maker/renders/recipes'
    folder.mkdir(parents=True)
    alias = tmp_path / 'deliver'
    alias.symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        rendering.review_outputs(project, clips, alias)
    assert not list(folder.iterdir())


def test_custom_drive_protects_only_its_owned_cache(snapshot, tmp_path):
    project, clips = snapshot
    drive = tmp_path / 'media'
    drive.mkdir()
    roots = cache_storage.cache_locations(tmp_path / 'local/proxies', {'cache-roots': str(drive)})
    assert cache_storage.available_locations(roots, create=True) == roots
    alias = drive / 'shortcut'
    alias.symlink_to(roots[0], target_is_directory=True)
    for path in (roots[0], alias, roots[0].parent / 'renders'):
        with pytest.raises(ValueError, match='Timelapse Maker cache'):
            rendering.review_outputs(project, clips, path)
    for path in (drive, drive / 'cache', drive / 'timelapse-maker/previews'):
        assert rendering.review_outputs(project, clips, path).directory == path
    assert not (roots[0].parent / 'renders').exists()


def test_case_variant_requires_the_cache_inode_or_an_unresolved_alias(tmp_path, monkeypatch):
    cache = tmp_path / 'cache'
    monkeypatch.setenv('XDG_CACHE_HOME', str(cache))
    expected, alternate = cache / 'timelapse-maker', cache / 'Timelapse-Maker'
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        cache_storage.check_output_folder(alternate / 'previews')
    expected.mkdir(parents=True)
    alternate.mkdir(exist_ok=True)
    if not alternate.samefile(expected):
        cache_storage.check_output_folder(alternate / 'previews')
    same = Path.samefile
    monkeypatch.setattr(Path, 'samefile', lambda a, b: (a == alternate and b == expected) or same(a, b))
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        cache_storage.check_output_folder(alternate / 'previews')


def test_external_cache_case_variant_still_requires_ownership_marker(tmp_path):
    folder = tmp_path / '.TIMELAPSE-MAKER-CACHE'
    folder.mkdir()
    cache_storage.check_output_folder(folder / 'proxies')
    (folder / '.owner').write_bytes(cache_storage._MARK)
    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        cache_storage.check_output_folder(folder / 'proxies')


@pytest.mark.parametrize('replace', [False, True])
def test_cache_ownership_rechecked_before_publication(snapshot, tmp_path, replace):
    project, clips = snapshot
    # This pre-existing user directory has not been claimed as a cache.
    directory = tmp_path / '.timelapse-maker-cache/proxies'
    directory.mkdir(parents=True)
    marker = directory.parent / '.owner'
    marker.write_bytes(b'unrelated file')
    target = rendering.planned_outputs(project, clips, directory)[0]
    if replace:
        target.write_bytes(b'original')
    review = rendering.review_outputs(project, clips, directory)

    def execute(staged, overwrite):
        assert overwrite == replace
        staged.write_bytes(b'finished')
        marker.write_bytes(cache_storage._MARK)
        return 0

    with pytest.raises(ValueError, match='Timelapse Maker cache'):
        rendering._run_destination(review, 0, Runner(), execute)
    assert not list(directory.glob('.ptm-job-*'))
    if replace:
        assert target.read_bytes() == b'original'
    else:
        assert not target.exists()
