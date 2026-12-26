from dataclasses import replace
from pathlib import Path
import json
import os
import subprocess
import time

import pytest

from timelapse_maker.engine import CODECS, RenderSettings, Sequence, ffmpeg_command, find_sequences
from timelapse_maker.native import native_command, native_executable, still_preview_command
from timelapse_maker.runner import FFmpegRunner, _with_progress

# NVENC needs the GPU and its memory containment: only the guarded NVIDIA qualification sets PTM_TEST_HW_ENCODER.
CODEC_IDS = [pytest.param(codec_id, marks=pytest.mark.skipif(
    codec.codec.endswith('_nvenc') and os.environ.get('PTM_TEST_HW_ENCODER') != 'nvenc', reason='guarded NVIDIA qualification only'))
    for codec_id, codec in CODECS.items()]


def test_native_plan_retains_timing_and_codec_options(tmp_path, monkeypatch):
    binary = tmp_path / 'renderer'
    binary.write_text(''); binary.chmod(0o700)
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(binary))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cuda')
    seq = Sequence(tmp_path, 'A', '.tif', 1, 4, (tmp_path / 'A0001.tif',))
    settings = RenderSettings(codec_id='ffv1_mkv', crop_enabled=True, crop_x=3, crop_y=1,
                              crop_width=40, crop_height=32, scale='custom', custom_width=20, custom_height=16,
                              retime_enabled=True, retime_preset='ease_in', retime_speed=2)
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    command = native_command(seq, settings, output, fallback)
    assert _with_progress(command) == command
    assert 'crop=' in command[command.index('--filter') + 1]
    post = command[command.index('--gpu-filter') + 1]
    assert 'crop=' not in post and 'scale=' not in post and 'setpts=' in post
    assert 'gbrp16le' in post
    temporary = Path(command[command.index('--temporary') + 1])
    assert temporary.parent.parent == tmp_path and temporary.parent.name.startswith('.ptm-job-')
    assert not temporary.parent.exists()


def test_native_discovery_respects_explicit_disable_and_errors(monkeypatch):
    monkeypatch.setenv('TIMELAPSE_RENDERER', 'ffmpeg')
    assert native_executable() is None
    monkeypatch.setenv('TIMELAPSE_RENDERER', '/does/not/exist')
    with pytest.raises(ValueError, match='not executable'):
        native_executable()


@pytest.fixture
def native_binary(monkeypatch):
    path = Path(os.environ.get('PTM_TEST_RENDERER', Path(__file__).resolve().parents[1] / 'build-native/native/timelapse-render'))
    if not path.is_file():
        pytest.skip('build the native worker to run media integration checks')
    monkeypatch.setenv('TIMELAPSE_RENDERER', str(path))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cpu')
    monkeypatch.setenv('TIMELAPSE_MEMORY_MIB', '2048')
    monkeypatch.setenv('TIMELAPSE_VRAM_MIB', '1024')
    return path


@pytest.fixture
def rgb16_sequence(tmp_path, native_binary):
    np = pytest.importorskip('numpy')
    y, x = np.mgrid[:64, :96]
    first = np.stack(((x * 701 + y * 17) % 65536, (x * 113 + y * 997) % 65536,
                      (x * 199 + y * 509) % 65536), axis=-1).astype('<u2')
    images = []
    for index in range(4):
        image = ((first.astype('uint32') + index * 31) % 65536).astype('<u2')
        images.append(image)
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', '96x64', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff',
                        str(tmp_path / f'A{index + 1:04d}.tif')], input=image.tobytes(), capture_output=True, check=True)
    return find_sequences(tmp_path)[0], np.stack(images)


def render(seq, folder, settings, overrides=()):
    fallback, output = ffmpeg_command(seq, folder, settings)
    command = native_command(seq, settings, output, fallback)
    for flag, value in overrides:
        command[command.index(flag) + 1] = str(value)
    logs = []; updates = []
    code = FFmpegRunner().run(command, seq.frame_count, lambda frame, total: updates.append((frame, total)), logs.append)
    return code, output, logs, updates


def pixels(path, width, height):
    np = pytest.importorskip('numpy')
    output = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path), '-pix_fmt', 'rgb48le',
                             '-f', 'rawvideo', 'pipe:1'], capture_output=True, check=True).stdout
    return np.frombuffer(output, dtype='<u2').reshape(-1, height, width, 3)


@pytest.mark.parametrize('gray', [False, True])
def test_still_preview_matches_managed_export(native_binary, tmp_path, monkeypatch, gray):
    np = pytest.importorskip('numpy')
    ramp = np.arange(65536, dtype='uint16').reshape(256, 256)
    source = ramp if gray else np.stack([ramp, np.flip(ramp, 0), np.flip(ramp, 1)], axis=-1)
    _profiled_png(tmp_path / 'A001.png', source, _matrix_icc(gray))
    seq = find_sequences(tmp_path)[0]
    code, export, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    literal = tmp_path / 'frame %04d été.png'
    seq.frames[0].rename(literal)
    output = tmp_path / 'preview.png'; logs = []
    with monkeypatch.context() as isolated:
        isolated.setenv('PATH', '')
        assert FFmpegRunner().run(still_preview_command(literal, output), on_log=logs.append) == 0, logs
    assert 'source_size=256x256' in ''.join(logs)
    assert np.array_equal(pixels(output, 256, 256), pixels(export, 256, 256))
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('dimensions,expected', [((1440, 2560), (720, 1280)), ((2000, 2), (1280, 2)), ((2, 2000), (2, 1280))])
def test_still_preview_bounds_and_failed_replacement(native_binary, tmp_path, dimensions, expected):
    image = pytest.importorskip('PIL.Image')
    source = tmp_path / 'large.png'; output = tmp_path / 'preview.png'
    image.new('RGB', dimensions, (80, 120, 160)).save(source)
    command = still_preview_command(source, output); logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    with image.open(output) as preview:
        assert preview.size == expected
    assert f'source_size={dimensions[0]}x{dimensions[1]}' in ''.join(logs)
    previous = output.read_bytes()
    original = source.read_bytes(); logs = []
    assert FFmpegRunner().run(still_preview_command(source, source), on_log=logs.append) != 0
    assert 'preview output must not replace its source image' in ''.join(logs)
    assert source.read_bytes() == original
    invalid = still_preview_command(source, output)
    invalid[invalid.index('--frames') + 1] = '2'
    logs = []
    assert FFmpegRunner().run(invalid, on_log=logs.append) != 0
    assert 'still preview requires one frame' in ''.join(logs)
    assert output.read_bytes() == previous
    source.write_bytes(b'corrupt')
    assert FFmpegRunner().run(still_preview_command(source, output)) != 0
    assert output.read_bytes() == previous
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_preserves_all_16_bits_and_exact_odd_crop(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    seq, original = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', crop_enabled=True, crop_x=5, crop_y=3, crop_width=72, crop_height=54)
    code, output, logs, updates = render(seq, tmp_path, settings)
    assert code == 0, logs
    actual = pixels(output, 72, 54)
    assert np.array_equal(actual, original[:, 3:57, 5:77])
    assert np.unique(actual).size > 256
    assert updates[-1] == (4, 4)
    assert 'source_depth=16' in ''.join(logs)
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('preset', ['linear', 'ease_in', 'ease_out', 'ease_in_out', 'bullet_time'])
def test_native_retime_matches_reference_filter_graph(rgb16_sequence, tmp_path, preset):
    np = pytest.importorskip('numpy')
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=12, output_fps=24, retime_enabled=True,
                              retime_speed=2, retime_preset=preset, scale='custom', custom_width=48, custom_height=32)
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    command, _ = ffmpeg_command(seq, tmp_path, settings)
    reference = tmp_path / 'reference.mkv'; command[-1] = str(reference)
    subprocess.run(command, capture_output=True, check=True)
    assert np.array_equal(pixels(output, 48, 32), pixels(reference, 48, 32))


