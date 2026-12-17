"""Worker backend selection for spatial maps; planning only, no renderer runs."""
from dataclasses import replace

import pytest

from timelapse_maker import hardware
from timelapse_maker.engine import RenderSettings, Sequence
from timelapse_maker.native import native_command
from test_frame_preview import png

LENS = {'lens_manual_enabled': True, 'lens_manual_amount': .08}
GEOMETRY = {
    'lens': LENS,
    'straighten': {'straighten_enabled': True, 'straighten_angle': 3., 'straighten_auto_fill': False},
    'warp': {'warp_enabled': True, 'warp_points': ((.5, .5, .04, -.03),)},
    'pan_zoom_lens': {**LENS, 'pan_zoom_enabled': True, 'pan_zoom_start': (0, 0, 8, 6), 'pan_zoom_end': (2, 1, 4, 3)},
}
PAN_ZOOM = {'pan_zoom_enabled': True, 'pan_zoom_start': (0, 0, 8, 6), 'pan_zoom_end': (2, 1, 4, 3)}


@pytest.fixture
def plan(tmp_path, monkeypatch):
    worker = tmp_path / 'worker'; worker.touch(); worker.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(worker))
    frame = tmp_path / 'A000.png'; frame.write_bytes(png())
    sequence = Sequence(tmp_path, 'A', '.png', 0, 1, (frame,))

    def command(backend, gpu=True, **changes):
        monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
        monkeypatch.setattr(hardware, 'gpu_allowed', lambda preference='auto': gpu)  # host-independent probe
        result = native_command(sequence, replace(RenderSettings(codec_id='ffv1_mkv'), **changes), tmp_path / 'out.mkv', [])
        return result[result.index('--backend') + 1], result
    return command


@pytest.mark.parametrize('feature', GEOMETRY)
@pytest.mark.parametrize('backend', ['auto', 'cuda', 'cpu'])
def test_geometry_passes_cpu_auto_and_cuda_through(plan, feature, backend):
    selected, command = plan(backend, **GEOMETRY[feature])
    assert selected == backend and '--geometry-inverse' in command


@pytest.mark.parametrize('feature', GEOMETRY)
def test_automatic_geometry_uses_cpu_without_an_allowed_gpu(plan, feature):
    selected, command = plan('auto', gpu=False, **GEOMETRY[feature])
    assert selected == 'cpu' and '--geometry-inverse' in command


@pytest.mark.parametrize('feature', GEOMETRY)
def test_geometry_rejects_hip(plan, feature):
    with pytest.raises(ValueError):
        plan('hip', **GEOMETRY[feature])


def test_pure_pan_zoom_stays_on_cpu(plan):
    selected, command = plan('auto', **PAN_ZOOM)
    assert selected == 'cpu' and '--pan-start' in command and '--geometry-inverse' not in command
    for backend in ('cuda', 'hip'):
        with pytest.raises(ValueError, match='CPU'):
            plan(backend, **PAN_ZOOM)
