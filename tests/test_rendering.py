from dataclasses import replace
from pathlib import Path
import struct
import threading

import pytest

from timelapse_maker import combined, rendering
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.project import Crop, Project, SequenceRef, Timing


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    # This fixture uses text files for photos and movies. The real verifier and
    # its per-profile results are exercised by test_video_inspect_native.py.
    monkeypatch.setattr(rendering, "_verify_movie", lambda staged, *args: staged.read_bytes())
    sequences = []
    for prefix in ("a", "b"):
        frames = tuple(tmp_path / f"{prefix}{index:03}.png" for index in range(3))
        for frame in frames:
            frame.write_bytes(b"fake image; workers are mocked")
        sequences.append(Sequence(tmp_path, prefix, ".png", 0, 3, frames))
    project = Project(input_folder=str(tmp_path), selected_sequences=tuple(map(SequenceRef.of, sequences)))
    return project, sequences


def native_command(sequence, settings, destination, fallback, **kwargs):
    return ["native", "--ptm-native=1", "--output", str(destination),
            "--temporary", str(destination.parent / ".ptm-job-test" / destination.name),
            "--overwrite", "1", "--backend", "cpu", "--memory-mib", "4096",
            "--vram-mib", "1024", "--gpu-dir", "/fake/gpu", "--encoder", "libx264"]


def publish_native(command):
    """Simulate the native worker's completed output, respecting no-replace."""
    if "--preflight" not in command:
        destination = Path(command[command.index("--output") + 1])
        replace_existing = command[command.index("--overwrite") + 1] == "1"
        with destination.open("wb" if replace_existing else "xb") as file:
            file.write(b"finished")
    return 0


class Runner:
    def __init__(self, run=None):
        self._cancelled = threading.Event()
        self.commands = []
        self.action = run

    def cancel(self):
        self._cancelled.set()

    def run(self, command, total=None, on_progress=None, on_log=None):
        self.commands.append(command)
        if self.action:
            return self.action(command)
        return 0


def test_native_preflights_all_jobs_before_rendering_and_reports_paths(snapshot, tmp_path, monkeypatch):
    monkeypatch.setattr(rendering, "native_command", native_command)
    project, sequences = snapshot
    runner = Runner(publish_native)
    status = []
    result = rendering.render_project(project, sequences, tmp_path / "out", runner, tmp_path / "cache",
                                      status=lambda *args: status.append(args))
    assert result.success and not result.cancelled and result.failed is None
    assert result.unchecked == ()
    assert result.completed == rendering.planned_outputs(project, sequences, tmp_path / "out")
    assert ["--preflight" in cmd for cmd in runner.commands] == [True, True, False, False]
    assert all(cmd[cmd.index("--overwrite") + 1] == "0" for cmd in runner.commands)
    assert [event[0] for event in status] == ["Checking", "Checking", "Rendering", "Verifying", "Completed",
                                              "Rendering", "Verifying", "Completed"]


@pytest.mark.parametrize("cancel", [False, True])
def test_partial_failure_retains_completed_paths(snapshot, tmp_path, monkeypatch, cancel):
    monkeypatch.setattr(rendering, "native_command", native_command)
    project, sequences = snapshot
    paths = rendering.planned_outputs(project, sequences, tmp_path)
    def action(command):
        if "--preflight" not in command and Path(command[command.index("--output") + 1]).name == paths[1].name:
            if cancel:
                runner.cancel()
            return 1
        return publish_native(command)
    runner = Runner(action)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert not result.success and result.cancelled == cancel
    assert result.completed == paths[:1] and result.failed == paths[1]
    assert paths[0].read_bytes() == b"finished" and not paths[1].exists()


def test_preflight_failure_never_renders(snapshot, tmp_path, monkeypatch):
    monkeypatch.setattr(rendering, "native_command", native_command)
    project, sequences = snapshot
    runner = Runner(lambda command: 1 if len(runner.commands) == 2 else 0)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert not result.success and not result.completed
    assert all("--preflight" in cmd for cmd in runner.commands)


def test_existing_output_requires_permission_before_any_worker(snapshot, tmp_path, monkeypatch):
    monkeypatch.setattr(rendering, "native_command", native_command)
    project, sequences = snapshot
    paths = rendering.planned_outputs(project, sequences, tmp_path)
    paths[1].write_bytes(b"previous")
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert not result.success and result.failed == paths[1]
    assert "explicitly allow overwrite" in result.message
    assert not runner.commands and paths[1].read_bytes() == b"previous"
    runner = Runner(publish_native)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache", overwrite=True)
    assert result.success
    assert [cmd[cmd.index("--overwrite") + 1] for cmd in runner.commands] == ["0", "1", "0", "1"]
    assert all(path.read_bytes() == b"finished" for path in paths)


