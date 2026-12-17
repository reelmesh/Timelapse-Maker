"""Reduced-decode flag plumbing for still previews and playback caches (no media)."""
import pytest

from timelapse_maker.engine import Sequence
from timelapse_maker.native import playback_cache_command, still_preview_command


@pytest.fixture
def renderer(tmp_path, monkeypatch):
    binary = tmp_path / 'renderer'
    binary.write_text(''); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    return binary


def scale_of(command):
    return command[command.index('--decode-scale') + 1] if '--decode-scale' in command else None


def test_still_preview_default_has_no_decode_scale(renderer, tmp_path):
    command = still_preview_command(tmp_path / 'a.jpg', tmp_path / 'out' / 'a.png')
    assert '--decode-scale' not in command
    explicit = still_preview_command(tmp_path / 'a.jpg', tmp_path / 'out' / 'a.png', decode_scale=1)
    temporary = command.index('--temporary') + 1  # private job directory is random per call
    assert explicit[:temporary] + explicit[temporary + 1:] == command[:temporary] + command[temporary + 1:]


@pytest.mark.parametrize('scale', [2, 4, 8])
def test_still_preview_appends_decode_scale(renderer, tmp_path, scale):
    command = still_preview_command(tmp_path / 'a.jpg', tmp_path / 'out' / 'a.png', 730, decode_scale=scale)
    assert scale_of(command) == str(scale) and command.count('--decode-scale') == 1
    assert command[command.index('--still-preview') + 1] == '1'
    assert '730/iw' in command[command.index('--filter') + 1]


@pytest.mark.parametrize('scale', [0, 3, 16, -1, 2.0, '2', True, None])
def test_decode_scale_rejects_invalid_values(renderer, tmp_path, scale):
    with pytest.raises(ValueError, match='Decode scale'):
        still_preview_command(tmp_path / 'a.jpg', tmp_path / 'a.png', decode_scale=scale)


def sequence(tmp_path, count=3):
    return Sequence(tmp_path, 'P', '.JPG', 1, 4, tuple(tmp_path / f'P{i:04d}.JPG' for i in range(1, count + 1)))


def test_playback_cache_passes_size_and_decode_scale(renderer, tmp_path):
    command = playback_cache_command(sequence(tmp_path), tmp_path / 'c' / 'f.ptmcache', 64,
                                     indices=[0, 2], max_size=730, decode_scale=4)
    assert scale_of(command) == '4'
    assert '--still-preview' not in command and command[command.index('--preview-cache') + 1] == '1'
    assert '730/iw' in command[command.index('--filter') + 1]
    assert command[command.index('--preview-indices') + 1] == '0,2'
    assert command[command.index('--cache-mib') + 1] == '64'
    default = playback_cache_command(sequence(tmp_path), tmp_path / 'c' / 'f.ptmcache')
    assert '--decode-scale' not in default and '1280/iw' in default[default.index('--filter') + 1]


@pytest.mark.parametrize('kwargs', [dict(max_size=1), dict(max_size=1281), dict(max_size=730.0), dict(decode_scale=5)])
def test_playback_cache_validates_size_and_scale(renderer, tmp_path, kwargs):
    with pytest.raises(ValueError):
        playback_cache_command(sequence(tmp_path), tmp_path / 'c' / 'f.ptmcache', **kwargs)
