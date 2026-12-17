"""Lensfun 0.3.4 parity for interpolation, crop/aspect normalization, vignetting, TCA and auto scale.

Runs only with PTM_LENSFUN_LIBRARY (a read-only liblensfun 0.3.4, set by the
guarded runner). Pure ctypes calls; no native renderer, media or display.
"""
import ctypes
import json
import math
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from timelapse_maker.engine import RenderSettings
from timelapse_maker.lens import (_auto_scale, _catalog_profile, _database, _focal_spline, _vignetting,
                                  compile_lens)

pytestmark = pytest.mark.skipif(not os.environ.get('PTM_LENSFUN_LIBRARY'),
                                reason='optional read-only Lensfun 0.3.4 reference')
ROOT = Path(__file__).resolve().parents[1]
# lensfun.h 0.3.4 enums.
TCA, VIGNETTING, DISTORTION, F32, RECTILINEAR, INTENSITY = 1, 2, 8, 3, 1, 3
f, i, ptr = ctypes.c_float, ctypes.c_int, ctypes.c_void_p


class Distortion(ctypes.Structure):
    _fields_ = [('model', i), ('focal', f), ('terms', f*3)]


class Tca(ctypes.Structure):
    _fields_ = [('model', i), ('focal', f), ('terms', f*6)]


class Vignetting(ctypes.Structure):
    _fields_ = [('model', i), ('focal', f), ('aperture', f), ('distance', f), ('terms', f*3)]


class LensHead(ctypes.Structure):
    _fields_ = [('maker', ctypes.c_char_p), ('model', ctypes.c_char_p),
                ('min_focal', f), ('max_focal', f), ('min_aperture', f), ('max_aperture', f)]


@pytest.fixture(scope='module')
def lf():
    lib = ctypes.CDLL(os.environ['PTM_LENSFUN_LIBRARY'])
    for name, args, result in (
            ('lf_db_new', [], ptr), ('lf_db_destroy', [ptr], None),
            ('lf_db_load_data', [ptr, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t], i),
            ('lf_db_get_lenses', [ptr], ctypes.POINTER(ptr)),
            ('lf_lens_interpolate_distortion', [ptr, f, ctypes.POINTER(Distortion)], i),
            ('lf_lens_interpolate_tca', [ptr, f, ctypes.POINTER(Tca)], i),
            ('lf_lens_interpolate_vignetting', [ptr, f, f, f, ctypes.POINTER(Vignetting)], i),
            ('lf_modifier_new', [ptr, f, i, i], ptr), ('lf_modifier_destroy', [ptr], None),
            ('lf_modifier_initialize', [ptr, ptr, i, f, f, f, f, i, i, i], i),
            ('lf_modifier_get_auto_scale', [ptr, i], f),
            ('lf_modifier_apply_subpixel_geometry_distortion', [ptr, f, f, i, i, ctypes.POINTER(f)], i),
            ('lf_modifier_apply_color_modification', [ptr, ptr, f, f, i, i, i, i], i)):
        function = getattr(lib, name); function.argtypes = args; function.restype = result
    return lib


class Single:
    """One original <lens> element loaded alone into a fresh Lensfun database."""
    def __init__(self, lib, element):
        self.lib, self.db = lib, lib.lf_db_new()
        data = b'<lensdatabase version="1">' + ET.tostring(element) + b'</lensdatabase>'
        assert lib.lf_db_load_data(self.db, b'one.xml', data, len(data)) == 0
        self.lens = lib.lf_db_get_lenses(self.db)[0]

    def close(self):
        self.lib.lf_db_destroy(self.db)


def catalog_pairs():
    """Each bundled lens group with the original XML element it was extracted from."""
    provenance = json.loads((ROOT/'timelapse_maker/data/lensfun/provenance.json').read_text())
    entries = iter(_database()['lenses'])
    entry = next(entries)
    for name in sorted(provenance['xml_sha256']):
        for element in ET.parse(ROOT/'packaging/lensfun-source/xml'/name).getroot().findall('lens'):
            model = next((m.text for m in element.findall('model') if 'lang' not in m.attrib), None)
            if entry and entry['source'].split(':')[1] == name and model == entry['model'] \
                    and (element.findtext('type') or 'rectilinear') == 'rectilinear' and element.find('center') is None:
                yield entry, element
                entry = next(entries, None)
    assert entry is None


WORST = {}


def close(a, b, rel=2e-4, absolute=2e-6):
    WORST['coefficient'] = max(WORST.get('coefficient', 0.), abs(a-b))
    return abs(a-b) <= absolute+rel*max(abs(a), abs(b))


def probe_focals(focals):
    focals = sorted(set(focals))
    middles = [(a+b)/2 for a, b in zip(focals, focals[1:])] + [a+(b-a)/3 for a, b in zip(focals, focals[1:])]
    return [focals[0]*.8, *focals, *middles, focals[-1]*1.25]


