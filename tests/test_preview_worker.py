"""Bounded reusable cache workers; never run OOM or memory-stop probes."""
from dataclasses import replace
import os
from pathlib import Path
import struct
import subprocess
import time

import pytest

from timelapse_maker.engine import find_sequences
from timelapse_maker.native import playback_cache_command
from timelapse_maker.runner import FFmpegRunner, PreviewWorkerRunner
from timelapse_maker.deflicker import HEADER, GAIN, with_exposure
from test_native import native_binary


@pytest.fixture(params=['cpu', 'gpu'])
def backend(request, monkeypatch, native_binary):
    value = 'cpu' if request.param == 'cpu' else os.environ.get('PTM_TEST_GPU')
    if not value: pytest.skip('requires explicit GPU hardware testing')
    monkeypatch.setenv('TIMELAPSE_MEMORY_MIB', '2048')
    monkeypatch.setenv('TIMELAPSE_GPU_DIR', os.environ.get('TIMELAPSE_GPU_DIR', str(Path(native_binary).parent)))
    return value


@pytest.fixture
def source(tmp_path):
    image = pytest.importorskip('PIL.Image')
    folder = tmp_path/'source'; folder.mkdir()
    for index in range(49):
        image.new('RGB', (64, 48), (index*7, 50, 130)).save(folder/f'A{index:02}.png')
    return find_sequences(folder)[0]


def command(sequence, path, backend, curve=None):
    result = playback_cache_command(sequence, path, 1)
    result[result.index('--backend')+1] = backend
    return with_exposure(result, curve) if curve else result


def test_windows_reuse_worker_and_match_fresh_output(backend, source, tmp_path):
    runner = PreviewWorkerRunner(backend); pids = []; logs = []
    curve = tmp_path/'curve.ptm'
    curve.write_bytes(HEADER.pack(b'PTMEXPO1', 24, GAIN.size)+b''.join(GAIN.pack((i%3-1)*.25) for i in range(24)))
    try:
        for start, count in [(0, 12), (12, 13), (0, 12)]:
            window = replace(source, first_number=start, frames=source.frames[start:start+count])
            output = tmp_path/'reused.ptmcache'; ref = tmp_path/'fresh.ptmcache'
            args = command(window, output, backend, curve)
            assert runner.run(args, on_log=logs.append) == 0, logs
            assert runner.process.poll() is None
            pids.append(runner.process.pid)
            assert FFmpegRunner().run(command(window, ref, backend, curve)) == 0
            assert output.read_bytes() == ref.read_bytes()
        assert len(set(pids)) == 1
        if backend != 'cpu': assert 'gpu_context=reused' in ''.join(logs)
        assert not list(tmp_path.glob('.ptm-job-*'))
    finally: runner.close()
    assert runner.process.poll() is not None


@pytest.mark.parametrize('callback_error', [False, True])
def test_cancel_or_callback_failure_reaps_worker_before_cleanup(backend, source, tmp_path, callback_error):
    runner = PreviewWorkerRunner(backend)
    window = replace(source, frames=source.frames[:24]); output = tmp_path/'previous.ptmcache'
    output.write_bytes(b'previous')
    def progress(*_):
        if callback_error: raise RuntimeError('callback failure')
        runner.cancel()
    try:
        if callback_error:
            with pytest.raises(RuntimeError, match='callback failure'):
                runner.run(command(window, output, backend), on_progress=progress)
        else:
            assert runner.run(command(window, output, backend), on_progress=progress) != 0
        assert runner.process.poll() is not None
        assert output.read_bytes() == b'previous'
        assert not list(tmp_path.glob('.ptm-job-*'))
    finally: runner.close()


def test_idle_cancel_and_configuration_failure(backend, source, tmp_path):
    window = replace(source, frames=source.frames[:1])
    for changed in (False, True):
        runner = PreviewWorkerRunner(backend); output = tmp_path/'result.ptmcache'
        try:
            assert runner.run(command(window, output, backend)) == 0
            before = output.read_bytes()
            if changed:
                args = command(window, output, backend)
                args[args.index('--vram-mib')+1] = '512'
                with pytest.raises(ValueError, match='configuration changed'): runner.run(args)
                assert output.read_bytes() == before
            else:
                begin = time.monotonic(); runner.close()
                assert time.monotonic()-begin < 3
            assert runner.process.poll() is not None
        finally: runner.close()


def test_failure_exits_and_geometry_replaces_context(backend, source, tmp_path):
    image = pytest.importorskip('PIL.Image'); runner = PreviewWorkerRunner(backend)
    window = replace(source, frames=source.frames[:1]); logs=[]
    output = tmp_path/'result.ptmcache'
    try:
        assert runner.run(command(window, output, backend), on_log=logs.append) == 0
        image.new('RGB', (48, 64), (70, 80, 90)).save(window.frames[0])
        assert runner.run(command(window, output, backend), on_log=logs.append) == 0
        if backend != 'cpu': assert ''.join(logs).count('gpu_context=created') == 2
        before=output.read_bytes(); window.frames[0].write_bytes(b'corrupt fixture')
        assert runner.run(command(window, output, backend)) != 0
        assert runner.process.poll() is not None and output.read_bytes() == before
        assert not list(tmp_path.glob('.ptm-job-*'))
    finally: runner.close()


