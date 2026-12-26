"""Shared still-preview worker, exercised with a fake renderer that speaks the worker protocol."""
import os
import sys
import time

import pytest

from timelapse_maker import runner
from timelapse_maker.runner import PreviewWorkerRunner, StillRunner, close_still_worker

FAKE = '''#!{python}
import os, struct, sys, time
args = sys.argv[1:]
worker = '--preview-worker' in args

def render(argv):
    if os.path.basename(argv[argv.index('--input') + 1]) == 'fail.jpg':
        return 3
    if os.path.basename(argv[argv.index('--input') + 1]) == 'slow.jpg':
        time.sleep(30)
    with open(argv[argv.index('--output') + 1], 'w') as output:
        output.write(f"{{os.getpid()}} {{'worker' if worker else 'oneshot'}}")
    return 0

if not worker:
    code = render(args)
    sys.stderr.write('source_size=10x10\\n')
    sys.exit(code)
if os.environ.get('FAKE_WORKER_BROKEN'):
    print('worker_ready=0', flush=True)
    sys.exit(1)
print('worker_ready=1', flush=True)
while True:
    header = sys.stdin.buffer.read(4)
    if len(header) < 4:
        break
    argv = [os.fsdecode(part) for part in sys.stdin.buffer.read(struct.unpack('<I', header)[0]).split(b'\\0')[:-1]]
    code = render(argv)
    late = os.path.basename(argv[argv.index('--input') + 1]) == 'late.jpg'
    if late:
        print(f'worker_result={{code}}', flush=True)
        time.sleep(0.3)
    sys.stderr.write(f'source_size=10x10\\nworker_log_end={{code}}\\n')
    sys.stderr.flush()
    if not late:
        print(f'worker_result={{code}}', flush=True)
    if code:
        sys.exit(code)
'''


@pytest.fixture
def renderer(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, '_with_memory_scope', lambda command: command)
    monkeypatch.delenv('TIMELAPSE_STILL_WORKER', raising=False)
    monkeypatch.delenv('FAKE_WORKER_BROKEN', raising=False)
    script = tmp_path / 'fake-renderer'
    script.write_text(FAKE.format(python=sys.executable))
    script.chmod(0o700)
    close_still_worker()
    yield script
    close_still_worker()


def still(renderer, tmp_path, name='a', *extra, memory='512'):
    output = tmp_path / f'{name}.png'
    return [str(renderer), '--ptm-native=1', '--input', str(tmp_path / f'{name}.jpg'), '--output', str(output),
            '--temporary', str(tmp_path / f'.ptm-job-{name}' / 'part.png'), '--backend', 'cpu',
            '--memory-mib', memory, '--vram-mib', '0', '--gpu-dir', str(tmp_path), '--frames', '1',
            '--still-preview', '1', *extra], output


def render(command):
    logs = []
    code = StillRunner().run(command[0], on_log=logs.append)
    pid, kind = command[1].read_text().split() if command[1].exists() else (None, None)
    return code, pid, kind, '\n'.join(logs)


def test_stills_reuse_one_worker(renderer, tmp_path):
    first = render(still(renderer, tmp_path, 'a'))
    second = render(still(renderer, tmp_path, 'b'))
    assert first[:1] == second[:1] == (0,)
    assert first[2] == second[2] == 'worker' and first[1] == second[1]
    assert 'source_size=10x10' in second[3] and 'worker_log_end' not in second[3]
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_late_stderr_still_reaches_on_log(renderer, tmp_path):
    code, _, kind, logs = render(still(renderer, tmp_path, 'late'))
    assert (code, kind) == (0, 'worker') and 'source_size=10x10' in logs


def test_cancel_before_run_starts_nothing(renderer, tmp_path):
    request = StillRunner(); request.cancel()
    command, output = still(renderer, tmp_path)
    assert request.run(command) == -15
    assert not output.exists() and runner._still_worker is None


