"""Explicit calibrated profile selection and independent manual lens correction."""
from dataclasses import replace
from math import isfinite
from gi.repository import Gtk
from .export_ui import Choice
from .lens import camera_choices, camera_lenses, lens_choices, select_lens_profile, matched_lens_name, validate_lens


class LensEditor(Gtk.Box):
    def __init__(self,owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=8,halign=Gtk.Align.CENTER)
        self.owner=owner;self._syncing=False;self.pending={};self.profiles={};self._metadata_key=None;self._focal=None;self.profile_names={}
        row=Gtk.Box(spacing=8,halign=Gtk.Align.CENTER)
        self.cameras={str(i):c for i,c in enumerate(camera_choices())}
        self.camera_profile=Choice({'none':'Choose camera…',**{k:f"{c['maker']} {c['model']}" for k,c in self.cameras.items()}})
        self.camera_profile.set_hexpand(False);self.camera_profile.caption.set_max_width_chars(22)
        self._scroll_choices(self.camera_profile)
        self.camera_profile.connect('changed',lambda *_:self.camera_changed())
        row.append(Gtk.Label(label='Camera'));row.append(self.camera_profile)
        details=Gtk.Box(spacing=8,halign=Gtk.Align.CENTER)
        details.append(Gtk.Label(label='Focal length · mm'))
        self.focal=Gtk.Entry(width_chars=7,max_width_chars=7)
        self.focal.connect('changed',lambda w:self.typed(w,'focal'))
        self.focal.connect('activate',lambda *_:self.finish_entry())
        focus=Gtk.EventControllerFocus();focus.connect('leave',lambda *_:self.finish_entry());self.focal.add_controller(focus)
        details.append(self.focal)
        self.crop=Gtk.Label(css_classes=['dim-label']);details.append(self.crop)
        row.append(Gtk.Label(label='Lens'))
        self.profile=Choice({'none':'Select lens profile…'});self.profile.set_hexpand(False)
        self.profile.caption.set_max_width_chars(26)
        self.profile.connect('changed',lambda *_:self.selection_changed())
        row.append(self.profile)
        self.apply_profile=Gtk.Button(label='Apply profile')
        self.apply_profile.connect('clicked',lambda *_:self.commit_profile());details.append(self.apply_profile)
        self.enabled=Gtk.CheckButton(label='Add manual correction',margin_start=8,
            tooltip_text='Adds the manual distortion amount on top of any applied profile')
        self.enabled.connect('toggled',lambda w:self.change(lens_manual_enabled=w.get_active()));row.append(self.enabled)
        self.slider=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,-.25,.25,.005)
        self.slider.set_size_request(180,-1);self.slider.set_draw_value(False)
        self.slider.connect('value-changed',lambda w:self.change(lens_manual_amount=w.get_value()));row.append(self.slider)
        self.amount=Gtk.Entry(width_chars=7,max_width_chars=7)
        self.amount.connect('changed',self.typed);self.amount.connect('activate',lambda *_:self.finish_entry())
        focus=Gtk.EventControllerFocus();focus.connect('leave',lambda *_:self.finish_entry());self.amount.add_controller(focus)
        row.append(self.amount)
        self.grid=Gtk.CheckButton(label='Grid',margin_start=8);self.grid.set_active(True)
        self.grid.connect('toggled',lambda *_:owner._redraw_viewers());row.append(self.grid)
        self.append(row)
        self.append(details)
        self.camera=Gtk.Label(css_classes=['dim-label'],wrap=True);self.append(self.camera)
        self.notice=Gtk.Label(wrap=True);self.append(self.notice)

    def visible(self):return self.owner.tabs['Framing'].get_active() and self.owner.framing_tool.get_active_id()=='lens'

    @staticmethod
    def _scroll_choices(widget):
        rows=widget.menu.get_child()
        if isinstance(rows,Gtk.ScrolledWindow):return
        widget.menu.set_child(None)
        widget.menu.set_child(Gtk.ScrolledWindow(child=rows,max_content_height=300,
            propagate_natural_height=True,hscrollbar_policy=Gtk.PolicyType.NEVER))

    def typed(self,widget,field='amount'):
        if not self._syncing:self.pending[field]=widget.get_text();self.owner._refresh_document_state()

    def finish_entry(self):
        if not self.pending:return True
        entries,self.pending=self.pending,{}
        try:
            if 'focal' in entries:
                value=float(entries['focal'])
                if not isfinite(value) or not 0<value<=10000:raise ValueError('Focal length must be between 0 and 10000 mm.')
                self._focal=value;self.refresh_profiles()
            if 'amount' in entries:return self.apply(replace(self.owner._lens,lens_manual_amount=float(entries['amount'])))
            self.selection_changed();return True
        except ValueError as error:self.owner._toast(str(error));self.sync();return False

    def change(self,**values):
        if self._syncing or not self.finish_entry():return
        try:self.apply(replace(self.owner._lens,**values))
        except ValueError as error:self.owner._toast(str(error));self.sync()

    def apply(self,model):
        self.owner.play_button.set_active(False)
        try:
            validate_lens(replace(model.apply(self.owner._settings()),straighten_enabled=False),self.owner._preview_size,metadata=self.owner._preview_metadata or {})
            self.owner._lens=model;self.owner._commit_project_from_ui();self.owner._redraw_viewers();self.sync();return True
        except ValueError as error:self.owner._toast(str(error));self.sync();return False

    def camera_changed(self):
        if self._syncing or not self.finish_entry():return
        self.refresh_profiles();self.selection_changed()

    def refresh_profiles(self,selected=None):
        camera=self.cameras.get(self.camera_profile.get_active_id())
        previous=self.profile_names.get(self.profile.get_active_id()) if selected is None else selected
        if camera and previous:previous=matched_lens_name(camera,previous) or previous
        names=camera_lenses(camera) if camera else ()
        self.profile_names={str(i):name for i,name in enumerate(names)}
        self.profiles={}
        if camera and self._focal and self.owner.preview_pixbuf is not None:
            for key,name in self.profile_names.items():
                try:
                    self.profiles[key]=select_lens_profile(f"{camera['maker']} {camera['model']}",name,self._focal,self.owner._preview_size)
                except ValueError:pass
        syncing=self._syncing;self._syncing=True
        try:
            self.profile.set_choices({'none':'No lens profile',**self.profile_names})
            self._scroll_choices(self.profile)
            self.profile.set_active_id(next((k for k,name in self.profile_names.items() if name==previous),'none'))
            self.profile.caption.set_label(self.profile.choices[self.profile.get_active_id()])
            self.crop.set_label(f"Crop factor · {camera['crop']:g}×" if camera else 'Crop factor from camera')
        finally:self._syncing=syncing

    def selection_changed(self):
        if self._syncing:return
        available=self.owner.preview_pixbuf is not None and self.owner.active_ref is not None
        key=self.profile.get_active_id();candidate=self.profiles.get(key)
        error=''
        if key!='none':
            if candidate is None:
                error='No calibration at this focal length. Choose a calibrated focal length or use manual distortion.'
            else:
                try:validate_lens(replace(self.owner._settings(),lens_profile=candidate,straighten_enabled=False),
                    self.owner._preview_size,metadata=self.owner._preview_metadata or {})
                except ValueError as exc:error=str(exc)
        self.apply_profile.set_sensitive(available and not error and candidate!=self.owner._lens.lens_profile)
        self.apply_profile.set_tooltip_text(error or 'Apply this camera/lens choice explicitly, even if photo metadata is missing or different')
        metadata=self.owner._preview_metadata or {}
        if error:message=error
        elif self.owner._lens.lens_profile:
            applied=self.owner._lens.lens_profile
            message='Applied: '+applied.label
            if not any(applied.coefficients):message+=' · Calibration specifies zero distortion at this focal length.'
            if applied.geometry=='center_crop':message+=' · Centred sensor crop.'
        elif candidate and candidate.geometry=='center_crop':
            message='Explicit selection uses a centred crop of the calibrated sensor; off-centre or stretched images need manual correction.'
        elif not metadata.get('lens'):
            message='Lens model is missing from this photo. Choose the camera and lens, then Apply profile to use your explicit selection.'
        else:message='Choose a calibrated profile, then Apply profile. Manual distortion remains available.'
        if not available:message='Choose a sequence to inspect lens profiles.'
        self.notice.set_label(message)

    def commit_profile(self):
        if not self.finish_entry():return
        self.selection_changed()
        if self.apply_profile.get_sensitive():self.change(lens_profile=self.profiles.get(self.profile.get_active_id()))

    def sync(self):
        if self._syncing or self.pending:return
        self._syncing=True
        try:
            model=self.owner._lens;metadata=self.owner._preview_metadata or {};size=self.owner._preview_size
            available=self.owner.preview_pixbuf is not None and self.owner.active_ref is not None
            key=id(self.owner._preview_metadata),size,model.lens_profile
            if key!=self._metadata_key:
                saved=model.lens_profile
                camera=next((k for k,c in self.cameras.items() if
                    (saved and f"{c['maker']} {c['model']}"==saved.camera) or
                    (not saved and (c['maker'].casefold(),c['model'].casefold())==(str(metadata.get('camera_make','')).casefold(),str(metadata.get('camera_model','')).casefold()))),'none')
                self.camera_profile.set_active_id(camera)
                self._focal=saved.focal if saved else metadata.get('focal_length_mm')
                self.focal.set_text(f'{self._focal:g}' if self._focal else '')
                self.refresh_profiles(saved.lens if saved else metadata.get('lens'))
                self._metadata_key=key
            self.focal.set_text(f'{self._focal:g}' if self._focal else '')
            self.camera_profile.set_sensitive(available);self.focal.set_sensitive(available)
            self.profile.set_sensitive(available)
            self.profile.set_tooltip_text(self.profile_names.get(self.profile.get_active_id(),'Select a calibrated lens model'))
            self.enabled.set_active(model.lens_manual_enabled);self.enabled.set_sensitive(available)
            self.slider.set_value(model.lens_manual_amount);self.slider.set_sensitive(available)
            self.amount.set_text(f'{model.lens_manual_amount:+.3f}');self.amount.set_sensitive(available)
            self.camera.set_label(' · '.join(str(metadata[k]) for k in ('camera','focal_length') if metadata.get(k)) or 'Camera and focal length unavailable')
        finally:self._syncing=False
        self.selection_changed()

    def draw_grid(self,ctx,x,y,w,h):
        if not self.grid.get_active():return
        ctx.set_source_rgba(.85,.93,.8,.35);ctx.set_line_width(1)
        for n in range(1,8):
            ctx.move_to(x+w*n/8,y);ctx.line_to(x+w*n/8,y+h)
            ctx.move_to(x,y+h*n/8);ctx.line_to(x+w,y+h*n/8)
        ctx.stroke()
