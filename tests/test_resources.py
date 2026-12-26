import pytest

from timelapse_maker.resources import (GIB, MIB, Budgets, Memory, admit, budgets, disk_budgets, read_memory,
                                       under_pressure, vram_usable)


def machine(tmp_path, ram_gib, available_gib=None, pressure='some avg10=1.50 avg60=0.80 avg300=0.10 total=12345',
            cgroup_line='0::/user.slice/app.scope', limits=None):
    """A synthetic /proc and /sys/fs/cgroup tree; returns their roots."""
    proc, cgroup = tmp_path / 'proc', tmp_path / 'cgroup'
    (proc / 'self').mkdir(parents=True)
    (proc / 'pressure').mkdir()
    available = ram_gib if available_gib is None else available_gib
    (proc / 'meminfo').write_text(f'MemTotal:       {ram_gib * GIB // 1024} kB\nMemFree:  1 kB\n'
                                  f'MemAvailable:   {int(available * GIB) // 1024} kB\n')
    if pressure is not None:
        (proc / 'pressure' / 'memory').write_text(pressure + '\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1\n')
    if cgroup_line is not None:
        (proc / 'self' / 'cgroup').write_text(cgroup_line + '\n')
    group = cgroup / 'user.slice' / 'app.scope'
    group.mkdir(parents=True)
    for name, value in (limits or {}).items():
        (group / f'memory.{name}').write_text(f'{value}\n')
    return proc, cgroup


CONTAINER = {'max': 2 * GIB, 'high': 'max', 'swap.max': 0, 'oom.group': 1}