def test_native_budget_and_corrupt_input_preserve_existing_output(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv')
    _, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'original output')
    code, _, logs, _ = render(seq, tmp_path, settings, [('--memory-mib', 64)])
    assert code != 0 and 'budget' in ''.join(logs)
    assert output.read_bytes() == b'original output'
    seq.frames[1].write_bytes(b'corrupted')
    code, _, logs, _ = render(seq, tmp_path, settings)
    assert code != 0, logs
    assert output.read_bytes() == b'original output'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_missing_encoder_and_destination_failure(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv')
    code, output, logs, _ = render(seq, tmp_path, settings, [('--encoder', 'no_such_encoder')])
    assert code != 0 and 'encoder unavailable' in ''.join(logs) and not output.exists()
    output.mkdir()
    code, _, logs, _ = render(seq, tmp_path, settings)
    assert code != 0 and output.is_dir()
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_refuses_uncontained_gpu_before_opening_media(rgb16_sequence, tmp_path, monkeypatch):
    seq, _ = rgb16_sequence
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cuda')
    settings = RenderSettings(codec_id='ffv1_mkv')
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'previous export')
    cmd = native_command(seq, settings, output, fallback)
    cmd[cmd.index('--memory-mib') + 1] = '64'
    result = subprocess.run([*cmd, '--preflight', '1'], capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and 'requires a verified cgroup' in result.stderr
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_auto_fallback_and_forced_gpu_failure(rgb16_sequence, tmp_path, monkeypatch):
    if os.environ.get('PTM_TEST_CGROUP') != '1' and not os.environ.get('PTM_TEST_GPU'):
        pytest.skip('set PTM_TEST_CGROUP=1 to qualify the systemd user-scope path')
    seq, _ = rgb16_sequence
    monkeypatch.setenv('TIMELAPSE_GPU_DIR', str(tmp_path / 'absent-modules'))
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'auto')
    settings = RenderSettings(codec_id='ffv1_mkv')
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0 and 'processing_backend=cpu' in ''.join(logs)
    original = output.read_bytes()
    monkeypatch.setenv('TIMELAPSE_BACKEND', 'cuda')
    code, _, logs, _ = render(seq, tmp_path, settings)
    assert code != 0 and 'requested GPU backend unavailable' in ''.join(logs)
    assert output.read_bytes() == original


def test_native_gpu_preserves_16bit_crop(rgb16_sequence, tmp_path, monkeypatch):
    backend = os.environ.get('PTM_TEST_GPU')
    if not backend:
        pytest.skip('set PTM_TEST_GPU=cuda or hip on the matching real hardware')
    monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
    seq, original = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', crop_enabled=True, crop_x=5, crop_y=3, crop_width=72, crop_height=54)
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    np = pytest.importorskip('numpy')
    assert np.array_equal(pixels(output, 72, 54), original[:, 3:57, 5:77])
    assert f'processing_backend={backend}' in ''.join(logs)
    code, _, logs, _ = render(seq, tmp_path, settings, [('--vram-mib', 1)])
    assert code != 0 and 'budget' in ''.join(logs)


def test_native_prores_preserves_ten_bit_output(rgb16_sequence, tmp_path):
    np = pytest.importorskip('numpy')
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='prores_mov')
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    info = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))
    assert info['streams'][0]['pix_fmt'] == 'yuv422p10le'
    reference, _ = ffmpeg_command(seq, tmp_path, settings)
    reference[-1] = str(tmp_path / 'reference.mov')
    subprocess.run(reference, capture_output=True, check=True)
    assert np.array_equal(pixels(output, 96, 64), pixels(reference[-1], 96, 64))


@pytest.mark.parametrize('failure', ['first_missing', 'last_missing', 'dimensions'])
def test_native_rejects_changed_sequence(rgb16_sequence, tmp_path, failure):
    seq, _ = rgb16_sequence
    if failure.endswith('missing'):
        seq.frames[0 if failure == 'first_missing' else -1].unlink()
    else:
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'color=size=32x32',
                        '-frames:v', '1', '-y', str(seq.frames[1])], capture_output=True, check=True)
    code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code != 0, logs
    assert not output.exists() and not list(tmp_path.glob('.ptm-job-*'))


def test_native_cancellation_preserves_output(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    # Slow enough to cancel after real encoding starts, without a timing-sensitive sleep.
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=1, output_fps=1000)
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'previous export')
    command = native_command(seq, settings, output, fallback)
    runner = FFmpegRunner()
    cancelled_at = []
    def progress(frame, total):
        if not cancelled_at:
            cancelled_at.append(time.monotonic())
            runner.cancel()
    code = runner.run(command, seq.frame_count, progress)
    assert cancelled_at and code != 0
    assert time.monotonic() - cancelled_at[0] < 3
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_runner_cleans_up_after_forced_kill(tmp_path):
    import sys
    temporary = tmp_path / '.ptm-job-test' / 'output.mkv'
    output = tmp_path / 'output.mkv'; output.write_bytes(b'previous export')
    script = ('import pathlib,signal,sys,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
              'pathlib.Path(sys.argv[sys.argv.index("--temporary")+1]).write_bytes(b"partial"); '
              'print("frame=1",flush=True); time.sleep(30)')
    runner = FFmpegRunner()
    code = runner.run([sys.executable, '-c', script, '--ptm-native=1', '--temporary', str(temporary),
                       '--output', str(output)], 10, lambda *_: runner.cancel())
    assert code != 0 and output.read_bytes() == b'previous export'
    assert not temporary.parent.exists()


