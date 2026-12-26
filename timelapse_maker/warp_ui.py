"""Warp controls and full-canvas handles on the Output viewer."""
from dataclasses import replace
from math import hypot
from gi.repository import Gdk, Gtk
from .window_lifetime import own_controller
from .project import Warp
from .palette import APP, GUIDE, SELECTION, rgba
from .warp import validate_warp


def _label(text, widget=None):
    """Inspector form label: dim 96 px column, wraps instead of widening the column."""
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=12, width_request=96,
                     mnemonic_widget=widget, css_classes=['form-label'])


class WarpEditor(Gtk.Box):
    def __init__(self,owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=8,css_classes=['inspector-form'])
        self.owner=owner; self._syncing=False; self.pending={}; self.selected=(.5,.5); self._drag=None; self._ref=None
        self.counts={}
        self.enabled=Gtk.CheckButton(label='Apply warp',css_classes=['tool-enable'])
        self.enabled.connect('toggled',lambda w:self.change(warp_enabled=w.get_active())); self.append(self.enabled)
        form=Gtk.Grid(row_spacing=6,column_spacing=8)
        for row,(axis,label) in enumerate([('columns','Columns'),('rows','Rows')]):
            entry=Gtk.Entry(width_chars=3,max_width_chars=3,valign=Gtk.Align.CENTER,halign=Gtk.Align.START)
            entry.connect('changed',lambda w,a=axis:self.typed(a,w))
            entry.connect('activate',lambda *_:self.finish_entry())
            focus=Gtk.EventControllerFocus(); focus.connect('leave',lambda *_:self.finish_entry()); own_controller(entry, focus)
            form.attach(_label(label,entry),0,row,1,1); form.attach(entry,1,row,1,1); self.counts[axis]=entry
        form.attach(Gtk.Label(label='2–16 cells each',xalign=0,css_classes=['dim-label']),1,2,1,1)
        self.sliders={}
        for row,(axis,label) in enumerate([('influence','Influence'),('diffusion','Diffusion')],3):
            scale=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,0,100,1); scale.set_hexpand(True)
            scale.set_draw_value(True); scale.set_digits(0); scale.set_value_pos(Gtk.PositionType.RIGHT)
            scale.connect('value-changed',lambda w,a=axis:self.change(**{'warp_'+a:w.get_value()/100}))
            form.attach(_label(label,scale),0,row,1,1); form.attach(scale,1,row,1,1); self.sliders[axis]=scale
        self.show=Gtk.CheckButton(label='Show mesh'); self.show.set_active(True)
        self.show.connect('toggled',lambda *_:owner._redraw_viewers())
        form.attach(_label('Mesh'),0,5,1,1); form.attach(self.show,1,5,1,1)
        form.attach(Gtk.Label(label='Edges pinned',xalign=0,css_classes=['dim-label']),1,6,1,1)
        self.append(form)
        row=Gtk.Box(spacing=8)
        self.reset_point=Gtk.Button(label='Reset point'); self.reset_point.connect('clicked',lambda *_:self.reset(False)); row.append(self.reset_point)
        self.reset_mesh=Gtk.Button(label='Reset mesh'); self.reset_mesh.connect('clicked',lambda *_:self.reset(True)); row.append(self.reset_mesh)
        self.append(row)
        self.notice=Gtk.Label(wrap=True,xalign=0,max_width_chars=34); self.append(self.notice)

    def visible(self):
        return self.owner.tabs['Framing'].get_active() and self.owner.framing_tool.get_active_id()=='warp'

    def typed(self,axis,widget):
        if not self._syncing: self.pending[axis]=widget.get_text(); self.owner._refresh_document_state()

    def finish_entry(self):
        if not self.pending:return True
        entries,self.pending=self.pending,{}
        try:
            values={'warp_'+axis:int(text) for axis,text in entries.items()}
            return self.apply(replace(self.owner._warp,**values))
        except ValueError as error:self.owner._toast(str(error));self.sync();return False

    def change(self,**values):
        if self._syncing or not self.finish_entry():return
        try:self.apply(replace(self.owner._warp,**values))
        except ValueError as error:self.owner._toast(str(error));self.sync()

    def apply(self,model,commit=True):
        self.owner.play_button.set_active(False)
        try:
            validate_warp(model.apply(self.owner._settings()),self.owner._preview_size)
            self.owner._warp=model
            if commit:self.owner._commit_project_from_ui()
            self.owner._redraw_viewers();self.sync();return True
        except ValueError as error:self.owner._toast(str(error));self.sync();return False

    def reset(self,all_points):
        if not self.finish_entry():return
        points=() if all_points else tuple(p for p in self.owner._warp.warp_points if p[:2]!=self.selected)
        self.apply(replace(self.owner._warp,warp_points=points))

    def handles(self):
        model=self.owner._warp
        return [(c/model.warp_columns,r/model.warp_rows) for r in range(1,model.warp_rows) for c in range(1,model.warp_columns)]

    def position(self,anchor):
        point=next((p for p in self.owner._warp.warp_points if p[:2]==anchor),None)
        return (point[0]+point[2],point[1]+point[3]) if point else anchor

    def sync(self):
        if self._syncing or self.pending:return
        self._syncing=True
        try:
            if self._ref!=self.owner.active_ref:self._ref=self.owner.active_ref;self.selected=(.5,.5);self._drag=None
            model=self.owner._warp;available=self.owner.preview_pixbuf is not None and self.owner.active_ref is not None
            for axis,w in self.counts.items():w.set_text(str(getattr(model,'warp_'+axis)));w.set_sensitive(available)
            for axis,w in self.sliders.items():w.set_value(getattr(model,'warp_'+axis)*100);w.set_sensitive(available)
            self.enabled.set_active(model.warp_enabled);self.enabled.set_sensitive(available)
            handles=self.handles()
            if self.selected not in handles:self.selected=handles[len(handles)//2]
            self.reset_point.set_sensitive(available and any(p[:2]==self.selected for p in model.warp_points))
            self.reset_mesh.set_sensitive(available and bool(model.warp_points))
            hidden=sum(p[:2] not in handles for p in model.warp_points)
            message='Output uses the preceding tools’ canvas. Tab selects points; arrows nudge.'
            if hidden:message+=f' {hidden} edited point(s) on other grids included.'
            self.notice.set_label(message)
        finally:self._syncing=False

    def canvas_size(self):
        from .framing_pipeline import framing_domain
        return framing_domain(self.owner._settings(), self.owner._preview_size)[2:]

    def transform(self):
        area=self.owner.output_area
        w,h=self.canvas_size()
        x,y,scale=self.owner._viewer_geometry(area,area.get_width(),area.get_height(),w,h)
        return x,y,scale,scale

    def begin(self,sx,sy):
        self._drag=None
        if not self.finish_entry() or not self.visible() or not self.owner._warp.warp_enabled or not self.show.get_active() or self.owner.preview_pixbuf is None:return
        self.owner.play_button.set_active(False)
        tx,ty,zx,zy=self.transform();w,h=self.canvas_size()
        nearest=min(self.handles(),key=lambda p:hypot(tx+self.position(p)[0]*w*zx-sx,ty+self.position(p)[1]*h*zy-sy))
        px,py=self.position(nearest)
        if hypot(tx+px*w*zx-sx,ty+py*h*zy-sy)>14:return
        self.selected=nearest;self._drag=(px,py,zx,zy,self.owner._warp)
        self.owner.output_area.grab_focus();self.owner._redraw_viewers()

    def set_point(self,position,base=None,commit=True):
        model=base or self.owner._warp;u,v=self.selected
        old=next((p for p in model.warp_points if p[:2]==self.selected),(u,v,0.,0.))
        x=max(min(u-.48/model.warp_columns,u+old[2]),min(max(u+.48/model.warp_columns,u+old[2]),position[0]))
        y=max(min(v-.48/model.warp_rows,v+old[3]),min(max(v+.48/model.warp_rows,v+old[3]),position[1]))
        points=[p for p in model.warp_points if p[:2]!=self.selected]
        if abs(x-u)+abs(y-v)>1e-12:points.append((u,v,x-u,y-v))
        try:return self.apply(replace(model,warp_points=tuple(points)),commit=commit)
        except ValueError as error:self.owner._toast(str(error));self.sync();return False

    def move(self,dx,dy):
        if self._drag:
            px,py,zx,zy,base=self._drag;w,h=self.canvas_size()
            self.set_point((px+dx/zx/w,py+dy/zy/h),base,False)

    def end(self,dx,dy):
        if self._drag:
            self.move(dx,dy);self._drag=None;self.owner._commit_project_from_ui()

    def key(self,key):
        if not self.owner._warp.warp_enabled or self.owner.preview_pixbuf is None or not self.show.get_active():return False
        points=self.handles()
        if key in (Gdk.KEY_Tab,Gdk.KEY_ISO_Left_Tab):
            index=points.index(self.selected)+(1 if key==Gdk.KEY_Tab else -1)
            if not 0<=index<len(points):return False
            self.selected=points[index];self.owner._redraw_viewers();return True
        delta={Gdk.KEY_Left:(-1,0),Gdk.KEY_Right:(1,0),Gdk.KEY_Up:(0,-1),Gdk.KEY_Down:(0,1)}.get(key)
        if delta:
            x,y=self.position(self.selected);w,h=self.canvas_size()
            self.set_point((x+delta[0]/w,y+delta[1]/h));return True
        return False

    def draw(self,ctx,width,height):
        if not self.show.get_active():return
        tx,ty,zx,zy=self.transform();w,h=self.canvas_size();model=self.owner._warp
        ctx.set_source_rgba(*rgba(GUIDE,.8));ctx.set_line_width(1)
        for vertical in (False,True):
            count=model.warp_columns if vertical else model.warp_rows
            other=model.warp_rows if vertical else model.warp_columns
            for i in range(count+1):
                for j in range(other+1):
                    p=(i/count,j/other) if vertical else (j/other,i/count)
                    x,y=self.position(p)
                    if j:ctx.line_to(tx+x*w*zx,ty+y*h*zy)
                    else:ctx.move_to(tx+x*w*zx,ty+y*h*zy)
                ctx.stroke()
        for p in self.handles():
            x,y=self.position(p);x,y=tx+x*w*zx,ty+y*h*zy
            ctx.set_source_rgb(*(SELECTION if p==self.selected else APP))
            ctx.arc(x,y,4,0,6.283185307);ctx.fill_preserve();ctx.set_source_rgb(*(SELECTION if p==self.selected else GUIDE));ctx.stroke()
