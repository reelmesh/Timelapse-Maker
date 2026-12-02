from timelapse_maker import monitoring


def test_cpu_usage_is_the_busy_share_between_two_readings(tmp_path, monkeypatch):
    stat = tmp_path / "stat"
    monkeypatch.setattr(monitoring, "_cpu_previous", None)
    stat.write_text("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 1 1 1\n")
    assert monitoring.get_cpu_usage(str(stat)) is None  # needs two samples
    stat.write_text("cpu  150 0 150 750 150 0 0 0 0 0\n")  # +100 busy, +200 total
    assert monitoring.get_cpu_usage(str(stat)) == 50.0
    assert monitoring.get_cpu_usage(str(stat)) is None  # no time passed


def test_memory_usage_uses_available_memory(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16000000 kB\nMemFree:  1000 kB\nMemAvailable:    4000000 kB\n")
    assert monitoring.get_memory_usage(str(meminfo)) == 75.0


def test_unreadable_sources_fall_back_without_raising(tmp_path):
    missing = str(tmp_path / "missing")
    value = monitoring.get_memory_usage(missing)
    assert value is None or 0 <= value <= 100


class _FakeNvml:
    def __init__(self, gpu=42):
        self.gpu = gpu

    def nvmlDeviceGetUtilizationRates(self, handle, rates):
        rates._obj.gpu = self.gpu
        return 0


def _reset_gpu(monkeypatch, tmp_path, now=1000.0):
    clock = [now]
    monkeypatch.setattr(monitoring, "_nvml", None)
    monkeypatch.setattr(monitoring, "_nvml_failed_at", None)
    monkeypatch.setattr(monitoring.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(monitoring, "_nvidia_smi_usage", lambda: None)
    monkeypatch.setattr(monitoring, "DRM_ROOT", str(tmp_path / "drm"))
    return clock



def test_nvml_is_loaded_once_and_reports_device_name(monkeypatch, tmp_path):
    _reset_gpu(monkeypatch, tmp_path)
    loads = []
    monkeypatch.setattr(monitoring, "_load_nvml", lambda: loads.append(1) or (_FakeNvml(42), object(), "Quadro RTX 3000"))
    assert monitoring.get_gpu_usage() == ("Quadro RTX 3000", 42.0)
    assert monitoring.get_gpu_usage() == ("Quadro RTX 3000", 42.0)
    assert len(loads) == 1


def test_nvml_failure_falls_back_and_retries_at_most_every_minute(monkeypatch, tmp_path):
    clock = _reset_gpu(monkeypatch, tmp_path)
    loads = []

    def failing_load():
        loads.append(1)
        raise OSError("no libnvidia-ml")

    monkeypatch.setattr(monitoring, "_load_nvml", failing_load)
    assert monitoring.get_gpu_usage() == (None, None)
    clock[0] += 59
    assert monitoring.get_gpu_usage() == (None, None)
    assert len(loads) == 1
    clock[0] += 2
    monitoring.get_gpu_usage()
    assert len(loads) == 2


def test_nvml_failure_uses_nvidia_smi_then_sysfs(monkeypatch, tmp_path):
    _reset_gpu(monkeypatch, tmp_path)
    monkeypatch.setattr(monitoring, "_load_nvml", lambda: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(monitoring, "_nvidia_smi_usage", lambda: ("NVIDIA", 7.0))
    assert monitoring.get_gpu_usage() == ("NVIDIA", 7.0)
    monkeypatch.setattr(monitoring, "_nvidia_smi_usage", lambda: None)
    device = tmp_path / "drm" / "card1" / "device"
    device.mkdir(parents=True)
    (device / "gpu_busy_percent").write_text("63\n")
    (device / "vendor").write_text("0x1002\n")
    assert monitoring.get_gpu_usage() == ("AMD", 63.0)


def test_sysfs_vendor_labels_and_unreadable_cards(tmp_path):
    root = tmp_path / "drm"
    bad = root / "card0" / "device"
    bad.mkdir(parents=True)
    (bad / "gpu_busy_percent").write_text("not a number")
    good = root / "card1" / "device"
    good.mkdir(parents=True)
    (good / "gpu_busy_percent").write_text("5")
    assert monitoring._sysfs_usage(str(root)) == ("card1", 5.0)  # unknown vendor -> card name
    (good / "vendor").write_text("0x8086")
    assert monitoring._sysfs_usage(str(root)) == ("Intel", 5.0)
    assert monitoring._sysfs_usage(str(tmp_path / "missing")) is None


def test_failed_utilisation_drops_the_handle_and_waits_before_reinit(monkeypatch, tmp_path):
    clock = _reset_gpu(monkeypatch, tmp_path)
    loads = []
    monkeypatch.setattr(monitoring, "_load_nvml", lambda: loads.append(1) or (_FakeNvml(42), object(), "GPU0"))
    assert monitoring.get_gpu_usage() == ("GPU0", 42.0)
    monitoring._nvml[0].nvmlDeviceGetUtilizationRates = lambda handle, rates: 15  # NVML_ERROR_GPU_IS_LOST
    assert monitoring.get_gpu_usage() == (None, None) and monitoring._nvml is None
    assert monitoring.get_gpu_usage() == (None, None) and len(loads) == 1  # throttled
    clock[0] += 61
    assert monitoring.get_gpu_usage() == ("GPU0", 42.0) and len(loads) == 2
