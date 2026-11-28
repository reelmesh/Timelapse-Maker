"""Real user-controller checks are opt-in; ordinary package tests verify refusal paths."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

from timelapse_maker.runner import FFmpegRunner, _with_memory_scope


def command(tmp_path, executable, *args):
    return [str(executable), *args, '--ptm-native=1', '--backend', 'cuda', '--memory-mib', '128',
            '--output', str(tmp_path / 'output.mkv'), '--temporary', str(tmp_path / '.ptm-job-scope/output.mkv')]


def test_scope_preserves_cpu_and_legacy_commands():
    for cmd in [['ffmpeg', '-i', 'input'], ['worker', '--ptm-native=1', '--backend', 'cpu']]:
        assert _with_memory_scope(cmd) is cmd


@pytest.mark.parametrize('failure', ['flatpak', 'missing_launcher', 'budget'])
def test_scope_refusal_cleans_job_and_preserves_output(tmp_path, monkeypatch, failure):
    monkeypatch.setattr('timelapse_maker.runner.os.path.exists', lambda _: failure == 'flatpak')
    if failure == 'flatpak': monkeypatch.setattr(Path, 'read_text', lambda *_a, **_kw: '0::/missing-ptm-test-scope')
    monkeypatch.setattr('timelapse_maker.runner.shutil.which', lambda _: None if failure == 'missing_launcher' else '/not-executed')
    cmd = command(tmp_path, 'not-executed')
    if failure == 'budget':
        cmd[cmd.index('--memory-mib') + 1] = '63'
    output = tmp_path / 'output.mkv'; output.write_bytes(b'previous export')
    with pytest.raises(ValueError):
        FFmpegRunner().run(cmd)
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.fixture
def user_scope():
    if os.environ.get('PTM_TEST_CGROUP') != '1' and not os.environ.get('PTM_TEST_GPU'):
        pytest.skip('set PTM_TEST_CGROUP=1 on a systemd user session with cgroup v2 memory control')
    assert not Path('/.flatpak-info').exists() and shutil.which('systemd-run')


@pytest.fixture
def memory_probe(user_scope):
    root = Path(__file__).resolve().parents[1]
    probe = Path(os.environ.get('PTM_TEST_MEMORY_PROBE', root / 'build-native/native/memory-probe'))
    assert probe.is_file(), 'build the unsanitized native memory probe'
    return probe


def test_scope_keeps_pid_environment_pipes_and_literal_paths(user_scope, tmp_path, monkeypatch):
    folder = tmp_path / 'source $HOME ${USER}'; folder.mkdir()
    monkeypatch.setenv('PTM_SCOPE_TEST', 'inherited value')
    script = 'import os,sys; print(os.getpid()); print(os.environ["PTM_SCOPE_TEST"]); print(sys.argv[1]); print(os.getcwd()); print("stderr intact",file=sys.stderr)'
    wrapped = _with_memory_scope(command(tmp_path, sys.executable, '-c', script, str(folder)))
    with subprocess.Popen(wrapped, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=folder) as proc:
        out, err = proc.communicate(timeout=10)
        assert proc.returncode == 0, err
        assert out.splitlines() == [str(proc.pid), 'inherited value', str(folder), str(folder)]
        assert err.strip() == 'stderr intact'


@pytest.mark.parametrize('property_override', [None, 'MemoryMax=268435456', 'MemorySwapMax=134217728', 'OOMPolicy=continue'])
def test_worker_verifies_effective_controller_settings(memory_probe, tmp_path, property_override):
    (tmp_path / '.ptm-job-scope').mkdir()
    cmd = _with_memory_scope(command(tmp_path, memory_probe, 'cgroup-verify'))
    if property_override:
        property_name = property_override.split('=')[0]
        index = next(i for i, value in enumerate(cmd) if value.startswith('--property=' + property_name + '='))
        cmd[index] = '--property=' + property_override
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert result.returncode == (1 if property_override else 0), result.stderr
    assert ('requires a verified cgroup' if property_override else 'memory_cgroup=v2 max=134217728') in result.stderr


def test_scope_start_failure_does_not_launch_worker(user_scope, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'absent-runtime'))
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', 'unix:path=/nonexistent/ptm-test-bus')
    output = tmp_path / 'output.mkv'; output.write_bytes(b'previous export')
    script = 'import pathlib,sys; pathlib.Path(sys.argv[1]).write_text("should not run")'
    logs = []
    assert FFmpegRunner().run(command(tmp_path, sys.executable, '-c', script, str(output)), on_log=logs.append) != 0
    assert logs and output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_kernel_oom_preserves_export_and_removes_partial_file(memory_probe, tmp_path):
    output = tmp_path / 'output.mkv'; output.write_bytes(b'previous export')
    logs = []
    result = FFmpegRunner().run(command(tmp_path, memory_probe, 'cgroup-oom'), on_log=logs.append)
    # Kernel SIGKILL, not the RSS watchdog's cooperative error or exit(137).
    assert result == -9, logs
    assert 'memory_cgroup=v2 max=134217728' in ''.join(logs)
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('callback_fails', [False, True])
def test_scoped_forced_stop_waits_before_cleanup(memory_probe, tmp_path, callback_fails):
    output = tmp_path / 'output.mkv'; output.write_bytes(b'previous export')
    runner = FFmpegRunner()
    def progress(*_):
        if callback_fails:
            raise RuntimeError('callback failed')
        runner.cancel()
    started = time.monotonic()
    if callback_fails:
        with pytest.raises(RuntimeError, match='callback failed'):
            runner.run(command(tmp_path, memory_probe, 'cgroup-wait'), on_progress=progress)
    else:
        assert runner.run(command(tmp_path, memory_probe, 'cgroup-wait'), on_progress=progress) == -9
    assert runner.process.poll() == -9
    assert time.monotonic() - started < 4.5
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))
