"""Colour drift Inspector body: evens out frame-to-frame white-balance drift (docs/CLEANUP_TOOLS.md).

``ColorDriftEditor(on_change)``; ``sync(settings)``. Patches: ``color_drift_enabled``, ``color_drift_strength``
(0–1), ``color_drift_window`` (odd 3–301). See cleanup_ui for the contract.
"""
from .cleanup_ui import CleanupEditor


class ColorDriftEditor(CleanupEditor):
    ENABLE, LABEL = 'color_drift_enabled', 'Apply colour drift correction'
    DEFAULTS = {'color_drift_strength': 1., 'color_drift_window': 25}

    def __init__(self, on_change):
        super().__init__(on_change, 'Corrects the red/blue balance toward its smooth trend; brightness is left to '
                                    'Deflicker.')
        row, self.strength, self.percent = self.percent_scale('color_drift_strength', 'Colour drift strength percent')
        self.add_row('Strength', row, self.strength)
        self.window = self.window_spin('color_drift_window', 'Colour drift analysis window in frames')
        self.add_row('Analysis window · frames', self.window, self.window)
        self.finish()

    def _sync(self, s):
        self.strength.set_value(s.color_drift_strength * 100)
        self.window.set_value(s.color_drift_window)