def test_interpolation_matches_lensfun_for_whole_catalog(lf):
    checked = {'distortion': 0, 'tca': 0, 'vignetting': 0, 'range': 0}
    for entry, element in catalog_pairs():
        single = Single(lf, element)
        try:
            if not single.lens:
                continue
            complete = len(entry['calibrations']) == len(element.findall('calibration/distortion'))
            for focal in probe_focals([c['focal'] for c in entry['calibrations']]) if complete and entry['calibrations'] else ():
                result = Distortion()
                ours = _focal_spline(entry['calibrations'], f(focal).value, 0)
                assert lf.lf_lens_interpolate_distortion(single.lens, focal, result)
                assert all(close(a, b) for a, b in zip(ours[1], result.terms)), (entry['model'], focal, ours, list(result.terms))
                checked['distortion'] += 1
            for focal in probe_focals([c['focal'] for c in entry.get('tca', ())]) if entry.get('tca') else ():
                result = Tca()
                ours = _focal_spline(entry['tca'], f(focal).value, 2)
                assert lf.lf_lens_interpolate_tca(single.lens, focal, result)
                assert all(close(a, b) for a, b in zip(ours[1], result.terms)), (entry['model'], focal, ours, list(result.terms))
                checked['tca'] += 1
            if entry.get('vignetting'):
                head = ctypes.cast(single.lens, ctypes.POINTER(LensHead)).contents
                assert (head.min_focal, head.max_focal) == pytest.approx(tuple(entry['focal_range']), rel=1e-6), entry['model']
                checked['range'] += 1
                rows = entry['vignetting']
                apertures = sorted({row[1] for row in rows})
                for focal in probe_focals([row[0] for row in rows])[:6]:
                    for aperture in {apertures[0], apertures[-1], (apertures[0]+apertures[-1])/2, 5.6}:
                        for distance in (1000., 10., 2.):
                            result = Vignetting()
                            ours = _vignetting(entry, focal, aperture, distance)  # doubles: DB rows are doubles too
                            found = lf.lf_lens_interpolate_vignetting(single.lens, focal, aperture, distance, result)
                            assert bool(found) == (ours is not None), (entry['model'], focal, aperture, distance)
                            if ours:
                                assert all(close(a, b, 1e-3, 1e-5) for a, b in zip(ours, result.terms)), (entry['model'], ours, list(result.terms))
                            checked['vignetting'] += 1
        finally:
            single.close()
    print('checked', checked, 'max abs coefficient difference', WORST)
    assert min(checked.values()) > 500, checked


def lens_with(model, crop):
    return next((e, el) for e, el in catalog_pairs() if e['model'] == model and e['crop'] == crop)


CASES = [
    # (lens model, lens crop, camera crop, raster, focal, aperture): interpolated focal, same crop, 4:3.
    ('Lumix G Vario 14-45mm f/3.5-5.6 Asph. Mega OIS', 2., 2., (4000, 3000), 20., 5.),
    # Same calibration on a smaller sensor with a 16:9 raster (Lensfun crop and diagonal rules).
    ('Lumix G Vario 14-45mm f/3.5-5.6 Asph. Mega OIS', 2., 2.7, (3840, 2160), 33.3, 4.),
    # Full-frame calibration on an APS-C portrait raster.
    ('FE 24-105mm f/4 G OSS', 1., 1.534, (4000, 6000), 45., 8.),
]


@pytest.mark.parametrize('model,lens_crop,camera_crop,size,focal,aperture', CASES)
def test_modifier_geometry_tca_vignetting_and_auto_scale_match_lensfun(lf, model, lens_crop, camera_crop, size, focal, aperture):
    entry, element = lens_with(model, lens_crop)
    camera = {'maker': 'Test', 'model': 'Camera', 'crop': camera_crop, 'mount': entry['mounts'][0]}
    profile = _catalog_profile(camera, entry, focal, size, 'metadata', 'full_sensor', aperture, 1000.)
    assert profile.vignetting and profile.tca and len(profile.calibrated_focals) > 1
    field = compile_lens(RenderSettings(lens_profile=profile), size)
    width, height = size
    single = Single(lf, element); modifier = None
    try:
        modifier = lf.lf_modifier_new(single.lens, camera_crop, width, height)
        assert lf.lf_modifier_initialize(modifier, single.lens, F32, focal, aperture, 1000., 1., RECTILINEAR,
                                         TCA | VIGNETTING | DISTORTION, 0) == TCA | VIGNETTING | DISTORTION
        cx, cy, norm, vr, cr, br, vb, cb, bb = field.tca
        worst = gain_error = 0.
        for x in (0, width//7, width//2, width-1):
            for y in (0, height//3, height-1):
                result = (f*6)()
                assert lf.lf_modifier_apply_subpixel_geometry_distortion(modifier, x, y, 1, 1, result)
                gx, gy = field.map_point(x+.5, y+.5)
                r = math.hypot(gx-cx, gy-cy)*norm
                red, blue = vr+cr*r+br*r*r, vb+cb*r+bb*r*r
                ours = (cx+(gx-cx)*red, cy+(gy-cy)*red, gx, gy, cx+(gx-cx)*blue, cy+(gy-cy)*blue)
                worst = max(worst, *(abs(a-(b+.5)) for a, b in zip(ours, result)))
                pixel = (f*1)(1.)
                assert lf.lf_modifier_apply_color_modification(modifier, ctypes.cast(pixel, ptr), x, y, 1, 1, INTENSITY, 4)
                vx, vy, vnorm, k1, k2, k3, strength = field.vignetting
                rv = math.hypot(x+.5-vx, y+.5-vy)*vnorm
                gain = (1/(1+k1*rv**2+k2*rv**4+k3*rv**6))**strength
                gain_error = max(gain_error, abs(gain-pixel[0])/pixel[0])
        print(model, camera_crop, size, 'max px', worst, 'max gain rel', gain_error,
              'auto scale', _auto_scale(size, field.stages)*1.001*1.001, lf.lf_modifier_get_auto_scale(modifier, 0))
        assert worst < .01, worst  # float32 Lensfun arithmetic at 6000 px
        assert gain_error < 1e-4, gain_error
        expected = lf.lf_modifier_get_auto_scale(modifier, 0)
        ours = _auto_scale(size, field.stages)*1.001*1.001
        assert ours == pytest.approx(expected, rel=2e-4)
    finally:
        if modifier: lf.lf_modifier_destroy(modifier)
        single.close()
