"""Isolated CPU midpoint experiment on tiny synthetic RGB16 scenes. No app entry point."""
import argparse
from concurrent.futures import CancelledError
from dataclasses import dataclass
import json
from pathlib import Path
import resource

import cv2 as cv
import numpy as np


@dataclass(frozen=True)
class Midpoint:
    blend: np.ndarray
    dense: np.ndarray
    conservative: np.ndarray
    rejected: np.ndarray
    fallback: str
    generated: bool = True
    qualified: bool = False


def _mean(left, right):
    # Exact half-up in linear RGB, retaining low bits even at white.
    return ((left.astype(np.uint32) + right + 1) >> 1).astype(np.uint16)


def _sample(image, coordinates):
    return cv.remap(image, coordinates, None, cv.INTER_LINEAR, borderMode=cv.BORDER_REPLICATE)


def _invert(grid, flow):
    # At t=1/2, q = source + flow(source)/2. Solve backwards for the sampling point.
    source = grid
    for _ in range(3):
        source = grid - .5 * _sample(flow, source)
    return source


def midpoint(left, right, *, gap, fallback, cancelled=lambda: False):
    """Deliberately synthesize one midpoint. The withheld photograph never enters this function."""
    if fallback not in ('hold', 'blend') or type(gap) is not int or gap < 2:
        raise ValueError('Specify a hold or blend fallback and at least two capture intervals.')
    if (left.shape != right.shape or left.ndim != 3 or left.shape[2] != 3 or
            left.dtype != np.uint16 or right.dtype != np.uint16):
        raise ValueError('Use matching linear RGB16 frames.')
    height, width = left.shape[:2]
    if min(width, height) < 32 or max(width, height) > 512 or width*height > 512*288:
        raise ValueError('Trial limited to 32–512 pixels per axis and 147,456 pixels per frame.')

    def check():
        if cancelled():
            raise CancelledError('Optical flow comparison cancelled.')

    check()
    # Use NumPy arrays on CPU only. Only the motion estimator sees 8-bit luma.
    cv.setNumThreads(1)
    cv.ocl.setUseOpenCL(False)
    a, b = ((cv.cvtColor(frame, cv.COLOR_RGB2GRAY).astype(np.uint32) + 128) // 257
            for frame in (left, right))
    a, b = a.astype(np.uint8), b.astype(np.uint8)
    forward = cv.calcOpticalFlowFarneback(a, b, None, .5, 4, 19, 4, 7, 1.5, 0)
    check()
    backward = cv.calcOpticalFlowFarneback(b, a, None, .5, 4, 19, 4, 7, 1.5, 0)
    check()
    if not np.isfinite(forward).all() or not np.isfinite(backward).all():
        raise ValueError('Nonfinite motion estimate. Use a hold or blend.')
    y, x = np.indices(a.shape, dtype=np.float32)
    grid = np.stack((x, y), axis=-1)
    start, end = _invert(grid, forward), _invert(grid, backward)
    first, last = _sample(left, start), _sample(right, end)
    blend, dense = _mean(left, right), _mean(first, last)
    check()
    # Test the candidate even on long gaps so its failure is visible. The conservative
    # version rejects all motion on long gaps, inconsistent matches and exposed borders.
    rejected = np.full(a.shape, gap > 2)
    for source, target, flow in ((start, end, forward), (end, start, backward)):
        rejected |= (source < 0).any(axis=-1) | (source > (width-1, height-1)).any(axis=-1)
        error = source + _sample(flow, source) - target
        rejected |= np.sum(error**2, axis=-1) > .75**2
    rejected |= np.max(np.abs(first.astype(np.int32) - last), axis=-1) > .05*65535
    alternative = left if fallback == 'hold' else blend
    conservative = np.where(rejected[:, :, None], alternative, dense)
    check()
    return Midpoint(blend, dense, conservative, rejected, fallback)


