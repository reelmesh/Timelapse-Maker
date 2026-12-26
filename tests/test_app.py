from dataclasses import asdict
from timelapse_maker.operations import apply_edit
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

    def set_visible(self, value):
        self.visible = value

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
        crop_ratio=(16, 9),
        pan_zoom_enabled=True,
        pan_zoom_start=(12, 34, 1600, 900),
        pan_zoom_end=(412, 259, 800, 450),
        pan_zoom_motion='linear',
        straighten_enabled=True,
        straighten_angle=3.5,
        transform_enabled=True, transform_position=(.1, -.05), transform_zoom=(1.2, 1.2),
        transform_rotation=-2.5, transform_flip_horizontal=True,
        lens_manual_enabled=True, lens_manual_amount=.11,
        warp_enabled=True, warp_columns=2, warp_rows=3, warp_points=((.5,.5,.02,-.01),),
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
    monkeypatch.setattr(app, "load_export_preset", lambda *_args: settings)

    MainWindow._load_preset(window)

    assert len(commits) == 1
    assert applied == commits
    assert applied[0].settings == RenderSettings(codec_id="prores_mov")


def test_load_preset_reports_storage_errors(monkeypatch) -> None:
    messages = []
    window = SimpleNamespace(preset_entry=Widget("Favorite"), _toast=messages.append)
    monkeypatch.setattr(app, "load_export_preset", lambda *_args: (_ for _ in ()).throw(OSError("read only")))

    MainWindow._load_preset(window)

    assert messages == ["Could not load preset: read only"]


def test_save_as_failure_keeps_project_untitled(tmp_path: Path, monkeypatch) -> None:
    import queue
    from types import MethodType
    from timelapse_maker.project import ProjectHistory
    completed = queue.Queue()
    messages = []
    window = SimpleNamespace(project_path=None, sequences=[], _saving=False, _scan_busy=False,
                             history=ProjectHistory(), _project_file=None, _refresh_document_state=lambda: None,
                             _project_from_ui=lambda: Project(), _toast=messages.append)
    for name in ('_write_project', '_save_project_worker', '_project_write_done'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    monkeypatch.setattr(app.ProjectFile, "save", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")))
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
        export_issue=Widget(), progress=Widget(), _append_log=lambda _message: None,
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
        _project_from_ui=lambda: Project(selected_sequences=tuple(app.SequenceRef.of(seq) for seq in window.sequences)),
        _render_worker=lambda *_: None,
        _toast=lambda _message: None,
        export_issue=Widget(), _append_log=lambda _message: None,
        _discard_scrub_cache=lambda: None,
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
        export_issue=Widget(), progress=Widget(), _append_log=lambda _message: None,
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
        _project_from_ui=lambda: Project(selected_sequences=tuple(app.SequenceRef.of(seq) for seq in window.sequences)),
        _render_worker=lambda *_: None,
        _toast=lambda message: messages.append(message) or False,
        _discard_scrub_cache=lambda: None,
    )
    window._render_finished = lambda message, result=None: MainWindow._render_finished(window, message, result)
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
                             _saving=False, _cancel_scan=lambda: None, _remember_window_state=lambda: None,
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
        _preview_cache_root=lambda: tmp_path / "cache",
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message, result=None: MainWindow._render_finished(window, message, result)
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "render_project", lambda *_, **kwargs: (_ for _ in ()).throw(ValueError("bad crop")))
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
        _preview_cache_root=lambda: tmp_path / "cache",
        _toast=lambda message: messages.append(message) or False,
    )
    window._render_finished = lambda message, result=None: MainWindow._render_finished(window, message, result)
    sequence = Sequence(tmp_path, "A", ".jpg", 1, 4, (tmp_path / "A0001.jpg",))
    monkeypatch.setattr(app, "render_project", lambda *_, **kwargs: (_ for _ in ()).throw(RuntimeError("worker crashed")))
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
    assert window.monitor_label.value == "CPU 10% · Memory 20%"


@pytest.mark.parametrize("initialized", [False, True])
def test_linux_startup_reports_missing_wayland(monkeypatch, capsys, initialized) -> None:
    monkeypatch.setattr(app.sys, "platform", "linux")
    monkeypatch.setattr(app.Gtk, "init_check", lambda: initialized)
    monkeypatch.setattr(app.Gdk.Display, "get_default", lambda: None)
    monkeypatch.setattr(app, "TimelapseMaker", lambda: pytest.fail("must not construct UI without Wayland"))
    assert app.main() == 1
    assert "requires a Wayland session" in capsys.readouterr().err