def test_app_worker_renders_saved_project_crop(rgb16_sequence, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from timelapse_maker.app import MainWindow, GLib
    from timelapse_maker.project import Project, SequenceRef, Crop, save_project, load_project
    seq, original = rgb16_sequence
    ref = SequenceRef.of(seq)
    project = Project(str(tmp_path), str(tmp_path), RenderSettings(codec_id='ffv1_mkv'),
                      (ref,), ((ref, Crop(True, 5, 3, 72, 54)),), ref)
    path = tmp_path / 'saved.tlmaker'; save_project(project, path)
    finished = []; logs = []
    window = SimpleNamespace(_cancel_requested=False, runner=FFmpegRunner(), _append_log=logs.append,
                             _export_status=lambda *_: None, _render_finished=lambda message, result=None: finished.append(message),
                             _preview_cache_root=lambda: tmp_path / "cache")
    monkeypatch.setattr(GLib, 'idle_add', lambda callback, *args: callback(*args))
    MainWindow._render_worker(window, [seq], tmp_path, load_project(path))
    assert finished == ['Render queue finished.'], logs
    _, output = ffmpeg_command(seq, tmp_path, project.settings_for(ref))
    np = pytest.importorskip('numpy')
    assert np.array_equal(pixels(output, 72, 54), original[:, 3:57, 5:77])


def test_native_callback_failure_stops_writer_before_cleanup(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=1, output_fps=1000)
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'previous export')
    runner = FFmpegRunner()
    def progress(*_):
        raise RuntimeError('callback failed')
    with pytest.raises(RuntimeError, match='callback failed'):
        runner.run(native_command(seq, settings, output, fallback), seq.frame_count, progress)
    assert runner.process.poll() is not None
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_accepts_embedded_srgb(native_binary, tmp_path):
    image = pytest.importorskip('PIL.Image')
    cms = pytest.importorskip('PIL.ImageCms')
    profile = cms.ImageCmsProfile(cms.createProfile('sRGB')).tobytes()
    image.new('RGB', (32, 32), (70, 100, 140)).save(tmp_path / 'A001.png', icc_profile=profile)
    seq = find_sequences(tmp_path)[0]
    code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert output.exists() and 'managed_srgb=1' in ''.join(logs)


@pytest.mark.parametrize('codec_id', ['h264_mp4', 'h265_mp4', 'vp9_webm', 'dnxhr_mov'])
def test_native_delivery_codecs(rgb16_sequence, tmp_path, codec_id):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id=codec_id, scale='custom', custom_width=256, custom_height=144)
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    stream = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-count_frames', '-show_streams',
                                                 '-of', 'json', str(output)]))['streams'][0]
    assert stream['pix_fmt'] == CODECS[codec_id].pix_fmt
    assert int(stream['nb_read_frames']) == 4
    assert (stream['width'], stream['height']) == (256, 144)


@pytest.mark.parametrize('cache', [False, True])
def test_native_write_failure_preserves_destination(rgb16_sequence, tmp_path, cache):
    import sys
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv')
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    command = native_command(seq, settings, output, fallback)
    if cache:
        from timelapse_maker.native import playback_cache_command
        output = tmp_path / 'cache' / 'frames.ptmcache'
        output.parent.mkdir()
        command = playback_cache_command(replace(seq, frames=seq.frames[:1]), output)
    output.write_bytes(b'previous export')
    # Exercise the real AVIO error path without filling the user's disk.
    script = ('import os,resource,signal,sys; signal.signal(signal.SIGXFSZ,signal.SIG_IGN); '
              'resource.setrlimit(resource.RLIMIT_FSIZE,(1024,1024)); os.execv(sys.argv[1],sys.argv[1:])')
    logs = []
    code = FFmpegRunner().run([sys.executable, '-c', script, *command], on_log=logs.append)
    assert code != 0 and 'file too large' in ''.join(logs).lower(), logs
    assert output.read_bytes() == b'previous export'
    assert not list(output.parent.glob('.ptm-job-*'))


def test_cache_skips_durability_barrier_but_export_requires_it(rgb16_sequence, tmp_path, monkeypatch):
    import shutil
    import sys
    from timelapse_maker.native import playback_cache_command
    compiler = shutil.which('cc')
    if sys.platform != 'linux' or compiler is None or os.environ.get('ASAN_OPTIONS'):
        pytest.skip('Linux compiler and unsanitized loader required for fsync fault injection')
    source = tmp_path / 'fsync-failure.c'
    library = tmp_path / 'fsync-failure.so'
    source.write_text('#include <errno.h>\nint fsync(int fd) { errno=EIO; return -1; }\n')
    subprocess.run([compiler, '-shared', '-fPIC', str(source), '-o', str(library)],
                   env={**os.environ, 'CCACHE_DISABLE': '1'}, check=True, capture_output=True)
    seq, _ = rgb16_sequence
    cache = tmp_path / 'cache' / 'frames.ptmcache'
    cache.parent.mkdir()
    assert FFmpegRunner().run(playback_cache_command(seq, cache)) == 0
    expected = cache.read_bytes()
    monkeypatch.setenv('LD_PRELOAD', str(library))
    assert FFmpegRunner().run(playback_cache_command(seq, cache)) == 0
    assert cache.read_bytes() == expected
    fallback, output = ffmpeg_command(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    output.write_bytes(b'previous export')
    command = native_command(seq, RenderSettings(codec_id='ffv1_mkv'), output, fallback)
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) != 0
    assert 'flush output file failed' in '\n'.join(logs)
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.rglob('.ptm-job-*'))


