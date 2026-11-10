from pathlib import Path
from types import SimpleNamespace

import timelapse_maker.app as app
from timelapse_maker.app import MainWindow
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.project import Project


class Widget:
    def __init__(self, value=None):
        self.value = value
        self.sensitive = True

    def get_active(self):
        return bool(self.value)

    def set_active(self, value):
        self.value = value

    def get_active_id(self):
        return self.value

    def set_active_id(self, value):
        self.value = value

    def get_text(self):
        return str(self.value or "")

    def set_text(self, value):
        self.value = value

    def get_value(self):
        return float(self.value)

    def set_value(self, value):
        self.value = value

    def get_value_as_int(self):
        return int(self.value)

    def set_sensitive(self, value):
        self.sensitive = value

    def set_label(self, value):
        self.value = value

    def set_fraction(self, value):
        self.value = value


def settings_window() -> SimpleNamespace:
    return SimpleNamespace(
        codec_combo=Widget("h264_mp4"),
        scale_combo=Widget("original"),
        input_fps=Widget(24),
        output_fps=Widget(24),
        crf=Widget(23),
        custom_width=Widget(""),
        custom_height=Widget(""),
        basename_entry=Widget(""),
        crop_enabled=Widget(False),
        crop_x=Widget(0),
        crop_y=Widget(0),
        crop_width=Widget(""),
        crop_height=Widget(""),
        retime_enabled=Widget(False),
        retime_speed=Widget(1),
        retime_preset=Widget("linear"),
    )


def test_apply_render_settings_round_trips_every_field() -> None:
    window = settings_window()
    settings = RenderSettings(
        input_fps=12,
        output_fps=30,
        codec_id="h265_mp4",
        crf=18,
        scale="custom",
        custom_width=2048,
        custom_height=1152,
        output_basename="night sky",
        crop_enabled=True,
        crop_x=12,
        crop_y=34,
        crop_width=1600,
        crop_height=900,
        retime_enabled=True,
        retime_speed=0.5,
        retime_preset="ease_in_out",
    )

    MainWindow._apply_render_settings(window, settings)

    assert MainWindow._settings(window) == settings


def test_load_preset_applies_the_complete_settings_once(tmp_path: Path, monkeypatch) -> None:
    settings = RenderSettings(crop_enabled=True, crop_width=640, crop_height=360, retime_enabled=True, retime_speed=2)
    applied = []
    commits = []
    window = SimpleNamespace(
        preset_entry=Widget("Favorite"),
        history=SimpleNamespace(commit=commits.append),
        _project_from_ui=lambda: Project("in", "out"),
        _apply_project=applied.append,
        _toast=lambda _message: None,
    )
    monkeypatch.setattr(app, "find_preset", lambda _name: tmp_path / "Favorite.json")
    monkeypatch.setattr(app, "load_preset", lambda _path: settings)

    MainWindow._load_preset(window)

    assert len(commits) == 1
    assert applied == commits
    assert applied[0].settings == settings


