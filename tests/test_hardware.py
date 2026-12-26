"""Pure tests for device detection, the CUDA probe parsing, the compute policy and the diagnostic report."""
import json
import subprocess
from pathlib import Path

import pytest

from timelapse_maker import hardware
from timelapse_maker.hardware import Gpu, Probe, choose, detect_gpus, diagnose_report, probe_cuda

INTEL, NVIDIA, AMD = '0x8086', '0x10de', '0x1002'


def card(root, index, vendor, pci, driver, connectors=()):
    device = root / 'class' / 'drm' / f'card{index}' / 'device'
    device.mkdir(parents=True)
    (device / 'vendor').write_text(vendor + '\n')
    (device / 'device').write_text('0x1234\n')
    (device / 'uevent').write_text(f'DRIVER={driver}\nPCI_SLOT_NAME={pci}\n')
    for name, status in connectors:
        connector = root / 'class' / 'drm' / f'card{index}-{name}'
        connector.mkdir(parents=True)
        (connector / 'status').write_text(status + '\n')


def fake_nvml(table):
    return lambda pci: table.get(pci)


QUADRO = {'name': 'Quadro RTX 3000', 'vram_total': 6 << 30, 'vram_free': 5 << 30, 'driver': '620.70', 'compute': (7, 5)}


def test_intel_only(tmp_path):
    card(tmp_path, 0, INTEL, '0000:00:02.0', 'i915', [('eDP-1', 'connected')])
    (gpu,) = detect_gpus(tmp_path, nvml=fake_nvml({}))
    assert (gpu.vendor, gpu.driver, gpu.drives_display, gpu.compute) == ('intel', 'i915', True, None)


def test_hybrid_laptop_display_on_intel(tmp_path):
    card(tmp_path, 0, INTEL, '0000:00:02.0', 'i915', [('eDP-1', 'connected'), ('HDMI-A-1', 'disconnected')])
    card(tmp_path, 1, NVIDIA, '0000:01:00.0', 'nvidia')
    (tmp_path / 'class' / 'drm' / 'renderD128').mkdir()  # not a card
    gpus = detect_gpus(tmp_path, nvml=fake_nvml({'0000:01:00.0': QUADRO}))
    intel, nvidia = gpus
    assert intel.drives_display and nvidia.drives_display is False
    assert (nvidia.name, nvidia.driver, nvidia.compute, nvidia.vram_free) == ('Quadro RTX 3000', '620.70', (7, 5), 5 << 30)


def test_desktop_nvidia_drives_display_and_nvml_missing(tmp_path):
    card(tmp_path, 0, NVIDIA, '0000:01:00.0', 'nouveau', [('DP-1', 'connected')])
    (gpu,) = detect_gpus(tmp_path, nvml=fake_nvml({}))
    assert gpu.drives_display and gpu.driver == 'nouveau' and gpu.compute is None and gpu.name == 'NVIDIA graphics'


def test_amd_only_and_two_nvidia(tmp_path):
    card(tmp_path, 0, AMD, '0000:03:00.0', 'amdgpu', [('DP-1', 'connected')])
    assert detect_gpus(tmp_path, nvml=fake_nvml({}))[0].vendor == 'amd'
    other = tmp_path / 'two'
    card(other, 0, NVIDIA, '0000:01:00.0', 'nvidia', [('DP-1', 'connected')])
    card(other, 1, NVIDIA, '0000:02:00.0', 'nvidia')
    gpus = detect_gpus(other, nvml=fake_nvml({'0000:01:00.0': {'name': 'RTX 4090', 'compute': (8, 9)},
                                               '0000:02:00.0': {'name': 'RTX 3060', 'compute': (8, 6)}}))
    assert [g.name for g in gpus] == ['RTX 4090', 'RTX 3060']


def test_non_pci_framebuffer_skipped(tmp_path):
    (tmp_path / 'class' / 'drm' / 'card0' / 'device').mkdir(parents=True)  # simpledrm: no vendor file
    assert detect_gpus(tmp_path, nvml=fake_nvml({})) == ()


# probe_cuda: the child is faked; only the parent's interpretation is tested.

@pytest.fixture
def module(tmp_path, monkeypatch):
    (tmp_path / 'timelapse-cuda.so').write_bytes(b'')
    (tmp_path / 'timelapse-kernels.ptx').write_text('//\n.version 9.2\n.target sm_75\n')
    monkeypatch.setenv('TIMELAPSE_GPU_DIR', str(tmp_path))
    return tmp_path


def runner(stdout='', returncode=0, stderr='', raises=None):
    def run(command, **kwargs):
        assert kwargs['timeout'] and command[-1].endswith('timelapse-cuda.so')
        if raises:
            raise raises
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)
    return run


def ok_output(driver=13050, compute=(7, 5)):
    return json.dumps({'driver': driver, 'count': 1, 'name': 'Quadro RTX 3000', 'compute': list(compute)}) + '\n'


def test_probe_ok(module):
    probe = probe_cuda(runner=runner(ok_output()))
    assert probe.ok and 'Quadro RTX 3000 (compute 7.5' in probe.reason


def test_probe_timeout(module):
    probe = probe_cuda(timeout=2, runner=runner(raises=subprocess.TimeoutExpired('x', 2)))
    assert not probe.ok and 'did not finish within 2 s' in probe.reason


def test_probe_crash_and_failure(module):
    assert 'crashed (signal 11)' in probe_cuda(runner=runner(returncode=-11)).reason
    failed = probe_cuda(runner=runner('{"error": "cuInit returned CUDA error 100"}\n', returncode=1))
    assert not failed.ok and 'CUDA error 100' in failed.reason
    garbage = probe_cuda(runner=runner('', returncode=1, stderr='Traceback\nOSError: libcuda.so.1: cannot open\n'))
    assert not garbage.ok and 'libcuda.so.1' in garbage.reason


