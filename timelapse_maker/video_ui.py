"""Inspect a local clip and review every stream before starting a conversion."""
from pathlib import Path
import threading

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from .engine import CODECS
from .export_ui import Choice
from .native import PHOTO_FORMATS
from .runner import FFmpegRunner
from .size_estimate import format_estimate
from .video_convert import convert_video, review_conversion
from .video_inspect import inspect_video


def _seconds(microseconds):
    return f'{microseconds / 1_000_000:.6f}'.rstrip('0').rstrip('.') + ' s'


def _selection(report):
    indexes = report['indexes']
    if indexes:
        shown = indexes if len(indexes) <= 10 else [*indexes[:7], '…', *indexes[-2:]]
        return f"{len(indexes):,} selected · zero-based frames " + ', '.join(map(str, shown))
    end = _seconds(report['end_us']) + ' exclusive' if report['end_us'] else 'end'
    span = f"{_seconds(report['start_us'])} to {end}"
    if step := report['interval_us']:
        return span + f" · first picture in each nonempty {_seconds(step)} interval"
    return span + (' · preserve presentation timing' if report['mode'] == 'transcode'
                   else ' · every presented picture')


def describe(report):
    lines = []
    mode = report.get('mode')
    if mode:
        if mode == 'rewrap':
            target = f"{report['format'].upper()} · copy complete streams"
        elif mode == 'frames':
            target = PHOTO_FORMATS[report['format']].label
        else:
            target = f"{CODECS[report['codec_id']].label} · {report['output_fps']} fps"
        lines.append(f"Output · {report['width']} × {report['height']} · {target}")
        if mode != 'rewrap':
            selection = _selection(report)
            if mode == 'transcode' and (report['indexes'] or report['interval_us']):
                selection += ' · play selected pictures consecutively'
            lines.append(selection)
    if 'estimated_bytes' in report:
        size = report['estimated_bytes']
        label = f'Estimated file size {format_estimate(size)}' if size else 'File size estimate unavailable'
        if not report.get('indexes') and (frames := report.get('estimated_frames')):
            label += f' · about {frames:,} ' + ('frame' if frames == 1 else 'frames')
        if rate := report.get('playback_bytes_per_second'):
            label += f' · {rate / 1e6:.1f} MB/s for real-time playback'
        lines.append(label)
    duration = report.get('input_duration_us' if mode else 'duration_us')
    source = report['input_container' if mode else 'container'].upper()
    lines.append(f"Source · {source} · " + (_seconds(duration) if duration else 'duration unknown'))
    for s in report['streams']:
        fields = [s.get('action', 'Stream').capitalize(), str(s['index']), s['type'], s['codec']]
        if s['type'] == 'video':
            fields += [f"{s['width']} × {s['height']}", s.get('pixel_format') or 'Unknown pixel format',
                       f"{s['avg_rate']} fps average" if s.get('avg_rate') else "Unknown rate"]
            if s.get('rotation'):
                fields.append(f"{s['rotation']}° rotation")
            if s.get('decoder_available') is False and mode != 'rewrap':
                fields.append('no packaged decoder')
        fields += [s[k] for k in ('language', 'timecode') if s.get(k)]
        lines.append(' · '.join(fields))
    return '\n'.join(lines)


