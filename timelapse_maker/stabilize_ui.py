"""Stabilize Inspector body: remove camera shake (docs/CLEANUP_TOOLS.md).

``StabilizeEditor(on_change)``; ``sync(settings)``; ``set_status(text, done, total)`` for the window's analysis state.
Patches: ``stabilize_enabled``, ``stabilize_smoothing`` (0 = Lock, else odd 3–301), ``stabilize_fill``,
``stabilize_region`` (``None`` from Reset area). Drawing the analysis area on the Source image is the window's
(rail tool), and it sends ``stabilize_region=(x, y, w, h)``.
"""
from gi.repository import Gtk

from .cleanup_ui import CleanupEditor
from .export_ui import ChoiceButtons

SMOOTH_DEFAULT = 31


class StabilizeEditor(CleanupEditor):
    ENABLE, LABEL = 'stabilize_enabled', 'Apply stabilize'
    DEFAULTS = {'stabilize_smoothing': 0, 'stabilize_fill': True, 'stabilize_region': None, 'stabilize_nodes': ()}

    def __init__(self, on_change):
        super().__init__(on_change, 'Lock removes all camera motion; Smooth keeps slow, intended motion. '
                                    'Drag on the Source image to choose the analysis area.')
        self.mode = ChoiceButtons({'lock': 'Lock', 'smooth': 'Smooth'})
        self.mode.update_property([Gtk.AccessibleProperty.LABEL], ['Stabilize mode'])
        self.mode.connect('changed', lambda w: self.emit_patch(
            stabilize_smoothing=0 if w.get_active_id() == 'lock' else self.smoothing.get_value_as_int()))
        self.add_row('Mode', self.mode)
        self.smoothing = self.window_spin('stabilize_smoothing', 'Stabilize smoothing window in frames')
        self.smoothing.set_value(SMOOTH_DEFAULT)
        self.add_row('Smoothing · frames', self.smoothing, self.smoothing)
        self.fill = Gtk.CheckButton(label='Zoom to fill', tooltip_text='Zoom just enough to hide the moving edges')
        self.fill.connect('toggled', lambda w: self.emit_patch(stabilize_fill=w.get_active()))
        self.add_row('', self.fill)
        self.area = Gtk.Label(xalign=0, css_classes=['numeric'])
        self.add_row('Analysis area', self.area)
        self.reset_area = Gtk.Button(label='Reset area', halign=Gtk.Align.START,
                                     tooltip_text='Analyze the centre 80 % of the frame')
        self.reset_area.connect('clicked', lambda *_: self.emit_patch(stabilize_region=None))
        self.add_row('', self.reset_area)
        self.status = Gtk.Label(xalign=0, wrap=True, max_width_chars=34, css_classes=['dim-label'])
        self.append(self.status)
        self.finish()

    def set_status(self, text: str, done: int | None = None, total: int | None = None) -> None:
        """Analysis state from the window: while ``done`` of ``total`` frames are analysed a progress bar shows them
        (as Deflicker's does); otherwise only the text, e.g. 'Ready · largest shift 3 × 2 px'."""
        self.status.set_label(text)
        busy = done is not None
        self.set_progress(done / max(1, total or 0) if busy else None,
                          f'{done:,} / {total:,} frames' if busy and total else 'Starting…')

    def _sync(self, s):
        smooth = s.stabilize_smoothing != 0
        self.mode.set_active_id('smooth' if smooth else 'lock')
        if smooth:
            self.smoothing.set_value(s.stabilize_smoothing)
        self.smoothing.set_sensitive(smooth)
        self.fill.set_active(s.stabilize_fill)
        region = s.stabilize_region
        self.area.set_label('Centre 80 %' if region is None else '{2} × {3} at {0}, {1}'.format(*region))
        self.reset_area.set_sensitive(region is not None)
