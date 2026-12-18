"""Straighten geometry: source-edge coordinates and a fixed full-size corrected canvas."""
import math

IDENTITY = (1., 0., 0., 0., 1., 0., 0., 0., 1.)


def _finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _line(value):
    if value is None:
        return None
    if (not isinstance(value, (tuple, list)) or len(value) != 4
            or any(not _finite_number(v) or not 0 <= v <= 32768 for v in value)
            or math.hypot(value[2] - value[0], value[3] - value[1]) < 1):
        raise ValueError("Straighten guides require four finite source coordinates and a length of at least one pixel.")
    return tuple(float(v) for v in value)


def horizon_angle(line) -> float:
    line = _line(line)
    if line is None:
        raise ValueError("A horizon guide is required.")
    tilt = math.degrees(math.atan2(line[3] - line[1], line[2] - line[0]))
    return 90 * math.floor(tilt / 90 + .5) - tilt


def ordered_quad(edge_a, edge_b):
    """Opposite edge endpoints, in any drawing direction, become TL/TR/BR/BL."""
    a, b = _line(edge_a), _line(edge_b)
    if a is None or b is None:
        return None
    av, bv = (a[2] - a[0], a[3] - a[1]), (b[2] - b[0], b[3] - b[1])
    direction = -1 if av[0] * bv[0] + av[1] * bv[1] < 0 else 1
    vertical = abs(av[1] + direction * bv[1]) > abs(av[0] + direction * bv[0])
    for along_vertical in (vertical, not vertical):
        axis, cross_axis = (1, 0) if along_vertical else (0, 1)
        edges = [sorted((line[:2], line[2:]), key=lambda p: p[axis]) for line in (a, b)]
        first, second = sorted(edges, key=lambda e: e[0][cross_axis] + e[1][cross_axis])
        quad = ((first[0], second[0], second[1], first[1]) if along_vertical
                else (first[0], first[1], second[1], second[0]))
        valid = True
        for i in range(4):
            p, q, r = quad[i], quad[(i + 1) % 4], quad[(i + 2) % 4]
            cross = (q[0] - p[0]) * (r[1] - q[1]) - (q[1] - p[1]) * (r[0] - q[0])
            if cross <= 1e-6 or math.dist(p, q) < 1:
                valid = False
                break
        if valid:
            return quad
    raise ValueError("Straighten perspective guides must form a convex, non-crossing four-sided surface.")


def validate_straighten(settings, size=None) -> None:
    for name in ('enabled', 'auto_fill'):
        if type(getattr(settings, 'straighten_' + name)) is not bool:
            raise ValueError(f"Straighten {name} must be true or false.")
    if settings.straighten_mode not in ('rotation', 'perspective'):
        raise ValueError("Straighten mode must be rotation or perspective.")
    angle = settings.straighten_angle
    if not _finite_number(angle) or not -45 <= angle <= 45:
        raise ValueError("Straighten angle must be a finite number between -45 and 45 degrees.")
    horizon, a, b = (_line(getattr(settings, name)) for name in
                     ('straighten_horizon', 'straighten_edge_a', 'straighten_edge_b'))
    if horizon is not None and abs(horizon_angle(horizon) - angle) > 1e-7:
        raise ValueError("Straighten angle must agree with its horizon guide; clear the guide for a manual angle.")
    if a is not None and b is not None:
        ordered_quad(a, b)
    if size is not None:
        if (not isinstance(size, (list, tuple)) or len(size) != 2
                or any(type(v) is not int or not 2 <= v <= 32768 for v in size)):
            raise ValueError("Straighten requires supported source dimensions.")
        if settings.straighten_enabled:
            guides = (horizon,) if settings.straighten_mode == 'rotation' else (a, b)
            for line in guides:
                if line and any(line[i] > size[i % 2] for i in range(4)):
                    raise ValueError("Straighten guide extends beyond the source frame.")
            _cropped_matrix(settings, size)


def normalize_straighten(settings):
    validate_straighten(settings)
    return {name: _line(getattr(settings, name)) for name in
            ('straighten_horizon', 'straighten_edge_a', 'straighten_edge_b')}


def _multiply(a, b):
    return tuple(sum(a[row * 3 + k] * b[k * 3 + col] for k in range(3))
                 for row in range(3) for col in range(3))


def inverse_matrix(matrix):
    if len(matrix) != 9 or any(not _finite_number(v) for v in matrix):
        raise ValueError("Straighten requires a finite 3 by 3 matrix.")
    a, b, c, d, e, f, g, h, i = matrix
    cofactors = (e*i-f*h, c*h-b*i, b*f-c*e, f*g-d*i, a*i-c*g, c*d-a*f,
                 d*h-e*g, b*g-a*h, a*e-b*d)
    terms = a*cofactors[0], b*cofactors[3], c*cofactors[6]
    determinant = sum(terms)
    if abs(determinant) <= 1e-12 * max(1., sum(map(abs, terms))):
        raise ValueError("Straighten perspective matrix is singular or numerically unstable.")
    result = tuple(value / determinant for value in cofactors)
    if any(not math.isfinite(value) for value in result):
        raise ValueError("Straighten perspective matrix is not finite.")
    return result


def _project(matrix, point):
    x, y = point
    divisor = matrix[6]*x + matrix[7]*y + matrix[8]
    return (matrix[0]*x + matrix[1]*y + matrix[2])/divisor, (matrix[3]*x + matrix[4]*y + matrix[5])/divisor


