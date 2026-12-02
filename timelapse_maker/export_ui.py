"""Delivery widgets; planned-file metadata is read on one bounded worker."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gi.repository import GObject, Gtk, GLib, GdkPixbuf, Gio

from .engine import CODECS, CODEC_FAMILIES, CODEC_PROFILES, TimingMap, output_path, scale_filter, crop_filter
from .project import SequenceRef
from .combined import combined_path
from .rendering import planned_outputs


def format_duration(seconds):
    """Short human duration: "40 s", "2 min", "1 h 05 min"."""
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def eta_text(started, fraction, now):
    """Remaining-time estimate, or None until it is meaningful (≥ 2 % done and ≥ 3 s elapsed)."""
    elapsed = now - started
    if not 0.02 <= fraction <= 1 or elapsed < 3:
        return None
    remaining = elapsed * (1 - fraction) / fraction
    if remaining < 10:
        return "Less than 10 s left"
    # Round coarsely so the label does not flicker every update.
    return f"About {format_duration(round(remaining / 5) * 5 if remaining < 60 else round(remaining / 60) * 60)} left"


class Choice(Gtk.MenuButton):
    __gsignals__ = {'changed': (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, choices):
        super().__init__(hexpand=True)
        self.value = None
        self.choices = {}
        face = Gtk.Box(spacing=12)
        self.caption = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
        face.append(self.caption)
        face.append(Gtk.Image(icon_name='pan-down-symbolic'))
        self.set_child(face)
        self.menu = Gtk.Popover()
        self.set_popover(self.menu)
        self.set_choices(choices)

    def set_choices(self, choices):
        if self.choices == dict(choices):
            return
        self.choices = dict(choices)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for key, label in self.choices.items():
            button = Gtk.Button(label=label, css_classes=['flat'])
            button.connect('clicked', lambda _, k=key: (self.set_active_id(k), self.menu.popdown()))
            rows.append(button)
        self.menu.set_child(rows)

    def get_active_id(self):
        return self.value

    def set_active_id(self, value):
        if value not in self.choices or value == self.value:
            return
        self.value = value
        self.caption.set_label(self.choices[value])
        self.emit('changed')


class ChoiceButtons(Gtk.Box):
    """The same choice contract for a small, always-visible option set."""
    __gsignals__ = {'changed': (GObject.SignalFlags.RUN_FIRST, None, ())}

    def __init__(self, choices):
        super().__init__(spacing=4, css_classes=['tool-tabs'])
        self.value = None
        self.buttons = {}
        for key, label in choices.items():
            button = Gtk.ToggleButton(label=label)
            if self.buttons: button.set_group(next(iter(self.buttons.values())))
            button.connect('toggled', lambda b, k=key: self._changed(k) if b.get_active() else None)
            self.buttons[key] = button
            self.append(button)

    def _changed(self, key):
        if self.value != key:
            self.value = key
            self.emit('changed')

    def get_active_id(self):
        return self.value

    def set_active_id(self, key):
        if key in self.buttons: self.buttons[key].set_active(True)


def delivery_values(sequence, settings):
    """Read one header, not a full frame; preflight remains authoritative."""
    scale_filter(settings); crop_filter(settings)
    info, width, height = GdkPixbuf.Pixbuf.get_file_info(str(sequence.frames[0]))
    if info is None or width < 2 or height < 2:
        raise ValueError('Source dimensions unavailable; check the image folder.')
    if settings.crop_enabled:
        if settings.crop_x + settings.crop_width > width or settings.crop_y + settings.crop_height > height:
            raise ValueError('Crop extends beyond the source image.')
        width, height = settings.crop_width, settings.crop_height
    target = {'6k': 6016, '4k': 3840, '1080p': 1920, '720p': 1280}.get(settings.scale)
    if target:
        # FFmpeg scale=-2 rounds the aspect-preserving height to the nearest even integer.
        height = 2 * ((height * target + width) // (2 * width))
        width = target
    elif settings.scale == 'custom' and settings.custom_width is not None:
        width, height = settings.custom_width, settings.custom_height
    timing = TimingMap(settings, sequence.frame_count)
    frames = timing.output_frames
    return width, height, settings.output_fps, frames


def describe_delivery(width, height, fps, frames):
    unit = 'frame' if frames == 1 else 'frames'
    return f'{width} × {height} · {fps:g} fps · {frames} {unit} · {frames / fps:.2f} s'


def delivery_details(sequence, settings):
    effects = [label for key, label in (
        ('crop_enabled', 'Crop'), ('pan_zoom_enabled', 'Pan & Zoom'),
        ('straighten_enabled', 'Straighten'), ('warp_enabled', 'Warp'),
        ('lens_manual_enabled', 'Lens'), ('retime_enabled', 'Retime'),
        ('deflicker_enabled', 'Deflicker')) if getattr(settings, key, False)]
    if settings.lens_profile is not None and 'Lens' not in effects: effects.append('Lens profile')
    codec = CODECS[settings.codec_id]
    return (describe_delivery(*delivery_values(sequence, settings)) +
            f'\n{codec.extension[1:].upper()} · {CODEC_PROFILES[settings.codec_id]}' +
            (' · ' + ', '.join(effects) if effects else ''))


class _File(GObject.Object):
    def __init__(self, sequence):
        super().__init__()
        self.sequence = sequence


class PlannedFiles(Gtk.ScrolledWindow):
    def __init__(self):
        super().__init__(vexpand=True, min_content_height=150, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.model = Gio.ListStore.new(_File)
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._setup)
        factory.connect('bind', self._bind)
        factory.connect('unbind', self._unbind)
        self.set_child(Gtk.ListView(model=Gtk.NoSelection.new(self.model), factory=factory, css_classes=['delivery-files']))
        self.project = None
        self.paths = {}
        self.bound = set()
        self.pending = OrderedDict()
        self.cache = OrderedDict()
        self.revision = 0
        self.active = False
        self.closed = False
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='delivery-metadata')

    def refresh(self, project, sequences, catalog=None):
        self.revision += 1
        self.pending.clear(); self.cache.clear()
        self.project = project
        entries = [tuple(sequences)] if project.combine_sequences and sequences else sequences
        try:  # The same disambiguated names the render will write.
            planned = planned_outputs(project, sequences if catalog is None else catalog, project.output_folder)
            self.paths = dict(zip(entries if project.combine_sequences else project.ordered_sequences(sequences), planned))
        except (ValueError, OSError):
            self.paths = {}
        self.model.splice(0, self.model.get_n_items(), [_File(seq) for seq in entries])

    def _setup(self, _factory, item):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=['delivery-file'])
        item.filename = Gtk.Label(xalign=0, ellipsize=3, css_classes=['lime'])
        item.details = Gtk.Label(xalign=0, wrap=True, css_classes=['dim-label'])
        box.append(item.filename); box.append(item.details)
        item.set_child(box)

    def _bind(self, _factory, item):
        self.bound.add(item)
        seq = item.get_item().sequence
        combined = isinstance(seq, tuple)
        ref = None if combined else SequenceRef.of(seq)
        settings = self.project if combined else self.project.settings_for(ref)
        path = self.paths.get(seq) or (combined_path(self.project, Path(self.project.output_folder).expanduser()) if combined else output_path(seq, Path(self.project.output_folder).expanduser(), settings))
        item.filename.set_label(path.name)
        item.filename.set_tooltip_text(str(path))
        item.token = (self.revision, ref)
        if item.token in self.cache:
            item.details.set_label(self.cache[item.token])
        else:
            item.details.set_label('Reading output details…')
            self.pending[item.token] = (seq, settings)
            self._start()

    def _unbind(self, _factory, item):
        self.bound.discard(item)
        self.pending.pop(getattr(item, 'token', None), None)

    def _start(self):
        if self.closed or self.active or not self.pending:
            return
        token, (sequence, settings) = self.pending.popitem(last=False)
        self.active = True
        def work():
            try:
                if isinstance(sequence, tuple):
                    geometry, frames = None, 0
                    for clip in sequence:
                        if self.closed or token[0] != self.revision:
                            raise ValueError('Planning changed')
                        values = delivery_values(clip,settings.settings_for(SequenceRef.of(clip)))
                        if geometry is not None and geometry != values[:3]:
                            raise ValueError('Combined clips need matching output dimensions; adjust framing/resolution or choose separate files.')
                        geometry = values[:3]; frames += values[3]
                    text = describe_delivery(*geometry,frames) + f' · {len(sequence)} sequences in saved order'
                else:
                    text = delivery_details(sequence, settings)
            except Exception as error:
                text = f'Check source/settings: {error}'
            GLib.idle_add(self._done, token, text)
        try:
            self.executor.submit(work)
        except RuntimeError as error:
            self._done(token, f'Cannot read output details: {error}')

    def _done(self, token, text):
        self.active = False
        if self.closed:
            return False
        if token[0] == self.revision:
            self.cache[token] = text
            while len(self.cache) > 64:
                self.cache.popitem(last=False)
            for item in self.bound:
                if item.token == token:
                    item.details.set_label(text)
        self._start()
        return False

    def close(self):
        self.closed = True
        self.pending.clear(); self.cache.clear()
        self.executor.shutdown(wait=False, cancel_futures=True)


FORMATS = {'mp4': 'MP4', 'mov': 'QuickTime MOV', 'webm': 'WebM', 'mkv': 'Matroska MKV'}
FAMILY_NAMES = {'h264_mp4': 'H.264', 'h265_mp4': 'H.265 / HEVC', 'vp9_webm': 'VP9',
                'prores_mov': 'Apple ProRes', 'dnxhr_mov': 'DNxHR', 'ffv1_mkv': 'FFV1 lossless'}
CODEC_NAMES = {key: FAMILY_NAMES[family] for key, family in CODEC_FAMILIES.items()}
PROFILES = CODEC_PROFILES


def codec_choices(extension, selected=None):
    return {selected if selected and CODEC_FAMILIES[selected] == family else family: label
            for family, label in FAMILY_NAMES.items() if CODECS[family].extension == extension}
