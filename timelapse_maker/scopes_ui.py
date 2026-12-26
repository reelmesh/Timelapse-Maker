"""Measure the source or corrected frame at one paused output tick."""
import math
from time import monotonic

from gi.repository import Gdk, GLib, Gtk

from .deflicker import _signature
from .engine import trimmed_sequence
from .palette import CURVE, INK, LINE_STRONG, MUTED, PLAYHEAD, SELECTION, STAGE, SUCCESS
from .preview import frame_preview
from .runner import FFmpegRunner
from .scopes import measure, SIZE
from .tool_settings_ui import _button, _Dialog, _label


_CHANNELS = (PLAYHEAD, SUCCESS, SELECTION)
_VIEWS = ('Source before corrections', 'Corrected output before encoding')
_CHARTS = ('Histogram', 'Waveform', 'RGB parade')
_HINTS = ('Red, green and blue sample counts by code value. Height uses a logarithmic scale.',
          'Luma by horizontal position, using Rec. 709 weights on full-range RGB values.',
          'Red, green and blue levels by horizontal position. Brighter dots mean more pixels.')


class ScopesDialog(_Dialog):
    def __init__(self, owner):
        super().__init__(owner, 'Image scopes')
        self.sequence, self.tick, self.clip = owner._preview_sequence(), owner._preview_index, owner.active_ref
        self.result = self.runner = None
        self.stage = Gtk.DropDown.new_from_strings(_VIEWS)
        self.stage.set_selected(1)
        self.stage.update_property([Gtk.AccessibleProperty.LABEL], ['Processing stage'])
        self.stage.connect('notify::selected', self._load)
        self.content.append(self.stage)
        header = Gtk.Box(spacing=12)
        self.picture = Gtk.Picture(width_request=130, height_request=84, can_shrink=True,
                                   content_fit=Gtk.ContentFit.CONTAIN)
        header.append(self.picture)
        self.description = _label()
        header.append(self.description)
        self.content.append(header)

        buttons = Gtk.Box(homogeneous=True, css_classes=['linked'])
        self.charts = []
        self.hint = _label(_HINTS[0])
        self.plot = Gtk.DrawingArea(height_request=190, vexpand=True)
        self.plot.set_draw_func(self._draw)
        for name in _CHARTS:
            button = Gtk.ToggleButton(label=name)
            if self.charts:
                button.set_group(self.charts[0])
            self.charts.append(button)
            button.connect('toggled', self._choose)
            buttons.append(button)
        self.charts[0].set_active(True)
        self.content.append(buttons)
        self.content.append(self.plot)
        self.content.append(self.hint)
        self.clipping = _label(heading=True)
        self.content.append(self.clipping)
        self.content.append(_label('Counts include any channel at 0 or 65,535 in the RGB16 preview. '
                                   'Scaling can hide clipping or introduce peaks.'))
        self.buttons.append(_button('Refresh', self._load))
        self.buttons.append(_button('Close', self.close))
        self.connect('closed', self._closed)
        owner._scopes_dialog = self
        self._load()

    def _closed(self, *_):
        if self.owner._scopes_dialog is self:
            self.owner._scopes_dialog = None

    def _cancel(self, *_):
        super()._cancel()
        if self.runner:
            self.runner.cancel()
            self.runner = None

    def _choose(self, button):
        if button.get_active():
            self.chart = self.charts.index(button)
            self.hint.set_label(_HINTS[self.chart])
            self.plot.update_property([Gtk.AccessibleProperty.LABEL], [_CHARTS[self.chart]])
            self.plot.queue_draw()

    def _progress(self, runner, phase, frame, total):
        if self.runner is runner and not self.owner._closed:
            progress = f' {frame:,} of {total:,}' if total > 1 else ''
            self.status.set_label(f'{phase}{progress}…')
        return False

    def _load(self, *_):
        self._cancel()
        self.result = None
        self.picture.set_paintable(None)
        self.description.set_label('')
        self.clipping.set_label('')
        self.plot.queue_draw()
        if not self.current():
            return
        view = 'output' if self.stage.get_selected() else 'source'
        self.status.set_label('Preparing image scopes…')
        root = self.owner._preview_cache_root()
        runner = FFmpegRunner()
        runner.analysis_cache = root / 'analyses'
        last = 0.

        def progress(phase, _index, _count, _name, frame, total):
            nonlocal last
            if monotonic() - last >= .15:
                last = monotonic()
                GLib.idle_add(self._progress, runner, phase, frame, total)

        def work(cancelled):
            settings = self.project.settings_for(self.clip)
            trimmed = trimmed_sequence(self.sequence, settings)
            signature = _signature(trimmed, cancelled)
            metadata, png = frame_preview(self.project, self.sequence, root, runner, view=view, output_frame=self.tick,
                                          status=progress)
            GLib.idle_add(self._progress, runner, 'Measuring', 0, 1)
            result = measure(png, cancelled)
            image = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))
            if signature != _signature(trimmed, cancelled):
                raise ValueError('The photos changed. Rescan the sequence and try again.')
            return metadata, image, result

        self._run(work, self._done)
        if self.cancel:
            self.runner = runner

    def _done(self, result, error):
        self.runner = None
        if error or not self.current():
            return
        if (self.owner._preview_sequence() is not self.sequence or self.tick != self.owner._preview_index
                or self.owner.active_ref != self.clip):
            self.status.set_label('The selection changed. Open scopes again for the selected frame.')
            return
        metadata, image, self.result = result
        data = self.result
        self.picture.set_paintable(image)
        source = metadata['source_index'] + 1
        self.description.set_label(f'Source photo {source:,} · Output frame {self.tick+1:,}\n'
                                   f'Sampled preview · {data.width:,} × {data.height:,}')
        count = data.width * data.height

        def clipped(value):
            return f'{value:,} ({100 * value / count:.2f}%)'

        self.clipping.set_label(f'Clipped shadows {clipped(data.shadows)}\n'
                                f'Clipped highlights {clipped(data.highlights)}')
        self.status.set_label('')
        self.plot.queue_draw()

    def _draw(self, _widget, ctx, width, height):
        ctx.set_source_rgb(*STAGE)
        ctx.paint()
        if not self.result:
            return
        left, top = 48, 14
        w, h = max(1, width - left - 12), max(1, height - top - 24)
        ctx.set_font_size(12)
        ctx.set_line_width(1)
        for i in range(5):
            y = top + h * i / 4
            ctx.set_source_rgb(*LINE_STRONG)
            ctx.move_to(left, y)
            ctx.line_to(left + w, y)
            ctx.stroke()
            if self.chart:
                ctx.set_source_rgb(*MUTED)
                ctx.move_to(6, y + 4)
                ctx.show_text(f'{100 - 25*i}%')
        if self.chart == 0:
            self._histogram(ctx, left, top, w, h)
        elif self.chart == 1:
            self._density(ctx, self.result.waveform, CURVE, left, top, w, h)
        else:
            for i, values in enumerate(self.result.parade):
                x = left + i * w / 3
                self._density(ctx, values, _CHANNELS[i], x, top, w / 3 - 1, h)
                ctx.set_source_rgb(*_CHANNELS[i])
                ctx.move_to(x + w / 6 - 4, top + h + 18)
                ctx.show_text('RGB'[i])

    def _histogram(self, ctx, left, top, w, h):
        peak = math.log1p(max(map(max, self.result.histogram)))
        for channel, colour in zip(self.result.histogram, _CHANNELS):
            ctx.set_source_rgba(*colour, .82)
            ctx.set_line_width(1.6)
            for i, value in enumerate(channel):
                x, y = left + w * i / 255, top + h * (1 - math.log1p(value) / peak)
                (ctx.line_to if i else ctx.move_to)(x, y)
            ctx.stroke()
        ctx.set_source_rgb(*INK)
        for x, label in ((left, '0'), (left + w/2 - 18, '32,768'), (left + w - 42, '65,535')):
            ctx.move_to(x, top + h + 18)
            ctx.show_text(label)

    @staticmethod
    def _density(ctx, values, colour, left, top, width, height):
        dx, dy = width / SIZE, height / SIZE
        scale = .8 / math.log1p(max(values))
        for index, count in enumerate(values):
            if count:
                row, column = divmod(index, SIZE)
                ctx.set_source_rgba(*colour, .2 + scale * math.log1p(count))
                ctx.rectangle(left + column * dx, top + (SIZE - row - 1) * dy, dx + .4, dy + .4)
                ctx.fill()
