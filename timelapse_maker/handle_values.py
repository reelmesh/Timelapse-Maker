"""Keyboard alternatives to viewer handles and curve drags. Only Apply commits a change."""
from dataclasses import dataclass, replace
from math import isfinite

from gi.repository import Gtk

from .deflicker import ev_anchors
from .engine import MAX_SPOTS
from .framing_pipeline import framing_domain
from .stabilize import node_delta, trimmed_nodes
from .straighten import validate_straighten
from .tool_settings import apply_parameters
from .tool_settings_ui import _Dialog, _button, _label, _TITLES
from .warp import validate_warp


@dataclass(frozen=True)
class Target:
    title: str
    field: str
    labels: tuple
    values: tuple
    index: int | None = None  # index into a list of spots, areas or nodes
    anchor: tuple | None = None  # normalized warp anchor and canvas dimensions
    axis: int | None = None
    selected: bool = False

    @property
    def removable(self):
        return self.anchor is not None or self.index is not None or self.field.startswith('straighten_')

    def integer(self, index):
        return self.field in ('stabilize_region', 'stabilize_regions', 'stabilize_exclusions') or (
            self.field.endswith('_nodes') and index == 0)

    def patch(self, settings, values, timing):
        """Keep edits in source coordinates. None resets a point or deletes an existing item."""
        existing = getattr(settings, self.field)
        if self.anchor is not None:
            u, v, w, h = self.anchor
            points = list(existing)
            index = next((i for i, p in enumerate(existing) if p[:2] == (u, v)), len(points))
            if index < len(points):
                points.pop(index)
            if values is not None and any(values):
                point = existing[index] if values == self.values and index < len(existing) else (
                    u, v, values[0]/w, values[1]/h)
                points.insert(index, point)
            return {self.field: tuple(points)}
        if self.field.startswith('straighten_'):
            if values is None and self.field == 'straighten_horizon':
                return {self.field: None, 'straighten_angle': 0.}
            return {self.field: values}
        if self.field == 'stabilize_region':
            return {self.field: values}
        rows = list(existing)
        if self.index is not None:
            rows.pop(self.index)
        if values is not None:
            if self.field.endswith('_nodes'):
                frame = values[0] - 1
                if timing.kept_position(frame) is None:
                    raise ValueError('Choose a source photo inside the retained range.')
                node = (frame, values[1]) if self.axis is None else (frame, self.axis, values[1])
                if any(n[:-1] == node[:-1] for n in rows):
                    raise ValueError('This photo already has a node. Choose it from the list to change it.')
                rows.append(node)
                rows.sort(key=lambda n: (n[1], n[0]) if self.axis is not None else n[0])
            else:
                rows.insert(self.index if self.index is not None else len(rows), values)
        return {self.field: tuple(rows)}


