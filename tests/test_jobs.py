from pathlib import Path
import threading

import pytest

from timelapse_maker import jobs
from timelapse_maker.project import Project
from timelapse_maker.rendering import RenderResult


def finish(manager, snapshot):
    manager._thread.join(3)
    assert not manager._thread.is_alive()
    return manager.status(snapshot["id"])


def test_one_media_job_at_a_time_cancellation_and_private_cleanup(tmp_path, monkeypatch):
    started = threading.Event()
    paths = []
    def render(project, sequences, output, runner, cache, **kwargs):
        paths.append(cache)
        (cache / "partial").write_text("scratch")
        started.set()
        assert runner._cancelled.wait(3)
        return RenderResult(cancelled=True, success=False, message="cancelled")
    monkeypatch.setattr(jobs, "render_project", render)
    manager = jobs.JobManager(tmp_path / "allowed-cache")
    try:
        first = manager.start_render(Project(), (), tmp_path / "output")
        assert started.wait(3)
        with pytest.raises(ValueError, match="already running"):
            manager.start_preview(Project(), None)
        assert manager.cancel(first["id"])["state"] == "running"
        result = finish(manager, first)
        assert result["state"] == "cancelled"
        assert result["result"]["cancelled"]
        assert not paths[0].exists()
        assert paths[0].is_relative_to(tmp_path / "allowed-cache")
    finally:
        manager.close()
    assert not list((tmp_path / "allowed-cache").iterdir())


@pytest.mark.parametrize("final", [False, True])
def test_cancel_after_publication_keeps_the_renderers_result(tmp_path, monkeypatch, final):
    published = threading.Event()
    path = tmp_path / "done.mp4"

    def render(project, sequences, output, runner, cache, **kwargs):
        path.write_bytes(b"finished")
        published.set()
        assert runner._cancelled.wait(3)
        if final:
            return RenderResult(completed=(path,))
        return RenderResult(completed=(path,), cancelled=True, success=False, message="Render cancelled.")

    monkeypatch.setattr(jobs, "render_project", render)
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        job = manager.start_render(Project(), (), tmp_path)
        assert published.wait(3)
        manager.cancel(job["id"])
        status = finish(manager, job)
        assert status["state"] == ("succeeded" if final else "cancelled")
        assert status["result"]["success"] is final
        assert status["result"]["cancelled"] is (not final)
        assert status["result"]["completed"] == [str(path)]
        assert path.read_bytes() == b"finished"
    finally:
        manager.close()


def test_render_snapshot_progress_logs_and_result_are_bounded_and_detached(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()
    original = []
    def render(project, sequences, output, runner, cache, **kwargs):
        assert sequences == ()
        assert kwargs["overwrite"] is True
        kwargs["status"]("Rendering", 1, 1, "video.mp4", 2, 3)
        kwargs["log"]("\n".join(str(i) + "x" * 3000 for i in range(300)))
        started.set()
        assert release.wait(3)
        return RenderResult((output / "video.mp4",))
    monkeypatch.setattr(jobs, "render_project", render)
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        snapshot = manager.start_render(Project(), original, tmp_path, overwrite=True)
        original.append("not part of the snapshot")
        assert started.wait(3)
        running = manager.status(snapshot["id"])
        assert len(running["logs"]) == 200 and max(map(len, running["logs"])) == 2048
        assert running["logs"][0].startswith("100")
        running["progress"]["frame"] = -1
        running["logs"].clear()
        assert manager.status(snapshot["id"])["progress"]["frame"] == 2
        assert len(manager.status(snapshot["id"])["logs"]) == 200
        release.set()
        result = finish(manager, snapshot)
        assert result["state"] == "succeeded"
        assert result["result"]["completed"] == [str(tmp_path / "video.mp4")]
        assert manager.cancel(snapshot["id"])["state"] == "succeeded"
    finally:
        release.set()
        manager.close()


@pytest.mark.parametrize("failure", ["result", "exception"])
def test_failure_releases_slot_and_keeps_partial_results(tmp_path, monkeypatch, failure):
    def render(*args, **kwargs):
        if failure == "exception":
            raise ValueError("bad worker")
        return RenderResult((tmp_path / "done.mp4",), tmp_path / "failed.mp4", message="failed", success=False)
    monkeypatch.setattr(jobs, "render_project", render)
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        result = finish(manager, manager.start_render(Project(), (), tmp_path))
        assert result["state"] == "failed"
        if failure == "result":
            assert result["result"]["completed"] == [str(tmp_path / "done.mp4")]
            assert result["result"]["failed"] == str(tmp_path / "failed.mp4")
        assert finish(manager, manager.start_render(Project(), (), tmp_path))["state"] == "failed"
        assert not list(Path(manager._scratch.name).iterdir())
    finally:
        manager.close()


def test_preview_keeps_only_latest_image_and_terminal_history_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "frame_preview", lambda *args, **kwargs: ({"mime_type": "image/png"}, b"png"))
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        first = finish(manager, manager.start_preview(Project(), None))
        assert first["result"]["image_available"]
        assert manager.preview_image(first["id"]) == b"png"
        second = finish(manager, manager.start_preview(Project(), None))
        assert manager.preview_image(first["id"]) is None
        assert not manager.status(first["id"])["result"]["image_available"]
        assert manager.preview_image(second["id"]) == b"png"
        for _ in range(16):
            finish(manager, manager.start_preview(Project(), None))
        assert len(manager._jobs) == 16
        with pytest.raises(ValueError, match="expired"):
            manager.status(first["id"])
        assert sum(job["image"] is not None for job in manager._jobs.values()) == 1
        assert all("image" not in manager.status(key) for key in manager._jobs)
    finally:
        manager.close()


