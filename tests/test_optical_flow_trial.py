"""Optional host-only comparison. Neither OpenCV nor flow synthesis is enabled in the application."""
from concurrent.futures import CancelledError
import json

import pytest


@pytest.fixture(scope='module')
def trial():
    pytest.importorskip('cv2')
    pytest.importorskip('numpy')
    from benchmarks.engine import optical_flow_trial
    return optical_flow_trial


def test_synthetic_midpoints_compare_with_blend_and_hold(trial, tmp_path):
    destination = tmp_path / 'optical-flow-1-to-1.png'
    report = trial.compare(destination)
    print(destination, json.dumps(report))
    assert not report['qualified'] and report['generated'] and destination.stat().st_size
    rows = report['cases']
    assert set(rows) == {'Translation', 'Fingertips', 'Sky', 'Reveal', 'Large gap'}
    motion = rows['Translation']
    assert motion['dense']['mae_percent'] < motion['blend']['mae_percent']
    assert rows['Reveal']['rejected_percent'] > 0
    assert rows['Large gap']['rejected_percent'] == 100
    assert rows['Large gap']['conservative'] == rows['Large gap']['blend']
    # A non-observed change cannot be recovered from endpoint motion.
    assert rows['Sky']['dense']['mae_percent'] > 0


def test_rgb16_precision_and_explicit_fallback_preserve_sources(trial):
    np = trial.np
    ramp = np.arange(65536, dtype=np.uint16).reshape(256, 256)
    left = np.stack((ramp, ramp[::-1], ramp.T), axis=-1)
    left.setflags(write=False)
    right = (65535 - left).astype(np.uint16)
    right.setflags(write=False)
    still = trial.midpoint(left, left, gap=2, fallback='blend')
    assert still.dense.dtype == np.uint16 and np.array_equal(still.dense, left)
    assert np.array_equal(still.conservative, left)
    hold = trial.midpoint(left, right, gap=30, fallback='hold')
    assert hold.generated and not hold.qualified and hold.fallback == 'hold' and hold.rejected.all()
    assert np.array_equal(hold.conservative, left) and np.all(hold.blend == 32768)
    assert np.array_equal(left[:, :, 0], ramp)


def test_trial_rejects_bad_inputs_and_stops_before_the_second_estimate(trial, monkeypatch):
    np = trial.np
    left = trial._frame('Reveal', -1)
    right = trial._frame('Reveal', 1)
    with pytest.raises(ValueError, match='limited'):
        full = np.broadcast_to(np.uint16(0), (2584, 4592, 3))
        trial.midpoint(full, full, gap=2, fallback='blend')
    with pytest.raises(ValueError, match='hold or blend'):
        trial.midpoint(left, right, gap=2, fallback='auto')
    with pytest.raises(ValueError, match='RGB16'):
        trial.midpoint(left, right.astype(np.uint8), gap=2, fallback='blend')
    with pytest.raises(ValueError, match='RGB16'):
        trial.midpoint(left, right[1:], gap=2, fallback='hold')
    calls = []
    def flow(*args):
        calls.append(True)
        return None
    monkeypatch.setattr(trial.cv, 'calcOpticalFlowFarneback', flow)
    with pytest.raises(CancelledError):
        trial.midpoint(left, right, gap=2, fallback='blend', cancelled=lambda: bool(calls))
    assert calls == [True]
