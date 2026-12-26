"""Device-independent resource policy checks. No media or GPU workloads."""
import os

import pytest

from timelapse_maker import hardware, preferences, resources, runner
from timelapse_maker.resources import GIB, MIB, Memory, budgets, profile
from test_preferences import MemorySettings


RAM = Memory(32 * GIB, 24 * GIB, 0, 10 * GIB, None, 0, True)
GPU = hardware.Gpu('nvidia', 'Synthetic NVIDIA', '0000:01:00.0', 8 * GIB, 3 * GIB, None, (8, 6), False)


@pytest.mark.parametrize('name,threads,background,lower_priority', [
    ('balanced', 6, True, False), ('max', 8, True, False),
    ('low-power', 2, False, True), ('interactive', 4, True, False),
    ('rendering', 8, False, False), ('custom', 8, True, False),
])
def test_six_profiles_only_narrow_hardware_limits(name, threads, background, lower_priority):
    settings = {'resource-profile': name}
    active = profile(settings, cpus=12)
    assert (active.threads, active.background, active.lower_priority) == (threads, background, lower_priority)
    assert profile(settings, cpus=1).threads == 1
    assert budgets(RAM, active).worker_mib <= budgets(RAM).worker_mib
    assert budgets(RAM, active).frame_cache <= budgets(RAM).frame_cache
    assert budgets(RAM, active).reserve == budgets(RAM).reserve


def test_balanced_default_and_automatic_on_battery(monkeypatch):
    old = MemorySettings({'show-canvas-overlay': True})
    before = preferences.read_preferences(old)
    assert profile(before['values'], battery=True).name == 'balanced'
    assert profile({'resource-profile': 'auto'}, battery=False).name == 'balanced'
    assert profile({'resource-profile': 'auto'}, battery=True).name == 'low-power'
    monkeypatch.setattr(resources, 'on_battery', lambda: True)
    assert resources.background_reason({}) == 'battery'
    assert resources.background_reason({'render-on-battery': True}) is None
    for mode in ('auto', 'low-power', 'rendering'):
        assert resources.background_reason({'resource-profile': mode, 'render-on-battery': True}) == 'profile'
    with pytest.raises(RuntimeError, match='outdated'):
        preferences.update_preferences({'resource-profile': 'custom'}, settings=old)
    assert preferences.read_preferences(old) == before


@pytest.mark.parametrize('key,value', [
    ('resource-profile', 'unbounded'), ('worker-threads', True), ('worker-threads', 9),
    ('worker-memory-mib', 4095), ('worker-memory-mib', -1), ('worker-vram-mib', -1),
    ('worker-vram-mib', 1048577), ('worker-priority', 'realtime'), ('cache-idle-days', 3651),
    ('cache-roots', 'relative'), ('cache-roots', '/drive/../sensitive'),
])
def test_invalid_profile_patch_leaves_entire_store_unchanged(key, value):
    settings = MemorySettings()
    with pytest.raises(ValueError):
        preferences.update_preferences({'show-hardware-meters': False, key: value}, settings=settings)
    assert settings.values == preferences.DEFAULTS
    assert not settings.calls


