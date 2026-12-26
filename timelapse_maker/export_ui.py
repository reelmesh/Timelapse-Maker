"""Delivery widgets; planned-file metadata is read on one bounded worker."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from gi.repository import GObject, Gtk, GLib, Gdk, GdkPixbuf, Gio

from .window_lifetime import own_controller
from .engine import CODECS, CODEC_FAMILIES, CODEC_PROFILES, TimingMap, output_path
from .project import SequenceRef
from .combined import combined_path
from .editor_check import check_outputs, check_summary, describe, rate_label
from .rendering import planned_outputs
from .size_estimate import dpx_bytes, estimate_bytes, format_estimate, uncompressed_demand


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
        self.buttons = {}
        self.menu.connect("map", self._focus_current)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect('key-pressed', self._navigate)
        own_controller(self.menu, keys)
        self.set_choices(choices)

    def set_choices(self, choices):
        if self.choices == dict(choices):
            return
        self.choices = dict(choices)
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.buttons = {}
        for key, label in self.choices.items():
            button = self.buttons[key] = Gtk.Button(label=label, css_classes=['flat'])
            button.connect('clicked', self._select, key)
            rows.append(button)
        if len(self.buttons) > 7:
            height = rows.get_first_child().measure(Gtk.Orientation.VERTICAL, -1)[1]
            scroll = Gtk.ScrolledWindow(propagate_natural_height=True, propagate_natural_width=True,
                hscrollbar_policy=Gtk.PolicyType.NEVER, max_content_height=7 * height + 6 * rows.get_spacing())
            scroll.set_child(rows)
            self.menu.set_child(scroll)
        else:
            self.menu.set_child(rows)

    def _select(self, _button, key):
        self.menu.popdown()
        self.grab_focus()
        self.set_active_id(key)

    def _focus_current(self, _menu):
        if self.value in self.buttons:
            self.buttons[self.value].grab_focus()

    def _navigate(self, _controller, key, _code, state):
        if state & (Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        if key == Gdk.KEY_Escape:
            self.menu.popdown()
            self.grab_focus()
            return True
        if key not in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Home, Gdk.KEY_End) or not self.buttons:
            return False
        buttons = tuple(self.buttons.values())
        index = next((i for i, button in enumerate(buttons) if button.has_focus()), 0)
        target = {Gdk.KEY_Home: 0, Gdk.KEY_End: len(buttons) - 1,
                  Gdk.KEY_Up: max(0, index - 1), Gdk.KEY_Down: min(len(buttons) - 1, index + 1)}
        buttons[target[key]].grab_focus()
        return True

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
    from .preview import output_size
    info, width, height = GdkPixbuf.Pixbuf.get_file_info(str(sequence.frames[0]))
    if info is None or width < 2 or height < 2:
        raise ValueError('Source dimensions unavailable; check the image folder.')
    width, height = output_size(settings, (width, height))
    timing = TimingMap(settings, sequence.frame_count)
    frames = timing.output_frames
    return width, height, settings.output_fps, frames


def describe_delivery(width, height, fps, frames, *, rate='', timecode=''):
    unit = 'frame' if frames == 1 else 'frames'
    clock = f' · MOV start {timecode}' if timecode else ''
    return f'{width} × {height} · {rate_label(fps, rate)} · {frames} {unit} · {frames / fps:.2f} s{clock}'


def photo_details(clip, format, mode):
    """Read the visible clip's header off the GTK thread, just like a movie."""
    from .native import ANIMATION_FORMATS
    width, height, fps, _ = delivery_values(clip.sequence, clip.settings)
    target = ('1 looping animation' if format in ANIMATION_FORMATS else
              '1 file' if clip.count == 1 else f'{clip.count:,} files')
    geometry = f'{width} × {height}'
    if mode == 'ticks':
        geometry += f' · {rate_label(fps, clip.settings.rate)} · {clip.count / fps:.2f} s'
    size = ('Estimated size ' + format_estimate(dpx_bytes(width, height, clip.count)) if format == 'dpx'
            else 'Size varies with content')
    photos = 'photo' if clip.retained == 1 else 'photos'
    ticks = 'tick' if clip.ticks == 1 else 'ticks'
    return (f'{geometry} · {target}\n{clip.retained:,} retained {photos} · '
            f'{clip.ticks:,} output {ticks}\n{size}')


def delivery_details(sequence, settings):
    effects = [label for key, label in (
        ('crop_enabled', 'Crop'), ('pan_zoom_enabled', 'Pan & Zoom'),
        ('straighten_enabled', 'Straighten'), ('transform_enabled', 'Transform'), ('warp_enabled', 'Warp'),
        ('lens_manual_enabled', 'Lens'), ('retime_enabled', 'Retime'),
        ('deflicker_enabled', 'Deflicker')) if getattr(settings, key, False)]
    if settings.lens_profile is not None and 'Lens' not in effects: effects.append('Lens profile')
    codec = CODECS[settings.codec_id]
    return (describe_delivery(*delivery_values(sequence, settings), rate=settings.rate, timecode=settings.timecode) +
            f'\n{codec.extension[1:].upper()} · {CODEC_PROFILES[settings.codec_id]}' +
            (' · ' + ', '.join(effects) if effects else ''))


