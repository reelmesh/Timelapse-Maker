"""M5 global-clock RGB16 acceptance; only run in the primary guarded media queue."""
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from timelapse_maker.combined import combined_path, render_combined
from timelapse_maker.operations import project_timeline, timeline_inspect
from timelapse_maker.preview import frame_preview
from timelapse_maker.project import PanZoom, SequenceRef, save_project
from timelapse_maker.retime import RetimeNode
from timelapse_maker.runner import FFmpegRunner
from test_combined import clips, project_for
from test_native import native_binary, pixels

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires primary guarded native queue')


def test_combined_global_clock_preview_cli_mcp_matches_export(clips, tmp_path):
    np = pytest.importorskip('numpy')
    pytest.importorskip('mcp.server.lowlevel')
    import anyio
    from mcp import Client, StdioServerParameters
    from mcp.types import ImageContent

    project = project_for(clips, deflicker=True)
    a, b = map(SequenceRef.of, clips)
    timings = tuple((ref, replace(timing, retime_nodes=(RetimeNode(0, .7), RetimeNode(.45, 2), RetimeNode(1, 1.1))))
                    for ref, timing in project.timings)
    project = replace(project, input_folder=str(clips[0].directory), timings=timings,
                      pan_zooms=((a, PanZoom(True, (2, 4, 80, 48), (18, 16, 40, 24))),
                                 (b, PanZoom(True, (8, 6, 80, 48), (28, 20, 40, 24)))))
    path = tmp_path / 'timeline.tlmaker'; save_project(project, path)
    saved = path.read_bytes()
    originals = {p: hashlib.sha256(p.read_bytes()).hexdigest() for seq in clips for p in seq.frames}
    timeline = project_timeline(project, clips)
    assert len(timeline.spans) == 2 and timeline.spans[0].reference == b
    samples = sorted({tick for span in timeline.spans for tick in
                      (span.start_frame, span.start_frame + span.timing.moving_frames - 1,
                       span.start_frame + span.timing.moving_frames, span.end_frame - 1)})
    logs = []
    output = tmp_path / 'output'
    assert render_combined(project, clips, output, FFmpegRunner(), tmp_path / 'export-cache', log=logs.append) == 0, logs
    frames = pixels(combined_path(project, output), 80, 48)
    assert len(frames) == timeline.output_frames
    for span in timeline.spans:
        end = span.start_frame + span.timing.moving_frames - 1
        assert np.array_equal(frames[end], frames[span.end_frame - 1])
    boundary = timeline.spans[1].start_frame
    assert not np.array_equal(frames[boundary - 1], frames[boundary])
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None); environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*args):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, args), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    assert command('timeline-inspect', path) == timeline_inspect(project, clips)
    for tick in samples:
        location = timeline.locate(tick)
        expected = timeline_inspect(project, clips, output_frame=tick)['position']
        assert command('timeline-inspect', path, '--output-frame', tick)['position'] == expected
        metadata, image = frame_preview(project, location.span.sequence, tmp_path / 'direct-cache', FFmpegRunner(),
                                         output_frame=location.local_frame)
        assert metadata['source_index'] == location.source_index
        preview = tmp_path / f'direct-{tick}.png'; preview.write_bytes(image)
        assert np.array_equal(pixels(preview, 80, 48)[0], frames[tick])
    # Both sides of the cut and each held endpoint traverse real CLI and stdio MCP adapters.
    adapter_samples = sorted({boundary - 1, boundary, timeline.output_frames - 1})
    for tick in adapter_samples:
        preview = tmp_path / f'cli-{tick}.png'
        metadata = command('frame-preview', path, '--timeline', '--output-frame', tick,
                           '--output', preview, '--cache-dir', tmp_path / 'cli-cache')
        assert metadata['timeline_position']['output_frame'] == tick
        assert np.array_equal(pixels(preview, 80, 48)[0], frames[tick])

    sdk_environment = {key: value for key, value in environment.items() if key.startswith('TIMELAPSE_') or key in {
        'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    cache = tmp_path / 'mcp-cache'
    server = StdioServerParameters(command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(tmp_path), '--write-root', str(tmp_path),
              '--cache-dir', str(cache)], cwd=str(repo), env=sdk_environment)

    async def check_protocol():
        with anyio.fail_after(90):
            async with Client(server, mode='auto', read_timeout_seconds=15) as client:
                async def call(name, **arguments):
                    reply = await client.call_tool(name, arguments)
                    assert not reply.is_error, reply.structured_content
                    return reply.structured_content
                opened = await call('project_open', path=str(path))
                arguments = dict(session_id=opened['session_id'], expected_revision=opened['revision'])
                inspection = await call('timeline_inspect', **arguments)
                assert {k: v for k, v in inspection.items() if k != 'revision'} == timeline_inspect(project, clips)
                for tick in adapter_samples:
                    job = await call('frame_preview', **arguments, timeline=True, output_frame=tick)
                    with anyio.fail_after(30):
                        while True:
                            reply = await client.call_tool('job_status', {'job_id': job['id']})
                            assert not reply.is_error, reply.structured_content
                            state = reply.structured_content
                            if state['state'] != 'running': break
                            await anyio.sleep(.02)
                    assert state['state'] == 'succeeded', state
                    expected = timeline_inspect(project, clips, output_frame=tick)['position']
                    assert state['result']['timeline_position'] == {**expected, 'output_frames': timeline.output_frames}
                    images = [part for part in reply.content if isinstance(part, ImageContent)]
                    assert len(images) == 1
                    preview = tmp_path / f'mcp-{tick}.png'
                    preview.write_bytes(base64.b64decode(images[0].data, validate=True))
                    assert np.array_equal(pixels(preview, 80, 48)[0], frames[tick])
                assert (await call('project_inspect', session_id=opened['session_id'])) == opened
                await call('project_close', session_id=opened['session_id'])
    anyio.run(check_protocol)
    assert path.read_bytes() == saved
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in originals} == originals
    assert not list(cache.iterdir()) and not list(tmp_path.rglob('.ptm-job-*'))
    (tmp_path / 'm5-native.json').write_text(json.dumps({'output_frames': len(frames), 'samples': samples,
        'adapter_samples': adapter_samples, 'spans': timeline_inspect(project, clips)['spans'],
        'originals_unchanged': True, 'comparison': 'exact RGB16'}, indent=2))