def _frame(scene, t):
    """Render the endpoints (-1 and +1) or the independently held-out time (0)."""
    y, x = np.indices((160, 256), dtype=np.float32)
    if scene == 'Translation':
        texture = np.random.default_rng(42).integers(6000, 55000, (176, 272, 3), dtype=np.uint16)
        smooth = cv.GaussianBlur(texture, (5, 5), .9)
        left, top = 8 - 4*t, 8 - 2*t
        return smooth[top:top+160, left:left+256].copy()
    if scene == 'Sky':
        # Two layers advect differently. A wisp forms only during the missing exposure.
        phase = .07*(x - 9*t) + .13*y
        cloud = .3 + .14*np.sin(phase) + .17*np.sin(.16*y - .03*(x + 5*t))
        cloud += .35 * (1-t*t) * np.exp(-((x-136)/40)**2 - ((y-65)/9)**2)
        rgb = np.stack((.09 + cloud*.85, .3 + cloud*.7, .65 + cloud*.38), axis=-1)
    else:
        # Stationary artwork provides fine detail behind the occluders.
        pattern = (x//7 + y//7) % 2
        rgb = np.stack((.13 + .16*pattern, .33 + x*.001, .58 - .25*pattern), axis=-1)
        rgb[(x + 2*y) % 37 < 2] = .86
        if scene == 'Fingertips':
            for i, (cx, cy) in enumerate(((110+9*t, 66-6*t), (144+5*t, 49+5*t))):
                u, v = (x-cx)/16, (y-cy)/21
                inside = u*u + np.minimum(v, 0)**2 < 1
                tone = .88 - .28*u*u + .03*np.cos(12*v)
                rgb[inside] = tone[inside, None] * (1., .48+.03*i, .27)
                rgb[(u/.63)**2 + (v/.62)**2 < 1] = (.94, .72, .57)
                rgb[(np.abs(u)<.7) & (np.abs(v-1.6) < .045)] = (.38, .20, .09)
        elif scene == 'Reveal':
            # At the midpoint a strip of background is visible in only one endpoint.
            centre = 122 + 14*t
            panel = np.abs(x-centre) <= 23
            rgb[panel] = (.94, .51, .09)
            rgb[panel & ((x-centre + y) % 13 < 2)] = (.26, .12, .04)
        elif scene == 'Large gap':
            u, v = x-(128+79*t), y-(52+43*t*t)
            rgb[u*u+v*v < 29**2] = (.98, .16, .08)
            rgb[(np.abs(u)<3) & (np.abs(v)<19)] = (.94, .9, .8)
        else:
            raise ValueError(scene)
    return np.rint(np.clip(rgb, 0., 1.) * 65535).astype(np.uint16)


def _score(candidate, reference, changed):
    difference = np.abs(candidate.astype(np.int32) - reference) / 65535
    # Count strong predicted horizontal transitions where the held-out sample is flat.
    def gradient(image):
        return np.max(np.abs(np.diff(image.astype(np.int32), axis=1)), axis=-1) / 65535

    false_edges = (gradient(candidate) > .08) & (gradient(reference) < .02)
    return dict(mae_percent=round(float(difference[changed].mean()) * 100, 4),
                bad_percent=round(float((difference[changed].max(axis=-1) > .1).mean()) * 100, 4),
                false_edges=int((false_edges & changed[:, 1:]).sum()))


def compare(destination):
    """Write a single 1:1 inspection sheet to an unused path and return reproducible diagnostics."""
    cv.setNumThreads(1)
    cv.ocl.setUseOpenCL(False)
    scenes = ('Translation', 'Fingertips', 'Sky', 'Reveal', 'Large gap')
    columns = ('Left hold', 'Right photo', 'True midpoint', 'Blend', 'Dense', 'Dense + fallback')
    sheet = np.full((32 + 160*len(scenes), 128 + 256*len(columns), 3), 24, dtype=np.uint8)

    def label(text, left, top):
        cv.putText(sheet, text, (left, top), cv.FONT_HERSHEY_SIMPLEX, .58, (240,)*3, 1, cv.LINE_AA)

    for i, name in enumerate(columns):
        label(name, 136 + i*256, 22)
    rows = {}
    for i, scene in enumerate(scenes):
        left, reference, right = (_frame(scene, t) for t in (-1, 0, 1))
        gap = 30 if scene == 'Large gap' else 2
        result = midpoint(left, right, gap=gap, fallback='blend')
        changed = np.any((left != reference) | (right != reference), axis=-1)
        if scene == 'Translation':
            changed[:12] = changed[-12:] = False
            changed[:, :12] = changed[:, -12:] = False
        row = dict(gap=gap, pixels=int(changed.sum()),
                   rejected_percent=round(float(result.rejected[changed].mean())*100, 4))
        for key, frame in (('hold', left), ('blend', result.blend), ('dense', result.dense),
                           ('conservative', result.conservative)):
            row[key] = _score(frame, reference, changed)
        rows[scene] = row
        top = 32 + 160*i
        label(scene, 8, top+84)
        for j, frame in enumerate((left, right, reference, result.blend, result.dense, result.conservative)):
            # Display conversion only. Numerical scores above use the original linear RGB16 values.
            linear = frame.astype(np.float32)/65535
            srgb = np.where(linear <= .0031308, 12.92*linear, 1.055*linear**(1/2.4)-.055)
            x = 128 + j*256
            sheet[top:top+160, x:x+256] = np.rint(srgb*255).astype(np.uint8)
    ok, encoded = cv.imencode('.png', cv.cvtColor(sheet, cv.COLOR_RGB2BGR))
    if not ok:
        raise ValueError('Cannot encode optical flow inspection sheet.')
    with Path(destination).open('xb') as file:
        file.write(encoded.tobytes())
    return dict(opencv=cv.__version__, numpy=np.__version__, qualified=False, generated=True, fallback='blend',
                cases=rows, peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sheet', type=Path, help='Unused PNG path for the 1:1 inspection sheet.')
    print(json.dumps(compare(parser.parse_args().sheet), indent=2))
