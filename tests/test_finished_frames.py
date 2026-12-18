"""Finished viewer frames: the edit stack rendered into playback cache windows from a reduced JPEG decode.

The windows must look like today's full-decode output still of the same frame, and stacks that cannot be cached
per source frame must not produce a recipe.
"""
from dataclasses import replace
import io
import subprocess
import tempfile
from pathlib import Path

import pytest

from test_native import native_binary  # noqa: F401  (fixture)
from timelapse_maker.engine import RenderSettings, find_sequences
from timelapse_maker.native import finished_window_recipe, playback_cache_command
from timelapse_maker.playback import PlaybackCache
from timelapse_maker.runner import FFmpegRunner

W, H = 4096, 2304  # large enough that the recipe picks a reduced decode (long side / scale >= 1024)
BASE = RenderSettings(input_fps=24, output_fps=24)


class Project:
    def __init__(self, settings): self.settings = settings
    def settings_for(self, _ref, **_): return self.settings


@pytest.fixture
def clip(tmp_path, native_binary):  # noqa: F811
    np = pytest.importorskip('numpy')
    y, x = np.mgrid[:H, :W]
    folder = tmp_path / 'clip'; folder.mkdir()
    for n in range(6):
        image = np.stack([(x + 40 * n) % 256, y * 255 / (H - 1), ((x // 120 + y // 120) % 2) * 200 + 20], axis=-1)
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb24',
                        '-video_size', f'{W}x{H}', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'mjpeg', '-q:v', '2',
                        str(folder / f'F{n + 1:04d}.jpg')], input=image.astype('u1').tobytes(), capture_output=True, check=True)
    return find_sequences(folder)[0]


CASES = {
    'crop_straighten_spots': dict(crop_enabled=True, crop_x=320, crop_y=240, crop_width=2560, crop_height=1440,
                                  straighten_enabled=True, straighten_angle=2.5,
                                  spots_enabled=True, spots=((1400., 1000., 60.),)),
    'lens': dict(lens_manual_enabled=True, lens_manual_amount=0.1),
    'crop_only': dict(crop_enabled=True, crop_x=800, crop_y=400, crop_width=2048, crop_height=1152),
}


@pytest.mark.parametrize('case', CASES)
def test_finished_window_matches_full_still(clip, tmp_path, case):
    np = pytest.importorskip('numpy'); Image = pytest.importorskip('PIL.Image')
    from timelapse_maker.preview import frame_preview
    settings = replace(BASE, **CASES[case])
    key, plan, hook = finished_window_recipe(clip, settings)
    assert plan[1] > 1  # a reduced decode
    directory = tempfile.TemporaryDirectory(dir=tmp_path)
    command = hook(playback_cache_command(clip, Path(directory.name) / 'frames.ptmcache',
                                          max_size=plan[0], decode_scale=plan[1]), 0)
    logs = []
    assert FFmpegRunner().run(command, clip.frame_count, on_log=logs.append) == 0, '\n'.join(logs)[-1500:]
    assert 'decode_lowres=' in '\n'.join(logs) and 'decode_lowres=0' not in '\n'.join(logs)
    cache = PlaybackCache(directory, clip)
    try:
        for index in (0, 5):
            window = np.frombuffer(cache.read(index), np.uint8).reshape(cache.height, cache.width, 3).astype(int)
            _meta, png = frame_preview(Project(settings), clip, tmp_path / 'stills', FFmpegRunner(), output_frame=index)
            still = Image.open(io.BytesIO(png)).convert('RGB').resize((cache.width, cache.height), Image.LANCZOS)
            assert np.abs(window - np.asarray(still).astype(int)).mean() < 3, (case, index)
    finally:
        cache.close()


def test_recipe_key_follows_pixel_settings_only(clip):
    crop = replace(BASE, crop_enabled=True, crop_x=0, crop_y=0, crop_width=960, crop_height=540)
    first, second = finished_window_recipe(clip, crop), finished_window_recipe(clip, replace(crop, output_fps=30))
    assert first[0] == second[0]
    assert finished_window_recipe(clip, replace(crop, crop_x=8))[0] != first[0]


def test_no_recipe_for_neutral_or_uncacheable_stacks(clip):
    assert finished_window_recipe(clip, BASE) is None  # proxies already show it
    crop = replace(BASE, crop_enabled=True, crop_x=0, crop_y=0, crop_width=960, crop_height=540)
    assert finished_window_recipe(clip, replace(crop, denoise_enabled=True, denoise_frames=3)) is None
    # Exposure or Stabilize without their analysis: the viewer keeps the proxy until it is ready.
    assert finished_window_recipe(clip, replace(crop, deflicker_enabled=True)) is None


def test_output_viewer_draws_finished_frames_and_follows_edits(clip, tmp_path, monkeypatch):
    import time
    from test_relink_ui import window_for_test, settle
    from timelapse_maker.app import Gio, Gtk
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    window = window_for_test(full=True)
    monkeypatch.setattr(window, '_preview_cache_root', lambda: tmp_path / 'cache')

    def finished(seconds=120):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            window.output_area.do_snapshot(Gtk.Snapshot())
            shown, memo = getattr(window, '_finished_shown', None), getattr(window, '_finished_memo', None)
            if shown is not None and memo is not None and memo[2] is not None and shown[0][0] == memo[2].key:
                return memo[2].key
            settle(); time.sleep(.05)
        raise AssertionError('no finished frame drawn')

    try:
        window._drop_folder(None, Gio.File.new_for_path(str(clip.directory)), 0, 0)
        for _ in range(200):
            if window.preview_pixbuf is not None: break
            settle(); time.sleep(.05)
        window._confirm_import(); settle()
        window._open_in_framing(); settle()
        window._change_cleanup({'spots_enabled': True, 'spots': ((1400., 1000., 60.),)}); settle()
        window._select_edit_tool('warp'); settle()
        first = finished()
        from timelapse_maker.app import _FINISHED_RAM, GdkPixbuf
        # Pixels only: a retained texture keeps its GPU copy, and hundreds of them stalled GTK's renderer for seconds.
        assert _FINISHED_RAM.frames and all(isinstance(p, GdkPixbuf.Pixbuf) for p in _FINISHED_RAM.frames.values())
        ref = window.active_ref
        states = window._render_states(ref)
        assert states.state(window._source_preview_index(window._preview_index)) == 2   # the shown frame is ready
        assert {states.state(i) for i in range(len(window._preview_frames))} <= {0, 1, 2}
        for _ in range(20): settle()
        assert not window.output_render_note.get_visible()
        assert window._render_activity() is None or window._render_activity()[0].startswith('Rendering effects')
        window._change_cleanup({'spots': ((1400., 1000., 60.), (600., 600., 40.))}); settle()
        second = finished()
        assert second != first  # the edit is a new cache key; the old windows stay for undo
        window._change_cleanup({'spots_enabled': False}); settle()
        window.output_area.do_snapshot(Gtk.Snapshot())
        for _ in range(100):
            if getattr(window, '_finished_pending', None) is None: break
            settle(); time.sleep(.05)
        assert window._finished_memo[2] is None  # a neutral stack: the proxy is the finished picture
    finally:
        window._stop_background_work(); window.destroy(); settle()


def test_recipe_falls_back_to_cpu_after_a_gpu_failure(clip, tmp_path, monkeypatch):
    from timelapse_maker import hardware
    from timelapse_maker.native import playback_cache_command
    monkeypatch.delenv('TIMELAPSE_PREVIEW_BACKEND', raising=False)
    monkeypatch.setattr(hardware, 'gpu_allowed', lambda preference='auto': True)
    _key, _plan, hook = finished_window_recipe(clip, replace(BASE, **CASES['crop_only']), files=tmp_path / 'r')
    backend = lambda: (c := hook(playback_cache_command(clip, tmp_path / 'out'), 0))[c.index('--backend') + 1]
    assert backend() == 'cuda'
    assert hook.fallback() and backend() == 'cpu'      # the failed window and later ones render on the CPU
    assert not hook.fallback()                         # nothing safer left: the window is marked failed