def test_oversized_preview_fails_and_cleans_scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "MAX_IMAGE_BYTES", 4)
    monkeypatch.setattr(jobs, "frame_preview", lambda *args, **kwargs: ({}, b"large"))
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        result = finish(manager, manager.start_preview(Project(), None))
        assert result["state"] == "failed"
        assert not result["result"]["image_available"]
        assert manager.preview_image(result["id"]) is None
        assert not list(Path(manager._scratch.name).iterdir())
    finally:
        manager.close()


def test_close_cancels_joins_cleans_and_rejects_future_work(tmp_path, monkeypatch):
    started = threading.Event()
    def preview(project, sequence, cache, runner, **kwargs):
        (cache / "scratch").write_text("temporary")
        started.set()
        assert runner._cancelled.wait(3)
        raise ValueError("cancelled")
    monkeypatch.setattr(jobs, "frame_preview", preview)
    manager = jobs.JobManager(tmp_path / "cache")
    snapshot = manager.start_preview(Project(), None)
    assert started.wait(3)
    manager.close()
    assert not manager._thread.is_alive()
    assert manager.status(snapshot["id"])["state"] == "cancelled"
    assert not list((tmp_path / "cache").iterdir())
    manager.close()
    with pytest.raises(ValueError, match="closed"):
        manager.start_render(Project(), (), tmp_path)


def test_thread_start_failure_rolls_back_active_job(tmp_path, monkeypatch):
    def broken_start(self):
        raise RuntimeError("no threads")
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        with monkeypatch.context() as isolated:
            isolated.setattr(threading.Thread, "start", broken_start)
            with pytest.raises(RuntimeError, match="no threads"):
                manager.start_render(Project(), (), tmp_path)
        assert not manager._jobs and manager._active is None
        monkeypatch.setattr(jobs, "render_project", lambda *args, **kwargs: RenderResult())
        assert finish(manager, manager.start_render(Project(), (), tmp_path))["state"] == "succeeded"
        with pytest.raises(ValueError, match="expired"):
            manager.cancel("unknown")
    finally:
        manager.close()


def test_validation_job_reports_plans_without_completed_files(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def validate(project, sequences, output, runner, cache, **kwargs):
        assert kwargs['validate_only'] is True and kwargs['overwrite'] is False
        kwargs['status']('Checking', 1, 1, 'planned.mp4')
        entered.set()
        assert release.wait(3)
        return RenderResult(planned=(output / 'planned.mp4',), message='Validation passed.')
    monkeypatch.setattr(jobs, 'render_project', validate)
    manager = jobs.JobManager(tmp_path / 'cache')
    try:
        snapshot = manager.start_render(Project(), (), tmp_path, validate_only=True)
        assert snapshot['kind'] == 'validation' and entered.wait(3)
        with pytest.raises(ValueError, match='already running'):
            manager.start_render(Project(), (), tmp_path)
        release.set()
        result = finish(manager, snapshot)
        assert result['state'] == 'succeeded'
        assert result['result']['planned'] == [str(tmp_path / 'planned.mp4')]
        assert result['result']['completed'] == []
        assert not (tmp_path / 'planned.mp4').exists()
        assert not list(Path(manager._scratch.name).iterdir())
    finally:
        release.set()
        manager.close()