def test_native_jpeg_range_matches_ffmpeg(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    image = pytest.importorskip('PIL.Image')
    ramp = np.broadcast_to(np.linspace(0, 255, 96, dtype='uint8')[None, :, None], (64, 96, 3))
    image.fromarray(ramp.copy()).save(tmp_path / 'A001.jpg', quality=100, subsampling=0)
    seq = find_sequences(tmp_path)[0]
    settings = RenderSettings(codec_id='prores_mov', scale='custom', custom_width=48, custom_height=32)
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    command, _ = ffmpeg_command(seq, tmp_path, settings)
    reference = tmp_path / 'reference.mov'; command[-1] = str(reference)
    subprocess.run(command, capture_output=True, check=True)
    assert np.array_equal(pixels(output, 48, 32), pixels(reference, 48, 32))


def test_native_capabilities_describe_formats(native_binary):
    capabilities = json.loads(subprocess.check_output([str(native_binary), '--capabilities']))
    assert capabilities['preflight'] is True
    assert capabilities['icc_sdr'] is True and capabilities['lcms_version'] >= 2160
    assert capabilities['still_preview'] is True
    assert capabilities['gpu_memory_policy'] == 'cgroup-v2-required'
    assert 'gbrp16le' in capabilities['encoder_details']['ffv1']['pixel_formats']
    assert all(codec.codec in capabilities['encoders'] for codec in CODECS.values())


@pytest.mark.parametrize('codec_id', CODEC_IDS)
def test_native_preflight_checks_encoder_without_touching_files(rgb16_sequence, tmp_path, codec_id):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id=codec_id, scale='custom', custom_width=256, custom_height=144)
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'existing export')
    command = native_command(seq, settings, output, fallback)
    logs = []
    assert FFmpegRunner().run([*command, '--preflight', '1'], on_log=logs.append) == 0, logs
    assert output.read_bytes() == b'existing export'
    assert not list(tmp_path.glob('.ptm-job-*'))
    # A valid pixel format which this encoder cannot accept must fail before creating a file.
    command[command.index('--pixel-format') + 1] = 'monow'
    assert FFmpegRunner().run([*command, '--preflight', '1'], on_log=logs.append) != 0
    assert output.read_bytes() == b'existing export'
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_app_preflights_whole_queue_before_replacing_any_export(rgb16_sequence, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from timelapse_maker.app import MainWindow, GLib
    from timelapse_maker.project import Project, SequenceRef
    seq, _ = rgb16_sequence
    second_dir = tmp_path / 'second'; second_dir.mkdir()
    second_image = second_dir / 'B001.png'; second_image.write_bytes(b'corrupt image')
    second = find_sequences(second_dir)[0]
    settings = RenderSettings(codec_id='ffv1_mkv')
    _, first_output = ffmpeg_command(seq, tmp_path, settings)
    first_output.write_bytes(b'first export remains untouched')
    finished = []; logs = []
    window = SimpleNamespace(_cancel_requested=False, runner=FFmpegRunner(), _append_log=logs.append,
                             _export_status=lambda *_: None, _render_finished=lambda message, result=None: finished.append(message),
                             _preview_cache_root=lambda: tmp_path / "cache")
    monkeypatch.setattr(GLib, 'idle_add', lambda callback, *args: callback(*args))
    MainWindow._render_worker(window, [seq, second], tmp_path,
                              Project(settings=settings, selected_sequences=tuple(map(SequenceRef.of, (seq, second)))), overwrite=True)
    assert len(finished) == 1 and finished[0].startswith('Export checks failed'), logs
    assert first_output.read_bytes() == b'first export remains untouched'
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('extra', [[], ['--preflight', '0']])
def test_native_export_does_not_invoke_ffmpeg_executable(rgb16_sequence, tmp_path, monkeypatch, extra):
    seq, _ = rgb16_sequence
    fallback, output = ffmpeg_command(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    command = native_command(seq, RenderSettings(codec_id='ffv1_mkv'), output, fallback)
    monkeypatch.setenv('PATH', '/no-executables')
    logs = []
    assert FFmpegRunner().run([*command, '--preflight', '1'], on_log=logs.append) == 0, logs
    assert FFmpegRunner().run([*command, *extra], on_log=logs.append) == 0, logs
    assert output.stat().st_size > 0


@pytest.mark.parametrize('suffix', ['jpg', 'png', 'tif', 'webp'])
def test_native_packaged_image_decoders(native_binary, tmp_path, suffix):
    image = pytest.importorskip('PIL.Image')
    image.new('RGB', (96, 64), (70, 100, 140)).save(tmp_path / f'A001.{suffix}')
    seq = find_sequences(tmp_path)[0]
    code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    stream = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-count_frames', '-show_streams',
                                                 '-of', 'json', str(output)]))['streams'][0]
    assert (stream['width'], stream['height'], stream['nb_read_frames']) == (96, 64, '1')
    assert stream['pix_fmt'] == 'gbrp16le'


def _matrix_icc(gray=False, primaries=((.64, .33), (.30, .60), (.15, .06)), transfer=1.0, version=4.3):
    """Generate an ICC fixture; the expected transfer is calculated independently below."""
    import ctypes as c
    cms = c.CDLL('liblcms2.so.2')
    class xyY(c.Structure):
        _fields_ = [('x', c.c_double), ('y', c.c_double), ('Y', c.c_double)]
    class Primaries(c.Structure):
        _fields_ = [('red', xyY), ('green', xyY), ('blue', xyY)]
    cms.cmsBuildGamma.argtypes = [c.c_void_p, c.c_double]; cms.cmsBuildGamma.restype = c.c_void_p
    cms.cmsCreateRGBProfile.argtypes = [c.POINTER(xyY), c.POINTER(Primaries), c.POINTER(c.c_void_p)]
    cms.cmsCreateRGBProfile.restype = c.c_void_p
    cms.cmsCreateGrayProfile.argtypes = [c.POINTER(xyY), c.c_void_p]; cms.cmsCreateGrayProfile.restype = c.c_void_p
    cms.cmsSetProfileVersion.argtypes = [c.c_void_p, c.c_double]
    cms.cmsBuildParametricToneCurve.argtypes = [c.c_void_p, c.c_int, c.POINTER(c.c_double)]
    cms.cmsBuildParametricToneCurve.restype = c.c_void_p
    cms.cmsSaveProfileToMem.argtypes = [c.c_void_p, c.c_void_p, c.POINTER(c.c_uint32)]
    cms.cmsCloseProfile.argtypes = [c.c_void_p]; cms.cmsFreeToneCurve.argtypes = [c.c_void_p]
    white = xyY(.3127, .3290, 1)
    primary = Primaries(*(xyY(x, y, 1) for x, y in primaries))
    curve = (cms.cmsBuildParametricToneCurve(None, 4, (c.c_double * 5)(2.4, 1/1.055, .055/1.055, 1/12.92, .04045))
             if transfer == 'srgb' else cms.cmsBuildGamma(None, transfer))
    assert curve
    profile = cms.cmsCreateGrayProfile(c.byref(white), curve) if gray else cms.cmsCreateRGBProfile(
        c.byref(white), c.byref(primary), (c.c_void_p * 3)(curve, curve, curve))
    assert profile
    try:
        cms.cmsSetProfileVersion(profile, version)
        size = c.c_uint32()
        assert cms.cmsSaveProfileToMem(profile, None, c.byref(size))
        data = c.create_string_buffer(size.value)
        assert cms.cmsSaveProfileToMem(profile, data, c.byref(size))
        return data.raw
    finally:
        cms.cmsCloseProfile(profile); cms.cmsFreeToneCurve(curve)


def _profiled_png(path, data, profile):
    import struct
    import zlib
    def chunk(kind, content):
        return struct.pack('>I', len(content)) + kind + content + struct.pack('>I', zlib.crc32(kind + content))
    height, width = data.shape[:2]
    raw = b''.join(b'\0' + row.astype('>u2').tobytes() for row in data)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 16,
                     0 if data.ndim == 2 else {2: 4, 3: 2, 4: 6}[data.shape[2]], 0, 0, 0)) +
                     (chunk(b'iCCP', b'Test\0\0' + zlib.compress(profile)) if profile is not None else b'')
                     + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


