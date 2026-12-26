"""Portable Lensfun calibration snapshots and independent manual correction.

Maps corrected edge coordinates to original source coordinates; native sampling
uses this same map after inverse Warp/Straighten, in one RGB16 resampling pass.
Catalog matching, focal/aperture interpolation, crop-factor normalization,
vignetting, TCA and auto scale follow Lensfun 0.3.4 (lens.cpp, modifier.cpp,
mod-color.cpp, mod-subpix.cpp, mod-coord.cpp), as Darktable's lens module uses it.
"""
from dataclasses import dataclass
from functools import lru_cache
import json
import math
from pathlib import Path
import re


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _size(size):
    if (not isinstance(size, (tuple, list)) or len(size) != 2
            or any(type(v) is not int or not 2 <= v <= 32768 for v in size)):
        raise ValueError('Lens Correction requires supported source dimensions.')
    return tuple(size)


@dataclass(frozen=True)
class LensProfile:
    camera: str
    lens: str
    focal: float
    crop_factor: float
    aspect_ratio: float
    size: tuple[int, int]
    model: str
    coefficients: tuple[float, ...]
    source: str
    selection: str = 'metadata'
    geometry: str = 'full_sensor'
    # Optional since schema 16; None/() snapshots predate them and render unchanged.
    camera_crop: float | None = None  # None: the camera crop equals crop_factor
    aperture: float | None = None  # f-number and focus distance the vignetting was resolved at
    distance: float | None = None
    vignetting: tuple[float, float, float] | None = None  # resolved Lensfun pa k1, k2, k3
    tca: tuple[str, tuple[float, ...]] | None = None  # resolved poly3 (vr,vb,cr,cb,br,bb) or linear (kr,kb)
    calibrated_focals: tuple[float, ...] = ()  # distortion calibrations the coefficients were interpolated from

    def __post_init__(self):
        for name in ('camera', 'lens'):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip() or len(value) > 512:
                raise ValueError('Lens profile camera and lens must be nonempty text.')
        for name, maximum in (('focal', 10000), ('crop_factor', 100), ('aspect_ratio', 100)):
            value = getattr(self, name)
            if not _number(value) or not 0 < value <= maximum:
                raise ValueError('Lens profile focal length, crop factor and aspect ratio must be finite and positive.')
        object.__setattr__(self, 'size', _size(self.size))
        counts = {'none': 0, 'poly3': 1, 'poly5': 2, 'ptlens': 3}
        if not isinstance(self.model, str) or self.model not in counts:
            raise ValueError('Unsupported Lensfun distortion model.')
        if (not isinstance(self.coefficients, (tuple, list)) or len(self.coefficients) != counts[self.model]
                or any(not _number(v) or abs(v) > 10 for v in self.coefficients)):
            raise ValueError('Lens profile requires bounded finite coefficients for its model.')
        object.__setattr__(self, 'coefficients', tuple(float(v) for v in self.coefficients))
        if not isinstance(self.source, str) or not re.fullmatch(r'lensfun:[a-zA-Z0-9_-]+\.xml:[0-9a-f]{64}', self.source):
            raise ValueError('Lens profile requires Lensfun XML source and SHA-256 provenance.')
        if self.selection not in ('metadata', 'manual') or self.geometry not in ('full_sensor', 'center_crop'):
            raise ValueError('Lens profile selection or sensor geometry is unsupported.')
        # full_sensor follows Lensfun: the raster diagonal is the camera sensor diagonal, at any aspect.
        for name, maximum in (('camera_crop', 100), ('aperture', 1000), ('distance', 1e6)):
            value = getattr(self, name)
            if value is not None and (not _number(value) or not 0 < value <= maximum):
                raise ValueError('Lens profile camera crop, aperture and distance must be finite and positive.')
        if self.vignetting is not None:
            if (not isinstance(self.vignetting, (tuple, list)) or len(self.vignetting) != 3
                    or any(not _number(v) or abs(v) > 10 for v in self.vignetting)):
                raise ValueError('Lens profile vignetting requires three bounded finite coefficients.')
            object.__setattr__(self, 'vignetting', tuple(float(v) for v in self.vignetting))
        if self.tca is not None:
            if not isinstance(self.tca, (tuple, list)) or len(self.tca) != 2 or self.tca[0] not in ('poly3', 'linear'):
                raise ValueError('Unsupported Lensfun TCA model.')
            model, values = self.tca
            if (not isinstance(values, (tuple, list)) or len(values) != {'poly3': 6, 'linear': 2}[model]
                    or any(not _number(v) or abs(v) > 10 for v in values) or not all(.5 < v < 2 for v in values[:2])):
                raise ValueError('Lens profile TCA requires bounded finite coefficients for its model.')
            object.__setattr__(self, 'tca', (model, tuple(float(v) for v in values)))
        if (not isinstance(self.calibrated_focals, (tuple, list)) or len(self.calibrated_focals) > 4
                or any(not _number(v) or not 0 < v <= 10000 for v in self.calibrated_focals)):
            raise ValueError('Lens profile calibrated focal lengths must be up to four positive numbers.')
        object.__setattr__(self, 'calibrated_focals', tuple(float(v) for v in self.calibrated_focals))

    @property
    def label(self):
        return f'{self.lens} · {self.focal:g} mm'