@pytest.mark.parametrize("failure", ["worker", "cancel", "collision", None])
def test_fallback_atomic_no_overwrite_and_cleanup(snapshot, tmp_path, monkeypatch, failure):
    monkeypatch.setattr(rendering, "native_command", lambda seq, settings, path, fallback: fallback)
    project, sequences = snapshot
    project = replace(project, selected_sequences=project.selected_sequences[:1])
    destination, = rendering.planned_outputs(project, sequences, tmp_path)
    def action(command):
        assert "-n" in command and "-y" not in command
        assert Path(command[-1]) != destination
        Path(command[-1]).write_bytes(b"new video")
        if failure == "collision":
            destination.write_bytes(b"other writer")
        if failure == "cancel":
            runner.cancel()
        return 1 if failure == "worker" else 0
    runner = Runner(action)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert result.success == (failure is None)
    assert result.cancelled == (failure == "cancel")
    assert not list(tmp_path.glob(".ptm-job-*"))
    if failure == "collision":
        assert destination.read_bytes() == b"other writer"
    elif failure is None:
        assert destination.read_bytes() == b"new video"
        assert result.unchecked and "without video verification" in result.message
    else:
        assert not destination.exists()


@pytest.mark.parametrize("existing", [False, True])
def test_fallback_cannot_promise_verification_or_replace_files(snapshot, tmp_path, monkeypatch, existing):
    monkeypatch.setattr(rendering, "native_command", lambda seq, settings, path, fallback: fallback)
    project, sequences = snapshot
    project = replace(project, selected_sequences=project.selected_sequences[:1])
    destination, = rendering.planned_outputs(project, sequences, tmp_path)
    if existing:
        destination.write_bytes(b"previous")
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache", overwrite=True,
                                      full_verification=not existing)
    assert not result.success and "native renderer" in result.message and not runner.commands
    assert destination.read_bytes() == b"previous" if existing else not destination.exists()
    assert not list(tmp_path.glob(".ptm-job-*"))


