"""Local preview and recipe cleanup with no media processing."""
import pytest

from timelapse_maker.cache_storage import detach_local_cache


@pytest.mark.parametrize('relative', ['previews', 'renders/recipes'])
def test_detach_keeps_new_previews_and_never_follows_children(tmp_path, relative):
    root = tmp_path / 'timelapse-maker' / relative
    assert detach_local_cache(root) is None
    assert not root.parent.exists()
    original = tmp_path / 'photos/frame.jpg'
    original.parent.mkdir()
    original.write_bytes(b'original')
    (root / 'session').mkdir(parents=True)
    (root / 'session/frame').write_bytes(b'disposable')
    (root / 'session/pictures').symlink_to(original.parent, target_is_directory=True)
    remove = detach_local_cache(root)
    assert not root.exists()
    root.mkdir()
    (root / 'fresh').write_bytes(b'new')
    remove()
    assert (root / 'fresh').read_bytes() == b'new'
    assert original.read_bytes() == b'original'
    assert list(root.parent.iterdir()) == [root]


@pytest.mark.parametrize('relative', ['previews', 'renders/recipes'])
@pytest.mark.parametrize('at_parent', [True, False])
def test_detach_rejects_redirected_cache_paths(tmp_path, relative, at_parent):
    root = tmp_path / 'timelapse-maker' / relative
    redirected = root.parent if at_parent else root
    redirected.parent.mkdir(parents=True, exist_ok=True)
    source = tmp_path / 'source'
    original = source / root.relative_to(redirected) / 'frame.jpg'
    original.parent.mkdir(parents=True)
    original.write_bytes(b'original')
    redirected.symlink_to(source, target_is_directory=True)
    with pytest.raises(OSError, match='symbolic links'):
        detach_local_cache(root)
    assert original.read_bytes() == b'original' and redirected.is_symlink()


@pytest.mark.parametrize('swap', ['root', 'parent', 'link'])
def test_detached_folder_replacement_is_never_deleted(tmp_path, swap):
    root = tmp_path / 'timelapse-maker/previews'
    root.mkdir(parents=True)
    (root / 'first').write_bytes(b'first')
    remove = detach_local_cache(root)
    old, = root.parent.iterdir()
    folder = old if swap == 'root' else old.parent
    parked = tmp_path / 'parked'
    folder.rename(parked)
    if swap == 'link':
        folder.symlink_to(parked, target_is_directory=True)
    else:
        old.mkdir(parents=True)
    (old / 'new').write_bytes(b'new')
    with pytest.raises(OSError):
        remove()
    assert (old / 'new').read_bytes() == b'new'
    assert (parked / old.relative_to(folder) / 'first').read_bytes() == b'first'


def test_detach_refuses_non_cache_folders(tmp_path):
    root = tmp_path / 'photos'
    root.mkdir()
    with pytest.raises(OSError, match='Unrecognized'):
        detach_local_cache(root)
    assert root.is_dir()