def normalize_lens(settings):
    if type(settings.lens_manual_enabled) is not bool:
        raise ValueError('Manual lens distortion enabled must be true or false.')
    amount = settings.lens_manual_amount
    if not _number(amount) or not -.25 <= amount <= .25:
        raise ValueError('Manual lens distortion must be a finite number between -0.25 and 0.25.')
    for name in ('lens_vignetting_enabled', 'lens_tca_enabled', 'lens_auto_scale'):
        if type(getattr(settings, name, False)) is not bool:
            raise ValueError('Lens vignetting, TCA and auto scale switches must be true or false.')
    for name in ('lens_distortion_strength', 'lens_vignetting_strength', 'lens_tca_strength'):
        value = getattr(settings, name, 1.)
        if not _number(value) or not 0 <= value <= 2:
            raise ValueError('Lens correction strengths must be finite numbers between 0 and 2.')
    profile = settings.lens_profile
    if profile is None or isinstance(profile, LensProfile):
        return profile
    fields = set(LensProfile.__dataclass_fields__)
    required = {'camera', 'lens', 'focal', 'crop_factor', 'aspect_ratio', 'size', 'model', 'coefficients', 'source'}
    if not isinstance(profile, dict) or not required <= set(profile) <= fields:
        raise ValueError('Lens profile must be a complete calibrated snapshot or null.')
    return LensProfile(**profile)


@lru_cache(maxsize=1)
def _database():
    return json.loads((Path(__file__).parent / 'data/lensfun/distortion.json').read_text(encoding='utf-8'))


def _identity(metadata):
    maker, model = metadata.get('camera_make'), metadata.get('camera_model')
    lens, focal = metadata.get('lens'), metadata.get('focal_length_mm')
    if not all(isinstance(s, str) and s.strip() for s in (maker, model, lens)) or not _number(focal) or focal <= 0:
        return None
    return maker.strip(), model.strip(), lens.strip(), focal


def camera_choices():
    """Catalog camera identities and crop factors for explicit profile browsing."""
    try:
        return tuple(sorted(_database()['cameras'], key=lambda c: (c['maker'], c['model'])))
    except (OSError, ValueError):
        return ()


def _crop_score(camera_crop, lens_crop):
    """_lf_lens_compare_score: a calibration from a smaller-crop (larger) sensor is usable."""
    if camera_crop < lens_crop*.96:
        return 0
    for ratio, score in ((1.41, 2), (1.31, 4), (1.21, 6), (1.11, 8), (1.01, 10), (1., 5)):
        if camera_crop >= lens_crop*ratio:
            return score
    return 3


def _score(camera, entry, db):
    """Lensfun FindLenses crop and mount score; 0 is incompatible."""
    if camera['mount'] in entry['mounts']:
        mount = 10
    elif any(m in entry['mounts'] for m in db.get('mounts', {}).get(camera['mount'], ())):
        mount = 9
    else:
        return 0
    crop = _crop_score(camera['crop'], entry['crop'])
    return crop and crop+mount


