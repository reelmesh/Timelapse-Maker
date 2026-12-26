"""Fixed-reference, robust subject tracking. Worker matches stay separate from the derived placement."""
from array import array
from collections import deque
from contextlib import contextmanager
import math
import os
from pathlib import Path
import random
import shutil
import struct
import sys
import tempfile

from ._storage import OUTPUT_RESERVE_BYTES
from .deflicker import Analysis, HEADER, _header, _kept_rows, _signature, run_analysis
from .engine import trimmed_sequence
from .stabilize import GRAPH_POINTS, axis_nodes, motion_command, node_delta, trimmed_nodes
from .straighten import IDENTITY, _multiply, _perspective, _project, inverse_matrix


_PAIR = struct.Struct('<5d')  # reference x,y and current x,y in source pixels, then normalized correlation
_PAIRS = 120
_FIT = struct.Struct('<11d')  # reference → current, inlier fraction and RMS error in pixels
_TRANSFORM = struct.Struct('<9d')
_SIDE = 1536  # matches native/subject_tracker.hpp


def _check(cancelled):
    if cancelled():
        raise ValueError('Subject tracking cancelled.')


def reference_frame(settings):
    """The first retained photo unless the user pinned another one."""
    if settings.stabilize_reference is not None:
        return settings.stabilize_reference
    first = settings.trim_start
    for start, end in settings.trim_cuts:
        if start > first:
            break
        if start <= first < end:
            first = end
    return first


def _corners(size):
    w, h = size
    return ((0., 0.), (w, 0.), (w, h), (0., h))


def _normalize(matrix, size):
    if abs(matrix[8]) < 1e-8:
        raise ValueError('Unstable Stabilize projection.')
    m = tuple(value/matrix[8] for value in matrix)
    determinant = (m[0]*(m[4]-m[5]*m[7]) - m[1]*(m[3]-m[5]*m[6]) + m[2]*(m[3]*m[7]-m[4]*m[6]))
    if (not .05 <= determinant <= 20 or not all(abs(v) <= 65536 for v in m) or
            not all(.25 <= m[6]*x + m[7]*y + 1 <= 4 for x, y in _corners(size))):
        raise ValueError('Unstable Stabilize projection. Use a smaller correction or a simpler tracking model.')
    return m


def _similarity(points):
    """Least squares translation, rotation and uniform scale in a common pixel metric."""
    n = len(points)
    x, y, u, v = (sum(row[k] for row in points)/n for k in range(4))
    magnitude = real = imaginary = 0.
    for a, b, c, d, _ in points:
        a -= x
        b -= y
        magnitude += a*a + b*b
        real += a*c + b*d
        imaginary += a*d - b*c
    if magnitude < 1:
        return None
    r, i = real/magnitude, imaginary/magnitude
    return (r, -i, u - x*r + y*i, i, r, v - x*i - y*r, 0., 0., 1.)


def _plane(points, size):
    """Normalized least-squares homography. Reject near-collinear support."""
    scale = max(size)
    cx, cy = size[0]/2, size[1]/2
    normal = [[0.] * 9 for _ in range(8)]
    for x, y, u, v, _ in points:
        x, y, u, v = (x-cx)/scale, (y-cy)/scale, (u-cx)/scale, (v-cy)/scale
        for equation in ((x, y, 1., 0., 0., 0., -u*x, -u*y, u), (0., 0., 0., x, y, 1., -v*x, -v*y, v)):
            for i, weight in enumerate(equation[:8]):
                if weight:
                    for j in range(9):
                        normal[i][j] += equation[j] * weight
    for i in range(8):
        best = max(range(i, 8), key=lambda j: abs(normal[j][i]))
        normal[i], normal[best] = normal[best], normal[i]
        pivot = normal[i][i]
        if abs(pivot) < 1e-10:
            return None
        row = normal[i] = [value / pivot for value in normal[i]]
        for k in range(8):
            if k != i:
                factor = normal[k][i]
                normal[k] = [a - factor*b for a, b in zip(normal[k], row)]
    unit = tuple(row[8] for row in normal) + (1.,)
    forward = (1/scale, 0., -cx/scale, 0., 1/scale, -cy/scale, 0., 0., 1.)
    return _multiply(inverse_matrix(forward), _multiply(unit, forward))