def test_custom_caps_persist_and_respect_stricter_limits(tmp_path, monkeypatch):
    settings = MemorySettings()
    values = {'resource-profile': 'custom', 'worker-threads': 5, 'worker-priority': 'low',
              'worker-memory-mib': 4096, 'worker-vram-mib': 1024, 'processing-backend': 'cpu',
              'cache-roots': str(tmp_path), 'cache-idle-days': 30, 'render-on-battery': True}
    preferences.update_preferences(values, settings=settings)
    active = profile(preferences.read_preferences(settings)['values'], cpus=4)
    assert active.threads == 4 and active.lower_priority
    assert budgets(RAM, active).worker_mib == 4096
    assert budgets(RAM, active).frame_cache == GIB
    monkeypatch.delenv('TIMELAPSE_MEMORY_MIB', raising=False)
    monkeypatch.delenv('TIMELAPSE_VRAM_MIB', raising=False)
    assert hardware.worker_limits(active=active, state=RAM, gpus=[GPU]) == ('4096', '1024')
    low_vram = hardware.Gpu('nvidia', 'Busy', '', 2 * GIB, 512 * MIB, None, None, False)
    assert hardware.worker_limits(active=active, state=RAM, gpus=[low_vram])[1] == '1'
    monkeypatch.setenv('TIMELAPSE_MEMORY_MIB', '2048')
    monkeypatch.setenv('TIMELAPSE_VRAM_MIB', '768')
    assert hardware.worker_limits(active=active, state=RAM, gpus=[GPU]) == ('2048', '768')
    assert preferences.reset_preferences(settings)['values'] == preferences.DEFAULTS


def test_custom_ram_below_flatpak_limit_falls_back_without_raising_cap(monkeypatch):
    monkeypatch.setattr(hardware, 'read_memory', lambda: RAM)
    monkeypatch.setattr(hardware, 'detect_gpus', lambda: (GPU,))
    monkeypatch.setattr(hardware, 'cuda_probe', lambda: hardware.Probe(True, 'Synthetic probe'))
    monkeypatch.setattr(hardware.os.path, 'exists', lambda path: path == '/.flatpak-info')
    monkeypatch.delenv('TIMELAPSE_MEMORY_MIB', raising=False)
    for mode, expected in (('balanced', 'cuda'), ('custom', 'cpu')):
        active = profile({'resource-profile': mode, 'worker-memory-mib': 4096})
        _, limits, _, _, policy = hardware.current(active=active)
        assert policy.compute == expected
        if mode == 'custom':
            assert limits.worker_mib == 4096 and any('RAM cap' in line for line in policy.reasons)


@pytest.mark.parametrize('limit', ['', '0', '-1', '9', '02', 'all'])
def test_worker_environment_rejects_malformed_thread_caps(monkeypatch, limit):
    monkeypatch.setenv('TIMELAPSE_THREADS', limit)
    with pytest.raises(ValueError, match='TIMELAPSE_THREADS'):
        runner._worker_environment(['renderer', '--ptm-native=1'], profile({}))


def test_worker_environment_is_per_process_and_rejects_unavailable_devices(monkeypatch):
    native = ['renderer', '--ptm-native=1', '--backend']
    active = profile({'resource-profile': 'low-power'}, cpus=8)
    monkeypatch.delenv('TIMELAPSE_THREADS', raising=False)
    assert runner._worker_environment([*native, 'cpu'], active)['TIMELAPSE_THREADS'] == '2'
    assert 'TIMELAPSE_THREADS' not in os.environ
    monkeypatch.setenv('TIMELAPSE_THREADS', '1')
    assert runner._worker_environment([*native, 'cpu'], active)['TIMELAPSE_THREADS'] == '1'
    monkeypatch.setattr(hardware, 'gpu_allowed', lambda _: False)
    for backend in ('cuda', 'hip'):
        with pytest.raises(ValueError, match='Automatic or CPU'):
            runner._worker_environment([*native, backend], active)


def test_diagnostics_strip_external_paths_and_keep_device_nodes():
    text = hardware._sanitize('Preview decode: /dev/dri/renderD128\n'
                              'Error in "/run/media/Private Album/A001.png"\n'
                              'File "/opt/local/code/widget.py", line 7')
    assert 'Private Album' not in text and 'A001' not in text and '/opt/local' not in text
    assert '/dev/dri/renderD128' in text and 'widget.py' in text


def test_copy_check_declines_under_pressure(monkeypatch):
    monkeypatch.setattr(hardware, 'read_memory', lambda: Memory(32 * GIB, 24 * GIB, 20, None, None, None, False))
    with pytest.raises(ValueError, match='Memory is busy'):
        hardware.frame_copy_benchmark()
