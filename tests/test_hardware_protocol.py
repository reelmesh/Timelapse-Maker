"""One real CLI/stdio-MCP hardware delivery path; guarded opt-in only."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_delivery_profile_integration import photos
from test_native import native_binary
from timelapse_maker.engine import RenderSettings
from timelapse_maker.project import Project, SequenceRef, save_project

pytestmark = pytest.mark.skipif(os.environ.get('PTM_TEST_HW_ENCODER') != 'nvenc', reason='guarded NVIDIA qualification only')


def test_cli_and_stdio_mcp_nvenc_delivery(photos, tmp_path):
    import anyio
    from mcp import Client, StdioServerParameters
    project = Project(settings=RenderSettings(codec_id='h264_nvenc_mp4', crf=25),
                      input_folder=str(photos[0].directory), combine_sequences=True,
                      selected_sequences=tuple(map(SequenceRef.of, photos)))
    path = tmp_path / 'nvenc.tlmaker'; save_project(project, path)
    env = dict(os.environ)
    for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'TIMELAPSE_GUI_SOCKET'):
        env.pop(name, None)
    result = subprocess.run([sys.executable, '-m', 'timelapse_maker', 'render', str(path),
                            '--output', str(tmp_path / 'cli'), '--json'], env=env, cwd='/tmp',
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    cli = json.loads(result.stdout); assert cli['success']

    async def workflow():
        params = StdioServerParameters(command=sys.executable, args=['-m', 'timelapse_maker', 'mcp',
            '--read-root', str(tmp_path), '--write-root', str(tmp_path), '--cache-dir', str(tmp_path / 'cache')], env=env, cwd='/tmp')
        async with Client(params, mode='auto', read_timeout_seconds=20) as client:
            async def call(name, **args):
                response = await client.call_tool(name, args)
                assert not response.is_error, response
                return response.structured_content
            capabilities = await call('capabilities')
            assert sum(row['hardware'] for row in capabilities['delivery_profiles']) == 3
            opened = await call('project_open', path=str(path))
            job = await call('render_start', session_id=opened['session_id'], expected_revision=opened['revision'],
                             output_folder=str(tmp_path / 'mcp'))
            with anyio.fail_after(30):
                while job['state'] == 'running':
                    await anyio.sleep(.02)
                    job = await call('job_status', job_id=job['id'])
            assert job['state'] == 'succeeded' and job['result']['success'], job
            return job['result']['completed']
    outputs = cli['completed'] + anyio.run(workflow)
    assert len(outputs) == 2
    for output in outputs:
        probe = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
            'stream=codec_name,profile,nb_read_frames', '-of', 'json', output], capture_output=True, text=True, check=True, timeout=10)
        stream = json.loads(probe.stdout)['streams'][0]
        assert stream['codec_name'] == 'h264' and stream['profile'] == 'High' and stream['nb_read_frames'] == '2'
