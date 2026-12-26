"""Private workspace preferences. No project settings and no second decode clock."""
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path

from gi.repository import Adw, GLib, Gtk

from .window_lifetime import own_controller, release_dialog
from ._storage import atomic_write_text
from .inspector_ui import RAIL_TOOLS, TOOLS
from .ui_scale import current_scale

SIZES = {'inspector_width': (300, 960), 'graph_height': (120, 900), 'timeline_height': (120, 900)}
TITLES = {key: title for key, title, *_ in TOOLS}


@dataclass(frozen=True)
class Layout:
    inspector_width: int = 352
    graph_height: int = 250
    timeline_height: int = 208
    inspector: bool = True
    rail: bool = True
    graph: bool = True
    compact: bool = False
    tools: tuple = RAIL_TOOLS
    favourites: tuple = ()

    def __post_init__(self):
        for key, (low, high) in SIZES.items():
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError("Invalid panel size.")
        if any(type(x) is not bool for x in (self.inspector, self.rail, self.graph, self.compact)):
            raise ValueError("Invalid layout visibility.")
        for key in ('tools', 'favourites'):
            tools = getattr(self, key)
            if (not isinstance(tools, (tuple, list)) or len(set(tools)) != len(tools)
                    or not set(tools) <= set(TITLES)):
                raise ValueError("Unknown or duplicate tool.")
            object.__setattr__(self, key, tuple(tools))


