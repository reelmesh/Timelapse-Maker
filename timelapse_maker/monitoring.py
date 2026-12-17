from __future__ import annotations

import atexit
import ctypes
import glob
import os
import subprocess
import threading
import time

# The Flatpak runtime has no psutil, so Linux readings come from /proc; psutil stays as a fallback.
PROC_STAT = "/proc/stat"
PROC_MEMINFO = "/proc/meminfo"
_cpu_lock = threading.Lock()
_cpu_previous: tuple[int, int] | None = None


def _cpu_times(path: str = PROC_STAT) -> tuple[int, int]:
    """(busy, total) jiffies from the aggregate cpu line."""
    with open(path, encoding="ascii") as handle:
        fields = handle.readline().split()
    if not fields or fields[0] != "cpu":
        raise ValueError("Unexpected /proc/stat format")
    values = [int(value) for value in fields[1:9]]  # user nice system idle iowait irq softirq steal
    idle = values[3] + values[4]
    return sum(values) - idle, sum(values)


def get_cpu_usage(path: str = PROC_STAT) -> float | None:
    """Percent busy since the previous call; None on the first call or when unavailable."""
    global _cpu_previous
    try:
        current = _cpu_times(path)
    except (OSError, ValueError, IndexError):
        try:
            import psutil

            return float(psutil.cpu_percent(interval=None))
        except Exception:
            return None
    with _cpu_lock:
        previous, _cpu_previous = _cpu_previous, current
    if previous is None or current[1] <= previous[1]:
        return None
    return max(0.0, min(100.0, 100.0 * (current[0] - previous[0]) / (current[1] - previous[1])))


def get_memory_usage(path: str = PROC_MEMINFO) -> float | None:
    """Percent of memory in use (total minus available)."""
    try:
        values = {}
        with open(path, encoding="ascii") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    values[key] = int(rest.split()[0])
        total, available = values["MemTotal"], values["MemAvailable"]
        if total <= 0:
            raise ValueError("MemTotal is zero")
        return 100.0 * (total - available) / total
    except (OSError, ValueError, KeyError, IndexError):
        try:
            import psutil

            return float(psutil.virtual_memory().percent)
        except Exception:
            return None


NVML_LIBRARY = "libnvidia-ml.so.1"
DRM_ROOT = "/sys/class/drm"
NVML_RETRY_SECONDS = 60.0
# Label only: sysfs gpu_busy_percent readings (AMD/Intel) are unqualified.
_DRM_VENDORS = {"0x1002": "AMD", "0x8086": "Intel"}
_nvml_lock = threading.Lock()
_nvml: tuple[object, object, str] | None = None  # (library, device handle, device name)
_nvml_failed_at: float | None = None


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


def _load_nvml(library: str | None = None) -> tuple[object, object, str]:
    """Initialise NVML and return (library, handle of device 0, device name); raises on failure."""
    lib = ctypes.CDLL(library or NVML_LIBRARY)
    if lib.nvmlInit_v2() != 0:
        raise OSError("nvmlInit_v2 failed")
    handle = ctypes.c_void_p()
    name = ctypes.create_string_buffer(96)
    if lib.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(handle)) != 0 or lib.nvmlDeviceGetName(handle, name, 96) != 0:
        lib.nvmlShutdown()
        raise OSError("NVML device 0 unavailable")
    atexit.register(lib.nvmlShutdown)
    return lib, handle, name.value.decode(errors="replace") or "NVIDIA"


def _nvml_usage() -> tuple[str, float] | None:
    """NVML works inside the Flatpak sandbox, where nvidia-smi is absent. Init once; retry failures at most every 60 s."""
    global _nvml, _nvml_failed_at
    with _nvml_lock:
        if _nvml is None:
            if _nvml_failed_at is not None and time.monotonic() - _nvml_failed_at < NVML_RETRY_SECONDS:
                return None
            try:
                _nvml = _load_nvml()
            except Exception:
                _nvml_failed_at = time.monotonic()
                return None
        lib, handle, name = _nvml
    try:
        rates = _NvmlUtilization()
        if lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(rates)) == 0:
            return name, float(rates.gpu)
    except Exception:
        pass
    with _nvml_lock:  # lost GPU or stale handle: drop it and re-initialise after the retry interval
        if _nvml is not None and _nvml[1] is handle:
            _nvml, _nvml_failed_at = None, time.monotonic()
    return None


def _nvidia_smi_usage() -> tuple[str, float] | None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
        return "NVIDIA", float(result.stdout.strip().splitlines()[0])
    except Exception:
        return None


def _sysfs_usage(root: str | None = None) -> tuple[str, float] | None:
    """First DRM card exposing gpu_busy_percent (amdgpu, some Intel kernels). Unqualified."""
    for busy in sorted(glob.glob(os.path.join(root or DRM_ROOT, "card*", "device", "gpu_busy_percent"))):
        try:
            with open(busy, encoding="ascii") as handle:
                value = float(handle.read().strip())
        except (OSError, ValueError):
            continue
        device = os.path.dirname(busy)
        try:
            with open(os.path.join(device, "vendor"), encoding="ascii") as handle:
                label = _DRM_VENDORS.get(handle.read().strip().lower())
        except OSError:
            label = None
        return label or os.path.basename(os.path.dirname(device)), value
    return None


def get_gpu_usage() -> tuple[str, float] | tuple[None, None]:
    """(device name, utilisation %) from NVML, nvidia-smi or sysfs, in that order; (None, None) when none works."""
    for probe in (_nvml_usage, _nvidia_smi_usage, _sysfs_usage):
        reading = probe()
        if reading is not None:
            return reading
    return None, None
