"""VA-API preview decode policy: render node matching, decode_device and the still/playback command flag (no media)."""
from types import SimpleNamespace

import pytest

from timelapse_maker import hardware, native
from timelapse_maker.engine import Sequence
from timelapse_maker.hardware import decode_device, render_node
from timelapse_maker.native import playback_cache_command, still_preview_command

INTEL, NVIDIA, AMD = '0x8086', '0x10de', '0x1002'


def node(root, index, pci):
    device = root / 'class' / 'drm' / f'renderD{index}' / 'device'
    device.mkdir(parents=True)
    (device / 'uevent').write_text(f'DRIVER=x\nPCI_SLOT_NAME={pci}\n')


def test_render_node_matches_pci(tmp_path):
    node(tmp_path, 128, '0000:01:00.0')
    node(tmp_path, 129, '0000:00:02.0')
    assert render_node('0000:00:02.0', tmp_path) == '/dev/dri/renderD129'
    assert render_node('0000:00:02.1', tmp_path) is None


def gpu(vendor, pci, driver):
    return hardware.Gpu(vendor, 'g', pci, None, None, driver, None, None)


@pytest.fixture
def machine(monkeypatch):
    """Set the GPUs, render nodes and containment decode_device sees."""
    monkeypatch.delenv('TIMELAPSE_HW_DECODE', raising=False)
    decode_device.cache_clear()
    state = SimpleNamespace(gpus=(), nodes={}, contained=False)
    monkeypatch.setattr(hardware, 'detect_gpus', lambda **kw: state.gpus)
    monkeypatch.setattr(hardware, 'render_node', lambda pci: state.nodes.get(pci))
    monkeypatch.setattr(hardware, 'gpu_contained', lambda memory: state.contained)
    monkeypatch.setattr('timelapse_maker.resources.read_memory', lambda: None)
    yield state
    decode_device.cache_clear()


def test_intel_i915_uses_its_node(machine):
    machine.gpus = (gpu('nvidia', '0000:01:00.0', '620'), gpu('intel', '0000:00:02.0', 'i915'))
    machine.nodes = {'0000:01:00.0': '/dev/dri/renderD128', '0000:00:02.0': '/dev/dri/renderD129'}
    assert decode_device() == '/dev/dri/renderD129'


def test_cpu_preference_and_env_override(machine, monkeypatch):
    machine.gpus, machine.nodes = (gpu('intel', 'a', 'i915'),), {'a': '/dev/dri/renderD128'}
    assert decode_device('cpu') is None
    for value in ('0', ''):
        decode_device.cache_clear(); monkeypatch.setenv('TIMELAPSE_HW_DECODE', value)
        assert decode_device() is None
    decode_device.cache_clear(); monkeypatch.setenv('TIMELAPSE_HW_DECODE', '/dev/dri/renderD130')
    assert decode_device() == '/dev/dri/renderD130' and decode_device('cpu') is None


def test_xe_needs_containment(machine):
    machine.gpus, machine.nodes = (gpu('intel', 'a', 'xe'),), {'a': '/dev/dri/renderD128'}
    assert decode_device() is None
    decode_device.cache_clear(); machine.contained = True
    assert decode_device() == '/dev/dri/renderD128'


def test_no_intel_or_no_node(machine):
    machine.gpus = (gpu('amd', 'b', 'amdgpu'), gpu('nvidia', 'c', '620'))
    machine.nodes = {'b': '/dev/dri/renderD128', 'c': '/dev/dri/renderD129'}
    assert decode_device() is None
    decode_device.cache_clear(); machine.gpus = (gpu('intel', 'a', 'i915'),)
    assert decode_device() is None


def test_os_error_means_cpu(machine, monkeypatch):
    def broken(**kw):
        raise OSError('no sysfs')
    monkeypatch.setattr(hardware, 'detect_gpus', broken)
    assert decode_device() is None


@pytest.fixture
def renderer(tmp_path, monkeypatch):
    binary = tmp_path / 'renderer'
    binary.write_text(''); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    monkeypatch.setattr(native, 'runtime_values', lambda: {'processing-backend': 'auto'})
    seen = []
    monkeypatch.setattr(hardware, 'decode_device', lambda preference: seen.append(preference) or '/dev/dri/renderD128')
    return seen


def test_still_preview_adds_hw_decode_only_when_reduced(renderer, tmp_path):
    full = still_preview_command(tmp_path / 'a.jpg', tmp_path / 'a.png')
    assert '--hw-decode' not in full and renderer == []
    reduced = still_preview_command(tmp_path / 'a.jpg', tmp_path / 'a.png', decode_scale=4)
    at = reduced.index('--decode-scale')
    assert reduced[at:at + 4] == ['--decode-scale', '4', '--hw-decode', '/dev/dri/renderD128'] and renderer == ['auto']


def test_playback_cache_keeps_hw_decode(renderer, tmp_path):
    sequence = Sequence(tmp_path, 'P', '.JPG', 1, 4, tuple(tmp_path / f'P{i:04d}.JPG' for i in range(1, 4)))
    command = playback_cache_command(sequence, tmp_path / 'f.ptmcache', 64, indices=[0, 2], decode_scale=2)
    assert command[command.index('--hw-decode') + 1] == '/dev/dri/renderD128'
    assert '--preview-cache' in command and command[command.index('--frames') + 1] == '3'
