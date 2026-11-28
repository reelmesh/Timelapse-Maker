"""Bounded speed-curve editing and integration; independent of GTK and media buffers."""
from bisect import bisect_right
from dataclasses import dataclass, replace
from functools import lru_cache
import math

MIN_SPEED, MAX_SPEED = .1, 8.0
MIN_LEVEL, MAX_LEVEL = math.log2(MIN_SPEED), math.log2(MAX_SPEED)
MAX_NODES, MAX_POINTS = 64, 4097
MODES = ('auto', 'straight', 'linked', 'split')


@dataclass(frozen=True)
class RetimeNode:
    position: float
    speed: float = 1.0
    mode: str = 'auto'
    in_reach: float = 1 / 3
    in_slope: float = 0.0
    out_reach: float = 1 / 3
    out_slope: float = 0.0


def nodes_from_data(data):
    if not isinstance(data, (list, tuple)) or len(data) > MAX_NODES:
        raise ValueError(f'A speed curve supports at most {MAX_NODES} nodes.')
    try:
        nodes = tuple(item if isinstance(item, RetimeNode) else RetimeNode(**item) for item in data)
    except (TypeError, ValueError) as error:
        raise ValueError('Invalid speed node.') from error
    validate_nodes(nodes)
    return nodes


def validate_nodes(nodes):
    if not isinstance(nodes, tuple) or len(nodes) > MAX_NODES or (nodes and len(nodes) < 2):
        raise ValueError('A speed curve needs two endpoints and at most 64 nodes.')
    previous = -1
    for node in nodes:
        if not isinstance(node, RetimeNode): raise ValueError('Invalid speed node.')
        for value in (node.position, node.speed, node.in_reach, node.out_reach, node.in_slope, node.out_slope):
            try: finite = math.isfinite(value)
            except (TypeError, OverflowError): finite = False
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not finite:
                raise ValueError('Speed-node values must be finite numbers.')
        if not 0 <= node.position <= 1 or node.position - previous < 1e-9:
            raise ValueError('Speed nodes must have increasing positions at least 1e-9 apart within the trim.')
        if not MIN_SPEED <= node.speed <= MAX_SPEED or node.mode not in MODES:
            raise ValueError('Invalid node speed or tangent mode.')
        if not all(.04 <= value <= .49 for value in (node.in_reach, node.out_reach)):
            raise ValueError('Handle reach must be between 0.04 and 0.49 of the neighboring interval.')
        if node.mode == 'linked' and node.in_slope != node.out_slope:
            raise ValueError('Linked node tangents must have the same slope.')
        previous = node.position
    if nodes and (nodes[0].position != 0 or nodes[-1].position != 1):
        raise ValueError('Speed-curve endpoints must stay on the trim boundaries.')


def handle(nodes, index, side):
    node = nodes[index]
    neighbor_index = index + (-1 if side == 'in' else 1)
    if not 0 <= neighbor_index < len(nodes): return None
    gap = nodes[neighbor_index].position - node.position
    level = math.log2(node.speed)
    slope = (math.log2(nodes[neighbor_index].speed) - level) / gap
    reach = 1 / 3
    if node.mode == 'auto' and 0 < index < len(nodes) - 1:
        left, right = nodes[index - 1], nodes[index + 1]
        a = (level - math.log2(left.speed)) / (node.position - left.position)
        b = (math.log2(right.speed) - level) / (right.position - node.position)
        slope = 2 * a * b / (a + b) if a * b > 0 else 0
    elif node.mode in ('linked', 'split'):
        reach, slope = getattr(node, side + '_reach'), getattr(node, side + '_slope')
    delta = gap * reach
    lo, hi = sorted(((MIN_LEVEL - level) / delta, (MAX_LEVEL - level) / delta))
    if node.mode == 'linked':
        other = 'out' if side == 'in' else 'in'
        other_index = index + (1 if side == 'in' else -1)
        if 0 <= other_index < len(nodes):
            dx = (nodes[other_index].position - node.position) * getattr(node, other + '_reach')
            a, b = sorted(((MIN_LEVEL - level) / dx, (MAX_LEVEL - level) / dx))
            lo, hi = max(lo, a), min(hi, b)
    slope = max(lo, min(hi, slope))
    return node.position + delta, level + slope * delta


def change_mode(nodes, index, mode):
    values = {'mode': mode}
    slopes = []
    for side in ('in', 'out'):
        point = handle(nodes, index, side)
        if point:
            gap = nodes[index + (-1 if side == 'in' else 1)].position - nodes[index].position
            dx = point[0] - nodes[index].position
            values[side + '_reach'] = dx / gap
            values[side + '_slope'] = (point[1] - math.log2(nodes[index].speed)) / dx
            slopes.append(values[side + '_slope'])
    if mode == 'linked':
        values['in_slope'] = values['out_slope'] = sum(slopes) / len(slopes)
    return replace_node(nodes, index, **values)


def replace_node(nodes, index, **values):
    result = (*nodes[:index], replace(nodes[index], **values), *nodes[index + 1:])
    validate_nodes(result)
    return result


