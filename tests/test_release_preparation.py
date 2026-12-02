"""No builds, media, network, installation or real-repository mutations."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tarfile

import pytest

spec = importlib.util.spec_from_file_location('prepare_release', Path(__file__).parents[1] / 'packaging/prepare-release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / 'source'; root.mkdir()
    def git(*args):
        subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)
    git('init', '-q')
    git('config', 'user.name', 'Fixture')
    git('config', 'user.email', 'fixture@example.invalid')
    (root / 'README.md').write_text('source\n')
    (root / 'TimelapseMaker-0.5.1.flatpak').write_bytes(b'old bundle')
    git('add', '.')
    git('commit', '-qm', 'fixture')
    (root / 'timelapse_maker').mkdir()
    (root / 'timelapse_maker/app.py').write_text('value = 1\n')
    (root / 'packaging').mkdir()
    (root / 'packaging/native-dependencies.json').write_text('{}')
    for name in ('packaging/.env', 'packaging/secrets.json', 'packaging/id_rsa', 'timelapse_maker/cache/item.py', 'build-native-old/secret.txt', 'photos/photo.jpg'):
        path = root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('excluded')
    return root


def test_reproducible_archive_includes_untracked_source_and_pins(repository, tmp_path):
    first, second = tmp_path / 'one', tmp_path / 'two'
    manifest = release.prepare(repository, first)
    release.prepare(repository, second)
    assert manifest['dirty'] and not manifest['head_tags'] and not manifest['release_ready']
    assert set(manifest['files']) == {'README.md', 'timelapse_maker/app.py', 'packaging/native-dependencies.json'}
    for file in first.iterdir():
        assert file.read_bytes() == (second / file.name).read_bytes()
    with tarfile.open(first / 'timelapse-maker-source.tar.gz') as archive:
        assert all(member.mtime == 0 and member.uid == 0 and member.gid == 0 for member in archive.getmembers())
        embedded = json.load(archive.extractfile('timelapse-maker/SOURCE_SNAPSHOT.json'))
        assert embedded == manifest
        for name, record in manifest['files'].items():
            assert hashlib.sha256(archive.extractfile('timelapse-maker/' + name).read()).hexdigest() == record['sha256']
    for line in (first / 'SHA256SUMS').read_text().splitlines():
        digest, name = line.split('  ')
        assert hashlib.sha256((first / name).read_bytes()).hexdigest() == digest


def test_existing_destination_is_untouched(repository, tmp_path):
    destination = tmp_path / 'existing'; destination.mkdir()
    (destination / 'keep').write_text('keep')
    with pytest.raises(FileExistsError):
        release.prepare(repository, destination)
    assert (destination / 'keep').read_text() == 'keep'


def test_symlink_source_rejected_and_partial_destination_removed(repository, tmp_path):
    outside = tmp_path / 'private'; outside.write_text('private')
    (repository / 'packaging/link.py').symlink_to(outside)
    destination = tmp_path / 'snapshot'
    with pytest.raises(ValueError, match='symlink'):
        release.prepare(repository, destination)
    assert not destination.exists() and outside.read_text() == 'private'


def test_tracked_deletion_is_not_resurrected(repository, tmp_path):
    (repository / 'README.md').unlink()
    manifest = release.prepare(repository, tmp_path / 'snapshot')
    assert 'README.md' not in manifest['files']


def test_output_cannot_be_recaptured_as_source(repository):
    with pytest.raises(ValueError, match='included source directory'):
        release.prepare(repository, repository / 'packaging/snapshot')
    assert not (repository / 'packaging/snapshot').exists()