def camera_lenses(camera):
    """Mount/crop-compatible catalog names (Lensfun FindLenses rules)."""
    try:
        db = _database()
        return tuple(sorted({entry['model'] for entry in db['lenses'] if _score(camera, entry, db)}))
    except (OSError, ValueError):
        return ()


def _lens_key(name):
    text = name.casefold().strip()
    text = re.sub(r'\b(?:mega|power)\s+ois\b', '', text)
    text = re.sub(r'(?<=\d)\s*mm\b', '', text).replace('/', '')
    return re.sub(r'\s+', '', text)


def matched_lens_name(camera, name):
    """Resolve only unique spelling/unit aliases, preserving model-generation tokens."""
    if not isinstance(name,str): return None
    names = camera_lenses(camera)
    if name in names: return name
    matches = [candidate for candidate in names if _lens_key(candidate) == _lens_key(name)]
    return matches[0] if len(matches) == 1 else None


def _hermite(y1, y2, y3, y4, t):
    """auxfun.cpp _lf_interpolate; a missing outer neighbour uses the secant."""
    tg2 = y3-y2 if y1 is None else (y3-y1)*.5
    tg3 = y3-y2 if y4 is None else (y4-y2)*.5
    t2 = t*t; t3 = t2*t
    return (2*t3-3*t2+1)*y2+(t3-2*t2+t)*tg2+(-2*t3+3*t2)*y3+(t3-t2)*tg3


def _focal_spline(entries, focal, unscaled):
    """lfLens::InterpolateDistortion/InterpolateTCA for the first model in calibration order.

    A later calibration at the same focal replaces an earlier one in place. Terms
    from index ``unscaled`` on are interpolated as term*focal. Outside the
    calibrated range Lensfun returns the nearest calibration unchanged.
    Returns (model, coefficients, calibrated focals used) or None.
    """
    merged = {}
    for entry in entries:
        merged[entry['focal']] = entry
    entries = [e for e in merged.values()]
    if not entries:
        return None
    model = entries[0]['model']
    entries = [e for e in entries if e['model'] == model]
    for entry in entries:
        if entry['focal'] == focal:
            return model, tuple(entry['coefficients']), (entry['focal'],)
    above = sorted((e for e in entries if e['focal'] > focal), key=lambda e: e['focal'])[:2]
    below = sorted((e for e in entries if e['focal'] < focal), key=lambda e: -e['focal'])[:2]
    if not above or not below:
        nearest = (above or below)[0]
        return model, tuple(nearest['coefficients']), (nearest['focal'],)
    s0, s1, s2, s3 = (above[1] if len(above) > 1 else None), above[0], below[0], (below[1] if len(below) > 1 else None)
    t = (focal-s1['focal'])/(s2['focal']-s1['focal'])
    coefficients = []
    for i in range(len(s1['coefficients'])):
        def term(e, target):
            return None if e is None else e['coefficients'][i]*(1. if i < unscaled else target)
        coefficients.append(_hermite(term(s0, s0 and s0['focal']), term(s1, s1['focal']), term(s2, s2['focal']),
                                     term(s3, s3 and s3['focal']), t)/(1. if i < unscaled else focal))
    used = tuple(sorted(e['focal'] for e in (s0, s1, s2, s3) if e))
    return model, tuple(coefficients), used


def _vignetting(entry, focal, aperture, distance):
    """lfLens::InterpolateVignetting: inverse-distance weighting (power 3.5) over focal/aperture/distance."""
    rows = {}
    for row in entry.get('vignetting', ()):
        rows[tuple(row[:3])] = row
    if not rows or not aperture:
        return None
    low, high = entry['focal_range']
    span = high-low
    total, terms, smallest = 0., [0., 0., 0.], math.inf
    for f, a, d, *k in rows.values():
        f1, f2 = focal-low, f-low
        if span:
            f1, f2 = f1/span, f2/span
        separation = math.sqrt((f2-f1)**2+(4/a-4/aperture)**2+(.1/d-.1/distance)**2)
        if separation < .0001:
            return tuple(k)
        smallest = min(smallest, separation)
        weight = abs(1/separation**3.5)
        terms = [t+weight*v for t, v in zip(terms, k)]
        total += weight
    if smallest > 1 or not total:
        return None
    return tuple(t/total for t in terms)