@pytest.mark.parametrize('ram, limits, ceiling, reserve, worker_mib, contained', [
    (8, None, 2 * GIB, 3 * GIB, 4096, False),                         # min(4, 8 - 6 = 2) GiB
    (16, None, 8 * GIB, 3 * GIB, 8192, False),                        # min(8, 10)
    (32, None, 16 * GIB, 32 * GIB // 10, 16384, False),               # min(16, 26); the plan's table rounds to 15
    (64, None, 32 * GIB, 64 * GIB // 10, 32768, False),               # min(32, 58)
    (16, CONTAINER, 2 * GIB, 3 * GIB, 4096, True),                    # the 2 GiB container caps everything
])
def test_budgets_per_machine(tmp_path, ram, limits, ceiling, reserve, worker_mib, contained):
    memory = read_memory(*machine(tmp_path, ram, limits=limits))
    assert memory.total == ram * GIB
    # The GUI's frame cache shares the kernel limit with the workers: a quarter of it at most (512 MiB in 2 GiB).
    frame_cache = min(ceiling // 2, memory.cgroup_max // 4) if memory.cgroup_max else ceiling // 2
    assert budgets(memory) == Budgets(ceiling=ceiling, reserve=reserve, frame_cache=frame_cache,
                                      worker_mib=worker_mib, contained=contained)
    if contained: assert frame_cache == GIB // 2


def test_ceiling_never_exceeds_a_kernel_limit_below_the_floor(tmp_path):
    memory = read_memory(*machine(tmp_path, 64, limits={'max': GIB, 'swap.max': 0, 'oom.group': 1}))
    result = budgets(memory)
    assert result.ceiling == GIB and result.frame_cache == GIB // 4 and result.worker_mib == 4096


def test_container_limits_are_read(tmp_path):
    memory = read_memory(*machine(tmp_path, 16, limits={**CONTAINER, 'high': GIB}))
    assert (memory.cgroup_max, memory.cgroup_high, memory.swap_max, memory.oom_group) == (2 * GIB, GIB, 0, True)


@pytest.mark.parametrize('limits, cgroup_line', [
    ({**CONTAINER, 'swap.max': 'max'}, '0::/user.slice/app.scope'),   # swap allowed
    ({**CONTAINER, 'swap.max': GIB}, '0::/user.slice/app.scope'),
    ({**CONTAINER, 'oom.group': 0}, '0::/user.slice/app.scope'),
    ({**CONTAINER, 'max': 'max'}, '0::/user.slice/app.scope'),        # no ceiling
    ({'max': 2 * GIB, 'oom.group': 1}, '0::/user.slice/app.scope'),   # swap file missing
    (CONTAINER, '12:memory:/user.slice/app.scope'),                    # cgroup v1 only
    (CONTAINER, None),                                                 # /proc/self/cgroup unreadable
])
def test_not_contained(tmp_path, limits, cgroup_line):
    memory = read_memory(*machine(tmp_path, 16, limits=limits, cgroup_line=cgroup_line))
    assert not memory.contained and not budgets(memory).contained


def test_unreadable_cgroup_degrades_to_none(tmp_path):
    memory = read_memory(*machine(tmp_path, 16, cgroup_line=None))
    assert (memory.cgroup_max, memory.cgroup_high, memory.swap_max, memory.oom_group) == (None, None, None, False)


def test_meminfo_is_required(tmp_path):
    with pytest.raises(OSError):
        read_memory(tmp_path / 'nothing', tmp_path)
    proc, cgroup = machine(tmp_path, 16)
    (proc / 'meminfo').write_text('MemFree: 1 kB\n')
    with pytest.raises(OSError):
        read_memory(proc, cgroup)


def test_pressure(tmp_path):
    assert read_memory(*machine(tmp_path / 'a', 16)).pressure == 1.5
    assert read_memory(*machine(tmp_path / 'b', 16, pressure=None)).pressure is None
    assert read_memory(*machine(tmp_path / 'c', 16, pressure='some avg10=bad')).pressure is None
    high = read_memory(*machine(tmp_path / 'd', 16, pressure='some avg10=10.01 avg60=2.00 avg300=1.00 total=9'))
    assert high.pressure == 10.01 and under_pressure(high)
    assert not under_pressure(Memory(16 * GIB, 8 * GIB, 10.0, None, None, None, False))
    assert not under_pressure(Memory(16 * GIB, 8 * GIB, None, None, None, None, False))


def test_admission_leaves_the_reserve(tmp_path):
    memory = read_memory(*machine(tmp_path, 32, available_gib=10))
    plan = budgets(memory)
    assert plan.reserve == 32 * GIB // 10
    assert admit(memory, 10 * GIB - plan.reserve, plan)
    assert not admit(memory, 10 * GIB - plan.reserve + 1, plan)


def test_vram_usable():
    assert vram_usable(8 * GIB, 8 * GIB) == 8 * GIB - 8 * GIB // 10                              # 10 % of total
    assert vram_usable(3 * GIB, 4 * GIB) == 3 * GIB - 512 * MIB                                # 512 MiB floor
    assert vram_usable(256 * MIB, 4 * GIB) == 0


def test_disk_budgets():
    keep = 50 * GIB + 5 * GIB                                         # 10 % of 500 GiB beats 20 GiB, plus 5 GiB
    assert disk_budgets(200 * GIB, 500 * GIB) == ((200 * GIB - keep) // 4, (200 * GIB - keep) // 2)
    assert disk_budgets(200 * GIB, 500 * GIB, proxies_used=4 * GIB, renders_used=10 * GIB) == (
        (204 * GIB - keep) // 4, (210 * GIB - keep) // 2)             # each cache's own bytes count for it alone
    assert disk_budgets(30 * GIB, 100 * GIB) == (GIB + GIB // 4, 2 * GIB + GIB // 2)   # 20 GiB floor + 5
    assert disk_budgets(10 * GIB, 100 * GIB) == (0, 0)


def test_scope_limit_installs_once_and_never_overwrites(tmp_path):
    from timelapse_maker.resources import SCOPE_LIMIT, install_scope_limit, scope_limit_path
    path = install_scope_limit('org.example.App', tmp_path)
    assert path == scope_limit_path('org.example.App', tmp_path) and path.read_text() == SCOPE_LIMIT
    assert 'MemoryMax=50%' in SCOPE_LIMIT and 'MemorySwapMax=0' in SCOPE_LIMIT and 'OOMPolicy=kill' in SCOPE_LIMIT
    assert install_scope_limit('org.example.App', tmp_path) == path   # the same content is a no-op
    path.write_text('[Scope]\nMemoryMax=1G\n')
    import pytest
    with pytest.raises(FileExistsError):
        install_scope_limit('org.example.App', tmp_path)
    assert path.read_text() == '[Scope]\nMemoryMax=1G\n'            # a user's own file is never replaced


def test_contained_worker_budget_never_below_the_kernel_limit():
    from timelapse_maker.resources import GIB, MIB, Memory, budgets
    ten = Memory(total=10 * GIB, available=8 * GIB, pressure=0., cgroup_max=5 * GIB, cgroup_high=None,
                 swap_max=0, oom_group=True)
    assert budgets(ten).worker_mib * MIB >= ten.cgroup_max   # the native guard requires memory.max <= budget


@pytest.mark.parametrize('supplies, expected', [
    ({'AC': ('Mains', '1'), 'BAT0': ('Battery', None)}, False),   # laptop plugged in
    ({'AC': ('Mains', '0'), 'BAT0': ('Battery', None)}, True),    # laptop unplugged
    ({}, False),                                                   # desktop: no supplies
    ({'BAT0': ('Battery', None)}, False),                          # no mains entry: unknown, never pause
    ({'ucsi': ('USB', '0'), 'AC': ('Mains', '1'), 'BAT0': ('Battery', None)}, False),
])
def test_on_battery(tmp_path, supplies, expected):
    from timelapse_maker.resources import on_battery
    root = tmp_path / 'class/power_supply'; root.mkdir(parents=True)
    for name, (kind, online) in supplies.items():
        (root / name).mkdir(); (root / name / 'type').write_text(kind + '\n')
        if online is not None: (root / name / 'online').write_text(online + '\n')
    assert on_battery(tmp_path) is expected


def test_background_runner_lowers_priority_only_for_background_work(monkeypatch):
    from timelapse_maker import runner
    monkeypatch.setattr(runner.shutil, 'which', lambda name: f'/usr/bin/{name}')
    command = ['timelapse-render', '--ptm-native=1']
    assert runner._with_low_priority(command) == ['ionice', '-c', '2', '-n', '7', 'nice', '-n', '10', *command]
    monkeypatch.setattr(runner.shutil, 'which', lambda name: None)
    assert runner._with_low_priority(command) == command
    assert runner.BackgroundRunner.background and not runner.FFmpegRunner.background


def test_finished_windows_reserve_source_memory_and_respect_scope():
    from dataclasses import replace
    from timelapse_maker.resources import finished_window_fits

    memory = Memory(32*GIB, 24*GIB, 0, 2*GIB, None, 0, True)
    limits = budgets(memory)
    camera = (4592, 2584)
    assert finished_window_fits(memory, limits, camera)
    assert not finished_window_fits(memory, limits, (7680, 4320))
    short = replace(memory, available=limits.reserve + 600*MIB)
    assert finished_window_fits(short, limits, (640, 360))
    assert not finished_window_fits(short, limits, camera)
    assert not finished_window_fits(replace(memory, pressure=20), limits, camera)
