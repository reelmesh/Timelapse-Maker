"""Looping output clips. Run native/independent reader checks only in the guarded media queue."""
import csv
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from timelapse_maker import cli, native
from timelapse_maker.animation import animation_rate, verify_animation
from timelapse_maker.engine import RenderSettings
from timelapse_maker.photo_export import render_photos, review_photos
from timelapse_maker.project import Project, SequenceRef, save_project
from timelapse_maker.runner import FFmpegRunner
from test_native import native_binary, rgb16_sequence
from test_photo_export import snapshot


@pytest.mark.parametrize('format,extension,encoder,pixel', [
    ('apng', '.apng', 'apng', 'rgb48be'),
    ('animated-webp', '.webp', 'libwebp', 'bgra'),
    ('gif', '.gif', 'gif', 'rgb8'),
])
def test_review_plans_one_new_loop_per_clip_in_project_order(snapshot, tmp_path, format, extension, encoder, pixel):
    project, clips = snapshot
    review = review_photos(project, clips, tmp_path / 'loops', format=format)
    assert [clip.sequence for clip in review.clips] == clips[::-1]
    description = review.summary()
    assert description['files'] == 2 and description['count'] == 18
    assert [c['pattern'] for c in description['clips']] == ['0001' + extension, '0002' + extension]
    assert str(tmp_path) not in json.dumps(description)
    target = tmp_path / 'loops' / review.clips[0].pattern(format)
    command = native.native_command(clips[-1], project.settings, target, [], photo_format=format)
    for name, value in [('--animation', '9'), ('--encoder', encoder), ('--pixel-format', pixel), ('--overwrite', '0')]:
        assert command[command.index(name) + 1] == value
    assert '--numbered-png' not in command and '--numbered-images' not in command
    with pytest.raises(ValueError, match='output ticks'):
        review_photos(project, clips, tmp_path / 'loops', format=format, mode='retained')
    assert not target.parent.exists()


@pytest.mark.parametrize('format,fps,count', [
    ('gif', 51, 10), ('animated-webp', 0.1, 10), ('apng', 18.000001, 10),
    ('animated-webp', 121, 10), ('gif', 25, 1),
])
def test_unrepresentable_frame_delay_and_static_clip_refused(format, fps, count):
    with pytest.raises(ValueError):
        animation_rate(RenderSettings(output_fps=fps), format, count)


@pytest.mark.parametrize('damage', ['truncated', 'cancel', 'competing', 'alias'])
def test_bad_or_cancelled_animation_never_publishes_any_clip(snapshot, tmp_path, damage):
    project, clips = snapshot
    dest = tmp_path / 'animations'
    class Invalid(FFmpegRunner):
        def run(self, command, *args, **kwargs):
            if '--preflight' in command:
                return 0
            path = Path(command[command.index('--output') + 1])
            if damage == 'alias':
                path.symlink_to(clips[0].frames[0])
            else:
                path.write_bytes(b'GIF89a' + b'0' * 64)
            if damage == 'cancel':
                self.cancel()
            if damage == 'competing':
                dest.write_bytes(b'leave intact')
            return 0
    result = render_photos(project, clips, dest, Invalid(), tmp_path / 'cache', format='gif')
    assert not result.success and result.cancelled == (damage == 'cancel')
    if damage == 'competing':
        assert dest.read_bytes() == b'leave intact'
    else:
        assert not dest.exists()
    assert not list(tmp_path.glob('.ptm-job-*'))


def test_native_animation_capabilities(native_binary):
    caps = json.loads(subprocess.check_output([str(native_binary), '--capabilities'], timeout=10))['animations']
    assert caps.keys() == native.ANIMATION_FORMATS.keys()
    for name, codec in native.ANIMATION_FORMATS.items():
        assert caps[name] == dict(encoder=codec.codec, pixel_format=codec.pix_fmt, extension=codec.extension,
                                  max_fps=50 if name == 'gif' else 120, loop=0, alpha=False)


