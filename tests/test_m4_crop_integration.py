"""Standalone CLI/MCP crop-preset export parity; primary's guarded queue only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

pytest.importorskip('mcp.server.lowlevel')
import anyio
from mcp import Client, StdioServerParameters

from timelapse_maker.project import Crop, load_project
from test_native import native_binary, pixels, rgb16_sequence
from timelapse_maker.project import PROJECT_VERSION

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires guarded native environment')


def test_crop_preset_cli_and_standalone_mcp_export_exact_16bit_pixels(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    source = tmp_path / 'photos'; source.mkdir()
    frames = [path.rename(source / path.name) for path in sequence.frames]
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in frames}
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None); environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*arguments):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, arguments), '--json'],
            cwd=repo, env=environment, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    baseline = tmp_path / 'baseline.tlmaker'
    created = command('create', baseline, '--input', source)
    clip_id = created['clips'][0]['id']
    patch = tmp_path / 'codec.json'; patch.write_text(json.dumps({'settings': {'codec_id': 'ffv1_mkv'}}))
    command('edit', baseline, '--patch', patch)
    baseline_bytes = baseline.read_bytes()
    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith('TIMELAPSE_') or key in {
                           'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                           'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    cache = tmp_path / 'mcp-cache'
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--write-root', str(tmp_path), '--cache-dir', str(cache)],
        cwd=str(repo), env=sdk_environment)
    library = tmp_path / 'presets'
    mcp_project = tmp_path / 'mcp.tlmaker'
    output = []
    crop = {'crop_enabled': True, 'crop_x': 5, 'crop_y': 7, 'crop_width': 64, 'crop_height': 36, 'crop_ratio': [16, 9]}

    async def run():
        with anyio.fail_after(90):
            async with Client(server, mode='auto', read_timeout_seconds=15) as client:
                async def call(tool_name, **arguments):
                    response = await client.call_tool(tool_name, arguments)
                    assert not response.is_error, response.structured_content
                    return response.structured_content

                tools = await client.list_tools()
                assert {'crop_preset_list', 'crop_preset_save', 'crop_preset_apply', 'crop_preset_remove', 'crop_preset_restore'} <= {tool.name for tool in tools.tools}
                assert all(tool.input_schema['additionalProperties'] is False for tool in tools.tools)
                opened = await call('project_open', path=str(baseline))
                sid = opened['session_id']
                args = {'session_id': sid, 'expected_revision': opened['revision'], 'clip_id': clip_id}
                bad = await client.call_tool('crop_preset_apply', {**args, 'expected_revision': True, 'name': 'Square · 1:1'})
                assert bad.is_error
                builtin = await call('crop_preset_apply', **args, name='Widescreen · 16:9')
                assert builtin['revision'] == opened['revision'] + 1
                edited = await call('project_edit', session_id=sid, expected_revision=builtin['revision'], patch={'clip': clip_id, 'crop': crop})
                args['expected_revision'] = edited['revision']
                await call('crop_preset_save', **args, name='Offset', directory=str(library))
                square = await call('crop_preset_apply', **args, name='Square · 1:1')
                args['expected_revision'] = square['revision']
                final = await call('crop_preset_apply', **args, name='Offset', directory=str(library))
                assert final['revision'] == square['revision'] + 1
                receipt = await call('crop_preset_remove', name='Offset', directory=str(library))
                await call('crop_preset_restore', **receipt, directory=str(library))
                assert (await client.call_tool('crop_preset_restore', {**receipt, 'directory': str(library)})).is_error
                listed = await call('crop_preset_list', directory=str(library))
                assert next(item['crop'] for item in listed['presets'] if item['name'] == 'Offset') == crop
                await call('project_save', session_id=sid, expected_revision=final['revision'], path=str(mcp_project))
                await call('project_close', session_id=sid)
                reopened = await call('project_open', path=str(mcp_project))
                assert reopened['project'] == final['project']
                job = await call('render_start', session_id=reopened['session_id'], expected_revision=reopened['revision'], output_folder=str(tmp_path / 'mcp-output'))
                with anyio.fail_after(30):
                    while True:
                        state = await call('job_status', job_id=job['id'])
                        if state['state'] != 'running': break
                        await anyio.sleep(.02)
                assert state['state'] == 'succeeded' and state['result']['success'], state
                output.extend(Path(path) for path in state['result']['completed'])
    anyio.run(run)
    cli_project = tmp_path / 'cli.tlmaker'; cli_project.write_bytes(baseline_bytes)
    command('crop-preset-apply', cli_project, '--clip', clip_id, '--name', 'Widescreen · 16:9')
    command('crop-preset-apply', cli_project, '--clip', clip_id, '--name', 'Offset', '--preset-dir', library)
    assert load_project(cli_project) == load_project(mcp_project)
    saved = load_project(cli_project)
    assert Crop.of(saved.settings_for(saved.clips[0].reference)) == Crop(**crop)
    assert json.loads(cli_project.read_text())['version'] == PROJECT_VERSION
    result = command('render', cli_project, '--output', tmp_path / 'cli-output', '--cache-dir', tmp_path / 'cli-cache')
    output.extend(Path(path) for path in result['completed'])
    assert len(output) == 2
    for path in output:
        assert np.array_equal(pixels(path, 64, 36), original[:, 7:43, 5:69])
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in frames} == hashes
    assert baseline.read_bytes() == baseline_bytes
    assert not list(cache.iterdir()) and not list(tmp_path.rglob('.ptm-job-*'))
