"""Real CLI/MCP inspection parity; only run in the primary's guarded native queue."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

pytest.importorskip("mcp.server.lowlevel")
import anyio
from mcp import Client, StdioServerParameters
from mcp.types import ImageContent

from timelapse_maker.metadata import inspect_file
from test_native import native_binary, pixels, rgb16_sequence

pytestmark = pytest.mark.skipif(not os.environ.get("PTM_TEST_RENDERER"), reason="requires guarded native environment")


def test_cli_mcp_metadata_and_source_regions_match_native_pixels(rgb16_sequence, tmp_path):
    np = pytest.importorskip("numpy")
    sequence, original = rgb16_sequence
    source = tmp_path / "photos"; source.mkdir()
    frames = [path.rename(source / path.name) for path in sequence.frames]
    source_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in frames}
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop("DISPLAY", None); environment.pop("WAYLAND_DISPLAY", None)
    environment["PYTHONPATH"] = os.pathsep.join(filter(None, (str(repo), environment.get("PYTHONPATH"))))
    def command(*arguments):
        result = subprocess.run([sys.executable, "-m", "timelapse_maker", *map(str, arguments), "--json"],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)
    path = tmp_path / "project.tlmaker"
    created = command("create", path, "--input", source)
    clip_id = created["clips"][0]["id"]
    before = path.read_bytes()
    cli_metadata = command("frame-inspect", path, "--clip", clip_id, "--source-index", 2)
    expected = inspect_file(frames[2])
    assert all(cli_metadata[key] == value for key, value in expected.items())
    cli_png = tmp_path / "cli.png"
    cli_region = command("frame-preview", path, "--clip", clip_id, "--source", "--output-frame", 2,
                         "--region", 5, 3, 32, 24, "--output", cli_png, "--cache-dir", tmp_path / "cli-cache")
    assert cli_region["region"] == [5, 3, 32, 24] and cli_region["sampling"] == "source-pixels"
    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith("TIMELAPSE_") or key in {
                           "PTM_TEST_RENDERER", "PYTHONPATH", "LD_LIBRARY_PATH", "PATH",
                           "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"}}
    cache = tmp_path / "mcp-cache"
    server = StdioServerParameters(command=sys.executable,
        args=["-m", "timelapse_maker", "mcp", "--write-root", str(tmp_path), "--cache-dir", str(cache)],
        cwd=str(repo), env=sdk_environment)
    mcp_png = tmp_path / "mcp.png"
    async def check():
        with anyio.fail_after(60):
            async with Client(server, mode="auto", read_timeout_seconds=15) as client:
                async def call(name, **arguments):
                    response = await client.call_tool(name, arguments)
                    assert not response.is_error, response.structured_content
                    return response.structured_content
                opened = await call("project_open", path=str(path))
                args = {"session_id": opened["session_id"], "expected_revision": opened["revision"], "clip_id": clip_id}
                inspected = await call("frame_inspect", **args, source_index=2)
                assert inspected == {"revision": opened["revision"], **cli_metadata}
                job = await call("frame_preview", **args, output_frame=2, view="source", region=[5, 3, 32, 24])
                with anyio.fail_after(30):
                    while True:
                        response = await client.call_tool("job_status", {"job_id": job["id"]})
                        assert not response.is_error, response.structured_content
                        state = response.structured_content
                        if state["state"] != "running": break
                        await anyio.sleep(.02)
                assert state["state"] == "succeeded", state
                assert state["result"]["region"] == [5, 3, 32, 24]
                image, = [part for part in response.content if isinstance(part, ImageContent)]
                mcp_png.write_bytes(base64.b64decode(image.data, validate=True))
                assert (await call("project_inspect", session_id=opened["session_id"])) == opened
    anyio.run(check)
    for output in (cli_png, mcp_png):
        assert np.array_equal(pixels(output, 32, 24)[0], original[2, 3:27, 5:37])
    assert path.read_bytes() == before
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in frames} == source_hashes
    assert not list(cache.iterdir()) and not list((tmp_path / "cli-cache").iterdir())
    assert not list(tmp_path.rglob(".ptm-job-*"))
