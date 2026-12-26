"""Audit #5/#6/#12: permissions, save durability and safe deleted-file recovery."""
from dataclasses import asdict
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from timelapse_maker import _storage, operations
from timelapse_maker.operations import ConflictError, ProjectSession
from timelapse_maker.project import Project, SequenceRef, load_project, save_project, serialized_project_text


@pytest.mark.parametrize("mode", [0o644, 0o660, 0o600])
def test_replacement_preserves_permissions(tmp_path, mode):
    path = tmp_path / "shared.tlmaker"
    path.write_text("old")
    path.chmod(mode)
    _storage.atomic_write_text(path, "new")
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert path.read_text() == "new"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("mask", [0o022, 0o027, 0o077])
def test_new_file_respects_umask_without_changing_process_umask(tmp_path, mask):
    path = tmp_path / "new"
    code = """
import os, sys
from timelapse_maker._storage import atomic_write_bytes
os.umask(int(sys.argv[2]))
def forbidden(*args):
    raise AssertionError('atomic writes must not read/change process-global umask')
os.umask = forbidden
atomic_write_bytes(sys.argv[1], b'complete', overwrite=False)
"""
    subprocess.run([sys.executable, "-c", code, str(path), str(mask)],
                   cwd=Path(__file__).resolve().parents[1], check=True, timeout=10)
    assert stat.S_IMODE(path.stat().st_mode) == 0o666 & ~mask
    assert path.read_bytes() == b"complete"


@pytest.mark.parametrize("overwrite", [False, True])
def test_file_sync_precedes_publication_and_directory_sync_follows(tmp_path, monkeypatch, overwrite):
    path = tmp_path / "project"
    if overwrite:
        path.write_bytes(b"old")
    calls = []
    original = os.fsync
    def sync(descriptor):
        directory = stat.S_ISDIR(os.fstat(descriptor).st_mode)
        calls.append("directory" if directory else "file")
        if directory:
            assert path.read_bytes() == b"new"
        else:
            assert path.read_bytes() == b"old" if overwrite else not path.exists()
        original(descriptor)
    monkeypatch.setattr(os, "fsync", sync)
    _storage.atomic_write_bytes(path, b"new", overwrite=overwrite)
    assert calls == ["file", "directory"]


@pytest.mark.parametrize("error", [errno.EINVAL, errno.EOPNOTSUPP, errno.EIO])
@pytest.mark.parametrize("existing", [False, True])
def test_published_sync_failure_retains_binding_and_allows_explicit_retry(tmp_path, monkeypatch, error, existing):
    path = tmp_path / "project.tlmaker"
    session = ProjectSession()
    if existing:
        session.save(path)
    session.commit(Project(input_folder="edited"))
    sync_directory = _storage._sync_directory

    def fail_sync(parent):
        if parent != tmp_path:  # The backup must be durable before the project can be replaced.
            return sync_directory(parent)
        raise OSError(error, "directory sync failed")
    with monkeypatch.context() as patch:
        patch.setattr(_storage, "_sync_directory", fail_sync)
        with pytest.raises(_storage.PublishedFileError, match="File was published.*durability is unconfirmed"):
            session.save(path)
    assert load_project(path) == session.current
    assert session.file.path == path
    assert session.file.loaded
    assert session.file.fingerprint == hashlib.sha256(path.read_bytes()).hexdigest()
    assert not list(tmp_path.glob("*.tmp"))
    session.save()


def test_sync_failure_never_adopts_an_external_replacement(tmp_path, monkeypatch):
    path = tmp_path / "project.tlmaker"
    session = ProjectSession(Project(input_folder="ours"))
    def race(parent):
        path.write_text(serialized_project_text(Project(input_folder="other writer")))
        raise OSError(errno.EIO, "sync failed")
    with monkeypatch.context() as patch:
        patch.setattr(_storage, "_sync_directory", race)
        with pytest.raises(_storage.PublishedFileError):
            session.save(path)
    with pytest.raises(ConflictError):
        session.save(overwrite=True)
    assert load_project(path).input_folder == "other writer"


@pytest.mark.parametrize("overwrite", [False, True])
def test_deleted_bound_file_reappearing_during_save_is_never_replaced(tmp_path, monkeypatch, overwrite):
    path = tmp_path / "project.tlmaker"
    session = ProjectSession()
    session.save(path)
    old_fingerprint = session.file.fingerprint
    path.unlink()
    session.commit(Project(input_folder="ours"))
    def race(project, destination, *, overwrite):
        assert overwrite is False
        save_project(Project(input_folder="other writer"), destination)
        save_project(project, destination, overwrite=overwrite)
    monkeypatch.setattr(operations, "save_project", race)
    with pytest.raises(FileExistsError):
        session.save(overwrite=overwrite)
    assert session.file.fingerprint == old_fingerprint
    assert load_project(path).input_folder == "other writer"
    with pytest.raises(ConflictError):
        session.save(overwrite=True)


@pytest.mark.parametrize("version", [1, 14])
@pytest.mark.parametrize("section,field", [("crops", "crop"), ("timings", "timing")])
def test_duplicate_crop_and_timing_references_are_rejected(tmp_path, version, section, field):
    ref = SequenceRef(str(tmp_path), "IMG_", ".jpg", 1, 4)
    entry = {"sequence": asdict(ref), field: {}}
    payload = {"version": version, section: [entry, entry]}
    path = tmp_path / "duplicate.tlmaker"
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="Duplicate sequence"):
        load_project(path)