@pytest.mark.parametrize('gray', [False, True])
@pytest.mark.parametrize('alpha', [False, True])
def test_native_icc_linear_to_srgb_preserves_precision(native_binary, tmp_path, gray, alpha):
    np = pytest.importorskip('numpy')
    ramp = np.arange(65536, dtype='uint16').reshape(256, 256)
    source = ramp if gray else np.stack([ramp, np.flip(ramp, 0), np.flip(ramp, 1)], axis=-1)
    encoded = np.dstack((source, np.full_like(ramp, 65535))) if alpha else source
    _profiled_png(tmp_path / 'A001.png', encoded, _matrix_icc(gray))
    seq = find_sequences(tmp_path)[0]
    code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert 'managed_srgb=1' in ''.join(logs)
    actual = pixels(output, 256, 256)[0].astype('int32')
    linear = source.astype('float64') / 65535
    expected = np.rint(np.where(linear <= .0031308, linear * 12.92,
                                1.055 * linear ** (1 / 2.4) - .055) * 65535).astype('int32')
    # Serialized ICC colorants use 16.16 fixed point; saturated colors amplify that rounding.
    assert np.max(np.abs(actual - (expected[:, :, None] if gray else expected))) <= (3 if gray else 32)
    assert len(np.unique(actual[:, :, 0])) > 40000
    stream = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams'][0]
    assert stream['color_transfer'] == 'iec61966-2-1'
    assert stream['color_primaries'] == 'bt709'


