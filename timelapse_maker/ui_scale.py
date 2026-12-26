"""App-wide interface scale: a scaled stylesheet plus a multiplied text DPI.

GTK on Wayland has no per-app scale factor, which is why this module exists.
GTK is imported lazily so the pure functions stay testable without a display.
"""
import math
from pathlib import Path
import re

DESIGN_SIZE = (1920, 1000)
# A px length not glued to an identifier, so selectors such as `.icon-16px` stay untouched.
_PX = re.compile(r'(?<![\w#.-])(-?(?:\d+\.?\d*|\.\d+))px\b')
_current = 1.0


def _round_half_up(value):
    """Round half away from zero (1.5 -> 2), unlike Python's banker's round()."""
    return math.copysign(math.floor(abs(value) + 0.5), value)


def scale_css(text, scale):
    """Scale every px length; 0 and ±1px hairlines stay, other lengths never drop below 1px."""
    def replace(match):
        value = float(match.group(1))
        if value == 0 or abs(value) == 1:
            return match.group(0)
        scaled = _round_half_up(value * scale)
        if scaled == 0:
            scaled = math.copysign(1, value)
        return f'{int(scaled)}px'
    return _PX.sub(replace, text)


def fitting_scale(logical_width, logical_height, design=DESIGN_SIZE):
    """Largest scale <= 1.0, rounded down to 0.05, at which the design canvas fits; at least 0.5."""
    fit = min(1.0, logical_width / design[0], logical_height / design[1])
    return max(0.5, math.floor(fit * 20 + 1e-9) / 20)


def current_scale():
    """The last applied interface scale, for custom-drawn widgets."""
    return _current


class InterfaceScale:
    # GTK applies both the provider and text DPI to a display. The newest
    # window's stylesheet wins while other windows remain open.
    _active = {}

    def __init__(self, display, css_path):
        self.display = display
        self.css_path = Path(css_path)
        self._provider = None
        self._base_dpi = None
        self._scale = None
        self._closed = False

    @property
    def scale(self):
        return 1.0 if self._scale is None else self._scale

    def apply(self, scale):
        global _current
        if self._closed or scale == self._scale:
            return
        from gi.repository import Gtk
        text = scale_css(self.css_path.read_text(encoding='utf-8'), scale)
        settings = Gtk.Settings.get_for_display(self.display)
        active = self._active.setdefault(self.display, [])
        if self._provider is None:
            self._provider = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(self.display, self._provider,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self._base_dpi = active[0]._base_dpi if active else settings.props.gtk_xft_dpi
            active.append(self)
        if hasattr(self._provider, 'load_from_string'):  # GTK >= 4.12
            self._provider.load_from_string(text)
        else:
            self._provider.load_from_data(text, -1)
        self._scale = scale
        if active[-1] is self:
            settings.props.gtk_xft_dpi = self._dpi()
            _current = scale

    def _dpi(self):
        return round((self._base_dpi if self._base_dpi > 0 else 96 * 1024) * self.scale)

    def close(self):
        """Release only this window's stylesheet, preserving the original DPI sentinel."""
        global _current
        self._closed = True
        if self._provider is None:
            return
        from gi.repository import Gtk
        active = self._active[self.display]
        current = active[-1] is self
        active.remove(self)
        if not active:
            del self._active[self.display]
        if current:
            _current = active[-1].scale if active else 1.
        if not self.display.is_closed():
            Gtk.StyleContext.remove_provider_for_display(self.display, self._provider)
            settings = Gtk.Settings.get_for_display(self.display)
            if current and settings.props.gtk_xft_dpi == self._dpi():
                settings.props.gtk_xft_dpi = active[-1]._dpi() if active else self._base_dpi
        self._provider = None
