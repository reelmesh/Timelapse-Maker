"""Native clean-up flags (docs/CLEANUP_TOOLS.md): per-channel exposure, channel and motion analysis,
Stabilize, Spots and Denoise, driven directly on small synthetic 16-bit sequences."""
import json
import math
import struct
import subprocess

import pytest

from test_native import native_binary, pixels

np = pytest.importorskip('numpy')
HEADER = struct.Struct('<8sII')
W, H = 96, 64


def write_frames(folder, images):
    folder.mkdir(exist_ok=True)
    for index, image in enumerate(images):
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                        '-video_size', f'{image.shape[1]}x{image.shape[0]}', '-i', 'pipe:0', '-frames:v', '1',
                        '-c:v', 'tiff', str(folder / f'A{index + 1:04d}.tif')],
                       input=np.ascontiguousarray(image, dtype='<u2').tobytes(), capture_output=True, check=True)
    return folder / 'A%04d.tif'


def command(binary, pattern, output, frames, *extra, preview=False, memory=2048):
    output.parent.mkdir(exist_ok=True)
    still = ['--encoder', 'png', '--pixel-format', 'rgb48be', '--filter', 'format=rgb48be',
             '--gpu-filter', 'format=rgb48be', '--still-preview', '1']
    video = ['--encoder', 'ffv1', '--pixel-format', 'gbrp16le', '--filter', 'format=gbrp16le',
             '--gpu-filter', 'format=gbrp16le']
    return [str(binary), '--input', str(pattern), '--start', '1', '--frames', str(frames), '--input-fps', '1',
            '--output-fps', '1', *(still if preview else video), '--output', str(output),
            '--temporary', str(output.with_name('.' + output.name + '.part')), '--overwrite', '0',
            '--backend', 'cpu', '--gpu-dir', str(binary.parent), '--crop-x', '0', '--crop-y', '0',
            '--crop-width', '0', '--crop-height', '0', '--memory-mib', str(memory), '--vram-mib', '1024', *extra]


def run(arguments, ok=True):
    result = subprocess.run([str(a) for a in arguments], capture_output=True, text=True, timeout=120)
    assert (result.returncode == 0) == ok, result.stderr
    return result


def curve(path, magic, rows):
    rows = [tuple(row) if isinstance(row, (tuple, list)) else (row,) for row in rows]
    path.write_bytes(HEADER.pack(magic, len(rows), 8 * len(rows[0])) + b''.join(struct.pack(f'<{len(r)}d', *r) for r in rows))
    return path


def uniform(value, shape=(H, W)):
    return np.full((*shape, 3), value, dtype='uint16')


def srgb_gain(code, stops):
    v = code / 65535
    linear = np.minimum(1, np.where(v <= .04045, v / 12.92, ((v + .055) / 1.055) ** 2.4) * 2 ** stops)
    return np.floor(np.where(linear <= .0031308, linear * 12.92, 1.055 * linear ** (1 / 2.4) - .055) * 65535 + .5)


def test_capabilities_list_cleanup_flags(native_binary):
    caps = json.loads(run([native_binary, '--capabilities']).stdout)
    for key in ('exposure_channels', 'spots', 'motion_analysis', 'stabilize', 'denoise'):
        assert caps[key] is True
    assert caps['stabilize_backend'] == 'cpu'


