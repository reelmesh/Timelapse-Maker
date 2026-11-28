"""Inclusive source trim controls and two bounded, asynchronous endpoint previews."""
from dataclasses import replace
import math

from gi.repository import Gdk, GLib, Gtk

from .engine import TimingMap
from .runner import FFmpegRunner


class TrimEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=24, vexpand=True)
        self.owner = owner
        self.sequence = self.settings = None
        self._syncing = False
        self._generation = 0
        self._runner = self._pending = self._paths = None
        self._drag = None
        self.zoom = 1
        pair = Gtk.Box(spacing=36, homogeneous=True, vexpand=True)
        self.pictures, self.captions = [], []
        for title in ('FIRST INCLUDED FRAME', 'LAST INCLUDED FRAME'):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True)
            column.append(Gtk.Label(label=title, xalign=0, css_classes=['dim-label', 'monospace']))
            picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN, vexpand=True,
                                  height_request=180, css_classes=['trim-preview'])
            column.append(picture)
            caption = Gtk.Label(xalign=0, css_classes=['dim-label', 'monospace'])
            column.append(caption); pair.append(column)
            self.pictures.append(picture); self.captions.append(caption)
        self.append(pair)
        fields = Gtk.Box(spacing=32, valign=Gtk.Align.CENTER)
        fields.append(Gtk.Label(label='Trim', css_classes=['section-title']))
        self.first = Gtk.SpinButton.new_with_range(1, 1_000_000_000, 1)
        self.last = Gtk.SpinButton.new_with_range(1, 1_000_000_000, 1)
        self.speed = Gtk.SpinButton.new_with_range(.1, 8, .1); self.speed.set_digits(2)
        self.hold = Gtk.SpinButton.new_with_range(0, 86400, .01); self.hold.set_digits(2)
        for title, widget in (('First frame', self.first), ('Last frame', self.last),
                              ('Speed ×', self.speed), ('End hold · s', self.hold)):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            column.append(Gtk.Label(label=title, xalign=0, mnemonic_widget=widget, css_classes=['dim-label']))
            widget.set_width_chars(6); widget.set_numeric(True)
            widget.connect('value-changed', self._edited)
            column.append(widget); fields.append(column)
        self.summary = Gtk.Label(xalign=1, hexpand=True, css_classes=['lime'])
        fields.append(self.summary); self.append(fields)
        header = Gtk.CenterBox()
        header.set_start_widget(Gtk.Label(label='Sequence timeline', css_classes=['section-title']))
        zoom = Gtk.Box(spacing=4)
        for label, factor in (('−', .5), ('+', 2), ('Fit all', 0)):
            button = Gtk.Button(label=label, tooltip_text='Fit the source timeline' if not factor else 'Zoom source timeline')
            button.connect('clicked', lambda _, f=factor: self._zoom(f)); zoom.append(button)
        header.set_center_widget(zoom)
        reset = Gtk.Button(label='Reset trim', tooltip_text='Include every source frame; keep speed and hold')
        reset.connect('clicked', lambda *_: self._change(trim_start=0, trim_end=None))
        header.set_end_widget(reset)
        self.append(header)
        self.timeline = Gtk.DrawingArea(height_request=98, hexpand=True, tooltip_text='Drag In/Out guides or click near either boundary. Frame fields also support keyboard editing.')
        self.timeline.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect('drag-begin', self._begin); drag.connect('drag-update', self._move); drag.connect('drag-end', self._end)
        self.timeline.add_controller(drag)
        self.scroll = Gtk.ScrolledWindow(child=self.timeline, height_request=118,
                                        vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.scroll.get_hadjustment().connect('value-changed', lambda *_: self.timeline.queue_draw())
        timeline_row = Gtk.Box(spacing=18)
        self.scroll.set_hexpand(True)
        timeline_row.append(self.scroll)
        self.hold_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER,
                                width_request=150, css_classes=['hold-card'])
        self.hold_card.append(Gtk.Label(label='Hold last frame', xalign=0))
        self.hold_count = Gtk.Label(xalign=0, css_classes=['monospace'])
        self.hold_card.append(self.hold_count); timeline_row.append(self.hold_card)
        self.append(timeline_row)
        self.detail = Gtk.Label(xalign=0, css_classes=['dim-label'])
        self.append(self.detail)

    def set_context(self, sequence, settings):
        if sequence is not self.sequence: self._zoom(0)
        self.sequence, self.settings = sequence, settings
        self.set_sensitive(sequence is not None)
        if sequence is None:
            self.cancel(); self.summary.set_label('Choose a sequence'); self.detail.set_label('')
            for picture, caption in zip(self.pictures, self.captions):
                picture.set_paintable(None); caption.set_label('')
            return
        timing = TimingMap(settings, sequence.frame_count)
        self._syncing = True
        try:
            self.first.set_range(1, timing.last_source + 1)
            self.last.set_range(settings.trim_start + 1, sequence.frame_count)
            self.first.set_value(settings.trim_start + 1); self.last.set_value(timing.last_source + 1)
            self.speed.set_value(timing.speed)
            self.hold.set_range(0, max(86400, settings.hold_seconds)); self.hold.set_value(settings.hold_seconds)
        finally:
            self._syncing = False
        self.hold_card.set_visible(timing.hold_frames > 0)
        self.hold_count.set_label(f"{timing.hold_frames:,} frames")
        self.summary.set_label(f'{timing.output_frames:,} output frames  ·  {timing.duration:.2f} s')
        self.detail.set_label(f'{timing.trimmed_count:,} source frames in range   ·   {timing.moving_frames:,} moving output frames   +   {timing.hold_frames:,} held frames')
        paths = (sequence.frames[settings.trim_start], sequence.frames[timing.last_source])
        if paths != self._paths:
            self.cancel()
            self._paths = paths
            for picture, caption, path in zip(self.pictures, self.captions, paths):
                picture.set_paintable(None); caption.set_label(f'{path.name} · Loading…')
            self._pending = self._generation, paths
            self._start()
        self.timeline.queue_draw()

    def _edited(self, widget):
        if self._syncing or not self.sequence:
            return
        if widget is self.first:
            self._change(trim_start=self.first.get_value_as_int() - 1)
        elif widget is self.last:
            end = self.last.get_value_as_int() - 1
            self._change(trim_end=None if end == self.sequence.frame_count - 1 else end)
        elif widget is self.speed:
            self._change(retime_enabled=True, retime_speed=self.speed.get_value())
        else:
            self._change(hold_seconds=self.hold.get_value())

    def _change(self, commit=True, **values):
        if self.sequence:
            self.owner._set_timing_settings(replace(self.settings, **values), commit)

    def _zoom(self, factor):
        self.zoom = max(1, min(16, self.zoom * factor)) if factor else 1
        self.timeline.set_content_width(0 if self.zoom == 1 else max(self.scroll.get_width(), 300) * self.zoom)
        if self.zoom == 1: self.scroll.get_hadjustment().set_value(0)

    def _draw(self, area, ctx, width, height):
        if not self.sequence: return
        count = self.sequence.frame_count
        timing = TimingMap(self.settings, count)
        cells = max(1, min(count, math.ceil(width / 110)))
        cell = width / cells
        adjustment = self.scroll.get_hadjustment()
        first = max(0, int(adjustment.get_value() / cell))
        last = min(cells, math.ceil((adjustment.get_value() + max(adjustment.get_page_size(), 1)) / cell))
        for i in range(first, last):
            path = self.sequence.frames[min(count - 1, int((i + .5) * count / cells))]
            pixbuf = self.owner._get_thumbnail(area, path)
            ctx.save(); ctx.rectangle(i * cell, 24, cell - 3, 64); ctx.clip(); ctx.translate(i * cell, 24)
            self.owner._draw_thumbnail(ctx, cell - 3, 64, pixbuf); ctx.restore()
        left = self.settings.trim_start / count * width
        right = (timing.last_source + 1) / count * width
        ctx.set_source_rgba(0, 0, 0, .65)
        ctx.rectangle(0, 24, left, 64); ctx.rectangle(right, 24, width - right, 64); ctx.fill()
        ctx.set_source_rgb(.78, .94, .59); ctx.set_line_width(1.5); ctx.set_font_size(12)
        for x, label in ((left, f'IN {self.settings.trim_start + 1:03}'), (right, f'OUT {timing.last_source + 1:03}')):
            ctx.move_to(max(1, min(width - 1, x)), 20); ctx.line_to(max(1, min(width - 1, x)), 96); ctx.stroke()
            ctx.move_to(max(2, min(width - 75, x - 20)), 13); ctx.show_text(label)

    def _begin(self, gesture, x, y):
        if not self.sequence: return
        self.owner.play_button.set_active(False)
        timing = TimingMap(self.settings, self.sequence.frame_count)
        width = max(1, self.timeline.get_width())
        left = self.settings.trim_start / self.sequence.frame_count * width
        right = (timing.last_source + 1) / self.sequence.frame_count * width
        which = 'in' if abs(x - left) <= abs(x - right) else 'out'
        guide = left if which == 'in' else right
        self._drag = which, guide if abs(x - guide) <= 12 else x
        # Guides stay thin; clicks anywhere in their half of the timeline select that boundary.
        self._move(gesture, 0, 0)

    def _move(self, _gesture, dx, _dy):
        if self._drag is None or not self.sequence: return
        which, x = self._drag
        count = self.sequence.frame_count
        boundary = round((x + dx) / max(1, self.timeline.get_width()) * count)
        if which == 'in':
            end = TimingMap(self.settings, count).last_source
            self._change(commit=False, trim_start=max(0, min(end, boundary)))
        else:
            end = max(self.settings.trim_start, min(count - 1, boundary - 1))
            self._change(commit=False, trim_end=None if end == count - 1 else end)

    def _end(self, gesture, dx, dy):
        if self._drag is not None:
            self._move(gesture, dx, dy); self._drag = None
            self.owner._commit_project_from_ui()

    def cancel(self):
        self._generation += 1
        self._pending = self._paths = None
        if self._runner: self._runner.cancel()

    def _start(self):
        if self._runner or self._pending is None: return
        generation, paths = self._pending; self._pending = None
        runner = self._runner = FFmpegRunner()
        try:
            self.owner._submit_image_work(self._worker, generation, paths, runner)
        except RuntimeError as error:
            self._done(generation, [(None, None, str(error))] * 2)

    def _worker(self, generation, paths, runner):
        results = []
        for path in paths:
            if generation != self._generation: break
            results.append(self.owner._load_still(path, runner, 1280))
        GLib.idle_add(self._done, generation, results)

    def _done(self, generation, results):
        self._runner = None
        if generation == self._generation:
            for picture, caption, path, (pixbuf, _, error) in zip(self.pictures, self.captions, self._paths, results):
                picture.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf) if pixbuf else None)
                caption.set_label(f'{path.name} · {error}' if error else path.name)
        self._start()
        return False