def _residuals(matrix, points):
    a, b, c, d, e, f, g, h, k = matrix
    for x, y, u, v, _ in points:
        z = g*x + h*y + k
        if abs(z) < 1e-8:
            yield math.inf
        else:
            yield ((a*x+b*y+c)/z-u)**2 + ((d*x+e*y+f)/z-v)**2


def fit(points, size, model):
    """Robust consensus followed by a fit to all shared detail. Return None for a failed track."""
    planar = model == 'perspective'
    needed = 12 if planar else 6
    if len(points) < needed:
        return None
    solve = (lambda sample: _plane(sample, size)) if planar else _similarity
    threshold = max(.7, math.ceil(max(size)/_SIDE) * .5)
    randomizer = random.Random(31)
    best = []
    error = math.inf
    for i in range(40):
        trial = points if not i else randomizer.sample(points, 4 if planar else 2)
        matrix = solve(trial)
        if matrix is None:
            continue
        found = [(pair, d) for pair, d in zip(points, _residuals(matrix, points)) if d <= threshold**2]
        total = sum(d for _, d in found)
        if len(found) > len(best) or len(found) == len(best) and total < error:
            best, error = [pair for pair, _ in found], total
            if len(best) == len(points):
                break
    # Perspective needs broad support in both directions. Two moving depth layers are
    # unsafe even if one of them supplies just over half of the feature matches.
    if len(best) < needed or len(best) < (.78 if planar else .57) * len(points):
        return None
    if planar:
        for i, extent in enumerate(size):
            coords = [p[i] for p in best]
            if max(coords) - min(coords) < extent * .3:
                return None
    matrix = solve(best)
    if matrix is None:
        return None
    try:
        matrix = _normalize(matrix, size)
    except ValueError:
        return None
    corners = _corners(size)
    projected = [_project(matrix, p) for p in corners]
    for i, p in enumerate(corners):
        if math.dist(p, projected[i]) > .3 * max(size):
            return None
        scale = math.dist(projected[i], projected[i-1]) / math.dist(p, corners[i-1])
        if not .75 <= scale <= 1.33:
            return None
    rms = math.sqrt(sum(_residuals(matrix, best))/len(best))
    if rms > threshold:
        return None
    return matrix, len(best)/len(points), rms


def _solve_file(matches, path, size, model, reference, cancelled):
    with matches.open('rb') as source, path.open('xb') as output:
        count = _header(source, b'PTMFEAT1', _PAIR.size * _PAIRS)
        output.write(HEADER.pack(b'PTMSUBJ1', count, _FIT.size))
        for index in range(count):
            _check(cancelled)
            pairs = []
            for pair in _PAIR.iter_unpack(source.read(_PAIR.size * _PAIRS)):
                if not 0 <= pair[4] <= 1 or not all(0 <= v <= size[j%2] for j, v in enumerate(pair[:4])):
                    raise ValueError('Invalid subject tracking measurements.')
                if pair[4] >= .63:
                    pairs.append(pair)
            result = fit(pairs, size, model)
            if result is None and index == reference:
                raise ValueError('The reference needs more distributed detail. Enlarge the area or choose a simpler model.')
            matrix, confidence, error = result or (IDENTITY, 0., 0.)
            output.write(_FIT.pack(*matrix, confidence, error))


