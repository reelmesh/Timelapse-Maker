"""Shared metadata and bounded source-pixel inspection reach both headless adapters."""
import json
import subprocess
import sys
import threading

import pytest

from timelapse_maker import automation, cli, jobs
from timelapse_maker.metadata import inspect_file
from timelapse_maker.operations import ConflictError
from timelapse_maker.project import load_project
from test_frame_preview import png


@pytest.fixture
def project(tmp_path, capsys):
    root = tmp_path / "photos"; root.mkdir()
    for index in range(3):
        (root / f"A{index:03}.png").write_bytes(png())
    path = tmp_path / "project.tlmaker"
    assert cli.main(["create", str(path), "--input", str(root), "--json"]) == 0
    capsys.readouterr()
    return path, load_project(path).clips[0].id


def test_metadata_gui_operation_cli_and_mcp_are_equal_and_read_only(project, tmp_path, capsys):
    path, clip_id = project
    before = path.read_bytes()
    expected = inspect_file(tmp_path / "photos" / "A001.png")
    assert cli.main(["frame-inspect", str(path), "--clip", clip_id, "--source-index", "1", "--json"]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert all(inspected[key] == value for key, value in expected.items())
    assert inspected["source_index"] == 1 and inspected["clip_id"] == clip_id
    service = automation.AutomationService([tmp_path], [tmp_path], tmp_path / "cache")
    try:
        opened = service.project_open(str(path))
        arguments = {"session_id": opened["session_id"], "expected_revision": opened["revision"], "clip_id": clip_id}
        result = service.call("frame_inspect", {**arguments, "source_index": 1})
        assert result == {"revision": opened["revision"], **inspected}
        assert service.project_inspect(opened["session_id"]) == opened
        with pytest.raises(ConflictError):
            service.call("frame_inspect", {**arguments, "expected_revision": opened["revision"] + 1})
        for index in (-1, 3, True, 1.0):
            with pytest.raises(ValueError):
                service.call("frame_inspect", {**arguments, "source_index": index})
    finally:
        service.close()
    assert path.read_bytes() == before


def test_metadata_rechecks_symlink_scope_before_reading(project, tmp_path):
    path, clip_id = project
    outside = tmp_path / "outside"; outside.mkdir()
    source = tmp_path / "photos" / "A001.png"
    secret = outside / "secret.png"; secret.write_bytes(png())
    service = automation.AutomationService([source.parent], [tmp_path / "photos"], source.parent / "cache")
    try:
        created = service.project_create(str(source.parent))
        clip_id = created["clips"][0]["id"]
        source.unlink(); source.symlink_to(secret)
        with pytest.raises(PermissionError):
            service.call("frame_inspect", {"session_id": created["session_id"],
                "expected_revision": created["revision"], "clip_id": clip_id, "source_index": 1})
    finally:
        service.close()


def test_metadata_offline_and_unknown_clip_do_not_change_project(project, tmp_path, capsys):
    path, clip_id = project
    before = path.read_bytes()
    assert cli.main(["frame-inspect", str(path), "--clip", "unknown", "--json"]) == 1
    assert "Unknown" in capsys.readouterr().out
    (tmp_path / "photos" / "A001.png").unlink()
    assert cli.main(["frame-inspect", str(path), "--clip", clip_id, "--json"]) == 1
    assert "offline" in capsys.readouterr().out.lower()
    assert path.read_bytes() == before


def test_cli_preview_shared_region_and_atomic_overwrite(project, tmp_path, capsys, monkeypatch):
    path, clip_id = project
    destination = tmp_path / "preview.png"
    calls = []
    def preview(current, sequence, cache, runner, **kwargs):
        calls.append(kwargs)
        return {"source_path": str(sequence.frames[0]), "width": 4, "height": 2}, png(4, 2)
    monkeypatch.setattr(cli, "frame_preview", preview)
    command = ["frame-preview", str(path), "--clip", clip_id, "--output", str(destination),
               "--source", "--region", "1", "2", "4", "2", "--json"]
    assert cli.main(command) == 0
    assert calls[0]["region"] == [1, 2, 4, 2] and calls[0]["view"] == "source"
    assert destination.read_bytes() == png(4, 2)
    assert json.loads(capsys.readouterr().out)["destination"] == str(destination)
    destination.write_bytes(b"previous")
    assert cli.main(command) == 1
    capsys.readouterr()
    assert destination.read_bytes() == b"previous" and len(calls) == 1
    monkeypatch.setattr(cli, "frame_preview", lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("worker failed")))
    assert cli.main([*command, "--overwrite"]) == 1
    capsys.readouterr()
    assert destination.read_bytes() == b"previous"
    monkeypatch.setattr(cli, "frame_preview", preview)
    assert cli.main([*command, "--overwrite"]) == 0
    capsys.readouterr()
    assert destination.read_bytes() == png(4, 2)
    assert not list(tmp_path.glob(".preview.png.*.tmp"))


