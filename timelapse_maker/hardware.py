"""Device detection, safe CUDA probing, the compute-device policy and the --diagnose report (EDIT_PERFORMANCE_PLAN §3.2, §3.5).

Policy: CPU → +iGPU → +NVIDIA. NVIDIA computes; the GPU that drives the display presents. Every reader takes its
root or callable so tests feed synthetic machines; nothing here touches GTK or allocates on a GPU.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import functools
import getpass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Callable

from .resources import MIB, budgets, profile, read_memory, vram_usable, worker_threads

_VENDORS = {'0x10de': 'nvidia', '0x8086': 'intel', '0x1002': 'amd'}
_LABELS = {'nvidia': 'NVIDIA', 'intel': 'Intel', 'amd': 'AMD', 'other': 'Other'}
DUMP_LIMIT = 8000  # characters of the newest stall dump kept in a report


@dataclass(frozen=True)
class Gpu:
    vendor: str                 # 'nvidia' | 'intel' | 'amd' | 'other'
    name: str
    pci: str                    # e.g. '0000:01:00.0'
    vram_total: int | None
    vram_free: int | None
    driver: str | None          # kernel driver, or the NVML driver version for NVIDIA
    compute: tuple[int, int] | None
    drives_display: bool | None


@dataclass(frozen=True)
class Probe:
    ok: bool
    reason: str


@dataclass(frozen=True)
class Policy:
    compute: str                # 'cuda' | 'cpu'
    present: str | None
    reasons: tuple[str, ...]
    support: str                # 'Tested' | 'Expected to work' | 'Untested'


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding='ascii', errors='replace').strip()
    except OSError:
        return None


class _NvmlMemory(ctypes.Structure):
    _fields_ = [('total', ctypes.c_ulonglong), ('free', ctypes.c_ulonglong), ('used', ctypes.c_ulonglong)]


def nvml_info(pci: str, library: str = 'libnvidia-ml.so.1') -> dict | None:
    """Name, VRAM, driver version and compute capability of the NVIDIA device at ``pci``; None when NVML fails.
    NVML reference-counts init/shutdown, so this does not disturb monitoring's long-lived handle."""
    try:
        lib = ctypes.CDLL(library)
    except OSError:
        return None
    if lib.nvmlInit_v2() != 0:
        return None
    try:
        handle = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByPciBusId_v2(pci.encode(), ctypes.byref(handle)) != 0:
            return None
        info: dict = {}
        name, driver = ctypes.create_string_buffer(96), ctypes.create_string_buffer(80)
        if lib.nvmlDeviceGetName(handle, name, 96) == 0:
            info['name'] = name.value.decode(errors='replace')
        memory = _NvmlMemory()
        if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory)) == 0:
            info['vram_total'], info['vram_free'] = memory.total, memory.free
        if lib.nvmlSystemGetDriverVersion(driver, 80) == 0:
            info['driver'] = driver.value.decode(errors='replace')
        major, minor = ctypes.c_int(), ctypes.c_int()
        if lib.nvmlDeviceGetCudaComputeCapability(handle, ctypes.byref(major), ctypes.byref(minor)) == 0:
            info['compute'] = (major.value, minor.value)
        return info
    finally:
        lib.nvmlShutdown()


