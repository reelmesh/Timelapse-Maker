"""Real stdio/native parity and bounded cancellation; use the documented resource guards."""
import base64
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

pytest.importorskip("mcp.server.lowlevel")
import anyio
from mcp import Client, StdioServerParameters
from mcp.types import ImageContent

from timelapse_maker.engine import TimingMap
from timelapse_maker.project import SequenceRef, load_project
from test_native import native_binary, pixels, rgb16_sequence


pytestmark = pytest.mark.skipif(
    not os.environ.get("PTM_TEST_RENDERER"), reason="requires an explicitly guarded native test environment"
)


def _own_native_processes(root):
    processes = []
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            arguments = (entry / 'cmdline').read_bytes().split(b'\0')
        except (OSError, PermissionError):
            continue
        if b'--ptm-native=1' in arguments and any(arg.startswith(os.fsencode(root)) for arg in arguments):
            processes.append(int(entry.name))
    return processes


def test_real_mcp_saved_render_and_held_preview_match_rgb16_source(rgb16_sequence, tmp_path, monkeypatch):
    np = pytest.importorskip('numpy')
    sequence, original = rgb16_sequence
    photos = tmp_path / 'photos'
    photos.mkdir()
    moved = tuple(frame.rename(photos / frame.name) for frame in sequence.frames)
    sequence = replace(sequence, directory=photos, frames=moved)
    source_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in moved}
    project_path = tmp_path / 'project.tlmaker'
    output = tmp_path / 'output'
    cache = tmp_path / 'cache'
    repo = Path(__file__).resolve().parents[1]
    # The SDK intentionally filters inherited variables; preserve the qualified worker/library environment.
    environment = {key: value for key, value in os.environ.items()
                   if key.startswith('TIMELAPSE_') or key in {
                       'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                       'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS',
                   }}
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))
    server = StdioServerParameters(
        command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(photos), '--write-root', str(tmp_path),
              '--cache-dir', str(cache)], cwd=str(repo), env=environment,
    )
    results = {}

    async def check():
        with anyio.fail_after(90):
            async with Client(server, mode='auto', read_timeout_seconds=10) as client:
                async def call(name, **arguments):
                    result = await client.call_tool(name, arguments)
                    assert not result.is_error, result.structured_content
                    return result.structured_content

                async def finished(identifier):
                    with anyio.fail_after(30):
                        while True:
                            reply = await client.call_tool('job_status', {'job_id': identifier})
                            assert not reply.is_error, reply.structured_content
                            state = reply.structured_content
                            if state['state'] != 'running':
                                return state, reply
                            await anyio.sleep(.02)

                tools = await client.list_tools()
                assert {'project_create', 'project_edit', 'render_start', 'render_validate', 'frame_preview', 'job_status'} <= {
                    tool.name for tool in tools.tools}
                capabilities = await call('capabilities')
                assert capabilities['native_renderer'] and capabilities['transport'] == 'stdio'
                assert not capabilities['gui_attached']
                created = await call('project_create', input_folder=str(photos), output_folder=str(output))
                assert len(created['clips']) == 1 and created['clips'][0]['available']
                identifier, revision = created['session_id'], created['revision']
                clip_id = created['clips'][0]['id']
                patch = {
                    'clip': clip_id, 'view': clip_id, 'settings': {'codec_id': 'ffv1_mkv'},
                    'crop': {'crop_enabled': True, 'crop_x': 5, 'crop_y': 3, 'crop_width': 72, 'crop_height': 54},
                    'timing': {'input_fps': 12, 'trim_start': 1, 'trim_end': 3,
                               'retime_enabled': True, 'retime_speed': 2, 'hold_seconds': 1 / 24},
                }
                edited = await call('project_edit', session_id=identifier, expected_revision=revision, patch=patch)
                assert edited['revision'] == revision + 1
                stale = await client.call_tool('project_edit', {
                    'session_id': identifier, 'expected_revision': revision, 'patch': {}})
                assert stale.is_error and stale.structured_content['error']['type'] == 'ConflictError'
                denied = await client.call_tool('project_save', {
                    'session_id': identifier, 'expected_revision': edited['revision'],
                    'path': str(tmp_path.parent / 'outside-scope.tlmaker')})
                assert denied.is_error and denied.structured_content['error']['type'] == 'PermissionError'
                assert (await call('project_inspect', session_id=identifier))['project'] == edited['project']
                saved = await call('project_save', session_id=identifier, expected_revision=edited['revision'],
                                   path=str(project_path))
                reopened = await call('project_open', path=str(project_path))
                assert reopened['project'] == saved['project'] and reopened['revision'] == 0
                assert reopened['session_id'] != identifier and reopened['clips'][0]['id'] == clip_id
                project = load_project(project_path)
                timing = TimingMap(project.settings_for(SequenceRef.of(sequence)), sequence.frame_count)
                assert timing.hold_frames == 1
                arguments = {'session_id': reopened['session_id'], 'expected_revision': reopened['revision']}
                validation = await call('render_validate', **arguments)
                checked, _ = await finished(validation['id'])
                assert checked['kind'] == 'validation' and checked['state'] == 'succeeded', checked
                assert not checked['result']['completed']
                assert 'Deflicker analysis and reference-area bounds' in checked['result']['unchecked']
                assert len(checked['result']['planned']) == 1
                assert not Path(checked['result']['planned'][0]).exists()
                render = await call('render_start', **arguments)
                rendered, _ = await finished(render['id'])
                assert rendered['state'] == 'succeeded', rendered
                assert rendered['result']['success'] and not rendered['result']['cancelled']
                assert len(rendered['result']['completed']) == 1
                video = Path(rendered['result']['completed'][0])
                assert video.is_relative_to(output) and video.is_file()
                previous = video.read_bytes()
                validation = await call('render_validate', **arguments, overwrite=True)
                checked, _ = await finished(validation['id'])
                assert checked['state'] == 'succeeded' and not checked['result']['completed']
                assert checked['result']['planned'] == [str(video)] and video.read_bytes() == previous
                repeat = await call('render_start', **arguments)
                blocked, _ = await finished(repeat['id'])
                assert blocked['state'] == 'failed' and not blocked['result']['completed']
                assert 'overwrite' in blocked['result']['message']
                assert video.read_bytes() == previous

                preview = await call('frame_preview', **arguments, clip_id=reopened['clips'][0]['id'],
                                     output_frame=timing.output_frames - 1, view='output')
                prepared, reply = await finished(preview['id'])
                assert prepared['state'] == 'succeeded', prepared
                metadata = prepared['result']
                assert metadata['source_index'] == timing.last_source == 3
                assert metadata['output_frame'] == timing.output_frames - 1
                assert (metadata['width'], metadata['height'], metadata['bit_depth']) == (72, 54, 16)
                images = [part for part in reply.content if isinstance(part, ImageContent)]
                assert len(images) == 1 and images[0].mime_type == 'image/png'
                data = base64.b64decode(images[0].data, validate=True)
                assert len(data) == metadata['bytes'] and data.startswith(b'\x89PNG\r\n\x1a\n')
                image_path = tmp_path / 'preview-result.png'
                image_path.write_bytes(data)
                results.update(video=video, preview=image_path, timing=timing)

                # A long synthetic hold keeps this tiny job active until explicit cancellation.
                extended = await call('project_edit', **arguments,
                                      patch={'clip': reopened['clips'][0]['id'],
                                             'timing': {'hold_seconds': 3600}})
                interrupted = await call('render_start', session_id=reopened['session_id'],
                                         expected_revision=extended['revision'], overwrite=True)
                try:
                    with anyio.fail_after(10):
                        while True:
                            active = await call('job_status', job_id=interrupted['id'])
                            assert active['state'] == 'running', active
                            if active['progress'] and active['progress']['phase'] == 'Rendering':
                                break
                            await anyio.sleep(.02)
                finally:
                    # Never leave the long hold running if admission/polling fails or times out.
                    with anyio.CancelScope(shield=True), anyio.fail_after(5):
                        await call('job_cancel', job_id=interrupted['id'])
                cancelled, _ = await finished(interrupted['id'])
                assert cancelled['state'] == 'cancelled', cancelled
                assert cancelled['result']['cancelled'] and not cancelled['result']['success']
                assert not cancelled['result'].get('completed')
                assert video.read_bytes() == previous
                assert not _own_native_processes(tmp_path)
                assert not list(cache.glob('mcp-jobs-*/*'))

    anyio.run(check)
    assert not list(cache.iterdir())  # Real stdio EOF closes the service and removes its private job root.
    assert not list(tmp_path.rglob('.ptm-job-*'))
    assert not _own_native_processes(tmp_path)
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in moved} == source_hashes
    run = subprocess.run
    with monkeypatch.context() as decoding:
        decoding.setattr(subprocess, 'run', lambda *args, **kwargs: run(*args, **{'timeout': 15, **kwargs}))
        frames = pixels(results['video'], 72, 54)
        preview_pixels = pixels(results['preview'], 72, 54)
    timing = results['timing']
    expected = np.stack([original[timing.source_index(index), 3:57, 5:77]
                         for index in range(timing.output_frames)])
    assert np.array_equal(frames, expected)
    assert len(preview_pixels) == 1 and np.array_equal(preview_pixels[0], frames[-1])