def test_load_preset_reports_storage_errors(monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(preset_entry=Widget("Favorite"), _toast=messages.append)
    monkeypatch.setattr(app, "find_preset", lambda _name: (_ for _ in ()).throw(OSError("read only")))

    MainWindow._load_preset(window)

    assert messages == ["Could not load preset: read only"]


def test_save_as_failure_keeps_project_untitled(tmp_path: Path, monkeypatch) -> None:
    messages = []
    file = SimpleNamespace(get_path=lambda: str(tmp_path / "project.tlmaker"))
    dialog = SimpleNamespace(save_finish=lambda _result: file)
    window = SimpleNamespace(
        project_path=None,
        _project_from_ui=lambda: Project(),
        _toast=messages.append,
    )
    monkeypatch.setattr(app, "save_project", lambda *_args: (_ for _ in ()).throw(OSError("disk full")))

    MainWindow._project_saved(window, dialog, None)

    assert window.project_path is None
    assert messages == ["Could not save project: disk full"]


def test_render_selected_rejects_blank_output(tmp_path: Path) -> None:
    toasts = []
    window = SimpleNamespace(
        _rendering=False,
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        checks=[Widget(True)],
        output_entry=Widget("   "),
        _toast=toasts.append,
    )

    MainWindow._render_selected(window)

    assert toasts == ["Choose an output folder."]
    assert not window._rendering


def test_render_selected_starts_only_one_worker(tmp_path: Path, monkeypatch) -> None:
    starts = []

    class Thread:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def start(self):
            starts.append(self.kwargs)

    output = tmp_path / "out "
    window = SimpleNamespace(
        _rendering=False,
        _cancel_requested=False,
        _peak_cpu=None,
        _peak_mem=None,
        _peak_gpu=None,
        runner=None,
        render_button=Widget(),
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        checks=[Widget(True)],
        output_entry=Widget(str(output)),
        _settings=lambda: RenderSettings(),
        _render_worker=lambda *_: None,
        _toast=lambda _message: None,
    )
    monkeypatch.setattr(app.threading, "Thread", Thread)

    MainWindow._render_selected(window)
    MainWindow._render_selected(window)

    assert len(starts) == 1
    assert starts[0]["args"][1] == output
    assert window._rendering
    assert not window.render_button.sensitive


def test_render_selected_reports_output_expansion_errors(tmp_path: Path, monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(
        _rendering=False,
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        checks=[Widget(True)],
        output_entry=Widget("~/out"),
        _toast=messages.append,
    )
    monkeypatch.setattr(app.Path, "expanduser", lambda _path: (_ for _ in ()).throw(RuntimeError("unknown home")))

    MainWindow._render_selected(window)

    assert messages == ["Cannot start render: unknown home"]
    assert not window._rendering


def test_render_selected_unlocks_when_worker_thread_cannot_start(tmp_path: Path, monkeypatch) -> None:
    messages = []

    class Thread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            raise RuntimeError("can't start thread")

    window = SimpleNamespace(
        _rendering=False,
        _cancel_requested=False,
        _peak_cpu=None,
        _peak_mem=None,
        _peak_gpu=None,
        runner=None,
        render_button=Widget(),
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        checks=[Widget(True)],
        output_entry=Widget(str(tmp_path / "out")),
        _settings=lambda: RenderSettings(),
        _render_worker=lambda *_: None,
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message: MainWindow._render_finished(window, message)
    monkeypatch.setattr(app.threading, "Thread", Thread)

    MainWindow._render_selected(window)

    assert messages == ["Cannot start render: can't start thread"]
    assert not window._rendering
    assert window.runner is None
    assert window.render_button.sensitive


def test_cancel_keeps_render_locked_until_worker_finishes() -> None:
    runner = SimpleNamespace(cancelled=False)
    runner.cancel = lambda: setattr(runner, "cancelled", True)
    window = SimpleNamespace(_rendering=True, _cancel_requested=False, runner=runner, _toast=lambda _message: None)

    MainWindow._cancel(window)

    assert runner.cancelled
    assert window._cancel_requested
    assert window._rendering


def test_close_request_cancels_without_preventing_close() -> None:
    calls = []
    window = SimpleNamespace(_cancel=lambda: calls.append(True))

    result = MainWindow._close_requested(window)

    assert calls == [True]
    assert result is False


def test_render_worker_recovers_from_invalid_settings(tmp_path: Path, monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(
        _cancel_requested=False,
        _rendering=True,
        runner=SimpleNamespace(),
        render_button=Widget(),
        _append_log=lambda _message: False,
        _progress=lambda *_: False,
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message: MainWindow._render_finished(window, message)
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "ffmpeg_command", lambda *_: (_ for _ in ()).throw(ValueError("bad crop")))
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))

    MainWindow._render_worker(window, [sequence], tmp_path, RenderSettings())

    assert messages == ["Render failed: bad crop"]
    assert not window._rendering
    assert window.render_button.sensitive


def test_render_worker_reports_unexpected_failures(tmp_path: Path, monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(
        _cancel_requested=False,
        _rendering=True,
        runner=SimpleNamespace(),
        render_button=Widget(),
        _append_log=lambda _message: False,
        _progress=lambda *_: False,
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message: MainWindow._render_finished(window, message)
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "ffmpeg_command", lambda *_: (_ for _ in ()).throw(RuntimeError("worker crashed")))
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))

    MainWindow._render_worker(window, [sequence], tmp_path, RenderSettings())

    assert messages == ["Render failed: worker crashed"]
    assert not window._rendering


def test_preview_worker_reports_unexpected_setup_failures(tmp_path: Path, monkeypatch) -> None:
    failures = []
    ready = []
    window = SimpleNamespace(
        _preview_cache_root=lambda: tmp_path,
        _preview_failed=lambda message: failures.append(message),
        _preview_ready=lambda: ready.append(True),
    )
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "preview_spec", lambda *_: (_ for _ in ()).throw(RuntimeError("preview setup crashed")))
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))

    MainWindow._build_preview_worker(window, sequence, RenderSettings())

    assert failures == ["preview setup crashed"]
    assert ready == []