@pytest.mark.parametrize('payload', [struct.pack('<I',65537), struct.pack('<I',8)+b'bad',
                                     struct.pack('<I',4)+b'bad!', struct.pack('<I',1)+b'\0'])
def test_protocol_rejects_oversize_truncation_and_empty_argument(native_binary, payload):
    startup=[str(native_binary),'--preview-worker','--ptm-native=1','--backend','cpu',
             '--memory-mib','2048','--vram-mib','1024','--gpu-dir',str(Path(native_binary).parent)]
    result=subprocess.run(startup,input=payload,capture_output=True,timeout=5)
    assert result.returncode != 0
    assert b'worker_ready=1' in result.stdout and result.stderr


def test_session_owns_worker_across_eviction_and_closes_it(backend, source, tmp_path, monkeypatch):
    from timelapse_maker import playback
    runner=PreviewWorkerRunner(backend)
    monkeypatch.setattr(playback,'CACHE_MAX_BYTES',2*(playback.HEADER.size+24*64*48*3))
    monkeypatch.setattr('timelapse_maker.runner.playback_runner', lambda: PreviewWorkerRunner(backend))
    session=playback.prepare_playback(source,tmp_path/'cache',runner)
    pid=runner.process.pid
    try:
        for index in [0,24,48,0,24]:
            assert len(session.read(index))==64*48*3
            assert session._worker.process.pid==pid
        previous=session._worker.process
        assert len(session.read(12))==64*48*3
        if session._worker.process is not previous: assert previous.poll() is not None
        assert len(session._chunks)<=2
    finally: session.close()
    assert runner.process.poll() is not None
    assert not list((tmp_path/'cache/playback').glob('session-*'))


@pytest.mark.parametrize('flag,value', [('--frames','25'),('--preview-cache','0'),('--memory-mib','1024')])
def test_native_worker_rejects_unbounded_or_changed_requests(native_binary, source, tmp_path, flag, value):
    args=command(replace(source,frames=source.frames[:1]),tmp_path/'existing.ptmcache','cpu')
    args[args.index('--memory-mib')+1]='2048'
    args[args.index(flag)+1]=value
    output=tmp_path/'existing.ptmcache';output.write_bytes(b'previous')
    payload=b''.join(os.fsencode(a)+b'\0' for a in args[1:])
    startup=[str(native_binary),'--preview-worker','--ptm-native=1','--backend','cpu',
             '--memory-mib','2048','--vram-mib','1024','--gpu-dir',args[args.index('--gpu-dir')+1]]
    result=subprocess.run(startup,input=struct.pack('<I',len(payload))+payload,capture_output=True,timeout=5)
    assert result.returncode != 0 and b'worker_result=1' in result.stdout
    assert output.read_bytes()==b'previous'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_flatpak_refuses_gpu_worker_and_cleans_job(native_binary, source, tmp_path, monkeypatch):
    monkeypatch.setattr('timelapse_maker.runner.os.path.exists', lambda _: True)
    monkeypatch.setattr(Path, 'read_text', lambda *_a, **_kw: '0::/missing-ptm-test-scope')
    runner=PreviewWorkerRunner('cuda');output=tmp_path/'previous.ptmcache';output.write_bytes(b'previous')
    with pytest.raises(ValueError,match='not available in this Flatpak'):
        runner.run(command(replace(source,frames=source.frames[:1]),output,'cuda'))
    assert runner.process is None and output.read_bytes()==b'previous'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_worker_closes_on_clean_input_eof(native_binary):
    startup=[str(native_binary),'--preview-worker','--ptm-native=1','--backend','cpu',
             '--memory-mib','2048','--vram-mib','1024','--gpu-dir',str(Path(native_binary).parent)]
    result=subprocess.run(startup,input=b'',capture_output=True,timeout=5)
    assert result.returncode==0 and result.stdout==b'worker_ready=1\n'


def test_worker_rejects_overlapping_requests(backend, source, tmp_path):
    runner=PreviewWorkerRunner(backend);window=replace(source,frames=source.frames[:1])
    args=command(window,tmp_path/'one.ptmcache',backend);calls=[]
    def progress(*_):
        with pytest.raises(ValueError,match='already has a request'): runner.run(args)
        calls.append(True)
    try:
        assert runner.run(args,on_progress=progress)==0
        assert calls
    finally: runner.close()


def test_unexpected_handshake_reaps_worker(native_binary, source, tmp_path):
    import sys
    fake=tmp_path/'incompatible-worker'
    fake.write_text(f'#!{sys.executable}\nimport sys\nsys.stderr.buffer.write(b"bad\\xff\\n");sys.stderr.flush()\nprint("worker_ready=2",flush=True)\nsys.stdin.read()\n')
    fake.chmod(0o700)
    runner=PreviewWorkerRunner('cpu');args=command(replace(source,frames=source.frames[:1]),tmp_path/'result.ptmcache','cpu')
    args[0]=str(fake);begin=time.monotonic()
    with pytest.raises(ValueError,match='failed to start'):runner.run(args)
    assert runner.process.poll() is not None and time.monotonic()-begin<3
    assert not list(tmp_path.glob('.ptm-job-*'))