@contextmanager
def analyze_subject(sequence, settings, root, runner, region, progress):
    """Measure a bounded source raster once, then match every photo against that same reference."""
    from .metadata import inspect_file
    from .playback import DECODE_LOCK
    source = trimmed_sequence(sequence, settings)
    absolute = reference_frame(settings)
    reference = absolute - settings.trim_start
    if not 0 <= reference < source.frame_count or any(a <= absolute < b for a, b in settings.trim_cuts):
        raise ValueError('The Stabilize reference is outside this edit. Choose a retained frame or clear the reference.')
    cancelled = runner._cancelled.is_set
    base = _signature(source, cancelled)
    header = inspect_file(source.frames[reference], cancelled=cancelled)
    size = header['width'], header['height']
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    required = source.frame_count * (_PAIRS*_PAIR.size + _FIT.size + 3*_TRANSFORM.size) + 2*_SIDE**2 + 65536
    if shutil.disk_usage(root).free < required + OUTPUT_RESERVE_BYTES:
        raise ValueError('Not enough storage for subject tracking. Free space or use a shorter range.')
    with tempfile.TemporaryDirectory(prefix='track-', dir=root) as work:
        work = Path(work)
        template, matches, fitted = work / 'reference.ptm', work / 'matches.ptm', work / 'tracks.ptm'
        prime = motion_command(sequence, settings, template, region)
        prime[prime.index('--start') + 1] = str(source.first_number + reference)
        prime[prime.index('--frames') + 1] = '1'
        prime += ['--motion-features', 'reference']
        logs = []
        with DECODE_LOCK.cancellable(runner, 'Subject tracking cancelled.'):
            code = runner.run(prime, 1, on_log=logs.append)
        _check(cancelled)
        if code:
            raise ValueError('\n'.join(logs)[-500:] or 'Could not read the tracking reference.')
        specification = ';'.join(sign + ','.join(map(str, box)) for sign, boxes in
                                 (('+', settings.stabilize_regions), ('-', settings.stabilize_exclusions)) for box in boxes)
        command = motion_command(sequence, settings, matches, region)
        command += ['--motion-features', f'{reference}|{specification}', '--motion-template', str(template)]
        signature = run_analysis(sequence, settings, runner, command, ((matches, b'PTMFEAT1', _PAIRS*_PAIR.size),),
                                 progress, expected_signature=base)
        _solve_file(matches, fitted, size, settings.stabilize_model, reference, cancelled)
        matches.unlink()
        yield Analysis(fitted, signature, source.frame_count, source.first_number, region, None, work, template)


def _clip(polygon, a, b, c):
    """Intersect a convex polygon with one half-plane a*x + b*y + c ≥ 0."""
    result = []
    if not polygon:
        return result
    previous = polygon[-1]
    d = a*previous[0] + b*previous[1] + c
    for point in polygon:
        e = a*point[0] + b*point[1] + c
        if (d >= 0) != (e >= 0):
            t = d / (d - e)
            result.append(tuple(p + t * (q - p) for p, q in zip(previous, point)))
        if e >= 0:
            result.append(point)
        previous, d = point, e
    return result


def _coverage(polygon, matrix, size):
    """Keep only the domain covered by this frame. Chords bound memory conservatively on long sequences."""
    for axis, extent in enumerate(size):
        row = matrix[3*axis:3*axis+3]
        polygon = _clip(polygon, *row)
        polygon = _clip(polygon, *(extent*w-v for w, v in zip(matrix[6:], row)))
    return polygon[::2] if len(polygon) > 1024 else polygon