def _aperture(metadata):
    value = metadata.get('aperture')
    if isinstance(value, str):
        try:
            value = float(value.strip().removeprefix('f/'))
        except ValueError:
            return None
    return float(value) if _number(value) and 0 < value <= 1000 else None


def _catalog_profile(camera, entry, focal, size, selection, geometry, aperture, distance):
    """Resolve one catalog lens group into a deterministic snapshot, or None without data."""
    distortion = _focal_spline(entry['calibrations'], focal, 0)
    tca = _focal_spline(entry.get('tca', ()), focal, 2)
    vignetting = _vignetting(entry, focal, aperture, distance)
    if not (distortion or tca or vignetting):
        return None
    model, coefficients, focals = distortion or ('none', (), ())
    return LensProfile(f"{camera['maker']} {camera['model']}", entry['model'], focal, entry['crop'], entry['aspect'],
                       size, model, coefficients, entry['source'], selection, geometry, camera['crop'],
                       aperture if vignetting else None, distance if vignetting else None, vignetting,
                       tca and tca[:2], focals)


def _scored_choices(metadata, size):
    identity = _identity(metadata)
    if identity is None:
        return ()
    size = _size(size)
    maker, model, lens, focal = identity
    try:
        db = _database()
    except (OSError, ValueError):
        return ()
    aperture = _aperture(metadata)
    cameras = [c for c in db['cameras'] if (c['maker'].casefold(), c['model'].casefold()) == (maker.casefold(), model.casefold())]
    choices = []
    for camera in cameras:
        matched = matched_lens_name(camera, lens)
        for entry in db['lenses']:
            score = entry['model'] == matched and _score(camera, entry, db)
            if not score:
                continue
            profile = _catalog_profile(camera, entry, focal, size, 'metadata', 'full_sensor', aperture, 1000.)
            # Offer only stable distortion maps, not coefficients rejected at apply time.
            try:
                if profile is None:
                    continue
                _compile(size, profile, 0.)
            except ValueError:
                continue
            if all(profile != p for _, p in choices):
                choices.append((score, profile))
    return tuple(sorted(choices, key=lambda c: -c[0]))


def lens_choices(metadata, size):
    """Metadata camera/lens matches, best Lensfun score first, interpolated at the recorded focal."""
    return tuple(profile for _, profile in _scored_choices(metadata, size))


def detected_lens_profile(metadata, size):
    """The single best-scoring compatible profile for automatic use; None when absent or ambiguous."""
    choices = _scored_choices(metadata, size)
    best = [profile for score, profile in choices if score == choices[0][0]] if choices else []
    return best[0] if len(best) == 1 else None


def select_lens_profile(camera, lens, focal, size, *, manual=True, aperture=None, distance=1000.):
    """Create a portable catalog snapshot from an explicit camera/lens choice."""
    if type(manual) is not bool or not _number(focal) or not 0 < focal <= 10000:
        raise ValueError('Lens profile requires a positive focal length and explicit selection mode.')
    size = _size(size)
    selected = next((c for c in camera_choices() if f"{c['maker']} {c['model']}" == camera), None)
    if selected is None or lens not in camera_lenses(selected):
        raise ValueError('Choose a catalog camera and a compatible lens.')
    db = _database()
    aperture = _aperture({'aperture': aperture})
    entries = sorted((e for e in db['lenses'] if e['model'] == lens and _score(selected, e, db)),
                     key=lambda e: -_score(selected, e, db))
    for entry in entries:
        full = math.isclose(max(size)/min(size), entry['aspect'], abs_tol=1/min(size), rel_tol=0)
        # An explicit choice keeps the calibrated sensor for a differently shaped raster;
        # metadata selection follows Lensfun's raster-diagonal normalization.
        profile = _catalog_profile(selected, entry, float(focal), size, 'manual' if manual else 'metadata',
                                   'full_sensor' if full or not manual else 'center_crop', aperture, distance)
        if profile is not None:
            _compile(size, profile, 0.)
            return profile
    raise ValueError('No calibration data for this lens; choose another lens or manual distortion.')


