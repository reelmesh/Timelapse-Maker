"""Viewer trim display: side-by-side frames that follow a Roll/Ripple/Slip/Slide drag on the timeline."""
from collections.abc import Sequence
from dataclasses import dataclass

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Gsk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk, Pango
from . import palette

HINTS = {
    'Roll': 'both sides move · length kept',
    'Ripple': 'one side moves · length changes',
    'Slip': 'content moves inside the piece',
    'Slide': 'piece moves between its neighbours',
}
MARGIN, GAP, SPACING = 12, 12, 6


@dataclass(frozen=True)
class Pane:
    title: str
    caption: str
    texture: Gdk.Texture | None
    moving: bool = False


def _rgba(colour, alpha=1.0):
    rgba = Gdk.RGBA()
    rgba.red, rgba.green, rgba.blue, rgba.alpha = *colour, alpha
    return rgba


def _hex(colour):
    return '#' + ''.join(f'{round(c * 255):02x}' for c in colour)


def _rect(x, y, w, h):
    return Graphene.Rect().init(x, y, w, h)


class TrimView(Gtk.Widget):
    def __init__(self):
        super().__init__(accessible_role=Gtk.AccessibleRole.IMG, hexpand=True, vexpand=True)
        self._mode = 'Roll'
        self._panes: tuple[Pane, ...] = ()
        self._update_label()

    def set_mode(self, label: str) -> None:
        self._mode = label
        self._update_label()
        self.queue_draw()

    def set_panes(self, panes: Sequence[Pane]) -> None:
        self._panes = tuple(panes)
        self._update_label()
        self.queue_draw()

    def _update_label(self):
        parts = [f'{p.title.split(" · ")[0].lower()} {p.caption.split(" · ")[0].lower()}' for p in self._panes]
        self.accessible_label = ', '.join([f'Trim view: {self._mode}', *parts])  # GTK has no label getter; kept for tests
        self.update_property([Gtk.AccessibleProperty.LABEL], [self.accessible_label])

    def _text(self, markup, width, align=Pango.Alignment.LEFT):
        layout = self.create_pango_layout(None)
        layout.set_markup(markup, -1)
        layout.set_width(max(1, int(width)) * Pango.SCALE)
        layout.set_ellipsize(Pango.EllipsizeMode.END)
        layout.set_alignment(align)
        return layout

    def _header(self, width):
        hint = HINTS.get(self._mode, '')
        markup = f'<b>{_escape(self._mode)}</b>' + (f'   <span foreground="{_hex(palette.DIM)}">{_escape(hint)}</span>' if hint else '')
        return self._text(markup, width, Pango.Alignment.CENTER)

    def frame_rects(self, width, height):
        """Frame rectangles for the current panes: equal columns, one shared frame height, text bands reserved first."""
        n = len(self._panes)
        if not n:
            return []
        header_h = self._header(width).get_pixel_size()[1]
        line_h = self._text('<span size="small">Ag</span>', 100).get_pixel_size()[1]
        column = max(1.0, (width - 2 * MARGIN - (n - 1) * GAP) / n)
        fallback = next((p.texture.get_width() / p.texture.get_height() for p in self._panes if p.texture), 16 / 9)
        aspects = [p.texture.get_width() / p.texture.get_height() if p.texture else fallback for p in self._panes]
        top = MARGIN + header_h + MARGIN
        available = height - top - MARGIN - 2 * (line_h + SPACING)
        frame_h = max(0.0, min(available, *(column / a for a in aspects)))
        y = top + line_h + SPACING + (available - frame_h) / 2
        return [(MARGIN + i * (column + GAP) + (column - frame_h * a) / 2, y, frame_h * a, frame_h)
                for i, a in enumerate(aspects)]

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        snapshot.append_color(_rgba(palette.STAGE), _rect(0, 0, width, height))
        header = self._header(width - 2 * MARGIN)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(MARGIN, MARGIN))
        snapshot.append_layout(header, _rgba(palette.INK))
        snapshot.restore()
        n = len(self._panes)
        column = max(1.0, (width - 2 * MARGIN - (n - 1) * GAP) / max(1, n))
        for i, (pane, (x, y, w, h)) in enumerate(zip(self._panes, self.frame_rects(width, height))):
            left = MARGIN + i * (column + GAP)
            title = self._text(f'<span size="small">{_escape(pane.title)}</span>', column, Pango.Alignment.CENTER)
            caption = self._text(f'<span size="small" font_features="tnum">{_escape(pane.caption)}</span>', column, Pango.Alignment.CENTER)
            self._layout_at(snapshot, title, left, y - SPACING - title.get_pixel_size()[1], palette.INK if pane.moving else palette.MUTED)
            self._layout_at(snapshot, caption, left, y + h + SPACING, palette.DIM)
            if h < 1:
                continue
            bounds = _rect(x, y, w, h)
            if pane.texture is None:
                snapshot.append_color(_rgba(palette.PANEL), bounds)
                loading = self._text('Loading…', w, Pango.Alignment.CENTER)
                self._layout_at(snapshot, loading, x, y + (h - loading.get_pixel_size()[1]) / 2, palette.DIM)
            elif hasattr(snapshot, 'append_scaled_texture'):
                snapshot.append_scaled_texture(pane.texture, Gsk.ScalingFilter.LINEAR, bounds)
            else:
                snapshot.append_texture(pane.texture, bounds)
            # Border sits outside the frame so it never hides image pixels.
            edge = 2 if pane.moving else 1
            colour = _rgba(palette.SELECTION if pane.moving else palette.LINE)
            # Four filled strips: append_border draws nothing through these bindings.
            for strip in ((x - edge, y - edge, w + 2 * edge, edge), (x - edge, y + h, w + 2 * edge, edge),
                          (x - edge, y, edge, h), (x + w, y, edge, h)):
                snapshot.append_color(colour, _rect(*strip))

    @staticmethod
    def _layout_at(snapshot, layout, x, y, colour):
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.append_layout(layout, _rgba(colour))
        snapshot.restore()


def _escape(text):
    return GLib.markup_escape_text(text, -1)
