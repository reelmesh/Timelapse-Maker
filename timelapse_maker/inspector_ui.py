"""Edit page tool rail and Inspector panel; pure widgets that know nothing about the window."""
from collections.abc import Callable, Iterable

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, GObject, Graphene, Gtk, Pango  # noqa: E402

from .engine import RETIME_PRESETS  # noqa: E402
from .timeline import EDIT_KINDS, edit_kinds  # noqa: E402

# Workflow order (how people work through a clip), not processing order: the renderer composes every enabled
# correction in its own fixed order (EDIT_KINDS), so the Inspector can follow the workflow.
TOOLS = (
    ('trim', 'Trim', 'tm-trim-symbolic', 'time', 'T'),
    ('retime', 'Retime', 'tm-retime-symbolic', 'time', 'R'),
    ('deflicker', 'Deflicker', 'tm-deflicker-symbolic', 'time', 'D'),
    ('ramp', 'Exposure ramp', 'tm-ramp-symbolic', 'time', 'E'),
    ('color_drift', 'Colour drift', 'tm-color-drift-symbolic', 'time', 'G'),
    ('lens', 'Lens', 'tm-lens-symbolic', 'frame', 'L'),
    ('straighten', 'Level', 'tm-straighten-symbolic', 'frame', 'S'),
    ('warp', 'Warp', 'tm-warp-symbolic', 'frame', 'W'),
    ('stabilize', 'Stabilize', 'tm-stabilize-symbolic', 'frame', 'K'),
    ('transform', 'Transform', 'tm-transform-symbolic', 'frame', 'X'),
    ('crop', 'Crop', 'tm-crop-symbolic', 'frame', 'C'),
    ('pan_zoom', 'Pan/Zoom', 'tm-pan-zoom-symbolic', 'frame', 'Z'),
    ('denoise', 'Denoise', 'tm-denoise-symbolic', 'time', 'Q'),
    ('spots', 'Spots', 'tm-spots-symbolic', 'frame', 'H'),
)
WORKFLOW_GROUPS = (('Timing', ('trim', 'retime')),
                   ('Exposure & Colour', ('deflicker', 'ramp', 'color_drift')),
                   ('Optics & Geometry', ('lens', 'straighten', 'warp')),
                   ('Framing & Movement', ('stabilize', 'transform', 'crop', 'pan_zoom')),
                   ('Cleanup', ('denoise', 'spots')))
assert [tool for _, tools in WORKFLOW_GROUPS for tool in tools] == [tool[0] for tool in TOOLS]
_GROUP_OF = {tool: label for label, tools in WORKFLOW_GROUPS for tool in tools}
FRAME_TOOLS = tuple(tool[0] for tool in TOOLS if tool[3] == 'frame')
TIME_TOOLS = tuple(tool[0] for tool in TOOLS if tool[3] == 'time')
assert {tool[0] for tool in TOOLS} == set(EDIT_KINDS)
_TOOL = {tool[0]: tool for tool in TOOLS}
RAIL_TOOLS = tuple(_TOOL)
_RAIL_LABELS = {'ramp': 'Ramp', 'color_drift': 'Colour', 'pan_zoom': 'Pan/Zoom'}
_ROW_TITLES = {'trim': 'Trim & holds', 'straighten': 'Level & perspective'}
RAIL_TIPS = {'lens': 'Lens: correct distortion, vignetting and colour fringing',
             'ramp': 'Exposure ramp: ease changes in camera exposure while keeping the light trend',
             'color_drift': 'Colour drift: balance colour changes over time',
             'denoise': 'Denoise: combine neighbouring frames to reduce noise',
             'transform': 'Transform: drag on the Result image to move it; Shift+drag rotates, Ctrl+scroll zooms',
             'crop': 'Crop: drag on the Source image to draw the crop',
             'pan_zoom': 'Pan/Zoom: drag the start and end frames on the Source image',
             'straighten': 'Level: draw a level edge on the Source image (in perspective, edge A then edge B)',
             'warp': 'Warp: drag mesh points on the Result image',
             'spots': 'Spots: click the Source image to heal a spot; drag moves it, scroll sizes it, right-click removes it',
             'stabilize': 'Stabilize: drag the analysis area on the Source image',
             'trim': 'Trim: set In and Out on the source strip; the timeline switches to Trim (Roll and Ripple at edit points)',
             'retime': 'Retime: shape the speed curve under the viewer',
             'deflicker': 'Deflicker: set the reference area and inspect the brightness curve'}