def test_preview_build_recovers_when_worker_thread_cannot_start(tmp_path: Path, monkeypatch) -> None:
    messages = []

    class Thread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            raise RuntimeError("can't start thread")

    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    window = SimpleNamespace(
        _building_preview=False,
        _preview_sequence=lambda: sequence,
        _settings=lambda: RenderSettings(),
        _preview_cache_root=lambda: tmp_path,
        _build_preview_worker=lambda *_: None,
        _toast=lambda message: messages.append(message) or False,
        _update_preview=lambda: None,
        preview_build_progress=Widget(),
        preview_label=Widget(),
    )
    window._preview_failed = lambda message: MainWindow._preview_failed(window, message)
    monkeypatch.setattr(app, "preview_spec", lambda *_: SimpleNamespace())
    monkeypatch.setattr(app, "preview_ready", lambda *_: False)
    monkeypatch.setattr(app.threading, "Thread", Thread)

    MainWindow._build_preview(window)

    assert messages == ["Preview build failed: can't start thread"]
    assert not window._building_preview
    assert window.preview_build_progress.value == 0


def test_preview_build_reports_invalid_settings_before_start(tmp_path: Path, monkeypatch) -> None:
    messages = []
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    window = SimpleNamespace(
        _building_preview=False,
        _preview_sequence=lambda: sequence,
        _settings=lambda: RenderSettings(),
        _preview_cache_root=lambda: tmp_path,
        _toast=messages.append,
    )
    monkeypatch.setattr(app, "preview_spec", lambda *_: (_ for _ in ()).throw(ValueError("bad crop")))

    MainWindow._build_preview(window)

    assert messages == ["Cannot build preview: bad crop"]
    assert not window._building_preview


def test_monitoring_does_not_run_overlapping_gpu_probes(monkeypatch) -> None:
    starts = []
    gpu_calls = []

    class Thread:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def start(self):
            starts.append(self.kwargs)

    window = SimpleNamespace(
        settings_store=None,
        _gpu_probe_active=False,
        _gpu_name=None,
        _gpu_value=None,
        _probe_gpu=lambda: None,
        _peak_cpu=None,
        _peak_mem=None,
        _peak_gpu=None,
        _rendering=False,
        monitor_label=Widget(),
    )
    monkeypatch.setattr(app.threading, "Thread", Thread)
    monkeypatch.setattr(app, "get_gpu_usage", lambda: gpu_calls.append(True))
    monkeypatch.setattr(app, "get_cpu_usage", lambda: 10.0)
    monkeypatch.setattr(app, "get_memory_usage", lambda: 20.0)

    MainWindow._update_monitoring(window)
    MainWindow._update_monitoring(window)

    assert len(starts) == 1
    assert gpu_calls == []


def test_monitoring_recovers_when_gpu_thread_cannot_start(monkeypatch) -> None:
    starts = []

    class Thread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            starts.append(True)
            raise RuntimeError("can't start thread")

    window = SimpleNamespace(
        settings_store=None,
        _gpu_probe_active=False,
        _gpu_name=None,
        _gpu_value=None,
        _probe_gpu=lambda: None,
        _peak_cpu=None,
        _peak_mem=None,
        _peak_gpu=None,
        _rendering=False,
        monitor_label=Widget(),
    )
    monkeypatch.setattr(app.threading, "Thread", Thread)
    monkeypatch.setattr(app, "get_cpu_usage", lambda: 10.0)
    monkeypatch.setattr(app, "get_memory_usage", lambda: 20.0)

    MainWindow._update_monitoring(window)

    assert starts == [True]
    assert not window._gpu_probe_active
    assert window.monitor_label.value == "CPU 10%, Memory 20%, GPU - -"
