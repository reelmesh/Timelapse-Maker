"""Opt-in LibRaw comparison for a guarded, read-only qualification session.

Run as a module (see docs/plan/PHOTO_QUALIFICATION.md). No camera admission or
RAW import in the application follows from this benchmark.
"""
import argparse
from concurrent.futures import CancelledError
from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import resource
import stat
from statistics import pstdev

from timelapse_maker import resources
from timelapse_maker.metadata import inspect_file
from timelapse_maker.ramp import settings_ev


TIFF_ROUTE = 'Develop a numbered 16-bit RGB TIFF sequence with fixed settings and import the TIFFs.'
MAX_FILE = 256 * resources.MIB
MAX_PIXELS = 24_000_000
MAX_FRAMES = 2000


@dataclass(frozen=True)
class Camera:
    make: str
    model: str
    compression: int
    white_balance: tuple[float, float, float, float]
    neutral_patch: tuple[int, int, int, int]

    def __post_init__(self):
        if (not all(isinstance(s, str) and s.strip() and s.isprintable() for s in (self.make, self.model))
                or type(self.compression) is not int or not 1 <= self.compression <= 65535):
            raise ValueError('Specify a camera and sensor compression code. ' + TIFF_ROUTE)
        if (len(self.white_balance) != 4 or
                any(type(v) not in (int, float) or not .01 <= v <= 32 for v in self.white_balance)):
            raise ValueError('Specify fixed RGBG white balance coefficients.')
        box = self.neutral_patch
        if (len(box) != 4 or any(type(v) is not int for v in box) or min(box[:2]) < 0 or min(box[2:]) < 2):
            raise ValueError('Select a fixed neutral patch in source pixels.')


def development(camera, rawpy):
    return dict(demosaic_algorithm=rawpy.DemosaicAlgorithm.AHD, half_size=False, user_flip=0,
                use_camera_wb=False, use_auto_wb=False, user_wb=list(camera.white_balance),
                output_color=rawpy.ColorSpace.sRGB, output_bps=16, gamma=(2.4, 12.92),
                no_auto_bright=True, adjust_maximum_thr=0., bright=1., exp_shift=1.,
                highlight_mode=rawpy.HighlightMode.Clip)


