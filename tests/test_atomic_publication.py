"""Audit #1: completed-file publication without hard links or overwrite races."""
import errno
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from timelapse_maker import _storage, rendering
from timelapse_maker.engine import RenderSettings
from timelapse_maker.native import native_command
from timelapse_maker.operations import ProjectFile
from timelapse_maker.project import Project, load_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, rgb16_sequence


def no_links(*args, **kwargs):
    raise OSError(errno.EPERM, 'hard links unsupported')


def test_new_project_and_storage_probe_work_without_links(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'link', no_links)
    path = tmp_path / 'project.tlmaker'
    ProjectFile(path).save(Project())
    assert load_project(path) == Project()
    _storage.check_output_storage(tmp_path)
    assert not list(tmp_path.glob('.ptm-write-check-*'))


@pytest.mark.parametrize('fallback', [False, True])
def test_publish_never_replaces_a_racing_destination(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(_storage, '_rename_noreplace', lambda *args: False)
    temp = tmp_path / 'complete'; temp.write_bytes(b'new complete data')
    target = tmp_path / 'output'; target.write_bytes(b'racing writer')
    with pytest.raises(FileExistsError):
        _storage.publish_file(temp, target, overwrite=False)
    assert target.read_bytes() == b'racing writer' and temp.read_bytes() == b'new complete data'


@pytest.mark.parametrize('fallback', [False, True])
def test_publish_moves_complete_inode_without_copying(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(_storage, '_rename_noreplace', lambda *args: False)
    temp = tmp_path / 'complete'; temp.write_bytes(b'new complete data')
    inode = temp.stat().st_ino
    target = tmp_path / 'output'
    _storage.publish_file(temp, target, overwrite=False)
    assert not temp.exists() and target.stat().st_ino == inode
    assert target.read_bytes() == b'new complete data'


@pytest.mark.parametrize("mode", ["replace", "new", "fallback"])
def test_anchored_publication_stays_in_the_opened_directory(tmp_path, monkeypatch, mode):
    if mode == "fallback":
        monkeypatch.setattr(_storage, "_rename_noreplace", lambda *args: False)
    parent, original = tmp_path / "output", tmp_path / "original"
    (parent / "private").mkdir(parents=True)
    (parent / "private" / "complete").write_bytes(b"finished")
    if mode == "replace":
        (parent / "export").write_bytes(b"old")
    descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        parent.rename(original)
        parent.mkdir()
        (parent / "export").write_bytes(b"unrelated")
        _storage.publish_file(Path("private") / "complete", "export",
                              overwrite=mode == "replace", directory_fd=descriptor)
        assert (original / "export").read_bytes() == b"finished"
        assert not (original / "private" / "complete").exists()
        assert (parent / "export").read_bytes() == b"unrelated"
        for unsafe in ("../outside", tmp_path / "outside"):
            with pytest.raises(ValueError, match="relative"):
                _storage.publish_file("export", unsafe, overwrite=True, directory_fd=descriptor)
    finally:
        os.close(descriptor)


def test_atomic_save_collision_keeps_existing_bytes(tmp_path, monkeypatch):
    path = tmp_path / 'project.tlmaker'
    original = _storage._rename_noreplace
    def race(source, target, directory_fd=None):
        Path(target).write_bytes(b'other writer')
        return original(source, target, directory_fd)
    monkeypatch.setattr(_storage, '_rename_noreplace', race)
    with pytest.raises(FileExistsError):
        _storage.atomic_write_text(path, 'new project', overwrite=False)
    assert path.read_bytes() == b'other writer'
    assert list(tmp_path.iterdir()) == [path]


def test_unsupported_publication_fails_probe_without_partial_files(tmp_path, monkeypatch):
    monkeypatch.setattr(_storage, '_rename_noreplace', lambda *args: False)
    monkeypatch.setattr(os, 'link', no_links)
    with pytest.raises(OSError, match='hard links unsupported'):
        _storage.check_output_storage(tmp_path)
    assert not list(tmp_path.iterdir())


def test_ffmpeg_fallback_publication_without_links(tmp_path, monkeypatch):
    monkeypatch.setattr(os, 'link', no_links)
    target = tmp_path / 'video.mp4'
    class Runner:
        _cancelled = threading.Event()
        def run(self, command, *args):
            Path(command[-1]).write_bytes(b'complete encoded video')
            return 0
    assert rendering._run_separate(Runner(), ['ffmpeg', '-y', str(target)], target, 1, False, None, None) == 0
    assert target.read_bytes() == b'complete encoded video'
    with pytest.raises(FileExistsError):
        rendering._run_separate(Runner(), ['ffmpeg', '-y', str(target)], target, 1, False, None, None)
    assert target.read_bytes() == b'complete encoded video'
    assert list(tmp_path.iterdir()) == [target]


def test_native_publication_without_links_and_collision(rgb16_sequence, tmp_path, monkeypatch):
    library = os.environ.get('PTM_NO_LINKS_LIBRARY')
    if not library:
        pytest.skip('requires guarded link-failure shim')
    monkeypatch.setenv('LD_PRELOAD', library)
    sequence, _ = rgb16_sequence
    output = tmp_path / 'output.mkv'
    command = native_command(sequence, RenderSettings(codec_id='ffv1_mkv'), output, [])
    command[command.index('--overwrite') + 1] = '0'
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    original = output.read_bytes()
    denied = subprocess.run([sys.executable, '-c', 'import os,sys; os.link(sys.argv[1],sys.argv[2])',
                             str(output), str(tmp_path / 'link-probe')], capture_output=True, text=True, timeout=5)
    assert denied.returncode != 0 and 'Operation not permitted' in denied.stderr
    assert not (tmp_path / 'link-probe').exists()
    assert original
    assert FFmpegRunner().run(command) != 0
    assert output.read_bytes() == original
    assert not list(tmp_path.glob('.ptm-job-*'))