def shortcut_for(tool_id: str) -> str:
    return _TOOL[tool_id][4]


def _num(value: float, digits: int = 0) -> str:
    """Format with a true minus sign."""
    text = f'{value:.{digits}f}'
    return text.replace('-', '−') if float(text) else text.lstrip('-')


def summaries(settings, frame_count: int | None) -> dict[str, str]:
    """One-line Inspector summary per correction; 'Off' (or 'Full clip') when not applied."""
    s, on = settings, edit_kinds(settings, frame_count=frame_count)
    # Switched on but still neutral (choosing a tool turns it on): say so instead of 'Off'.
    out = {kind: 'On · no change' if getattr(s, f'{kind}_enabled', False) is True else 'Off' for kind in EDIT_KINDS}
    if 'crop' in on:
        out['crop'] = f'{s.crop_width} × {s.crop_height} at {s.crop_x}, {s.crop_y}'
    if 'straighten' in on:
        out['straighten'] = 'Perspective' if s.straighten_mode == 'perspective' else f'{_num(s.straighten_angle, 1)}°'
    if 'transform' in on:
        out['transform'] = transform_summary(s)
    if 'pan_zoom' in on:
        out['pan_zoom'] = 'Ease in-out' if s.pan_zoom_motion == 'ease_in_out' else 'Linear'
    if 'warp' in on:
        count = len(s.warp_points)
        out['warp'] = f'{s.warp_columns} × {s.warp_rows} mesh · {count} point{"" if count == 1 else "s"}'
    if 'lens' in on:
        profile = s.lens_profile
        out['lens'] = profile.lens if profile is not None else f'Manual {_num(s.lens_manual_amount * 100)} %'
    if 'trim' in on:
        end = s.trim_end if s.trim_end is not None else (frame_count - 1 if frame_count else None)
        # One-based, like the Trim fields and the IN/OUT strip.
        parts = [f'Frames {s.trim_start + 1}–{end + 1}' if end is not None else f'From frame {s.trim_start + 1}']
        if s.trim_cuts:
            parts.append(f'{len(s.trim_cuts)} cut{"" if len(s.trim_cuts) == 1 else "s"}')
        if s.hold_seconds > 0:
            parts.append(f'hold {s.hold_seconds:g} s')
        out['trim'] = ' · '.join(parts)
    else:
        out['trim'] = 'Full clip'
    if 'retime' in on:
        parts = []
        if s.retime_nodes:
            parts.append(f'{len(s.retime_nodes)} nodes')
        elif s.retime_preset != 'linear':
            parts.append(RETIME_PRESETS[s.retime_preset][0])
        if s.retime_speed != 1.0:
            parts.append(f'{s.retime_speed:g}×')
        out['retime'] = ' · '.join(parts) or 'On'
    if 'deflicker' in on:
        out['deflicker'] = f'Strength {round(s.deflicker_strength * 100)} % · {s.deflicker_window} frames'
    if 'ramp' in on:
        out['ramp'] = f'{s.ramp_window} frames'
    if 'color_drift' in on:
        out['color_drift'] = f'Strength {round(s.color_drift_strength * 100)} % · {s.color_drift_window} frames'
    if 'spots' in on:
        count = len(s.spots)
        out['spots'] = f'{count} spot{"" if count == 1 else "s"}'
    if 'stabilize' in on:
        out['stabilize'] = ('Lock' if not s.stabilize_smoothing else f'Smooth · {s.stabilize_smoothing} frames') + (
            ' · zoom to fill' if s.stabilize_fill else '')
    if 'denoise' in on:
        out['denoise'] = f'{s.denoise_frames} frames · strength {round(s.denoise_strength * 100)} %'
    return out


def transform_summary(s) -> str:
    """Clip values, then how many pieces override them."""
    parts = []
    if any(s.transform_position):
        parts.append('Moved')
    zx, zy = s.transform_zoom
    if (zx, zy) != (1, 1):
        parts.append(f'{zx:.2f}×' if zx == zy else f'{zx:.2f} × {zy:.2f}')
    if s.transform_rotation:
        parts.append(f'{_num(s.transform_rotation, 1)}°')
    flips = [name for name, flag in (('H', s.transform_flip_horizontal), ('V', s.transform_flip_vertical)) if flag]
    if flips:
        parts.append('flip ' + '/'.join(flips))
    if s.transform_pieces:
        count = len(s.transform_pieces)
        parts.append(f'{count} piece{"" if count == 1 else "s"}')
    return ' · '.join(parts) or 'On'