def test_missing_frame_and_protected_input_fail_without_launch(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    runner = Runner()
    target = sequences[0].frames[0]
    monkeypatch.setattr(rendering, "output_path", lambda seq, directory, settings, *_: target if seq == sequences[0] else tmp_path / "second.mp4")
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache", overwrite=True)
    assert not result.success and "overwrite a source frame" in result.message and not runner.commands
    target.unlink()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert not result.success and "Source frame is missing" in result.message and not runner.commands


def test_source_hardlink_cannot_be_overwritten(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    destination = tmp_path / "target.mp4"
    destination.hardlink_to(sequences[0].frames[0])
    monkeypatch.setattr(rendering, "output_path", lambda seq, directory, settings, *_: destination if seq == sequences[0] else tmp_path / "second.mp4")
    result = rendering.render_project(project, sequences, tmp_path, Runner(), tmp_path / "cache", overwrite=True)
    assert not result.success and "overwrite a source frame" in result.message


def test_planning_is_pure_and_rejects_missing_selection_and_disambiguates_duplicate_paths(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    monkeypatch.setattr(Path, "stat", lambda *args, **kwargs: pytest.fail("Planning touched disk"))
    paths = rendering.planned_outputs(project, sequences, tmp_path)
    assert len(paths) == 2
    with pytest.raises(ValueError, match="missing"):
        rendering.planned_outputs(project, sequences[:1], tmp_path)
    monkeypatch.setattr(rendering, "output_path", lambda *args: tmp_path / "same.mp4")
    same = rendering.planned_outputs(project, sequences, tmp_path)
    assert len(set(same)) == 2 and all(path.name.startswith("same (") for path in same)


def test_geometry_callback_checks_crop_and_reference_region(snapshot):
    project, sequences = snapshot
    ref = project.selected_sequences[0]
    project = replace(project, crops=((ref, Crop(True, 0, 0, 100, 50)),))
    with pytest.raises(ValueError, match="crop"):
        rendering.validate_project_sources(project, sequences, dimensions=lambda _: (80, 50))
    project = replace(project, crops=(), timings=((ref, Timing(deflicker_region=(0, 0, 90, 50))),))
    with pytest.raises(ValueError, match="reference area"):
        rendering.validate_project_sources(project, sequences, dimensions=lambda _: (80, 50))


def test_validation_preserves_offline_save_but_render_requires_files(snapshot):
    project, sequences = snapshot
    sequences[0].frames[0].unlink()
    rendering.validate_project_sources(project, sequences)
    with pytest.raises(ValueError, match="Source frame is missing"):
        rendering.validate_project_sources(project, sequences, check_files=True)


@pytest.mark.parametrize("overwrite", [False, True])
def test_combined_permission_reaches_worker_and_every_manifest_clip(snapshot, tmp_path, monkeypatch, overwrite):
    monkeypatch.setattr(combined, "native_command", native_command)
    project, sequences = snapshot
    project = replace(project, combine_sequences=True)
    destination = tmp_path / "out"
    destination.mkdir()
    path, = rendering.planned_outputs(project, sequences, destination)
    if overwrite:
        path.write_bytes(b"previous")
    def action(command):
        permission = "1" if overwrite else "0"
        assert command[command.index("--overwrite") + 1] == permission
        data = Path(command[command.index("--combined") + 1]).read_bytes()
        offset, count = 8, 0
        while offset < len(data):
            size, = struct.unpack_from("<I", data, offset)
            offset += 4
            args = data[offset:offset + size].decode().split("\0")[:-1]
            assert args[args.index("--overwrite") + 1] == permission
            offset += size
            count += 1
        assert count == 2
        return publish_native(command)
    result = rendering.render_project(project, sequences, destination, Runner(action), tmp_path / "cache", overwrite=overwrite)
    assert result.success and len(result.completed) == 1
    assert path.read_bytes() == b"finished"
    assert not list((tmp_path / "cache").iterdir())


def test_queued_cancellation_and_validation_failure_are_explicit(snapshot, tmp_path):
    project, sequences = snapshot
    runner = Runner()
    runner.cancel()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert result.cancelled and not result.success and not runner.commands
    result = rendering.render_project(replace(project, selected_sequences=()), sequences, tmp_path, Runner(), tmp_path / "cache")
    assert not result.success and "No sequences selected" in result.message


def test_deflicker_replanning_preserves_no_overwrite_and_closes_session(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    project = replace(project, selected_sequences=project.selected_sequences[:1],
                      settings=replace(project.settings, deflicker_enabled=True))
    calls = []
    class Exposure:
        def prepare(self, *args): calls.append("prepare")
        def verify(self, runner): calls.append("verify")
        def close(self): calls.append("close")
    monkeypatch.setattr(rendering, "ExposureSession", Exposure)
    monkeypatch.setattr(rendering, "native_command", native_command)
    runner = Runner(publish_native)
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert result.success and calls == ["prepare", "verify", "close"]
    assert all(cmd[cmd.index("--overwrite") + 1] == "0" for cmd in runner.commands)


def test_cropped_fallback_requires_native_bounds_checks(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    project = replace(project, crops=((project.selected_sequences[0], Crop(True, 20, 0, 60, 50)),))
    monkeypatch.setattr(rendering, "native_command", lambda seq, settings, path, fallback: fallback)
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / "cache")
    assert not result.success and "validate source bounds" in result.message
    assert not runner.commands


@pytest.mark.parametrize('combined_mode', [False, True])
def test_validation_only_preflights_without_analysis_or_publication(snapshot, tmp_path, monkeypatch, combined_mode):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined_mode,
                      settings=replace(project.settings, deflicker_enabled=True))
    monkeypatch.setattr(rendering, 'native_command', native_command)
    monkeypatch.setattr(combined, 'native_command', native_command)
    monkeypatch.setattr(rendering, 'ExposureSession', lambda: pytest.fail('Validation analyzed exposure'))
    monkeypatch.setattr(combined, 'ExposureSession', lambda: pytest.fail('Validation analyzed exposure'))
    destination = tmp_path / 'out'
    destination.mkdir()
    paths = rendering.planned_outputs(project, sequences, destination)
    for path in paths:
        path.write_bytes(b'previous export')
    events = []
    runner = Runner()
    result = rendering.render_project(project, sequences, destination, runner, tmp_path / 'cache',
                                      overwrite=True, validate_only=True, status=lambda *args: events.append(args))
    assert result.success and not result.cancelled and result.failed is None
    assert result.planned == paths and result.completed == () and result.message == 'Native preflight passed.'
    assert result.unchecked == ('Full-source decoding', 'Deflicker analysis and reference-area bounds',
                                'Final encoded size and future output writability/free space')
    assert len(runner.commands) == (1 if combined_mode else 2)
    assert all('--preflight' in command for command in runner.commands)
    assert {event[0] for event in events} == {'Checking'}
    assert all(path.read_bytes() == b'previous export' for path in paths)
    assert not list((tmp_path / 'cache').glob('combined-*'))
    assert not list(destination.glob('.ptm-job-*'))


@pytest.mark.parametrize('combined_mode', [False, True])
@pytest.mark.parametrize('failure', ['worker', 'cancel'])
def test_validation_failure_and_cancellation_report_plan_without_completed_files(snapshot, tmp_path, monkeypatch,
                                                                                 combined_mode, failure):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined_mode)
    monkeypatch.setattr(rendering, 'native_command', native_command)
    monkeypatch.setattr(combined, 'native_command', native_command)
    def action(command):
        assert '--preflight' in command
        if failure == 'cancel':
            runner.cancel()
            return 0  # A cancellation racing a successful check must still win.
        return 1
    runner = Runner(action)
    destination = tmp_path / 'out'
    result = rendering.render_project(project, sequences, destination, runner, tmp_path / 'cache', validate_only=True)
    assert not result.success and result.cancelled == (failure == 'cancel')
    assert result.unchecked == ('Full-source decoding', 'Deflicker analysis and reference-area bounds',
                                'Final encoded size and future output writability/free space')
    assert not result.completed and result.failed in result.planned
    assert result.planned == rendering.planned_outputs(project, sequences, destination)
    assert len(runner.commands) == 1 and not any(path.exists() for path in result.planned)
    assert not list((tmp_path / 'cache').glob('combined-*'))


def test_validation_requires_native_and_does_not_run_fallback(snapshot, tmp_path, monkeypatch):
    project, sequences = snapshot
    monkeypatch.setattr(rendering, 'native_command', lambda seq, settings, path, fallback: fallback)
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path / 'out', runner, tmp_path / 'cache', validate_only=True)
    assert not result.success and 'requires the native renderer' in result.message
    assert result.planned and not result.completed and not runner.commands
    assert 'Deflicker analysis and reference-area bounds' in result.unchecked


@pytest.mark.parametrize('combined_mode', [False, True])
def test_validation_refuses_implicit_overwrite_before_launch(snapshot, tmp_path, monkeypatch, combined_mode):
    project, sequences = snapshot
    project = replace(project, combine_sequences=combined_mode)
    paths = rendering.planned_outputs(project, sequences, tmp_path)
    paths[0].write_bytes(b'previous')
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / 'cache', validate_only=True)
    assert not result.success and result.failed == paths[0]
    assert result.planned == paths and 'explicitly allow overwrite' in result.message
    assert not runner.commands and paths[0].read_bytes() == b'previous'


