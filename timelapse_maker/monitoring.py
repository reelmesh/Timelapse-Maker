from __future__ import annotations

import subprocess


def get_cpu_usage() -> float | None:
    try:
        import psutil

        return float(psutil.cpu_percent(interval=None))
    except Exception:
        return None


def get_memory_usage() -> float | None:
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

