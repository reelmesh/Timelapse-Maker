"""Inclusive source trim controls and two bounded, asynchronous endpoint previews."""
from dataclasses import replace
import math

from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk, Pango

from .window_lifetime import own_controller
from .engine import TimingMap
from .runner import FFmpegRunner
from .preview import frame_preview
from .project import Project
from .palette import LINE_STRONG, PANEL_2, SELECTION, STAGE, rgba
from . import cuts as cut_ops

# Field values that include every source frame: no In/Out, cuts or splits.
FULL_RANGE = dict(trim_start=0, trim_end=None, trim_cuts=(), trim_splits=())


class TrimEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, vexpand=True)
        self.owner = owner
        self.sequence = self.settings = None
        self._syncing = False
        self._generation = 0
        self._runner = self._pending = self._paths = None
        self._drag = None
        self.zoom = 1
        self._preview_key = None
        pair = Gtk.Box(spacing=24, homogeneous=True, vexpand=True)
        self.pictures, self.captions = [], []
        for title in ('First included frame', 'Last included frame'):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, vexpand=True)
            header = Gtk.Box(spacing=6, css_classes=['viewer-header'])
            header.append(Gtk.Label(label=title, xalign=0, css_classes=['heading']))
            caption = Gtk.Label(xalign=1, hexpand=True, ellipsize=Pango.EllipsizeMode.MIDDLE, max_width_chars=30,
                                css_classes=['dim-label', 'monospace'])
            header.append(caption); column.append(header)
            picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN, vexpand=True,
                                  height_request=140, css_classes=['trim-preview'])
            column.append(picture); pair.append(column)
            self.pictures.append(picture); self.captions.append(caption)
        self.append(pair)
        # One row on the wide stage; wraps per field group if app.py moves `controls` to the Inspector.
        fields = self.controls = Adw.WrapBox(child_spacing=12, line_spacing=6, halign=Gtk.Align.START)
        self.first = Gtk.SpinButton.new_with_range(1, 1_000_000_000, 1)
        self.last = Gtk.SpinButton.new_with_range(1, 1_000_000_000, 1)
        # Keep the multiplier control for existing GUI automation callers.
        self.speed = Gtk.SpinButton.new_with_range(.1, 8, .1)
        self.speed.connect('value-changed', self._edited)
        self.speed_percent = Gtk.SpinButton.new_with_range(10, 800, 1); self.speed_percent.set_digits(1)
        self.duration = Gtk.SpinButton.new_with_range(.001, 1_000_000_000, .1); self.duration.set_digits(3)
        # Widths fit realistic maxima: 6-digit frames, '400.0' %, '1234.567' s.
        for title, widget, chars in (('First', self.first, 6), ('Last', self.last, 6),
                                     ('Speed %', self.speed_percent, 5), ('Duration s', self.duration, 8)):
            column = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
            column.append(Gtk.Label(label=title, xalign=0, mnemonic_widget=widget, css_classes=['dim-label']))
            widget.set_width_chars(chars); widget.set_numeric(True); widget.add_css_class('compact-spin')
            widget.connect('value-changed', self._edited)
            column.append(widget); fields.append(column)
        hold_column = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        self.hold_enabled = Gtk.CheckButton(label='End hold')
        self.hold_enabled.connect('toggled', self._hold_toggled)
        self.hold = Gtk.SpinButton.new_with_range(0, 86400, .01); self.hold.set_digits(2)
        self.hold.set_numeric(True); self.hold.set_width_chars(4); self.hold.add_css_class('compact-spin')
        self.hold.connect('value-changed', self._edited)
        self.hold_units = Gtk.DropDown.new_from_strings(['s', 'frames'])
        self.hold_units.connect('notify::selected', self._hold_unit_changed)
        self.hold_units.update_property([Gtk.AccessibleProperty.LABEL], ['End hold units'])
        self.hold.update_property([Gtk.AccessibleProperty.LABEL], ['End hold duration'])
        hold_column.append(self.hold_enabled)
        hold_row = Gtk.Box(spacing=4)
        hold_row.append(self.hold); hold_row.append(self.hold_units)
        hold_column.append(hold_row); fields.insert_child_after(hold_column, fields.get_first_child().get_next_sibling())
        controls = Gtk.Box(spacing=4, valign=Gtk.Align.CENTER)
        # No 'Presets' caption: its width is what lets the widened fields fit at 1180 px.
        for percent in (50, 100, 200, 400):
            button = Gtk.Button(label=f'{percent}%', tooltip_text=f'Speed preset {percent}% (100% is normal speed)',
                                css_classes=['compact-button'])
            button.connect('clicked', lambda _, p=percent: self._constant_speed(p / 100))
            controls.append(button)
        fields.append(controls)
        for widget, label in ((self.first, 'First frame'), (self.last, 'Last frame')):
            widget.set_tooltip_text(label)
            widget.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self.hold_units.set_tooltip_text('End hold units: seconds or frames')
        self.duration.set_tooltip_text('Moving duration in seconds, excluding end hold')
        self.duration.update_property([Gtk.AccessibleProperty.LABEL], ['Moving duration in seconds'])
        self.summary = Gtk.Label(xalign=0, css_classes=['lime'])
        self.append(fields)
        header = Gtk.CenterBox()
        header.set_start_widget(Gtk.Label(label='Sequence timeline', css_classes=['section-title']))
        zoom = Gtk.Box(spacing=4)
        for label, factor in (('−', .5), ('+', 2), ('Fit all', 0)):
            button = Gtk.Button(label=label, tooltip_text='Fit the source timeline' if not factor else 'Zoom source timeline')
            button.connect('clicked', lambda _, f=factor: self._zoom(f)); zoom.append(button)
        header.set_center_widget(zoom)
        reset = Gtk.Button(label='Reset trim', tooltip_text='Include every source frame; keep speed and hold')
        reset.connect('clicked', lambda *_: self._reset_trim())
        resets = Gtk.Box(spacing=8)
        for label, method, tip in (('Split at playhead', '_split_at_playhead', 'Split the clip at the playhead (Ctrl+B)'),
                                   ('Remove piece at playhead', '_remove_piece_at_playhead',
                                    'Remove the piece under the playhead (Shift+Delete)')):
            button = Gtk.Button(label=label, tooltip_text=tip)
            button.connect('clicked', lambda _, m=method: getattr(self.owner, m)() if hasattr(self.owner, m) else None)
            resets.append(button)
        resets.append(reset)
        reset_all = Gtk.Button(label='Reset all', tooltip_text='Reset trim, speed and end hold; keep framing')
        reset_all.connect('clicked', lambda *_: self._reset_all())
        resets.append(reset_all); header.set_end_widget(resets)
        self.append(header)
        self.timeline = Gtk.DrawingArea(height_request=98, hexpand=True, tooltip_text='Drag In/Out guides or click near either boundary. Frame fields also support keyboard editing.')
        self.timeline.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect('drag-begin', self._begin); drag.connect('drag-update', self._move); drag.connect('drag-end', self._end)
        own_controller(self.timeline, drag)
        self.scroll = Gtk.ScrolledWindow(child=self.timeline, height_request=118,
                                        vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self._scroll_handler = self.scroll.get_hadjustment().connect('value-changed', lambda *_: self.timeline.queue_draw())
        timeline_row = Gtk.Box(spacing=18)
        self.scroll.set_hexpand(True)
        timeline_row.append(self.scroll)
        self.hold_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, valign=Gtk.Align.CENTER,
                                width_request=150, css_classes=['hold-card'])
        self.hold_card.append(Gtk.Label(label='Hold last frame', xalign=0))
        self.hold_count = Gtk.Label(xalign=0, css_classes=['monospace'])
        self.hold_card.append(self.hold_count); timeline_row.append(self.hold_card)
        self.append(timeline_row)
        self.cuts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, visible=False)
        cuts_header = Gtk.Box(spacing=8)
        cuts_header.append(Gtk.Label(label='Cuts', xalign=0, hexpand=True, css_classes=['heading']))
        restore_all = Gtk.Button(label='Restore all', tooltip_text='Restore every cut frame; keep In/Out',
                                 css_classes=['compact-button'])
        restore_all.connect('clicked', lambda *_: self._apply_cuts(cut_ops.clear_cuts(self.settings)))
        cuts_header.append(restore_all); self.cuts_box.append(cuts_header)
        self.cut_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.cuts_box.append(self.cut_rows); self._cuts_shown = ()
        self.append(self.cuts_box)
        self.detail = Gtk.Label(xalign=0, css_classes=['dim-label'])
        details = Gtk.Box(spacing=16)
        self.detail.set_hexpand(True)
        details.append(self.detail); details.append(self.summary)
        self.append(details)

    def set_context(self, sequence, settings):
        if sequence is not self.sequence: self._zoom(0)
        self.sequence, self.settings = sequence, settings
        self.set_sensitive(sequence is not None)
        if sequence is None:
            self.cancel(); self.summary.set_label('Choose a sequence'); self.detail.set_label('')
            self._sync_cuts(())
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
            self.speed_percent.set_value(timing.speed * 100)
            self.duration.set_value(timing.moving_frames / settings.output_fps)
            self.hold_enabled.set_active(settings.hold_seconds > 0)
            self._sync_hold()
        finally:
            self._syncing = False
        self.hold_card.set_visible(timing.hold_frames > 0)
        self.hold_count.set_label(f"{timing.hold_frames:,} frames")
        self.summary.set_label(f'{timing.output_frames:,} output frames  ·  {timing.duration:.2f} s')
        cut_count = len(settings.trim_cuts)
        cut_text = f'   ·   {cut_count} cut{"s" * (cut_count != 1)}' if cut_count else ''
        self.detail.set_label(f'{timing.trimmed_count:,} of {sequence.frame_count:,} source frames kept{cut_text}   ·   '
                              f'{timing.moving_frames:,} moving output frames   +   {timing.hold_frames:,} held frames')
        self._sync_cuts(settings.trim_cuts)
        paths = (sequence.frames[timing.kept_source(0)], sequence.frames[timing.kept_source(timing.trimmed_count - 1)])
        key = (sequence, settings)
        if key != self._preview_key:
            self.cancel()
            self._paths = paths
            self._preview_key = key
            for picture, caption, path in zip(self.pictures, self.captions, paths):
                picture.set_paintable(None); caption.set_label(f'{path.name} · Loading…')
            self._pending = self._generation, sequence, settings, self.owner._preview_cache_root() / "trim"
            self._start()
        self.timeline.queue_draw()

    def _edited(self, widget):
        if self._syncing or not self.sequence:
            return
        if widget is self.first:
            self._trim(trim_start=self.first.get_value_as_int() - 1)
        elif widget is self.last:
            end = self.last.get_value_as_int() - 1
            self._trim(trim_end=None if end == self.sequence.frame_count - 1 else end)
        elif widget is self.speed or widget is self.speed_percent:
            self._constant_speed(widget.get_value() / (100 if widget is self.speed_percent else 1))
        elif widget is self.duration:
            count = TimingMap(self.settings, self.sequence.frame_count).trimmed_count
            self._constant_speed(max(.1, min(8, count / self.settings.input_fps / self.duration.get_value())))
        else:
            seconds = self.hold.get_value() / (self.settings.output_fps if self.hold_units.get_selected() else 1)
            if self.hold_enabled.get_active():
                self._change(hold_seconds=seconds, hold_saved_seconds=seconds or self.settings.hold_saved_seconds)

    def _constant_speed(self, speed):
        self._change(retime_enabled=True, retime_speed=speed, retime_nodes=(), retime_preset='linear')

    def _sync_hold(self):
        seconds = self.settings.hold_seconds or self.settings.hold_saved_seconds
        frames = self.hold_units.get_selected() == 1
        value = seconds * self.settings.output_fps if frames else seconds
        self.hold.set_digits(0 if frames else 2)
        self.hold.set_increments(1 if frames else .01, 10 if frames else 1)
        self.hold.set_range(0, max(value, 86400 * (self.settings.output_fps if frames else 1)))
        self.hold.set_value(value)
        self.hold.set_sensitive(self.hold_enabled.get_active())
        self.hold_units.set_sensitive(self.hold_enabled.get_active())

    def _hold_unit_changed(self, *_):
        if self._syncing or not self.sequence: return
        self._syncing = True
        try: self._sync_hold()
        finally: self._syncing = False

    def _hold_toggled(self, *_):
        if self._syncing or not self.sequence: return
        saved = self.settings.hold_seconds or self.settings.hold_saved_seconds
        self._change(hold_seconds=saved if self.hold_enabled.get_active() else 0., hold_saved_seconds=saved)

    def _sync_cuts(self, cuts):
        self.cuts_box.set_visible(bool(cuts))
        if cuts == self._cuts_shown: return
        self._cuts_shown = cuts
        while child := self.cut_rows.get_first_child(): self.cut_rows.remove(child)
        for start, end in cuts:  # end is exclusive, so it is also the 1-based last cut frame
            row = Gtk.Box(spacing=8)
            frames = f'{start + 1:,}–{end:,}' if end - start > 1 else f'{end:,}'
            row.append(Gtk.Label(label=f'Cut {frames} · {end - start:,} frame{"s" * (end - start != 1)}',
                                 xalign=0, hexpand=True, css_classes=['monospace']))
            button = Gtk.Button(label='Restore', tooltip_text=f'Restore frame{"s" * (end - start != 1)} {frames}',
                                css_classes=['compact-button'])
            button.connect('clicked', lambda _, s=start: self._restore_cut(s))
            row.append(button); self.cut_rows.append(row)

    def _restore_cut(self, start):
        if self.sequence: self._apply_cuts(cut_ops.restore_cut(self.settings, self.sequence.frame_count, start))

    def _apply_cuts(self, result, commit=True):
        if self.sequence:
            self._change(commit=commit, trim_start=result.trim_start, trim_end=result.trim_end,
                         trim_cuts=result.trim_cuts, trim_splits=result.trim_splits,
                         transform_pieces=result.transform_pieces)

    def _trim(self, commit=True, **values):
        """Move In/Out; cuts and splits outside the new range are normalized away."""
        if not self.sequence: return
        self._apply_cuts(cut_ops.normalize(replace(self.settings, **values), self.sequence.frame_count), commit=commit)

    def _reset_trim(self):
        if self.sequence: self._change(**FULL_RANGE)

    def _reset_all(self):
        if not self.sequence: return
        self._change(**FULL_RANGE, hold_seconds=0., hold_saved_seconds=1., retime_enabled=False,
                     retime_speed=1., retime_preset='linear', retime_nodes=())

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
            if pixbuf is None:  # not loaded yet (or failed): keep the strip continuous
                ctx.set_source_rgb(*PANEL_2); ctx.rectangle(i * cell, 24, cell - 3, 64); ctx.fill()
                ctx.set_source_rgb(*LINE_STRONG); ctx.set_line_width(1)
                ctx.rectangle(i * cell + .5, 24.5, cell - 4, 63); ctx.stroke(); continue
            ctx.save(); ctx.rectangle(i * cell, 24, cell - 3, 64); ctx.clip(); ctx.translate(i * cell, 24)
            self.owner._draw_thumbnail(ctx, cell - 3, 64, pixbuf); ctx.restore()
        left = self.settings.trim_start / count * width
        right = (timing.last_source + 1) / count * width
        ctx.set_source_rgba(*rgba(STAGE, .65))
        ctx.rectangle(0, 24, left, 64); ctx.rectangle(right, 24, width - right, 64)
        for start, end in self.settings.trim_cuts: ctx.rectangle(start / count * width, 24, (end - start) / count * width, 64)
        ctx.fill()
        ctx.set_source_rgba(*rgba(LINE_STRONG, .8)); ctx.set_line_width(1)
        for start, end in self.settings.trim_cuts:  # diagonal hatching marks removed source ranges
            x0, x1 = start / count * width, end / count * width
            ctx.save(); ctx.rectangle(x0, 24, x1 - x0, 64); ctx.clip()
            for x in range(int(x0) - 64, int(x1) + 1, 8): ctx.move_to(x, 88); ctx.line_to(x + 64, 24)
            ctx.stroke(); ctx.restore()
        ctx.set_source_rgb(*SELECTION)
        for split in self.settings.trim_splits:
            x = round(split / count * width) + .5; ctx.move_to(x, 24); ctx.line_to(x, 88)
        ctx.stroke()
        ctx.set_source_rgb(*SELECTION); ctx.set_line_width(1.5); ctx.set_font_size(12)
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
        # Re-evaluate each preview against this snapshot. Crossing a split and
        # dragging back must restore it and its framing before release.
        self._drag = which, guide if abs(x - guide) <= 12 else x, self.settings
        # Guides stay thin; clicks anywhere in their half of the timeline select that boundary.
        self._move(gesture, 0, 0)

    def _move(self, _gesture, dx, _dy):
        if self._drag is None or not self.sequence: return
        which, x, original = self._drag
        count = self.sequence.frame_count
        boundary = round((x + dx) / max(1, self.timeline.get_width()) * count)
        if which == 'in':
            end = TimingMap(original, count).last_source
            moved = replace(original, trim_start=max(0, min(end, boundary)))
        else:
            end = max(original.trim_start, min(count - 1, boundary - 1))
            moved = replace(original, trim_end=None if end == count - 1 else end)
        self._apply_cuts(cut_ops.normalize(moved, count), commit=False)

    def _end(self, gesture, dx, dy):
        if self._drag is not None:
            self._move(gesture, dx, dy); self._drag = None
            self.owner._commit_project_from_ui()

    def cancel(self):
        self._generation += 1
        self._pending = self._paths = self._preview_key = None
        if self._runner: self._runner.cancel()

    def close(self):
        if self._scroll_handler:
            self.scroll.get_hadjustment().disconnect(self._scroll_handler)
            self._scroll_handler = None

    def _start(self):
        if self._runner or self._pending is None: return
        generation, sequence, settings, cache_root = self._pending; self._pending = None
        runner = self._runner = FFmpegRunner()
        try:
            self.owner._submit_image_work(self._worker, generation, sequence, settings, cache_root, runner)
        except RuntimeError as error:
            self._done(generation, [(None, None, str(error))] * 2)

    def _worker(self, generation, sequence, settings, cache_root, runner):
        results = []
        timing = TimingMap(settings, sequence.frame_count)
        project = Project(settings=settings)
        endpoints = ((timing.kept_source(0), 0), (timing.kept_source(timing.trimmed_count - 1), timing.moving_frames - 1))
        for source_index, output_frame in endpoints:
            if generation != self._generation or runner._cancelled.is_set(): break
            try:
                metadata, data = frame_preview(project, sequence, cache_root, runner,
                    source_index=source_index, output_frame=output_frame)
                loader = GdkPixbuf.PixbufLoader.new_with_type('png')
                loader.write(data); loader.close()
                results.append((loader.get_pixbuf(), (metadata['source_width'], metadata['source_height']), None))
            except Exception as error:
                results.append((None, None, str(error)))
        GLib.idle_add(self._done, generation, results)

    def _done(self, generation, results):
        self._runner = None
        if generation == self._generation:
            for picture, caption, path, (pixbuf, _, error) in zip(self.pictures, self.captions, self._paths, results):
                picture.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf) if pixbuf else None)
                caption.set_label(f'{path.name} · {error}' if error else path.name)
        self._start()
        return False