def targets(owner, snapshot, tool):
    s = snapshot.settings
    width, height = snapshot.dimensions
    if tool == 'straighten':
        x, y, w, h = framing_domain(s, snapshot.dimensions)
        labels = ('Start X · px', 'Start Y · px', 'End X · px', 'End Y · px')
        if s.straighten_mode == 'rotation':
            yield Target('Horizon', 'straighten_horizon', labels,
                         s.straighten_horizon or (x, y+h/2, x+w, y+h/2))
        else:
            for edge, top in (('a', y), ('b', y+h)):
                field = 'straighten_edge_' + edge
                yield Target('Edge ' + edge.upper(), field, labels, getattr(s, field) or (x, top, x+w, top),
                             selected=owner.straighten_editor.edge == edge)
    elif tool == 'warp':
        _, _, w, h = framing_domain(s, snapshot.dimensions)
        points = {p[:2]: p[2:] for p in s.warp_points}
        grid = owner.warp_editor.handles()
        for u, v in [*grid, *(p for p in points if p not in grid)]:
            dx, dy = points.get((u, v), (0., 0.))
            name = f'Anchor at {u*w:.2f}, {v*h:.2f} px'
            if (u, v) not in grid:
                name += ' · other grid'
            yield Target(name, 'warp_points', ('X offset · px', 'Y offset · px'), (dx*w, dy*h),
                         anchor=(u, v, w, h), selected=owner.warp_editor.selected == (u, v))
    elif tool == 'spots':
        labels = ('Centre X · px', 'Centre Y · px', 'Radius · px')
        for i, spot in enumerate(s.spots):
            yield Target(f'Spot {i+1}', 'spots', labels, spot, i, selected=i == getattr(owner, '_spot_selected', None))
        if len(s.spots) < MAX_SPOTS:
            yield Target('New spot', 'spots', labels, (width/2, height/2, owner.spots_editor.radius))
    elif tool == 'stabilize':
        tracking = owner.stabilize_editor.tracking
        labels = ('Left · px', 'Top · px', 'Width · px', 'Height · px')
        area = s.stabilize_region or (width//10, height//10, width-2*(width//10), height-2*(height//10))
        yield Target('Main tracking area', 'stabilize_region', labels, area)
        if s.stabilize_model != 'translation':
            for field, key, title, maximum in (('stabilize_regions', 'area', 'Tracking area', 3),
                                               ('stabilize_exclusions', 'mask', 'Exclusion', 4)):
                boxes = getattr(s, field)
                for i, box in enumerate(boxes):
                    number = i+2 if key == 'area' else i+1
                    yield Target(f'{title} {number}', field, labels, box, i,
                                 selected=tracking.target == key+str(i))
                if len(boxes) < maximum:
                    yield Target('New ' + title.lower(), field, labels, area, selected=tracking.pending == key)
        yield from node_targets(owner, s, 'stabilize_nodes', owner.stabilize_graph.selected)
    elif tool == 'ramp':
        yield from node_targets(owner, s, 'ramp_nodes', owner.ramp_editor.selected)
    elif tool == 'color_drift':
        colour = owner.cleanup_editors['color_drift']
        yield from node_targets(owner, s, colour._field(), colour.selected)


def node_targets(owner, settings, field, selected):
    source = owner._source_preview_index(owner._preview_index)
    graph = field == 'stabilize_nodes'
    labels = ('Source photo', 'Offset · px' if graph else 'Offset · stops')
    title = {'color_drift_nodes': 'Warmth', 'color_drift_tint_nodes': 'Tint', 'ramp_nodes': 'Exposure'}.get(field)
    focus = owner.get_focus() is owner.stabilize_graph
    for axis in ((0, 1) if graph else (None,)):
        name = 'Motion ' + 'XY'[axis] if graph else title
        exists = False
        for i, row in enumerate(getattr(settings, field)):
            frame = row[0]
            if graph and row[1] != axis:
                continue
            exists |= frame == source
            active = (selected == (frame, axis) and focus) if graph else selected == frame
            yield Target(f'{name} · photo {frame+1:,}', field, labels, (frame+1, row[-1]), i,
                         axis=axis, selected=active or (not graph and selected is None and frame == source))
        if not exists and source is not None:
            count = owner._preview_timing.last_source - settings.trim_start + 1
            anchors = (trimmed_nodes(settings, count) if graph else
                       ev_anchors(getattr(settings, field), settings.trim_start, count))
            delta = node_delta(anchors, axis or 0, source-settings.trim_start, count)
            yield Target(f'New {name[0].lower()+name[1:]} node', field, labels, (source+1, round(delta, 3)), axis=axis,
                         selected=(not graph or focus and axis == 0) and selected is None)


class HandleValues(_Dialog):
    def __init__(self, owner, snapshot):
        super().__init__(owner, 'Edit coordinates or node values')
        self.set_content_width(440)
        self.set_content_height(420)
        self.snapshot = snapshot
        self.ref = owner.active_ref
        self.targets = tuple(targets(owner, snapshot, self.tool))
        if not self.targets:
            raise ValueError('Move the playhead to a retained photo.')
        title = _TITLES[self.tool]
        dimensions = snapshot.dimensions
        if self.tool == 'warp':
            dimensions = framing_domain(snapshot.settings, dimensions)[2:]
            title += ' · Result canvas'
        else:
            title += ' · Source'
        self.content.append(_label(f'{title} · {dimensions[0]} × {dimensions[1]} px', heading=True))
        self.select = Gtk.DropDown.new_from_strings([item.title for item in self.targets])
        self.select.update_property([Gtk.AccessibleProperty.LABEL], ['Handle or node'])
        self.select.set_selected(next((i for i, t in enumerate(self.targets) if t.selected), 0))
        self.select.connect('notify::selected', self._populate)
        self.content.append(self.select)
        self.form = Gtk.Grid(row_spacing=6, column_spacing=10)
        self.content.append(self.form)
        self.remove = _button('Remove', lambda: self.apply(remove=True))
        self.buttons.append(self.remove)
        self.buttons.append(_button('Cancel', self.close))
        self.buttons.append(_button('Apply', self.apply, suggested=True))
        self._populate()
        self.set_focus(self.fields[0])

    def _populate(self, *_):
        while child := self.form.get_first_child():
            self.form.remove(child)
        self.target = self.targets[self.select.get_selected()]
        self.fields = []
        for i, (name, value) in enumerate(zip(self.target.labels, self.target.values)):
            entry = Gtk.Entry(text=str(value), hexpand=True, input_purpose=Gtk.InputPurpose.NUMBER)
            entry.update_property([Gtk.AccessibleProperty.LABEL], [name])
            entry.connect('activate', self._advance)
            self.form.attach(Gtk.Label(label=name, xalign=0, mnemonic_widget=entry), 0, i, 1, 1)
            self.form.attach(entry, 1, i, 1, 1)
            self.fields.append(entry)
        self.remove.set_visible(self.target.removable)
        self.remove.set_label('Reset point' if self.target.anchor else 'Remove')
        enabled = getattr(self.snapshot.settings, self.tool + '_enabled')
        self.status.set_label('Press Enter to advance. Escape cancels.' if enabled else
                              'This tool is off. Apply stores the values without enabling it.')

    def _advance(self, widget):
        index = self.fields.index(widget)+1
        if index < len(self.fields):
            self.fields[index].grab_focus()
        else:
            self.apply()

    def _values(self):
        result = []
        for field, label in zip(self.fields, self.target.labels):
            text = field.get_text().strip().replace('−', '-')
            if '_' not in text:
                try:
                    value = float(text)
                    if isfinite(value):
                        integer = self.target.integer(len(result))
                        if not integer or value.is_integer():
                            result.append(int(value) if integer else value)
                            continue
                except ValueError:
                    pass
            field.grab_focus()
            raise ValueError(f'Check {label}. Enter a valid number in the displayed unit.')
        return tuple(result)

    def apply(self, *, remove=False):
        w = self.owner
        if not self.current() or w.active_ref != self.ref or w.inspector.active != self.tool:
            self.status.set_label('The selection changed. Close this window and select the tool again.')
            return
        try:
            values = None if remove else self._values()
            patch = self.target.patch(self.snapshot.settings, values, w._preview_timing)
            project = apply_parameters(self.project, w._preview_sequence(), self.snapshot.dimensions, self.tool, patch)
            # Bypassed geometry must still be safe to enable later.
            saved = project.settings_for(self.ref)
            if self.tool == 'warp' and not saved.warp_enabled:
                validate_warp(replace(saved, warp_enabled=True), self.snapshot.dimensions)
            elif self.tool == 'straighten' and not saved.straighten_enabled:
                validate_straighten(replace(saved, straighten_enabled=True), self.snapshot.dimensions)
        except (ValueError, OverflowError) as error:
            self.status.set_label(str(error))
            return
        self._commit(project)