def detect_gpus(sys_root: Path = Path('/sys'), nvml: Callable | None = None) -> tuple[Gpu, ...]:
    """PCI display devices from /sys/class/drm, enriched by NVML for NVIDIA. ``nvml(pci) -> dict | None``."""
    nvml = nvml_info if nvml is None else nvml
    drm = Path(sys_root) / 'class' / 'drm'
    found: dict[str, Gpu] = {}
    cards = [card for card in drm.glob('card*') if re.fullmatch(r'card\d+', card.name)]  # not card0-eDP-1 connectors
    for card in sorted(cards, key=lambda card: int(card.name[4:])):
        vendor_id = _read(card / 'device' / 'vendor')
        if vendor_id is None:
            continue  # simpledrm and other non-PCI framebuffers
        uevent = dict(line.partition('=')[::2] for line in (_read(card / 'device' / 'uevent') or '').splitlines())
        pci = uevent.get('PCI_SLOT_NAME') or card.name
        if pci in found:
            continue
        vendor = _VENDORS.get(vendor_id.lower(), 'other')
        statuses = [_read(status) for status in drm.glob(f'{card.name}-*/status')]
        info = (nvml(pci) or {}) if vendor == 'nvidia' else {}
        device_id = _read(card / 'device' / 'device') or '?'
        found[pci] = Gpu(vendor=vendor, name=info.get('name') or f'{_LABELS[vendor]} graphics', pci=pci,
                         vram_total=info.get('vram_total'), vram_free=info.get('vram_free'),
                         driver=info.get('driver') or uevent.get('DRIVER'), compute=info.get('compute'),
                         drives_display=None if None in statuses else 'connected' in statuses)
    return tuple(found.values())


def cuda_module_dir() -> Path | None:
    """Where the installed renderer finds timelapse-cuda.so, mirroring native.py's job setup."""
    if os.environ.get('TIMELAPSE_GPU_DIR'):
        return Path(os.environ['TIMELAPSE_GPU_DIR'])
    try:
        from .native import native_executable
        executable = native_executable()
    except (ImportError, ValueError):
        return None
    if executable is None:
        return None
    prefix = executable.parent.parent
    return next((d for d in (executable.parent, prefix / 'lib' / 'timelapse-maker', prefix / 'lib64' / 'timelapse-maker')
                 if (d / 'timelapse-cuda.so').is_file()), None)


def _ptx_needs(directory: Path) -> tuple[tuple[int, int] | None, int | None]:
    """(CUDA version the PTX needs, sm target) across the installed PTX files."""
    cuda, target = None, None
    for name in ('timelapse-kernels.ptx', 'timelapse-spatial.ptx'):
        try:
            with open(directory / name, encoding='ascii', errors='replace') as handle:
                head = handle.read(8192)
        except OSError:
            continue
        version = re.search(r'^\.version\s+(\d+)\.(\d+)', head, re.M)
        if version and int(version[1]) >= 7:
            # PTX ISA 7.x/8.x/9.x ship with CUDA 11/12/13 at the same minor: a lower bound, never a false refusal.
            cuda = max(cuda or (0, 0), (int(version[1]) + 4, int(version[2])))
        sm = re.search(r'^\.target\s+sm_(\d+)', head, re.M)
        if sm:
            target = max(target or 0, int(sm[1]))
    return cuda, target


# Runs in a child: a broken driver may crash or hang here without taking the app with it. No context, no allocation.
_PROBE = r'''
import ctypes, json, sys
try:
    cuda = ctypes.CDLL("libcuda.so.1")
    def check(code, call):
        if code:
            raise RuntimeError(f"{call} returned CUDA error {code}")
    check(cuda.cuInit(0), "cuInit")
    version, count, device = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
    check(cuda.cuDriverGetVersion(ctypes.byref(version)), "cuDriverGetVersion")
    check(cuda.cuDeviceGetCount(ctypes.byref(count)), "cuDeviceGetCount")
    out = {"driver": version.value, "count": count.value}
    if count.value:
        check(cuda.cuDeviceGet(ctypes.byref(device), 0), "cuDeviceGet")
        name, major, minor = ctypes.create_string_buffer(96), ctypes.c_int(), ctypes.c_int()
        check(cuda.cuDeviceGetName(name, 96, device), "cuDeviceGetName")
        check(cuda.cuDeviceGetAttribute(ctypes.byref(major), 75, device), "cuDeviceGetAttribute")
        check(cuda.cuDeviceGetAttribute(ctypes.byref(minor), 76, device), "cuDeviceGetAttribute")
        out.update(name=name.value.decode(errors="replace"), compute=[major.value, minor.value])
    ctypes.CDLL(sys.argv[1], mode=ctypes.RTLD_LOCAL)  # the module's own libraries resolve
    print(json.dumps(out))
except Exception as error:
    print(json.dumps({"error": str(error)}))
    sys.exit(1)
'''


