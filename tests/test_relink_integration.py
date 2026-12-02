"""Moved-media recovery through real CLI/MCP; requires guarded native execution."""
from dataclasses import replace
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

from timelapse_maker.engine import TimingMap
from timelapse_maker.project import SequenceRef, load_project
from test_native import native_binary, pixels, rgb16_sequence

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires guarded native environment')


def test_cli_mcp_verified_recovery_preserves_state_and_native_pixels(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    source = tmp_path / 'photos'; source.mkdir()
    frames = tuple(path.rename(source / path.name) for path in sequence.frames)
    sequence = replace(sequence, directory=source, frames=frames)
    input_hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in frames}
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None)
    environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*arguments):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, arguments), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    cli_path = tmp_path / 'cli.tlmaker'
    command('create', cli_path, '--input', source, '--output', tmp_path / 'default-output')
    patch_path = tmp_path / 'edit.json'
    patch_path.write_text(json.dumps({
        'clip': 1, 'view': 1, 'settings': {'codec_id': 'ffv1_mkv'},
        'crop': {'crop_enabled': True, 'crop_x': 5, 'crop_y': 3, 'crop_width': 72, 'crop_height': 54},
        'timing': {'trim_start': 1, 'trim_end': 3, 'hold_seconds': 2 / 24},
    }))
    command('edit', cli_path, '--patch', patch_path)
    baseline = load_project(cli_path)
    assert baseline.clips[0].source is not None
    clip_id = baseline.clips[0].id
    baseline_bytes = cli_path.read_bytes()
    mcp_path = tmp_path / 'mcp.tlmaker'; mcp_path.write_bytes(baseline_bytes)
    reference = command('render', cli_path, '--output', tmp_path / 'reference', '--cache-dir', tmp_path / 'cli-cache')
    reference_path, = map(Path, reference['completed'])
    moved = tmp_path / 'moved'; source.rename(moved)
    assert not source.exists()
    offline = command('inspect', cli_path)
    assert not offline['clips'][0]['available'] and offline['clips'][0]['id'] == clip_id
    review = command('relink-review', cli_path, '--old', source, '--candidate', moved)
    assert review['clips'][0]['status'] == 'complete' and cli_path.read_bytes() == baseline_bytes
    review_path = tmp_path / 'review.json'; review_path.write_text(json.dumps(review))
    choices = {clip_id: str(moved)}
    choices_path = tmp_path / 'choices.json'; choices_path.write_text(json.dumps(choices))
    command('relink', cli_path, '--review', review_path, '--choices', choices_path)
    recovered = load_project(cli_path)
    moved_ref = replace(SequenceRef.of(sequence), directory=str(moved))
    assert recovered.clips[0].id == clip_id and recovered.clips[0].source == baseline.clips[0].source
    assert recovered.settings_for(moved_ref) == baseline.settings_for(SequenceRef.of(sequence))
    cli_render = command('render', cli_path, '--output', tmp_path / 'cli-output', '--cache-dir', tmp_path / 'cli-cache')
    cli_output, = map(Path, cli_render['completed'])

    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith('TIMELAPSE_') or key in {
                           'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                           'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    cache = tmp_path / 'mcp-cache'
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--write-root', str(tmp_path), '--cache-dir', str(cache)],
        cwd=str(repo), env=sdk_environment)
    results = {}

    async def check():
        with anyio.fail_after(60):
            async with Client(server, mode='auto', read_timeout_seconds=15) as client:
                async def call(name, **arguments):
                    response = await client.call_tool(name, arguments)
                    assert not response.is_error, response.structured_content
                    return response.structured_content

                opened = await call('project_open', path=str(mcp_path))
                assert not opened['clips'][0]['available'] and opened['clips'][0]['id'] == clip_id
                args = {'session_id': opened['session_id'], 'expected_revision': opened['revision']}
                reviewed = await call('project_relink_review', **args, old_path=str(source), new_path=str(moved))
                assert reviewed['review'] == review and mcp_path.read_bytes() == baseline_bytes
                applied = await call('project_relink', **args, review=reviewed['review'], choices=choices)
                assert applied['revision'] == opened['revision'] + 1
                assert applied['clips'][0]['id'] == clip_id and applied['clips'][0]['available']
                assert mcp_path.read_bytes() == baseline_bytes
                args['expected_revision'] = applied['revision']
                await call('project_save', **args)
                assert load_project(mcp_path) == recovered
                job = await call('render_start', **args, output_folder=str(tmp_path / 'mcp-output'))
                with anyio.fail_after(30):
                    while True:
                        state = await call('job_status', job_id=job['id'])
                        if state['state'] != 'running':
                            break
                        await anyio.sleep(.02)
                assert state['state'] == 'succeeded', state
                output, = state['result']['completed']
                results['output'] = Path(output)
                await call('project_close', session_id=opened['session_id'])

    anyio.run(check)
    timing = TimingMap(baseline.settings_for(SequenceRef.of(sequence)), sequence.frame_count)
    expected = np.stack([original[timing.source_index(index), 3:57, 5:77] for index in range(timing.output_frames)])
    for output in (reference_path, cli_output, results['output']):
        assert np.array_equal(pixels(output, 72, 54), expected)
    assert {name: hashlib.sha256((moved / name).read_bytes()).hexdigest() for name in input_hashes} == input_hashes
    assert not list(cache.iterdir())
    assert not list(tmp_path.rglob('.ptm-job-*'))
