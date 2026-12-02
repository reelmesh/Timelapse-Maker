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
