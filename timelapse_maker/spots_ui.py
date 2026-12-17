"""Spots Inspector body: heal dust spots and hot pixels (docs/CLEANUP_TOOLS.md).

``SpotsEditor(on_change)``; ``sync(settings)``. Patches: ``spots_enabled``, ``spots`` (``()`` from Clear all).
Viewer interaction is the window's: a click on the Source image adds ``(x, y, editor.radius)`` in source pixels,
drag moves a spot, scroll changes its radius, right-click or Delete removes it; the window sends the new tuple.
"""
from gi.repository import Gtk

from .cleanup_ui import CleanupEditor
from .engine import MAX_SPOTS


class SpotsEditor(CleanupEditor):
    ENABLE, LABEL = 'spots_enabled', 'Heal spots'
    DEFAULTS = {}  # Spots has no values besides the list; Clear all removes them

    def __init__(self, on_change):
        super().__init__(on_change, 'Click a spot on the Source image to heal it. Drag to move, scroll to resize, '
                                    'right-click or Delete to remove.')
        self.count = Gtk.Label(xalign=0, css_classes=['numeric'])
        self.add_row('Spots', self.count)
        self.size = Gtk.SpinButton.new_with_range(.5, 200, .5)
        self.size.set_digits(1); self.size.set_width_chars(5); self.size.set_halign(Gtk.Align.START)
        self.size.set_value(8)
        self.size.update_property([Gtk.AccessibleProperty.LABEL], ['Radius of new spots in source pixels'])
        self.add_row('New spot radius · px', self.size, self.size)
        self.clear = Gtk.Button(label='Clear all', halign=Gtk.Align.START)
        self.clear.connect('clicked', lambda *_: self.emit_patch(spots=()))
        self.add_row('', self.clear)
        self.reset.set_visible(False)
        self.finish()

    @property
    def radius(self) -> float:
        """Radius the window gives a newly added spot (UI state, not saved)."""
        return self.size.get_value()

    def _sync(self, s):
        count = len(s.spots)
        self.count.set_label(f'{count} of {MAX_SPOTS}' if count >= MAX_SPOTS else f'{count}')
        self.clear.set_sensitive(count > 0)
