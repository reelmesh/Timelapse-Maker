"""Portable controls stay inside a closed, codec-specific worker protocol."""
from pathlib import Path

import pytest

from timelapse_maker import native, presets
from timelapse_maker.delivery_options import ADVANCED_FIELDS, target_kbps
from timelapse_maker.engine import CODECS, RenderSettings, Sequence, ffmpeg_command, render_settings_from_dict, scale_filter
from timelapse_maker.project import Project, save_project, load_project
from timelapse_maker.size_estimate import estimate_bytes


@pytest.fixture
def sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(native, 'native_executable', lambda: Path('/mock/native'))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    return Sequence(tmp_path, 'A', '.tif', 1, 4, tuple(tmp_path / f'A{i:04}.tif' for i in range(1, 25)))


@pytest.mark.parametrize('bad', [
    {'two_pass': 1}, {'two_pass': True}, {'codec_id': 'vp9_webm', 'two_pass': True},
    {'codec_id': 'h264_lossless_mp4', 'enc_speed': 'fast'}, {'codec_id': 'h265_mp4', 'enc_profile': 'high'},
    {'codec_id': 'h265_mp4', 'enc_tune': 'film'}, {'codec_id': 'vp9_webm', 'output_range': 'limited'},
    {'codec_id': 'prores_mov', 'rate_control': 'size'}, {'codec_id': 'h264_nvenc_mp4', 'enc_speed': 'p7'},
    {'enc_tune': 'film:threads=32'}, {'enc_profile': []}, {'enc_level': '9'}, {'enc_level': '5.2', 'crf': 0},
    {'rate_control': 'cbr'}, {'bitrate_kbps': 63}, {'bitrate_kbps': 300001}, {'bitrate_kbps': '100'},
    {'target_mib': False}, {'target_mib': 0}, {'target_mib': 1000001}, {'scale_algorithm': 'area:movie=bad'},
    {'sharpen': -1}, {'sharpen': True}, {'sharpen': 101}, {'sharpen': 9.5}, {'output_range': 'guess'},
    {'output_colour': 'HDR'}, {'metadata_mode': 'custom'}, {'metadata_mode': 'all'},
    {'metadata_comment': 'abc\n'}, {'metadata_comment': '--output'}, {'metadata_comment': 'á' * 1025},
])
def test_untrusted_project_parameters_fail_closed(bad):
    with pytest.raises(ValueError):
        render_settings_from_dict(bad)


@pytest.mark.parametrize('mode', ['quality', 'bitrate', 'size'])
def test_controls_round_trip_and_reach_both_commands(sequence, tmp_path, mode):
    settings = RenderSettings(rate_control=mode, bitrate_kbps=14000, target_mib=2, enc_speed='fast',
                              enc_tune='film', enc_profile='main', enc_level='4.1', sharpen=12,
                              scale_algorithm='bicubic', scale='1080p', output_colour='tag-srgb',
                              output_range='limited', metadata_mode='custom', metadata_comment='Dawn · Camera 1')
    assert set(ADVANCED_FIELDS) <= set(presets.EXPORT_FIELDS)
    project = Project(settings=settings)
    path = tmp_path / 'project.tlmaker'
    save_project(project, path)
    assert load_project(path).settings == settings
    preset = presets.save_export_preset('Handoff', settings, tmp_path / 'presets')
    assert presets.load_export_preset('Handoff', preset.parent) == settings
    assert presets.apply_export_preset(settings, RenderSettings()) == RenderSettings()
    cli, destination = ffmpeg_command(sequence, tmp_path, settings)
    command = native.native_command(sequence, settings, destination, [])
    options = {command[i + 1]: command[i + 2] for i, key in enumerate(command) if key == '--option'}
    for flag, value in {'preset': 'fast', 'tune': 'film', 'profile': 'main', 'level': '4.1'}.items():
        assert options[flag] == cli[cli.index('-' + flag + (':v' if flag == 'profile' else '')) + 1] == value
    if mode == 'quality':
        assert options['crf'] == '23' and 'b' not in options
    else:
        expected = 14000 if mode == 'bitrate' else 16777
        assert options['b'] == cli[cli.index('-b:v') + 1] == str(expected * 1000)
        assert 'crf' not in options and '-crf' not in cli
        assert estimate_bytes(settings, 1920, 1080, 24, 24) == expected * 125
    assert '--custom-sampler' in command
    assert command[command.index('--output-colour') + 1] == 'tag-srgb'
    assert command[command.index('--output-range') + 1] == 'limited'
    assert 'flags=bicubic' in scale_filter(settings) and 'convolution=' in scale_filter(settings)
    assert 'lutrgb' not in scale_filter(settings)


def test_combined_target_uses_total_duration_and_two_pass_limit(sequence, tmp_path):
    settings = RenderSettings(codec_id='vp9_10bit_webm', two_pass=True, rate_control='size', target_mib=2,
                              enc_speed='slow', enc_tune='ssim')
    command = native.native_command(sequence, settings, tmp_path / 'v.webm', [], delivery_frames=48)
    assert command[command.index('b') + 1] == '8389000'
    assert command[command.index('--two-pass') + 1] == '48'
    assert command[command.index('cpu-used') + 1] == '0'
    assert 'crf' not in command and 'ssim' in command
    with pytest.raises(ValueError, match='50,000'):
        native.native_command(sequence, settings, tmp_path / 'v.webm', [], delivery_frames=50001)
    with pytest.raises(ValueError, match='duration'):
        target_kbps(settings, 1)
    assert estimate_bytes(settings, 100, 100, 1, 24) is None


@pytest.mark.parametrize('values', [{'output_colour': 'tag-bt709'}, {'output_range': 'full'},
                                    {'enc_level': '4.1'}, {'codec_id': 'vp9_webm', 'two_pass': True, 'rate_control': 'bitrate'}])
def test_native_only_options_never_fall_back(sequence, tmp_path, monkeypatch, values):
    monkeypatch.setattr(native, 'native_executable', lambda: None)
    with pytest.raises(ValueError, match='native'):
        native.native_command(sequence, RenderSettings(**values), tmp_path / 'v.mp4', ['ffmpeg'])


def test_old_documents_have_neutral_defaults_for_all_profiles():
    for key, codec in CODECS.items():
        settings = render_settings_from_dict({'codec_id': key})
        assert settings == RenderSettings(codec_id=key)
        assert not scale_filter(settings)
        from timelapse_maker.delivery_options import encoder_options
        assert encoder_options(settings, codec, None) == codec.options(settings.crf)
