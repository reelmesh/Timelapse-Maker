"""Real-device validation; enable explicitly with PTM_TEST_GPU=cuda or hip."""
import ctypes as c
import os
from pathlib import Path

import pytest

np = pytest.importorskip('numpy')


class Geometry(c.Structure):
    _fields_ = [(key, c.c_int) for key in ('sw', 'sh', 'x', 'y', 'cw', 'ch', 'dw', 'dh')]


@pytest.fixture
def device():
    backend = os.environ.get('PTM_TEST_GPU')
    if not backend:
        pytest.skip('requires explicit real-device GPU testing')
    directory = Path(os.environ.get('TIMELAPSE_GPU_DIR', Path(__file__).resolve().parents[1] / 'build-native/native'))
    lib = c.CDLL(str(directory / f'timelapse-{backend}.so'))
    lib.ptm_gpu_create.argtypes = [c.POINTER(Geometry), c.c_uint64, c.c_char_p, c.c_char_p, c.c_int]
    lib.ptm_gpu_create.restype = c.c_void_p
    planes = c.POINTER(c.c_uint16) * 3
    strides = c.c_int * 3
    lib.ptm_gpu_process.argtypes = [c.c_void_p, planes, strides, planes, strides, c.c_char_p, c.c_int]
    lib.ptm_gpu_process.restype = c.c_int
    lib.ptm_gpu_process_exposure.argtypes = [c.c_void_p, c.POINTER(c.c_uint8), c.c_int,
                                            c.POINTER(c.c_uint16), planes, strides, c.c_char_p, c.c_int]
    lib.ptm_gpu_process_exposure.restype = c.c_int
    lib.ptm_gpu_destroy.argtypes = [c.c_void_p]
    return lib, directory, planes, strides


def expected(source, g):
    # Independent float64, separable Lanczos-3 with a widening anti-alias footprint.
    def axis(data, size, dimension):
        old = data.shape[dimension]
        if old == size:
            return data.astype('float64')
        ratio = old / size
        width = max(1.0, ratio)
        values = []
        for index in range(size):
            center = (index + .5) * ratio - .5
            positions = np.arange(np.ceil(center - 3 * width), np.floor(center + 3 * width) + 1).astype(int)
            distance = (center - positions) / width
            weights = np.sinc(distance) * np.sinc(distance / 3)
            weights[np.abs(distance) >= 3] = 0
            weights /= weights.sum()
            pixels = np.take(data, np.clip(positions, 0, old - 1), axis=dimension)
            values.append(np.tensordot(pixels, weights, axes=([dimension], [0])))
        return np.stack(values, axis=dimension)
    cropped = source[:, g.y:g.y+g.ch, g.x:g.x+g.cw]
    return np.clip(np.floor(axis(axis(cropped, g.dw, 2), g.dh, 1) + .5), 0, 65535).astype('uint16')