def _fill(polygon, size, crop):
    """Largest fixed-aspect rectangle common to all retained frames, nearest the desired crop centre."""
    x, y, w, h = crop
    target = x + w/2, y + h/2

    def centres(k):
        feasible = _corners(size)
        for i, (x0, y0) in enumerate(polygon):
            x1, y1 = polygon[i-1]
            a, b = y1-y0, x0-x1
            inset = k * (abs(a)*w + abs(b)*h) / 2
            feasible = _clip(feasible, a, b, -a*x0-b*y0-inset)
            if not feasible:
                break
        return feasible

    if len(polygon) < 3 or abs(sum(x*polygon[i-1][1] - y*polygon[i-1][0]
                                  for i, (x, y) in enumerate(polygon))) < 1e-8:
        raise ValueError('The retained photos have no shared area. Use Smooth or remove the camera bump.')
    k, low, high = 1., 0., 1.
    allowed = centres(k)
    if not allowed:
        for _ in range(24):
            mid = (low + high) / 2
            candidate = centres(mid)
            if candidate:
                low, allowed = mid, candidate
            else:
                high = mid
        k = low
    if not allowed or k < .001:
        raise ValueError('Too little shared area to fill the frame. Use Smooth or remove the camera bump.')
    # The nearest point in the polygon is on an edge, unless the original centre is inside it.
    best, within = None, True
    for i, point in enumerate(allowed):
        x0, y0 = allowed[i-1]
        a, b = point[0]-x0, point[1]-y0
        dx, dy = target[0]-x0, target[1]-y0
        if a*dy-b*dx < -1e-8:
            within = False
        t = min(1., max(0., (a*dx + b*dy) / max(a*a + b*b, 1e-20)))
        candidate = x0 + t*a, y0 + t*b
        if best is None or math.dist(candidate, target) < math.dist(best, target):
            best = candidate
    if within and abs(sum(p[0]*allowed[i-1][1] - p[1]*allowed[i-1][0] for i, p in enumerate(allowed))) > 1e-8:
        best = target
    return 1/k, (k, 0., best[0]-k*target[0], 0., k, best[1]-k*target[1], 0., 0., 1.)


def _track_rows(file, count, cuts, cancelled):
    last = IDENTITY
    for index in _kept_rows(count, cuts):
        _check(cancelled)
        file.seek(HEADER.size + index*_FIT.size)
        values = _FIT.unpack(file.read(_FIT.size))
        if not all(math.isfinite(v) for v in values) or not 0 <= values[9] <= 1 or values[10] < 0:
            raise ValueError('Invalid subject tracking fit.')
        if values[9]:
            last = values[:9]
        # An occlusion holds the previous good fit. The next match is still relative to the reference.
        yield index, last, values[9], values[10]


