import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import socket
import stat
import struct
import tempfile
import time

import pytest

from timelapse_maker.access import FileScope
from timelapse_maker import gui_bridge as bridge


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nGQAAAAASUVORK5CYII="


@pytest.fixture
def private():
    # Unix socket path length is smaller than pytest's repository fixture paths.
    with tempfile.TemporaryDirectory(prefix="ptm-gui-") as directory:
        yield Path(directory)


def test_dispatch_is_scheduled_and_scope_is_forwarded(private):
    callbacks = queue.Queue()
    requests = []
    server = bridge.GuiServer(private / "socket", lambda request: requests.append(request) or {"revision": 2}, callbacks.put, scope=FileScope([], [private])).start()
    scope = FileScope([], [private])
    try:
        assert stat.S_IMODE(server.path.stat().st_mode) == 0o600
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(bridge.gui_request, server.path, "inspect", {}, scope)
            callback = callbacks.get(timeout=2)
            assert not requests and not future.done()
            assert callback() is False
            assert future.result(timeout=2) == {"revision": 2}
        assert requests == [{"action": "inspect", "arguments": {}, "read_roots": [str(private)], "write_roots": [str(private)]}]
    finally:
        server.close()
    assert not server.path.exists()


@pytest.mark.parametrize("cancel", ["timeout", "close"])
def test_expired_or_closed_callback_cannot_mutate_later(private, monkeypatch, cancel):
    monkeypatch.setattr(bridge, "REQUEST_TIMEOUT", 0.15)
    callbacks = queue.Queue()
    changes = []
    server = bridge.GuiServer(private / "socket", lambda request: changes.append(request), callbacks.put, scope=FileScope([], [private])).start()
    try:
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(bridge.gui_request, server.path, "inspect", {}, FileScope([], [private]))
            callback = callbacks.get(timeout=2)
            if cancel == "close":
                server.close()
            with pytest.raises((TimeoutError, RuntimeError)):
                future.result(timeout=2)
            callback()
            assert not changes
    finally:
        server.close()


def test_existing_endpoint_is_not_replaced_and_only_owned_socket_removed(private):
    server = bridge.GuiServer(private / "socket", lambda request: {}, lambda callback: None, scope=FileScope([], [private])).start()
    inode = server.path.stat().st_ino
    try:
        with pytest.raises(OSError):
            bridge.GuiServer(server.path, lambda request: {}, lambda callback: None, scope=FileScope([], [private])).start()
        assert server.path.stat().st_ino == inode
        server.path.unlink()
        server.path.write_text("replacement")
        server.close()
        assert server.path.read_text() == "replacement"
    finally:
        server.close()


@pytest.mark.parametrize("finish", ["disconnect", "extra_message"])
def test_disconnected_or_extra_message_request_never_executes(private, finish):
    callbacks = queue.Queue()
    changes = []
    server = bridge.GuiServer(private / "socket", lambda request: changes.append(request), callbacks.put, scope=FileScope([], [private])).start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(server.path))
            envelope = {"action": "inspect", "arguments": {}, "read_roots": [], "write_roots": [str(private)]}
            bridge._send(client, envelope)
            callback = callbacks.get(timeout=2)
            if finish == "disconnect":
                client.close()
            else:
                bridge._send(client, envelope)
            callback()
            assert not changes
    finally:
        server.close()


def test_private_absolute_non_symlink_endpoint_required(private):
    with pytest.raises(ValueError, match="absolute"):
        bridge.GuiServer("relative/socket", None, None, scope=FileScope([], [private]))
    exposed = private / "exposed"
    exposed.mkdir(mode=0o755)
    with pytest.raises(PermissionError, match="0700"):
        bridge.GuiServer(exposed / "socket", None, None, scope=FileScope([], [private]))
    linked = private / "linked"
    linked.symlink_to(private, target_is_directory=True)
    assert bridge._endpoint(linked / "socket", create=True) == private / "socket"
    exposed_link = private / "exposed-link"
    exposed_link.symlink_to(exposed, target_is_directory=True)
    with pytest.raises(PermissionError, match="0700"):
        bridge._endpoint(exposed_link / "socket", create=True)
    endpoint = private / "socket"
    endpoint.symlink_to(private / "elsewhere")
    with pytest.raises(ValueError, match="symlink"):
        bridge.GuiServer(endpoint, None, None, scope=FileScope([], [private]))


def test_foreign_peer_rejected():
    class Connection:
        def getsockopt(self, *args):
            return struct.pack("3i", os.getpid(), os.getuid() + 1, os.getgid())

    with pytest.raises(PermissionError, match="same user"):
        bridge._peer(Connection())


def test_oversized_request_never_dispatches(private):
    callbacks = []
    server = bridge.GuiServer(private / "socket", None, callbacks.append, scope=FileScope([], [private])).start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(server.path))
            client.sendall(struct.pack("!I", bridge.MAX_MESSAGE_BYTES + 1))
            response = bridge._receive(client)
        assert response["error"]["type"] == "ValueError"
        assert not callbacks
    finally:
        server.close()