@pytest.mark.parametrize('geometry', [
    (256, 256, 0, 0, 256, 256, 256, 256),
    (97, 65, 3, 5, 80, 50, 80, 50),
    (97, 65, 2, 3, 93, 61, 23, 17),
    (17, 11, 0, 0, 17, 11, 103, 67),
    (128, 128, 0, 0, 128, 128, 8, 8),
])
def test_gpu_precision_reference_and_strides(device, geometry):
    lib, directory, planes, strides = device
    g = Geometry(*geometry)
    rng = np.random.default_rng(20261125)
    source = rng.integers(0, 65536, (3, g.sh, g.sw + 7), dtype=np.uint16)
    source[0, :, :g.sw] = np.arange(g.sh*g.sw, dtype=np.uint16).reshape(g.sh, g.sw)
    source[1, :, :g.sw] = (np.indices((g.sh, g.sw)).sum(axis=0) % 2) * 65535
    destination = np.full((3, g.dh, g.dw + 9), 12345, dtype=np.uint16)
    message = c.create_string_buffer(512)
    handle = lib.ptm_gpu_create(c.byref(g), 1024*1024**2, os.fsencode(directory), message, 512)
    assert handle, message.value
    try:
        inputs = planes(*(source[i].ctypes.data_as(c.POINTER(c.c_uint16)) for i in range(3)))
        outputs = planes(*(destination[i].ctypes.data_as(c.POINTER(c.c_uint16)) for i in range(3)))
        for _ in range(3):
            assert lib.ptm_gpu_process(handle, inputs, strides(*([source.strides[1]]*3)),
                                       outputs, strides(*([destination.strides[1]]*3)), message, 512) == 0, message.value
        reference = expected(source[:, :, :g.sw], g)
        difference = np.abs(destination[:, :, :g.dw].astype('int32') - reference.astype('int32'))
        assert difference.max() <= 1, difference.max()
        assert (destination[:, :, g.dw:] == 12345).all()
        if geometry[0:2] == (256, 256):
            assert np.array_equal(destination[0, :, :g.dw], source[0, :, :g.sw])
            assert np.unique(destination[0, :, :g.dw]).size == 65536
        if geometry[-2:] == (8, 8):
            assert np.abs(destination[1, 2:6, 2:6].astype('int32') - 32768).max() <= 1
    finally:
        lib.ptm_gpu_destroy(handle)


def test_gpu_rejects_invalid_geometry_and_insufficient_budget(device):
    lib, directory, _, _ = device
    for g, budget in [(Geometry(64, 64, 0, 0, 64, 64, 32, 32), 1),
                      (Geometry(64, 64, 50, 0, 64, 64, 32, 32), 1024*1024**2)]:
        message = c.create_string_buffer(512)
        assert not lib.ptm_gpu_create(c.byref(g), budget, os.fsencode(directory), message, 512)
        assert message.value


@pytest.mark.parametrize('stops', [-1, -.17, 0, .03125, 1])
@pytest.mark.parametrize('geometry', [(256, 256, 0, 0, 256, 256, 256, 256),
                                    (97, 65, 3, 5, 80, 50, 80, 50),
                                    (97, 65, 2, 3, 93, 61, 23, 17),
                                    (17, 11, 0, 0, 17, 11, 103, 67)])
def test_gpu_exposure_before_resize(device, geometry, stops):
    lib, directory, planes, strides = device
    g = Geometry(*geometry)
    # Every 16-bit value, channel-order differences and nontrivial row padding.
    ramp = np.arange(g.sw*g.sh, dtype=np.uint16).reshape(g.sh, g.sw)
    rgb = np.stack([ramp, np.flip(ramp, 0), np.roll(ramp, 13, axis=1)], axis=-1)
    packed = np.full((g.sh, g.sw*6+10), 87, dtype=np.uint8)
    packed[:, :g.sw*6] = rgb.astype('>u2').view('uint8').reshape(g.sh, g.sw*6)
    values = np.arange(65536, dtype='float64')/65535
    linear = np.where(values <= .04045, values/12.92, ((values+.055)/1.055)**2.4)
    linear = np.minimum(1, linear*2**stops)
    encoded = np.where(linear <= .0031308, linear*12.92, 1.055*linear**(1/2.4)-.055)
    lookup = np.floor(np.clip(encoded, 0, 1)*65535+.5).astype('uint16')
    corrected = np.moveaxis(lookup[rgb][:, :, [1, 2, 0]], -1, 0).copy()
    destination = np.full((3, g.dh, g.dw+9), 12345, dtype=np.uint16)
    outputs = planes(*(destination[i].ctypes.data_as(c.POINTER(c.c_uint16)) for i in range(3)))
    message = c.create_string_buffer(512)
    handle = lib.ptm_gpu_create(c.byref(g), 1024*1024**2, os.fsencode(directory), message, 512)
    assert handle, message.value
    try:
        assert lib.ptm_gpu_process_exposure(handle, packed.ctypes.data_as(c.POINTER(c.c_uint8)),
            packed.strides[0], lookup.ctypes.data_as(c.POINTER(c.c_uint16)), outputs,
            strides(*([destination.strides[1]]*3)), message, 512) == 0, message.value
        actual = destination[:, :, :g.dw].copy()
        reference = expected(corrected, g)
        assert np.abs(actual.astype('int32')-reference.astype('int32')).max() <= 1
        if (g.cw, g.ch) == (g.dw, g.dh):
            assert np.array_equal(actual, corrected[:, g.y:g.y+g.ch, g.x:g.x+g.cw])
        # Fusing lookup into the horizontal pass must match the existing GPU resize exactly.
        inputs = planes(*(corrected[i].ctypes.data_as(c.POINTER(c.c_uint16)) for i in range(3)))
        assert lib.ptm_gpu_process(handle, inputs, strides(*([corrected.strides[1]]*3)), outputs,
            strides(*([destination.strides[1]]*3)), message, 512) == 0, message.value
        assert np.array_equal(actual, destination[:, :, :g.dw])
        assert (destination[:, :, g.dw:] == 12345).all()
        assert (packed[:, g.sw*6:] == 87).all()
        assert lib.ptm_gpu_process_exposure(handle, packed.ctypes.data_as(c.POINTER(c.c_uint8)),
            g.sw*6-1, lookup.ctypes.data_as(c.POINTER(c.c_uint16)), outputs,
            strides(*([destination.strides[1]]*3)), message, 512) != 0
        assert np.array_equal(actual, destination[:, :, :g.dw])
    finally:
        lib.ptm_gpu_destroy(handle)