def _smoothed(rows, count, window):
    """Smooth on retained neighbours only, holding at most one window of fitted matrices."""
    if not window:
        for row in rows:
            yield *row, IDENTITY
        return
    pending, totals = deque(), [0.] * 9
    first = after = 0
    for i in range(count):
        while first < i - window//2:
            _, old, _, _ = pending.popleft()
            for j, value in enumerate(old):
                totals[j] -= value
            first += 1
        while after < min(count, i + window//2 + 1):
            row = next(rows)
            pending.append(row)
            for j, value in enumerate(row[1]):
                totals[j] += value
            after += 1
        yield *pending[i-first], tuple(v/len(pending) for v in totals)


def _offset(matrix, centre):
    x, y = _project(matrix, centre)
    return x-centre[0], y-centre[1]


def write_transforms(analysis, destination, size, settings, cancelled=lambda: False):
    """Compose matrix correction, optional plane rectification and one crop for the entire kept range."""
    count = analysis.frame_count
    first = settings.trim_start
    cuts = tuple((start-first, end-first) for start, end in settings.trim_cuts)
    ref = reference_frame(settings)
    if not first <= ref < first+count or any(a <= ref < b for a, b in settings.trim_cuts):
        raise ValueError('Stabilize reference is cut. Choose a retained frame or clear the reference.')
    retained = count - sum(end-start for start, end in cuts)
    nodes = trimmed_nodes(settings, count)
    anchors = [axis_nodes(nodes, axis, count) for axis in (0, 1)]
    centre = size[0]/2, size[1]/2
    crop = ((settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height)
            if settings.crop_enabled else (0, 0, *size))
    plane = IDENTITY
    if settings.stabilize_model == 'perspective' and settings.stabilize_corners:
        plane = _normalize(inverse_matrix(_perspective(settings.stabilize_corners)), size)
    max_x = max_y = worst = 0.
    failures = 0
    spans, graph = [], []
    step = max(1, math.ceil(retained/GRAPH_POINTS))
    common = list(_corners(size))
    temporary = None
    directory = Path(destination).parent
    with analysis.samples.open('rb') as file, tempfile.TemporaryFile(dir=directory) as corrections:
        if _header(file, b'PTMSUBJ1', _FIT.size) != count:
            raise ValueError('Subject track does not match the edited sequence.')
        rows = _track_rows(file, count, cuts, cancelled)
        smoothed = _smoothed(rows, retained, settings.stabilize_smoothing)
        for i, (index, matrix, confidence, error, kept) in enumerate(smoothed):
            x, y = _offset(matrix, centre)
            kx, ky = _offset(kept, centre)
            if not confidence:
                failures += 1
                if spans and index == spans[-1][1]:
                    spans[-1] = spans[-1][0], index + 1
                elif len(spans) < 256:
                    spans.append((index, index + 1))
            else:
                worst = max(worst, error)
            score = (x-kx)**2 + (y-ky)**2
            if i % step == 0:
                largest, uncertain = -1., False
            uncertain |= not confidence
            if score > largest:
                candidate, largest = (index, x, y, kx, ky), score
            if (i+1) % step == 0 or i+1 == retained:
                graph.append((*candidate, not uncertain))
            dx, dy = (node_delta(axis, 0, index, count) for axis in anchors)
            delta = (1., 0., -dx, 0., 1., -dy, 0., 0., 1.)
            tracked = _multiply(matrix, _multiply(inverse_matrix(kept), _multiply(delta, plane)))
            tracked = _normalize(tracked, size)
            corrections.write(_TRANSFORM.pack(*tracked))
            max_x, max_y = max(max_x, abs(x-kx-dx)), max(max_y, abs(y-ky-dy))
            common = _coverage(common, tracked, size)
        if retained > 1 and failures >= retained-1:
            raise ValueError('No reliable matches beyond the reference. Choose a clearer area or Translation.')
        required, fill, strength, zoom = 1., IDENTITY, 1., 1.
        if settings.stabilize_fill:
            required, fill = _fill(common, size, crop)
            zoom = min(required, settings.stabilize_zoom_limit)
            if zoom < required:
                # A convex blend with identity keeps all projected points in bounds.
                strength = (1-1/zoom) / (1-1/required)
        # A failed or cancelled proposal must leave the last usable file intact.
        proposed = (propose_corners(analysis.references, size, cancelled)
                    if settings.stabilize_model == 'perspective' and analysis.references else ())
        corrections.seek(0)
        try:
            with tempfile.NamedTemporaryFile('wb', dir=directory, prefix='.track-', delete=False) as output:
                temporary = Path(output.name)
                output.write(HEADER.pack(b'PTMSTAB2', count, _TRANSFORM.size))
                previous = -1
                for index in _kept_rows(count, cuts):
                    _check(cancelled)
                    for _ in range(previous + 1, index):
                        _check(cancelled)
                        output.write(_TRANSFORM.pack(*IDENTITY))
                    previous = index
                    matrix = _TRANSFORM.unpack(corrections.read(_TRANSFORM.size))
                    result = _normalize(_multiply(matrix, fill), size)
                    if strength < 1:
                        result = _normalize(tuple(strength*v + (1-strength)*u for u, v in zip(IDENTITY, result)), size)
                    output.write(_TRANSFORM.pack(*result))
                for _ in range(previous+1, count):
                    _check(cancelled)
                    output.write(_TRANSFORM.pack(*IDENTITY))
                output.flush()
                os.fsync(output.fileno())
            _check(cancelled)
            os.replace(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return dict(model=settings.stabilize_model, reference=ref, frames=count, unreliable_frames=failures,
                unreliable_spans=tuple(spans), max_shift=(max_x*strength, max_y*strength),
                zoom=zoom, required_zoom=required,
                correction_fraction=strength, area_loss=1-1/zoom**2, max_fit_rms=worst, graph=tuple(graph),
                proposed_corners=proposed)


def read_transform(path, index):
    with open(path, 'rb') as file:
        count = _header(file, b'PTMSTAB2', _TRANSFORM.size)
        if type(index) is not int or not 0 <= index < count:
            raise ValueError('Frame is outside the Stabilize analysis.')
        file.seek(HEADER.size + index*_TRANSFORM.size)
        matrix = _TRANSFORM.unpack(file.read(_TRANSFORM.size))
    if not all(abs(v) <= 65536 for v in matrix):
        raise ValueError('Invalid Stabilize transform.')
    return matrix


def _edge(points):
    """Robust line through a support of visible, near-axis-aligned canvas edges."""
    if len(points) < 12:
        return None
    best = []
    rng = random.Random(7)
    for _ in range(64):
        (p, q), (x, y) = rng.sample(points, 2)
        if abs(x - p) < 8:
            continue
        slope = (y-q)/(x-p)
        if abs(slope) > .35:
            continue
        found = [(u, v) for u, v in points if abs(v-q-slope*(u-p)) < 2.]
        if len(found) > len(best):
            best = found
    if len(best) < max(12, .55*len(points)):
        return None
    x = sum(p[0] for p in best)/len(best)
    y = sum(p[1] for p in best)/len(best)
    variance = sum((u-x)**2 for u, _ in best)
    if variance < 1:
        return None
    slope = sum((u-x)*(v-y) for u, v in best)/variance
    return slope, y-slope*x


def propose_corners(path, size, cancelled=lambda: False):
    """Locate four strong borders of a mostly rectangular canvas. A proposal always needs user approval."""
    pitch = math.ceil(max(size)/_SIDE)
    w, h = (n//pitch for n in size)
    if min(w, h) < 64:
        return ()
    with Path(path).open('rb') as file:
        if _header(file, b'PTMGRID1', 8+2*w*h) != 1 or struct.unpack('<II', file.read(8)) != size:
            raise ValueError('Stabilize reference dimensions changed.')
        pixels = array('H')
        pixels.fromfile(file, w*h)
        if sys.byteorder == 'big':
            pixels.byteswap()

    def line(vertical, far):
        length, breadth = (h, w) if vertical else (w, h)
        cross, along = (1, w) if vertical else (w, 1)
        support = []
        start, end = ((breadth*3//5, breadth-3) if far else (3, breadth*2//5))
        for i in range(length//4, length*3//4, max(1, length//192)):
            _check(cancelled)
            best, where = 8000, None
            for j in range(start, end):
                k = i*along+j*cross
                difference = abs(pixels[k] + pixels[k+cross] - pixels[k-cross] - pixels[k-2*cross])
                if difference > best:
                    best, where = difference, j
            if where is not None:
                support.append((i+.5, where))
        return _edge(support)

    left, right, top, bottom = (line(v, far) for v in (True, False) for far in (False, True))
    if not all((left, right, top, bottom)):
        return ()
    corners = []
    for (a, b), (c, d) in ((left, top), (right, top), (right, bottom), (left, bottom)):
        x = (a*d+b)/(1-a*c)
        y = c*x+d
        if not (0 <= x <= w and 0 <= y <= h):
            return ()
        corners.append((round(x*pitch + (size[0] % pitch)//2, 1), round(y*pitch + (size[1] % pitch)//2, 1)))
    if any(math.dist(p, corners[i-1]) < 16 for i, p in enumerate(corners)):
        return ()
    return tuple(corners)
