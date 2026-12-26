"""Headless contracts for running-GUI file, playback and export adapters."""
import json

import pytest

from timelapse_maker import gui_bridge as bridge
from timelapse_maker.automation import AutomationService, TOOLS
from timelapse_maker.cli import main
from timelapse_maker.operations import ConflictError


REVISION = {"session_id": "gui-session", "expected_revision": 17}
FILE = {**REVISION, "action": "save", "path": None, "overwrite": False, "allow_upgrade": False,
        "discard": False, "review": None, "choices": None}


@pytest.mark.parametrize("action,arguments", [
    ("file", FILE),
    ("file", {**FILE, "action": "open", "path": "/project.tlmaker", "discard": True}),
    ("file", {**FILE, "action": "import", "path": "/photos"}),
    ("file", {**FILE, "action": "add", "path": "/photos"}),
    ("file", {**FILE, "allow_upgrade": True}),
    ("file", {**FILE, "action": "new"}),
    ("file", {**FILE, "action": "relink_review", "path": "/new", "review": {"old_path": "/old"}}),
    ("file", {**FILE, "action": "relink", "review": {"token": "review"}, "choices": {"clip": "/new"}}),
    ("playback", {**REVISION, "action": "start"}),
    ("playback", {**REVISION, "action": "stop"}),
    ("export", {**REVISION, "action": "start", "overwrite": True}),
    ("export", {**REVISION, "action": "cancel", "overwrite": False}),
    ("operation", {"operation_id": "operation"}),
])
def test_service_and_mcp_forward_exact_bridge_contract(tmp_path, monkeypatch, action, arguments):
    calls = []

    def request(socket, operation, values, scope):
        bridge.validate_arguments(operation, values)
        calls.append((operation, values, scope))
        return {"id": "operation", "state": "running"}

    monkeypatch.setattr(bridge, "gui_request", request)
    service = AutomationService([], [tmp_path], tmp_path / "cache", gui_socket=tmp_path / "socket")
    try:
        name = "gui_" + action
        assert name in TOOLS
        assert service.call(name, arguments) == {"id": "operation", "state": "running"}
        assert calls == [(action, arguments, service.scope)]
        pytest.importorskip("pydantic")
        from timelapse_maker.mcp_server import argument_models
        assert argument_models()[0][name].model_validate(arguments).model_dump() == arguments
    finally:
        service.close()


@pytest.mark.parametrize("action,arguments", [
    ("file", {**FILE, "overwrite": 1}),
    ("file", {**FILE, "discard": "false"}),
    ("file", {**FILE, "allow_upgrade": "yes"}),
    ("file", {**FILE, "path": 4}),
    ("file", {**FILE, "review": []}),
    ("file", {**FILE, "choices": {"clip": 3}}),
    ("file", {**FILE, "action": "delete"}),
    ("file", {**FILE, "expected_revision": True}),
    ("file", {**FILE, "unknown": True}),
    ("playback", {**REVISION, "action": "toggle"}),
    ("export", {**REVISION, "action": "start", "overwrite": "yes"}),
    ("operation", {"operation_id": ""}),
    ("operation", {"operation_id": 1}),
    ("operation", {"operation_id": "operation", **REVISION}),
])
def test_bridge_and_mcp_reject_invalid_arguments(action, arguments):
    with pytest.raises(ValueError):
        bridge.validate_arguments(action, arguments)
    pytest.importorskip("pydantic")
    from timelapse_maker.mcp_server import argument_models
    with pytest.raises(ValueError):
        argument_models()[0]["gui_" + action].model_validate(arguments)


@pytest.mark.parametrize("action,options,expected", [
    ("file", ["--action", "save"], FILE),
    ("file", ["--action", "save", "--allow-upgrade"], {**FILE, "allow_upgrade": True}),
    ("file", ["--action", "add", "--path", "/photos"], {**FILE, "action": "add", "path": "/photos"}),
    ("file", ["--action", "open", "--path", "/project.tlmaker", "--discard"],
     {**FILE, "action": "open", "path": "/project.tlmaker", "discard": True}),
    ("playback", ["--action", "start"], {**REVISION, "action": "start"}),
    ("export", ["--action", "start", "--overwrite"], {**REVISION, "action": "start", "overwrite": True}),
    ("export", ["--action", "cancel"], {**REVISION, "action": "cancel", "overwrite": False}),
    ("operation", ["--operation-id", "operation"], {"operation_id": "operation"}),
])
def test_cli_maps_gui_actions(tmp_path, monkeypatch, capsys, action, options, expected):
    calls = []

    def request(socket, operation, arguments, scope):
        bridge.validate_arguments(operation, arguments)
        calls.append((operation, arguments))
        return {"id": "operation", "state": "running"}

    monkeypatch.setattr(bridge, "gui_request", request)
    args = ["gui-" + action, "--socket", str(tmp_path / "socket"), "--write-root", str(tmp_path)]
    if action != "operation":
        args += ["--session", REVISION["session_id"], "--expected-revision", str(REVISION["expected_revision"])]
    assert main(args + options) == 0
    assert json.loads(capsys.readouterr().out) == {"id": "operation", "state": "running"}
    assert calls == [(action, expected)]


def test_cli_scoped_bounded_relink_json_and_stale_forwarding(tmp_path, monkeypatch, capsys):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    review = allowed / "review.json"
    choices = allowed / "choices.json"
    review.write_text(json.dumps({"token": "review"}))
    choices.write_text(json.dumps({"clip": str(allowed)}))
    calls = []

    def request(socket, action, arguments, scope):
        bridge.validate_arguments(action, arguments)
        calls.append(arguments)
        raise ConflictError("stale GUI revision")

    monkeypatch.setattr(bridge, "gui_request", request)
    args = ["gui-file", "--json", "--socket", str(allowed / "socket"), "--write-root", str(allowed),
            "--session", REVISION["session_id"], "--expected-revision", "17", "--action", "relink",
            "--choices", str(choices)]
    assert main(args + ["--review", str(review)]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["type"] == "ConflictError"
    assert calls == [{**FILE, "action": "relink", "review": {"token": "review"}, "choices": {"clip": str(allowed)}}]
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    assert main(args + ["--review", str(outside)]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["type"] == "PermissionError"
    monkeypatch.setattr(bridge, "MAX_MESSAGE_BYTES", 32)
    review.write_text(" " * 33)
    assert main(args + ["--review", str(review)]) == 1
    assert "exceeds" in json.loads(capsys.readouterr().out)["error"]["message"]
    assert len(calls) == 1
