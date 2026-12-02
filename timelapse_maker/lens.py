"""Portable explicit Lensfun distortion snapshots and independent manual correction.

Maps corrected edge coordinates to original source coordinates; native sampling
uses this same map after inverse Warp/Straighten, in one RGB16 resampling pass.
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
        counts = {'poly3': 1, 'poly5': 2, 'ptlens': 3}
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
        if self.geometry == 'full_sensor' and not math.isclose(max(self.size)/min(self.size), self.aspect_ratio, rel_tol=0, abs_tol=1/min(self.size)):
            raise ValueError('Lens profile raster aspect does not match its calibration.')

    @property
    def label(self):
        return f'{self.lens} · {self.focal:g} mm'


def normalize_lens(settings):
    if type(settings.lens_manual_enabled) is not bool:
        raise ValueError('Manual lens distortion enabled must be true or false.')
    amount = settings.lens_manual_amount
    if not _number(amount) or not -.25 <= amount <= .25:
        raise ValueError('Manual lens distortion must be a finite number between -0.25 and 0.25.')
    profile = settings.lens_profile
    if profile is None or isinstance(profile, LensProfile):
        return profile
    fields = set(LensProfile.__dataclass_fields__)
    required = fields - {'selection', 'geometry'}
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


def camera_lenses(camera):
    """Mount/crop-compatible catalog names; selection still checks focal/aspect."""
    try:
        return tuple(sorted({entry['model'] for entry in _database()['lenses']
                             if camera['mount'] in entry['mounts']
                             and math.isclose(camera['crop'], entry['crop'], rel_tol=0, abs_tol=1e-9)}))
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

def lens_choices(metadata, size):
    """Exact metadata, focal, mount, crop and aspect matches; never auto-select."""
    identity = _identity(metadata)
    if identity is None:
        return ()
    size = _size(size)
    maker, model, lens, focal = identity
    try:
        db = _database()
    except (OSError, ValueError):
        return ()
    cameras = [c for c in db['cameras'] if (c['maker'].casefold(), c['model'].casefold()) == (maker.casefold(), model.casefold())]
    choices = []
    for camera in cameras:
        matched = matched_lens_name(camera,lens)
        for entry in db['lenses']:
            if (entry['model'] != matched or camera['mount'] not in entry['mounts']
                    or not math.isclose(camera['crop'], entry['crop'], rel_tol=0, abs_tol=1e-9)
                    or not math.isclose(max(size)/min(size), entry['aspect'], rel_tol=0, abs_tol=1/min(size))):
                continue
            for cal in entry['calibrations']:
                if not math.isclose(focal, cal['focal'], rel_tol=0, abs_tol=1e-9):
                    continue
                profile = LensProfile(f"{camera['maker']} {camera['model']}", matched, focal, entry['crop'], entry['aspect'],
                                      size, cal['model'], cal['coefficients'], entry['source'])
                # Offer only stable distortion maps, not coefficients rejected at apply time.
                try:
                    _compile(size, profile, 0.)
                except ValueError:
                    continue
                if profile not in choices:
                    choices.append(profile)
    return tuple(choices)



def select_lens_profile(camera, lens, focal, size, *, manual=True):
    """Create a portable catalog snapshot from an explicit camera/lens choice."""
    if type(manual) is not bool or not _number(focal) or not 0 < focal <= 10000:
        raise ValueError('Lens profile requires a positive focal length and explicit selection mode.')
    size = _size(size)
    selected = next((c for c in camera_choices() if f"{c['maker']} {c['model']}" == camera), None)
    if selected is None or lens not in camera_lenses(selected):
        raise ValueError('Choose a catalog camera and a compatible lens.')
    for entry in _database()['lenses']:
        if (entry['model'] != lens or selected['mount'] not in entry['mounts']
                or not math.isclose(selected['crop'], entry['crop'], abs_tol=1e-9, rel_tol=0)):
            continue
        for cal in entry['calibrations']:
            if not math.isclose(focal,cal['focal'],abs_tol=1e-9,rel_tol=0): continue
            full = math.isclose(max(size)/min(size),entry['aspect'],abs_tol=1/min(size),rel_tol=0)
            if not full and not manual:
                raise ValueError('This image aspect requires an explicit centered sensor-crop selection.')
            profile = LensProfile(camera,lens,focal,entry['crop'],entry['aspect'],size,
                cal['model'],cal['coefficients'],entry['source'],
                'manual' if manual else 'metadata','full_sensor' if full else 'center_crop')
            _compile(size,profile,0.)
            return profile
    raise ValueError('No calibrated distortion profile at this focal length; choose a calibrated focal length or manual distortion.')

def lens_unavailable_reason(metadata, size):
    if _identity(metadata) is None:
        return 'Camera, lens model and numeric focal length metadata are required for calibrated profiles.'
    try:
        _database()
    except (OSError, ValueError):
        return 'The bundled calibration catalog is unavailable; manual correction remains available.'
    if lens_choices(metadata, size):
        return ''
    return 'No exact compatible rectilinear calibration for this camera, lens, focal length and image aspect; manual correction is available.'


def _interval(coefficients, lo, hi):
    low = high = 0.
    for coefficient in reversed(coefficients):
        products = (low*lo, low*hi, high*lo, high*hi)
        low, high = min(products)+coefficient, max(products)+coefficient
    return low, high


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


def _compile(size, profile, amount, distance=None):
    width, height = size
    stages = []
    if amount:
        stages.append((width/2,height/2,2/math.hypot(width,height),1.,0.,amount,0.,0.))
    if profile:
        values = profile.coefficients
        if profile.model == 'poly3':
            k, = values
            polynomial = (1-k,0.,k,0.,0.)
        elif profile.model == 'poly5':
            a,b = values
            polynomial = (1.,0.,a,0.,b)
        else:
            a,b,c = values
            polynomial = (1-a-b-c,c,b,a,0.)
        if polynomial != (1.,0.,0.,0.,0.):
            full_width, full_height = width-1, height-1
            if profile.geometry == 'center_crop':
                # Expand the missing sensor extent; never stretch the cropped image.
                long, short = max(full_width,full_height), min(full_width,full_height)
                full_width = max(long, short*profile.aspect_ratio)
                full_height = max(short, long/profile.aspect_ratio)
            stages.append((width/2,height/2,2*math.sqrt(profile.aspect_ratio**2+1)/math.hypot(full_width,full_height),*polynomial))
    if distance is None:
        distance = math.hypot(width,height)/2
    bound = 1.
    for stage in stages:
        stage_bound = _stage_bound(stage, stage[2]*distance)
        bound *= stage_bound
        distance *= stage_bound
    if bound > 16:
        raise ValueError('Lens distortion exceeds the bounded sampling footprint.')
    return LensField(tuple(size), tuple(stages), bound)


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
    distance = None
    if getattr(settings, 'straighten_enabled', False) and (profile or (settings.lens_manual_enabled and settings.lens_manual_amount)):
        from .straighten import inverse_matrix, straighten_matrix
        matrix = inverse_matrix(straighten_matrix(settings, size))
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
    return _compile(size, profile, settings.lens_manual_amount if settings.lens_manual_enabled else 0., distance)


def validate_lens(settings, size=None, metadata=None):
    profile = normalize_lens(settings)
    if size is not None:
        compile_lens(settings,size,metadata)
    elif profile:
        # Snapshot carries enough dimensions to reject folds even while offline.
        _compile(profile.size,profile,settings.lens_manual_amount if settings.lens_manual_enabled else 0.)
