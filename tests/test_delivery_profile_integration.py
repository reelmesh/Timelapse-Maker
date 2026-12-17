"""Small guarded CPU encodes, shared discovery and GTK profile selection."""
from dataclasses import replace
from pathlib import Path
import json
import subprocess

import pytest

from timelapse_maker import cli
from timelapse_maker.engine import CODECS, CODEC_PROFILES, RenderSettings, delivery_profiles, find_sequences
from timelapse_maker.operations import ProjectSession
from timelapse_maker.project import Project, SequenceRef, save_project, load_project
from timelapse_maker.rendering import render_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary

NEW_PROFILES = {
    'h265_mp4': 'Main', 'h265_10bit_mp4': 'Main 10',
    'vp9_10bit_webm': 'Profile 2',
    'prores_422_mov': 'Standard', 'prores_lt_mov': 'LT', 'prores_proxy_mov': 'Proxy',
    'dnxhr_hqx_mov': 'DNXHR HQX',
}


@pytest.fixture
def photos(tmp_path, native_binary):
    import numpy as np
    from test_native import _profiled_png, _matrix_icc
    source = tmp_path / 'photos'; source.mkdir()
    y, x = np.mgrid[:144, :256]
    pixels = np.stack((x*250, y*440, (x+y)*160), axis=-1).astype('uint16')
    for prefix in ('A', 'B'):
        _profiled_png(source / f'{prefix}000.png', pixels, _matrix_icc(False))
    return find_sequences(source)


@pytest.mark.parametrize('codec_id', NEW_PROFILES)
@pytest.mark.parametrize('combined', [False, True])
def test_profile_native_preflight_encode_and_decode(photos, tmp_path, codec_id, combined):
    project = Project(settings=RenderSettings(codec_id=codec_id, crf=19),
                      selected_sequences=tuple(map(SequenceRef.of, photos)), combine_sequences=combined)
    logs = []
    result = render_project(project, photos, tmp_path / 'out', FFmpegRunner(), tmp_path / 'cache', log=logs.append)
    assert result.success, '\n'.join(logs) + result.message
    assert len(result.completed) == (1 if combined else 2)
    for output in result.completed:
        probe = subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
                                'stream=codec_name,profile,pix_fmt,width,height,nb_read_frames', '-of', 'json', str(output)],
                               capture_output=True, text=True, timeout=15, check=True)
        stream = json.loads(probe.stdout)['streams'][0]
        assert stream['profile'] == NEW_PROFILES[codec_id]
        assert stream['pix_fmt'] == CODECS[codec_id].pix_fmt
        assert (stream['width'], stream['height'], int(stream['nb_read_frames'])) == (256, 144, 2 if combined else 1)
        subprocess.run(['ffmpeg','-v','error','-i',str(output),'-f','null','-'], capture_output=True, timeout=15, check=True)
    assert not list((tmp_path / 'out').glob('.ptm-*'))


