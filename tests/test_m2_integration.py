"""Three-adapter M2 acceptance; execute only inside the guarded native queue."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip('mcp.server.lowlevel')
import anyio
from mcp import Client, StdioServerParameters

from timelapse_maker.engine import TimingMap
from timelapse_maker.project import SequenceRef, load_project, save_project
from timelapse_maker.rendering import planned_outputs
from timelapse_maker.relink import capture_sources
from timelapse_maker.runner import FFmpegRunner
from test_combined import clips, project_for
from test_native import native_binary, pixels

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_TEST_RENDERER'), reason='requires guarded native environment')


@pytest.mark.parametrize('ratio,moving,geometry,warping,lensing', [(None,False,False,False,False),((5,3),False,False,False,False),((5,3),True,False,False,False),((5,3),True,True,False,False),((5,3),True,True,True,False),((5,3),True,True,True,True)], ids=['free','locked','pan_zoom','straighten','warp','lens'])
def test_gui_cli_mcp_state_and_separate_combined_pixels_agree(clips, tmp_path, monkeypatch, ratio, moving, geometry, warping, lensing):
    pytest.importorskip('gi')
    import timelapse_maker.app as app
    np = pytest.importorskip('numpy')
    repo = Path(__file__).resolve().parents[1]
    a, b = map(SequenceRef.of, clips)
    base = replace(project_for(clips, deflicker=True), input_folder=str(clips[0].directory),
                   output_folder=str(tmp_path / 'default-output'), combine_sequences=False)
    base = capture_sources(base, clips)
    baseline = tmp_path / 'baseline.tlmaker'
    save_project(base, baseline)
    source_hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for seq in clips for path in seq.frames}
    baseline_bytes = baseline.read_bytes()
    crop = {'crop_enabled': True, 'crop_x': 3, 'crop_y': 4, 'crop_width': 80, 'crop_height': 48,
            'crop_ratio': ratio}
    motion = {'pan_zoom_enabled': True, 'pan_zoom_start': (3, 4, 80, 48),
              'pan_zoom_end': (23, 16, 40, 24), 'pan_zoom_motion': 'ease_in_out'} if moving else {}
    straighten = {'straighten_enabled': True, 'straighten_angle': 4.0} if geometry else {}
    transform = {'transform_enabled': True, 'transform_flip_horizontal': True} if geometry else {}
    warp = {'warp_enabled': True, 'warp_columns': 2, 'warp_rows': 2, 'warp_points': ((.5,.5,.04,-.02),)} if warping else {}
    lens = {'lens_manual_enabled': True, 'lens_manual_amount': .11} if lensing else {}
    timing = {'input_fps': 12, 'trim_start': 1, 'trim_end': 6, 'retime_enabled': True,
              'retime_speed': 1.5, 'hold_seconds': 3 / 24, 'deflicker_enabled': True,
              'deflicker_window': 5, 'deflicker_strength': .25}
    identifier = next(clip.id for clip in base.clips if clip.reference == a)
    environment = dict(os.environ)
    environment.pop('DISPLAY', None)
    environment.pop('WAYLAND_DISPLAY', None)
    environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))

    def command(*arguments):
        result = subprocess.run([sys.executable, '-m', 'timelapse_maker', *map(str, arguments), '--json'],
                                cwd=repo, env=environment, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    # Preserve the qualified worker/library environment across the SDK's environment filtering.
    sdk_environment = {key: value for key, value in environment.items()
                       if key.startswith('TIMELAPSE_') or key in {
                           'PTM_TEST_RENDERER', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'PATH',
                           'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS'}}
    cache = tmp_path / 'mcp-cache'
    server = StdioServerParameters(
        command=sys.executable,
        args=['-m', 'timelapse_maker', 'mcp', '--read-root', str(tmp_path), '--write-root', str(tmp_path),
              '--cache-dir', str(cache)], cwd=str(repo), env=sdk_environment)
    outputs = {}
    projects = {}

    async def mcp_exports():
        with anyio.fail_after(90):
            async with Client(server, mode='auto', read_timeout_seconds=15) as client:
                async def call(name, **arguments):
                    result = await client.call_tool(name, arguments)
                    assert not result.is_error, result.structured_content
                    return result.structured_content

                for combined in (False, True):
                    patch = {'clip': identifier, 'view': identifier, 'crop': crop, 'timing': timing,
                             'combine_sequences': combined}
                    if moving: patch['pan_zoom'] = motion
                    if geometry: patch['straighten'], patch['transform'] = straighten, transform
                    if warping: patch['warp'] = warp
                    if lensing: patch['lens'] = lens
                    label = 'combined' if combined else 'separate'
                    opened = await call('project_open', path=str(baseline))
                    edited = await call('project_edit', session_id=opened['session_id'],
                                        expected_revision=opened['revision'], patch=patch)
                    assert edited['revision'] == opened['revision'] + 1
                    path = tmp_path / f'mcp-{label}.tlmaker'
                    await call('project_save', session_id=opened['session_id'],
                               expected_revision=edited['revision'], path=str(path))
                    projects[combined] = load_project(path)
                    job = await call('render_start', session_id=opened['session_id'],
                                     expected_revision=edited['revision'], output_folder=str(tmp_path / f'mcp-{label}'))
                    with anyio.fail_after(30):
                        while True:
                            state = await call('job_status', job_id=job['id'])
                            if state['state'] != 'running':
                                break
                            await anyio.sleep(.02)
                    assert state['state'] == 'succeeded', state
                    assert state['result']['success'] and not state['result']['cancelled']
                    outputs['mcp', combined] = [Path(path) for path in state['result']['completed']]
                    await call('project_close', session_id=opened['session_id'])

    anyio.run(mcp_exports)
    assert not list(cache.iterdir())
    monkeypatch.setattr(app.GLib, 'idle_add', lambda callback, *args: callback(*args))
    for combined in (False, True):
        label = 'combined' if combined else 'separate'
        patch = {'clip': identifier, 'view': identifier, 'crop': crop, 'timing': timing,
                 'combine_sequences': combined}
        if moving: patch['pan_zoom'] = motion
        if geometry: patch['straighten'], patch['transform'] = straighten, transform
        if warping: patch['warp'] = warp
        if lensing: patch['lens'] = lens
        path = tmp_path / f'cli-{label}.tlmaker'
        path.write_bytes(baseline_bytes)
        patch_path = tmp_path / f'{label}.json'
        patch_path.write_text(json.dumps(patch))
        command('edit', path, '--patch', patch_path)
        cli_project = load_project(path)
        assert cli_project == projects[combined]
        rendered = command('render', path, '--output', tmp_path / f'cli-{label}',
                           '--cache-dir', tmp_path / 'cli-cache')
        assert rendered['success'] and not rendered['cancelled']
        outputs['cli', combined] = [Path(path) for path in rendered['completed']]

        effective = replace(base.settings_for(a), **crop, **timing, **motion, **straighten, **transform, **warp, **lens)
        refs = (a, b)
        editor = SimpleNamespace(
            history=SimpleNamespace(current=base), _settings=lambda: effective,
            _sequence_indices={ref: index for index, ref in enumerate(refs)},
            _catalog=SimpleNamespace(get_item=lambda index: SimpleNamespace(ref=refs[index])),
            _included_indices=lambda: [0, 1], active_ref=a, _scanned_root=base.input_folder,
            output_entry=SimpleNamespace(get_text=lambda: base.output_folder),
            sequence_mode=SimpleNamespace(get_active_id=lambda: label),
        )
        gui_project = app.MainWindow._project_from_ui(editor)
        assert gui_project == cli_project
        assert gui_project.selected_sequences == (b, a)
        gui_path = tmp_path / f'gui-{label}.tlmaker'
        save_project(gui_project, gui_path)
        assert load_project(gui_path) == gui_project
        logs, messages = [], []
        window = SimpleNamespace(runner=FFmpegRunner(), _cancel_requested=False,
                                 _preview_cache_root=lambda: tmp_path / 'gui-cache',
                                 _export_status=lambda *args: None, _append_log=logs.append,
                                 _render_finished=lambda message, result=None: messages.append(message))
        output = tmp_path / f'gui-{label}'
        app.MainWindow._render_worker(window, list(clips), output, gui_project)
        assert messages == ['Render queue finished.'], (messages, logs)
        outputs['gui', combined] = list(planned_outputs(gui_project, clips, output))

    separate = projects[False]
    counts = [TimingMap(separate.settings_for(SequenceRef.of(seq)), seq.frame_count).output_frames
              for seq in separate.ordered_sequences(clips)]
    references = [pixels(path, 80, 48) for path in outputs['gui', False]]
    assert [len(frames) for frames in references] == counts
    expected = np.concatenate(references)
    # Distinct clips make the ordering assertion meaningful, including the combined boundary.
    assert not np.array_equal(references[0][0], references[1][0])
    for adapter in ('gui', 'cli', 'mcp'):
        frames = [pixels(path, 80, 48) for path in outputs[adapter, False]]
        assert [len(part) for part in frames] == counts
        assert all(np.array_equal(actual, reference) for actual, reference in zip(frames, references))
        combined, = outputs[adapter, True]
        assert np.array_equal(pixels(combined, 80, 48), expected)
    assert baseline.read_bytes() == baseline_bytes
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in source_hashes} == source_hashes
    assert not list(tmp_path.rglob('.ptm-job-*'))
    assert not list(tmp_path.rglob('combined-*'))