def test_per_channel_exposure_curve_and_limits(native_binary, tmp_path):
    ramp = (np.arange(W * H) * 10 % 65536).astype('uint16').reshape(H, W)
    pattern = write_frames(tmp_path / 'src', [np.stack((ramp, np.flip(ramp, 0), np.flip(ramp, 1)), axis=-1)])
    stops = (1.5, 0., -3.25)
    out = tmp_path / 'out' / 'three.png'
    run(command(native_binary, pattern.parent / 'A0001.tif', out, 1, '--exposure-file', curve(tmp_path / 'c3', b'PTMEXPO3', [stops]),
                '--exposure-start', '0', preview=True))
    source = pixels(pattern.parent / 'A0001.tif', W, H)[0].astype(float)
    actual = pixels(out, W, H)[0].astype(int)
    for c in range(3):
        assert np.array_equal(actual[..., c], srgb_gain(source[..., c], stops[c]).astype(int))
    # Equal channels reproduce the single-curve file exactly.
    one, three = tmp_path / 'out' / 'one.png', tmp_path / 'out' / 'same.png'
    pattern = pattern.parent / 'A0001.tif'
    run(command(native_binary, pattern, one, 1, '--exposure-file', curve(tmp_path / 'c1', b'PTMEXPO1', [-.7]),
                '--exposure-start', '0', preview=True))
    run(command(native_binary, pattern, three, 1, '--exposure-file', curve(tmp_path / 'c3b', b'PTMEXPO3', [(-.7,) * 3]),
                '--exposure-start', '0', preview=True))
    assert np.array_equal(pixels(one, W, H), pixels(three, W, H))
    for name, magic, row in (('big', b'PTMEXPO3', (0, 4.5, 0)), ('nan', b'PTMEXPO3', (0, math.nan, 0)),
                             ('big1', b'PTMEXPO1', 4.01), ('stride', b'PTMEXPO1', (0, 0, 0))):
        bad = tmp_path / 'out' / f'{name}.png'
        run(command(native_binary, pattern, bad, 1, '--exposure-file', curve(tmp_path / name, magic, [row]),
                    '--exposure-start', '0', preview=True), ok=False)
        assert not bad.exists()


