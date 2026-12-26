import base64
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

pytest.importorskip("mcp.server.lowlevel")
import anyio
from mcp import Client, StdioServerParameters

from timelapse_maker.mcp_server import argument_models, create_server

ARGUMENTS = argument_models()[0]


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nGQAAAAASUVORK5CYII="


class Service:
    def __init__(self):
        self.calls = []
        self.closed = False
        self.jobs = self

    def call(self, name, arguments):
        self.calls.append((name, arguments))
        if name == "project_open":
            raise PermissionError("Path is outside the permitted roots.")
        return {"name": name, "arguments": arguments}

    def preview_image(self, job_id):
        return base64.b64decode(PNG)

    def close(self):
        self.closed = True


def test_proxy_package_accepts_one_cache_or_an_ordered_read_list():
    model = ARGUMENTS['project_package']
    args = dict(session_id='one', expected_revision=0, destination='/tmp/transfer')
    for roots in (None, '/tmp/cache', ['/mnt/proxies', '/tmp/cache']):
        assert model.model_validate(dict(args, proxy_root=roots)).proxy_root == roots
    for invalid in ([], ['/tmp/cache', 3], ['/tmp/cache'] * 10):
        with pytest.raises(ValueError):
            model.model_validate(dict(args, proxy_root=invalid))


def test_sdk_discovery_strict_validation_and_tool_errors():
    service = Service()

    async def check():
        async with Client(create_server(service), read_timeout_seconds=3) as client:
            tools = await client.list_tools()
            assert {tool.name for tool in tools.tools} == set(ARGUMENTS)
            assert all(tool.input_schema["additionalProperties"] is False for tool in tools.tools)
            valid = await client.call_tool("project_save", {"session_id": "one", "expected_revision": 0})
            assert not valid.is_error
            assert valid.structured_content["arguments"]["overwrite"] is False
            before = len(service.calls)
            for args in (
                {"session_id": "one", "expected_revision": True},
                {"session_id": "one", "expected_revision": "0"},
                {"session_id": "one", "expected_revision": -1},
                {"session_id": "one", "expected_revision": 0, "overwrite": "false"},
                {"session_id": "one", "expected_revision": 0, "write_roots": ["/"]},
            ):
                result = await client.call_tool("project_save", args)
                assert result.is_error
                assert result.structured_content["error"]["type"] == "ValidationError"
            assert len(service.calls) == before
            error = await client.call_tool("project_open", {"path": "/outside/project.tlmaker"})
            assert error.is_error and error.structured_content["error"]["type"] == "PermissionError"
            assert not (await client.call_tool("capabilities")).is_error
            image = await client.call_tool("job_status", {"job_id": "preview"})
            assert image.structured_content["name"] == "job_status"
            assert image.content[0].type == "text" and json.loads(image.content[0].text) == image.structured_content
            assert image.content[1].type == "image" and image.content[1].mime_type == "image/png"
            assert image.content[1].data == PNG

    anyio.run(check)
    assert service.closed


SUBPROCESS_SERVER = '''
import base64, os, sys
from pathlib import Path
import anyio
from timelapse_maker.mcp_server import serve
class Service:
    def __init__(self): self.jobs = self
    def call(self, name, args):
        if name == 'project_open': raise ValueError('Test failure remains a tool result')
        return {'name': name, 'arguments': args, 'pid': os.getpid()}
    def preview_image(self, job_id): return None
    def close(self): Path(sys.argv[1]).write_text('closed')
anyio.run(serve, Service())
'''


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_sdk_subprocess_discovery_calls_errors_and_eof_cleanup(tmp_path, mode):
    closed = tmp_path / "closed"
    server = StdioServerParameters(command=sys.executable, args=["-c", SUBPROCESS_SERVER, str(closed)],
                                   cwd=str(Path(__file__).resolve().parents[1]))

    async def check():
        with anyio.fail_after(15):
            async with Client(server, mode=mode, read_timeout_seconds=3) as client:
                discovered = await client.list_tools()
                assert {"render_start", "render_validate"} <= {tool.name for tool in discovered.tools}
                result = await client.call_tool("project_create", {"output_folder": str(tmp_path)})
                assert not result.is_error
                assert result.structured_content["arguments"] == {"input_folder": None, "output_folder": str(tmp_path)}
                error = await client.call_tool("project_open", {"path": "missing"})
                assert error.is_error and error.structured_content["error"]["type"] == "ValueError"
                bad_type = await client.call_tool("frame_preview", {"session_id": "one", "expected_revision": 0,
                                                                    "clip_id": "a", "output_frame": True})
                assert bad_type.is_error
                assert not (await client.call_tool("capabilities")).is_error

    anyio.run(check)
    assert closed.read_text() == "closed"