def test_cli_mcp_discover_and_validate_profile(photos, tmp_path, capsys):
    from timelapse_maker.automation import AutomationService
    import time
    assert cli.main(['delivery-profiles', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['profiles'] == delivery_profiles()
    project = Project(input_folder=str(photos[0].directory), output_folder=str(tmp_path / 'out'),
                      settings=RenderSettings(codec_id='dnxhr_hqx_mov'), selected_sequences=tuple(map(SequenceRef.of, photos)))
    path = tmp_path / 'project.tlmaker'; save_project(project, path)
    assert cli.main(['validate', str(path), '--cache-dir', str(tmp_path / 'cli-cache'), '--json']) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked['success'] and not checked['completed']
    assert all(not Path(p).exists() for p in checked['planned'])
    service = AutomationService([tmp_path], [tmp_path], tmp_path / 'mcp-cache')
    try:
        assert service.capabilities()['delivery_profiles'] == delivery_profiles()
        opened = service.project_open(str(path))
        job = service.render_validate(opened['session_id'], opened['revision'])
        deadline = time.monotonic() + 15
        while True:
            state = service.job_status(job['id'])
            if state['state'] in {'succeeded', 'failed', 'cancelled'}: break
            assert time.monotonic() < deadline
            time.sleep(.02)
        assert state['state'] == 'succeeded', state
        assert state['result']['planned'] == checked['planned']
    finally:
        service.close()


def test_gui_select_profile_save_reopen_and_undo(tmp_path, monkeypatch):
    from timelapse_maker import app
    from test_relink_ui import window_for_test, settle
    from test_m3_viewer import snapshot
    if app.Gdk.Display.get_default() is None: pytest.skip('requires guarded Wayland')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    try:
        window.tabs['Export'].set_active(True); settle()
        window.format_choice.set_active_id('webm'); settle()
        original = window.history.current
        window.export_profile.set_active_id('vp9_10bit_webm'); settle()
        assert window._settings().codec_id == 'vp9_10bit_webm'
        assert window.history.undo() == original
        window._apply_project(window.history.redo()); settle()
        assert window.export_profile.get_active_id() == 'vp9_10bit_webm'
        window.preset_entry.set_text('Ten bit'); window._save_preset()
        saved = tmp_path / 'project.tlmaker'; save_project(window._project_from_ui(), saved)
        window._apply_project(load_project(saved)); settle()
        assert window.export_profile.get_active_id() == 'vp9_10bit_webm'
        assert window.export_profile.choices['vp9_10bit_webm'] == CODEC_PROFILES['vp9_10bit_webm']
        window.format_choice.set_active_id('mov'); settle()
        window.export_profile.set_active_id('prores_lt_mov'); settle()
        assert window._settings().codec_id == 'prores_lt_mov' and not window.crf.get_sensitive()
        window._load_preset('Ten bit'); settle()
        assert window._settings().codec_id == 'vp9_10bit_webm' and window.crf.get_sensitive()
        for name, width, height in [('normal', 1280, 820), ('compact', 1000, 700)]:
            window.set_default_size(width, height); settle()
            snapshot(window, tmp_path / f'delivery-profiles-{name}.png')
    finally:
        window._stop_background_work(); window.destroy(); settle()


@pytest.mark.parametrize('combined', [False, True])
@pytest.mark.parametrize('failure', ['encoder', 'pixel_format', 'geometry'])
def test_native_admission_failure_preserves_outputs(photos, tmp_path, monkeypatch, combined, failure):
    from timelapse_maker.deflicker import ExposureSession
    from timelapse_maker.rendering import planned_outputs
    settings = RenderSettings(codec_id='dnxhr_hqx_mov', deflicker_enabled=True)
    if failure == 'encoder':
        monkeypatch.setitem(CODECS, settings.codec_id, replace(CODECS[settings.codec_id], codec='ptm_missing_encoder'))
    elif failure == 'pixel_format':
        monkeypatch.setitem(CODECS, settings.codec_id, replace(CODECS[settings.codec_id], pix_fmt='gbrp16le'))
    else:
        settings = replace(settings, scale='custom', custom_width=128, custom_height=64)
    project = Project(settings=settings, selected_sequences=tuple(map(SequenceRef.of, photos)), combine_sequences=combined)
    destination = tmp_path / 'out'; destination.mkdir()
    outputs = planned_outputs(project, photos, destination)
    for path in outputs: path.write_bytes(b'previous export')
    monkeypatch.setattr(ExposureSession, 'prepare', lambda *args: pytest.fail('Analysis before failed preflight'))
    logs = []
    result = render_project(project, photos, destination, FFmpegRunner(), tmp_path / 'cache', overwrite=True, log=logs.append)
    assert not result.success and not result.completed and not result.cancelled, logs
    assert all(path.read_bytes() == b'previous export' for path in outputs)
    assert not list(destination.glob('.ptm-*'))
    assert any('encoder' in line.lower() or 'pixel format' in line.lower() or 'dimensions' in line.lower() for line in logs), logs
