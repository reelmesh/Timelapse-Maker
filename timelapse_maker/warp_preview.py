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
        self.geometries = {}

    def clear(self):
        self.geometry_key = None; self.triangles = (); self.nodes.clear(); self.geometries.clear()

    def append(self, snapshot, area, texture, settings, size, h, sx, sy, tx, ty, pan_rect=None):
        from .framing_pipeline import framing_domain
        domain = framing_domain(settings, size)
        key = Warp.of(settings), Lens.of(settings), size, h, domain, pan_rect
        if key not in self.geometries:
            field = compile_warp(settings, size)
            lens_field = compile_lens(settings, size)
            inverse = inverse_matrix(h)
            ox, oy, w, height = domain
            bx, by, bw, bh = pan_rect or domain
            # shortcut: display-only tessellation; native inspection/export use exact RGB16 sampling.
            cols, rows = 40, min(40, max(8, round(40*height/w)))
            cw, ch = w/cols, height/rows
            def source_at(x, y):
                x, y = field.inverse(x, y)
                x, y = bx+x*bw/w, by+y*bh/height
                d = inverse[6]*x+inverse[7]*y+inverse[8]
                x, y = ((inverse[0]*x+inverse[1]*y+inverse[2])/d,
                        (inverse[3]*x+inverse[4]*y+inverse[5])/d)
                valid = ox <= x <= ox+w and oy <= y <= oy+height
                if settings.straighten_auto_fill:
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
            if len(self.geometries)>=3:self.geometries.clear()
            self.geometries[key] = tuple(triangles)
        self.triangles = self.geometries[key]; self.geometry_key = key
        transform = (1.,0.,0.,0.,1.,0.,0.,0.,1.)
        node_key = texture,h,sx,sy,tx,ty,key
        cached = self.nodes.get(area)
        if cached is None or cached[0] != node_key:
            layer = Gtk.Snapshot()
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
                layer.push_fill(path.to_path(),Gsk.FillRule.WINDING)
                # Lens tiles already compose all geometry; Warp-only tiles retain the exact projective matrix.
                m = tuple(sum(a[row*3+k]*transform[k*3+col] for k in range(3)) for row in range(2) for col in range(3)) + transform[6:]
                aa,bb,cc = (sx*m[i]+tx*m[i+6] for i in range(3))
                dd,ee,ff = (sy*m[i+3]+ty*m[i+6] for i in range(3))
                matrix = Graphene.Matrix().init_from_float([aa,dd,0,m[6],bb,ee,0,m[7],0,0,1,0,cc,ff,0,m[8]])
                layer.save(); layer.transform_matrix(matrix)
                layer.append_texture(texture,Graphene.Rect().init(0,0,*size)); layer.restore(); layer.pop()
            node = layer.to_node(); self.nodes[area] = (node_key,node)
            # Only currently displayed source/output/export surfaces retain a node.
            if len(self.nodes)>3: self.nodes = {area:self.nodes[area]}
        snapshot.append_node(self.nodes[area][1])