def test_corrected_still_cannot_read_the_unhealed_playback_cache(tmp_path):
    import threading

    path = tmp_path / 'source.jpg'
    requests = []
    cache = SimpleNamespace(exposure=None, index_of=lambda _: pytest.fail("unhealed playback frame used"))
    w = SimpleNamespace(_playback_cache=cache, _preview_cache_root=lambda: tmp_path)
    w._load_still = MainWindow._load_still.__get__(w)
    runner = SimpleNamespace(_cancelled=threading.Event(), run=lambda command, **_: requests.append(command) or 1)
    result = w._load_still(path, runner, 600, decode_scale=2, spots=((30., 40., 4.),))
    assert result[0] is None
    assert len(requests) == 2  # Reduced JPEG decode and the full-resolution retry.
    assert all(c[c.index('--spots') + 1] == '30.0,40.0,4.0' for c in requests)


def test_disappearing_photo_cannot_be_shown_after_a_successful_decode(tmp_path, monkeypatch):
    photo = tmp_path / 'test.png'
    photo.write_bytes(b'photo')

    def decode(*_, **kwargs):
        photo.unlink()
        return object(), (12, 12), None

    w = SimpleNamespace(_load_still=decode, _still_preview_done=lambda *_: None)
    ready = []
    monkeypatch.setattr(app.GLib, 'idle_add', lambda fn, *args: ready.append(args))
    MainWindow._still_preview_worker(w, 9, photo, None)
    assert ready[0][:3] == (9, None, None)
    assert 'no longer available' in ready[0][3]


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
                             _start_thumbnail=lambda: None, _current_exposure=lambda: None, _show_metadata=lambda _: None,
                             _preview_frames=[], _show_scrub_frame=lambda _path: False, _still_sizing=lambda _path: (1280, 1),
                             deflicker_editor=SimpleNamespace(sync_region=lambda: None))
    for name in ('_cancel_still_preview', '_request_still_preview', '_start_still_preview', '_still_preview_done', '_submit_image_work'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    window._update_preview = lambda: displayed.append(window.preview_pixbuf)
    window._refresh_control_sensitivity = lambda: None
    def worker(generation, path, runner, exposure=None, sizing=None, spots=()):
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


@pytest.mark.parametrize('timed,input_fps,output_fps', [(True, 1, 24), (False, 24, 1)])
def test_playback_clock_replaces_tick_and_waits_without_catchup(monkeypatch, timed, input_fps, output_fps):
    from types import MethodType
    now = [0]
    ticks, removed, steps = [], [], []
    monkeypatch.setattr(app.GLib, 'get_monotonic_time', lambda: now[0])
    button = Widget(True); button.set_icon_name = lambda *_: None
    window = SimpleNamespace(_rendering=False, _pending_export=None, _playback_generation=0, _play_source=None, play_button=button,
                             _preview_path=None, _scrub_cache_for=lambda _path: None,
                             _playback_sequence=lambda: object(), _preview_is_transcoded=False, _wants_exposure=lambda: False,
                             _playback_cache=object(), _playback_pending=None, _playback_building=False,
                             _play_ready=None, _play_requested_index=None, _play_wait_label=None, preview_label=Widget('Frame 24'),
                             _still_runner=None, _thumbnail_active=None, _preview_timing=object() if timed else None,
                             tabs={'Timing': Widget(False)}, input_fps=Widget(input_fps), output_fps=Widget(output_fps),
                             _proxy_waiting=False, _closed=False, get_mapped=lambda: True, _start_still_preview=lambda: None)
    monkeypatch.setattr(app.GLib, 'timeout_add', lambda ms, cb, gen: ticks.append((ms, cb, gen)) or len(ticks))
    monkeypatch.setattr(app.GLib, 'source_remove', removed.append)
    def queue(): window._play_ready = True
    def present():
        steps.append(now[0]); window._play_ready = None
    window._queue_playback_frame, window._present_playback_frame = queue, present
    for name in ('_toggle_preview_playback', '_play_preview_tick', '_play_wakeup', '_combined_boundary'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    window._toggle_preview_playback(); window._toggle_preview_playback()
    assert removed == [1] and window._play_source == 2
    assert not ticks[0][1](ticks[0][2]) and window._play_source == 2 and not steps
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
    assert not ticks[1][1](ticks[1][2]) and window._play_source is None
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
                             _update_preview=lambda: None, _refresh_control_sensitivity=lambda: None, _current_exposure=lambda: None, _show_metadata=lambda _: None,
                             _preview_frames=[], _show_scrub_frame=lambda _path: False, _still_sizing=lambda _path: (1280, 1),
                             _scrub_fill=lambda: None, _discard_scrub_cache=lambda: None,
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


def test_save_as_rebinds_gui_revision_without_an_undo_step(tmp_path):
    history = app.ProjectSession(Project())
    first = app.ProjectFile(tmp_path / 'a.tlmaker')
    other = app.ProjectFile(tmp_path / 'b.tlmaker')
    window = SimpleNamespace(history=history, _project_file=first,
                             _refresh_document_state=lambda: None, _toast=lambda *_: None)
    for binding, revision in ((first, 0), (other, 1), (other, 1)):
        MainWindow._project_write_done(window, binding.path, history.current, None, None, binding)
        assert history.revision == revision and not history.can_undo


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
                             history=ProjectHistory(original), saved_project=original, _project_file=None,
                             _refresh_document_state=lambda: None, _project_from_ui=lambda: original,
                             _toast=notices.append, _guard_edits=guards.append, _remember_window_state=lambda: None)
    for name in ('_write_project', '_save_project_worker', '_project_write_done'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    save = app.ProjectFile.save
    def slow_save(binding, project, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        started.set()
        assert release.wait(5)
        save(binding, project, **kwargs)
    monkeypatch.setattr(app.ProjectFile, 'save', slow_save)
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
    settings = RenderSettings(codec_id='prores_mov', input_fps=12, trim_end=99, output_basename='wrong')
    monkeypatch.setattr(app, 'load_export_preset', lambda *_args: settings)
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
    window = SimpleNamespace(_pending_export=(['sequence'], tmp_path, snapshot, False, ('sequence',)), _playing=True,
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
    window._detail_runner = object()
    window._cancel_detail = lambda: released.append('inspection cancelled')
    assert MainWindow._start_queued_export(window) is True
    assert not starts and released[-1] == 'inspection cancelled'
    window._detail_runner = None
    assert MainWindow._start_queued_export(window) is False
    assert len(starts)==1 and starts[0]['args']==(['sequence'], tmp_path, snapshot, False, ('sequence',))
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
    import threading
    from timelapse_maker import rendering
    locked=[];messages=[]
    window=SimpleNamespace(_cancel_requested=False, _append_log=lambda *_: None, _export_status=lambda *_: None,
                           _render_finished=lambda message, result=None: messages.append(message), _preview_cache_root=lambda: tmp_path / "cache",
                           runner=SimpleNamespace(_cancelled=threading.Event(),
                               run=lambda *_args, **_kw: locked.append(app.DECODE_LOCK.locked()) or 1))
    sequence=Sequence(tmp_path,'A','.jpg',1,4,(tmp_path/'A0001.jpg',))
    sequence.frames[0].touch()
    monkeypatch.setattr(rendering,'native_command',lambda *_: ['renderer','--ptm-native=1', '--overwrite', '1'])
    monkeypatch.setattr(app.GLib,'idle_add',lambda callback,*args: callback(*args))
    project = Project(selected_sequences=(app.SequenceRef.of(sequence),))
    MainWindow._render_worker(window,[sequence],tmp_path,project)
    assert locked==[True]
    assert len(messages) == 1 and messages[0].startswith('Export checks failed for ')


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
    monkeypatch.setattr(app, 'load_export_preset', lambda *_args: RenderSettings(output_fps=240))
    MainWindow._load_preset(window)
    assert notices == ['Could not load preset: This interface supports output frame rates from 1 to 120 fps.']


def test_async_save_conflict_keeps_dirty_project_and_original_binding(tmp_path, monkeypatch):
    import queue
    from dataclasses import replace
    from types import MethodType
    from timelapse_maker.operations import ProjectFile, ProjectSession
    from timelapse_maker.project import load_project, save_project
    path = tmp_path / 'project.tlmaker'
    original = Project(output_folder='original')
    save_project(original, path)
    binding = ProjectFile(path)
    assert binding.load() == original
    edited = replace(original, output_folder='local edits')
    completed = queue.Queue()
    notices, guarded = [], []
    history = ProjectSession(original)
    history.commit(edited)
    window = SimpleNamespace(project_path=path, _project_file=binding, saved_project=original,
                             sequences=[], _saving=False, _scan_busy=False, history=history,
                             _project_from_ui=lambda: edited, _refresh_document_state=lambda: None,
                             _toast=notices.append, _guard_edits=guarded.append)
    for name in ('_write_project', '_save_project_worker', '_project_write_done'):
        setattr(window, name, MethodType(getattr(MainWindow, name), window))
    other = replace(original, output_folder='other editor')
    save_project(other, path)
    monkeypatch.setattr(app.GLib, 'idle_add', lambda *args: completed.put(args))
    after = lambda: None
    window._write_project(path, after, overwrite=True)
    callback, *args = completed.get(timeout=5)
    callback(*args)
    assert load_project(path) == other
    assert window.project_path == path and window._project_file is binding
    assert window.saved_project == original and window.history.current == edited
    assert window.history.current != window.saved_project and not window._saving
    assert not guarded and 'changed on disk' in notices[-1]


def test_gui_snapshot_matches_semantic_crop_timing_selection(tmp_path):
    from dataclasses import replace
    from timelapse_maker.operations import ProjectSession
    from timelapse_maker.project import Crop, SequenceRef, Timing
    a = Sequence(tmp_path, 'A', '.png', 0, 3, tuple(tmp_path / f'A{i:03}.png' for i in range(4)))
    b = replace(a, prefix='B', frames=tuple(tmp_path / f'B{i:03}.png' for i in range(4)))
    ar, br = SequenceRef.of(a), SequenceRef.of(b)
    offline = replace(ar, directory='/offline')
    original = Project(str(tmp_path), 'out', selected_sequences=(br, ar, offline))
    edited_settings = replace(original.settings, crop_enabled=True, crop_x=3, crop_y=4,
                              crop_width=20, crop_height=30, trim_start=1, trim_end=2,
                              hold_seconds=.5, output_fps=30)
    window = settings_window()
    MainWindow._apply_render_settings(window, edited_settings)
    window.history = ProjectSession(original)
    window._settings = lambda: MainWindow._settings(window)
    first = window._settings()
    assert window._settings() is first
    window._cleanup['spots_enabled'] = True
    assert window._settings().spots_enabled and not first.spots_enabled
    window._cleanup['spots_enabled'] = False
    assert window._settings() == first
    window._sequence_indices = {ar: 0, br: 1}
    window._catalog = SimpleNamespace(get_item=lambda index: SimpleNamespace(ref=(ar, br)[index]))
    window._included_indices = lambda: [0]
    window.active_ref = ar
    window._scanned_root = str(tmp_path)
    window.output_entry = Widget('out')
    window.sequence_mode = Widget('combined')
    gui = MainWindow._project_from_ui(window)
    assert MainWindow._project_from_ui(window) is gui
    window.history.commit(gui)
    assert MainWindow._project_from_ui(window) is gui
    window.history.undo()
    window._included_indices = lambda: [1]
    assert MainWindow._project_from_ui(window).selected_sequences == (br, offline)
    window._included_indices = lambda: [0]
    window.output_entry = Widget('elsewhere')
    assert MainWindow._project_from_ui(window).output_folder == 'elsewhere'
    window.output_entry = Widget('out')
    window.history.commit(replace(original, notes="Changed on the timeline"))
    assert MainWindow._project_from_ui(window).notes == "Changed on the timeline"
    semantic = ProjectSession(original)
    semantic.set_catalog([a, b])
    semantic.commit(replace(original, settings=replace(original.settings, output_fps=30), combine_sequences=True))
    semantic.select([ar, offline])
    semantic.view(ar)
    semantic.set_crop(ar, Crop.of(edited_settings))
    apply_edit(semantic, {"clip": semantic.clip_id(ar), "timing": asdict(Timing.of(edited_settings))})
    assert gui == semantic.current
    assert gui.selected_sequences == (ar, offline)
    assert gui.settings_for(br) == gui.settings


@pytest.mark.parametrize('response', ['cancel', 'replace'])
def test_export_overwrite_dialog_defaults_to_cancel_and_passes_permission(tmp_path, monkeypatch, response):
    from types import MethodType
    from timelapse_maker.project import SequenceRef
    dialogs, queued = [], []
    class Dialog:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.responses = {}
            dialogs.append(self)
        def add_response(self, name, label): self.responses[name] = label
        def set_response_appearance(self, *args): pass
        def set_default_response(self, response): self.default = response
        def set_close_response(self, response): self.close = response
        def connect(self, signal, callback): self.callback = callback
        def present(self, window): self.window = window
    monkeypatch.setattr(app.Adw, 'AlertDialog', Dialog)
    monkeypatch.setattr(app.GLib, 'timeout_add', lambda timeout, callback: queued.append(callback))
    sequence = Sequence(tmp_path, 'A', '.png', 0, 3, (tmp_path / 'A000.png',))
    project = Project(selected_sequences=(SequenceRef.of(sequence),))
    output = app.planned_outputs(project, [sequence], tmp_path)[0]
    output.write_bytes(b'original export')
    window = SimpleNamespace(_rendering=False, sequences=[sequence], _included_indices=lambda: [0],
                             output_entry=Widget(str(tmp_path)), _project_from_ui=lambda: project,
                             _toast=lambda _: None, render_button=Widget(), play_button=Widget(True),
                             progress=Widget(), _start_queued_export=lambda: None, _discard_scrub_cache=lambda: None)
    window._render_selected = MethodType(MainWindow._render_selected, window)
    window._render_selected()
    assert len(dialogs) == 1 and not window._rendering and not queued
    dialog = dialogs[0]
    assert dialog.default == dialog.close == 'cancel'
    assert dialog.responses == {'cancel': 'Cancel', 'replace': 'Replace'}
    dialog.callback(dialog, response)
    assert window._rendering == (response == 'replace')
    assert len(queued) == (1 if response == 'replace' else 0)
    if response == 'replace':
        assert window._pending_export == ([sequence], tmp_path, project, True, (sequence,))
        assert not window.play_button.get_active() and not window.play_button.sensitive
    assert output.read_bytes() == b'original export'


@pytest.mark.parametrize('failure', ['duplicate_catalog', 'stale_revision'])
def test_scan_rejects_invalid_relink_before_mutating_catalog(tmp_path, failure):
    from dataclasses import replace
    from timelapse_maker.operations import ProjectSession
    from timelapse_maker.project import SequenceRef
    a = Sequence(tmp_path / 'old', 'A', '.png', 0, 3, (tmp_path / 'old' / 'A000.png',))
    b = replace(a, directory=tmp_path / 'new', frames=(tmp_path / 'new' / 'A000.png',))
    ar, br = SequenceRef.of(a), SequenceRef.of(b)
    original = Project(input_folder=str(a.directory), selected_sequences=(ar, br))
    history = ProjectSession(original)
    catalog = [a, b]
    history.set_catalog(catalog)
    changed, notices, pending = [], [], []
    window = SimpleNamespace(_scan_active=object(), _scan_generation=3, _set_scan_busy=lambda _: None,
                             _scanned_root=original.input_folder, input_entry=Widget('pending replacement'),
                             _toast=notices.append, history=history, sequences=catalog, _applying_project=False,
                             _populate_sequences=lambda *_: changed.append('catalog'),
                             _restore_selection=lambda *_: changed.append('selection'),
                             _apply_project=lambda *_: changed.append('project'),
                             _start_scan=lambda: pending.append('next'))
    request = app._ScanRequest('relink', revision=0 if failure == 'duplicate_catalog' else 99)
    # An invalid/stale scan response must still be rejected at GUI publication.
    relocated = original
    sequences = [b, b] if failure == 'duplicate_catalog' else [b]
    result = br.directory, relocated, sequences, [], None, original
    assert MainWindow._scan_done(window, 3, request, result, None) is False
    assert history.current == original and history.revision == 0 and not history.can_undo
    assert window.sequences is catalog and history.sequences == tuple(catalog)
    assert not changed and pending == ['next']
    assert window._scan_active is None and not window._applying_project
    assert window.input_entry.get_text() == original.input_folder
    assert ('Could not apply project' if failure == 'duplicate_catalog' else 'Project changed') in notices[-1]


def test_history_scan_does_not_readmit_clips_or_discard_redo(tmp_path):
    from timelapse_maker.operations import ProjectSession
    from timelapse_maker.project import SequenceRef
    first = Sequence(tmp_path, 'A', '.png', 0, 3, (tmp_path / 'A000.png',))
    new = Sequence(tmp_path, 'B', '.png', 0, 3, (tmp_path / 'B000.png',))
    original = Project(input_folder=str(tmp_path), selected_sequences=(SequenceRef.of(first),))
    history = ProjectSession(original)
    history.set_catalog([first, new])
    admitted = history.current
    history.undo()
    published = []
    window = SimpleNamespace(
        _scan_active=object(), _scan_generation=2, _set_scan_busy=lambda _: None,
        history=history, _applying_project=False,
        _populate_sequences=lambda root, sequences: (published.append(sequences), setattr(window, 'sequences', sequences)),
        _restore_selection=lambda project: None, _apply_project=lambda project: None,
        _start_scan=lambda: None,
        import_selection=SimpleNamespace(set_selection=lambda *_: None),
        export_selection=SimpleNamespace(get_selection=lambda: None),
        _import_selection_changed=lambda: None,
    )
    request = app._ScanRequest('apply', project=original)
    result = str(tmp_path), original, [first, new], [], None, original
    MainWindow._scan_done(window, 2, request, result, None)
    assert history.current == original and history.can_redo
    assert published == [[first]] and history.sequences == (first,)
    assert history.redo() == admitted


@pytest.mark.parametrize('change', ['discovery', 'external_relink'])
def test_gui_history_restores_catalog_with_unchanged_root(tmp_path, change):
    from dataclasses import replace
    from types import MethodType
    from timelapse_maker.operations import ProjectSession, project_from_editor
    from timelapse_maker.project import SequenceRef
    first = Sequence(tmp_path / 'external', 'A', '.png', 0, 3, (tmp_path / 'external' / 'A000.png',))
    other = replace(first, prefix='B')
    original = Project(input_folder=str(tmp_path / 'root'), selected_sequences=(SequenceRef.of(first),))
    history = ProjectSession(original)
    history.set_catalog([first])
    if change == 'discovery':
        history.set_catalog([first, other])
    else:
        from relink_test_helpers import apply_verified_relocation
        history.commit(apply_verified_relocation(history.current, str(first.directory), str(tmp_path / 'relocated')))
        history.set_catalog([replace(first, directory=tmp_path / 'relocated')])
    changed = history.current
    requests = []
    window = SimpleNamespace(
        history=history, _scanned_root=original.input_folder, _applying_project=False,
        input_entry=Widget(), output_entry=Widget(), sequences=list(history.sequences),
        active_ref=None, _cancel_scan=lambda: None, _toast=lambda _: None,
        _apply_render_settings=lambda _: None, _update_preview=lambda: None,
        _refresh_control_sensitivity=lambda: None, _refresh_document_state=lambda: None,
        _request_scan=requests.append,
    )
    def populate(root, sequences):
        window._scanned_root = root
        window.sequences = list(sequences)
    def restore(project):
        window.active_ref = project.active_sequence
    window._populate_sequences = populate
    window._restore_selection = restore
    window._apply_project = MethodType(MainWindow._apply_project, window)
    MainWindow._undo_project(window)
    assert history.current == original and history.can_redo
    assert window.sequences == []
    assert requests[-1].kind == 'apply' and requests[-1].project == original
    snapshot = project_from_editor(history.current, original.settings, (), (), None,
                                   original.input_folder, original.output_folder, False)
    assert snapshot == original
    MainWindow._redo_project(window)
    assert history.current == changed
    assert requests[-1].project == changed


def test_pan_zoom_spatial_edit_keeps_source_preview_and_clock(tmp_path):
    from dataclasses import replace
    from timelapse_maker.engine import TimingMap
    sequence = Sequence(tmp_path, 'A', '.png', 1, 3, (tmp_path / 'A001.png', tmp_path / 'A002.png'))
    invalidations = []
    window = SimpleNamespace(
        tabs={'Sequences': Widget(False), 'Timing': Widget(False), 'Framing': Widget(True)},
        _current_exposure=lambda: None, _preview_sig=None, _preview_timing=None, _playback_cache=None,
        play_button=Widget(False), _cancel_still_preview=lambda: invalidations.append('still'),
        _clear_playback=lambda: invalidations.append('playback'),
    )
    settings = RenderSettings(pan_zoom_enabled=True, pan_zoom_start=(0, 0, 80, 60), pan_zoom_end=(20, 15, 40, 30))
    MainWindow._resolve_preview(window, sequence, settings)
    invalidations.clear()
    changed = replace(settings, pan_zoom_end=(10, 10, 40, 30))
    MainWindow._resolve_preview(window, sequence, changed)
    assert not invalidations
    assert window._preview_timing == TimingMap(changed, sequence.frame_count)
    MainWindow._resolve_preview(window, sequence, replace(changed, output_fps=12))
    assert invalidations == ['still']


def test_render_worker_names_outputs_against_the_whole_catalog(tmp_path, monkeypatch):
    """Audit 2026-12-02 #1: GUI export must plan names like CLI/MCP, from every scanned sequence."""
    seen = []
    selected = Sequence(tmp_path / "day1", "IMG_", ".jpg", 1, 4, (tmp_path / "day1/IMG_0001.jpg",))
    other = Sequence(tmp_path / "day2", "IMG_", ".jpg", 1, 4, (tmp_path / "day2/IMG_0001.jpg",))
    window = SimpleNamespace(runner=None, _preview_cache_root=lambda: tmp_path / "cache",
                             _render_finished=lambda *args: False)
    monkeypatch.setattr(app, "_validate_source_crops", lambda *_: None)
    monkeypatch.setattr(app, "render_project",
                        lambda project, sequences, *a, **k: seen.append(list(sequences)) or SimpleNamespace(message="done"))
    monkeypatch.setattr(app.GLib, "idle_add", lambda callback, *args: callback(*args))
    MainWindow._render_worker(window, [selected], tmp_path, Project(), False, (selected, other))
    assert seen == [[selected, other]]


def test_play_all_holds_tick_zero_after_slow_boundary_preparation(monkeypatch):
    """A 12 fps clip cannot skip frame zero on a 60 Hz frame clock after preparing playback."""
    seen = []
    window = SimpleNamespace(
        _playing=True, _play_first_tick=True, _playback_pending=None, _playback_building=True,
        _preview_timing=object(), output_fps=Widget(12), _play_next=0, _proxy_play=True,
        preview_pixbuf=object(), _shown_path='first.png', _preview_path='first.png',
        _combined_boundary=lambda: False,
        _proxy_play_tick=lambda now: seen.append(now >= window._play_next) or True)
    monkeypatch.setattr(app.GLib, 'get_monotonic_time', lambda: stamp)
    for stamp in (0, 1000000, 1016667, 1083333, 1083334):
        assert MainWindow._play_preview_tick(window)
        window._playback_building = False
    assert seen == [False, False, False, True]
    redraws = []
    window._play_pending_draw = SimpleNamespace(get_mapped=lambda: True, queue_draw=lambda: redraws.append(1))
    assert MainWindow._play_preview_tick(window)
    assert redraws == [1] and len(seen) == 4
    window._play_pending_draw.get_mapped = lambda: False
    assert MainWindow._play_preview_tick(window)
    assert len(seen) == 5


def test_playback_clock_recovers_from_a_late_refresh_but_restarts_after_buffering():
    interval = 1_000_000 / 30
    deadline = app._next_deadline(0, 40_000, interval)
    assert deadline == interval
    assert app._next_deadline(deadline, 50_000, interval) == 2 * interval
    assert app._next_deadline(deadline, 250_000, interval) == 250_000 + interval


def test_play_wakeup_uses_next_deadline_and_leaves_restart_to_new_generation(monkeypatch):
    timers = []
    monkeypatch.setattr(app.GLib, 'get_monotonic_time', lambda: 10_000)
    monkeypatch.setattr(app.GLib, 'timeout_add', lambda ms, cb, gen: timers.append((ms, gen)) or len(timers))
    window = SimpleNamespace(
        _playing=True, _closed=False, _playback_generation=1, _play_source=99,
        _playback_pending=None, _playback_building=False, _proxy_waiting=False,
        _play_next=33_333, get_mapped=lambda: True, _play_preview_tick=lambda: True,
        _play_wakeup=MainWindow._play_wakeup)
    assert not MainWindow._play_wakeup(window, 1)
    assert timers == [(23, 1)] and window._play_source == 1
    window._play_next = 9_000
    assert not MainWindow._play_wakeup(window, 1)
    assert timers[-1] == (3, 1) and window._play_source == 2

    def change_clip():
        window._playback_generation += 1
        window._play_source = 22
        return True

    window._play_preview_tick = change_clip
    assert not MainWindow._play_wakeup(window, 1)
    assert window._play_source == 22 and len(timers) == 2