def move_handle(nodes, index, side, position, level):
    neighbor = index + (-1 if side == 'in' else 1)
    if not 0 <= neighbor < len(nodes): return nodes
    node = nodes[index]; gap = nodes[neighbor].position - node.position
    reach = max(.04, min(.49, (position - node.position) / gap))
    slope = (max(MIN_LEVEL, min(MAX_LEVEL, level)) - math.log2(node.speed)) / (reach * gap)
    values = {side + '_reach': reach, side + '_slope': slope}
    if node.mode == 'linked': values['in_slope'] = values['out_slope'] = slope
    return replace_node(nodes, index, **values)


def cubic(a, b, c, d, t):
    v = 1 - t
    return v*v*v*a + 3*v*v*t*b + 3*v*t*t*c + t*t*t*d


def segments(nodes):
    return tuple(((a.position, math.log2(a.speed)), handle(nodes, i, 'out'),
                  handle(nodes, i + 1, 'in'), (b.position, math.log2(b.speed)))
                 for i, (a, b) in enumerate(zip(nodes, nodes[1:])))


def speed_at(nodes, position):
    index = max(0, min(len(nodes) - 2, bisect_right([n.position for n in nodes], position) - 1))
    points = segments(nodes)[index]
    xs, ys = zip(*points)
    low, high = 0., 1.
    for _ in range(40):
        mid = (low + high) / 2
        if cubic(*xs, mid) < position: low = mid
        else: high = mid
    return 2 ** cubic(*ys, (low + high) / 2)


def _integral(points, a, b):
    xs, zs = zip(*points)
    def f(t):
        v = 1 - t
        dx = 3 * (v*v*(xs[1]-xs[0]) + 2*v*t*(xs[2]-xs[1]) + t*t*(xs[3]-xs[2]))
        return dx * 2 ** (-cubic(*zs, t))
    def split(a, b, fa, fm, fb, whole, tolerance, depth):
        m = (a+b)/2; fl, fr = f((a+m)/2), f((m+b)/2)
        left = (m-a)*(fa+4*fl+fm)/6; right = (b-m)*(fm+4*fr+fb)/6
        delta = left+right-whole
        if abs(delta) <= 15*tolerance: return left+right+delta/15
        if depth == 0: raise ValueError('Speed curve integration did not converge.')
        return split(a,m,fa,fl,fm,left,tolerance/2,depth-1) + split(m,b,fm,fr,fb,right,tolerance/2,depth-1)
    fa, fm, fb = f(a), f((a+b)/2), f(b)
    return split(a,b,fa,fm,fb,(b-a)*(fa+4*fm+fb)/6,1e-11*(b-a),24)


@dataclass(frozen=True)
class SpeedMap:
    positions: tuple[float, ...]
    ticks: tuple[float, ...]
    moving_frames: int

    def tick(self, position):
        index = max(0, min(len(self.positions)-2, bisect_right(self.positions, position)-1))
        a, b = self.positions[index:index+2]
        x, y = self.ticks[index:index+2]
        return x + (y-x)/(b-a)*(position-a)

    def expression(self, denominator):
        p = f'N/{denominator}'
        def branch(lo, hi):
            if hi-lo == 1:
                a,b = self.positions[lo:hi+1]; x,y = self.ticks[lo:hi+1]
                return f'({x!r}+{(y-x)/(b-a)!r}*({p}-{a!r}))'
            mid = (lo+hi)//2
            return f'if(lt({p},{self.positions[mid]!r}),{branch(lo,mid)},{branch(mid,hi)})'
        return ('floor('+branch(0,len(self.positions)-1)+'+0.5)').replace(',', '\\,')


@lru_cache(maxsize=4)
def compile_speed_map(nodes, frame_count, input_fps, output_fps, multiplier=1.):
    validate_nodes(nodes)
    if not nodes: raise ValueError('A node curve needs endpoints.')
    rate = output_fps / input_fps / multiplier
    scale = max(0, frame_count-1) * rate
    if not math.isfinite(rate) or not math.isfinite(scale):
        raise ValueError('Speed-curve duration exceeds numeric limits.')
    points = [(0., 0.)]
    total = 0.
    for segment in segments(nodes):
        xs = tuple(p[0] for p in segment)
        def refine(a, b, offset, depth):
            if len(points) >= MAX_POINTS: raise ValueError('Speed curve exceeds the bounded timing-map precision limit.')
            ts = (a, a+(b-a)/4, (a+b)/2, a+3*(b-a)/4, b)
            amounts = [_integral(segment, lo, hi) for lo,hi in zip(ts,ts[1:])]
            accurate = sum(amounts)
            xa, xb = cubic(*xs,a), cubic(*xs,b)
            prefix = 0.; error = 0.
            for t, amount in zip(ts[1:-1], amounts):
                prefix += amount
                error = max(error, abs(prefix-accurate*(cubic(*xs,t)-xa)/(xb-xa))*scale)
            if error <= .01:
                points.append((xb, (offset+accurate)*scale))
                return accurate
            if depth == 0: raise ValueError('Speed curve exceeds the timing-map precision limit.')
            left = refine(a,(a+b)/2,offset,depth-1)
            return left+refine((a+b)/2,b,offset+left,depth-1)
        total += refine(0.,1.,total,24)
    # The end node locates the last source sample; its final frame interval still has duration.
    tail = rate / (nodes[-1].speed if frame_count > 1 else nodes[0].speed)
    count = max(1, math.floor(total*scale+tail+.5))
    return SpeedMap(tuple(p[0] for p in points), tuple(p[1] for p in points), count)