def _no_pole(matrix, corners):
    denominators = [matrix[6]*x + matrix[7]*y + matrix[8] for x, y in corners]
    epsilon = max(map(abs, denominators)) * 1e-10
    if not all(value > epsilon for value in denominators) and not all(value < -epsilon for value in denominators):
        raise ValueError("Straighten perspective crosses an infinite projection within the frame.")


def _perspective(quad):
    width = (math.dist(quad[0], quad[1]) + math.dist(quad[3], quad[2])) / 2
    height = (math.dist(quad[0], quad[3]) + math.dist(quad[1], quad[2])) / 2
    cx, cy = (sum(p[axis] for p in quad) / 4 for axis in (0, 1))
    scale = max(width, height)
    source = [((x-cx)/scale, (y-cy)/scale) for x, y in quad]
    target = [(sx*width/(2*scale), sy*height/(2*scale)) for sx, sy in ((-1,-1),(1,-1),(1,1),(-1,1))]
    rows = []
    for (x, y), (u, v) in zip(source, target):
        rows.extend(([x,y,1.,0.,0.,0.,-u*x,-u*y,u], [0.,0.,0.,x,y,1.,-v*x,-v*y,v]))
    for column in range(8):
        best = max(range(column, 8), key=lambda row: abs(rows[row][column]))
        rows[column], rows[best] = rows[best], rows[column]
        pivot = rows[column][column]
        if abs(pivot) < 1e-12:
            raise ValueError("Straighten perspective guides produce an unstable projection.")
        rows[column] = [value / pivot for value in rows[column]]
        for row in range(8):
            if row != column:
                factor = rows[row][column]
                rows[row] = [value - factor * other for value, other in zip(rows[row], rows[column])]
    matrix = tuple(row[8] for row in rows) + (1.,)
    to_local = (1/scale,0.,-cx/scale,0.,1/scale,-cy/scale,0.,0.,1.)
    from_local = (scale,0.,cx,0.,scale,cy,0.,0.,1.)
    return _multiply(from_local, _multiply(matrix, to_local))


def rotation_matrix(degrees, cx, cy):
    """Rotate about (cx, cy); positive degrees use (cos,-sin; sin,cos) in y-down pixels."""
    radians = math.radians(degrees)
    cosine, sine = math.cos(radians), math.sin(radians)
    return (cosine,-sine,cx-cosine*cx+sine*cy, sine,cosine,cy-sine*cx-cosine*cy, 0.,0.,1.)


def fill_zoom(matrix, width, height):
    """Smallest centred zoom (at least 1) that makes ``matrix``'s image of the frame cover it."""
    cx, cy = width / 2, height / 2
    corners = ((0.,0.), (width,0.), (width,height), (0.,height))
    polygon = [_project(matrix, point) for point in corners]
    zoom = 1.
    for index, (x, y) in enumerate(polygon):
        right, bottom = polygon[(index + 1) % 4]
        dx, dy = right-x, bottom-y
        distance = dx*(cy-y) - dy*(cx-x)
        if distance <= 1e-8:
            raise ValueError("Straighten cannot auto-fill a projection outside the source center.")
        zoom = max(zoom, (abs(dx)*cy + abs(dy)*cx) / distance)
    return zoom


def _matrix(settings, size):
    if not settings.straighten_enabled:
        return IDENTITY
    width, height = size
    cx, cy = width / 2, height / 2
    if settings.straighten_mode == 'perspective':
        quad = ordered_quad(settings.straighten_edge_a, settings.straighten_edge_b)
        matrix = _perspective(quad) if quad is not None else IDENTITY
    else:
        matrix = rotation_matrix(settings.straighten_angle, cx, cy)
    corners = ((0.,0.), (width,0.), (width,height), (0.,height))
    _no_pole(matrix, corners)
    if settings.straighten_auto_fill:
        zoom = fill_zoom(matrix, width, height)
        matrix = _multiply((zoom,0.,cx*(1-zoom),0.,zoom,cy*(1-zoom),0.,0.,1.), matrix)
    _no_pole(inverse_matrix(matrix), corners)
    if max(abs(a-b) for a, b in zip(matrix, IDENTITY)) < 1e-12:
        return IDENTITY
    return matrix


def straighten_matrix(settings, size):
    """Forward row-major matrix: raw source edges to corrected full-size canvas."""
    validate_straighten(settings, size)
    return _cropped_matrix(settings, size)


def _cropped_matrix(settings, size):
    if not getattr(settings, 'crop_enabled', False) or not settings.straighten_enabled:
        return _matrix(settings, size)
    from types import SimpleNamespace
    from .pan_zoom import pan_zoom_domain
    x, y, width, height = pan_zoom_domain(settings, size)
    local = dict(vars(settings))
    # Rotation uses only the angle, so where its horizon line sits (or a perspective edge kept from before) cannot
    # matter; only the edges perspective actually uses must lie inside the crop.
    used = ('straighten_edge_a', 'straighten_edge_b') if settings.straighten_mode == 'perspective' else ()
    for name in ('straighten_horizon', 'straighten_edge_a', 'straighten_edge_b'):
        line = getattr(settings, name)
        if line is not None:
            if name in used and any(not (x, y)[i % 2] <= value <= (x+width, y+height)[i % 2]
                                    for i, value in enumerate(line)):
                raise ValueError('Straighten guide extends beyond the cropped source frame.')
            local[name] = tuple(value - (x, y)[i % 2] for i, value in enumerate(line))
    matrix = _matrix(SimpleNamespace(**local), (width, height))
    return _multiply((1.,0.,x,0.,1.,y,0.,0.,1.),
                     _multiply(matrix, (1.,0.,-x,0.,1.,-y,0.,0.,1.)))
