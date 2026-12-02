from __future__ import annotations

import subprocess
import threading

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


def get_gpu_usage() -> tuple[str, float] | tuple[None, None]:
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
        return None, None