@pytest.mark.parametrize('stops', [-1, 0, 1])
def test_gpu_worker_preserves_full_precision(device, tmp_path, monkeypatch, stops):
    """Full native-worker correction agrees with the CPU across every 16-bit value."""
    import subprocess
    from timelapse_maker.deflicker import HEADER, GAIN, with_exposure
    from timelapse_maker.native import still_preview_command
    renderer = os.environ.get('PTM_TEST_RENDERER', os.environ.get('PTM_GPU_ASSESSMENT_RENDERER', str(device[1]/'timelapse-render')))
    monkeypatch.setenv('TIMELAPSE_RENDERER', renderer)
    monkeypatch.setenv('TIMELAPSE_MEMORY_MIB', '2048')
    monkeypatch.setenv('TIMELAPSE_GPU_DIR', str(device[1]))
    ramp = np.arange(65536, dtype=np.uint16).reshape(256, 256)
    rgb = np.stack([ramp, np.flip(ramp, 0), np.roll(ramp, 13, axis=1)], axis=-1)
    source = tmp_path/'source.tif'
    subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'rawvideo', '-pixel_format', 'rgb48le',
                    '-video_size', '256x256', '-i', 'pipe:0', '-frames:v', '1', '-c:v', 'tiff', str(source)],
                   input=rgb.astype('<u2').tobytes(), capture_output=True, check=True, timeout=10)
    curve = tmp_path/'curve.ptm'
    curve.write_bytes(HEADER.pack(b'PTMEXPO1', 1, GAIN.size)+GAIN.pack(stops))
    results = []
    for backend in ('cpu', os.environ['PTM_TEST_GPU']):
        path = tmp_path/f'{backend}.png'
        command = with_exposure(still_preview_command(source, path), curve)
        command[command.index('--backend')+1] = backend
        command[command.index('--temporary')+1] = str(path.with_suffix('.partial'))
        run = subprocess.run(command, capture_output=True, timeout=15)
        assert run.returncode == 0, run.stderr.decode()
        assert f'processing_backend={backend}'.encode() in run.stderr
        result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path), '-pix_fmt', 'rgb48le',
                                 '-f', 'rawvideo', 'pipe:1'], capture_output=True, check=True, timeout=10)
        assert len(result.stdout) == rgb.nbytes
        results.append(result.stdout)
    assert results[0] == results[1]
    if stops == 0:
        assert results[0] == rgb.astype('<u2').tobytes()
