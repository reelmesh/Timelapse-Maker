"""All save adapters reject non-project destinations before touching files."""
from dataclasses import replace
from io import StringIO
import json
import os
import sys

import pytest

from timelapse_maker import cli
from timelapse_maker.automation import AutomationService
from timelapse_maker.operations import ConflictError, ProjectFile
from timelapse_maker.project import Project, load_project, save_project


@pytest.mark.parametrize("name", ["clip.mp4", "project", "project.TLMAKER"])
@pytest.mark.parametrize("existing", [False, True])
def test_direct_save_rejects_extension_without_artifacts(tmp_path, name, existing):
    path = tmp_path / name
    if existing:
        path.write_bytes(b"original exported video")
    before = set(tmp_path.iterdir())
    binding = ProjectFile(path)
    with pytest.raises(ValueError, match=r"\.tlmaker extension"):
        binding.save(Project(), overwrite=True)
    assert set(tmp_path.iterdir()) == before
    if existing:
        assert path.read_bytes() == b"original exported video"
    assert not binding.loaded and binding.fingerprint is None


@pytest.mark.parametrize("existing", [False, True])
def test_cli_create_rejects_video_destination(tmp_path, capsys, existing):
    path = tmp_path / "clip.mp4"
    if existing:
        path.write_bytes(b"original exported video")
    before = set(tmp_path.iterdir())
    assert cli.main(["create", str(path), "--overwrite", "--json"]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["type"] == "ValueError" and ".tlmaker extension" in error["message"]
    assert set(tmp_path.iterdir()) == before
    if existing:
        assert path.read_bytes() == b"original exported video"


def test_cli_edit_cannot_save_loaded_project_with_wrong_extension(tmp_path, capsys, monkeypatch):
    path = tmp_path / "old-project.mp4"
    save_project(Project(), path)
    original = path.read_bytes()
    before = set(tmp_path.iterdir())
    monkeypatch.setattr(sys, "stdin", StringIO('{"settings":{"output_fps":30}}'))
    assert cli.main(["edit", str(path), "--patch", "-", "--json"]) == 1
    assert ".tlmaker extension" in json.loads(capsys.readouterr().out)["error"]["message"]
    assert path.read_bytes() == original and set(tmp_path.iterdir()) == before


def test_cli_valid_extension_create_and_save_roundtrip(tmp_path, capsys, monkeypatch):
    path = tmp_path / "project.tlmaker"
    assert cli.main(["create", str(path), "--json"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", StringIO('{"settings":{"output_fps":30}}'))
    assert cli.main(["edit", str(path), "--patch", "-", "--json"]) == 0
    assert load_project(path).settings.output_fps == 30


@pytest.mark.parametrize("deleted", [False, True])
def test_loaded_save_recreates_deleted_file_but_rejects_changed_file(tmp_path, deleted):
    path = tmp_path / "project.tlmaker"
    binding = ProjectFile(path)
    binding.save(Project())
    fingerprint = binding.fingerprint
    if deleted:
        path.unlink()
    else:
        save_project(replace(Project(), output_folder="another writer"), path)
    if deleted:
        binding.save(Project(), overwrite=True)
        assert load_project(path) == Project()
        assert binding.loaded
        return
    original = path.read_bytes()
    with pytest.raises(ConflictError, match="changed on disk"):
        binding.save(Project(), overwrite=True)
    assert binding.loaded and binding.fingerprint == fingerprint
    assert (None if not path.exists() else path.read_bytes()) == original


def test_mcp_project_save_rejects_video_and_accepts_project(tmp_path):
    pytest.importorskip("mcp.server.lowlevel")
    import anyio
    from mcp import Client
    from timelapse_maker.mcp_server import create_server

    service = AutomationService([tmp_path], [tmp_path], tmp_path / "cache")
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"original exported video")

    async def check():
        async with Client(create_server(service), read_timeout_seconds=3) as client:
            created = await client.call_tool("project_create", {})
            assert not created.is_error, created
            state = created.structured_content
            args = {"session_id": state["session_id"], "expected_revision": state["revision"],
                    "path": str(path), "overwrite": True}
            before = set(tmp_path.rglob("*"))
            denied = await client.call_tool("project_save", args)
            assert denied.is_error
            error = denied.structured_content["error"]
            assert error["type"] == "ValueError" and ".tlmaker extension" in error["message"]
            assert path.read_bytes() == b"original exported video"
            assert set(tmp_path.rglob("*")) == before
            session = service.sessions[state["session_id"]]
            assert session.file is None and session.revision == state["revision"]
            valid = tmp_path / "project.tlmaker"
            saved = await client.call_tool("project_save", {**args, "path": str(valid)})
            assert not saved.is_error, saved
            assert load_project(valid) == session.current

    try:
        anyio.run(check)
    finally:
        service.close()


@pytest.fixture
def guarded_live(tmp_path, monkeypatch):
    if not os.environ.get("PTM_TEST_RENDERER"):
        pytest.skip("requires guarded native worker and real GTK display")
    from timelapse_maker.app import Gdk
    if Gdk.Display.get_default() is None:
        pytest.skip("requires a GTK display")
    from test_gui_session_integration import live
    yield from live.__wrapped__(tmp_path, monkeypatch)


def test_gui_bridge_save_preserves_video_and_binding(guarded_live, tmp_path):
    from test_gui_actions_integration import file_args, finished

    window, endpoint, call, background = guarded_live
    destination = tmp_path / "destination"
    destination.mkdir()
    valid = destination / "project.tlmaker"
    saved = finished(call, call("file", file_args(call(), "save", valid)))
    assert saved["state"] == "succeeded", saved
    binding, project = window._project_file, window.saved_project
    path = destination / "clip.mp4"
    path.write_bytes(b"original exported video")
    before = set(destination.iterdir())
    denied = finished(call, call("file", file_args(call(), "save", path, overwrite=True)))
    assert denied["state"] == "failed", denied
    assert ".tlmaker extension" in denied["result"]["message"]
    assert path.read_bytes() == b"original exported video"
    assert set(destination.iterdir()) == before
    assert window._project_file is binding and window.project_path == valid
    assert window.saved_project == project and not window._saving
    retried = finished(call, call("file", file_args(call(), "save")))
    assert retried["state"] == "succeeded", retried
