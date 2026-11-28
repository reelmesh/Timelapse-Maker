from pathlib import Path
from types import SimpleNamespace

import pytest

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

    def set_show_text(self, value):
        self.show_text = value

    def set_fraction(self, value):
        self.value = value


def settings_window() -> SimpleNamespace:
    return SimpleNamespace(
        _trim_start=0, _trim_end=None, _hold_seconds=0.0, _retime_nodes=(),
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


def test_load_preset_applies_only_export_settings_once(tmp_path: Path, monkeypatch) -> None:
    settings = RenderSettings(codec_id="prores_mov", crop_enabled=True, crop_width=640, crop_height=360, retime_enabled=True, retime_speed=2)
    applied = []
    commits = []
    window = SimpleNamespace(
        preset_entry=Widget("Favorite"), preset_editor=SimpleNamespace(set_visible=lambda _: None),
        _sync_export_preset=lambda: None,
        _preview_sequence=lambda: None,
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
    assert applied[0].settings == RenderSettings(codec_id="prores_mov")


def test_load_preset_reports_storage_errors(monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(preset_entry=Widget("Favorite"), _toast=messages.append)
    monkeypatch.setattr(app, "find_preset", lambda _name: (_ for _ in ()).throw(OSError("read only")))

    MainWindow._load_preset(window)

    assert messages == ["Could not load preset: read only"]


def test_save_as_failure_keeps_project_untitled(tmp_path: Path, monkeypatch) -> None:
    import queue
    from types import MethodType
    from timelapse_maker.project import ProjectHistory
    completed = queue.Queue()
    messages = []
    window = SimpleNamespace(project_path=None, sequences=[], _saving=False, _scan_busy=False,
                             history=ProjectHistory(), _refresh_document_state=lambda: None,
                             _project_from_ui=lambda: Project(), _toast=messages.append)
    for name in ('_write_project', '_save_project_worker', '_project_write_done'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    monkeypatch.setattr(app, "save_project", lambda *_args: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: completed.put(args))
    file = SimpleNamespace(get_path=lambda: str(tmp_path / 'project.tlmaker'))
    MainWindow._project_saved(window, SimpleNamespace(save_finish=lambda _: file), None)
    callback, *args = completed.get(timeout=5)
    callback(*args)
    assert window.project_path is None and not window._saving
    assert messages == ["Could not save project: disk full"]


def test_render_selected_rejects_blank_output(tmp_path: Path) -> None:
    toasts = []
    window = SimpleNamespace(
        _rendering=False,
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        _included_indices=lambda: [0],
        output_entry=Widget("   "),
        _toast=toasts.append,
    )

    MainWindow._render_selected(window)

    assert toasts == ["Choose an output folder."]
    assert not window._rendering


@pytest.mark.parametrize('playing', [False, True])
def test_render_selected_starts_only_one_worker(tmp_path: Path, monkeypatch, playing) -> None:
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
        render_button=Widget(), play_button=Widget(), progress=Widget(), _start_still_preview=lambda: None,
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        _included_indices=lambda: [0],
        output_entry=Widget(str(output)),
        _project_from_ui=lambda: Project(),
        _render_worker=lambda *_: None,
        _toast=lambda _message: None,
    )
    monkeypatch.setattr(app.threading, "Thread", Thread)

    window._playing = playing
    window.play_button.set_active(playing)
    window._playback_building = False
    window._still_runner = None
    window._playback_closing = 0
    window._clear_playback = lambda: None
    window._start_queued_export = lambda: MainWindow._start_queued_export(window)
    monkeypatch.setattr(app.GLib, 'timeout_add', lambda _, callback: callback())
    MainWindow._render_selected(window)
    MainWindow._render_selected(window)

    assert len(starts) == 1
    assert starts[0]["args"][1] == output
    assert window._rendering
    assert not window.render_button.sensitive
    assert not window.play_button.get_active() and not window.play_button.sensitive


def test_render_selected_reports_output_expansion_errors(tmp_path: Path, monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(
        _rendering=False,
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        _included_indices=lambda: [0],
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
        render_button=Widget(), play_button=Widget(), progress=Widget(), _start_still_preview=lambda: None,
        sequences=[Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))],
        _included_indices=lambda: [0],
        output_entry=Widget(str(tmp_path / "out")),
        _project_from_ui=lambda: Project(),
        _render_worker=lambda *_: None,
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message: MainWindow._render_finished(window, message)
    monkeypatch.setattr(app.threading, "Thread", Thread)

    window._playing = False
    window._playback_building = False
    window._still_runner = None
    window._playback_closing = 0
    window._clear_playback = lambda: None
    window._start_queued_export = lambda: MainWindow._start_queued_export(window)
    monkeypatch.setattr(app.GLib, 'timeout_add', lambda _, callback: callback())
    MainWindow._render_selected(window)

    assert messages == ["Cannot start render: can't start thread"]
    assert not window._rendering
    assert window.runner is None
    assert window.render_button.sensitive


def test_cancel_keeps_render_locked_until_worker_finishes() -> None:
    runner = SimpleNamespace(cancelled=False)
    runner.cancel = lambda: setattr(runner, "cancelled", True)
    window = SimpleNamespace(_pending_export=None, _rendering=True, _cancel_requested=False, runner=runner, _toast=lambda _message: None)

    MainWindow._cancel(window)

    assert runner.cancelled
    assert window._cancel_requested
    assert window._rendering


def test_close_request_cancels_without_preventing_close() -> None:
    calls = []
    window = SimpleNamespace(_cancel=lambda: calls.append("export"), _stop_background_work=lambda: calls.append("preview"),
                             _saving=False, _cancel_scan=lambda: None,
                             history=SimpleNamespace(current=Project()), saved_project=Project())

    result = MainWindow._close_requested(window)

    assert calls == ["export", "preview"]
    assert result is False


def test_render_worker_recovers_from_invalid_settings(tmp_path: Path, monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(
        _cancel_requested=False,
        _rendering=True,
        runner=SimpleNamespace(),
        render_button=Widget(), play_button=Widget(), progress=Widget(), _start_still_preview=lambda: None,
        _append_log=lambda _message: False,
        _progress=lambda *_: False,
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message: MainWindow._render_finished(window, message)
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "ffmpeg_command", lambda *_: (_ for _ in ()).throw(ValueError("bad crop")))
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))

    MainWindow._render_worker(window, [sequence], tmp_path, Project())

    assert messages == ["Render failed: bad crop"]
    assert not window._rendering
    assert window.render_button.sensitive


def test_render_worker_reports_unexpected_failures(tmp_path: Path, monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(
        _cancel_requested=False,
        _rendering=True,
        runner=SimpleNamespace(),
        render_button=Widget(), play_button=Widget(), progress=Widget(), _start_still_preview=lambda: None,
        _append_log=lambda _message: False,
        _progress=lambda *_: False,
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message: MainWindow._render_finished(window, message)
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "ffmpeg_command", lambda *_: (_ for _ in ()).throw(RuntimeError("worker crashed")))
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))

    MainWindow._render_worker(window, [sequence], tmp_path, Project())

    assert messages == ["Render failed: worker crashed"]
    assert not window._rendering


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


@pytest.mark.parametrize("initialized", [False, True])
def test_linux_startup_reports_missing_wayland(monkeypatch, capsys, initialized) -> None:
    monkeypatch.setattr(app.sys, "platform", "linux")
    monkeypatch.setattr(app.Gtk, "init_check", lambda: initialized)
    monkeypatch.setattr(app.Gdk.Display, "get_default", lambda: None)
    monkeypatch.setattr(app, "TimelapseMaker", lambda: pytest.fail("must not construct UI without Wayland"))
    assert app.main() == 1
    assert "requires a Wayland session" in capsys.readouterr().err


def test_still_preview_coalesces_scrubbing_and_discards_stale_results(monkeypatch):
    import queue
    import threading
    from types import MethodType

    completed = queue.Queue()
    started = queue.Queue()
    release = threading.Event()
    displayed = []
    worker_threads = []
    window = SimpleNamespace(_preview_path=None, _still_generation=0, _still_pending=None, _still_runner=None, _image_executor=None,
                             _start_thumbnail=lambda: None, _current_exposure=lambda: None,
                             deflicker_editor=SimpleNamespace(sync_region=lambda: None))
    for name in ('_cancel_still_preview', '_request_still_preview', '_start_still_preview', '_still_preview_done', '_submit_image_work'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    window._update_preview = lambda: displayed.append(window.preview_pixbuf)
    window._refresh_control_sensitivity = lambda: None
    def worker(generation, path, runner, exposure=None):
        worker_threads.append(threading.current_thread())
        started.put(path)
        assert release.wait(5)
        completed.put((generation, path, (100, 100), None))
    window._still_preview_worker = worker
    try:
        window._request_still_preview(Path('first'))
        assert started.get(timeout=5) == Path('first')
        first_runner = window._still_runner
        for index in range(100):
            window._request_still_preview(Path(str(index)))
        assert window._still_runner is first_runner
        assert started.empty()
        release.set()
        window._still_preview_done(*completed.get(timeout=5))
        assert displayed == []
        assert started.get(timeout=5) == Path('99')
        window._still_preview_done(*completed.get(timeout=5))
        assert displayed == [Path('99')]
        assert window._still_runner is None and window._still_pending is None
        window._request_still_preview(Path('closing'))
        assert started.get(timeout=5) == Path('closing')
        window._cancel_still_preview()
        window._still_preview_done(*completed.get(timeout=5))
        assert displayed == [Path('99')]
        assert window._still_runner is None
        assert len(set(worker_threads)) == 1
        window._image_executor.shutdown(wait=True)
        window._image_executor = None
        def unavailable_thread(*args, **kwargs):
            raise RuntimeError('cannot start preview thread')
        with monkeypatch.context() as isolated:
            isolated.setattr(app.threading, 'Thread', unavailable_thread)
            window._request_still_preview(Path('failed'))
        assert window._still_runner is None and window._still_pending is None
        assert window._image_executor is None
        assert 'cannot start preview thread' in window._still_error
        window._request_still_preview(Path('recovered'))
        assert started.get(timeout=5) == Path('recovered')
        window._still_preview_done(*completed.get(timeout=5))
        assert displayed[-1] == Path('recovered')
    finally:
        release.set()
        window._cancel_still_preview()
        if window._image_executor is not None:
            window._image_executor.shutdown(wait=True, cancel_futures=True)


def test_playback_clock_replaces_tick_and_waits_without_catchup(monkeypatch):
    from types import MethodType
    now = [0]
    ticks, removed, steps = [], [], []
    monkeypatch.setattr(app.GLib, 'get_monotonic_time', lambda: now[0])
    button = Widget(True); button.set_icon_name = lambda *_: None
    window = SimpleNamespace(_rendering=False, _pending_export=None, _playback_generation=0, _play_source=None, play_button=button,
                             _playback_sequence=lambda: object(), _preview_is_transcoded=False, _wants_exposure=lambda: False,
                             _playback_cache=object(), _playback_pending=None, _playback_building=False,
                             _play_ready=None, _play_requested_index=None, _play_wait_label=None, preview_label=Widget('Frame 24'),
                             _still_runner=None, _thumbnail_active=None, tabs={'Timing': Widget(True)}, input_fps=Widget(24), output_fps=Widget(24),
                             add_tick_callback=lambda cb: ticks.append(cb) or len(ticks),
                             remove_tick_callback=removed.append, _start_still_preview=lambda: None)
    def queue(): window._play_ready = True
    def present():
        steps.append(now[0]); window._play_ready = None
    window._queue_playback_frame, window._present_playback_frame = queue, present
    for name in ('_toggle_preview_playback', '_play_preview_tick'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    window._toggle_preview_playback(); window._toggle_preview_playback()
    assert removed == [1] and window._play_source == 2
    window._playback_building = True
    assert window._play_preview_tick() and not steps
    window._playback_building = False
    for now[0] in range(0, 1_000_000, 16667): window._play_preview_tick()
    assert len(steps) == 24
    window._queue_playback_frame = lambda: None
    window._play_ready = None; now[0] = 2_000_000
    window._play_preview_tick(); assert len(steps) == 24
    window._play_ready = True
    window._play_preview_tick(); assert len(steps) == 25
    now[0] += 16667; window._play_ready = True
    window._play_preview_tick(); assert len(steps) == 25
    window._play_ready = None
    button.set_active(False); window._toggle_preview_playback()
    assert removed == [1, 2] and window._play_source is None
    assert window.preview_label.get_text() == 'Frame 24'


def test_cancelled_preparation_cannot_stop_new_play_request():
    closed, restarted = [], []
    sequence = object()
    window = SimpleNamespace(_thumbnail_generation=4, _playback_generation=3, _playing=True,
                             _playback_pending=sequence, _playback_sequence=lambda: sequence,
                             _discard_playback_cache=closed.append, _start_still_preview=lambda: restarted.append(True))
    cache = SimpleNamespace(sequence=sequence)
    MainWindow._playback_prepared(window, (4, 1), cache, None)
    assert closed == [cache] and restarted == [True] and window._playing
    assert window._playback_pending is sequence


def test_thumbnails_share_worker_prioritize_viewer_and_bound_cache(monkeypatch):
    from collections import OrderedDict
    from types import MethodType

    starts = []
    idle = []
    class Area:
        mapped = True
        draws = 0
        tooltip = None
        def get_mapped(self): return self.mapped
        def queue_draw(self): self.draws += 1
        def set_tooltip_text(self, text): self.tooltip = text

    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: idle.append(args))
    window = SimpleNamespace(_preview_path=None, _still_generation=0, _still_pending=None, _still_runner=None,
                             _submit_image_work=lambda callback, *args: starts.append({'target': callback, 'args': args}),
                             _thumbnail_generation=0, _thumbnail_active=None, _thumbnail_areas=[],
                             _thumbnail_visible=lambda area: area.get_mapped(),
                             _thumbnail_pending=OrderedDict(), _thumbnail_cache=OrderedDict(),
                             _update_preview=lambda: None, _refresh_control_sensitivity=lambda: None, _current_exposure=lambda: None,
                             deflicker_editor=SimpleNamespace(sync_region=lambda: None, cancel=lambda **kw: None))
    for name in ('_cancel_still_preview', '_request_still_preview', '_start_still_preview',
                 '_still_preview_done', '_still_preview_worker', '_stop_image_previews',
                 '_get_thumbnail', '_start_thumbnail', '_thumbnail_worker', '_thumbnail_done'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    def finish_thumbnail(pixbuf='thumbnail', error=None):
        args = starts.pop(0)['args']
        window._thumbnail_done(*args[:-1], pixbuf, error)

    first, second = Area(), Area()
    a, b = Path('a'), Path('b')
    window._get_thumbnail(first, a)
    window._get_thumbnail(second, a)
    window._get_thumbnail(first, b)
    assert len(starts) == 1  # Two consumers share a decode; the second image waits.
    runner = window._still_runner
    window._request_still_preview(Path('viewer'))
    assert runner._cancelled.is_set() and len(starts) == 1
    finish_thumbnail(None, 'cancelled')
    assert not window._thumbnail_cache  # Cancellation must not poison the cache.
    args = starts.pop(0)['args']
    assert args[1] == Path('viewer')
    window._still_preview_done(args[0], 'viewer', (1000, 1000), None)
    assert starts[0]['args'][2] == b
    finish_thumbnail()
    assert starts[0]['args'][2] == a
    finish_thumbnail()
    assert first.draws == 2 and second.draws == 1
    assert window._get_thumbnail(second, a) == 'thumbnail'
    assert not starts

    for index in range(140):
        path = Path(str(index))
        window._get_thumbnail(first, path)
        finish_thumbnail()
    assert len(window._thumbnail_cache) == 128
    assert a not in window._thumbnail_cache and Path('139') in window._thumbnail_cache
    window._get_thumbnail(first, Path('12'))  # Touch the oldest entry before another insertion.
    window._get_thumbnail(first, Path('bad'))
    finish_thumbnail(None, 'invalid ICC')
    assert Path('12') in window._thumbnail_cache and Path('13') not in window._thumbnail_cache
    assert window._get_thumbnail(first, Path('bad')) is None
    assert 'invalid ICC' in first.tooltip and not starts

    window._get_thumbnail(first, Path('closing'))
    window._get_thumbnail(second, Path('queued'))
    window._stop_image_previews()
    finish_thumbnail()
    assert not starts and not window._thumbnail_cache and not window._thumbnail_pending
    second.mapped = False
    window._get_thumbnail(second, Path('hidden'))
    assert not starts  # Do not decode a card belonging to a hidden page.

    def failed_submit(*args): raise RuntimeError('cannot start thumbnail thread')
    window._submit_image_work = failed_submit
    window._get_thumbnail(first, Path('failed'))
    callback, *args = idle.pop(0)
    callback(*args)
    assert window._still_runner is None
    window._get_thumbnail(first, Path('failed'))
    assert 'cannot start thumbnail thread' in first.tooltip
    assert not idle


def test_save_snapshot_keeps_edits_made_during_write(tmp_path, monkeypatch):
    import queue
    import threading
    from dataclasses import replace
    from types import MethodType
    from timelapse_maker.project import ProjectHistory, load_project
    started, release = threading.Event(), threading.Event()
    completed = queue.Queue()
    notices, guards = [], []
    original = Project()
    window = SimpleNamespace(project_path=None, sequences=[], _saving=False, _scan_busy=False,
                             history=ProjectHistory(original), saved_project=original,
                             _refresh_document_state=lambda: None, _project_from_ui=lambda: original,
                             _toast=notices.append, _guard_edits=guards.append)
    for name in ('_write_project', '_save_project_worker', '_project_write_done'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    save = app.save_project
    def slow_save(project, path):
        assert threading.current_thread() is not threading.main_thread()
        started.set()
        assert release.wait(5)
        save(project, path)
    monkeypatch.setattr(app, 'save_project', slow_save)
    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: completed.put(args))
    path = tmp_path / 'saved.tlmaker'
    after = lambda: None
    try:
        window._write_project(path, after)
        assert started.wait(5)
        assert MainWindow._close_requested(window) is True
        edited = replace(original, output_folder='later edit')
        window.history.commit(edited)
        release.set()
        callback, *args = completed.get(timeout=5)
        callback(*args)
        assert load_project(path) == original
        assert window.history.current == edited and window.saved_project == original
        assert guards == [after] and not window._saving
        def unavailable(**_): raise RuntimeError('cannot start save thread')
        monkeypatch.setattr(app.threading, 'Thread', unavailable)
        window._write_project(tmp_path / 'failed.tlmaker')
        assert not window._saving and window.project_path == path
        assert 'cannot start save thread' in notices[-1]
    finally:
        release.set()


def test_loading_legacy_preset_preserves_both_clips_and_project_paths(tmp_path, monkeypatch):
    from dataclasses import replace
    from timelapse_maker.project import Crop, Timing, ProjectHistory, SequenceRef, save_project, load_project
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, tuple(tmp_path / f'A{i:03}.png' for i in range(4)))
    a = SequenceRef.of(sequence)
    b = replace(a, prefix='B')
    project = Project('source', 'destination', RenderSettings(output_basename='my film'),
                      (a, b), ((a, Crop(True, 1, 2, 100, 100)),), a,
                      ((a, Timing(trim_start=1, trim_end=2, deflicker_enabled=True)),
                       (b, Timing(retime_enabled=True, retime_speed=2))))
    applied, notices = [], []
    window = SimpleNamespace(preset_entry=Widget('saved'),
                             preset_editor=SimpleNamespace(set_visible=lambda _: None), _sync_export_preset=lambda: None,
                             _project_from_ui=lambda: project, history=ProjectHistory(project),
                             _apply_project=applied.append, _toast=notices.append)
    monkeypatch.setattr(app, 'find_preset', lambda _: tmp_path / 'preset.json')
    settings = RenderSettings(codec_id='prores_mov', input_fps=12, trim_end=99, output_basename='wrong')
    monkeypatch.setattr(app, 'load_preset', lambda _: settings)
    MainWindow._load_preset(window)
    expected = replace(project, settings=replace(project.settings, codec_id='prores_mov'))
    assert applied == [expected]
    saved = tmp_path / 'saved.tlmaker'
    save_project(expected, saved)
    assert load_project(saved) == expected
    assert window.history.undo() == project
    assert window.history.redo() == expected


def test_export_admission_waits_for_resource_release(monkeypatch, tmp_path):
    starts, released = [], []
    snapshot = Project(output_folder=str(tmp_path))
    window = SimpleNamespace(_pending_export=(['sequence'], tmp_path, snapshot), _playing=True,
                             _still_runner=None, _playback_building=False, _playback_closing=0,
                             progress=Widget(), _render_worker=lambda *_: None)
    def clear():
        released.append(True)
        window._playback_closing = 1
    window._clear_playback = clear
    monkeypatch.setattr(app.threading, 'Thread', lambda **kw: SimpleNamespace(start=lambda: starts.append(kw)))
    assert MainWindow._start_queued_export(window) is True
    assert not starts and released == [True]
    window._clear_playback = lambda: None
    window._playback_closing = 0
    assert MainWindow._start_queued_export(window) is False
    assert len(starts)==1 and starts[0]['args']==(['sequence'], tmp_path, snapshot)
    assert window._pending_export is None
    assert MainWindow._start_queued_export(window) is False
    assert len(starts)==1


@pytest.mark.parametrize('closing', [0, 1])
def test_queued_export_cancellation_does_not_launch_worker(closing):
    events=[]
    window=SimpleNamespace(_rendering=True, _cancel_requested=False, _pending_export=('captured',),
                           _playback_closing=closing, runner=SimpleNamespace(cancel=lambda: events.append('cancel')),
                           _render_finished=events.append)
    MainWindow._cancel(window)
    assert events==['cancel','Queued export cancelled.']
    assert window._pending_export is None
    assert MainWindow._start_queued_export(window) is False


def test_cleanup_failure_cancels_pending_export():
    from concurrent.futures import Future
    future=Future();future.set_exception(OSError('close failed'))
    events=[]
    window=SimpleNamespace(_playback_closing=1, _pending_export=('captured',),
                           _cancel=lambda: events.append('cancel'), _toast=events.append)
    assert MainWindow._playback_cache_closed(window,future) is False
    assert window._playback_closing==0
    assert events==['cancel','Cannot release playback resources: close failed']


def test_native_preflight_uses_shared_decode_lock(tmp_path, monkeypatch):
    locked=[];messages=[]
    window=SimpleNamespace(_cancel_requested=False, _append_log=lambda *_: None, _export_status=lambda *_: None,
                           _render_finished=messages.append,
                           runner=SimpleNamespace(run=lambda *_args, **_kw: locked.append(app.DECODE_LOCK.locked()) or 1))
    sequence=Sequence(tmp_path,'A','.jpg',1,4,(tmp_path/'A0001.jpg',))
    monkeypatch.setattr(app,'ffmpeg_command',lambda *_: ([],tmp_path/'out.mov'))
    monkeypatch.setattr(app,'native_command',lambda *_: ['renderer','--ptm-native=1'])
    monkeypatch.setattr(app.GLib,'idle_add',lambda callback,*args: callback(*args))
    MainWindow._render_worker(window,[sequence],tmp_path,Project())
    assert locked==[True]
    assert messages==['Export checks failed for out.mov; see the log.']


def test_shutdown_cancels_pending_export_and_prevents_preview_restart():
    calls=[]
    window=SimpleNamespace(_cancel=lambda: calls.append('export'), _cancel_scan=lambda: calls.append('scan'),
                           _stop_image_previews=lambda: calls.append('preview'), _image_executor=None)
    MainWindow._stop_background_work(window)
    assert window._closed and calls==['export','scan','preview']
    MainWindow._start_still_preview(window)  # No runner or GTK widgets may be accessed after shutdown.


@pytest.mark.parametrize('pending', [None, ('captured-job',)])
def test_playback_cannot_restart_during_export_preparation_or_render(pending):
    notices=[]
    window=SimpleNamespace(_rendering=True, _pending_export=pending, _playback_generation=0,
                           _play_source=None, _toast=notices.append)
    button=Widget(True)
    button.set_icon_name=lambda _: None
    window.play_button=button
    MainWindow._toggle_preview_playback(window)
    assert not button.get_active() and window._play_source is None
    assert notices==['Playback is unavailable while exporting.']


@pytest.mark.parametrize('message', ['Render queue finished.', 'Render cancelled.', 'Render failed: fixture'])
def test_export_end_restores_play_without_autoplay(message):
    resumed=[]
    window=SimpleNamespace(_rendering=True, _pending_export=None, _cancel_requested=True, runner=object(),
                           render_button=Widget(), play_button=Widget(False), progress=Widget(),
                           _start_still_preview=lambda: resumed.append('still'), _toast=lambda _: None)
    window.play_button.set_sensitive(False)
    MainWindow._render_finished(window,message)
    assert window.play_button.sensitive and not window.play_button.get_active()
    assert not window._rendering and window.runner is None and resumed==['still']


def test_export_preset_outside_gui_fps_range_does_not_change_project(tmp_path, monkeypatch):
    notices = []
    window = SimpleNamespace(preset_entry=Widget('High FPS'), _toast=notices.append)
    monkeypatch.setattr(app, 'find_preset', lambda _: tmp_path / 'High FPS.json')
    monkeypatch.setattr(app, 'load_preset', lambda _: RenderSettings(output_fps=240))
    MainWindow._load_preset(window)
    assert notices == ['Could not load preset: This interface supports output frame rates from 1 to 120 fps.']