@pytest.mark.parametrize('format', ['apng', 'gif', 'animated-webp'])
@pytest.mark.parametrize('rate', ['', '30000/1001'])
def test_animation_real_ticks_duration_and_independent_reader(rgb16_sequence, tmp_path, format, rate):
    np = pytest.importorskip('numpy')
    seq, original = rgb16_sequence
    fps = float(Fraction(rate)) if rate else 24.
    settings = RenderSettings(input_fps=fps, output_fps=fps, rate=rate, trim_cuts=((1, 2),), hold_seconds=2/fps)
    project = Project(settings=settings, selected_sequences=(SequenceRef.of(seq),))
    destination = tmp_path / 'loops'
    review = review_photos(project, [seq], destination, format=format)
    logs = []
    result = render_photos(project, [seq], destination, FFmpegRunner(), tmp_path / 'cache',
                           format=format, review=review, log=logs.append)
    assert result.success, (result.message, logs)
    assert len(list(destination.iterdir())) == 3 and not list(tmp_path.glob('.ptm-job-*'))
    manifest = json.loads((destination / 'manifest.json').read_text())
    record, = manifest['clips']
    movie = destination / record['pattern']
    assert manifest['files'] == 1 and manifest['count'] == 5
    assert record['loop'] == 0 and not record['alpha'] and record['sha256'] == hashlib.sha256(movie.read_bytes()).hexdigest()
    with (destination / 'frames.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert [int(r['source_index']) for r in rows] == [0, 2, 3, 3, 3]
    assert [int(r['frame']) for r in rows] == [1, 2, 3, 4, 5]
    durations = [Fraction(r['delay_seconds']) for r in rows]
    assert sum(durations) == Fraction(record['duration'])
    tolerance = {'apng': 1e-8, 'gif': .005, 'animated-webp': .0005}[format]
    for i in range(1, 6):
        assert abs(float(sum(durations[:i])) - i / fps) <= tolerance + 1e-8
    if format == 'apng':
        # Read all five individual frames at full RGB precision without fps conversion.
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-threads', '1', '-ignore_loop', '1',
            '-i', str(movie), '-fps_mode', 'passthrough', '-pix_fmt', 'rgb48le', '-f', 'rawvideo', 'pipe:1'], timeout=15)
        assert np.array_equal(np.frombuffer(raw, '<u2').reshape(-1, 64, 96, 3), original[[0, 2, 3, 3, 3]])
    image = pytest.importorskip('PIL.Image')
    with image.open(movie) as reader:
        assert reader.is_animated and reader.n_frames == 5 and reader.size == (96, 64)
        assert reader.info['loop'] == 0
        for n, expected in enumerate(durations):
            reader.seek(n)
            reader.load()
            assert abs(reader.info['duration'] - float(expected * 1000)) < .01
            assert np.asarray(reader.convert('RGBA'))[..., 3].min() == 255
            if not n:
                # GIF uses the fixed RGB332 palette. APNG and WebP preserve more detail.
                error = np.abs(np.asarray(reader.convert('RGB')).astype('int32') - original[0] / 257.)
                assert error.mean() < (28 if format == 'gif' else 2)
    # A changed last delay or a partial last frame must fail post-export validation.
    data = movie.read_bytes()
    if format == 'gif':
        i = data.rindex(b'!\xf9\x04\x04') + 4
    elif format == 'animated-webp':
        i = data.rindex(b'ANMF') + 20
    else:
        i = data.rindex(b'fcTL') + 24
    for damaged in (data[:-1], data[:i] + bytes([data[i] ^ 1]) + data[i+1:]):
        movie.write_bytes(damaged)
        with pytest.raises(ValueError):
            verify_animation(movie, format, (96, 64), review.clips[0], lambda: False, lambda *_: None)


def test_animation_cli_preflight_and_native_rejection(rgb16_sequence, tmp_path, capsys):
    seq, _ = rgb16_sequence
    project = Project(input_folder=str(seq.directory), selected_sequences=(SequenceRef.of(seq),))
    file = tmp_path / 'project.tlmaker'
    save_project(project, file)
    destination = tmp_path / 'loops'
    args = ['export-photos', str(file), '--output', str(destination), '--format', 'apng', '--json']
    assert cli.main(args + ['--validate-only']) == 0
    assert json.loads(capsys.readouterr().out)['photos']['files'] == 1
    assert not destination.exists()
    target = tmp_path / 'inspect.apng'
    command = native.native_command(seq, project.settings, target, [], photo_format='apng')
    for key, value in [('--overwrite', '1'), ('--animation', '1'), ('--animation', '3'), ('--encoder', 'png')]:
        changed = list(command)
        changed[changed.index(key) + 1] = value
        assert FFmpegRunner().run(changed) != 0
        assert not target.exists()