def output_values(entry, settings, stale=lambda: False):
    """(settings, width, height, fps, frames) of one planned output: a sequence with its settings, or a combined
    tuple of sequences with the project. Combined clips must share one geometry."""
    if not isinstance(entry, tuple):
        return (settings, *delivery_values(entry, settings))
    geometry, frames = None, 0
    for clip in entry:
        if stale():
            raise ValueError('Planning changed')
        values = delivery_values(clip, settings.settings_for(SequenceRef.of(clip)))
        if geometry is not None and geometry != values[:3]:
            raise ValueError('Combined clips need matching output dimensions; adjust framing/resolution or choose separate files.')
        geometry = values[:3]; frames += values[3]
    return (settings.settings_for(SequenceRef.of(entry[0])), *geometry, frames)


class EditorCheck(Gtk.Box):
    """Deliver page "Editor-ready check": per planned output, what an editor will see and plain warnings.

    Fed by PlannedFiles.refresh on its metadata worker; at most LIMIT outputs are read."""
    LIMIT = 100

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['editor-check'])
        self.append(Gtk.Label(label='Editor-ready check', xalign=0, css_classes=['section-title']))
        self.status = Gtk.Label(label='No planned files.', xalign=0, wrap=True, css_classes=['dim-label'])
        self.append(self.status)
        self.rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.append(self.rows)
        self.checks = []

    def set_busy(self):
        self._clear()
        self.status.set_label('Checking outputs…')

    def _clear(self):
        self.checks = []
        while (child := self.rows.get_first_child()) is not None:
            self.rows.remove(child)

    def show(self, checks, errors=(), skipped=0, *, destination=True):
        """``checks`` from editor_check.check_outputs; ``errors`` (name, message) for outputs that could not be read."""
        self._clear()
        self.checks = checks
        for check in checks:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=['editor-check-output'])
            box.append(Gtk.Label(label=check['name'], xalign=0, ellipsize=3, css_classes=['heading']))
            # Gtk.Grid measures wrapped values at their narrowest width for its
            # overall minimum height, overestimating it in the review scroller.
            fields = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            keys = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
            for label, value in describe(check):
                row = Gtk.Box(spacing=12)
                key = Gtk.Label(label=label, xalign=0, css_classes=['form-label'])
                keys.add_widget(key)
                row.append(key)
                row.append(Gtk.Label(label=value, xalign=0, wrap=True, selectable=True, hexpand=True,
                                     css_classes=['numeric']))
                fields.append(row)
            box.append(fields)
            for warning in check['warnings']:
                box.append(Gtk.Label(label=f'⚠ {warning}', xalign=0, wrap=True, css_classes=['editor-check-warning']))
            self.rows.append(box)
        for name, message in errors:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=['editor-check-output'])
            box.append(Gtk.Label(label=name, xalign=0, ellipsize=3, css_classes=['heading']))
            box.append(Gtk.Label(label=f'Cannot check: {message}', xalign=0, wrap=True, css_classes=['editor-check-warning']))
            self.rows.append(box)
        self.status.set_label(check_summary(checks, errors, skipped, destination=destination))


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
        self.photo_rows = {}
        self.revision = 0
        self.active = False
        self.closed = False
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='delivery-metadata')
        self.check = EditorCheck()  # the window places this widget on the Deliver page

    def photos(self, project, review):
        from .native import PHOTO_OUTPUTS
        self.revision += 1
        self.pending.clear()
        self.cache.clear()
        self.photo_rows.clear()
        self.project = project
        self.paths = {}
        self.check._clear()
        items = []
        if review:
            codec = PHOTO_OUTPUTS[review.format]
            for clip in review.clips:
                self.paths[clip.sequence] = review.paths[0] / clip.pattern(review.format)
                token = self.revision, SequenceRef.of(clip.sequence)
                self.photo_rows[token] = (clip, review.format, review.mode)
                items.append(_File(clip.sequence))
            noun = 'file' if review.files == 1 else 'files'
            self.check.status.set_label(f"{review.files:,} {noun} · {codec.label}. A new folder will be published after verification.")
        else:
            self.check.status.set_label("Choose a new folder name for the output.")
        self.model.splice(0, self.model.get_n_items(), items)

    def refresh(self, project, sequences, catalog=None):
        self.revision += 1
        self.pending.clear(); self.cache.clear(); self.photo_rows.clear()
        self.project = project
        entries = [tuple(sequences)] if project.combine_sequences and sequences else sequences
        try:  # The same disambiguated names the render will write.
            folder = project.output_folder if project.output_folder.strip() else '.'
            planned = planned_outputs(project, sequences if catalog is None else catalog, folder)
            self.paths = dict(zip(entries if project.combine_sequences else project.ordered_sequences(sequences), planned))
        except (ValueError, OSError) as error:
            self.paths = {}
            if project.selected_sequences and entries:
                self.model.remove_all()
                self.check.show([], [('Outputs', str(error))])
                return
        self.model.splice(0, self.model.get_n_items(), [_File(seq) for seq in entries])
        self._check(entries)

    def _path(self, seq):
        if seq in self.paths: return self.paths[seq]
        folder = Path(self.project.output_folder).expanduser()
        if isinstance(seq, tuple): return combined_path(self.project, folder)
        return output_path(seq, folder, self.project.settings_for(SequenceRef.of(seq)))

    def _check(self, entries):
        revision, project = self.revision, self.project
        entries = list(entries)
        jobs = [(self._path(seq).name, seq, project if isinstance(seq, tuple) else project.settings_for(SequenceRef.of(seq)))
                for seq in entries[:EditorCheck.LIMIT]]
        skipped = len(entries) - len(jobs)
        self.check.set_busy()
        def work():
            outputs, errors = [], []
            for name, seq, settings in jobs:
                if self.closed or revision != self.revision: return
                try:
                    values = output_values(seq, settings, lambda: self.closed or revision != self.revision)
                    outputs.append((name, *values[:3], values[4]))
                except Exception as error:
                    errors.append((name, str(error)))
            try: checks = check_outputs(outputs)
            except Exception as error: checks, errors = [], errors + [('Outputs', str(error))]
            GLib.idle_add(self._checked, revision, checks, errors, skipped)
        try:
            self.executor.submit(work)
        except RuntimeError as error:
            self.check.show([], [('Outputs', str(error))])

    def _checked(self, revision, checks, errors, skipped):
        if not self.closed and revision == self.revision:
            self.check.show(checks, errors, skipped, destination=bool(self.project.output_folder.strip()))
        return False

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
        path = self._path(seq)
        folder = Path(self.project.output_folder or '.').expanduser().absolute()
        item.filename.set_label(str(path.absolute().relative_to(folder)) if path.absolute().is_relative_to(folder)
                                else path.name)
        item.filename.set_tooltip_text(str(path) if self.project.output_folder.strip() else 'Choose an output folder')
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
        photo = self.photo_rows.get(token)
        def work():
            try:
                if photo is not None:
                    GLib.idle_add(self._done, token, photo_details(*photo))
                    return
                if isinstance(sequence, tuple):
                    first, width, height, fps, frames = output_values(
                        sequence, settings, lambda: self.closed or token[0] != self.revision)
                    text = describe_delivery(width, height, fps, frames, rate=first.rate, timecode=first.timecode)
                    text += f' · {len(sequence)} sequences in saved order'
                    estimate = estimate_bytes(first, width, height, frames, fps)
                else:
                    first = settings
                    text = delivery_details(sequence, settings)
                    width, height, fps, frames = delivery_values(sequence, settings)
                    estimate = estimate_bytes(settings, width, height, frames, fps)
                if demand := uncompressed_demand(first, width, height, frames):
                    text += f'\n{format_estimate(demand[0])} · {demand[1] / 1e6:.1f} MB/s for real-time playback'
                elif estimate:
                    text += f'\nEstimated size {format_estimate(estimate)}'
                else:
                    text += '\nSize varies with content'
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
        self.pending.clear(); self.cache.clear(); self.photo_rows.clear()
        self.executor.shutdown(wait=False, cancel_futures=True)


FORMATS = {'mp4': 'MP4', 'mov': 'QuickTime MOV', 'webm': 'WebM', 'mkv': 'Matroska MKV'}
FAMILY_NAMES = {'h264_mp4': 'H.264', 'h265_mp4': 'H.265 / HEVC', 'vp9_webm': 'VP9',
                'prores_mov': 'Apple ProRes', 'dnxhr_mov': 'DNxHR', 'ffv1_mkv': 'FFV1 lossless',
                'av1_webm': 'AV1', 'raw_rgb_mov': 'Uncompressed', 'huffyuv_mkv': 'HuffYUV'}
CODEC_NAMES = {key: FAMILY_NAMES[family] for key, family in CODEC_FAMILIES.items()}
PROFILES = CODEC_PROFILES


def codec_choices(extension, selected=None):
    return {selected if selected and CODEC_FAMILIES[selected] == family else family: label
            for family, label in FAMILY_NAMES.items() if CODECS[family].extension == extension}