def lens_unavailable_reason(metadata, size):
    if _identity(metadata) is None:
        return 'Camera, lens model and numeric focal length metadata are required for calibrated profiles.'
    try:
        _database()
    except (OSError, ValueError):
        return 'The bundled calibration catalog is unavailable; manual correction remains available.'
    if lens_choices(metadata, size):
        return ''
    return 'No compatible rectilinear calibration for this camera and lens; manual correction is available.'


def _interval(coefficients, lo, hi):
    low = high = 0.
    for coefficient in reversed(coefficients):
        products = (low*lo, low*hi, high*lo, high*hi)
        low, high = min(products)+coefficient, max(products)+coefficient
    return low, high


@lru_cache(maxsize=256)  # Independent of the selected crop, tick and display scale.
def _stage_bound(stage, radius):
    """Conservative interval bounds of tangential/radial eigenvalues everywhere."""
    coefficients = stage[3:]
    derivative = tuple((i+1)*c for i, c in enumerate(coefficients))
    upper = 0.
    for i in range(64):
        lo, hi = radius*i/64, radius*(i+1)/64
        for polynomial in (coefficients, derivative):
            lower, maximum = _interval(polynomial, lo, hi)
            if not math.isfinite(lower) or lower <= .05 or not math.isfinite(maximum):
                raise ValueError('Lens distortion folds or exceeds the stable radial correction domain.')
            upper = max(upper, maximum)
    return upper


@dataclass(frozen=True)
class LensField:
    size: tuple[int, int]
    stages: tuple[tuple[float, ...], ...]
    jacobian_bound: float
    vignetting: tuple[float, ...] | None = None  # (cx, cy, norm, k1, k2, k3, strength), source pixels
    tca: tuple[float, ...] | None = None  # (cx, cy, norm, vr, cr, br, vb, cb, bb) about the green sample

    @property
    def active(self):
        return bool(self.stages)

    def evaluate(self, x, y):
        if not _number(x) or not _number(y):
            raise ValueError('Lens evaluation requires finite coordinates.')
        j00, j01, j10, j11 = 1., 0., 0., 1.
        for cx, cy, scale, *coefficients in self.stages:
            dx, dy = x-cx, y-cy
            distance = math.hypot(dx, dy)
            r = scale*distance
            f = sum(c*r**i for i,c in enumerate(coefficients))
            derivative = sum(i*c*r**(i-1) for i,c in enumerate(coefficients) if i)
            radial = f+r*derivative
            if not math.isfinite(f) or not math.isfinite(radial) or min(f, radial) <= .05:
                raise ValueError('Lens evaluation lies outside the stable correction domain.')
            factor = derivative*scale/distance if distance else 0.
            a, b, d = f+factor*dx*dx, factor*dx*dy, f+factor*dy*dy
            j00, j01, j10, j11 = a*j00+b*j10, a*j01+b*j11, b*j00+d*j10, b*j01+d*j11
            x, y = cx+dx*f, cy+dy*f
        return x, y, j00, j01, j10, j11

    def map_point(self, x, y):
        return self.evaluate(x, y)[:2]


def _radius(stages, radius):
    """Composite radial map about the shared raster center; None where unstable."""
    for _, _, scale, *coefficients in stages:
        f = sum(c*(scale*radius)**i for i, c in enumerate(coefficients))
        if not math.isfinite(f) or f <= .05:
            return None
        radius *= f
    return radius


