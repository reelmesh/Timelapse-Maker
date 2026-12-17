"""Resource budgets computed from the machine, not fixed (docs/EDIT_PERFORMANCE_PLAN.md §3.4).

Pure functions over /proc and the process's cgroup v2 files; every reader takes its root so tests feed synthetic trees.
"""
from dataclasses import dataclass
from pathlib import Path

GIB = 1024**3
MIB = 1024**2
WORKER_FLOOR_MIB = 4096   # today's qualified native-worker budget (TIMELAPSE_MEMORY_MIB)
PRESSURE_LIMIT = 10.0     # PSI "some avg10" percent above which caches shrink and background work pauses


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


def budgets(memory: Memory) -> Budgets:
    ram, cap = memory.total, memory.cgroup_max
    ceiling = max(2 * GIB, min(c for c in (cap, ram // 2, ram - 6 * GIB) if c is not None))
    if cap:
        ceiling = min(ceiling, cap)   # the 2 GiB floor never exceeds a smaller kernel limit
    # The worker floor is the qualified 4 GiB. Contained: the native GPU guard requires memory.max <= the worker budget, so never plan below the kernel limit.
    worker_mib = max(WORKER_FLOOR_MIB, (cap if memory.contained else min(ceiling, cap or ceiling)) // MIB)
    # The frame cache lives in the GUI process, which shares a kernel limit with its workers: at most a quarter of it.
    frame_cache = min(ceiling // 2, cap // 4) if cap else ceiling // 2
    return Budgets(ceiling=ceiling, reserve=max(3 * GIB, ram // 10), frame_cache=frame_cache,
                   worker_mib=worker_mib, contained=memory.contained)


def admit(memory: Memory, estimate: int, budgets: Budgets) -> bool:
    return memory.available - estimate >= budgets.reserve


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
