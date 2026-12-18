"""Shared base for the clean-up tool Inspector bodies (docs/CLEANUP_TOOLS.md).

Each editor is a pure widget. The window passes ``on_change(patch)``; ``patch`` is a dict of RenderSettings field
names to new values for the current clip. The editor never changes settings itself; the window applies the patch
(one undo step) and calls ``sync(settings)`` again with the result (``None`` = no clip: the editor goes insensitive).
The enable checkbox is ``editor.enabled`` (class ``tool-enable``), so ``Inspector.bind_switch`` can mirror it.
"""
from collections.abc import Callable

from gi.repository import Gtk


def form_label(text, widget=None):
    """Inspector form label: dim 96 px column, wraps instead of widening the column."""
    return Gtk.Label(label=text, xalign=0, wrap=True, max_width_chars=12, width_request=96,
                     mnemonic_widget=widget, css_classes=['form-label'])


def odd_window(value: int) -> int:
    """Nearest valid odd analysis window, 3–301."""
    return max(3, min(301, int(value) | 1))


class CleanupEditor(Gtk.Box):
    """Enable checkbox, a form grid, a Reset button and a dim hint; subclasses add rows and implement _sync."""
    ENABLE = ''        # RenderSettings bool field
    LABEL = ''         # enable checkbox label
    DEFAULTS = {}      # what Reset restores (never the enable field)

    def __init__(self, on_change: Callable[[dict], None], hint: str = ''):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=['inspector-form'])
        self.on_change = on_change
        self.settings = None
        self._syncing = False
        self._sent = {}  # window values sent since the last sync: GTK repeats value-changed after a correction
        self.enabled = Gtk.CheckButton(label=self.LABEL, css_classes=['tool-enable'])
        self.enabled.connect('toggled', lambda w: self.emit_patch(**{self.ENABLE: w.get_active()}))
        self.append(self.enabled)
        self.form = Gtk.Grid(row_spacing=6, column_spacing=8)
        self.append(self.form)
        self._rows = 0
        self.reset = Gtk.Button(label='Reset', halign=Gtk.Align.START, tooltip_text='Restore the default values')
        self.reset.connect('clicked', lambda *_: self.emit_patch(**self.DEFAULTS))
        self.hint = Gtk.Label(label=hint, xalign=0, wrap=True, max_width_chars=34, css_classes=['dim-label'])
        # Background work this tool waits on (analysis, proxies, effect frames), shown like Deflicker's analysis.
        self.progress = Gtk.ProgressBar(show_text=True, visible=False, css_classes=['tool-progress'])

    def finish(self):
        """Call at the end of a subclass __init__: Reset and the hint go below the form."""
        self.add_row('', self.reset)
        self.append(self.progress)
        self.append(self.hint)
        self.sync(None)

    def set_progress(self, fraction: float | None, text: str = '') -> None:
        """Show the progress bar at ``fraction`` (0–1) with ``text``; None hides it."""
        self.progress.set_visible(fraction is not None)
        if fraction is not None:
            self.progress.set_fraction(max(0., min(1., fraction))); self.progress.set_text(text)

    def add_row(self, label: str, widget: Gtk.Widget, mnemonic: Gtk.Widget | None = None) -> None:
        self.form.attach(form_label(label, mnemonic), 0, self._rows, 1, 1)
        self.form.attach(widget, 1, self._rows, 1, 1)
        self._rows += 1

    def emit_patch(self, **patch) -> None:
        if not self._syncing and self.settings is not None:
            self.on_change(patch)

    def sync(self, settings) -> None:
        self.settings = settings
        self._sent.clear()
        self._syncing = True
        try:
            self.set_sensitive(settings is not None)
            if settings is not None:
                self.enabled.set_active(getattr(settings, self.ENABLE))
                self._sync(settings)
        finally:
            self._syncing = False

    def _sync(self, settings) -> None:
        raise NotImplementedError

    # Field builders

    def window_spin(self, field: str, accessible: str) -> Gtk.SpinButton:
        """Odd 3–301 frame window; even typed values round up to the next odd one."""
        spin = Gtk.SpinButton.new_with_range(3, 301, 2)
        spin.set_numeric(True); spin.set_width_chars(5); spin.set_halign(Gtk.Align.START)
        spin.update_property([Gtk.AccessibleProperty.LABEL], [accessible])

        def changed(widget):
            if self._syncing: return
            value = odd_window(widget.get_value_as_int())
            if value != widget.get_value_as_int():
                self._syncing = True
                try: widget.set_value(value)
                finally: self._syncing = False
            if self._sent.get(field) != value:
                self._sent[field] = value
                self.emit_patch(**{field: value})
        spin.connect('value-changed', changed)
        return spin

    def percent_scale(self, field: str, accessible: str) -> tuple[Gtk.Box, Gtk.Scale, Gtk.Label]:
        """0–100 % slider for a 0–1 field, with its value beside it."""
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        scale.set_draw_value(False); scale.set_hexpand(True)
        scale.update_property([Gtk.AccessibleProperty.LABEL], [accessible])
        percent = Gtk.Label(width_chars=4, css_classes=['monospace'])
        scale.connect('value-changed', lambda w: (percent.set_label(f'{w.get_value():.0f}%'),
                                                  self.emit_patch(**{field: round(w.get_value()) / 100})))
        box = Gtk.Box(spacing=8)
        box.append(scale); box.append(percent)
        return box, scale, percent
