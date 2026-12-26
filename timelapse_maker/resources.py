"""Resource budgets computed from the machine, not fixed (docs/EDIT_PERFORMANCE_PLAN.md §3.4).

Pure functions over /proc and the process's cgroup v2 files; every reader takes its root so tests feed synthetic trees.
"""
from dataclasses import dataclass
import os
from pathlib import Path

GIB = 1024**3
MIB = 1024**2
WORKER_FLOOR_MIB = 4096   # today's qualified native-worker budget (TIMELAPSE_MEMORY_MIB)
PRESSURE_LIMIT = 10.0     # PSI "some avg10" percent above which caches shrink and background work pauses
MAX_THREADS = 8           # largest admitted native stage (geometry and denoise)
PROFILE_LABELS = {
    'auto': 'Automatic',
    'balanced': 'Balanced',
    'max': 'Maximum performance',
    'low-power': 'Low power',
    'interactive': 'Interactive editing',
    'rendering': 'Rendering',
    'custom': 'Custom',
}
PROFILE_NOTES = {
    'auto': 'Balanced on mains power. Low power on battery.',
    'balanced': 'Keep one CPU thread free when possible and build finished frames while idle.',
    'max': 'Use all available processing threads within the worker and memory limits.',
    'low-power': 'Use up to two threads at lower priority, build proxies when viewed and pause background effects.',
    'interactive': 'Leave CPU capacity for the viewer and keep the full editing cache.',
    'rendering': 'Prioritize active exports. Pause background effects and reduce the editing cache.',
    'custom': 'Limit worker resources below the safety ceilings. Device, power and disk choices apply separately.',
}


@dataclass(frozen=True)
class ResourceProfile:
    name: str
    threads: int
    background: bool
    lower_priority: bool
    ram_mib: int = 0
    vram_mib: int = 0