def _auto_scale(size, stages):
    """lfModifier::GetAutoScale over every border direction, not only its 8 probes.

    Output pixel centres must map within the source pixel-centre rectangle. All
    stages are radial about the raster center, so a direction at border radius R
    needs scale >= R/g⁻¹(R); R spans [half short side, half diagonal].
    """
    width, height = size
    def inverse(target):
        low, high = 0., target
        while (_radius(stages, high) or math.inf) < target:
            high *= 2
            if high > 64*target:
                raise ValueError('Lens auto scale cannot keep the image inside the source.')
        for _ in range(60):
            middle = (low+high)/2
            value = _radius(stages, middle)
            if value is None or value >= target:
                high = middle
            else:
                low = middle
        return high
    first, last = inverse(min(width-1, height-1)/2), inverse(math.hypot(width-1, height-1)/2)
    ratio = lambda q: (_radius(stages, q) or math.inf)/q
    samples = [first+(last-first)*i/256 for i in range(257)]
    best = max(range(257), key=lambda i: ratio(samples[i]))
    low, high = samples[max(best-1, 0)], samples[min(best+1, 256)]
    for _ in range(40):  # golden-section refinement of the interior maximum
        a, b = high-(high-low)*.618, low+(high-low)*.618
        low, high = (low, b) if ratio(a) > ratio(b) else (a, high)
    return max(ratio(samples[best]), ratio((low+high)/2))


def _profile_norm(size, profile):
    """Lensfun NormScale in edge-coordinate pixels, including the calibration/camera crop ratio."""
    full_width, full_height = size[0]-1, size[1]-1
    if profile.geometry == 'center_crop':
        # Expand the missing sensor extent; never stretch the cropped image.
        long, short = max(full_width,full_height), min(full_width,full_height)
        full_width = max(long, short*profile.aspect_ratio)
        full_height = max(short, long/profile.aspect_ratio)
    ratio = profile.crop_factor/(profile.camera_crop or profile.crop_factor)
    return 2*math.sqrt(profile.aspect_ratio**2+1)/math.hypot(full_width,full_height)*ratio


@lru_cache(maxsize=64)  # every RenderSettings validation reruns this; scrubbing builds settings dozens of times a step
def _check_color_corrections(size, vignetting, tca):
    """Reject what the native worker would reject (renderer.cpp LensVignetting/LensTCA), before any render."""
    width, height = size
    for name, values in (('Vignetting', vignetting), ('Colour fringing', tca)):
        if values is None:
            continue
        cx, cy, norm = values[:3]
        corner = math.hypot(max(cx, width - cx), max(cy, height - cy)) * norm
        for index in range(257):
            r = corner * index / 256
            if name == 'Vignetting':
                k1, k2, k3 = values[3:6]
                if not 1 + k1*r**2 + k2*r**4 + k3*r**6 > 0:
                    raise ValueError('Vignetting correction is unstable for this image; lower its strength or turn it off.')
            else:
                for v, c, b in (values[3:6], values[6:9]):
                    if not (.5 <= v + c*r + b*r*r <= 2 and v + 2*c*r + 3*b*r*r >= .5):
                        raise ValueError('Colour-fringing correction is unstable for this image; lower its strength or turn it off.')


def _compile(size, profile, amount, distance=None, settings=None):
    width, height = size
    option = lambda name, default: getattr(settings, name, default)
    stages = []
    if amount:
        stages.append((width/2,height/2,2/math.hypot(width,height),1.,0.,amount,0.,0.))
    vignetting = tca = None
    if profile:
        norm = _profile_norm(size, profile)
        values = profile.coefficients
        if profile.model == 'none':
            polynomial = (1.,0.,0.,0.,0.)
        elif profile.model == 'poly3':
            k, = values
            polynomial = (1-k,0.,k,0.,0.)
        elif profile.model == 'poly5':
            a,b = values
            polynomial = (1.,0.,a,0.,b)
        else:
            a,b,c = values
            polynomial = (1-a-b-c,c,b,a,0.)
        strength = option('lens_distortion_strength', 1.)
        if strength != 1:
            polynomial = tuple(strength*(c-i)+i for c, i in zip(polynomial, (1.,0.,0.,0.,0.)))
        if polynomial != (1.,0.,0.,0.,0.):
            stages.append((width/2,height/2,norm,*polynomial))
        strength = option('lens_vignetting_strength', 1.)
        if profile.vignetting and option('lens_vignetting_enabled', True) and strength:
            # mod-color.cpp: vignetting radius is 1 at the calibration sensor's corner.
            vignetting = (width/2, height/2, norm/math.sqrt(profile.aspect_ratio**2+1), *profile.vignetting, float(strength))
        strength = option('lens_tca_strength', 1.)
        if profile.tca and option('lens_tca_enabled', True) and strength:
            model, terms = profile.tca
            vr, vb, cr, cb, br, bb = terms if model == 'poly3' else (*terms, 0., 0., 0., 0.)
            tca = (width/2, height/2, norm, 1+strength*(vr-1), strength*cr, strength*br,
                   1+strength*(vb-1), strength*cb, strength*bb)
    _check_color_corrections(tuple(size), vignetting, tca)
    if option('lens_auto_scale', False):
        # mod-coord.cpp: a 1/1000 margin, and another for subpixel (TCA) shifts.
        scale = (_auto_scale(size, stages)*1.001 if stages else 1.)*(1.001 if tca else 1.)
        if scale != 1:
            if not stages:
                stages.append((width/2,height/2,2/math.hypot(width,height),1.,0.,0.,0.,0.))
            cx, cy, norm, *coefficients = stages[0]
            stages[0] = (cx, cy, norm, *(c/scale**(i+1) for i, c in enumerate(coefficients)))
    if distance is None:
        distance = math.hypot(width,height)/2
    bound = 1.
    for stage in stages:
        stage_bound = _stage_bound(stage, stage[2]*distance)
        bound *= stage_bound
        distance *= stage_bound
    if bound > 16:
        raise ValueError('Lens distortion exceeds the bounded sampling footprint.')
    return LensField(tuple(size), tuple(stages), bound, vignetting, tca)


