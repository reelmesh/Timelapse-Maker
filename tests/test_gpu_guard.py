"""Supervisor bookkeeping with fake device/process data; no memory-pressure probes."""
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('deadline', ['840', '7440'])
@pytest.mark.parametrize('disconnect', [False, True])
def test_gpu_guard_retains_extrema_after_ring_eviction(monkeypatch, tmp_path, deadline, disconnect):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'benchmarks/engine'))
    guard = importlib.import_module('gpu_assessment_guard')
    group = tmp_path / 'scope'
    group.mkdir()
    for name, value in {'memory.max': '2147483648', 'memory.swap.max': '0',
                        'memory.oom.group': '1', 'memory.swap.current': '0',
                        'memory.events': 'oom 0\n', 'memory.peak': '104857600'}.items():
        (group / name).write_text(value)
    membership = tmp_path / 'membership'
    membership.write_text('0::/scope\n')
    def path(value):
        if value == '/proc/self/cgroup': return membership
        if value == '/sys/fs/cgroup': return tmp_path
        return Path(value)
    monkeypatch.setattr(guard, 'Path', path)
    clock = [0.0]
    monkeypatch.setattr(guard.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(guard.time, 'sleep', lambda seconds: clock.__setitem__(0, clock[0]+seconds))
    reads = [0]
    ac = tmp_path / 'online'
    ac.write_text('1\n')
    def memory(_):
        reads[0] += 1
        return 1024, (512 if reads[0] == 1 else 100)*1024, 0, []
    monkeypatch.setattr(guard, 'process_memory', memory)
    monkeypatch.setattr(guard, 'read_kib', lambda *_: {'MemAvailable': (4096 if reads[0] == 1 else 8192)*1024})
    monkeypatch.setattr(guard.subprocess, 'run', lambda *_, **__: SimpleNamespace(stdout='1200, 6144\n'))
    process = SimpleNamespace(returncode=None, pid=12345)
    def poll():
        if reads[0] < 2100: return None
        if disconnect and process.returncode is None:
            ac.write_text('0\n')
            return None
        process.returncode = 0
        return 0
    process.poll = poll
    signals = []
    monkeypatch.setattr(guard.os, 'killpg', lambda pid, sig: signals.append((pid, sig)))
    def wait(timeout):
        process.returncode = -15
    process.wait = wait
    monkeypatch.setattr(guard.subprocess, 'Popen', lambda *_, **__: process)
    report = tmp_path / 'report.json'
    monkeypatch.setattr('sys.argv', ['guard', '--report', str(report), '--seconds', deadline,
                                   '--ac-online', str(ac), '--', 'fake-child'])
    with pytest.raises(AssertionError if disconnect else SystemExit) as result:
        guard.main()
    if disconnect:
        assert str(result.value) == 'AC power disconnected'
        assert signals == [(12345, guard.signal.SIGTERM)]
    else:
        assert result.value.code == 0 and not signals
    data = json.loads(report.read_text())
    assert len(data['samples']) == 2048
    assert data['samples_summary']['count'] == 2100
    assert data['samples_summary']['aggregate_rss_peak_mib'] == 512
    assert data['samples_summary']['minimum_host_available_mib'] == 4096
    assert max(row['rss_mib'] for row in data['samples']) == 100
    assert data['limits'] == {'memory.max': '2147483648', 'memory.swap.max': '0', 'memory.oom.group': '1'}
    assert data['stop_reason'] == ('AC power disconnected' if disconnect else None)
    assert data['events_before'] == data['events_after']
    assert data['ac_online_path'] == str(ac)


@pytest.mark.parametrize('deadline', ['0', '7441'])
def test_gpu_guard_rejects_out_of_range_deadline(monkeypatch, tmp_path, deadline):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'benchmarks/engine'))
    guard = importlib.import_module('gpu_assessment_guard')
    monkeypatch.setattr('sys.argv', ['guard', '--report', str(tmp_path/'unused.json'),
                                   '--seconds', deadline, '--', 'fake-child'])
    with pytest.raises(AssertionError):
        guard.main()
    assert not (tmp_path/'unused.json').exists()