def probe_cuda(timeout: float = 15.0, runner=subprocess.run) -> Probe:
    directory = cuda_module_dir()
    if directory is None or not (directory / 'timelapse-cuda.so').is_file():
        return Probe(False, 'CUDA module is not installed')
    if not (directory / 'timelapse-kernels.ptx').is_file():
        return Probe(False, 'CUDA module is incomplete: timelapse-kernels.ptx is missing')
    try:
        result = runner([sys.executable, '-I', '-c', _PROBE, str(directory / 'timelapse-cuda.so')],
                        capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Probe(False, f'CUDA check did not finish within {timeout:g} s; the NVIDIA driver may be unresponsive')
    except OSError as error:
        return Probe(False, f'CUDA check could not start: {error}')
    if result.returncode < 0:
        return Probe(False, f'CUDA check crashed (signal {-result.returncode}); the NVIDIA driver may be broken')
    try:
        out = json.loads((result.stdout or '').strip().splitlines()[-1])
    except (ValueError, IndexError):
        stderr = (result.stderr or '').strip().splitlines()
        out = {'error': stderr[-1] if stderr else f'exit status {result.returncode}'}
    if result.returncode or 'error' in out:
        return Probe(False, f"CUDA check failed: {out.get('error', f'exit status {result.returncode}')}")
    if not out.get('count'):
        return Probe(False, 'No CUDA device found')
    driver = (out['driver'] // 1000, out['driver'] % 1000 // 10)
    name, compute = out.get('name', 'NVIDIA GPU'), tuple(out.get('compute') or (0, 0))
    needs, target = _ptx_needs(directory)
    if needs and driver < needs:
        return Probe(False, f'NVIDIA driver supports CUDA {driver[0]}.{driver[1]}; the CUDA module needs CUDA '
                            f'{needs[0]}.{needs[1]} or newer, so update the NVIDIA driver')
    if target and compute < divmod(target, 10):
        return Probe(False, f'{name} has compute {compute[0]}.{compute[1]}; the CUDA module needs '
                            f'{target // 10}.{target % 10} or newer')
    return Probe(True, f'CUDA module loaded on {name} (compute {compute[0]}.{compute[1]}, driver CUDA {driver[0]}.{driver[1]})')


@functools.cache
def cuda_probe() -> Probe:
    """probe_cuda() once per process."""
    return probe_cuda()


def choose(gpus, cuda: Probe, *, contained: bool, allow_uncontained: bool = False, preference: str = 'auto') -> Policy:
    nvidia = next((g for g in gpus if g.vendor == 'nvidia'), None)
    display = next((g for g in gpus if g.drives_display), None)
    reasons = []
    if any(g.vendor == 'amd' for g in gpus):
        reasons.append('AMD GPU found; AMD/HIP processing is untested and not used')
    if preference == 'cpu':
        compute = 'cpu'
        reasons.append('CPU processing selected in Preferences')
    elif preference == 'hip':
        compute = 'cpu'
        reasons.append('The viewer uses CPU. AMD HIP export is untested and requires a separate module.')
    elif nvidia is None:
        compute = 'cpu'
        reasons.append('No NVIDIA GPU found → using CPU')
    elif not cuda.ok:
        compute = 'cpu'
        reasons.append(f'{cuda.reason} → using CPU')
    elif not (contained or allow_uncontained):
        compute = 'cpu'
        reasons.append('GPU memory safety limit not in force → using CPU')
    else:
        compute = 'cuda'
        reasons.append(f'{nvidia.name} computes with CUDA')
    if preference == 'cuda' and compute == 'cpu':
        reasons.insert(0, 'NVIDIA CUDA was selected in Preferences but cannot be used')
    if display:
        reasons.append(f'{display.name} drives the display and presents frames')
    tested = (nvidia is not None and 'RTX 3000' in nvidia.name and nvidia.compute == (7, 5)
              and display is not None and display.vendor == 'intel')
    if tested:
        support = 'Tested'
    elif compute == 'cuda':
        support = 'Expected to work' if (nvidia.compute or (0, 0)) >= (5, 2) else 'Untested'
    else:
        support = 'Untested' if display is not None and display.vendor == 'amd' else 'Expected to work'
    return Policy(compute=compute, present=display.name if display else None, reasons=tuple(reasons), support=support)


def _stall_dump(limit: int = DUMP_LIMIT) -> str | None:
    """The newest section of app.py's hang-dump.txt (SIGUSR1 and stall-watchdog stacks), truncated."""
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache')
    path = cache / 'timelapse-maker' / 'hang-dump.txt'
    try:
        with open(path, 'rb') as handle:
            handle.seek(max(0, path.stat().st_size - 256 * 1024))
            text = handle.read().decode(errors='replace')
    except OSError:
        return None
    start = text.rfind('--- main loop stalled')
    text = text[start if start >= 0 else max(0, text.rfind('--- pid')):].strip()
    if not text:
        return None
    return text if len(text) <= limit else text[:limit] + '\n[truncated]'


def _size(value: int | None) -> str:
    return 'unknown' if value is None else f'{value / 1024**3:.1f} GiB'


def diagnose_report(gpus, cuda: Probe, policy: Policy, extra: dict | None = None) -> str:
    from . import VERSION
    meminfo = {}
    for line in (_read(Path('/proc/meminfo')) or '').splitlines():
        key, _, rest = line.partition(':')
        if rest.split():
            meminfo[key] = int(rest.split()[0]) * 1024
    cpu = next((line.partition(':')[2].strip() for line in (_read(Path('/proc/cpuinfo')) or '').splitlines()
                if line.startswith('model name')), 'unknown')
    lines = [f'Timelapse Maker {VERSION}', f'Kernel: {os.uname().release}',
             f'Flatpak: {"yes" if os.path.exists("/.flatpak-info") else "no"}',
             f'CPU: {cpu}, {os.cpu_count()} threads ({len(os.sched_getaffinity(0))} usable)',
             f"RAM: {_size(meminfo.get('MemTotal'))} total, {_size(meminfo.get('MemAvailable'))} available"]
    if extra:
        lines += ['', 'Memory limits and budgets:'] + [f'  {key}: {value}' for key, value in extra.items()]
    try:
        active = profile()
        memory = read_memory()
        details = profile_summary(memory, budgets(memory, active), gpus, policy)
        lines += ['', 'Resource profile:'] + [f'  {key}: {value}' for key, value in details.items()]
    except (OSError, ValueError, RuntimeError):
        lines += ['', 'Resource profile unavailable']
    lines += ['', 'GPUs:']
    for g in gpus or ():
        lines.append(f'  {g.name} [{g.vendor}] at {g.pci}: driver {g.driver or "unknown"}, '
                     f'compute {".".join(map(str, g.compute)) if g.compute else "n/a"}, '
                     f'VRAM {_size(g.vram_free)} free of {_size(g.vram_total)}, '
                     f'display {"yes" if g.drives_display else "unknown" if g.drives_display is None else "no"}')
    if not gpus:
        lines.append('  none detected')
    lines += ['', f'CUDA probe: {"ok" if cuda.ok else "unavailable"}: {cuda.reason}',
              '', f'Policy: compute on {policy.compute}, present on {policy.present or "unknown"} ({policy.support})']
    lines += [f'  {reason}' for reason in policy.reasons]
    dump = _stall_dump()
    lines += ['', 'Newest stall dump:', dump or '  none']
    return _sanitize('\n'.join(lines) + '\n')


def _sanitize(text: str) -> str:
    home = str(Path.home())
    if len(home) > 1:
        text = text.replace(home, '~')
    try:
        user = getpass.getuser()
    except Exception:  # no passwd entry and no USER/LOGNAME in some containers
        user = ''
    if user:
        text = re.sub(rf'\b{re.escape(user)}\b', '<user>', text)
    # Keep diagnostic device nodes and Python module names, never a camera filename,
    # removable-disk label or custom cache directory from a worker error or stack dump.
    text = re.sub(r'File "(?:~?/)[^"\n]*/([^/"\n]+\.py)"', r'File "\1"', text)
    return re.sub(r'(?<![\w/])~?/(?!dev/dri/renderD\d+\b)[^\n"\']+', '<path>', text)


def gpu_contained(memory) -> bool:
    """Whether GPU work runs under a kernel memory limit: the Flatpak app scope's own, or outside Flatpak the
    systemd-run scope the runner wraps each GPU worker in (runner._with_memory_scope)."""
    return memory.contained or (not os.path.exists('/.flatpak-info') and bool(shutil.which('systemd-run')))


def current(preference: str = 'auto', *, active=None):
    """(memory, budgets, gpus, probe, policy) for this machine now; probes once per process (seconds at most)."""
    memory = read_memory()
    active = profile() if active is None else active
    limits = budgets(memory, active)
    gpus, probe = detect_gpus(), cuda_probe()
    contained = gpu_contained(memory)
    # A Flatpak GPU job must admit the enclosing kernel cap. A lower custom cap
    # never silently grows to permit GPU work.
    worker_mib = int(worker_limits(active=active, state=memory, gpus=gpus)[0])
    blocked = (memory.contained and os.path.exists('/.flatpak-info')
               and memory.cgroup_max > worker_mib * MIB)
    policy = choose(gpus, probe, contained=contained and not blocked, preference=preference)
    if blocked:
        policy = Policy(policy.compute, policy.present,
                        ('The worker RAM cap is below the GPU memory containment limit.', *policy.reasons),
                        policy.support)
    return memory, limits, gpus, probe, policy


def gpu_allowed(preference: str = 'auto') -> bool:
    """CUDA may be used for ``preference``: an NVIDIA card passed the probe and GPU work is memory-contained.
    Cached per process; a newly installed limit takes effect at the next start, as it does in the kernel."""
    if preference in {'cpu', 'hip'}:
        return False
    return _gpu_allowed(preference, profile())


@functools.lru_cache(maxsize=16)
def _gpu_allowed(preference, active):
    try:
        return current(preference, active=active)[4].compute == 'cuda'
    except OSError:
        return False


def render_node(pci: str, sys_root: Path = Path('/sys')) -> str | None:
    """/dev/dri/renderDNNN of the GPU at ``pci``, or None."""
    for node in sorted((Path(sys_root) / 'class' / 'drm').glob('renderD*')):
        if f'PCI_SLOT_NAME={pci}' in (_read(node / 'device' / 'uevent') or '').splitlines():
            return f'/dev/dri/{node.name}'
    return None


@functools.lru_cache(maxsize=4)
def decode_device(preference: str = 'auto') -> str | None:
    """VA-API render node for reduced-size preview JPEG decodes, or None for the CPU. Intel only (qualified);
    the renderer still falls back to the CPU itself when VA-API fails. TIMELAPSE_HW_DECODE overrides (0 = off)."""
    if preference == 'cpu':
        return None
    if 'TIMELAPSE_HW_DECODE' in os.environ:
        return None if os.environ['TIMELAPSE_HW_DECODE'] in {'', '0'} else os.environ['TIMELAPSE_HW_DECODE']
    try:
        for gpu in detect_gpus(nvml=lambda pci: None):
            node = render_node(gpu.pci) if gpu.vendor == 'intel' else None
            if node is None:
                continue
            if gpu.driver == 'xe':  # xe/TTM buffers may escape the memory cgroup on older kernels; i915 shmem does not
                from .resources import read_memory
                if not gpu_contained(read_memory()):
                    return None
            return node
    except OSError:
        pass
    return None


def worker_limits(*, active=None, state=None, gpus=None) -> tuple[str, str]:
    """--memory-mib and --vram-mib for a native worker: environment overrides (qualification), else this machine's
    computed ceilings (plan §3.4). VRAM is what is free now less max(512 MiB, 10 %), as other apps share the card."""
    active = profile() if active is None else active
    memory = os.environ.get('TIMELAPSE_MEMORY_MIB')
    if memory is None:
        try: memory = str(budgets(state or read_memory(), active).worker_mib)
        except OSError: memory = '4096'
    if active.ram_mib:
        memory = str(min(int(memory), active.ram_mib))
    vram = os.environ.get('TIMELAPSE_VRAM_MIB')
    if vram is None:
        gpus = detect_gpus() if gpus is None else gpus
        nvidia = next((g for g in gpus if g.vendor == 'nvidia' and g.vram_free is not None and g.vram_total), None)
        vram = str(max(1, vram_usable(nvidia.vram_free, nvidia.vram_total) // MIB)) if nvidia else '1024'
    if active.vram_mib:
        vram = str(min(int(vram), active.vram_mib))
    return memory, vram


def validate_worker_backend(command):
    """Reject explicit incompatible acceleration before a native worker touches any media."""
    if '--ptm-native=1' not in command or '--backend' not in command:
        return
    backend = command[command.index('--backend') + 1]
    if backend == 'cuda' and not gpu_allowed('cuda'):
        raise ValueError('NVIDIA CUDA is unavailable under the current driver or memory limits. '
                         'Choose Automatic or CPU in Preferences.')
    if backend == 'hip':
        path = Path(command[command.index('--gpu-dir') + 1]) if '--gpu-dir' in command else None
        if not path or not (path / 'timelapse-hip.so').is_file() or not any(g.vendor == 'amd' for g in detect_gpus()):
            raise ValueError('AMD HIP requires an AMD device and the HIP module. Choose Automatic or CPU.')


def profile_summary(memory, limits, gpus, policy):
    """Hardware roles remain independent. Driver presence is not a successful encode."""
    from .preferences import runtime_values
    from .resources import PROFILE_LABELS
    values = runtime_values()
    active = profile(values)
    ram, vram = worker_limits(active=active, state=memory, gpus=gpus)
    preference = os.environ.get('TIMELAPSE_BACKEND', values.get('processing-backend', 'auto'))
    decode = decode_device(preference)
    encoder = 'Software'
    if any(g.vendor == 'nvidia' for g in gpus):
        try:
            ctypes.CDLL('libnvidia-encode.so.1', mode=ctypes.RTLD_LOCAL)
            encoder = 'NVENC driver found. Each hardware export requires its own preflight.'
        except OSError:
            encoder = 'Software. NVENC driver unavailable.'
    return {
        'Profile': PROFILE_LABELS[active.name],
        'Threads per stage': worker_threads(active),
        'Worker RAM': f'{ram} MiB',
        'Worker VRAM': f'{vram} MiB' if any(g.vram_total for g in gpus) else 'Dedicated VRAM unavailable',
        'Frame cache': _size(limits.frame_cache),
        'Priority': ('Lower' if shutil.which('nice') else 'Lower priority unavailable') if active.lower_priority else 'Normal',
        'Background effects': 'Idle only' if active.background else 'Paused by profile',
        'Preview decode': 'Intel VA-API candidate, CPU fallback' if decode else 'CPU',
        'Effects': policy.compute.upper(),
        'Display': policy.present or 'Unknown',
        'Encoding': encoder,
    }


def frame_copy_benchmark():
    """Time a bounded synthetic 1080p RGB copy. It measures neither decoding nor display latency."""
    from .resources import admit, under_pressure
    size = 1920 * 1080 * 3
    memory = read_memory()
    if under_pressure(memory) or not admit(memory, 2 * size, budgets(memory, profile())):
        raise ValueError('Memory is busy. Try again when more memory is available.')
    source, target = b'\x53' * size, memoryview(bytearray(size))
    target[:] = source
    samples = []
    for _ in range(21):
        start = time.perf_counter_ns()
        target[:] = source
        samples.append(time.perf_counter_ns() - start)
    samples.sort()
    return {'median_ms': samples[10] / 1e6, 'p95_ms': samples[19] / 1e6}