def _icon(tool_id: str) -> Gtk.Image:
    image = Gtk.Image.new_from_icon_name(_TOOL[tool_id][2])
    image.add_css_class('fam-' + _TOOL[tool_id][3])
    return image


def _dot() -> Gtk.Box:
    dot = Gtk.Box(halign=Gtk.Align.END, valign=Gtk.Align.START, visible=False)
    dot.add_css_class('rail-dot')
    return dot


def _detach(widget: Gtk.Widget) -> None:
    parent = widget.get_parent()
    if parent is None:
        return
    if hasattr(parent, 'remove'):
        parent.remove(widget)
    elif hasattr(parent, 'set_child'):
        parent.set_child(None)
    else:
        widget.unparent()


class ToolRail(Gtk.Box):
    """The rail and Inspector share groups, ordering, selection and applied indicators."""

    def __init__(self, on_select: Callable[[str], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        self.add_css_class('tool-rail')
        self.set_size_request(56, -1)
        self._on_select, self._quiet = on_select, False
        self.buttons: dict[str, Gtk.ToggleButton] = {}
        self._selection_handlers = {}
        self._dots: dict[str, Gtk.Widget] = {}
        self._separators = {}
        self._labels = {}
        first = group = None
        for tool_id in RAIL_TOOLS:
            _id, label, _icon_name, family, key = _TOOL[tool_id]
            if _GROUP_OF[tool_id] != group:
                group = _GROUP_OF[tool_id]
                self._separators[group] = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL, visible=first is not None)
                self.append(self._separators[group])
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            content.append(_icon(tool_id))
            self._labels[tool_id] = Gtk.Label(label=_RAIL_LABELS.get(tool_id, label))
            content.append(self._labels[tool_id])
            overlay = Gtk.Overlay(child=content)
            self._dots[tool_id] = _dot()
            overlay.add_overlay(self._dots[tool_id])
            button = Gtk.ToggleButton(child=overlay, tooltip_text=f'{RAIL_TIPS[tool_id]} ({key})')
            if first is not None:
                button.set_group(first)
            button.add_css_class('rail-tool')
            button.add_css_class('fam-' + family)
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
            self._selection_handlers[button] = button.connect('toggled', self._toggled, tool_id)
            first = first or button
            self.buttons[tool_id] = button
            self.append(button)
        self.set_active('crop')

    def close(self):
        for button, handler in self._selection_handlers.items():
            button.disconnect(handler)
        self._selection_handlers.clear()

    def compact(self, active):
        if self.has_css_class('compact-rail') == active: return
        (self.add_css_class if active else self.remove_css_class)('compact-rail')
        for label in self._labels.values(): label.set_visible(not active)

    def show_tools(self, visible):
        previous = False
        for group, tools in WORKFLOW_GROUPS:
            present = any(tool in visible for tool in tools)
            self._separators[group].set_visible(previous and present)
            previous |= present
            for tool in tools:
                self.buttons[tool].set_visible(tool in visible)

    def _reveal(self):
        tool = self.active
        scroller = self.get_ancestor(Gtk.ScrolledWindow)
        if scroller and tool and self.buttons[tool].get_visible():
            button = self.buttons[tool]
            ok, point = button.compute_point(self, Graphene.Point())
            if ok:
                scroller.get_vadjustment().clamp_page(point.y - 3, point.y + button.get_height() + 3)
        return GLib.SOURCE_REMOVE

    def _toggled(self, button, tool_id):
        if button.get_active() and not self._quiet:
            self._on_select(tool_id)
            self._reveal()

    @property
    def active(self) -> str | None:
        return next((tool_id for tool_id, b in self.buttons.items() if b.get_active()), None)

    def set_active(self, tool_id: str) -> None:
        if self.active == tool_id: return
        self._quiet = True
        try:
            if tool_id in self.buttons:
                self.buttons[tool_id].set_active(True)
                self._reveal()
            else:
                for button in self.buttons.values(): button.set_active(False)
        finally:
            self._quiet = False

    def set_applied(self, kinds: Iterable[str]) -> None:
        kinds = set(kinds)
        for tool_id, dot in self._dots.items():
            dot.set_visible(tool_id in kinds)


class _Row(Gtk.Box):
    def __init__(self, tool_id: str, on_header, on_reset):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class('inspector-row')
        self.add_css_class('fam-' + _TOOL[tool_id][3])
        title = _ROW_TITLES.get(tool_id, _TOOL[tool_id][1])
        box = Gtk.Box(spacing=8)
        self.chevron = Gtk.Image.new_from_icon_name('pan-end-symbolic')
        box.append(self.chevron)
        box.append(_icon(tool_id))
        name = Gtk.Label(label=title, xalign=0)
        name.add_css_class('heading')
        box.append(name)
        self.summary = Gtk.Label(label='Off', xalign=1, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.summary.add_css_class('inspector-summary')
        self.summary.add_css_class('numeric')
        box.append(self.summary)
        self.dot = _dot()
        self.dot.set_valign(Gtk.Align.CENTER)
        box.append(self.dot)
        self.header = Gtk.Button(child=box)
        self.header.add_css_class('flat')
        self.header.add_css_class('inspector-row-header')
        self.header.connect('clicked', lambda _b: on_header(tool_id))
        self.slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.slot.add_css_class('inspector-body')
        # A zero-duration slide collapses the closed row. NONE keeps the hidden editor's full height.
        self.revealer = Gtk.Revealer(child=self.slot, transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                                     transition_duration=0)
        self.header.set_hexpand(True)
        self.top = Gtk.Box(css_classes=['inspector-row-top'])
        self.top.append(self.header)
        self.switch = None   # bind_switch puts it between the summary and Reset
        self.reset = Gtk.Button(icon_name='tm-reset-symbolic', valign=Gtk.Align.CENTER, tooltip_text=f'Reset {title}',
                                css_classes=['flat', 'inspector-reset'])
        self.reset.update_property([Gtk.AccessibleProperty.LABEL], [f'Reset {title}'])
        self.reset.connect('clicked', lambda _b: on_reset(tool_id))
        self.top.append(self.reset)
        self.append(self.top)
        self.append(self.revealer)
        self.set_expanded(False)

    @property
    def expanded(self) -> bool:
        return self.revealer.get_reveal_child()

    def set_expanded(self, expanded: bool) -> None:
        self.revealer.set_reveal_child(expanded)
        self.chevron.set_from_icon_name('pan-down-symbolic' if expanded else 'pan-end-symbolic')
        (self.add_css_class if expanded else self.remove_css_class)('expanded')
        self.header.update_state([Gtk.AccessibleState.EXPANDED], [int(expanded)])


class Inspector(Gtk.Box):
    """Right panel: clip header, correction rows in workflow order, footer."""

    def __init__(self, on_select: Callable[[str], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class('inspector')
        self._on_select = on_select
        self._active = None
        self._pinned = None
        self.on_toggle = None   # (tool_id, expanded) -> None: owners refresh a row's body when it opens
        self.on_reset = None    # tool_id -> None: the row's Reset button
        self.header = Gtk.Box(spacing=6, css_classes=['panel-header'])
        self.header.append(Gtk.Label(label='Inspector', xalign=0, hexpand=True))
        self.append(self.header)

        clip = Gtk.Box(spacing=10)
        clip.add_css_class('inspector-clip')
        self.thumbnail = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True, visible=False)
        self.thumbnail.set_size_request(40, 28)
        clip.append(self.thumbnail)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.clip_name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
        self.clip_name.add_css_class('heading')
        self.clip_meta = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.clip_meta.add_css_class('dim-label')
        self.clip_meta.add_css_class('numeric')
        text.append(self.clip_name)
        text.append(self.clip_meta)
        clip.append(text)
        self.append(clip)

        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.rows: dict[str, _Row] = {}
        for group, tools in WORKFLOW_GROUPS:
            rows.append(Gtk.Label(label=group, xalign=0, css_classes=['inspector-group']))
            for kind in tools:
                self.rows[kind] = _Row(kind, self._header_clicked, lambda tool: self.on_reset and self.on_reset(tool))
                rows.append(self.rows[kind])
        self._rows_box = rows
        self._scroller = Gtk.ScrolledWindow(child=rows, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.append(self._scroller)

        footer = Gtk.Box(spacing=6)
        footer.add_css_class('inspector-footer')
        footer.append(Gtk.Image.new_from_icon_name('changes-prevent-symbolic'))
        note = Gtk.Label(label='Corrections combine in a fixed order · originals unchanged', xalign=0,
                         wrap=True, hexpand=True)
        note.add_css_class('dim-label')
        footer.append(note)
        self.append(footer)

    def _header_clicked(self, tool_id):
        """A header opens or closes its row; any number stay open. Opening one makes it the active tool."""
        row = self.rows[tool_id]
        if row.expanded:
            row.set_expanded(False)
            if self.on_toggle: self.on_toggle(tool_id, False)
            return
        if self._on_select(tool_id) is not False:
            self.open(tool_id)
            self.set_active(tool_id)

    @property
    def active(self) -> str | None:
        return self._active

    @property
    def expanded(self) -> tuple[str, ...]:
        return tuple(kind for kind, row in self.rows.items() if row.expanded)

    def set_clip(self, name: str, meta: str, paintable: Gdk.Paintable | None) -> None:
        self.clip_name.set_label(name)
        self.clip_meta.set_label(meta)
        self.thumbnail.set_paintable(paintable)
        self.thumbnail.set_visible(paintable is not None)

    def body_slot(self, tool_id: str) -> Gtk.Box:
        return self.rows[tool_id].slot

    def set_body(self, tool_id: str, widget: Gtk.Widget) -> None:
        self.take_body(tool_id)
        _detach(widget)
        self.rows[tool_id].slot.append(widget)

    def take_body(self, tool_id: str) -> Gtk.Widget | None:
        widget = self.rows[tool_id].slot.get_first_child()
        if widget is not None:
            self.rows[tool_id].slot.remove(widget)
        return widget

    def set_active(self, tool_id: str) -> None:
        """Mark the tool the viewers follow; a newly active tool's row opens (others keep their state).

        Re-syncing the same tool leaves its row as the user left it, so a closed row stays closed."""
        if tool_id == self._active: return
        if self._active: self.rows[self._active].remove_css_class('active')
        self._active = tool_id
        self.rows[tool_id].add_css_class('active')
        self.open(tool_id)
        self.reveal(tool_id)

    def rows_resized(self, adjustment):
        # Notices in earlier tools may disappear after analysis. Respect a manual scroll.
        if self._pinned == adjustment.get_value():
            GLib.idle_add(self._scroll_to_row, self._active, self._pinned)

    def _scroll_to_row(self, tool_id, expected=None):
        row = self.rows[tool_id]
        adjustment = self._scroller.get_vadjustment()
        if (self._active == tool_id and row.expanded
                and (expected is None or expected == adjustment.get_value())):
            ok, point = row.compute_point(self._rows_box, Graphene.Point())
            if ok:
                adjustment.set_value(point.y)
                self._pinned = adjustment.get_value()
        return GLib.SOURCE_REMOVE

    def reveal(self, tool_id: str) -> None:
        """Scroll to the selected tool after its controls have been allocated."""
        self._pinned = None

        GLib.idle_add(self._scroll_to_row, tool_id)

    def open(self, tool_id: str) -> None:
        if not self.rows[tool_id].expanded:
            self.rows[tool_id].set_expanded(True)
            if self.on_toggle: self.on_toggle(tool_id, True)

    def bind_switch(self, tool_id: str, check: Gtk.CheckButton) -> Gtk.Switch:
        """On/off switch in the row header, kept in step with the editor's own enable checkbox.

        The checkbox stays the source of truth (history, validation and tests use it) and is hidden.
        """
        row = self.rows[tool_id]
        title = next(label for tool, label, *_ in TOOLS if tool == tool_id)
        switch = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text=check.get_label(), css_classes=['inspector-switch'])
        switch.update_property([Gtk.AccessibleProperty.LABEL], [f'{title}: {check.get_label()}'])
        check.bind_property('active', switch, 'active',
                            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        check.bind_property('sensitive', switch, 'sensitive', GObject.BindingFlags.SYNC_CREATE)
        check.set_visible(False)
        row.top.insert_child_after(switch, row.header)
        row.switch = switch
        return switch

    def set_summaries(self, summaries: dict[str, str], applied: Iterable[str]) -> None:
        applied = set(applied)
        for kind, row in self.rows.items():
            text = summaries.get(kind, '')
            if row.summary.get_label() != text:
                row.summary.set_label(text)
                row.summary.set_tooltip_text(text)
            row.dot.set_visible(kind in applied)
            (row.remove_css_class if kind in applied else row.add_css_class)('off')
