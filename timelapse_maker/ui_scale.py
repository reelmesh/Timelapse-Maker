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
    def __init__(self, display, css_path):
        self.display = display
        self.css_path = Path(css_path)
        self._provider = None
        self._base_dpi = None
        self._scale = None

    @property
    def scale(self):
        return 1.0 if self._scale is None else self._scale

    def apply(self, scale):
        global _current
        if scale == self._scale:
            return
        from gi.repository import Gtk
        text = scale_css(self.css_path.read_text(encoding='utf-8'), scale)
        if self._provider is None:
            self._provider = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(self.display, self._provider,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        if hasattr(self._provider, 'load_from_string'):  # GTK >= 4.12
            self._provider.load_from_string(text)
        else:
            self._provider.load_from_data(text, -1)
        settings = Gtk.Settings.get_for_display(self.display)
        if self._base_dpi is None:
            # shortcut: the system DPI (incl. Large Text) is captured once; a later system change needs a restart.
            self._base_dpi = settings.props.gtk_xft_dpi if settings.props.gtk_xft_dpi > 0 else 96 * 1024
        settings.props.gtk_xft_dpi = round(self._base_dpi * scale)
        self._scale = _current = scale