@pytest.mark.skipif(sys.platform == "win32", reason="Linux stdio lifecycle qualification")
def test_sigterm_runs_service_cleanup(tmp_path):
    closed = tmp_path / "closed"
    server = StdioServerParameters(command=sys.executable, args=["-c", SUBPROCESS_SERVER, str(closed)],
                                   cwd=str(Path(__file__).resolve().parents[1]))

    async def check():
        with anyio.fail_after(15):
            async with Client(server, read_timeout_seconds=3) as client:
                result = await client.call_tool("capabilities")
                os.kill(result.structured_content["pid"], signal.SIGTERM)
                while not closed.exists():
                    await anyio.sleep(.01)

    anyio.run(check)
    assert closed.read_text() == "closed"


def test_real_service_over_sdk_subprocess(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()
    source = root / "photos"
    source.mkdir()
    frame = source / "A001.png"
    frame.touch()  # Scanner-only fixture; no decoding in this protocol test.
    server = StdioServerParameters(command=sys.executable, args=["-m", "timelapse_maker.mcp_server",
        "--write-root", str(root), "--cache-dir", str(root / "cache")],
        cwd=str(Path(__file__).resolve().parents[1]))

    async def check():
        with anyio.fail_after(15):
            async with Client(server, read_timeout_seconds=3) as client:
                info = await client.call_tool("capabilities")
                assert not info.is_error
                assert info.structured_content["gui_attached"] is False
                created = (await client.call_tool("project_create", {"input_folder": str(source), "output_folder": str(root)})).structured_content
                session_id, revision = created["session_id"], created["revision"]
                clip_id = created["clips"][0]["id"]
                edited = await client.call_tool("project_edit", {"session_id": session_id, "expected_revision": revision,
                                                                "patch": {"settings": {"output_fps": 30}}})
                assert not edited.is_error
                updated = edited.structured_content["revision"]
                stale = await client.call_tool("project_edit", {"session_id": session_id, "expected_revision": revision,
                                                               "patch": {"settings": {"output_fps": 12}}})
                assert stale.is_error and stale.structured_content["error"]["type"] == "ConflictError"
                denied = await client.call_tool("project_save", {"session_id": session_id, "expected_revision": updated,
                                                                "path": str(tmp_path / "outside.tlmaker")})
                assert denied.is_error and not (tmp_path / "outside.tlmaker").exists()
                saved = await client.call_tool("project_save", {"session_id": session_id, "expected_revision": updated,
                                                               "path": str(root / "saved.tlmaker")})
                assert not saved.is_error
                assert json.loads((root / "saved.tlmaker").read_text())["settings"]["output_fps"] == 30
                frame.unlink()
                reopened = await client.call_tool("project_open", {"path": str(root / "saved.tlmaker")})
                assert not reopened.is_error
                reopened = reopened.structured_content
                assert reopened["clips"][0]["id"] == clip_id and not reopened["clips"][0]["available"]
                offline_edit = await client.call_tool("project_edit", {
                    "session_id": reopened["session_id"], "expected_revision": reopened["revision"],
                    "patch": {"select": [], "view": None, "clip": clip_id, "crop": {"crop_enabled": False}}})
                assert not offline_edit.is_error
                assert offline_edit.structured_content["clips"][0]["id"] == clip_id
                assert not (await client.call_tool("project_close", {"session_id": session_id})).is_error
                assert (await client.call_tool("project_inspect", {"session_id": session_id})).is_error

    anyio.run(check)


def test_help_does_not_require_optional_sdk():
    code = "import sys; sys.modules['mcp'] = None; sys.modules['anyio'] = None; from timelapse_maker.mcp_server import main; main(['--help'])"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert "--write-root" in result.stdout
