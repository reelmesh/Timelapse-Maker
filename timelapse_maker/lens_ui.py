"""Explicit calibrated profile selection and independent manual lens correction."""
from dataclasses import replace
from math import isfinite
from gi.repository import Gtk
from .window_lifetime import own_controller
from .export_ui import Choice
from .palette import GUIDE, rgba
from .lens import camera_choices, camera_lenses, lens_choices, select_lens_profile, matched_lens_name, validate_lens


def _label(text, widget=None):
    """Inspector form label: dim 96 px column, wraps instead of widening the column."""
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=12, width_request=96,
                     mnemonic_widget=widget, css_classes=['form-label'])


class LensEditor(Gtk.Box):
    def __init__(self,owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=8,css_classes=['inspector-form'])
        self.owner=owner;self._syncing=False;self.pending={};self.profiles={};self._metadata_key=None;self._focal=None;self.profile_names={}
        form=Gtk.Grid(row_spacing=6,column_spacing=8)
        self.cameras={str(i):c for i,c in enumerate(camera_choices())}
        self.camera_profile=Choice({'none':'Choose camera…',**{k:f"{c['maker']} {c['model']}" for k,c in self.cameras.items()}})
        self.camera_profile.caption.set_max_width_chars(22)
        self._scroll_choices(self.camera_profile)
        self.camera_profile.connect('changed',lambda *_:self.camera_changed())
        form.attach(_label('Camera',self.camera_profile),0,0,1,1);form.attach(self.camera_profile,1,0,1,1)
        self.profile=Choice({'none':'Select lens profile…'})
        self.profile.caption.set_max_width_chars(22)
        self.profile.connect('changed',lambda *_:self.selection_changed())
        form.attach(_label('Lens',self.profile),0,1,1,1);form.attach(self.profile,1,1,1,1)
        self.focal=Gtk.Entry(width_chars=7,max_width_chars=7)
        self.focal.connect('changed',lambda w:self.typed(w,'focal'))
        self.focal.connect('activate',lambda *_:self.finish_entry())
        focus=Gtk.EventControllerFocus();focus.connect('leave',lambda *_:self.finish_entry());own_controller(self.focal, focus)
        form.attach(_label('Focal length · mm',self.focal),0,2,1,1);form.attach(self.focal,1,2,1,1)
        self.focal.set_halign(Gtk.Align.START)
        self.crop=Gtk.Label(css_classes=['dim-label'],xalign=0,wrap=True);form.attach(self.crop,1,3,1,1)
        self.apply_profile=Gtk.Button(label='Apply profile',halign=Gtk.Align.START)
        self.apply_profile.connect('clicked',lambda *_:self.commit_profile());form.attach(self.apply_profile,1,4,1,1)
        # darktable-style corrections from the applied profile: each switchable, each with a 0–200 % strength.
        self.strengths={}
        for row,(field,label,toggle,tip) in enumerate((
                ('lens_distortion_strength','Distortion',None,'Strength of the profile distortion correction'),
                ('lens_vignetting_strength','Vignetting','lens_vignetting_enabled','Brightens dark corners using the profile vignetting calibration'),
                ('lens_tca_strength','Colour fringing','lens_tca_enabled','Aligns red and blue edges using the profile chromatic-aberration calibration')),5):
            if toggle:
                check=Gtk.CheckButton(label=label,tooltip_text=tip)
                check.connect('toggled',lambda w,t=toggle:self.change(**{t:w.get_active()}))
                setattr(self,toggle.removeprefix('lens_'),check);form.attach(check,0,row,1,1)
            else:form.attach(Gtk.Label(label=label,tooltip_text=tip,xalign=0),0,row,1,1)
            scale=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,0,2,.05)
            scale.set_hexpand(True);scale.set_draw_value(False);scale.add_mark(1,Gtk.PositionType.BOTTOM,None)
            scale.set_tooltip_text(tip+' (100 % = calibrated)')
            scale.update_property([Gtk.AccessibleProperty.LABEL],[label+' strength'])
            scale.connect('value-changed',lambda w,f=field:self.change(**{f:round(w.get_value(),2)}))
            self.strengths[field]=scale;form.attach(scale,1,row,1,1)
        self.auto_scale=Gtk.CheckButton(label='Auto scale',
            tooltip_text='Enlarges the corrected image just enough to hide empty borders')
        self.auto_scale.connect('toggled',lambda w:self.change(lens_auto_scale=w.get_active()))
        form.attach(self.auto_scale,0,8,2,1)
        self.enabled=Gtk.CheckButton(label='Add manual correction',margin_top=6,
            tooltip_text='Adds the manual distortion amount on top of any applied profile')
        self.enabled.connect('toggled',lambda w:self.change(lens_manual_enabled=w.get_active()));form.attach(self.enabled,0,9,2,1)
        self.slider=Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL,-.25,.25,.005)
        self.slider.set_hexpand(True);self.slider.set_draw_value(False)
        self.slider.connect('value-changed',lambda w:self.change(lens_manual_amount=w.get_value()))
        self.amount=Gtk.Entry(width_chars=7,max_width_chars=7)
        self.amount.connect('changed',self.typed);self.amount.connect('activate',lambda *_:self.finish_entry())
        focus=Gtk.EventControllerFocus();focus.connect('leave',lambda *_:self.finish_entry());own_controller(self.amount, focus)
        row=Gtk.Box(spacing=8);row.append(self.slider);row.append(self.amount)
        form.attach(_label('Amount',self.amount),0,10,1,1);form.attach(row,1,10,1,1)
        self.grid=Gtk.CheckButton(label='Grid');self.grid.set_active(True)
        self.grid.connect('toggled',lambda *_:owner._redraw_viewers());form.attach(self.grid,0,11,2,1)
        self.append(form)
        self.camera=Gtk.Label(css_classes=['dim-label'],wrap=True,xalign=0,max_width_chars=34);self.append(self.camera)
        self.notice=Gtk.Label(wrap=True,xalign=0,max_width_chars=34);self.append(self.notice)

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
            validate_lens(replace(model.apply(self.owner._settings()),straighten_enabled=False,transform_enabled=False),self.owner._preview_size,metadata=self.owner._preview_metadata or {})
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
        # Profiles are resolved lazily for the chosen lens only: interpolation makes each one ~2 ms,
        # and a camera can list ~180 lenses, which stalled playback when all were resolved per frame.
        self.profiles=_LazyProfiles(self,camera)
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
                try:validate_lens(replace(self.owner._settings(),lens_profile=candidate,straighten_enabled=False,transform_enabled=False),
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
            key=tuple(metadata.get(k) for k in ('camera_make','camera_model','lens','focal_length_mm','aperture')),size,model.lens_profile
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
            profile=model.lens_profile
            has={'lens_distortion_strength':profile is not None,
                 'lens_vignetting_strength':getattr(profile,'vignetting',None) is not None,
                 'lens_tca_strength':getattr(profile,'tca',None) is not None}
            for field,scale in self.strengths.items():
                scale.set_value(getattr(model,field,1.))
            self.vignetting_enabled.set_active(model.lens_vignetting_enabled)
            self.tca_enabled.set_active(model.lens_tca_enabled)
            self.vignetting_enabled.set_sensitive(available and has['lens_vignetting_strength'])
            self.tca_enabled.set_sensitive(available and has['lens_tca_strength'])
            self.strengths['lens_distortion_strength'].set_sensitive(available and has['lens_distortion_strength'])
            self.strengths['lens_vignetting_strength'].set_sensitive(available and has['lens_vignetting_strength'] and model.lens_vignetting_enabled)
            self.strengths['lens_tca_strength'].set_sensitive(available and has['lens_tca_strength'] and model.lens_tca_enabled)
            for check,key,what in ((self.vignetting_enabled,'lens_vignetting_strength','vignetting'),(self.tca_enabled,'lens_tca_strength','chromatic-aberration')):
                if not has[key]:check.set_tooltip_text(f'The applied profile has no {what} calibration' if profile else 'Apply a lens profile first')
            self.auto_scale.set_active(model.lens_auto_scale)
            self.auto_scale.set_sensitive(available and (profile is not None or model.lens_manual_enabled))
            self.camera.set_label(' · '.join(str(metadata[k]) for k in ('camera','focal_length') if metadata.get(k)) or 'Camera and focal length unavailable')
        finally:self._syncing=False
        self.selection_changed()

    def draw_grid(self,ctx,x,y,w,h):
        if not self.grid.get_active():return
        ctx.set_source_rgba(*rgba(GUIDE,.35));ctx.set_line_width(1)
        for n in range(1,8):
            ctx.move_to(x+w*n/8,y);ctx.line_to(x+w*n/8,y+h)
            ctx.move_to(x,y+h*n/8);ctx.line_to(x+w,y+h*n/8)
        ctx.stroke()


class _LazyProfiles(dict):
    """Dict of lens-choice key -> resolved LensProfile, filled on first lookup; missing calibrations stay absent."""
    def __init__(self,editor,camera):
        super().__init__();self.editor,self.camera,self.failed=editor,camera,set()

    def _resolve(self,key):
        editor,camera=self.editor,self.camera
        name=editor.profile_names.get(key)
        if dict.__contains__(self,key) or key in self.failed or not (camera and name and editor._focal) or editor.owner.preview_pixbuf is None:
            return
        try:
            self[key]=select_lens_profile(f"{camera['maker']} {camera['model']}",name,editor._focal,editor.owner._preview_size,
                                          aperture=(editor.owner._preview_metadata or {}).get('aperture'))
        except ValueError:self.failed.add(key)

    def get(self,key,default=None):
        self._resolve(key);return dict.get(self,key,default)

    def __getitem__(self,key):
        self._resolve(key);return dict.__getitem__(self,key)

    def __contains__(self,key):
        self._resolve(key);return dict.__contains__(self,key)

    def __bool__(self):
        self._resolve(self.editor.profile.get_active_id());return dict.__len__(self)>0
