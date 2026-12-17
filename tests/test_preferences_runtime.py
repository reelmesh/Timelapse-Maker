from dataclasses import replace
from types import SimpleNamespace

from timelapse_maker import native, playback, preferences
from timelapse_maker.engine import RenderSettings, Sequence


def test_backend_preference_environment_precedence_and_batch_snapshot(tmp_path, monkeypatch):
    binary = tmp_path / 'renderer'; binary.touch(); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    monkeypatch.delenv('TIMELAPSE_BACKEND', raising=False)
    values = dict(preferences.DEFAULTS, **{'processing-backend': 'cuda'})
    monkeypatch.setattr(preferences, 'read_preferences', lambda: {'values': values.copy()})
    seq = Sequence(tmp_path, 'A', '.png', 1, 3, (tmp_path / 'A001.png',))
    def backend():
        command = native.native_command(seq, RenderSettings(), tmp_path / 'out.mkv', [])
        return command[command.index('--backend') + 1]
    assert backend() == 'cuda'
    @preferences.freeze_runtime_preferences
    def batch():
        first = backend()
        values['processing-backend'] = 'cpu'
        assert backend() == first == 'cuda'
    batch()
    assert backend() == 'cpu'
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    from timelapse_maker import hardware
    monkeypatch.setattr(hardware, 'gpu_allowed', lambda preference='auto': True)
    assert backend() == 'auto'
    # Automatic never asks for the GPU where the hardware policy refuses it (no probe or no memory limit).
    monkeypatch.setattr(hardware, 'gpu_allowed', lambda preference='auto': False)
    assert backend() == 'cpu'


def test_cache_preference_caps_slots_without_raising_existing_limit(monkeypatch):
    chunk = SimpleNamespace(source_size=(1280, 720), width=1280, height=720,
                            frame_bytes=1280*720*3)
    monkeypatch.setattr(playback, 'runtime_values', lambda: {'preview-cache-mib': 128})
    cache = playback.PlaybackSession(None, None, 0, chunk, None)
    try:
        assert cache._slots == 2
        assert cache._slots * (playback.HEADER.size + playback.CHUNK_FRAMES * chunk.frame_bytes) <= 128*1024**2
    finally:
        cache._executor.shutdown()
    monkeypatch.setattr(playback, 'runtime_values', lambda: {'preview-cache-mib': 5120})
    monkeypatch.setattr(playback, 'CACHE_MAX_BYTES', 128*1024**2)
    cache = playback.PlaybackSession(None, None, 0, chunk, None)
    try:
        assert cache._slots == 2
    finally:
        cache._executor.shutdown()