def test_channel_analysis_written_with_luminance(native_binary, tmp_path):
    colour = np.array([40000, 20000, 10000], dtype='uint16')
    pattern = write_frames(tmp_path / 'src', [np.broadcast_to(colour, (H, W, 3)), np.broadcast_to(colour // 2, (H, W, 3))])
    out, rgb = tmp_path / 'out' / 'luma.bin', tmp_path / 'out' / 'rgb.bin'
    run(command(native_binary, pattern, out, 2, '--analyze-luminance', '1', '--channels-output', rgb))
    data = rgb.read_bytes()
    assert HEADER.unpack(data[:16]) == (b'PTMRGB01', 2, 32)
    records = [struct.unpack('<4d', data[16 + 32 * i:48 + 32 * i]) for i in range(2)]
    for record, codes in zip(records, (colour, colour // 2)):
        v = codes / 65535
        linear = np.where(v <= .04045, v / 12.92, ((v + .055) / 1.055) ** 2.4)
        assert record[:3] == pytest.approx(np.log2(linear), abs=1e-3) and record[3] == 1
    luma = out.read_bytes()
    assert HEADER.unpack(luma[:16]) == (b'PTMLUMA1', 2, 16) and len(luma) == 48
    # Channel output without luminance analysis is refused before any file exists.
    run(command(native_binary, pattern, tmp_path / 'out' / 'x.bin', 2, '--channels-output', tmp_path / 'out' / 'y.bin'), ok=False)
    assert not (tmp_path / 'out' / 'y.bin').exists()


def texture(height, width, seed=7):
    rng = np.random.default_rng(seed)
    noise = rng.random((height, width))
    spectrum = np.fft.fft2(noise)
    fy, fx = np.meshgrid(np.fft.fftfreq(height), np.fft.fftfreq(width), indexing='ij')
    smooth = np.real(np.fft.ifft2(spectrum * np.exp(-(fx ** 2 + fy ** 2) / (2 * .04 ** 2))))
    smooth = (smooth - smooth.min()) / (smooth.max() - smooth.min())
    return (8000 + smooth * 48000).astype('uint16')


def test_motion_analysis_recovers_translation(native_binary, tmp_path):
    big = texture(200, 260)
    shifts = [(0, 0), (3, -2), (-5, 4), (7, 1)]
    offset = np.array([30, 40])  # x, y of the crop in the big texture
    images = []
    for dx, dy in shifts:
        offset = offset - (dx, dy)  # content moves by +d
        plane = big[offset[1]:offset[1] + 128, offset[0]:offset[0] + 160]
        images.append(np.stack((plane,) * 3, axis=-1))
    pattern = write_frames(tmp_path / 'src', images)
    out = tmp_path / 'out' / 'motion.bin'
    run(command(native_binary, pattern, out, 4, '--analyze-motion', '1'))
    data = out.read_bytes()
    assert HEADER.unpack(data[:16]) == (b'PTMMOTN1', 4, 24) and len(data) == 16 + 4 * 24
    records = [struct.unpack('<3d', data[16 + 24 * i:40 + 24 * i]) for i in range(4)]
    assert records[0] == (0, 0, 1)
    for (dx, dy), record in zip(shifts[1:], records[1:]):
        assert record[0] == pytest.approx(dx, abs=.35) and record[1] == pytest.approx(dy, abs=.35)
        assert 0 < record[2] <= 1
    run(command(native_binary, pattern, tmp_path / 'out' / 'm2.bin', 4, '--analyze-motion', '1',
                '--analyze-luminance', '1'), ok=False)


IDENTITY = ['--geometry-inverse', '1,0,0,0,1,0,0,0,1', '--geometry-source', f'{W},{H}', '--geometry-border', 'black']


def test_stabilize_file_and_preview_offset(native_binary, tmp_path):
    base = texture(H + 20, W + 20)
    first = base[10:10 + H, 10:10 + W]
    moved = base[10 - 2:8 + H, 10 - 3:7 + W]  # content moved by (+3, +2)
    pattern = write_frames(tmp_path / 'src', [np.stack((p,) * 3, axis=-1) for p in (first, moved)])
    stab = curve(tmp_path / 'stab', b'PTMSTAB1', [(0, 0), (3, 2)])
    out = tmp_path / 'out' / 'stable.mkv'
    run(command(native_binary, pattern, out, 2, *IDENTITY, '--stabilize-file', stab, '--stabilize-start', '0'))
    frames = pixels(out, W, H).astype(int)
    assert np.array_equal(frames[1][2:-4, 3:-5], frames[0][2:-4, 3:-5])
    assert not frames[1][-2:, :].any()  # black where the shifted source ends
    still = tmp_path / 'out' / 'still.png'
    arguments = command(native_binary, tmp_path / 'src' / 'A0002.tif', still, 1, *IDENTITY, '--stabilize-offset', '3,2', preview=True)
    arguments[arguments.index('--filter') + 1] = 'format=gbrp16le'  # geometry samples planar RGB16
    run(arguments)
    assert np.array_equal(pixels(still, W, H)[0].astype(int)[2:-4, 3:-5], frames[0][2:-4, 3:-5])
    for extra in (['--backend', 'hip'], ['--stabilize-start', '1'], []):  # CUDA mirrors Stabilize; HIP does not
        arguments = command(native_binary, pattern, tmp_path / 'out' / 'bad.mkv', 2, *IDENTITY, '--stabilize-file', stab,
                            '--stabilize-start', '0')
        if extra[:1] == ['--backend']: arguments[arguments.index('--backend') + 1] = 'hip'
        elif extra: arguments[arguments.index('--stabilize-start') + 1] = '1'
        else: del arguments[arguments.index('--geometry-inverse'):arguments.index('--geometry-inverse') + 2]
        assert 'Stabilize' in run(arguments, ok=False).stderr or extra[:1] == ['--stabilize-start']
        assert not (tmp_path / 'out' / 'bad.mkv').exists()


def test_spots_heal_disk_and_gradient(native_binary, tmp_path):
    y, x = np.mgrid[:H, :W]
    flat = uniform(30000)
    gradient = np.stack(((10000 + x * 300 + y * 150),) * 3, axis=-1).astype('uint16')
    disk = (x + .5 - 40) ** 2 + (y + .5 - 30) ** 2 < 5 ** 2
    for name, image in (('flat', flat), ('gradient', gradient)):
        damaged = image.copy(); damaged[disk] = 2000
        pattern = write_frames(tmp_path / name, [damaged])
        out = tmp_path / 'out' / f'{name}.png'
        run(command(native_binary, pattern.parent / 'A0001.tif', out, 1, '--spots', '40,30,6', preview=True))
        result = pixels(out, W, H)[0].astype(float)
        tolerance = .01 if name == 'flat' else .02
        assert np.all(np.abs(result[disk] - image[disk]) <= tolerance * image[disk])
        assert np.array_equal(result[~((x + .5 - 40) ** 2 + (y + .5 - 30) ** 2 < 36)], image[~((x + .5 - 40) ** 2 + (y + .5 - 30) ** 2 < 36)])
    for bad in ('40,30', '40,30,0.1', '40,30,6;', 'nan,1,2', '200,30,6', ';'.join(['1,1,1'] * 513)):
        out = tmp_path / 'out' / 'bad.png'
        run(command(native_binary, tmp_path / 'flat' / 'A0001.tif', out, 1, '--spots', bad, preview=True), ok=False)
        assert not out.exists()


def test_denoise_reduces_noise_keeps_motion_and_respects_breaks(native_binary, tmp_path):
    rng = np.random.default_rng(3)
    images = [np.clip(30000 + rng.normal(0, 300, (H, W, 3)), 0, 65535).astype('uint16') for _ in range(5)]
    images[2][20:30, 40:50] = 60000  # a moving object exists only in the centre frame
    pattern = write_frames(tmp_path / 'noisy', images)
    out = tmp_path / 'out' / 'denoised.mkv'
    run(command(native_binary, pattern, out, 5, '--denoise-frames', '5', '--denoise-strength', '1'))
    result = pixels(out, W, H).astype(float)
    mask = np.ones((H, W), bool); mask[20:30, 40:50] = False
    assert result[2][mask].std() < .7 * images[2][mask].astype(float).std()
    assert np.array_equal(result[2][~mask], images[2][~mask].astype(float))
    # Strength zero is an exact pass-through.
    plain = tmp_path / 'out' / 'plain.mkv'
    run(command(native_binary, pattern, plain, 5, '--denoise-frames', '3', '--denoise-strength', '0'))
    assert np.array_equal(pixels(plain, W, H), np.stack(images))
    # A break stops neighbours from crossing into the next piece.
    steps = [uniform(30000)] * 2 + [uniform(31000)] * 3
    pattern = write_frames(tmp_path / 'steps', steps)
    joined, split = tmp_path / 'out' / 'joined.mkv', tmp_path / 'out' / 'split.mkv'
    run(command(native_binary, pattern, joined, 5, '--denoise-frames', '5', '--denoise-strength', '1'))
    run(command(native_binary, pattern, split, 5, '--denoise-frames', '5', '--denoise-strength', '1', '--denoise-breaks', '2'))
    assert pixels(joined, W, H)[1].min() > 30000
    assert np.array_equal(pixels(split, W, H), np.stack(steps))


def test_denoise_still_preview_matches_export_and_validates(native_binary, tmp_path):
    rng = np.random.default_rng(5)
    images = [np.clip(30000 + rng.normal(0, 400, (H, W, 3)), 0, 65535).astype('uint16') for _ in range(3)]
    pattern = write_frames(tmp_path / 'noisy', images)
    export, still = tmp_path / 'out' / 'export.mkv', tmp_path / 'out' / 'still.png'
    run(command(native_binary, pattern, export, 3, '--denoise-frames', '3', '--denoise-strength', '.6'))
    run(command(native_binary, pattern, still, 3, '--denoise-frames', '3', '--denoise-strength', '.6',
                '--denoise-centre', '1', preview=True))
    assert np.array_equal(pixels(still, W, H)[0], pixels(export, W, H)[1])
    bad = tmp_path / 'out' / 'bad.mkv'
    for extra in (['--denoise-frames', '4', '--denoise-strength', '.5'], ['--denoise-frames', '3', '--denoise-strength', '2'],
                  ['--denoise-frames', '3', '--denoise-strength', '.5', '--denoise-centre', '1'],
                  ['--denoise-frames', '3', '--denoise-strength', '.5', '--denoise-breaks', '0'],
                  ['--denoise-frames', '3', '--denoise-strength', '.5', '--denoise-breaks', '2,1']):
        run(command(native_binary, pattern, bad, 3, *extra), ok=False)
        assert not bad.exists()
    # The retained window is admitted against the memory budget; refusing is an error.
    big = write_frames(tmp_path / 'big', [uniform(1000, (800, 1000))] * 3)
    result = run(command(native_binary, big, bad, 3, '--denoise-frames', '7', '--denoise-strength', '.5', memory=128), ok=False)
    assert 'Denoise' in result.stderr and not bad.exists()
