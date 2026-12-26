"""One catalogue for keyboard routing, command search and portable shortcut preferences."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gtk

from ._storage import atomic_write_text
from .inspector_ui import TOOLS


@dataclass(frozen=True)
class Command:
    name: str
    label: str
    section: str
    defaults: tuple[str, ...]
    scope: str = 'window'


def _commands():
    def section(title, rows, scope='window'):
        for name, label, *keys in rows:
            yield Command(name, label, title, tuple(keys), scope)

    yield from section('Project', (
        ('new-project', 'New project', '<Primary>n'),
        ('open-project', 'Open project', '<Primary>o'),
        ('save-project', 'Save project', '<Primary>s'),
        ('save-as', 'Save project as', '<Primary><Shift>s'),
        ('undo', 'Undo', '<Primary>z'),
        ('redo', 'Redo', '<Primary><Shift>z', '<Primary>y'),
        ('duplicate-edit', 'Duplicate edit', '<Primary>d'),
        ('versions', 'Versions and history', '<Primary><Shift>h'),
        ('proxy-media', 'Manage proxies'),
        ('preferences', 'Preferences', '<Primary>comma'),
        ('commands', 'Find a command', '<Primary>k'),
        ('shortcuts', 'Keyboard shortcuts', '<Primary>question'),
        ('about', 'About Timelapse Maker'),
    ))
    yield from section('Media', (('bridge-takes', 'Join takes…'),))
    yield from section('Deliver', (('resolve-handoff', 'Resolve handoff…'),))
    yield from section('Workspace', (
        ('page-media', 'Open Media', '<Alt>1'),
        ('page-edit', 'Open Edit', '<Alt>2'),
        ('page-deliver', 'Open Deliver', '<Alt>3'),
        ('workspace-layout', 'Workspace layout'),
        ('layout-focus', 'Maximize viewer', '<Shift>f'),
        ('layout-fullscreen', 'Fullscreen', 'F11'),
        ('layout-detach', 'Second viewer'),
        ('layout-reset', 'Reset workspace'),
        ('library', 'Project library'),
        ('outputs', 'Output variants'),
        ('convert-video', 'Convert video'),
        ('delivery-queue', 'Delivery queue'),
    ))
    yield from section('Playback', (
        ('play', 'Play or pause', 'space'),
        ('previous-frame', 'Previous frame', 'Left'),
        ('next-frame', 'Next frame', 'Right'),
        ('first-frame', 'First frame', 'Home'),
        ('last-frame', 'Last frame', 'End'),
    ))
    yield from section('View', (
        ('compare', 'Compare before the selected tool', 'backslash'),
        ('fit', 'Fit to view', 'f'),
        ('actual', 'Actual size', '1'),
        ('zoom-in', 'Zoom in', 'plus', 'equal'),
        ('zoom-out', 'Zoom out', 'minus'),
    ))
    yield from section('Edit', (
        ('select', 'Select mode', 'a'),
        ('blade', 'Blade mode', 'b'),
        ('split', 'Split at the playhead', '<Primary>b'),
        ('delete', 'Remove selected piece or spot', 'Delete', 'BackSpace'),
        ('delete-here', 'Remove piece at playhead', '<Shift>Delete', '<Shift>BackSpace'),
        ('marker', 'Toggle marker', 'm'),
        ('snap', 'Toggle snapping', 'n'),
        ('previous-section', 'Previous section', 'Up'),
        ('next-section', 'Next section', 'Down'),
        ('previous-marker', 'Previous marker', '<Shift>Up'),
        ('next-marker', 'Next marker', '<Shift>Down'),
    ), 'edit')
    yield from section('Workspace focus', (
        ('focus-source', 'Focus the source or main viewer', '<Primary>1'),
        ('focus-result', 'Focus the result viewer', '<Primary>2'),
        ('focus-timeline', 'Focus the timeline', '<Primary>4'),
    ))
    yield from section('Edit focus', (
        ('focus-graph', 'Focus the active graph', '<Primary>3'),
        ('focus-inspector', 'Focus the selected tool in the Inspector', '<Primary>5'),
        ('focus-overview', 'Open the correction overview', '<Primary>0'),
    ), 'edit')
    yield from section('Viewer mode', (
        ('view-source', 'Show source'),
        ('view-split', 'Show source and result side by side'),
        ('view-result', 'Show result'),
        ('view-wipe', 'Wipe between source and result'),
        ('view-reference', 'Compare with a reference photo'),
        ('wipe-left', 'Move the wipe left', '<Alt>Left'),
        ('wipe-right', 'Move the wipe right', '<Alt>Right'),
    ), 'edit')
    yield from section('Review', (
        ('review-frames', 'Review photos'),
        ('pacing', 'Pacing and effects'),
        ('loop-around', 'Loop around the playhead', '<Shift>l'),
        ('loop-markers', 'Loop between markers', '<Primary><Shift>l'),
        ('loop-clear', 'Clear review loop', '<Alt>l'),
    ), 'edit')
    yield from section('Tools', (('tool-' + tool.replace('_', '-'), label, key.lower())
                                for tool, label, _icon, _family, key in TOOLS), 'edit')
    yield from section('Tool settings', (
        ('settings-coordinates', 'Edit coordinates or node values…', '<Primary><Shift>e'),
        ('settings-toggle', 'Enable or bypass the selected tool'),
        ('settings-reset', 'Reset the selected tool'),
        ('reset-warp-point', 'Reset selected Warp point'),
        ('settings-modified', 'Show changed parameters'),
        ('settings-scopes', 'Image scopes'),
        ('settings-presets', 'Save or apply a tool preset'),
        ('settings-copy', 'Copy tool settings', '<Primary><Shift>c'),
        ('settings-paste', 'Paste selected tools', '<Primary><Shift>v'),
        ('settings-current', 'Return to the current edit'),
        ('settings-before', 'Before the selected correction', '<Alt>backslash', '<Alt>b'),
        ('settings-solo', 'Solo the selected correction', '<Primary>backslash'),
        ('settings-bypass', 'Bypass all corrections', '<Primary><Alt>backslash', '<Primary><Alt>b'),
        ('settings-store-a', 'Store settings in A'),
        ('settings-store-b', 'Store settings in B'),
        ('settings-preview-a', 'Preview settings A'),
        ('settings-preview-b', 'Preview settings B'),
        ('settings-apply-a', 'Apply selected tools from A'),
        ('settings-apply-b', 'Apply selected tools from B'),
    ), 'edit')
    yield from section('Trim', (
        ('trim-first', 'Set first frame', 'i'),
        ('trim-last', 'Set last frame', 'o'),
    ), 'trim')
    yield from section('Timeline focus', (
        ('toggle-inclusion', 'Include or exclude this sequence', 'space'),
    ), 'timeline')
    yield from section('Graph focus', (
        ('curve-zoom-in', 'Zoom in on curves', 'plus', 'equal'),
        ('curve-zoom-out', 'Zoom out on curves', 'minus'),
        ('curve-fit', 'Fit curves to the clip', 'f'),
        ('graph-previous', 'Select previous node', 'bracketleft'),
        ('graph-next', 'Select next node', 'bracketright'),
        ('graph-add', 'Add node at playhead', 'n'),
        ('graph-delete', 'Remove selected node', 'Delete', 'BackSpace', '<Shift>Delete', '<Shift>BackSpace'),
        ('graph-up', 'Nudge node up', 'Up'),
        ('graph-down', 'Nudge node down', 'Down'),
        ('graph-up-far', 'Nudge node up further', '<Shift>Up'),
        ('graph-down-far', 'Nudge node down further', '<Shift>Down'),
        ('graph-rewind', 'Step back ten frames', '<Shift>Left'),
        ('graph-forward', 'Step forward ten frames', '<Shift>Right'),
    ), 'graph')
    yield from section('Viewer focus', (
        ('pan-left', 'Pan left or nudge handle left', 'Left'),
        ('pan-right', 'Pan right or nudge handle right', 'Right'),
        ('pan-up', 'Pan up or nudge handle up', 'Up'),
        ('pan-down', 'Pan down or nudge handle down', 'Down'),
    ), 'viewer')


COMMANDS = {item.name: item for item in _commands()}
MAX_BYTES = 64 * 1024
LOCAL = {'graph', 'timeline', 'viewer'}
_MODIFIERS = (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.ALT_MASK |
              Gdk.ModifierType.SUPER_MASK | Gdk.ModifierType.META_MASK | Gdk.ModifierType.HYPER_MASK)
_RESERVED = {'Escape', 'Return', 'KP_Enter', 'Tab', 'ISO_Left_Tab', 'Menu', 'Caps_Lock', 'Num_Lock',
             'Scroll_Lock', 'VoidSymbol', 'ISO_Level3_Shift', 'ISO_Level5_Shift'}


def path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'timelapse-maker' / 'shortcuts.json'


def key_signature(key, state):
    """Match logical keys regardless of Caps Lock or the Shift needed to type punctuation."""
    state = int(state) & int(_MODIFIERS)
    if key in (Gdk.KEY_plus, Gdk.KEY_question):
        state &= ~int(Gdk.ModifierType.SHIFT_MASK)
    return Gdk.keyval_to_lower(key), state


def accelerator(key, state):
    name = Gdk.keyval_name(key)
    if (not name or name in _RESERVED or name.startswith(('Control_', 'Shift_', 'Alt_', 'Meta_', 'Super_', 'Hyper_'))
            or (key == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK)):
        raise ValueError('Choose a shortcut other than a navigation key or a modifier alone.')
    key, modifiers = key_signature(key, state)
    return Gtk.accelerator_name(key, Gdk.ModifierType(modifiers))


def parse(text):
    if not isinstance(text, str) or not text or len(text) > 96 or '\x00' in text:
        raise ValueError('A shortcut must be a GTK accelerator such as <Control>k.')
    valid, key, state = Gtk.accelerator_parse(text)
    if not valid:
        raise ValueError(f'Unrecognized shortcut “{text}”.')
    return key_signature(key, state)


def label(text):
    key, state = parse(text)
    return Gtk.accelerator_get_label(key, Gdk.ModifierType(state))


def _compatible(one, other, signature):
    # Mutually exclusive focus targets may use the same key. Keep deliberate
    # focus-over-page defaults (N, Delete, arrows and Space) but flag new collisions.
    if one.scope == other.scope:
        return False
    if one.scope in LOCAL and other.scope in LOCAL:
        return True
    return (any(signature == parse(text) for text in one.defaults)
            and any(signature == parse(text) for text in other.defaults))


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('Duplicate shortcut setting.')
    return result


class Bindings:
    def __init__(self, changes=None):
        changes = {} if changes is None else changes
        if not isinstance(changes, dict) or set(changes) - set(COMMANDS):
            raise ValueError('Unknown command in keyboard shortcuts.')
        self.keys, self.index = {}, {}
        used = {}
        for command in COMMANDS.values():
            values = changes.get(command.name, command.defaults)
            if not isinstance(values, (tuple, list)) or len(values) > 4:
                raise ValueError('Each command accepts up to four shortcuts.')
            normalized = []
            for value in values:
                sig = parse(value)
                canonical = accelerator(*sig)
                for previous in used.get(sig, ()):
                    if not _compatible(command, previous, sig):
                        raise ValueError(f'{label(canonical)} is assigned to both {previous.label} and {command.label}.')
                used.setdefault(sig, []).append(command)
                self.index[command.scope, sig] = command.name
                normalized.append(canonical)
            self.keys[command.name] = tuple(normalized)

    def rebind(self, name, keys):
        return Bindings({**self.keys, name: keys})

    def describe(self, name):
        return ' / '.join(label(key) for key in self.keys[name])

    def lookup(self, key, state, scopes):
        signature = key_signature(key, state)
        return next((self.index[scope, signature] for scope in scopes if (scope, signature) in self.index), None)

    def save(self, destination=None):
        destination = path() if destination is None else Path(destination)
        if destination.suffix.lower() != '.json':
            raise ValueError('Choose a .json file for keyboard shortcuts.')
        destination.parent.mkdir(parents=True, exist_ok=True)
        data = {'format': 'timelapse-shortcuts', 'version': 1, 'bindings': self.keys}
        atomic_write_text(destination, json.dumps(data, ensure_ascii=False, indent=2) + '\n')

    @classmethod
    def load(cls, source=None):
        source = path() if source is None else Path(source)
        if not stat.S_ISREG(source.stat().st_mode):
            raise ValueError('Choose a regular keyboard shortcut file.')
        with source.open('rb') as stream:
            encoded = stream.read(MAX_BYTES + 1)
        if len(encoded) > MAX_BYTES:
            raise ValueError('Keyboard shortcut files cannot exceed 64 KiB.')
        try:
            data = json.loads(encoded.decode('utf-8'), object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError):
            raise ValueError('The selected file is not valid UTF-8 shortcut JSON.') from None
        if (not isinstance(data, dict) or data.get('format') != 'timelapse-shortcuts'
                or type(data.get('version')) is not int or data['version'] != 1
                or not isinstance(data.get('bindings'), dict)):
            raise ValueError('Expected a Timelapse Maker keyboard shortcut file (version 1).')
        return cls(data['bindings'])
