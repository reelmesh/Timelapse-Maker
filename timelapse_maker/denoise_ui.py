"""Denoise Inspector body: temporal noise reduction over neighbouring frames (docs/CLEANUP_TOOLS.md).

``DenoiseEditor(on_change)``; ``sync(settings)``. Patches: ``denoise_enabled``, ``denoise_frames`` (3, 5 or 7),
``denoise_strength`` (0–1). See cleanup_ui for the contract.
"""
from gi.repository import Gtk

from .cleanup_ui import CleanupEditor
from .export_ui import ChoiceButtons


class DenoiseEditor(CleanupEditor):
    ENABLE, LABEL = 'denoise_enabled', 'Apply denoise'
    DEFAULTS = {'denoise_frames': 3, 'denoise_strength': .5}

    def __init__(self, on_change):
        super().__init__(on_change, 'Averages each pixel with the same pixel in neighbouring frames; moving things '
                                    'are left alone. More frames remove more noise and need more memory.')
        self.frames = ChoiceButtons({'3': '3', '5': '5', '7': '7'})
        self.frames.update_property([Gtk.AccessibleProperty.LABEL], ['Denoise frames'])
        self.frames.connect('changed', lambda w: self.emit_patch(denoise_frames=int(w.get_active_id())))
        self.add_row('Frames', self.frames)
        row, self.strength, self.percent = self.percent_scale('denoise_strength', 'Denoise strength percent')
        self.add_row('Strength', row, self.strength)
        self.finish()

    def _sync(self, s):
        self.frames.set_active_id(str(s.denoise_frames))
        self.strength.set_value(s.denoise_strength * 100)