@pytest.mark.parametrize('gray', [False, True])
@pytest.mark.parametrize('height,width', [(255, 257), (513, 515)])
def test_managed_rows_match_serial_lcms(native_binary, tmp_path, gray, height, width):
    """Exercise both row paths, padded strides, odd split boundaries and buffer reuse."""
    import ctypes as c
    np = pytest.importorskip('numpy')
    cms = c.CDLL('liblcms2.so.2')
    cms.cmsOpenProfileFromMem.argtypes = [c.c_void_p, c.c_uint32]
    cms.cmsOpenProfileFromMem.restype = c.c_void_p
    cms.cmsCreate_sRGBProfile.restype = c.c_void_p
    cms.cmsCreateTransform.argtypes = [c.c_void_p, c.c_uint32, c.c_void_p, c.c_uint32, c.c_uint32, c.c_uint32]
    cms.cmsCreateTransform.restype = c.c_void_p
    cms.cmsDoTransform.argtypes = [c.c_void_p, c.c_void_p, c.c_void_p, c.c_uint32]
    cms.cmsDeleteTransform.argtypes = [c.c_void_p]
    cms.cmsCloseProfile.argtypes = [c.c_void_p]
    profile = _matrix_icc(gray)
    source_profile = cms.cmsOpenProfileFromMem(profile, len(profile))
    output_profile = cms.cmsCreate_sRGBProfile()
    # LittleCMS public pixel format bitfields: colorspace, channels, bytes/sample.
    rgb16 = (4 << 16) | (3 << 3) | 2
    gray16 = (3 << 16) | (1 << 3) | 2
    transform = cms.cmsCreateTransform(source_profile, gray16 if gray else rgb16,
                                       output_profile, rgb16, 1, 0x2000 | 0x0100)
    assert source_profile and output_profile and transform
    expected = []
    try:
        rng = np.random.default_rng(1701)
        for frame in range(2):
            shape = (height, width) if gray else (height, width, 3)
            source = rng.integers(0, 65536, size=shape, dtype=np.uint16)
            # Repeated pixels exercise the per-call cache across the row split.
            source[height // 2 - 1:height // 2 + 2] = frame * 30000
            _profiled_png(tmp_path / f'A{frame + 1:03d}.png', source, profile)
            converted = np.empty((height, width, 3), dtype=np.uint16)
            cms.cmsDoTransform(transform, source.ctypes.data, converted.ctypes.data, height * width)
            expected.append(converted)
    finally:
        cms.cmsDeleteTransform(transform)
        cms.cmsCloseProfile(source_profile)
        cms.cmsCloseProfile(output_profile)
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert np.array_equal(pixels(output, width, height), np.stack(expected))


def test_native_icc_srgb_roundtrip(native_binary, tmp_path):
    np = pytest.importorskip('numpy'); cms = pytest.importorskip('PIL.ImageCms')
    profile = cms.ImageCmsProfile(cms.createProfile('sRGB')).tobytes()
    ramp = np.arange(65536, dtype='uint16').reshape(256, 256)
    source = np.stack([ramp, np.flip(ramp, 0), np.flip(ramp, 1)], axis=-1)
    _profiled_png(tmp_path / 'A001.png', source, profile)
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    # The serialized input's rounded colorants differ slightly from the analytic output profile.
    actual = pixels(output, 256, 256)[0]
    assert np.max(np.abs(actual.astype('int32') - source.astype('int32'))) <= 32
    assert len(np.unique(actual[:, :, 0])) > 65000


@pytest.mark.parametrize('version', [2.1, 4.3])
@pytest.mark.parametrize('space,primaries,transfer', [
    ('adobe-rgb', ((.64, .33), (.21, .71), (.15, .06)), 563/256),
    ('display-p3', ((.68, .32), (.265, .69), (.15, .06)), 'srgb'),
])
def test_native_wide_gamut_matches_independent_matrix(native_binary, tmp_path, version, space, primaries, transfer):
    """D65 RGB -> XYZ -> sRGB, computed without LittleCMS for the reference."""
    np = pytest.importorskip('numpy')
    levels = np.rint(np.linspace(0, 65535, 17)).astype('uint16')
    source = np.stack(np.meshgrid(levels, levels, levels, indexing='ij'), axis=-1).reshape(17, 289, 3)
    profile = _matrix_icc(primaries=primaries, transfer=transfer, version=version)
    _profiled_png(tmp_path / 'A001.png', source, profile)
    def rgb_to_xyz(chromaticities):
        xy = np.array(chromaticities).T
        xyz = np.vstack((xy[0] / xy[1], np.ones(3), (1 - xy.sum(axis=0)) / xy[1]))
        white = np.array([.3127/.3290, 1, (1-.3127-.3290)/.3290])
        return xyz * np.linalg.solve(xyz, white)
    encoded = source.astype('float64') / 65535
    linear = (np.where(encoded <= .04045, encoded / 12.92, ((encoded + .055) / 1.055) ** 2.4)
              if transfer == 'srgb' else encoded ** transfer)
    matrix = np.linalg.solve(rgb_to_xyz(((.64, .33), (.30, .60), (.15, .06))), rgb_to_xyz(primaries))
    working = np.clip(linear @ matrix.T, 0, 1)
    expected = np.rint(np.where(working <= .0031308, working * 12.92,
                                1.055 * working ** (1/2.4) - .055) * 65535).astype('int32')
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    actual = pixels(output, 289, 17)[0].astype('int32')
    # ICC 16.16 colorant rounding is amplified at the sRGB gamut boundary.
    error = np.abs(actual - expected)
    assert error.max() <= 64, (space, version, error.max())
    assert np.quantile(error, .99) <= 16, (space, version, np.quantile(error, .99))
    assert np.max(np.abs(actual - source.astype('int32'))) > 10000


@pytest.mark.parametrize('version', [2.1, 4.3])
def test_native_gray_gamma_profile_matches_transfer(native_binary, tmp_path, version):
    np = pytest.importorskip('numpy')
    source = np.arange(65536, dtype='uint16').reshape(256, 256)
    _profiled_png(tmp_path / 'A001.png', source, _matrix_icc(gray=True, transfer=2.2, version=version))
    # V2's single-value curve serializes gamma as unsigned 8.8, unlike V4's parametric curve.
    gamma = round(2.2 * 256) / 256 if version < 4 else 2.2
    linear = (source.astype('float64') / 65535) ** gamma
    expected = np.rint(np.where(linear <= .0031308, linear * 12.92,
                                1.055 * linear ** (1/2.4) - .055) * 65535).astype('int32')
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert np.max(np.abs(pixels(output, 256, 256)[0].astype('int32') - expected[:, :, None])) <= 3


@pytest.mark.parametrize('suffix,mode', [('png', 'L'), ('jpg', 'L'), ('tif', 'L'), ('png', 'LA'), ('tif', 'LA')])
def test_native_gray_profile_accepts_gray_and_opaque_alpha(native_binary, tmp_path, suffix, mode):
    image = pytest.importorskip('PIL.Image'); np = pytest.importorskip('numpy')
    sample = image.frombytes('L', (256, 32), bytes(range(256)) * 32)
    if mode == 'LA': sample.putalpha(255)
    path = tmp_path / f'A001.{suffix}'
    sample.save(path, icc_profile=_matrix_icc(gray=True))
    # JPEG may change samples on encoding; read the decoded 8-bit values before applying the reference.
    raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1'])
    linear = np.frombuffer(raw, dtype='uint8').reshape(32, 256).astype('float64') / 255
    expected = np.rint(np.where(linear <= .0031308, linear * 12.92,
                                1.055 * linear ** (1/2.4) - .055) * 65535).astype('int32')
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert np.max(np.abs(pixels(output, 256, 32)[0].astype('int32') - expected[:, :, None])) <= 3


@pytest.mark.parametrize('failure', ['invalid', 'changed', 'removed', 'unsupported', 'alpha', 'palette_alpha',
                                    'gray_profile_on_rgb', 'rgb_profile_on_gray', 'version3', 'gray_alpha16'])
def test_native_icc_errors_preserve_existing_output(native_binary, tmp_path, failure):
    np = pytest.importorskip('numpy'); cms = pytest.importorskip('PIL.ImageCms')
    source = np.full((32, 32, 3), 12345, dtype='uint16')
    profile = _matrix_icc()
    if failure == 'unsupported': profile = profile[:16] + b'CMYK' + profile[20:]
    if failure == 'gray_profile_on_rgb': profile = _matrix_icc(True)
    if failure == 'rgb_profile_on_gray': source = source[:, :, 0]
    if failure == 'version3': profile = profile[:8] + b'\x03\x00\x00\x00' + profile[12:]
    _profiled_png(tmp_path / 'A001.png', source, b'not an ICC profile' if failure == 'invalid' else profile)
    if failure == 'alpha':
        rgba = pytest.importorskip('PIL.Image').new('RGBA', (32, 32), (60, 80, 100, 255))
        rgba.putpixel((31, 31), (60, 80, 100, 254))
        rgba.save(tmp_path / 'A001.png', icc_profile=_matrix_icc())
    if failure == 'palette_alpha':
        pal = pytest.importorskip('PIL.Image').new('RGB', (32, 32), (60, 80, 100)).quantize(colors=8)
        pal.save(tmp_path / 'A001.png', icc_profile=_matrix_icc(), transparency=0)
    if failure == 'gray_alpha16':
        alpha = np.full((32, 32), 65535, dtype='uint16'); alpha[-1, -1] = 65534
        _profiled_png(tmp_path / 'A001.png', np.dstack((source[:, :, 0], alpha)), _matrix_icc(gray=True))
    if failure == 'changed':
        profile = cms.ImageCmsProfile(cms.createProfile('sRGB')).tobytes()
        _profiled_png(tmp_path / 'A002.png', source, profile)
    elif failure == 'removed':
        _profiled_png(tmp_path / 'A002.png', source, None)
    seq = find_sequences(tmp_path)[0]; settings = RenderSettings(codec_id='ffv1_mkv')
    fallback, output = ffmpeg_command(seq, tmp_path, settings); output.write_bytes(b'previous export')
    if failure in ('gray_profile_on_rgb', 'rgb_profile_on_gray', 'version3'):
        command = native_command(seq, settings, output, fallback)
        preflight = subprocess.run([*command, '--preflight', '1'], capture_output=True, text=True, timeout=10)
        assert preflight.returncode != 0 and 'ICC' in preflight.stderr, preflight.stderr
        assert output.read_bytes() == b'previous export'
    code, _, logs, _ = render(seq, tmp_path, settings)
    assert code != 0, logs
    assert 'ICC' in ''.join(logs) or 'pixel format changed' in ''.join(logs)
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('suffix', ['png', 'webp'])
@pytest.mark.parametrize('primaries,transfer', [
    (((.64, .33), (.30, .60), (.15, .06)), 1.0),
    (((.64, .33), (.21, .71), (.15, .06)), 563/256),
    (((.68, .32), (.265, .69), (.15, .06)), 'srgb'),
])
def test_native_icc_cuda_matches_cpu(native_binary, tmp_path, monkeypatch, suffix, primaries, transfer):
    backend = os.environ.get('PTM_TEST_GPU')
    if not backend: pytest.skip('requires real GPU')
    np = pytest.importorskip('numpy')
    ramp = np.arange(65536, dtype='uint16').reshape(256, 256)
    source = np.repeat(ramp[:, :, None], 3, axis=2)
    source[:, :, 1] = np.flip(ramp, 0)
    profile = _matrix_icc(primaries=primaries, transfer=transfer)
    if suffix == 'png':
        _profiled_png(tmp_path / 'A001.png', source, profile)
    else:
        pytest.importorskip('PIL.Image').fromarray((source >> 8).astype('uint8')).save(
            tmp_path / 'A001.webp', icc_profile=profile, lossless=True)
    seq = find_sequences(tmp_path)[0]; settings = RenderSettings(codec_id='ffv1_mkv', crop_enabled=True, crop_x=5, crop_y=3, crop_width=72, crop_height=54)
    code, output, logs, _ = render(seq, tmp_path, settings); assert code == 0, logs
    cpu = pixels(output, 72, 54)
    monkeypatch.setenv('TIMELAPSE_BACKEND', backend)
    code, output, logs, _ = render(seq, tmp_path, settings); assert code == 0, logs
    assert np.array_equal(cpu, pixels(output, 72, 54))


@pytest.mark.parametrize('mode,expected', [('cpu', 0), ('data', 0), ('rss', 137)])
def test_worker_kernel_limits_and_rss_watchdog(native_binary, mode, expected):
    probe = Path(os.environ.get('PTM_TEST_MEMORY_PROBE', native_binary.parent / 'memory-probe'))
    if not probe.is_file(): pytest.skip('native memory probe must be built for this validation')
    started = time.monotonic()
    result = subprocess.run([str(probe), mode], capture_output=True, text=True, timeout=8)
    assert result.returncode == expected, result.stderr
    if mode == 'rss':
        assert 'memory budget exceeded' in result.stderr
        assert time.monotonic() - started < 5


def test_memory_watchdog_failure_cleans_partial_output(native_binary, tmp_path):
    probe = Path(os.environ.get('PTM_TEST_MEMORY_PROBE', native_binary.parent / 'memory-probe'))
    if not probe.is_file(): pytest.skip('native memory probe must be built')
    output = tmp_path / 'output.mkv'; output.write_bytes(b'previous output')
    temporary = tmp_path / '.ptm-job-memory' / output.name
    logs = []
    code = FFmpegRunner().run([str(probe), 'rss', '--ptm-native=1', '--output', str(output),
                              '--temporary', str(temporary)], on_log=logs.append)
    assert code == 137 and 'memory budget exceeded' in ''.join(logs)
    assert output.read_bytes() == b'previous output'
    assert not temporary.parent.exists()


@pytest.mark.parametrize('codec_id', CODEC_IDS)
def test_managed_color_delivery_metadata(native_binary, tmp_path, codec_id):
    np = pytest.importorskip('numpy')
    source = np.full((144, 256, 3), 16000, dtype='uint16')
    _profiled_png(tmp_path / 'A001.png', source, _matrix_icc())
    seq = find_sequences(tmp_path)[0]
    code, output, logs, _ = render(seq, tmp_path, RenderSettings(codec_id=codec_id))
    assert code == 0, logs
    stream = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams'][0]
    assert stream['color_transfer'] == 'iec61966-2-1'
    assert stream['color_primaries'] == 'bt709'
    assert stream['color_space'] == ('gbr' if codec_id in ('ffv1_mkv', 'ffvhuff_mkv', 'raw_rgb_mov') else 'bt709')
    actual = pixels(output, 256, 144).astype('int32')
    expected = round((1.055 * (16000 / 65535) ** (1 / 2.4) - .055) * 65535)
    assert abs(float(actual.mean()) - expected) < 512


def test_managed_color_reuses_buffers_without_reusing_pixels(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    profile = _matrix_icc(); expected = []
    for index, level in enumerate([1024, 16000, 50000, 8000], 1):
        _profiled_png(tmp_path / f'A{index:03d}.png', np.full((32, 48, 3), level, dtype='uint16'), profile)
        expected.append(round((1.055 * (level / 65535) ** (1 / 2.4) - .055) * 65535))
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    actual = pixels(output, 48, 32).astype('int32')
    assert actual.shape[0] == 4
    assert np.max(np.abs(actual - np.array(expected)[:, None, None, None])) <= 3


@pytest.mark.parametrize('suffix', ['jpg', 'png', 'tif', 'webp', 'palette'])
def test_managed_profiles_in_each_input_format(native_binary, tmp_path, suffix):
    import io
    image = pytest.importorskip('PIL.Image'); cms = pytest.importorskip('PIL.ImageCms')
    profile = _matrix_icc(); path = tmp_path / f'A001.{"png" if suffix == "palette" else suffix}'
    # Lossless WebP avoids comparing different decoders' lossy YUV rounding.
    sample = image.new('RGB', (96, 64), (64, 128, 192))
    if suffix == 'palette': sample = sample.quantize(colors=8)
    sample.save(path, icc_profile=profile, lossless=True)
    source = image.open(path).convert('RGB')
    expected = cms.profileToProfile(source, cms.ImageCmsProfile(io.BytesIO(profile)), cms.createProfile('sRGB'),
                                    renderingIntent=1, flags=cms.Flags.BLACKPOINTCOMPENSATION).getpixel((48, 32))
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert 'managed_srgb=1' in ''.join(logs)
    pixel = pixels(output, 96, 64)[0, 32, 48].astype('int32')
    assert max(abs(int(a) - b * 257) for a, b in zip(pixel, expected)) <= 300


def test_managed_lossy_webp_matches_decoded_samples(native_binary, tmp_path):
    np = pytest.importorskip('numpy'); image = pytest.importorskip('PIL.Image')
    path = tmp_path / 'A001.webp'
    image.new('RGB', (96, 64), (64, 128, 192)).save(path, icc_profile=_matrix_icc())
    # Compare against the same decoder's samples, independently applying the known transfer.
    linear = pixels(path, 96, 64).astype('float64') / 65535
    expected = np.rint(np.where(linear <= .0031308, linear * 12.92,
                                1.055 * linear ** (1 / 2.4) - .055) * 65535).astype('int32')
    code, output, logs, _ = render(find_sequences(tmp_path)[0], tmp_path, RenderSettings(codec_id='ffv1_mkv'))
    assert code == 0, logs
    assert np.max(np.abs(pixels(output, 96, 64).astype('int32') - expected)) <= 32


@pytest.mark.parametrize('size', [1, 1281, True, 220.5, '220'])
def test_still_preview_rejects_invalid_size(tmp_path, size):
    with pytest.raises(ValueError, match='preview size'):
        still_preview_command(tmp_path / 'source.png', tmp_path / 'preview.png', size)


def test_native_thumbnail_size_and_managed_color(native_binary, tmp_path):
    np = pytest.importorskip('numpy')
    source = tmp_path / 'source.png'
    _profiled_png(source, np.full((1000, 1600, 3), 10000, dtype='uint16'), _matrix_icc())
    output = tmp_path / 'thumbnail.png'
    logs = []
    assert FFmpegRunner().run(still_preview_command(source, output, 220), on_log=logs.append) == 0, logs
    image = pytest.importorskip('PIL.Image')
    with image.open(output) as thumbnail:
        assert thumbnail.size == (220, 138)
    expected = round((1.055 * (10000/65535) ** (1/2.4) - .055) * 65535)
    assert np.max(np.abs(pixels(output, 220, 138).astype('int32') - expected)) <= 3
    assert 'source_size=1600x1000' in ''.join(logs)
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('preset', ['linear', 'ease_in', 'ease_out', 'ease_in_out', 'bullet_time'])
@pytest.mark.parametrize('count,input_fps,output_fps,speed', [
    (1, 24, 24, .1), (2, 24, 24, 8), (37, 24, 24, 2),
    (37, 24, 24, .5), (37, 23.976, 30, 1), (37, 30, 23.976, 1.3),
    (37, 24, 24, 8),
])
def test_timing_preview_indices_match_native_and_cli_pixels(native_binary, tmp_path, preset,
                                                          count, input_fps, output_fps, speed):
    from timelapse_maker.engine import TimingMap
    np = pytest.importorskip('numpy')
    colors = np.array([(i * 5, 255 - i * 5, i * 3) for i in range(count)], dtype='<u2') * 257
    frames = np.broadcast_to(colors[:, None, None, :], (count, 16, 16, 3)).copy()
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                    '-video_size', '16x16', '-i', 'pipe:0', '-frames:v', str(count), '-c:v', 'tiff',
                    str(tmp_path / 'A%03d.tif')], input=frames.tobytes(), capture_output=True, check=True)
    seq = find_sequences(tmp_path)[0]
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=input_fps, output_fps=output_fps,
                              retime_enabled=True, retime_speed=speed, retime_preset=preset)
    timing = TimingMap(settings, count)
    expected = np.array([(i * 5, 255 - i * 5, i * 3) for i in
                         (timing.source_index(j) for j in range(timing.output_frames))], dtype='uint16') * 257
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    actual = pixels(output, 16, 16)
    assert actual.shape[0] == timing.output_frames
    assert np.array_equal(actual[:, 0, 0], expected)
    command, _ = ffmpeg_command(seq, tmp_path, settings)
    reference = tmp_path / 'reference.mkv'; command[-1] = str(reference)
    subprocess.run(command, capture_output=True, check=True)
    assert np.array_equal(pixels(reference, 16, 16), actual)


