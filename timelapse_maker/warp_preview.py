"""Bounded tessellation for the existing RGB8 display texture; native output is authoritative."""
from math import hypot
import gi
gi.require_version('Gsk', '4.0')
from gi.repository import Graphene, Gsk, Gtk
from .project import Lens, Warp
from .lens import compile_lens
from .straighten import inverse_matrix
from .warp import compile_warp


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
        """``placement`` (z, tx, ty) draws the texture at ``z·s + t`` in source space (Stabilize's per-frame shift),
        so the mesh and its clip paths stay cached while scrubbing; new paths every frame stall GTK's renderer.

        Without a Lens or Warp field the geometry is one affine map: a single transformed texture, exact wherever it
        covers the frame (Level's clamped border needs the mesh only where it does not). Otherwise
        ``coarse`` (the playhead is moving) draws a 10-column mesh instead of 40: GTK rasterises every triangle's
        clip path on its own thread, and 3,200 of them per frame stalled scrubbing for seconds on the Intel iGPU."""
        from .framing_pipeline import framing_domain
        domain = framing_domain(settings, size)
        key = Warp.of(settings), Lens.of(settings), size, h, domain, pan_rect
        if key not in self.fields:
            from .transform import geometry_border
            field, lens_field = compile_warp(settings, size), compile_lens(settings, size)
            clamp = settings.straighten_auto_fill and geometry_border(settings, size) == 'clamp'
            affine = not field.anchors and not lens_field.active and h[6] == h[7] == 0 and h[8] > 0
            if len(self.fields) >= 3: self.fields.clear()
            self.fields[key] = field, lens_field, clamp, affine
        field, lens_field, clamp, affine = self.fields[key]
        # Level's clamped border only differs where the map leaves part of the frame without source pixels.
        if affine and (not clamp or self._covers(h, domain, pan_rect, placement)):
            self.triangles = ()
            return self._append_flat(snapshot, texture, size, h, sx, sy, tx, ty, domain, pan_rect, placement)
        cols = 10 if coarse else 40
        if (key, cols) not in self.geometries:
            inverse = inverse_matrix(h)
            ox, oy, w, height = domain
            bx, by, bw, bh = pan_rect or domain
            # shortcut: display-only tessellation; native inspection/export use exact RGB16 sampling.
            rows = min(cols, max(cols // 5, round(cols*height/w)))
            cw, ch = w/cols, height/rows
            # Without Lens, cells may overhang the source: the domain-clipped texture edge draws the border.
            overhang = not lens_field.active
            centre_sign = inverse[6]*(ox+w/2)+inverse[7]*(oy+height/2)+inverse[8] > 0
            def source_at(x, y):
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
                return lens_field.map_point(x,y), valid
            mapped = [[source_at(c*cw,r*ch) for c in range(cols+1)] for r in range(rows+1)]
            triangles = []
            for r in range(rows):
                for c in range(cols):
                    indices = ((r,c),(r,c+1),(r+1,c+1),(r+1,c))
                    for ii in ((0,1,2),(0,2,3)):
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
            clip = Graphene.Rect().init(*key[4])   # the framing domain in source pixels (crop)
            for path,matrix in draw[1]:
                layer.push_fill(path,Gsk.FillRule.WINDING)
                layer.save(); layer.transform_matrix(matrix)
                if placement:
                    layer.translate(Graphene.Point().init(placement[1], placement[2])); layer.scale(placement[0], placement[0])
                layer.push_clip(clip); layer.append_texture(texture,bounds); layer.pop()
                layer.restore(); layer.pop()
            node = layer.to_node(); self.nodes[area] = (node_key,node)
            # Only currently displayed source/output/export surfaces retain a node.
            if len(self.nodes)>3: self.nodes = {area:self.nodes[area]}
        snapshot.append_node(self.nodes[area][1])

    @staticmethod
    def _covers(h, domain, pan_rect, placement):
        """Whether the affine map shows source pixels (within half a pixel) at every corner of the output frame."""
        ox, oy, w, height = domain
        bx, by, bw, bh = pan_rect or domain
        z, px, py = placement or (1., 0., 0.)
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
        a, b, c, d, e, f = (v / h[8] for v in h[:6])
        snapshot.transform_matrix(Graphene.Matrix().init_from_float([a, d, 0, 0, b, e, 0, 0, 0, 0, 1, 0, c, f, 0, 1]))
        if placement:
            snapshot.translate(Graphene.Point().init(placement[1], placement[2])); snapshot.scale(placement[0], placement[0])
        snapshot.push_clip(Graphene.Rect().init(*domain))   # the mesh's clip: the framing domain in texture space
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
            matrix = Graphene.Matrix().init_from_float([aa,dd,0,0,bb,ee,0,0,0,0,1,0,cc,ff,0,1])
            pieces.append((path.to_path(),matrix))
        return tuple(pieces)