def test_probe_driver_too_old_and_old_card(module):
    old = probe_cuda(runner=runner(ok_output(driver=12020)))
    assert not old.ok and 'supports CUDA 12.2' in old.reason and 'needs CUDA 13.2' in old.reason
    pascal = probe_cuda(runner=runner(ok_output(compute=(6, 1))))
    assert not pascal.ok and 'compute 6.1' in pascal.reason and '7.5 or newer' in pascal.reason


def test_probe_no_device_and_missing_module(module, monkeypatch, tmp_path):
    assert probe_cuda(runner=runner('{"driver": 13050, "count": 0}\n')).reason == 'No CUDA device found'
    (module / 'timelapse-kernels.ptx').unlink()
    assert 'timelapse-kernels.ptx is missing' in probe_cuda(runner=runner(raises=AssertionError)).reason
    monkeypatch.setenv('TIMELAPSE_GPU_DIR', str(tmp_path / 'absent'))
    assert probe_cuda(runner=runner(raises=AssertionError)) == Probe(False, 'CUDA module is not installed')


# choose

def gpu(vendor, name, display, compute=None):
    return Gpu(vendor, name, '0000:00:00.0', None, None, None, compute, display)


LAPTOP = (gpu('intel', 'Intel graphics', True), gpu('nvidia', 'Quadro RTX 3000', False, (7, 5)))
READY = Probe(True, 'CUDA module loaded')


def test_tested_laptop_uses_cuda():
    policy = choose(LAPTOP, READY, contained=True)
    assert (policy.compute, policy.present, policy.support) == ('cuda', 'Intel graphics', 'Tested')


def test_uncontained_falls_back_unless_allowed():
    policy = choose(LAPTOP, READY, contained=False)
    assert policy.compute == 'cpu' and any('memory safety limit' in r for r in policy.reasons)
    assert choose(LAPTOP, READY, contained=False, allow_uncontained=True).compute == 'cuda'


def test_failed_probe_explains():
    policy = choose(LAPTOP, Probe(False, 'NVIDIA driver too old'), contained=True)
    assert policy.compute == 'cpu' and 'NVIDIA driver too old → using CPU' in policy.reasons


def test_preferences():
    assert choose(LAPTOP, READY, contained=True, preference='cpu').compute == 'cpu'
    refused = choose((LAPTOP[0],), READY, contained=True, preference='cuda')
    assert refused.compute == 'cpu' and 'cannot be used' in refused.reasons[0]
    assert 'No NVIDIA GPU found → using CPU' in refused.reasons and refused.support == 'Expected to work'


def test_other_nvidia_and_old_nvidia():
    desktop = (gpu('nvidia', 'RTX 4090', True, (8, 9)),)
    assert choose(desktop, READY, contained=True).support == 'Expected to work'
    assert choose((gpu('nvidia', 'GTX 750', True, (5, 0)),), READY, contained=True).support == 'Untested'


def test_amd_never_chosen():
    policy = choose((gpu('amd', 'AMD GPU 0x73bf', True),), READY, contained=True, preference='cuda')
    assert policy.compute == 'cpu' and policy.support == 'Untested'
    assert any('AMD/HIP processing is untested' in r for r in policy.reasons)


# report

def test_report_is_sanitized(monkeypatch, tmp_path):
    home = tmp_path / 'home' / 'alice'
    dumps = home / '.cache' / 'timelapse-maker'
    dumps.mkdir(parents=True)
    (dumps / 'hang-dump.txt').write_text('--- main loop stalled 4.0 s\nold\n--- main loop stalled 3.1 s\n'
                                         f'  File "{home}/src/app.py", line 9\n')
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('XDG_CACHE_HOME', raising=False)
    for name in ('USER', 'LOGNAME'):
        monkeypatch.setenv(name, 'alice')
    policy = choose(LAPTOP, READY, contained=True)
    report = diagnose_report(LAPTOP, READY, policy, {'cgroup': f'{home}/x owned by alice'})
    assert 'alice' not in report and str(home) not in report
    assert 'cgroup: <path>' in report and 'File "app.py"' in report
    assert '~/x' not in report and '~/src/' not in report
    assert 'stalled 3.1 s' in report and 'old' not in report.split('Newest stall dump:')[1]
    assert 'Quadro RTX 3000' in report and 'Tested' in report and 'Timelapse Maker' in report


def test_report_truncates_dump(monkeypatch, tmp_path):
    (tmp_path / 'timelapse-maker').mkdir()
    (tmp_path / 'timelapse-maker' / 'hang-dump.txt').write_text('--- main loop stalled\n' + 'x' * 20000)
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    report = diagnose_report((), Probe(False, 'n/a'), choose((), Probe(False, 'n/a'), contained=False))
    assert '[truncated]' in report and report.count('x') < hardware.DUMP_LIMIT + 100 and 'none detected' in report


def test_cli_diagnose_prints_report(monkeypatch, capsys):
    from timelapse_maker import cli
    monkeypatch.setattr(hardware, 'detect_gpus', lambda: LAPTOP)
    monkeypatch.setattr(hardware, 'cuda_probe', lambda: READY)
    monkeypatch.setenv('TIMELAPSE_HW_DECODE', '/dev/dri/renderD128')
    hardware.decode_device.cache_clear()
    assert cli.main(['--diagnose']) == 0
    hardware.decode_device.cache_clear()
    out = capsys.readouterr().out
    assert 'Policy: compute on' in out and 'Quadro RTX 3000' in out and 'processing-backend preference' in out
    assert 'Preview decode: /dev/dri/renderD128 (VA-API)' in out or 'Preview decode: CPU' in out
