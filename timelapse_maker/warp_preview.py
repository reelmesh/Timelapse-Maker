"""Bounded tessellation for the existing RGB8 display texture; native output is authoritative."""
from math import frexp, hypot, ldexp
from operator import attrgetter
import gi
gi.require_version('Gsk', '4.0')
from gi.repository import Graphene, Gsk, Gtk
from .project import Lens, Transform, Warp
from .lens import compile_lens
from .straighten import IDENTITY, inverse_matrix
from .warp import compile_warp


# RenderSettings already validated and normalized these immutable fields. Constructing
# Lens.of(settings) for each snapshot repeats calibration validation even on cache hits.
_lens_key = attrgetter(*Lens.__dataclass_fields__)
_warp_key = attrgetter(*Warp.__dataclass_fields__)
_transform_key = attrgetter(*Transform.__dataclass_fields__)


def _affine(a, b, c, d, e, f):
    """Keep 2D transforms classified as affine. Generic 4×4 matrices can paint pink on Cairo."""
    matrix = Gsk.Transform.new()
    if hasattr(Gsk.Transform, 'matrix_2d'):
        return matrix.matrix_2d(a, d, b, e, c, f)
    # Older GTK hosts lack the 2D matrix constructor. Preserve the existing GPU path there.
    return matrix.matrix(Graphene.Matrix().init_from_float([a, d, 0, 0, b, e, 0, 0, 0, 0, 1, 0, c, f, 0, 1]))


def _placement_matrix(placement):
    return _affine(*(v / placement[8] for v in placement[:6]))


