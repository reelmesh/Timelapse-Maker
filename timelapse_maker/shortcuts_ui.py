"""Keyboard shortcuts overview (Adw.ShortcutsDialog; Gtk.ShortcutsWindow is deprecated since GTK 4.18)."""
from gi.repository import Adw

SHORTCUTS = (
    ('Playback', (('Play or pause', 'space'), ('Previous frame', 'Left'), ('Next frame', 'Right'),
                  ('First frame', 'Home'))),
    ('Trim', (('Set first frame', 'i'), ('Set last frame', 'o'))),
    ('View', (('Hold to compare with original', 'backslash'), ('Fit to view', 'f'), ('Actual size', '1'),
              ('Zoom in', 'plus'), ('Zoom out', 'minus'))),
    ('Project', (('New project', '<Primary>n'), ('Open project', '<Primary>o'), ('Save project', '<Primary>s'),
                 ('Save project as', '<Primary><Shift>s'), ('Undo', '<Primary>z'), ('Redo', '<Primary><Shift>z'),
                 ('Preferences', '<Primary>comma'), ('Keyboard shortcuts', '<Primary>question'))),
)


def build_shortcuts_window(parent=None) -> Adw.ShortcutsDialog:
    """Return the dialog; callers present it with ``dialog.present(parent)``."""
    dialog = Adw.ShortcutsDialog()
    for title, items in SHORTCUTS:
        section = Adw.ShortcutsSection(title=title)
        for label, accelerator in items:
            section.add(Adw.ShortcutsItem.new(label, accelerator))
        dialog.add(section)
    return dialog
