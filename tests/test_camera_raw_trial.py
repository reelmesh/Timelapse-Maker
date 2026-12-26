"""A tiny, synthetic DNG exercises LibRaw without claiming a camera qualification."""
from concurrent.futures import CancelledError
from dataclasses import replace
import sys

import pytest

from benchmarks.engine import camera_raw_trial as trial
from timelapse_maker.engine import find_sequences


CAMERA = trial.Camera('PTM', 'Bayer Test', 1, (1., 1., 1., 1.), (28, 20, 72, 48))


def _dng(path, np, tifffile):
    bayer = np.full((96, 128), 1024, dtype=np.uint16)
    bayer[:8] = 128
    bayer[-8:] = 4000
    # D65 XYZ → sRGB, written as DNG signed rational matrix coefficients.
    coefficients = (3240454, -1537138, -498531, -969266, 1876011, 41556, 55643, -204026, 1057225)
    tags = [
        (271, 's', 0, CAMERA.make, False), (272, 's', 0, CAMERA.model, False), (274, 'H', 1, 1, False),
        (33421, 'H', 2, (2, 2), False), (33422, 'B', 4, (0, 1, 1, 2), False),
        (33434, '2I', 1, (1, 100), False), (33437, '2I', 1, (4, 1), False),
        (34855, 'H', 1, 100, False), (50706, 'B', 4, (1, 3, 0, 0), False),
        (50707, 'B', 4, (1, 1, 0, 0), False), (50708, 's', 0, 'PTM Bayer Test', False),
        (50710, 'B', 3, (0, 1, 2), False), (50711, 'H', 1, 1, False),
        (50713, 'H', 2, (1, 1), False), (50714, 'H', 1, 64, False), (50717, 'I', 1, 4095, False),
        (50718, '2I', 2, (1, 1, 1, 1), False), (50719, 'H', 2, (0, 0), False),
        (50720, 'H', 2, (128, 96), False),
        (50721, '2i', 9, tuple(v for number in coefficients for v in (number, 1000000)), False),
        (50728, '2I', 3, (1, 1, 1, 1, 1, 1), False), (50778, 'H', 1, 21, False),
        (50829, 'H', 4, (0, 0, 96, 128), False),
    ]
    tifffile.imwrite(path, bayer, photometric=32803, extratags=tags, metadata=None, software=False)


@pytest.fixture
def trial_pairs(tmp_path):
    np, tifffile = pytest.importorskip('numpy'), pytest.importorskip('tifffile')
    raw, developed = [], []
    for i in range(2):
        source = tmp_path / f'A{i:03}.dng'
        reference = tmp_path / f'A{i:03}.tif'
        _dng(source, np, tifffile)
        linear = (1024 - 64) / (4095 - 64)
        code = round(65535 * (1.055 * linear ** (1 / 2.4) - .055))
        raster = np.full((96, 128, 3), code, dtype=np.uint16)
        tifffile.imwrite(reference, raster, photometric='rgb', metadata=None)
        raw.append(source)
        developed.append(reference)
    (tmp_path / 'A000.xmp').write_text('external development settings')
    return raw, developed


def test_real_libraw_binding_develops_only_synthetic_dng_and_preserves_originals(trial_pairs, tmp_path):
    pytest.importorskip('rawpy')
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    raw, developed = trial_pairs
    report = trial.compare(raw, developed, CAMERA)
    assert report['qualified'] is False
    params = report['recipe']['settings']
    assert params['output_bps'] == 16 and params['user_flip'] == 0 and params['no_auto_bright']
    assert not params['use_auto_wb'] and not params['use_camera_wb']
    assert report['recipe']['libraw'] and report['process_peak_kib'] > 0
    assert all(value == pytest.approx(0.) for value in report['fixed_patch_std_ev'].values())
    assert report['sensor']['white'] == 4095 and min(report['sensor']['black']) == 64
    for row in report['frames']:
        assert row['dimensions'] == (128, 96) and row['capture']['settings_ev'] == pytest.approx(-4.)
        assert row['developed']['neutral_rgb'] == pytest.approx(row['reference']['neutral_rgb'], abs=.01)
    assert report['frames'][0]['identity'] != report['frames'][1]['identity']
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    sequence, = find_sequences(tmp_path)
    assert sequence.frames == tuple(developed)


def test_unknown_model_or_compression_stays_on_tiff_route(trial_pairs):
    tifffile = pytest.importorskip('tifffile')
    raw, _ = trial_pairs
    for camera in (replace(CAMERA, model='Another model'), replace(CAMERA, compression=7)):
        with pytest.raises(ValueError, match='16-bit RGB TIFF'):
            trial._capture(raw[0], camera, tifffile)


def test_cancel_before_import_and_missing_optional_binding(monkeypatch):
    with pytest.raises(CancelledError):
        trial.compare(['a', 'b'], ['a', 'b'], CAMERA, cancelled=lambda: True)
    monkeypatch.setitem(sys.modules, 'rawpy', None)
    with pytest.raises(ValueError, match='16-bit RGB TIFF'):
        trial.compare(['a', 'b'], ['a', 'b'], CAMERA)
    with pytest.raises(ValueError):
        replace(CAMERA, white_balance=(1., 0., 1., 1.))
    with pytest.raises(ValueError):
        replace(CAMERA, neutral_patch=(0, 0, 0, 0))