@pytest.mark.parametrize('change', ['new', 'edited', 'source', 'folder'])
def test_preview_overwrite_stays_bound_to_the_reviewed_file(project, tmp_path, capsys, monkeypatch, change):
    path, clip_id = project
    folder = tmp_path / 'inspection'
    folder.mkdir()
    destination = folder / 'preview.png'
    if change in ('edited', 'source'):
        destination.write_bytes(b'prior file')
    def preview(current, sequence, cache, runner, **kwargs):
        if change == 'source':
            frame = sequence.frames[0]
            frame.rename(frame.with_suffix('.original'))
            frame.symlink_to(destination)
        elif change == 'folder':
            folder.rename(tmp_path / 'old')
            folder.mkdir()
        else:
            destination.write_bytes(b'new contents')
        return {'source_path': str(sequence.frames[0])}, png()
    monkeypatch.setattr(cli, 'frame_preview', preview)
    assert cli.main(['frame-preview', str(path), '--clip', clip_id, '--output', str(destination),
                     '--overwrite', '--json']) == 1
    error = json.loads(capsys.readouterr().out)['error']['message']
    if change == 'source':
        assert 'source frame' in error and destination.read_bytes() == b'prior file'
    elif change == 'folder':
        assert 'changed' in error and not destination.exists()
    else:
        assert 'changed' in error and destination.read_bytes() == b'new contents'


def test_cli_preview_never_replaces_source_and_cancel_preserves_target(project, tmp_path, capsys, monkeypatch):
    path, clip_id = project
    source = tmp_path / "photos" / "A000.png"
    monkeypatch.setattr(cli, "frame_preview", lambda *args, **kwargs: pytest.fail("Source replacement reached worker"))
    assert cli.main(["frame-preview", str(path), "--clip", clip_id, "--output", str(source), "--overwrite", "--json"]) == 1
    assert "source" in capsys.readouterr().out
    destination = tmp_path / "preview.png"; destination.write_bytes(b"previous")
    def cancelled(current, sequence, cache, runner, **kwargs):
        runner.cancel()
        return {"source_path": str(source)}, png()
    monkeypatch.setattr(cli, "frame_preview", cancelled)
    assert cli.main(["frame-preview", str(path), "--clip", clip_id, "--output", str(destination), "--overwrite", "--json"]) == 130
    capsys.readouterr()
    assert destination.read_bytes() == b"previous"
    def cancelled_error(current, sequence, cache, runner, **kwargs):
        runner.cancel()
        raise ValueError("Preview cancelled.")
    monkeypatch.setattr(cli, "frame_preview", cancelled_error)
    assert cli.main(["frame-preview", str(path), "--clip", clip_id, "--output", str(destination), "--overwrite", "--json"]) == 130
    assert json.loads(capsys.readouterr().out)["error"]["type"] == "Cancelled"
    assert destination.read_bytes() == b"previous"


def test_cli_preview_protects_frames_in_an_offline_recorded_clip(project, tmp_path, capsys, monkeypatch):
    path, clip_id = project
    source = tmp_path / "photos"
    for index in range(3):
        (source / f"B{index:03}.png").write_bytes(png())
    # Save both sequence identities before B becomes incomplete/offline.
    assert cli.main(["create", str(path), "--input", str(source), "--overwrite", "--json"]) == 0
    created = json.loads(capsys.readouterr().out)
    clip_id = next(clip["id"] for clip in created["clips"] if clip["reference"]["prefix"] == "A")
    (source / "B001.png").unlink()
    target = source / "B000.png"
    original = target.read_bytes()
    monkeypatch.setattr(cli, "frame_preview", lambda *args, **kwargs: pytest.fail("Offline source replacement reached worker"))
    assert cli.main(["frame-preview", str(path), "--clip", clip_id, "--output", str(target), "--overwrite", "--json"]) == 1
    assert "source" in capsys.readouterr().out and target.read_bytes() == original