@pytest.mark.parametrize('preset', ['linear', 'ease_in', 'ease_out', 'ease_in_out', 'bullet_time'])
@pytest.mark.parametrize('start,end', [(1, 2), (2, 2), (0, None)])
@pytest.mark.parametrize('speed', [.5, 2])
def test_trim_hold_pixels_and_excluded_sources(rgb16_sequence, tmp_path, preset, start, end, speed):
    from timelapse_maker.engine import TimingMap
    np = pytest.importorskip('numpy')
    seq, original = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=12, output_fps=24,
                              retime_enabled=True, retime_speed=speed, retime_preset=preset,
                              trim_start=start, trim_end=end, hold_seconds=.125)
    timing = TimingMap(settings, seq.frame_count)
    for i, path in enumerate(seq.frames):
        if i < start or i > timing.last_source: path.write_bytes(b'Excluded frames must not be decoded')
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    expected = original[[timing.source_index(i) for i in range(timing.output_frames)]]
    actual = pixels(output, 96, 64)
    assert np.array_equal(actual, expected)
    assert np.array_equal(actual[-3:], np.repeat(actual[-4:-3], 3, axis=0))
    command, _ = ffmpeg_command(seq, tmp_path, settings)
    reference = tmp_path / 'reference.mkv'; command[-1] = str(reference)
    subprocess.run(command, capture_output=True, check=True)
    assert np.array_equal(pixels(reference, 96, 64), actual)


