"""Small dummy processes only: no renderer, media, GPU or memory-failure workloads."""
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from timelapse_maker import _scratch
from timelapse_maker.cache_storage import check_output_folder
from timelapse_maker.runner import FFmpegRunner


@pytest.mark.parametrize('prefix', ['.ptm-job-', 'combined-', '.timelapse-copy-'])
def test_durable_outputs_cannot_be_put_inside_reclaimable_scratch(tmp_path, prefix):
    directory = tmp_path / (prefix + 'old')
    directory.mkdir()
    nested = directory / 'out' / 'new'
    check_output_folder(nested)
    (directory / _scratch._MARKER).write_bytes(b'other')
    check_output_folder(nested)
    (directory / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    with pytest.raises(ValueError, match='temporary'):
        check_output_folder(nested)


def test_nested_delivery_accepts_only_the_designated_folder_and_lease(tmp_path):
    with pytest.raises(ValueError, match='lease'), _scratch.staged_output(tmp_path):
        pytest.fail('A staging folder must be leased.')
    with _scratch.scratch_directory(tmp_path, '.ptm-job-') as outer:
        inner = outer / 'Masters'
        inner.mkdir()
        with pytest.raises(ValueError, match='temporary'):
            check_output_folder(inner)
        with _scratch.staged_output(inner):
            check_output_folder(inner)
            marker = outer / _scratch._MARKER
            original = marker.rename(outer / 'marker')
            with pytest.raises(ValueError, match='temporary'):
                check_output_folder(inner)
            marker.write_bytes(_scratch._MAGIC)
            with pytest.raises(ValueError, match='temporary'):
                check_output_folder(inner)
            original.replace(marker)
            for other in (outer, inner / 'more', outer / 'Proxies'):
                with pytest.raises(ValueError, match='temporary'):
                    check_output_folder(other)
            inner.rename(outer / 'moved')
            inner.mkdir()
            with pytest.raises(ValueError, match='temporary'):
                check_output_folder(inner)
        with _scratch.scratch_directory(outer, '.ptm-job-') as nested:
            with _scratch.staged_output(nested), pytest.raises(ValueError, match='temporary'):
                check_output_folder(nested)


@pytest.mark.parametrize('recoverable', [True, False])
@pytest.mark.parametrize('error', [True, False])
def test_failed_cleanup_check_retires_lease_even_on_next_sweep(tmp_path, recoverable, error):
    def failed(fd):
        assert os.path.samestat(directory.stat(), os.fstat(fd))
        if error:
            raise PermissionError
        return False

    with _scratch.scratch_directory(tmp_path, '.timelapse-copy-', recoverable=recoverable,
                                    cleanup_safe=failed) as directory:
        (directory / 'keep').write_bytes(b'user file')
    with _scratch.scratch_directory(tmp_path, '.timelapse-copy-'):
        assert (directory / 'keep').read_bytes() == b'user file'


@pytest.mark.parametrize('prefix', ['.ptm-job-', 'combined-', '.timelapse-copy-'])
def test_crashed_owner_reclaimed_but_live_owner_preserved(tmp_path, prefix):
    script = '''
import sys, time
from timelapse_maker._scratch import scratch_directory
with scratch_directory(sys.argv[1], sys.argv[2]) as directory:
    (directory / 'partial').write_bytes(b'incomplete')
    print(directory, flush=True)
    time.sleep(30)
'''
    owner = subprocess.Popen([sys.executable, '-c', script, str(tmp_path), prefix], stdout=subprocess.PIPE, text=True)
    try:
        stale = Path(owner.stdout.readline().strip())
        with _scratch.scratch_directory(tmp_path, prefix):
            assert (stale / 'partial').read_bytes() == b'incomplete'
        owner.terminate()
        owner.wait(timeout=5)
        assert stale.exists()
        with _scratch.scratch_directory(tmp_path, prefix):
            assert not stale.exists()
    finally:
        if owner.poll() is None:
            owner.kill()
        owner.wait(timeout=5)
        owner.stdout.close()
    assert not list(tmp_path.iterdir())


def test_unmarked_invalid_symlinks_and_wrong_owner_retained(tmp_path, monkeypatch):
    legacy = tmp_path / '.ptm-job-legacy'
    legacy.mkdir()
    (legacy / 'keep').write_text('user data')
    (tmp_path / '.ptm-job-link').symlink_to(legacy, target_is_directory=True)
    invalid = tmp_path / '.ptm-job-invalid'
    invalid.mkdir()
    (invalid / _scratch._MARKER).write_bytes(b'not our scratch')
    linked = tmp_path / '.ptm-job-linked-marker'
    linked.mkdir()
    (linked / _scratch._MARKER).symlink_to(invalid / _scratch._MARKER)
    wrong_owner = tmp_path / '.ptm-job-wrong-owner'
    wrong_owner.mkdir()
    (wrong_owner / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    owned = _scratch._owned
    inode = wrong_owner.stat().st_ino
    monkeypatch.setattr(_scratch, '_owned', lambda info, kind: info.st_ino != inode and owned(info, kind))
    before = set(tmp_path.iterdir())
    with _scratch.scratch_directory(tmp_path, '.ptm-job-'):
        pass
    assert set(tmp_path.iterdir()) == before
    assert (legacy / 'keep').read_text() == 'user data'


def test_creation_is_locked_before_marker_exists(tmp_path, monkeypatch):
    created, resume, entered = threading.Event(), threading.Event(), threading.Event()
    mkdir = os.mkdir
    failures = []

    def delayed_mkdir(name, *args, **kwargs):
        mkdir(name, *args, **kwargs)
        if name == '.ptm-job-first':
            created.set()
            assert resume.wait(5)

    monkeypatch.setattr(os, 'mkdir', delayed_mkdir)

    def owner(name):
        try:
            with _scratch.scratch_directory(tmp_path, '.ptm-job-', name=name) as path:
                assert path.is_dir()
                if name == '.ptm-job-second':
                    entered.set()
        except Exception as error:
            failures.append(error)

    first = threading.Thread(target=owner, args=('.ptm-job-first',))
    second = threading.Thread(target=owner, args=('.ptm-job-second',))
    first.start()
    try:
        assert created.wait(5)
        second.start()
        assert not entered.wait(.1)
    finally:
        resume.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive()
    assert not failures
    assert entered.is_set()


def test_worker_inherits_scratch_lease(tmp_path, monkeypatch):
    import fcntl
    monkeypatch.setattr('timelapse_maker.runner._with_progress', lambda command: command)
    with _scratch.scratch_directory(tmp_path, '.ptm-job-') as directory:
        marker = directory / _scratch._MARKER
        fd = _scratch.scratch_fds()[0]
        script = 'import os,sys; assert os.fstat(int(sys.argv[1])).st_ino == os.stat(sys.argv[2]).st_ino'
        assert FFmpegRunner().run([sys.executable, '-c', script, str(fd), str(marker)]) == 0
        with marker.open('rb') as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_worker_drains_large_invalid_utf8_output(monkeypatch):
    monkeypatch.setattr('timelapse_maker.runner._with_progress', lambda command: command)
    script = "import os; [(os.write(1, b'bad=\\xff' + b'x'*4096 + b'\\n'), os.write(2, b'\\xff' + b'x'*4096 + b'\\n')) for _ in range(256)]; os.write(1,b'frame=7\\n')"
    runner = FFmpegRunner()
    logs, frames, results = [], [], []

    def run():
        try:
            results.append(runner.run([sys.executable, '-c', script], on_log=logs.append,
                                      on_progress=lambda frame, _: frames.append(frame)))
        except Exception as error:
            results.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(5)
    if thread.is_alive():
        runner.cancel()
        thread.join(5)
        pytest.fail('Output reader stalled')
    assert results == [0]
    assert frames == [7]
    assert '\ufffd' in logs[0]
    assert len(logs[0].splitlines()) == 200


def test_native_runner_owns_and_cleans_marked_scratch(tmp_path):
    output = tmp_path / 'output.mp4'
    temporary = tmp_path / '.ptm-job-native' / output.name
    script = "import pathlib,sys; p=pathlib.Path(sys.argv[sys.argv.index('--temporary')+1]); assert (p.parent/'.ptm-scratch-lease').is_file(); p.write_bytes(b'partial')"
    command = [sys.executable, '-c', script, '--ptm-native=1', '--output', str(output),
               '--temporary', str(temporary)]
    assert FFmpegRunner().run(command) == 0
    assert not temporary.parent.exists()
    assert not output.exists()


def test_native_cleanup_preserves_unexpected_folder_through_next_export(tmp_path, monkeypatch):
    output = tmp_path / 'output.mp4'
    temporary = tmp_path / '.ptm-job-native' / output.name
    foreign = tmp_path / 'keep'
    foreign.mkdir()
    (foreign / 'original').write_bytes(b'user work')
    runner = FFmpegRunner()
    def interrupted(*args):
        foreign.rename(temporary)
        return -15
    monkeypatch.setattr(runner, '_run', interrupted)
    assert runner.run(['worker', '--ptm-native=1', '--output', str(output),
                       '--temporary', str(temporary)]) == -15
    with _scratch.scratch_directory(tmp_path, '.ptm-job-'):
        assert (temporary / 'original').read_bytes() == b'user work'


@pytest.mark.parametrize('replacement', ['directory', 'symlink'])
def test_normal_cleanup_does_not_follow_replaced_root(tmp_path, replacement):
    moved = tmp_path / 'moved-original'
    unrelated = tmp_path / 'unrelated'
    unrelated.mkdir()
    (unrelated / 'keep').write_text('keep')
    with _scratch.scratch_directory(tmp_path, '.ptm-job-') as directory:
        (directory / 'partial').write_text('scratch')
        directory.rename(moved)
        if replacement == 'directory':
            directory.mkdir()
            (directory / 'keep').write_text('replacement')
        else:
            directory.symlink_to(unrelated, target_is_directory=True)
    assert not list(moved.iterdir())
    assert (unrelated / 'keep').read_text() == 'keep'
    assert (directory / 'keep').read_text() == ('replacement' if replacement == 'directory' else 'keep')


def test_replaced_lease_does_not_authorize_cleanup_now_or_on_next_job(tmp_path):
    with _scratch.scratch_directory(tmp_path, '.ptm-job-') as directory:
        (directory / 'keep').write_bytes(b'other work')
        marker = directory / _scratch._MARKER
        marker.unlink()
        marker.write_bytes(_scratch._MAGIC)
    with _scratch.scratch_directory(tmp_path, '.ptm-job-'):
        preserved, = tmp_path.glob('.ptm-preserved-*')
        assert (preserved / 'keep').read_bytes() == b'other work'
        assert (preserved / _scratch._MARKER).read_bytes() == _scratch._MAGIC


def test_sweep_replacement_after_verification_is_not_traversed(tmp_path, monkeypatch):
    stale = tmp_path / '.ptm-job-stale'
    stale.mkdir()
    (stale / _scratch._MARKER).write_bytes(_scratch._MAGIC)
    (stale / 'partial').write_text('scratch')
    moved = tmp_path / 'moved-original'
    remove = _scratch._remove_directory

    def replace_verified(parent, name, directory):
        if name == stale.name:
            stale.rename(moved)
            stale.mkdir()
            (stale / 'keep').write_text('replacement')
        remove(parent, name, directory)

    monkeypatch.setattr(_scratch, '_remove_directory', replace_verified)
    with _scratch.scratch_directory(tmp_path, '.ptm-job-'):
        pass
    assert (stale / 'keep').read_text() == 'replacement'
    assert not list(moved.iterdir())


def test_last_instant_replacement_contents_survive_empty_root_unlink(tmp_path, monkeypatch):
    rmdir = os.rmdir
    moved = tmp_path / 'moved-original'
    name = '.ptm-job-last-instant'

    def replace_before_unlink(path, *args, **kwargs):
        if path == name:
            original = tmp_path / name
            original.rename(moved)
            original.mkdir()
            (original / 'keep').write_text('replacement')
        return rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, 'rmdir', replace_before_unlink)
    with pytest.raises(OSError):
        with _scratch.scratch_directory(tmp_path, '.ptm-job-', name=name):
            pass
    assert (tmp_path / name / 'keep').read_text() == 'replacement'


def test_persistent_preview_scratch_is_never_recovery_marked(tmp_path, monkeypatch):
    from timelapse_maker.runner import PreviewWorkerRunner
    runner = PreviewWorkerRunner('cpu')
    calls = []

    def run(command, *_):
        directory = Path(command[command.index('--temporary') + 1]).parent
        calls.append(directory)
        assert not (directory / _scratch._MARKER).exists()
        assert not _scratch.scratch_fds()
        with _scratch.scratch_directory(tmp_path, '.ptm-job-'):
            assert directory.is_dir()
        return 0

    monkeypatch.setattr(runner, '_run', run)
    for index in range(2):
        temporary = tmp_path / f'.ptm-job-preview-{index}' / 'frame'
        command = ['unused', '--ptm-native=1', '--output', str(tmp_path / 'frame'),
                   '--temporary', str(temporary), '--preview-cache', '1', '--frames', '1', '--backend', 'cpu']
        assert runner.run(command) == 0
        assert not temporary.parent.exists()
    assert len(calls) == 2



def test_cleanup_refreshes_directory_opened_before_child_creation(tmp_path):
    directory = tmp_path / '.ptm-job-late-children'
    directory.mkdir()
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        (directory / 'partial').write_text('created after directory was opened')
        (directory / _scratch._MARKER).write_bytes(_scratch._MAGIC)
        _scratch._remove_directory(parent, directory.name, descriptor)
        assert not directory.exists()
    finally:
        os.close(descriptor)
        os.close(parent)


def test_sweep_refreshes_parent_opened_before_scratch_creation(tmp_path):
    parent = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        stale = tmp_path / '.ptm-job-late'
        stale.mkdir()
        (stale / _scratch._MARKER).write_bytes(_scratch._MAGIC)
        (stale / 'partial').write_text('stale')
        _scratch._sweep(parent, '.ptm-job-')
        assert not stale.exists()
    finally:
        os.close(parent)