def test_preview_job_freezes_region_before_worker_runs(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()
    observed = []
    def preview(*args, region=None, **kwargs):
        started.set(); assert release.wait(3)
        observed.append(region)
        return {"mime_type": "image/png"}, png()
    monkeypatch.setattr(jobs, "frame_preview", preview)
    manager = jobs.JobManager(tmp_path / "cache")
    try:
        region = [1, 2, 4, 2]
        result = manager.start_preview(None, None, view="source", region=region)
        assert started.wait(3)
        region[0] = 999
        release.set(); manager._thread.join(3)
        assert manager.status(result["id"])["state"] == "succeeded"
        assert observed == [(1, 2, 4, 2)]
    finally:
        release.set(); manager.close()


def test_mcp_region_request_rejects_bad_view_and_passes_immutable_region(project, tmp_path, monkeypatch):
    path, clip_id = project
    service = automation.AutomationService([tmp_path], [tmp_path], tmp_path / "cache")
    calls = []
    monkeypatch.setattr(service.jobs, "start_preview", lambda *args, **kwargs: calls.append(kwargs) or {"id": "preview"})
    try:
        opened = service.project_open(str(path))
        args = {"session_id": opened["session_id"], "expected_revision": opened["revision"], "clip_id": clip_id}
        with pytest.raises(ValueError, match="source or output"):
            service.call("frame_preview", {**args, "view": "invalid", "region": [1, 2, 4, 2]})
        with pytest.raises(ValueError, match="region"):
            service.call("frame_preview", {**args, "view": "source", "region": [True, 2, 4, 2]})
        assert calls == []
        result = service.call("frame_preview", {**args, "view": "source", "region": [1, 2, 4, 2]})
        assert result == {"id": "preview"}
        service.call("frame_preview", {**args, "region": [1, 2, 4, 2]})
        assert calls == [{"view": view, "output_frame": 0, "region": (1, 2, 4, 2)}
                         for view in ("source", "output")]
        assert service.project_inspect(opened["session_id"]) == opened
    finally:
        service.close()


def test_inspector_commands_remain_headless(project):
    path, clip_id = project
    code = """
import sys
sys.modules["mcp"] = sys.modules["pydantic"] = None
from timelapse_maker.cli import main
path, clip_id = sys.argv[1:]
assert main(["inspect", path, "--json"]) == 0
assert main(["timeline-inspect", path, "--clip", clip_id, "--json"]) == 0
assert main(["frame-inspect", path, "--clip", clip_id, "--json"]) == 0
assert not any(name == 'gi' or name.startswith('gi.') for name in sys.modules)
"""
    result = subprocess.run([sys.executable, "-c", code, str(path), clip_id], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_headless_automation_inspects_without_settings_and_can_restore_history_without_gi(project, tmp_path):
    from dataclasses import replace
    from timelapse_maker.operations import ProjectSession
    from timelapse_maker.project import save_project
    from timelapse_maker.versions import VersionLimits

    path, clip_id = project
    plain = tmp_path / "plain.tlmaker"
    save_project(load_project(path), plain)
    session = ProjectSession.open(path, limits=VersionLimits(history=0))
    session.commit(replace(session.current, notes="Blue hour"))
    session.save(limits=VersionLimits())
    code = """
import sys
from pathlib import Path
sys.modules["mcp"] = sys.modules["pydantic"] = None
from timelapse_maker import mcp_server
from timelapse_maker.automation import AutomationService
plain, edited, clip_id = sys.argv[1:]
root = Path(plain).parent
server = AutomationService([], [root], root / "cache")
try:
    opened = server.project_open(plain)
    frame = server.frame_inspect(opened["session_id"], opened["revision"], clip_id)
    assert frame["clip_id"] == clip_id
    assert not any(name == 'gi' or name.startswith('gi.') for name in sys.modules)
    sys.modules["gi"] = None
    opened = server.project_open(edited)
    assert opened["project"]["notes"] == "Blue hour"
    previous = server.project_history(opened["session_id"], opened["revision"], "undo")
    assert previous["project"]["notes"] == ""
finally:
    server.close()
"""
    result = subprocess.run([sys.executable, "-c", code, str(plain), str(path), clip_id],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_mcp_region_arguments_are_strict():
    pytest.importorskip("pydantic")
    from pydantic import ValidationError
    from timelapse_maker.mcp_server import argument_models
    models, _ = argument_models()
    base = {"session_id": "one", "expected_revision": 0, "clip_id": "clip"}
    assert models["frame_inspect"].model_validate(base).source_index == 0
    assert models["frame_preview"].model_validate({**base, "view": "source", "region": [0, 1, 2, 3]}).region == [0, 1, 2, 3]
    for region in ([0, 1, 2], [0, 1, 2, 3, 4], [True, 1, 2, 3], ["0", 1, 2, 3]):
        with pytest.raises(ValidationError):
            models["frame_preview"].model_validate({**base, "region": region})