def compile_lens(settings, size, metadata=None):
    profile = normalize_lens(settings)
    size = _size(size)
    if profile:
        if profile.size != size:
            raise ValueError('Selected lens profile does not match this source raster size.')
        if metadata is not None and profile.selection == 'metadata':
            identity = _identity(metadata)
            if identity is None:
                raise ValueError('Selected lens profile requires camera, lens and focal length source metadata.')
            maker,model,lens,focal = identity
            if (f'{maker} {model}'.casefold() != profile.camera.casefold() or _lens_key(lens) != _lens_key(profile.lens)
                    or not math.isclose(focal,profile.focal,rel_tol=0,abs_tol=1e-9)):
                raise ValueError('Selected lens profile is incompatible with this source camera, lens or focal length.')
        frame_aperture = _aperture(metadata) if metadata is not None else None
        if (profile.vignetting and profile.aperture and frame_aperture
                and getattr(settings, 'lens_vignetting_enabled', True) and getattr(settings, 'lens_vignetting_strength', 1.)
                and not math.isclose(frame_aperture, profile.aperture, rel_tol=1e-3)):
            # Vignetting depends on the f-number; a mismatched calibration would brighten corners wrongly.
            raise ValueError(f'Vignetting was resolved for f/{profile.aperture:g} but this photo was taken at f/{frame_aperture:g}. '
                             'Turn off Vignetting or apply the profile again.')
    distance = None
    if ((getattr(settings, 'straighten_enabled', False) or getattr(settings, 'transform_enabled', False))
            and (profile or (settings.lens_manual_enabled and settings.lens_manual_amount))):
        from .straighten import inverse_matrix
        from .transform import geometry_matrix
        matrix = inverse_matrix(geometry_matrix(settings, size))
        width, height = size
        distances = []
        from .pan_zoom import pan_zoom_domain
        ox,oy,cw,ch = pan_zoom_domain(settings,size)
        for x,y in ((ox,oy),(ox+cw,oy),(ox+cw,oy+ch),(ox,oy+ch)):
            denominator = matrix[6]*x+matrix[7]*y+matrix[8]
            px = (matrix[0]*x+matrix[1]*y+matrix[2])/denominator
            py = (matrix[3]*x+matrix[4]*y+matrix[5])/denominator
            distances.append(math.hypot(px-width/2,py-height/2))
        distance = max(distances)
    return _compile(size, profile, settings.lens_manual_amount if settings.lens_manual_enabled else 0., distance, settings)


def validate_lens(settings, size=None, metadata=None):
    profile = normalize_lens(settings)
    if size is not None:
        compile_lens(settings,size,metadata)
    elif profile:
        # Snapshot carries enough dimensions to reject folds even while offline.
        _compile(profile.size,profile,settings.lens_manual_amount if settings.lens_manual_enabled else 0.,settings=settings)