def _mesh_rows(cols, width, height):
    return min(cols, max(1, cols // 5, round(cols * height / width)))


def _radial_scale(field, magnification):
    """For a shallow cubic, one centered texture can satisfy the moving mesh's .65 px limit."""
    if len(field.stages) != 1:
        return None
    cx, cy, norm, base, linear, quadratic, cubic, quartic = field.stages[0]
    if linear or cubic or quartic:
        return None
    radius = hypot(cx, cy)
    edge = quadratic * (radius * norm)**2
    # max |u³ - 3u/4| = 1/4 on [0, 1], at u=1/2 and u=1. Include the inverse zoom.
    factor = base + .75 * edge
    if factor > 0 and radius * abs(edge) * magnification <= 4 * .65 * factor:
        return 1 / factor
    return None


def _lens_columns(field, domain, magnification, coarse):
    """Use fewer clips for shallow radial distortion at fit zoom, within a display pixel error budget."""
    limit = 10 if coarse else 40
    if len(field.stages) != 1:
        return limit
    cx, cy, norm, _, *terms = field.stages[0]
    radius = norm * hypot(cx, cy)
    # The second derivative of x*f(|x|) is bounded by 2|f'| + r|f''|.
    curvature = norm * sum(i * (i + 1) * abs(c) * radius**(i - 1) for i, c in enumerate(terms, 1))
    w, h = domain[2:]
    steps = (4, 6, 8, 10) if coarse else (8, 12, 16, 24, 32, 40)
    if not coarse and magnification > 1 and not (terms[0] or terms[2] or terms[3]):
        # A wide frame leaves spare triangles under the 40 × 40 cell budget.
        # Spend them only at rest beyond 1:1, for a single cubic radial map.
        steps += (44, 48, 52)
    for cols in steps:
        rows = _mesh_rows(cols, w, h)
        if cols * rows > 1600:
            break
        limit = cols
        diagonal_sq = (w / cols)**2 + (h / rows)**2
        if magnification * curvature * diagonal_sq / 8 <= (.65 if coarse else .1):
            return cols
    return limit


class WarpPreview:
    def __init__(self):
        self.geometry_key = None
        self.triangles = ()
        self.nodes = {}
        self.draws = {}
        self.geometries = {}
        self.fields = {}

    def clear(self):
        self.geometry_key = None; self.triangles = (); self.nodes.clear(); self.draws.clear(); self.geometries.clear()
        self.fields.clear()

    def append(self, snapshot, area, texture, settings, size, h, sx, sy, tx, ty, pan_rect=None, placement=None,
               coarse=False):
        """``placement`` is a subject homography or (z, tx, ty) for a translation at ``z·s + t`` in source space,
        so the mesh and its clip paths stay cached while scrubbing; new paths every frame stall GTK's renderer.

        Without a Lens or Warp field the geometry is one affine map: a single transformed texture, exact wherever it
        covers the frame (Level's clamped border needs the mesh only where it does not). Otherwise
        ``coarse`` (the playhead is moving) uses at most 200 triangles. GTK rasterises every triangle's
        clip path on its own thread, and 3,200 of them per frame stalled scrubbing for seconds on the Intel iGPU."""
        from .framing_pipeline import framing_domain
        domain = framing_domain(settings, size)
        # A true perspective projection needs a mesh on 2D renderers. Apply its
        # inverse to the existing sample points instead of resampling an image.
        perspective = placement if placement and len(placement) == 9 and any(placement[6:8]) else None
        if perspective:
            placement = None
        # Crop follows Lens. While dragging a broad crop, project the complete corrected
        # source once and move its viewport. Keep a crop-local grid for tight zooms and at
        # rest so that the approximation never loses detail on a small selection.
        moving_crop = (coarse and settings.crop_enabled and h == IDENTITY and pan_rect is None
                       and not (settings.warp_enabled or settings.straighten_enabled or settings.transform_enabled)
                       and (settings.lens_profile is not None or settings.lens_manual_enabled)
                       and 2 * domain[2] >= size[0] and 2 * domain[3] >= size[1] and min(sx, sy) > 0)
        grid = (0, 0, *size) if moving_crop else domain
        key = (_warp_key(settings), _lens_key(settings), size, h, grid, pan_rect,
               settings.straighten_enabled, settings.straighten_auto_fill,
               _transform_key(settings) if settings.transform_enabled else None)
        if key not in self.fields:
            from .transform import geometry_border
            field, lens_field = compile_warp(settings, size), compile_lens(settings, size)
            clamp = settings.straighten_auto_fill and geometry_border(settings, size) == 'clamp'
            affine = not field.anchors and not lens_field.active and h[6] == h[7] == 0 and h[8] > 0
            if len(self.fields) >= 3: self.fields.clear()
            self.fields[key] = field, lens_field, clamp, affine
        field, lens_field, clamp, affine = self.fields[key]
        # Level's clamped border only differs where the map leaves part of the frame without source pixels.
        if affine and not perspective and (not clamp or self._covers(h, domain, pan_rect, placement)):
            self.triangles = ()
            return self._append_flat(snapshot, texture, size, h, sx, sy, tx, ty, domain, pan_rect, placement)
        if (coarse and lens_field.active and h == IDENTITY
                and not (field.anchors or placement or pan_rect)):
            zoom = _radial_scale(lens_field, max(sx, sy) * getattr(area, 'get_scale_factor', lambda: 1)())
            if zoom is not None:
                self.triangles = ()
                self.nodes.pop(area, None)
                w, height = size[0] * sx, size[1] * sy
                ox, oy, rw, rh = domain
                snapshot.push_clip(Graphene.Rect().init(tx + sx * ox, ty + sy * oy, sx * rw, sy * rh))
                snapshot.append_texture(texture, Graphene.Rect().init(
                    tx + w * (1 - zoom) / 2, ty + height * (1 - zoom) / 2, w * zoom, height * zoom))
                snapshot.pop()
                return
        if moving_crop:
            # Keep triangle overlap between .75 and 1.5 screen pixels at uniform zoom.
            # A resize within the same octave, like a pan, reuses all clip paths and nodes.
            scale = ldexp(1., frexp(min(sx, sy))[1] - 1)
            viewport = Graphene.Rect().init(tx + sx * domain[0], ty + sy * domain[1],
                                            sx * domain[2], sy * domain[3])
            projection = tx, ty, sx / scale, sy / scale
            domain, sx, sy, tx, ty = grid, scale, scale, 0., 0.
        cols = 10 if coarse else 40
        if lens_field.active and h == IDENTITY and not (field.anchors or perspective or pan_rect):
            # For a moving crop, include the largest viewport scale in its cached octave.
            scale = max(sx, sy) * (2 if moving_crop else 1)
            cols = _lens_columns(lens_field, domain, scale * getattr(area, 'get_scale_factor', lambda: 1)(), coarse)
        key = key, perspective
        if (key, cols) not in self.geometries:
            inverse = inverse_matrix(h)
            tracked_sample = inverse_matrix(perspective) if perspective else None
            ox, oy, w, height = domain
            bx, by, bw, bh = pan_rect or domain
            # shortcut: display-only tessellation; native inspection/export use exact RGB16 sampling.
            rows = _mesh_rows(cols, w, height)
            cw, ch = w/cols, height/rows
            # Without Lens, cells may overhang the source: the domain-clipped texture edge draws the border.
            overhang = not lens_field.active and not perspective
            centre_sign = inverse[6]*(ox+w/2)+inverse[7]*(oy+height/2)+inverse[8] > 0
            def source_at(x, y):
                if field.anchors:
                    x, y = field.inverse(x, y)
                x, y = bx+x*bw/w, by+y*bh/height
                d = inverse[6]*x+inverse[7]*y+inverse[8]
                x, y = ((inverse[0]*x+inverse[1]*y+inverse[2])/d,
                        (inverse[3]*x+inverse[4]*y+inverse[5])/d)
                valid = ox <= x <= ox+w and oy <= y <= oy+height
                if overhang and abs(d) > 1e-9 and (d > 0) == centre_sign:
                    valid = True   # same side of any projective pole: the affine piece stays meaningful
                if clamp:
                    x, y = min(ox+w,max(ox,x)), min(oy+height,max(oy,y))
                    valid = True
                x, y = lens_field.map_point(x,y)
                if tracked_sample:
                    a, b, c, d, e, f, g, h, k = tracked_sample
                    z = g*x + h*y + k
                    if z <= .01:
                        return (0., 0.), False
                    x, y = (a*x + b*y + c)/z, (d*x + e*y + f)/z
                return (x, y), valid
            mapped = [[source_at(c*cw,r*ch) for c in range(cols+1)] for r in range(rows+1)]
            triangles = []
            for r in range(rows):
                for c in range(cols):
                    indices = ((r,c),(r,c+1),(r+1,c+1),(r+1,c))
                    # The cubic lens map bends most along a radius. On the fine zoom
                    # mesh, choose the more tangential diagonal in each quadrant.
                    cross = (cols > 40 and (ox + (c+.5)*cw - size[0]/2) * (oy + (r+.5)*ch - size[1]/2) > 0)
                    for ii in (((0,1,3),(1,2,3)) if cross else ((0,1,2),(0,2,3))):
                        if not all(mapped[indices[i][0]][indices[i][1]][1] for i in ii): continue
                        source = [mapped[indices[i][0]][indices[i][1]][0] for i in ii]
                        target = [(ox+indices[i][1]*cw,oy+indices[i][0]*ch) for i in ii]
                        x0,y0 = source[0]; x1,y1 = source[1][0]-x0,source[1][1]-y0
                        x2,y2 = source[2][0]-x0,source[2][1]-y0
                        det = x1*y2-x2*y1
                        if abs(det) < 1e-12: continue
                        a = []
                        for axis in (0,1):
                            d1,d2 = target[1][axis]-target[0][axis],target[2][axis]-target[0][axis]
                            ax,ay = (d1*y2-d2*y1)/det,(x1*d2-x2*d1)/det
                            a.extend((ax,ay,target[0][axis]-ax*x0-ay*y0))
                        triangles.append((target,tuple(a)))
            if len(self.geometries)>=6:self.geometries.clear()
            self.geometries[key, cols] = tuple(triangles)
        self.triangles = self.geometries[key, cols]; self.geometry_key = key
        node_key = texture,h,sx,sy,tx,ty,key,placement,cols
        cached = self.nodes.get(area)
        if cached is None or cached[0] != node_key:
            # A new frame at the same view reuses the screen-space clip paths and matrices; only the texture changes.
            # Both densities stay cached, so coming to rest and scrubbing again rebuild no paths.
            view_key = h,sx,sy,tx,ty,key
            draw = self.draws.get((area, cols))
            if draw is None or draw[0] != view_key:
                draw = view_key, self._screen_pieces(sx, sy, tx, ty)
                self.draws[area, cols] = draw
                if len(self.draws)>6: self.draws = {(area, cols):draw}
            layer = Gtk.Snapshot()
            bounds = Graphene.Rect().init(0,0,*size)
            # A lens-corrected crop may need pixels outside the same rectangle on the
            # stored raster. Its output is clipped in corrected coordinates by the viewer.
            clip = None if perspective or lens_field.active or domain == (0, 0, *size) else Graphene.Rect().init(*domain)
            tracked = _placement_matrix(placement) if placement and len(placement) == 9 else None
            for path,matrix in draw[1]:
                layer.push_fill(path,Gsk.FillRule.WINDING)
                layer.save(); layer.transform(matrix)
                if placement and len(placement) == 3:
                    layer.translate(Graphene.Point().init(placement[1], placement[2])); layer.scale(placement[0], placement[0])
                if clip is not None: layer.push_clip(clip)
                if tracked is not None: layer.transform(tracked)
                layer.append_texture(texture,bounds)
                if clip is not None: layer.pop()
                layer.restore(); layer.pop()
            node = layer.to_node(); self.nodes[area] = (node_key,node)
            # Only currently displayed source/output/export surfaces retain a node.
            if len(self.nodes)>3: self.nodes = {area:self.nodes[area]}
        node = self.nodes[area][1]
        if node is None:
            return  # A fully uncovered transform leaves only the viewer's black background.
        if not moving_crop:
            return snapshot.append_node(node)
        x, y, zx, zy = projection
        snapshot.push_clip(viewport)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.scale(zx, zy)
        snapshot.append_node(node)
        snapshot.restore()
        snapshot.pop()

    @staticmethod
    def _covers(h, domain, pan_rect, placement):
        """Whether the affine map shows source pixels (within half a pixel) at every corner of the output frame."""
        ox, oy, w, height = domain
        bx, by, bw, bh = pan_rect or domain
        # A tracked crop can sample outside the original crop. The clip belongs
        # to the stabilized canvas, not the raw texture beneath it.
        z, px, py = placement if placement and len(placement) == 3 else (1., 0., 0.)
        inverse = inverse_matrix(h)
        for cx, cy in ((0, 0), (w, 0), (w, height), (0, height)):
            x, y = bx + cx * bw / w, by + cy * bh / height
            qx = ((inverse[0] * x + inverse[1] * y + inverse[2]) / inverse[8] - px) / z
            qy = ((inverse[3] * x + inverse[4] * y + inverse[5]) / inverse[8] - py) / z
            if not (ox - .5 <= qx <= ox + w + .5 and oy - .5 <= qy <= oy + height + .5):
                return False
        return True

    @staticmethod
    def _append_flat(snapshot, texture, size, h, sx, sy, tx, ty, domain, pan_rect, placement):
        """The mesh's map as one node: screen = view(pan(H(placement(q)))), with H affine (source → output)."""
        ox, oy, w, height = domain
        bx, by, bw, bh = pan_rect or domain
        snapshot.save()
        snapshot.translate(Graphene.Point().init(tx, ty)); snapshot.scale(sx, sy)
        snapshot.translate(Graphene.Point().init(ox, oy)); snapshot.scale(w / bw, height / bh)
        snapshot.translate(Graphene.Point().init(-bx, -by))
        snapshot.transform(_placement_matrix(h))
        if placement and len(placement) == 3:
            snapshot.translate(Graphene.Point().init(placement[1], placement[2])); snapshot.scale(placement[0], placement[0])
        snapshot.push_clip(Graphene.Rect().init(*domain))   # the mesh's clip: the framing domain in texture space
        if placement and len(placement) == 9:
            snapshot.transform(_placement_matrix(placement))
        snapshot.append_texture(texture, Graphene.Rect().init(0, 0, *size))
        snapshot.pop()
        snapshot.restore()

    def _screen_pieces(self, sx, sy, tx, ty):
        """Clip path and texture matrix per triangle for one view; independent of the frame shown."""
        pieces = []
        for points,a in self.triangles:
            screen = [(tx+px*sx,ty+py*sy) for px,py in points]
            # Overlap subpixel display clips to avoid antialias seams between adjacent triangles.
            center = tuple(sum(p[i] for p in screen)/3 for i in (0,1))
            distance = min(abs((screen[(i+1)%3][0]-p[0])*(center[1]-p[1])-
                               (screen[(i+1)%3][1]-p[1])*(center[0]-p[0])) /
                           max(1e-8,hypot(screen[(i+1)%3][0]-p[0],screen[(i+1)%3][1]-p[1]))
                           for i,p in enumerate(screen))
            factor = 1 + .75/max(distance,1e-8)
            expanded = [(center[0]+(x-center[0])*factor,center[1]+(y-center[1])*factor) for x,y in screen]
            path = Gsk.PathBuilder.new(); path.move_to(*expanded[0])
            for p in expanded[1:]: path.line_to(*p)
            path.close()
            # Lens tiles already compose all geometry; Warp-only tiles retain the exact affine matrix.
            aa,bb,cc = (sx*a[i] for i in range(3)); cc += tx
            dd,ee,ff = (sy*a[i+3] for i in range(3)); ff += ty
            matrix = _affine(aa,bb,cc,dd,ee,ff)
            pieces.append((path.to_path(),matrix))
        return tuple(pieces)