class VideoDialog:
    def __init__(self, window):
        self.window = window
        self.dialog = Adw.Dialog(title='Inspect and convert video', content_width=590, content_height=690)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.dialog.set_child(view)
        self.dialog.connect('closed', self._close)
        self.dialog.connect_after('closed', release_dialog)
        self.chooser = Gio.Cancellable()
        self.runner = self.review = None
        self.closed = False
        box = self.form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=18, margin_end=18,
                                  margin_top=10, margin_bottom=18)
        view.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))

        def file(title, source):
            row = Gtk.Box(spacing=8)
            box.append(row)
            path = Gtk.Entry(placeholder_text=title, hexpand=True)
            path.update_property([Gtk.AccessibleProperty.LABEL], [title])
            path.connect('changed', self._invalidate)
            row.append(path)
            choose = Gtk.Button(label='Browse…')
            choose.connect('clicked', lambda *_: self._choose(path, source))
            row.append(choose)
            return path

        def choice(title, entries, value):
            row = Gtk.Box(spacing=12)
            box.append(row)
            widget = Choice(entries)
            widget.set_active_id(value)
            widget.connect('changed', self._invalidate)
            row.append(Gtk.Label(label=title, mnemonic_widget=widget))
            row.append(widget)
            return widget

        self.source = file("Local video · MP4, MOV, MKV or WebM", True)
        self.mode = choice("Operation", {'frames': 'Extract numbered photos', 'transcode': 'Transcode or sample',
                                        'rewrap': 'Rewrap · copy compatible streams'}, 'frames')
        self.scale = choice("Size", {'original': 'Source size', '720p': '1280 wide', '1080p': '1920 wide',
                                    '4k': '3840 wide'}, 'original')
        self.format = choice("Photos", {k: v.label for k, v in PHOTO_FORMATS.items()}, 'png')
        self.codec = choice("Profile", {k: v.label for k, v in CODECS.items() if not v.hardware}, 'prores_mov')
        grid = self.times = Gtk.Grid(row_spacing=6, column_spacing=10, column_homogeneous=True)
        for i, (name, value, hint) in enumerate((
            ('Start (s)', '0', '0'), ('End, exclusive (s)', '', 'End'), ('Every (s)', '', 'All frames'),
            ('Output fps', '24', '24000/1001'), ('Frame indexes · from 0', '', '0, 5, 15'))):
            entry = Gtk.Entry(text=value, width_chars=10, placeholder_text=hint, hexpand=True)
            entry.connect('changed', self._invalidate)
            setattr(self, ('start', 'end', 'interval', 'fps', 'indexes')[i], entry)
            span = 2 if i == 4 else 1
            label = Gtk.Label(label=name, xalign=0, mnemonic_widget=entry)
            grid.attach(label, i % 3, 2 * (i // 3), span, 1)
            grid.attach(entry, i % 3, 2 * (i // 3) + 1, span, 1)
            if i == 3:
                self.fps_label = label
        box.append(grid)
        self.omit = Gtk.CheckButton(label='Omit audio, subtitles and other streams from this conversion')
        self.omit.connect('toggled', self._invalidate)
        box.append(self.omit)
        self.target = file("Destination", False)
        self.note = Gtk.Label(xalign=0, wrap=True, selectable=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
        box.append(self.note)
        actions = Gtk.Box(spacing=10, margin_start=18, margin_end=18, margin_top=8, margin_bottom=12)
        view.add_bottom_bar(actions)
        self.actions = actions
        for label, func in (('Inspect', lambda: self.check(True)), ('Review', self.check), ('Convert', self.run)):
            button = Gtk.Button(label=label, hexpand=True)
            button.connect('clicked', lambda _b, callback=func: callback())
            actions.append(button)
        self.submit = button
        self.submit.add_css_class('suggested-action')
        self._invalidate()
        self.dialog.present(window)

    def _close(self, *_):
        self.closed = True
        self.chooser.cancel()
        if getattr(self.window, '_video_dialog', None) is self:
            self.window._video_dialog = None
        if self.runner:
            self.runner.cancel()
        # This button row lives in the toolbar footer, outside the released form.
        while button := self.actions.get_first_child():
            self.actions.remove(button)

    def _invalidate(self, *_):
        if self.closed:
            return
        self.submit.set_sensitive(False)
        self.review = None
        mode = self.mode.get_active_id()
        self.times.set_visible(mode != 'rewrap')
        self.scale.get_parent().set_visible(mode != 'rewrap')
        self.format.get_parent().set_visible(mode == 'frames')
        self.codec.get_parent().set_visible(mode == 'transcode')
        self.fps.set_visible(mode == 'transcode')
        self.fps_label.set_visible(mode == 'transcode')
        self.omit.set_visible(mode != 'rewrap')
        hint = ("New folder for numbered photos" if mode == 'frames' else
                "New MOV, MP4, MKV or WebM file" if mode == 'rewrap' else
                "New " + CODECS[self.codec.get_active_id()].extension + " file")
        self.target.set_placeholder_text(hint)
        self.note.set_label("Inspect the source, then review the streams and destination before conversion. " + hint + ".")

    def _choose(self, entry, source):
        dialog = Gtk.FileDialog(title='Choose video' if source else 'Choose destination')
        method = 'open' if source else 'save'
        def chosen(picker, result):
            try:
                file = getattr(picker, method + '_finish')(result)
                if not self.closed and file and file.get_path():
                    entry.set_text(file.get_path())
            except GLib.Error:
                return
        getattr(dialog, method)(self.window, self.chooser, chosen)

    def check(self, inspect=False):
        if self.closed or self.runner:
            return
        self._invalidate()
        mode = None if inspect else self.mode.get_active_id()
        source, target = self.source.get_text().strip(), self.target.get_text().strip()
        if not source or not inspect and not target:
            self.note.set_label("Choose the source video and a new destination." if source else "Choose a source video.")
            return
        options = dict(mode=mode, project_path=self.window.project_path)
        if mode in ('frames', 'transcode'):
            try:
                text = self.indexes.get_text().strip()
                indexes = [int(i) for i in text.split(',')] if text else []
            except ValueError:
                self.note.set_label('Enter comma-separated frame numbers starting at zero.')
                return
            options.update(start=self.start.get_text(), end=self.end.get_text(), interval=self.interval.get_text(),
                           indexes=indexes, scale=self.scale.get_active_id(), omit_other_streams=self.omit.get_active())
        if mode == 'frames':
            options['format'] = self.format.get_active_id()
        if mode == 'transcode':
            options.update(codec_id=self.codec.get_active_id(), output_fps=self.fps.get_text())
        self.note.set_label('Reading stream information…')
        self.actions.set_sensitive(False)
        self.form.set_sensitive(False)
        runner = self.runner = FFmpegRunner()

        def work():
            try:
                if inspect:
                    report = inspect_video(Path(source), runner=runner)
                    text = f"{report['bytes']:,} bytes · metadata only\n" + describe(report)
                    review = None
                else:
                    review = review_conversion(source, target, runner=runner, **options)
                    info = review.summary()
                    text = describe(info) + '\n' + info['metadata'] + '\n' + str(review.paths[0])
            except Exception as error:
                GLib.idle_add(self._checked, None, str(error))
            else:
                GLib.idle_add(self._checked, review, text)
        try:
            self.window._submit_image_work(work)
        except RuntimeError as error:
            self._checked(None, str(error))

    def _checked(self, review, message):
        self.runner = None
        if not self.closed:
            self.review = review
            self.form.set_sensitive(True)
            self.actions.set_sensitive(True)
            self.submit.set_sensitive(review is not None)
            self.note.set_label(message)
        return False

    def run(self):
        review, w = self.review, self.window
        if not review or self.closed:
            return
        runner = FFmpegRunner()
        if not w._begin_queue_delivery(runner):
            self.note.set_label("Finish the current transfer or export before starting another conversion.")
            return
        self.dialog.close()
        w.tabs['Export'].set_active(True)

        def work():
            result = convert_video(review, runner, status=lambda *a: GLib.idle_add(w._queue_progress, *a),
                                   log=lambda text: GLib.idle_add(w._append_log, text))
            GLib.idle_add(w._render_finished, result.message, result)

        def start():
            if w._closed: return False
            if runner._cancelled.is_set():
                return w._finish_queue_delivery("Conversion cancelled.", False)
            try:
                if not w._delivery_released(): return True
                threading.Thread(target=work, daemon=True, name='video-conversion').start()
            except Exception as error:
                w._finish_queue_delivery(f"Cannot start conversion. {error}", False)
            return False
        GLib.timeout_add(50, start)