def test_cancel_keeps_shared_worker(renderer, tmp_path):
    request = StillRunner()
    command, _ = still(renderer, tmp_path, 'a')
    assert request.run(command) == 0
    worker = runner._still_worker.process
    request.cancel()
    assert worker.poll() is None
    assert render(still(renderer, tmp_path, 'b'))[1] == str(worker.pid)


def test_cancel_stops_a_superseded_still_promptly(renderer, tmp_path):
    import threading
    pid = render(still(renderer, tmp_path, 'a'))[1]
    request, (command, output), codes = StillRunner(), still(renderer, tmp_path, 'slow'), []
    thread = threading.Thread(target=lambda: codes.append(request.run(command)))
    thread.start()
    while runner._still_request is not request:
        time.sleep(0.01)
    started = time.monotonic()
    request.cancel()
    thread.join(10)
    assert not thread.is_alive() and time.monotonic() - started < 5
    assert codes[0] != 0 and not output.exists() and runner._still_worker is None   # no one-shot retry either
    assert render(still(renderer, tmp_path, 'b'))[1] != pid


def test_failed_result_starts_fresh_worker(renderer, tmp_path):
    pid = render(still(renderer, tmp_path, 'a'))[1]
    code, _, _, logs = render(still(renderer, tmp_path, 'fail'))
    assert code == 3 and runner._still_worker is None
    assert render(still(renderer, tmp_path, 'b'))[1] != pid


def test_configuration_change_restarts_worker(renderer, tmp_path):
    first = render(still(renderer, tmp_path, 'a'))
    second = render(still(renderer, tmp_path, 'b', memory='1024'))
    assert second[0] == 0 and second[2] == 'worker' and second[1] != first[1]


@pytest.mark.parametrize('flag,value', [('--pan-frame', '0'), ('--output-region', '0,0,8,8')])
def test_refused_flags_render_one_shot(renderer, tmp_path, flag, value):
    code, _, kind, logs = render(still(renderer, tmp_path, 'a', flag, value))
    assert (code, kind) == (0, 'oneshot') and 'source_size=10x10' in logs
    assert runner._still_worker is None


def test_resource_profile_change_restarts_still_worker(renderer, tmp_path, monkeypatch):
    from timelapse_maker.resources import profile
    values = {'resource-profile': 'balanced'}
    monkeypatch.setattr(runner, 'profile', lambda: profile(values, cpus=8))
    first = render(still(renderer, tmp_path, 'a'))
    values['resource-profile'] = 'low-power'
    second = render(still(renderer, tmp_path, 'b'))
    assert second[0] == 0 and second[2] == 'worker' and second[1] != first[1]


def test_worker_start_failure_falls_back(renderer, tmp_path, monkeypatch):
    monkeypatch.setenv('FAKE_WORKER_BROKEN', '1')
    code, _, kind, _ = render(still(renderer, tmp_path, 'a'))
    assert (code, kind) == (0, 'oneshot') and runner._still_worker is None


def test_idle_timeout_closes_worker(renderer, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'STILL_WORKER_IDLE_SECONDS', 0.2)
    assert render(still(renderer, tmp_path, 'a'))[0] == 0
    process = runner._still_worker.process
    deadline = time.monotonic() + 5
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert runner._still_worker is None and process.poll() is not None


def test_close_still_worker_is_idempotent(renderer, tmp_path):
    render(still(renderer, tmp_path, 'a'))
    process = runner._still_worker.process
    close_still_worker(); close_still_worker()
    assert runner._still_worker is None and process.poll() is not None


def test_environment_disables_worker(renderer, tmp_path, monkeypatch):
    monkeypatch.setenv('TIMELAPSE_STILL_WORKER', '0')
    code, _, kind, _ = render(still(renderer, tmp_path, 'a'))
    assert (code, kind) == (0, 'oneshot') and runner._still_worker is None


def test_preview_worker_accepts_only_single_frame_stills(renderer, tmp_path):
    command, _ = still(renderer, tmp_path)
    command[command.index('--frames') + 1] = '2'
    with pytest.raises(ValueError, match='still previews'):
        PreviewWorkerRunner('cpu').run(command)