@pytest.mark.parametrize("action,arguments", [
    ("inspect", {"extra": True}), ("unknown", {}),
    ("edit", {"session_id": "one", "expected_revision": True, "patch": {}}),
    ("history", {"session_id": "one", "expected_revision": 0, "action": "clear"}),
    ("capture", {"session_id": "one", "expected_revision": 0, "expected_view_revision": 1, "view": "output"}),
    ("viewer", {"session_id": "one", "expected_revision": 0, "expected_view_revision": "v", "patch": {"execute": "anything"}}),
    ("viewer", {"session_id": "one", "expected_revision": 0, "expected_view_revision": "v", "patch": {"frame": True}}),
    ("viewer", {"session_id": "one", "expected_revision": 0, "expected_view_revision": "v", "patch": {"pan": [float("inf"), 0]}}),
])
def test_strict_request_arguments(action, arguments):
    with pytest.raises(ValueError):
        bridge.validate_arguments(action, arguments)


def test_bridge_accepts_deliver_workspace():
    arguments = dict(session_id='gui', expected_revision=0, expected_view_revision='v')
    bridge.validate_arguments('viewer', dict(arguments, patch={'workspace': 'Export'}))
    with pytest.raises(ValueError, match='workspace'):
        bridge.validate_arguments('viewer', dict(arguments, patch={'workspace': 'Unknown'}))


def test_conflict_type_preserved(private):
    from timelapse_maker.operations import ConflictError

    def fail(request):
        raise ConflictError("stale revision")

    server = bridge.GuiServer(private / "socket", fail, lambda callback: callback(), scope=FileScope([], [private])).start()
    try:
        with pytest.raises(ConflictError, match="stale revision"):
            bridge.gui_request(server.path, "inspect", {}, FileScope([], [private]))
    finally:
        server.close()


def test_png_limit_and_signature():
    assert bridge.capture_png({"png_base64": PNG, "mime_type": "image/png"}) == base64.b64decode(PNG)
    for value in ("a" * (bridge.MAX_PNG_BYTES * 2), base64.b64encode(b"not png").decode()):
        with pytest.raises(ValueError):
            bridge.capture_png({"png_base64": value, "mime_type": "image/png"})


def test_service_bridge_configuration_keeps_project_sessions_independent(private, monkeypatch):
    from timelapse_maker.automation import AutomationService

    calls = []
    monkeypatch.setattr(bridge, "gui_request", lambda *args: calls.append(args) or {"session_id": "gui"})
    service = AutomationService([], [private], private / "cache", gui_socket=private / "socket")
    try:
        project = service.project_create()
        assert service.gui_inspect() == {"session_id": "gui"}
        assert set(service.sessions) == {project["session_id"]}
        assert calls[0][-1] is service.scope
        assert service.capabilities()["bridge_configured"] is True
        assert service.capabilities()["gui_attached"] is False
        service.gui_socket = None
        with pytest.raises(RuntimeError, match="No GUI bridge"):
            service.gui_inspect()
    finally:
        service.close()


def test_cli_capture_atomic_destination_and_source_protection(private, monkeypatch, capsys):
    from timelapse_maker.cli import main

    source = private / "source"
    source.mkdir()
    snapshot = {"project": {"project": {"input_folder": str(source)}, "clips": [], "path": None}}
    calls = []

    def request(path, action, arguments, scope):
        calls.append(action)
        return snapshot if action == "inspect" else {"png_base64": PNG, "mime_type": "image/png", "width": 1, "height": 1}

    monkeypatch.setattr(bridge, "gui_request", request)
    options = ["gui-capture", "--socket", str(private / "socket"), "--write-root", str(private),
               "--session", "gui", "--expected-revision", "0", "--expected-view-revision", "v", "--view", "output"]
    output = private / "capture.png"
    assert main(options + ["--destination", str(output)]) == 0
    assert output.read_bytes() == base64.b64decode(PNG)
    assert "png_base64" not in json.loads(capsys.readouterr().out)
    output.write_bytes(b"existing")
    assert main(options + ["--destination", str(output)]) == 1
    capsys.readouterr()
    assert output.read_bytes() == b"existing"
    assert main(options + ["--destination", str(output), "--overwrite"]) == 0
    capsys.readouterr()
    count = calls.count("capture")
    assert main(options + ["--destination", str(source / "photo.png"), "--overwrite"]) == 1
    assert calls.count("capture") == count