def _stamp(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_FILE:
        raise ValueError('Use regular photos of at most 256 MiB each.')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _identity(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _guard(pixels):
    memory = resources.read_memory()
    budget = resources.budgets(memory)
    estimated = 96 * pixels + 192 * resources.MIB
    worker = int(os.environ.get('TIMELAPSE_MEMORY_MIB', budget.worker_mib)) * resources.MIB
    if (pixels > MAX_PIXELS or resources.under_pressure(memory) or not resources.admit(memory, estimated, budget)
            or estimated > min(budget.ceiling, worker)):
        raise ValueError('RAW experiment exceeds the current memory or pressure limit. ' + TIFF_ROUTE)


def _capture(path, camera, tifffile):
    info = inspect_file(path)
    with tifffile.TiffFile(path) as file:
        page = file.pages[0]
        # Restrict the trial to a single, identified CFA plane. A preview's JPEG
        # compression and dimensions cannot certify the underlying sensor data.
        candidates = [page, *(page.pages or ())]
        planes = [p for p in candidates if int(p.photometric) == 32803]
        if (len(planes) != 1 or info.get('camera_make') != camera.make or info.get('camera_model') != camera.model
                or int(planes[0].compression) != camera.compression or planes[0].dtype.kind != 'u'
                or not 9 <= planes[0].bitspersample <= 16):
            raise ValueError('Camera or sensor compression does not match the trial. ' + TIFF_ROUTE)
        width, height = planes[0].imagewidth, planes[0].imagelength
        _guard(width * height)
    metadata = {k: info[k] for k in ('iso', 'exposure_time', 'aperture', 'captured_at') if k in info}
    return (width, height, info.get('orientation')), dict(metadata, settings_ev=settings_ev(metadata))


def _sample(rgb, camera, np):
    x, y, w, h = camera.neutral_patch
    if x + w > rgb.shape[1] or y + h > rgb.shape[0]:
        raise ValueError('The selected neutral patch extends beyond the developed image.')
    neutral = rgb[y:y+h:max(1, h//128), x:x+w:max(1, w//128)].astype(np.float64) / 65535
    linear = np.where(neutral <= .04045, neutral / 12.92, ((neutral + .055) / 1.055)**2.4)
    patch = linear.mean(axis=(0, 1))
    level = float(patch @ (.2126, .7152, .0722))
    if level <= 1e-5 or np.max(neutral) >= .995:
        raise ValueError('Choose a neutral patch above black and below clipping.')
    sample = rgb[::max(1, rgb.shape[0]//256), ::max(1, rgb.shape[1]//256)].astype(np.int32)
    return sample, dict(neutral_rgb=patch.tolist(), brightness_ev=math.log2(level),
                        peak=int(sample.max()), fraction_white=float((sample >= 65535).mean()))


def _frame(raw, tiff, camera, np, rawpy, tifffile):
    geometry, capture = _capture(raw, camera, tifffile)
    with rawpy.imread(str(raw)) as file:
        if (file.raw_pattern is None or file.raw_pattern.shape != (2, 2) or
                file.raw_image_visible.dtype != np.uint16 or file.num_colors != 3):
            raise ValueError('The pilot requires one three-colour Bayer plane. ' + TIFF_ROUTE)
        matrix = file.rgb_xyz_matrix.tolist()
        sensor = dict(geometry=geometry, black=list(map(int, file.black_level_per_channel)),
                      white=int(file.white_level), matrix=matrix, pattern=file.raw_pattern.tolist())
        rgb = file.postprocess(**development(camera, rawpy))
        if rgb.dtype != np.uint16 or rgb.ndim != 3 or rgb.shape[2] != 3:
            raise ValueError('LibRaw did not return 16-bit RGB. ' + TIFF_ROUTE)
        shape = rgb.shape
        source, developed = _sample(rgb, camera, np)
        del rgb
    with tifffile.TiffFile(tiff) as file:
        page = file.pages[0]
        if (len(file.pages) != 1 or page.shape != shape or page.dtype != np.dtype('uint16')
                or int(page.photometric) != 2 or page.extrasamples or 34675 in page.tags
                or 274 in page.tags and page.tags[274].value != 1):
            raise ValueError('Use matching single-page 16-bit RGB TIFFs in stored orientation and untagged sRGB.')
        comparison, reference = _sample(page.asarray(maxworkers=1), camera, np)
    delta = np.abs(source - comparison)
    return sensor, dict(dimensions=(shape[1], shape[0]), capture=capture, developed=developed,
                        reference=reference, mean_code_error=float(delta.mean()), maximum_code_error=int(delta.max()))


def _number(path):
    match = re.search(r'(\d+)$', path.stem)
    if not match:
        raise ValueError('Use matching numbered original and developed files.')
    return int(match[1])


def compare(raw_paths, tiff_paths, camera, cancelled=lambda: False):
    if not 2 <= len(raw_paths) <= MAX_FRAMES or len(raw_paths) != len(tiff_paths):
        raise ValueError('Select 2–2,000 matching numbered pairs.')
    if cancelled():
        raise CancelledError()
    try:
        import numpy as np
        import rawpy
        import tifffile
    except ImportError as error:
        raise ValueError('The optional LibRaw trial needs rawpy, tifffile and NumPy. ' + TIFF_ROUTE) from error
    settings = development(camera, rawpy)
    recipe = dict(camera=asdict(camera), rawpy=rawpy.__version__, libraw=tuple(rawpy.libraw_version),
                  settings={k: getattr(v, 'name', v) for k, v in settings.items()})
    frames, sensor, first = [], None, _number(Path(raw_paths[0]))
    for i, (raw, tiff) in enumerate(zip(raw_paths, tiff_paths), first):
        if cancelled():
            raise CancelledError()
        raw, tiff = Path(raw), Path(tiff)
        if _number(raw) != i or _number(tiff) != i or tiff.suffix.lower() not in ('.tif', '.tiff'):
            raise ValueError('Use contiguous, matching RAW and TIFF numbers.')
        stamps = _stamp(raw), _stamp(tiff)
        data, row = _frame(raw, tiff, camera, np, rawpy, tifffile)
        if sensor is None:
            sensor = data
        if data != sensor or frames and row['dimensions'] != frames[0]['dimensions']:
            raise ValueError('Geometry, black level, sensor encoding or colour transform changed. ' + TIFF_ROUTE)
        if stamps != (_stamp(raw), _stamp(tiff)):
            raise ValueError('A source changed during the comparison.')
        frames.append(dict(index=i, identity=_identity([recipe, data, stamps]), **row))
    if cancelled():
        raise CancelledError()
    flicker = {kind: pstdev(row[kind]['brightness_ev'] for row in frames) for kind in ('developed', 'reference')}
    return dict(qualified=False, recipe=recipe, sensor=sensor, frames=frames, fixed_patch_std_ev=flicker,
                process_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('make', 'model'):
        parser.add_argument('--' + key, required=True)
    parser.add_argument('--compression', type=int, required=True)
    parser.add_argument('--white-balance', nargs=4, type=float, required=True)
    parser.add_argument('--neutral-patch', nargs=4, type=int, required=True)
    parser.add_argument('--raw', nargs='+', type=Path, required=True)
    parser.add_argument('--tiff', nargs='+', type=Path, required=True)
    args = parser.parse_args()
    camera = Camera(args.make, args.model, args.compression, tuple(args.white_balance), tuple(args.neutral_patch))
    print(json.dumps(compare(args.raw, args.tiff, camera), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