def test_empty_filter_output_preserves_existing_file(rgb16_sequence, tmp_path):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv')
    _, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'previous completed export')
    code, _, logs, _ = render(seq, tmp_path, settings, [('--filter', 'trim=start_frame=4,format=gbrp16le')])
    assert code != 0 and 'no output frames' in ''.join(logs)
    assert output.read_bytes() == b'previous completed export'
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('count,start,end,input_fps,output_fps,multiplier', [
    (1, 0, None, 24, 24, .5), (37, 3, 30, 23.976, 30, 1.3),
    (37, 0, None, 30, 23.976, 2), (2600, 0, None, 24, 24, 1),
])
def test_node_curve_pixels_match_preview_and_cli(native_binary, tmp_path, count, start, end,
                                                 input_fps, output_fps, multiplier):
    from timelapse_maker.engine import TimingMap
    from timelapse_maker.retime import RetimeNode
    np = pytest.importorskip('numpy')
    colors = np.array([(i*17 % 65536, i*23 % 65536, i*19 % 65536) for i in range(count)], dtype='<u2')
    frames = np.broadcast_to(colors[:, None, None, :], (count, 16, 16, 3)).copy()
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                    '-video_size', '16x16', '-i', 'pipe:0', '-frames:v', str(count), '-c:v', 'tiff',
                    str(tmp_path / 'A%04d.tif')], input=frames.tobytes(), capture_output=True, check=True)
    seq = find_sequences(tmp_path)[0]
    nodes = (RetimeNode(0), RetimeNode(.35, .5, 'split', out_slope=6.75),
             RetimeNode(.67, 2, 'linked', in_slope=-1, out_slope=-1), RetimeNode(1))
    settings = RenderSettings(codec_id='ffv1_mkv', input_fps=input_fps, output_fps=output_fps,
                              retime_enabled=True, retime_speed=multiplier, retime_nodes=nodes,
                              trim_start=start, trim_end=end, hold_seconds=.125)
    timing = TimingMap(settings, count)
    expected = colors[[timing.source_index(j) for j in range(timing.output_frames)]]
    code, output, logs, _ = render(seq, tmp_path, settings)
    assert code == 0, logs
    actual = pixels(output, 16, 16)
    assert np.array_equal(actual[:, 0, 0], expected)
    command, _ = ffmpeg_command(seq, tmp_path, settings)
    if count == 2600: assert len(command[command.index('-vf')+1]) > 16000
    reference = tmp_path / 'reference.mkv'; command[-1] = str(reference)
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) == 0, logs
    assert np.array_equal(pixels(reference, 16, 16), actual)
    assert not list(tmp_path.glob('.ptm-job-*'))


@pytest.mark.parametrize('failure', ['empty', 'nul', 'oversize', 'missing', 'conflict'])
def test_native_filter_file_validation_preserves_output(rgb16_sequence, tmp_path, failure):
    seq, _ = rgb16_sequence
    settings = RenderSettings(codec_id='ffv1_mkv')
    fallback, output = ffmpeg_command(seq, tmp_path, settings)
    output.write_bytes(b'previous export')
    command = native_command(seq, settings, output, fallback)
    path = tmp_path / 'filter.txt'
    if failure != 'missing':
        path.write_bytes({'empty': b'', 'nul': b'format=rgb24\0', 'oversize': b'x'*(1024*1024+1),
                          'conflict': b'format=gbrp16le'}[failure])
    if failure != 'conflict':
        index = command.index('--filter'); del command[index:index+2]
    command += ['--filter-file', str(path)]
    logs = []
    assert FFmpegRunner().run(command, on_log=logs.append) != 0
    assert output.read_bytes() == b'previous export'
    assert not list(tmp_path.glob('.ptm-job-*'))