@pytest.mark.parametrize('change', ['new', 'edited', 'cache', 'source_link', 'hardlink'])
def test_cli_capture_rechecks_destination_and_source_aliases(private, monkeypatch, capsys, change):
    from timelapse_maker.cli import main

    source = private / 'source'
    source.mkdir()
    monkeypatch.setenv('XDG_CACHE_HOME', str(private / 'cache'))
    folder = private / 'cache/timelapse-maker/previews' if change == 'cache' else private
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / 'captured.png'
    frame = source / 'A001.png'
    if change != 'new':
        output.write_bytes(b'previous')
    if change == 'hardlink':
        frame.hardlink_to(output)
    else:
        frame.write_bytes(b'original')
    clip = {'reference': {'directory': str(source)}, 'source': {'frames': [[frame.name, 8]]}}
    snapshot = {'project': {'project': {'input_folder': str(source), 'clips': [clip]}, 'clips': [clip]}}
    def request(path, action, arguments, scope):
        if action == 'inspect':
            return snapshot
        if change in ('cache', 'hardlink'):
            pytest.fail('A protected destination reached the viewer.')
        if change == 'source_link':
            frame.rename(frame.with_suffix('.original'))
            frame.symlink_to(output)
        else:
            output.write_bytes(b'another application')
        return {'png_base64': PNG, 'mime_type': 'image/png', 'width': 1, 'height': 1}
    monkeypatch.setattr(bridge, 'gui_request', request)
    assert main(['gui-capture', '--socket', str(private / 'socket'), '--write-root', str(private),
                 '--session', 'gui', '--expected-revision', '0', '--expected-view-revision', 'v', '--view', 'output',
                 '--destination', str(output), '--overwrite', '--json']) == 1
    assert 'error' in json.loads(capsys.readouterr().out)
    assert output.read_bytes() == (b'another application' if change in ('new', 'edited') else b'previous')


def test_mcp_viewer_schema_and_capture_image(private):
    pytest.importorskip("mcp.server.lowlevel")
    import anyio
    from mcp import Client
    from timelapse_maker.mcp_server import argument_models, create_server

    model = argument_models()[0]["gui_viewer"]
    arguments = {"session_id": "gui", "expected_revision": 0, "expected_view_revision": "v", "patch": {"zoom": "fit"}}
    assert model.model_validate(arguments).patch.model_dump(exclude_unset=True) == {"zoom": "fit"}
    assert model.model_validate({**arguments, "patch": {"workspace": "Export"}}).patch.workspace == "Export"
    for patch in ({"unknown": 1}, {"frame": True}, {"pan": [0]}, {"workspace": "Unknown"}):
        with pytest.raises(ValueError):
            model.model_validate({**arguments, "patch": patch})

    class Service:
        def call(self, name, arguments):
            return {"png_base64": PNG, "mime_type": "image/png", "width": 1, "height": 1}

        def close(self):
            pass

    async def check():
        async with Client(create_server(Service()), read_timeout_seconds=3) as client:
            result = await client.call_tool("gui_capture", {key: value for key, value in {**arguments, "view": "output"}.items() if key != "patch"})
            assert not result.is_error
            assert "png_base64" not in result.structured_content
            assert "png_base64" not in result.content[0].text
            assert result.content[1].data == PNG

    anyio.run(check)


def test_symlink_ancestor_uses_private_canonical_endpoint(private):
    real = private / "real"; real.mkdir(mode=0o700)
    alias = private / "home"; alias.symlink_to(real, target_is_directory=True)
    scope = FileScope([], [private])
    server = bridge.GuiServer(alias / "bridge" / "socket", lambda request: {"ok": True},
                              lambda callback: callback(), scope=scope).start()
    try:
        assert server.path == real / "bridge" / "socket"
        assert bridge.gui_request(alias / "bridge" / "socket", "inspect", {}, scope) == {"ok": True}
        with pytest.raises(OSError):
            bridge.GuiServer(server.path, None, None, scope=scope).start()
        link = real / "bridge" / "linked-socket"; link.symlink_to(server.path)
        with pytest.raises(ValueError, match="symlink"):
            bridge.gui_request(alias / "bridge" / "linked-socket", "inspect", {}, scope)
        # Retargeting the alias cannot redirect server shutdown cleanup.
        alias.unlink(); alias.symlink_to(private, target_is_directory=True)
    finally:
        server.close()
    assert not (real / "bridge" / "socket").exists()


def test_client_waits_for_later_server_deadline(private, monkeypatch):
    monkeypatch.setattr(bridge, "REQUEST_TIMEOUT", .15)
    scope = FileScope([], [private])
    changes = []
    def handler(request):
        time.sleep(.1)
        changes.append(request)
        return {"done": True}
    server = bridge.GuiServer(private / "socket", handler, lambda callback: callback(), scope=scope)
    dispatch = server._dispatch
    def delayed_dispatch(envelope, connection):
        time.sleep(.1)
        return dispatch(envelope, connection)
    monkeypatch.setattr(server, "_dispatch", delayed_dispatch)
    server.start()
    try:
        assert bridge.gui_request(server.path, "inspect", {}, scope) == {"done": True}
        assert len(changes) == 1
    finally:
        server.close()