def profile(values=None, *, battery=None, cpus=None) -> ResourceProfile:
    """Resolve the requested policy for a new worker. Zero custom caps inherit safe automatic limits."""
    if values is None:
        from .preferences import runtime_values
        values = runtime_values()
    name = values.get('resource-profile', 'balanced')
    if name == 'auto':
        name = 'low-power' if (on_battery() if battery is None else battery) else 'balanced'
    if name not in PROFILE_NOTES:
        raise ValueError('Unknown resource profile.')
    if cpus is None:
        try:
            cpus = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            cpus = os.cpu_count() or 1
    custom = name == 'custom'
    requested = {
        'balanced': min(6, cpus - 1),
        'interactive': min(4, cpus // 2),
        'low-power': 2,
        'custom': values.get('worker-threads', 0) or MAX_THREADS,
    }.get(name, MAX_THREADS)
    return ResourceProfile(
        name=name, threads=max(1, min(cpus, MAX_THREADS, requested)),
        background=name not in ('low-power', 'rendering'),
        lower_priority=name == 'low-power' or (custom and values.get('worker-priority') == 'low'),
        ram_mib=values.get('worker-memory-mib', 0) if custom else 0,
        vram_mib=values.get('worker-vram-mib', 0) if custom else 0,
    )


def worker_threads(active: ResourceProfile) -> int:
    limit = os.environ.get('TIMELAPSE_THREADS', str(MAX_THREADS))
    if len(limit) != 1 or limit not in '12345678':
        raise ValueError('TIMELAPSE_THREADS must be an integer from 1 to 8')
    return min(active.threads, int(limit))


def background_reason(values=None):
    """Gate speculative frames only. An explicit viewer or export request always takes priority."""
    if values is None:
        from .preferences import runtime_values
        values = runtime_values()
    battery = on_battery()
    if battery and not values.get('render-on-battery', False):
        return 'battery'
    return None if profile(values, battery=battery).background else 'profile'


@dataclass(frozen=True)
class Memory:
    total: int
    available: int
    pressure: float | None
    cgroup_max: int | None
    cgroup_high: int | None
    swap_max: int | None
    oom_group: bool

    @property
    def contained(self) -> bool:
        """The kernel containment native/memory.hpp require_gpu_memory_cgroup demands: a real memory.max, no swap,
        and the whole group killed together on OOM."""
        return bool(self.cgroup_max) and self.swap_max == 0 and self.oom_group


def _text(path):
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return None


def _limit(path):
    """A cgroup limit file in bytes; None for "max", a missing file or garbage."""
    text = (_text(path) or '').strip()
    return int(text) if text.isdigit() else None


def _cgroup_dir(proc, cgroup):
    for line in (_text(proc / 'self' / 'cgroup') or '').splitlines():
        if line.startswith('0::/'):   # cgroup v2 unified hierarchy; v1-only systems have no such line
            return cgroup / line[4:].strip()
    return None


def read_memory(proc: Path = Path('/proc'), cgroup: Path = Path('/sys/fs/cgroup')) -> Memory:
    """Live memory state; raises OSError only if /proc/meminfo is unreadable, every other field degrades to None."""
    fields = {}
    for line in (proc / 'meminfo').read_text().splitlines():
        name, _, value = line.partition(':')
        parts = value.split()
        if parts and parts[0].isdigit():
            fields[name] = int(parts[0]) * 1024   # meminfo reports kB
    if 'MemTotal' not in fields:
        raise OSError(f'no MemTotal in {proc / "meminfo"}')
    total = fields['MemTotal']
    pressure = None
    for line in (_text(proc / 'pressure' / 'memory') or '').splitlines():
        if line.startswith('some '):
            for item in line.split()[1:]:
                key, _, value = item.partition('=')
                if key == 'avg10':
                    try:
                        pressure = float(value)
                    except ValueError:
                        pass
    group = _cgroup_dir(proc, cgroup)
    limits = {name: _limit(group / f'memory.{name}') if group else None
              for name in ('max', 'high', 'swap.max', 'oom.group')}
    return Memory(total=total, available=fields.get('MemAvailable', 0), pressure=pressure,
                  cgroup_max=limits['max'], cgroup_high=limits['high'], swap_max=limits['swap.max'],
                  oom_group=limits['oom.group'] == 1)


@dataclass(frozen=True)
class Budgets:
    ceiling: int
    reserve: int
    frame_cache: int
    worker_mib: int
    contained: bool


def budgets(memory: Memory, profile: ResourceProfile | None = None) -> Budgets:
    ram, cap = memory.total, memory.cgroup_max
    ceiling = max(2 * GIB, min(c for c in (cap, ram // 2, ram - 6 * GIB) if c is not None))
    if cap:
        ceiling = min(ceiling, cap)   # the 2 GiB floor never exceeds a smaller kernel limit
    # The worker floor is the qualified 4 GiB. Contained: the native GPU guard requires memory.max <= the worker budget, so never plan below the kernel limit.
    worker_mib = max(WORKER_FLOOR_MIB, (cap if memory.contained else min(ceiling, cap or ceiling)) // MIB)
    # The frame cache lives in the GUI process, which shares a kernel limit with its workers: at most a quarter of it.
    frame_cache = min(ceiling // 2, cap // 4) if cap else ceiling // 2
    if profile is not None:
        if profile.ram_mib:
            worker_mib = min(worker_mib, profile.ram_mib)
            frame_cache = min(frame_cache, profile.ram_mib * MIB // 4)
        if profile.name in ('low-power', 'rendering'):
            frame_cache //= 2
    return Budgets(ceiling=ceiling, reserve=max(3 * GIB, ram // 10), frame_cache=frame_cache,
                   worker_mib=worker_mib, contained=memory.contained)


def admit(memory: Memory, estimate: int, budgets: Budgets) -> bool:
    return memory.available - estimate >= budgets.reserve


def finished_window_fits(memory: Memory, limits: Budgets, size: tuple[int, int] | None) -> bool:
    """Reserve the native non-temporal decode allowance, even for reduced viewer output."""
    width, height = size or (0, 0)
    estimate = max(512 * MIB, 64 * MIB + width * height * 64)
    return (estimate <= min(limits.ceiling, limits.worker_mib * MIB)
            and not under_pressure(memory) and admit(memory, estimate, limits))


def under_pressure(memory: Memory) -> bool:
    return memory.pressure is not None and memory.pressure > PRESSURE_LIMIT


def vram_usable(free: int, total: int) -> int:
    return max(0, free - max(512 * MIB, total // 10))


def disk_budgets(free: int, total: int, proxies_used: int = 0, renders_used: int = 0) -> tuple[int, int]:
    """(proxies, renders) ceilings in bytes; each cache's own bytes count as available to it."""
    keep = max(20 * GIB, total // 10) + 5 * GIB   # plus the existing 5 GiB export reserve
    return max(0, (free + proxies_used - keep) // 4), max(0, (free + renders_used - keep) // 2)


SCOPE_LIMIT = """# Written by Timelapse Maker (Preferences > Performance > GPU safety limit). Delete this file to remove it.
[Scope]
MemoryHigh=45%
MemoryMax=50%
MemorySwapMax=0
OOMPolicy=kill
"""


def scope_limit_path(app_id: str, home: Path | None = None) -> Path:
    """Flatpak's documented per-app scope drop-in (docs/FLATPAK_GPU.md), proportional to this machine's RAM."""
    return (home or Path.home()) / '.config/systemd/user' / f'app-flatpak-{app_id}-.scope.d' / '50-memory.conf'


def install_scope_limit(app_id: str, home: Path | None = None) -> Path:
    """Write the drop-in, never overwriting a different file (FileExistsError); the same content is a no-op."""
    path = scope_limit_path(app_id, home)
    try:
        if path.read_text() == SCOPE_LIMIT:
            return path
        raise FileExistsError(str(path))
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as stream:
        stream.write(SCOPE_LIMIT)
    return path


def on_battery(sys_root: Path = Path('/sys')) -> bool:
    """True when a mains supply exists and is offline while a battery is present (a laptop unplugged).
    Desktops (no battery) and unreadable sysfs count as mains power."""
    mains, battery = [], False
    try:
        supplies = list((sys_root / 'class/power_supply').iterdir())
    except OSError:
        return False
    for supply in supplies:
        try:
            kind = (supply / 'type').read_text().strip()
            if kind == 'Mains':
                mains.append((supply / 'online').read_text().strip() == '1')
            elif kind == 'Battery':
                battery = True
        except OSError:
            continue
    return battery and bool(mains) and not any(mains)
