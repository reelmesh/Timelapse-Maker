"""Optional, isolated OpenCV comparison. No GUI or runtime dependency on OpenCV."""
import math

import pytest


@pytest.mark.parametrize('plane', [False, True])
def test_subpixel_tracking_on_reduced_capture_with_a_mask(plane):
    cv = pytest.importorskip('cv2')
    np = pytest.importorskip('numpy')
    cv.setNumThreads(1)
    rng = np.random.default_rng(42)
    # A reduced 4,592 × 2,584 image, with the same pixel-centre convention as the worker.
    width, height, pitch = 1148, 646, 4
    reference = cv.GaussianBlur(rng.integers(16, 240, size=(height, width), dtype=np.uint8), (5, 5), .9)
    angle = math.radians(.4)
    a, b = 1.004 * math.cos(angle), 1.004 * math.sin(angle)
    expected = np.array([[a, -b, 1.7], [b, a, -4.3], [1e-6 if plane else 0., -2e-6 if plane else 0., 1.]])
    changed = cv.warpPerspective(reference, expected, (width, height), flags=cv.INTER_CUBIC)
    changed[210:400, 450:650] = 224
    mask = np.full_like(reference, 255)
    mask[180:430, 420:680] = 0
    mask[:24] = mask[-24:] = 0
    mask[:, :24] = mask[:, -24:] = 0
    points = cv.goodFeaturesToTrack(reference, 400, .01, 12, mask=mask)
    current, ok, _ = cv.calcOpticalFlowPyrLK(reference, changed, points, None)
    back, reverse, _ = cv.calcOpticalFlowPyrLK(changed, reference, current, None)
    good = (ok[:, 0] > 0) & (reverse[:, 0] > 0) & (np.linalg.norm(back[:, 0] - points[:, 0], axis=1) < .5)
    assert good.sum() > 200
    if plane:
        fitted, inliers = cv.findHomography(points[good], current[good], cv.RANSAC, 1.)
    else:
        fitted, inliers = cv.estimateAffinePartial2D(points[good], current[good], ransacReprojThreshold=1.)
        fitted = np.vstack((fitted, [0., 0., 1.]))
    assert inliers.sum() > .85 * good.sum()
    corners = np.array([[[0., 0.], [width, 0.], [width, height], [0., height]]], dtype=np.float64) - .5
    difference = cv.perspectiveTransform(corners, expected) - cv.perspectiveTransform(corners, fitted)
    error = pitch * np.linalg.norm(difference, axis=2).max()
    print(f'OpenCV {cv.__version__}, perspective={plane}, maximum source corner error {error:.4f} px')
    assert error <= 1.