@pytest.mark.parametrize('value', [None, 0, 1, 'true'])
def test_validation_mode_requires_boolean(snapshot, tmp_path, value):
    project, sequences = snapshot
    runner = Runner()
    result = rendering.render_project(project, sequences, tmp_path, runner, tmp_path / 'cache', validate_only=value)
    assert not result.success and 'Validation mode must be true or false' in result.message
    assert not result.planned and not runner.commands and not result.unchecked
    with pytest.raises(ValueError, match='Validation mode must be true or false'):
        combined.render_combined(project, sequences, tmp_path, runner, tmp_path / 'cache', validate_only=value)


def test_only_one_export_runs_per_machine(tmp_path, monkeypatch):
    """Audit 2026-12-02 #3: GUI, CLI and MCP exports share one cross-process lock; validation does not need it."""
    import fcntl, os
    from types import SimpleNamespace
    import threading
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    calls = []
    monkeypatch.setattr(rendering, "_render_project", lambda *a, **k: calls.append(k.get("validate_only")) or "rendered")
    lock = rendering._export_lock_path(); lock.parent.mkdir(parents=True, exist_ok=True)
    other = os.open(lock, os.O_RDWR | os.O_CREAT)  # another process's export holds the lock
    fcntl.flock(other, fcntl.LOCK_EX)
    runner = SimpleNamespace(_cancelled=threading.Event())
    try:
        blocked = rendering.render_project(None, [], tmp_path, runner, tmp_path)
        assert not blocked.success and "Another export is running" in blocked.message and calls == []
        assert rendering.render_project(None, [], tmp_path, runner, tmp_path, validate_only=True) == "rendered"
    finally:
        os.close(other)
    assert rendering.render_project(None, [], tmp_path, runner, tmp_path) == "rendered"
    assert calls == [True, False]


@pytest.mark.parametrize('bad_lock', ['link', 'hardlink', 'fifo', 'parent'])
def test_unavailable_machine_lock_does_not_start_a_delivery(tmp_path, monkeypatch, bad_lock):
    import os
    target = tmp_path / 'keep'
    target.write_bytes(b'preserved')
    lock = tmp_path / 'export.lock'
    if bad_lock == 'link':
        lock.symlink_to(target)
    elif bad_lock == 'hardlink':
        lock.hardlink_to(target)
    elif bad_lock == 'fifo':
        os.mkfifo(lock)
    else:
        lock = target / 'blocked'
    monkeypatch.setattr(rendering, '_export_lock_path', lambda: lock)
    monkeypatch.setattr(rendering, '_render_project', lambda *_a, **_kw: pytest.fail('started delivery'))
    result = rendering.render_project(None, [], tmp_path, None, tmp_path)
    assert not result.success and 'lock' in result.message and target.read_bytes() == b'preserved'
