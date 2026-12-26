"""Advanced Deliver controls. Codec presets remain the starting point."""
from gi.repository import Gtk

from .window_lifetime import own_controller
from .delivery_options import ADVANCED_FIELDS, AV1, ENCODER_FIELDS, RANGES, VP9, choices
from .engine import CODECS, RenderSettings
from .export_ui import Choice


_LABELS = {
    "rate_control": "Rate control", "bitrate_kbps": "Bitrate (kb/s)", "target_mib": "Target (MiB)",
    "two_pass": "Two passes", "enc_speed": "Speed", "enc_tune": "Tuning",
    "enc_profile": "Profile limit", "enc_level": "Level", "scale_algorithm": "Resampling",
    "sharpen": "Sharpen (%)", "output_colour": "Colour", "output_range": "Range",
    "metadata_mode": "Metadata", "metadata_comment": "Comment",
}
_NAMES = {
    "": "Automatic", "size": "Target size", "workflow": "Workflow comment", "none": "Remove comment",
    "custom": "Custom comment", "source": "Keep source colour", "tag-srgb": "Tag only · sRGB",
    "tag-bt709": "Tag only · Rec. 709", "convert-bt709": "sRGB → Rec. 709", "neighbor": "Nearest neighbour",
    "auto": "Automatic", "psnr": "PSNR", "ssim": "SSIM", "stillimage": "Still image",
    "zerolatency": "Zero latency", "fastdecode": "Fast decode",
}


class DeliveryOptions(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.owner = owner
        self.loading = True
        self.codec_id = None
        self.controls = {}
        self.rows = {}
        for name, title in _LABELS.items():
            row = self.rows[name] = Gtk.Box(spacing=8)
            self.append(row)
            if name in RANGES:
                widget = Gtk.SpinButton.new_with_range(*RANGES[name], 1)
                widget.connect('value-changed', self._change, name)
            elif name == 'two_pass':
                widget = Gtk.Switch(valign=Gtk.Align.CENTER)
                widget.connect('notify::active', lambda *_: self._change(None, 'two_pass'))
            elif name == 'metadata_comment':
                widget = Gtk.Entry(max_length=2048, width_chars=10, hexpand=True, placeholder_text='Public comment')
                widget.connect('activate', self._change, name)
                focus = Gtk.EventControllerFocus()
                focus.connect('leave', self._change, name)
                own_controller(widget, focus)
            else:
                widget = Choice({})
                widget.connect('changed', self._change, name)
            self.controls[name] = widget
            row.append(Gtk.Label(label=title, xalign=0, hexpand=True, mnemonic_widget=widget))
            row.append(widget)
        self.note = Gtk.Label(wrap=True, xalign=0, css_classes=['dim-label'])
        self.append(self.note)
        details = Gtk.Expander(label='Encoder support')
        self.details = Gtk.Label(wrap=True, xalign=0, margin_top=8, max_width_chars=32)
        details.set_child(self.details)
        self.append(details)
        self.sync(RenderSettings())

    def set_linked(self, linked):
        for name, row in self.rows.items():
            row.set_sensitive(not linked or name in ENCODER_FIELDS)

    def sync(self, settings):
        self.loading = True
        try:
            self.codec_changed(settings.codec_id)
            for name in ADVANCED_FIELDS:
                value = getattr(settings, name)
                widget = self.controls[name]
                if name in RANGES:
                    widget.set_value(value)
                elif name == 'two_pass':
                    widget.set_active(value)
                elif name == 'metadata_comment':
                    widget.set_text(value)
                else:
                    widget.set_active_id(value)
            self._refresh()
        finally:
            self.loading = False

    def codec_changed(self, codec_id):
        """Keep compatible values, reset controls unavailable on the destination encoder."""
        if self.codec_id == codec_id:
            return
        previous = self.loading
        self.loading = True
        try:
            self.codec_id = codec_id
            for name, options in choices(codec_id).items():
                widget = self.controls[name]
                active = widget.get_active_id()
                widget.set_choices({o: _NAMES.get(o, o.capitalize()) for o in options})
                widget.set_active_id(active if active in options else options[0])
                self.rows[name].set_visible(len(options) > 1)
            self._refresh()
        finally:
            self.loading = previous

    def values(self):
        values = {}
        for name, widget in self.controls.items():
            if name in RANGES:
                values[name] = widget.get_value_as_int()
            elif name == 'two_pass':
                values[name] = widget.get_active()
            elif name == 'metadata_comment':
                values[name] = widget.get_text()
            else:
                values[name] = widget.get_active_id()
        return values

    def _refresh(self):
        rate = self.controls['rate_control'].get_active_id()
        self.rows['bitrate_kbps'].set_visible(rate == 'bitrate')
        self.rows['target_mib'].set_visible(rate == 'size')
        two_pass = self.codec_id in VP9 and rate != 'quality'
        self.rows['two_pass'].set_visible(two_pass)
        if not two_pass:
            self.controls['two_pass'].set_active(False)
        custom = self.controls['metadata_mode'].get_active_id() == 'custom'
        self.rows['metadata_comment'].set_visible(custom)
        hints = []
        if rate == 'size':
            hints.append('Target size estimates the video bitrate. Actual file size varies with the scene.')
        colour = self.controls['output_colour'].get_active_id()
        if colour.startswith('tag-'):
            hints.append('Only the colour tags change. Pixels retain their existing transfer curve.')
        elif colour == 'convert-bt709':
            hints.append('Converts sRGB values to the Rec. 709 transfer curve before encoding.')
        if custom:
            hints.append('The public comment replaces the workflow summary. Press Enter to apply.')
        self.note.set_label(' '.join(hints))
        self.note.set_visible(bool(hints))
        codec = CODECS[self.codec_id]
        support = []
        if codec.hardware:
            support.append('NVIDIA NVENC requires a supported GPU, matching driver and enforced memory limit. '
                           'If the encoder cannot open, choose the software profile.')
        elif self.codec_id in AV1:
            support.append('AV1 uses the CPU. High resolutions and 12-bit output can take longer. '
                           'Choose VP9 for another WebM option.')
        else:
            support.append('This profile uses the CPU for encoding. Image processing and decoding have separate settings.')
        if self.codec_id in VP9:
            support.append('For two passes, choose Bitrate or Target size. Statistics stay in memory for up to 50,000 frames.')
        elif codec.crf is None:
            support.append('The selected format and profile determine quality. No separate bitrate or second pass is available.')
        else:
            support.append('Two passes are available for VP9 at a target bitrate or size.')
        if self.codec_id == 'h264_mp4':
            support.append('Use Automatic for both profile and level at CRF 0. A level can limit frame size, rate and bitrate.')
        else:
            support.append('Select a different profile above to change bit depth or chroma sampling, where available.')
        support.append('This build has no qualified AMD, Intel or hardware AV1 encoder. '
                       'Software encoding is available without a GPU.')
        self.details.set_label('\n\n'.join(support))

    def _change(self, _widget, name):
        if self.loading or self.owner._applying_project:
            return
        self.loading = True
        try:
            self._refresh()
        finally:
            self.loading = False
        if name == 'metadata_mode' and self.rows['metadata_comment'].get_visible():
            self.controls['metadata_comment'].grab_focus()
            if not self.controls['metadata_comment'].get_text().strip():
                return
        self.owner._commit_project_from_ui()
        self.owner._refresh_delivery()
        if name in ('scale_algorithm', 'sharpen', 'output_colour', 'output_range'):
            self.owner._update_preview()