def _name(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 48 or not text.isprintable():
        raise ValueError("Use a layout name of up to 48 characters.")
    return text.strip()


def load(path):
    if path.is_symlink():
        raise ValueError("Invalid layout file.")
    if not path.exists():
        return Layout(), {}, {}, {}
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError("Invalid layout file.")
    data = json.loads(path.read_text())
    if type(data['version']) is not int or data['version'] != 1 or len(data['saved']) > 24:
        raise ValueError("Unsupported workspace layout.")
    saved = {_name(k): Layout(**v) for k, v in data['saved'].items()}
    if len(saved) != len(data['saved']):
        raise ValueError("Duplicate workspace layout names.")
    views = {k: v for k, v in data['views'].items()
             if k in TITLES and v in ('source', 'split', 'wipe', 'result')}
    counts = {k: v for k, v in data['counts'].items() if k in TITLES and type(v) is int and 0 <= v <= 999999}
    return Layout(**data['active']), saved, views, counts


class WorkspaceLayout:
    def __init__(self, owner):
        self.owner = owner
        self.focus = self.full = False
        self.second = self.dialog = self._last = None
        self.path = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'timelapse-maker' / 'workspace.json'
        self._unreadable = False
        try:
            self.active, self.saved, owner._remembered_views, self.counts = load(self.path)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
            self.active, self.saved, self.counts = Layout(), {}, {}
            self._unreadable = True
            owner._toast("Workspace settings could not be read. Reset workspace to save a new layout.")
        # The timeline moves between two dividers. Both use the same saved height.
        self.panes = {owner.edit_paned: 'inspector_width', owner.edit_vpaned: 'graph_height',
                      owner.edit_split: 'timeline_height',
                      owner.deliver_timeline_slot.get_parent(): 'timeline_height'}
        self._resized = set()
        self._pending_placement = set()
        self._placement_clock = None
        for pane in self.panes:
            drag = Gtk.GestureDrag(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            def begin(_drag, x, y, widget=pane):
                target = widget.pick(x, y, Gtk.PickFlags.DEFAULT)
                if target is widget or (target and target.get_parent() is widget and target.get_css_name() == 'separator'):
                    self._resized.add(widget)
            drag.connect('drag-begin', begin)
            own_controller(pane, drag)
            owner._listen(pane, 'notify::position', self._position_changed)
        for panel in (owner.inspector, owner.curve_panel, owner.timeline_editor):
            owner._listen(panel, 'map', self._restore_panel)
        self.monitors = owner.get_display().get_monitors()
        self._monitors_changed = self.monitors.connect('items-changed', self._monitor_change)
        self._resize_source = None
        self._apply(self.active)
        self._resize_signal = owner.rail_scroll.get_vadjustment().connect('changed', self._resize_rail)
        owner._listen(owner.workspace, 'notify::visible-child', lambda *_: self.sync())
        owner._listen(owner.viewer, 'notify::visible', lambda *_: self._sync_mirror())
        owner._listen(owner, 'notify::fullscreened', self._fullscreen_changed)

    def _resize_rail(self, adjustment):
        # The adjustment changes mid-allocation. Revealing labels here would change the minimum width.
        if self._resize_source is None:
            self._resize_source = GLib.idle_add(self._density, adjustment)

    def _density(self, adjustment):
        self._resize_source = None
        height = adjustment.get_page_size()
        compact = self.active.compact or 0 < height < current_scale() * (len(self.active.tools) * 46 + 70)
        self.owner.tool_rail.compact(compact)

    def _position_changed(self, pane, _property):
        # Keep a drag (or a keyboard adjustment) before the next page unmaps the panel.
        if pane in self._resized or pane.has_focus():
            self._capture(pane)

    def _restore_panel(self, panel):
        pane = panel.get_parent()
        if pane == self.owner.deliver_timeline_slot:
            pane = pane.get_parent()
        if pane in self.panes:
            self._resized.discard(pane)
            pane._placed = False
            # A remapped divider can keep its old allocation without a max-position
            # notification. Wait for GTK to finish moving and measuring the child.
            self._pending_placement.add(pane)
            if self._placement_clock is None:
                self._placement_clock = panel.get_frame_clock()
                if self._placement_clock:
                    self._placement_signal = self._placement_clock.connect('after-paint', self._place_panels)

    def _place_panels(self, clock):
        clock.disconnect(self._placement_signal)
        self._placement_clock = None
        pending, self._pending_placement = self._pending_placement, set()
        for pane in pending:
            if (pane.get_mapped() and pane.get_end_child() and pane.get_end_child().get_mapped()
                    and pane not in self._resized):
                pane._placed = False
                self.owner._place_edit_split(pane, None, getattr(self.active, self.panes[pane]))

    def _capture(self, changed=None, *, explicit=False):
        w = self.owner
        changes = {}
        for pane, key in self.panes.items():
            if changed is not None and pane != changed:
                continue
            if changed is None and not explicit and pane not in self._resized:
                continue
            if not pane.get_mapped() or not pane.get_end_child() or not pane.get_end_child().get_mapped():
                continue
            if key == 'timeline_height' and not w.timeline_editor.get_mapped():
                continue
            extent = pane.get_width() if key == 'inspector_width' else pane.get_height()
            size = round((extent - pane.get_position() - 1) / current_scale())
            low, high = SIZES[key]
            if low <= size <= high:
                changes[key] = size
        if changes:
            self.active = replace(self.active, **changes)
            for pane, key in self.panes.items():
                if key in changes:
                    pane._layout_size = changes[key]
        if changed is None:
            self._resized.clear()

    def _apply(self, layout):
        self._resized.clear()
        self.escape()
        self.active = layout
        w = self.owner
        w.tool_rail.show_tools(set(layout.tools))
        self._resize_rail(w.rail_scroll.get_vadjustment())
        (w.edit_body.add_css_class if layout.compact else w.edit_body.remove_css_class)('compact-layout')
        self.sync()
        for pane, key in self.panes.items():
            pane._layout_size = getattr(layout, key)
            pane._placed = False
            if pane.get_mapped() and pane.get_end_child() and pane.get_end_child().get_visible():
                w._place_edit_split(pane, None, pane._layout_size)

    def _persist(self):
        if self._unreadable:
            return
        data = dict(version=1, active=asdict(self.active), saved={k: asdict(v) for k, v in self.saved.items()},
                    views=self.owner._remembered_views, counts=self.counts)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.path, json.dumps(data, ensure_ascii=False))
        except OSError as error:
            self.owner._toast(f"Could not save the workspace. {error}")

    def save(self, name):
        name = _name(name)
        if self._unreadable:
            raise ValueError("Reset workspace before saving a layout.")
        if name not in self.saved and len(self.saved) >= 24:
            raise ValueError("Remove a layout before adding another.")
        self._capture(explicit=True)
        self.saved[name] = self.active
        self._persist()

    def sync(self):
        w = self.owner
        page = w.workspace.get_visible_child_name()
        edit = page in ('Framing', 'Timing')
        if not edit and self.focus:
            self.escape()
            return
        w.inspector.set_visible(self.active.inspector and not self.focus)
        w.rail_scroll.set_visible(self.active.rail and not self.focus and bool(self.active.tools))
        w.curve_panel.set_visible(self.active.graph and not self.focus and
                                  w.inspector.active in ('retime', 'ramp', 'color_drift', 'stabilize', 'deflicker'))
        w.timeline_editor.set_visible((edit or page == 'Export') and not self.focus)
        w.page_bar.set_visible(not self.full)
        w.header.set_visible(not self.full)
        w.viewer_bar.set_visible(not self.full)
        self._sync_mirror()

    def _sync_mirror(self):
        if self.second:
            if self.owner.workspace.get_visible_child_name() in ('Framing', 'Timing', 'Export'):
                self.second.get_child().get_paintable().set_widget(self._viewer())
            else:
                self.second.close()

    def used(self, tool):
        if tool != self._last and self.owner.edit_split.get_visible():
            self._last = tool
            self.counts[tool] = min(self.counts.get(tool, 0) + 1, 999999)
        self.sync()

    def _viewer(self):
        w = self.owner
        page = w.workspace.get_visible_child_name()
        if page == 'Export': return w.export_preview
        if page == 'Timing' and w.trim_tool.get_active() and not w.tool_settings.mode:
            return w.trim_editor
        return w.output_area if w.output_column.get_visible() and page == 'Framing' else w.preview_area

    def _monitor_change(self, _monitors, _position, removed, _added):
        if removed and self.second:
            self.second.close()
            self.owner._toast("The second viewer closed when a display disconnected.")

    def detach(self):
        if self.second:
            self.second.close()
            return
        if self.owner.workspace.get_visible_child_name() not in ('Framing', 'Timing', 'Export'):
            self.owner._toast("Open Edit or Deliver to show the second viewer.")
            return
        picture = Gtk.Picture(paintable=Gtk.WidgetPaintable.new(self._viewer()), content_fit=Gtk.ContentFit.CONTAIN)
        picture.set_alternative_text("Live mirror of the current viewer")
        self.second = Gtk.Window(application=self.owner.get_application(), title="Timelapse Maker · Viewer",
                                 child=picture, default_width=960, default_height=540)
        def closed(*_):
            picture.get_paintable().set_widget(None)
            self.second = None
            return False
        self.second.connect('close-request', closed)
        self.second.present()

    def maximize(self, *, fullscreen=False):
        if not self.owner.edit_split.get_visible():
            self.owner._toast("Open Edit to maximize the viewer.")
            return
        if self.focus and self.full == fullscreen:
            self.escape()
            return
        if not self.focus:
            self._capture()
        self.focus = True
        self.full = fullscreen
        if fullscreen:
            self.owner.fullscreen()
            self.owner._toast("Press Escape to restore the workspace.")
        elif self.owner.is_fullscreen():
            self.owner.unfullscreen()
        self.sync()

    def _fullscreen_changed(self, window, _property):
        if self.full and not window.is_fullscreen():
            self.escape()

    def escape(self):
        if not self.focus: return False
        full = self.full
        self.focus = self.full = False
        if full: self.owner.unfullscreen()
        self.sync()
        return True

    def reset(self):
        self.escape()
        if self.second: self.second.close()
        self._unreadable = False
        w = self.owner
        w.tool_settings.stop()
        w._set_compare_hold(False)
        w.compare_button.set_active(False)
        w.proof.set_final(False)
        w.proof.select("Auto")
        w._cancel_detail()
        w._clear_reference()
        w._preferred_view = "split"
        w.view_modes["split"].set_active(True)
        w._remembered_views.clear()
        w._viewports.clear()
        w._split = .5
        w.reference_overlay.set_active(False)
        w.reference_opacity.set_value(50)
        self._apply(Layout())
        w._redraw_viewers()
        self._persist()

    def close(self):
        if self._monitors_changed is None:
            return
        self.monitors.disconnect(self._monitors_changed)
        self._monitors_changed = None
        if self._placement_clock is not None:
            self._placement_clock.disconnect(self._placement_signal)
            self._placement_clock = None
        self._pending_placement.clear()
        self.owner.rail_scroll.get_vadjustment().disconnect(self._resize_signal)
        if self._resize_source:
            GLib.source_remove(self._resize_source)
            self._resize_source = None
        if self.second: self.second.close()
        if self.dialog: self.dialog.force_close()
        if not self.focus: self._capture()
        self._persist()

    def present(self):
        self._capture()
        dialog = self.dialog = Adw.Dialog(title="Workspace layout", content_width=470, content_height=640)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=16, margin_end=16,
                      margin_top=12, margin_bottom=16)
        toolbar.set_content(Gtk.ScrolledWindow(child=box, hscrollbar_policy=Gtk.PolicyType.NEVER))
        dialog.set_child(toolbar)
        def action(parent, title, callback, **kwargs):
            button = Gtk.Button(label=title, **kwargs)
            button.connect('clicked', lambda *_: callback())
            parent.append(button)
            return button
        def leave(callback):
            dialog.close()
            callback()
        row = Gtk.Box(spacing=8)
        box.append(row)
        action(row, "Maximize viewer", lambda: leave(self.maximize))
        action(row, "Fullscreen", lambda: leave(lambda: self.maximize(fullscreen=True)))
        action(row, "Second viewer", lambda: leave(self.detach))
        for key, title in (('rail', 'Tool rail'), ('inspector', 'Inspector'), ('graph', 'Graphs for the active tool'),
                           ('compact', 'Compact controls')):
            check = Gtk.CheckButton(label=title, active=getattr(self.active, key))
            def toggle(button, field=key):
                self._apply(replace(self.active, **{field: button.get_active()}))
            check.connect('toggled', toggle)
            box.append(check)
        row = Gtk.Box(spacing=6)
        name = Gtk.Entry(placeholder_text="Layout name", max_length=48, hexpand=True)
        name.update_property([Gtk.AccessibleProperty.LABEL], ["Layout name"])
        row.append(name)
        def save():
            try:
                self.save(name.get_text())
            except ValueError as error:
                name.set_placeholder_text(str(error))
                name.set_text("")
                return
            dialog.close()
        save_button = action(row, "Save layout", save)
        name.connect('changed', lambda field: save_button.set_label(
            "Update layout" if field.get_text().strip() in self.saved else "Save layout"))
        box.append(row)
        for label, saved in self.saved.items():
            row = Gtk.Box(spacing=6)
            action(row, label, lambda entry=saved: leave(lambda: self._apply(entry)), hexpand=True)
            remove = action(row, "Remove", lambda key=label: leave(lambda: self.saved.pop(key, None)))
            remove.update_property([Gtk.AccessibleProperty.LABEL], [f"Remove layout {label}"])
            box.append(row)
        action(box, "Reset workspace", lambda: leave(self.reset))
        for title, tools in (("Favourites", self.active.favourites),
                             ("Frequently used", sorted(self.counts, key=self.counts.get, reverse=True)[:5])):
            if not tools: continue
            box.append(Gtk.Label(label=title, xalign=0, css_classes=['heading']))
            flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3)
            for key in tools:
                action(flow, TITLES[key], lambda tool=key: leave(lambda: self.owner._rail_tool(tool)))
            box.append(flow)
        box.append(Gtk.Label(label="Rail and favourites", xalign=0, css_classes=['heading']))
        box.append(Gtk.Label(label="Hidden tools stay in the Inspector and command search.", xalign=0, wrap=True))
        for key, label in TITLES.items():
            row = Gtk.Box(spacing=12)
            box.append(row)
            for attr, title in (('tools', label), ('favourites', 'Favourite')):
                check = Gtk.CheckButton(label=title, active=key in getattr(self.active, attr), hexpand=attr == 'tools')
                check.update_property([Gtk.AccessibleProperty.LABEL], [f"Show {label} on rail" if attr == 'tools'
                                                                     else f"Favourite {label}"])
                def clicked(button, field=attr, tool=key):
                    values = list(getattr(self.active, field))
                    if button.get_active(): values.append(tool)
                    else: values.remove(tool)
                    self._apply(replace(self.active, **{field: tuple(values)}))
                check.connect('toggled', clicked)
                row.append(check)
        def closed(current):
            if self.dialog is current:
                self.dialog = None
            release_dialog(current)
            self._persist()
        dialog.connect('closed', closed)
        dialog.present(self.owner)
