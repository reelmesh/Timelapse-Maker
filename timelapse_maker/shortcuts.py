"""Focus-aware keyboard and palette dispatch through the window's existing editor actions."""
from weakref import ref

from gi.repository import Gdk, Gio, GLib, Gtk

from .window_lifetime import own_controller
from .inspector_ui import RAIL_TIPS, TOOLS
from .shortcut_bindings import Bindings, COMMANDS, LOCAL, parse
from .spin_drag import starts_typing
from .viewer import result_viewer


class ShortcutController:
    def __init__(self, window):
        self._window = ref(window)
        self._held = self._held_settings = self._origin = None
        self._modified = set()
        self._menu = None
        self.defaults = self.bindings = Bindings()
        self.notice = ''
        try:
            self.bindings = Bindings.load()
        except FileNotFoundError:
            pass
        except (ValueError, OSError) as exc:
            self.notice = f'Using default shortcuts. {exc}'
        for name in COMMANDS:
            if window.lookup_action(name) is None:
                action = Gio.SimpleAction.new(name, None)
                action.connect('activate', self._execute, name)
                window.add_action(action)
        # Intercept local shortcuts before the widget's legacy controller. Other keys get
        # their normal native handling first, then bubble to the page and window.
        local = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        local.connect('key-pressed', self._priority)
        local.connect('key-released', window._window_key_released)
        own_controller(window, local)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', window._window_key)
        own_controller(window, keys)
        window.connect('map', self._hints)
        window.connect('notify::is-active', self._focus_changed)

    def _focus_changed(self, window, _property):
        if not window.is_active():
            self._held = self._held_settings = None

    def change(self, bindings):
        """Apply a validated snapshot only after its complete file has been published."""
        bindings.save()
        self.bindings = bindings
        self.notice = ''
        self._hints(self._window())
        if self._menu is not None:
            self.update_menu(self._menu)

    def update_menu(self, menu):
        """Show current keys without global GTK accelerators overriding text fields."""
        self._menu = menu
        for index in range(menu.get_n_items()):
            item = Gio.MenuItem.new_from_model(menu, index)
            action = item.get_attribute_value('action', None)
            if action is None or not action.get_string().startswith('win.'):
                continue
            keys = self.bindings.keys.get(action.get_string()[4:], ())
            item.set_attribute_value('accel', GLib.Variant('s', keys[0]) if keys else None)
            menu.remove(index)
            menu.insert_item(index, item)

    def _hint(self, name, title=None):
        shortcut = self.bindings.describe(name)
        return (title or COMMANDS[name].label) + (f' ({shortcut})' if shortcut else '')

    def _tool_hint(self, _widget, _prop, tool, title):
        w = self._window()
        if not w:
            return
        row, button = w.inspector.rows[tool], w.tool_rail.buttons[tool]
        tip = self._hint('tool-' + tool.replace('_', '-'), RAIL_TIPS.get(tool, title))
        parts = ['Selected'] if button.get_active() else []
        parts.append('Expanded' if row.expanded else 'Collapsed')
        if row.switch:
            parts.append('Enabled' if row.switch.get_active() else 'Disabled')
        if tool in self._modified:
            parts.append('Modified')
        if row.dot.get_visible():
            parts.append('Applied')
        parts.append(row.summary.get_label())
        state = ' · '.join(parts)
        for control in (row.header, button):
            control.set_tooltip_text(tip + '\n' + state)
            control.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                    [title, state + '. ' + tip])

    def update_tool_states(self, settings):
        # A bypassed tool can retain edits even when its visible summary is still "Off".
        from .tool_settings import modified_values
        modified = {key for key, *_ in TOOLS if modified_values(settings, key)}
        changed = modified ^ self._modified
        self._modified = modified
        if changed and getattr(self, '_hint_signals', False):
            for tool, title, *_ in TOOLS:
                if tool in changed:
                    self._tool_hint(None, None, tool, title)

    def viewer_hint(self, area, *, force=False):
        w = self._window()
        if area is w.export_preview:
            title = 'Delivery preview'
        elif w.tool_settings.mode and area is result_viewer(w):
            title = 'Comparison viewer'
        elif area is w.output_area:
            title = 'Before viewer' if w._comparing() else 'Result viewer'
        elif area is result_viewer(w):
            title = 'Result viewer'
        else:
            title = 'Reference area' if w._deflicker_visible() else 'Source viewer'
        menu = w.workspace.get_visible_child_name() in ('Framing', 'Timing') and not w.tool_settings.mode
        state = title, area.view_label.get_text(), menu
        if not force and getattr(area, '_hint_state', None) == state:
            return
        area._hint_state = state
        tip = state[1] + '. Middle-drag to pan. ' + ' · '.join(map(self._hint, ('zoom-in', 'zoom-out', 'fit', 'actual')))
        if menu:
            tip += '. Press Shift+F10 for viewer actions.'
        area.set_tooltip_text(tip)
        keys = [self._hint(name) for name in ('pan-left', 'pan-right', 'pan-up', 'pan-down')
                if self.bindings.keys[name]]
        description = tip + ('\n' + '. '.join(keys) if keys else '')
        area.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, description])
        for action, command in (('fit', 'fit'), (.5, 'zoom-out'), (2, 'zoom-in'), ('actual', 'actual')):
            button = area.zoom_buttons[action]
            purpose = self._hint(command)
            button.set_tooltip_text(f'{purpose} · {title}')
            button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                   [f'{COMMANDS[command].label} · {title}', purpose])

    def marker_hint(self, timeline):
        action = 'Remove marker' if timeline.marker_button.has_css_class('on-marker') else 'Add marker'
        tip = '\n'.join((self._hint('marker', action + ' at the playhead'),
                         self._hint('previous-marker'), self._hint('next-marker')))
        timeline.marker_button.set_tooltip_text(tip)
        timeline.marker_button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                               [action, tip])

    def _hints(self, window):
        if not hasattr(window, 'tool_rail'):
            return
        for page, button in window._page_buttons.items():
            button.set_tooltip_text(self._hint('page-' + page.lower(), page))
        window.play_button.set_tooltip_text(self._hint('play'))
        previous, following = window.section_buttons
        previous.set_tooltip_text(self._hint('previous-section', 'Go to section start, then the previous section'))
        following.set_tooltip_text(self._hint('next-section', 'Go to section end, then the next section'))
        for tool, title, *_ in TOOLS:
            if not getattr(self, '_hint_signals', False):
                row = window.inspector.rows[tool]
                row.summary.connect('notify::label', self._tool_hint, tool, title)
                row.dot.connect('notify::visible', self._tool_hint, tool, title)
                row.revealer.connect('notify::reveal-child', self._tool_hint, tool, title)
                if row.switch:
                    row.switch.connect('notify::active', self._tool_hint, tool, title)
                window.tool_rail.buttons[tool].connect('notify::active', self._tool_hint, tool, title)
            self._tool_hint(None, None, tool, title)
        self._hint_signals = True
        views = window.graph_views
        for button, name in ((views.inward, 'curve-zoom-in'), (views.outward, 'curve-zoom-out'),
                             (views.reset, 'curve-fit'), (views.button, 'focus-overview')):
            button.set_tooltip_text(self._hint(name))
        for editor, graph, title in zip(views.editors, views.graphs, views.LABELS):
            graph.update_property([Gtk.AccessibleProperty.LABEL], [title + ' graph'])
            if editor is window.deflicker_editor:
                graph.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                                      ['Measured brightness. Select a frame to inspect the reference area.'])
                continue
            add, remove = ((editor.add, editor.remove) if editor is window.retime_editor else
                           (editor.add_button, editor.delete_button))
            hint = self._hint('graph-add', 'Pin shown axes at the playhead'
                              if editor is window.stabilize_graph else None)
            if editor is window.retime_editor:
                hint += '\nAt an existing node, the key selects it. This button adds in the longest segment.'
            add.set_tooltip_text(hint)
            remove.set_tooltip_text(self._hint('graph-delete'))
            if editor is not window.retime_editor:  # Retime announces live selection values.
                hints = ('graph-previous', 'graph-next', 'graph-add', 'graph-delete')
                graph.update_property([Gtk.AccessibleProperty.DESCRIPTION], ['. '.join(map(self._hint, hints))])
        for area in (window.preview_area, window.output_area, window.export_preview):
            self.viewer_hint(area, force=True)
        window.compare_button.set_tooltip_text(self._hint('compare', 'Hold to compare before this tool'))
        timeline = window.timeline_editor
        timeline.snap_button.set_tooltip_text(self._hint('snap', 'Snap edits to the playhead, markers and cuts'))
        for mode, name, purpose in (('select', 'select', 'Select a piece to move or remove.'),
                                    ('blade', 'blade', 'Click a clip to split it.'),
                                    ('trim', 'tool-trim', 'Drag a cut to roll it or drag beside it to ripple one side.')):
            timeline.modes[mode].set_tooltip_text(self._hint(name) + '\n' + purpose)
        self.marker_hint(timeline)

    def context(self):
        """First item is the routing scope, second is the target to preserve across palette focus."""
        w = self._window()
        focus = w.get_focus()
        if getattr(w, 'get_visible_dialog', lambda: None)() is not None:
            return 'dialog', None
        numbers = getattr(w, '_number_controls', None)
        if numbers is not None and numbers.active is not None:
            return 'text', focus  # editing a value owns the interaction until Enter, release or Escape
        if focus is None:
            return 'window', None
        if focus.get_ancestor(Gtk.Popover):
            return 'dialog', None
        if numbers is not None and numbers._field(focus) in numbers.fields:
            return 'number', focus
        if isinstance(focus, (Gtk.Editable, Gtk.Text, Gtk.TextView)):
            return 'text', focus
        if focus is w.timeline_editor.area:
            return 'timeline', w.timeline_editor
        if focus in (w.preview_area, w.output_area, w.export_preview):
            return 'viewer', focus
        if focus is w.stabilize_graph:
            return 'graph', focus
        for editor in (w.retime_editor, w.ramp_editor, w.cleanup_editors['color_drift'], w.deflicker_editor):
            if focus is editor.graph:
                return 'graph', editor
        return 'window', focus

    def _scopes(self, context):
        w = self._window()
        if context[0] in LOCAL:
            yield context[0]
        if w.workspace.get_visible_child_name() in ('Framing', 'Timing'):
            if w.tabs['Timing'].get_active() and w.trim_tool.get_active():
                yield 'trim'
            yield 'edit'
        yield 'window'

    def _priority(self, controller, key, code, state):
        if key == Gdk.KEY_Escape:
            w = self._window()
            if self.context()[0] in ('text', 'dialog'):
                return False
            if getattr(w, 'graph_views', None) and w.graph_views.cancel_pan():
                return True
            return bool(getattr(w, 'tool_settings', None) and w.tool_settings.cancel_drag())
        context = self.context()
        if context[0] in LOCAL or context[0] == 'number':
            return self.pressed(controller, key, code, state, context)
        return False

    def _compare_via_proof(self):
        # Without a separate Result, the fast Before toggle cannot replace any visible
        # image. Deflicker has its own live source-correction switch.
        w = self._window()
        page = w.workspace.get_visible_child_name()
        return (page == 'Timing' and not w._deflicker_visible() or
                page == 'Framing' and not w.output_column.get_visible())

    def pressed(self, _controller, key, code, state, context=None):
        context = context or self.context()
        scope, target = context
        if scope in ('text', 'dialog'):
            return False
        # Capture can run before NumberControls begins its typing group. A rebound
        # global command must never take the first digit, paste or deletion.
        if scope == 'number' and isinstance(target, (Gtk.Editable, Gtk.Text)) and starts_typing(key, state):
            return False
        if scope == 'viewer' and (key == Gdk.KEY_Menu or key == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK):
            return self._window().tool_settings.viewer_menu(context[1])
        if key == Gdk.KEY_Escape:
            window = self._window()
            if scope == 'graph' and window.graph_views.cancel(context[1]):
                return True
            if getattr(window, 'tool_settings', None) and window.tool_settings.mode:
                window.tool_settings.stop()
                return True
            if getattr(window, 'tool_settings', None) and window.tool_settings.cancel_drag():
                return True
            return bool(getattr(window, 'layout', None) and window.layout.escape())
        scopes = tuple(self._scopes(context))
        name = self.bindings.lookup(key, state, scopes)
        if (scope == 'number' and name not in ('undo', 'redo', 'commands', 'shortcuts', 'settings-coordinates')
                and not (name or '').startswith('focus-')):
            return False
        if scope in LOCAL:
            old = self.defaults.lookup(key, state, scopes)
            if old and COMMANDS[old].scope == scope and (not name or COMMANDS[name].scope != scope):
                # Unassigning a local action must not expose a destructive fallback underneath it.
                return True
            if name is None and (old or self.defaults.lookup(key, 0, scopes)):
                # Legacy widget handlers ignore Ctrl and Alt. A modified key must not
                # silently run a different, unmodified command (particularly Delete).
                return True
        if name is None:
            return False
        if name == 'compare' and self._compare_via_proof():
            name = 'settings-before'
        if name == 'compare':
            self._held = code or Gdk.keyval_to_lower(key)
            self._window().tool_settings.stop()
            self._window()._set_compare_hold(True)
            return True
        if name in ('settings-before', 'settings-solo', 'settings-bypass', 'settings-preview-a', 'settings-preview-b'):
            held = code or Gdk.keyval_to_lower(key)
            if self._held_settings != held and self.activate(name, context):
                self._held_settings = held
            return True
        return self.activate(name, context) or scope in LOCAL

    def released(self, _controller, key, code, _state):
        if self._held == (code or Gdk.keyval_to_lower(key)):
            self._held = None
            self._window()._set_compare_hold(False)
        if self._held_settings == (code or Gdk.keyval_to_lower(key)):
            self._held_settings = None
            self._window().tool_settings.stop()

    def _focus_target(self, name):
        w = self._window()
        if name == 'focus-graph':
            active = w.curve_stack.get_visible_child_name()
            return dict(zip(w.graph_views.LANES, w.graph_views.graphs)).get(active)
        if name == 'focus-inspector':
            row = w.inspector.rows.get(w.inspector.active)
            return row and row.header
        return {'focus-source': w.preview_area, 'focus-result': result_viewer(w),
                'focus-timeline': w.timeline_editor.area, 'focus-overview': w.graph_views.button}[name]

    def unavailable(self, name, context):
        """The palette and keyboard share the same target and disabled state."""
        w = self._window()
        command = COMMANDS[name]
        if name.startswith('curve-'):
            if 'edit' not in self._scopes(context) or not w.curve_panel.get_visible():
                return 'Open an Edit tool with a curve.'
        elif command.scope not in self._scopes(context):
            return {'graph': 'Focus an editable graph.', 'timeline': 'Focus the timeline.',
                    'viewer': 'Focus a viewer.', 'trim': 'Open Trim.', 'edit': 'Open Edit.'}[command.scope]
        if not w.lookup_action(name).get_enabled():
            return 'Unavailable for the current project.'
        if name.startswith('settings-'):
            return w.tool_settings.unavailable(name)
        if name == 'reset-warp-point' and (w.inspector.active != 'warp' or w._viewer_handles_hidden(w.output_area)
                                           or not w.warp_editor.reset_point.is_sensitive()):
            return 'Choose a changed Warp point.'
        if (name in ('delete', 'delete-here') and context[0] != 'timeline' and w._cleanup_viewer_tool() == 'spots'
                and w._viewer_handles_hidden(w.preview_area)):
            return 'Return to the edit before deleting a spot.'
        if name.startswith('focus-'):
            target = self._focus_target(name)
            if not target or not target.get_mapped() or not target.is_sensitive():
                if name in ('focus-graph', 'focus-overview'):
                    return 'Open an Edit tool with a curve.'
                if name in ('focus-source', 'focus-result'):
                    return 'Choose a view that shows this image.'
                return 'Restore this panel in Workspace layout.'
        if name.startswith('view-'):
            mode = w.view_modes[name[5:]]
            if not mode.get_mapped() or not mode.is_sensitive():
                return 'Choose a framing tool that supports this view.'
        if name in ('wipe-left', 'wipe-right') and (w.workspace.get_visible_child_name() != 'Framing' or
                w._comparing() or w.tool_settings.mode or
                not (w._view_mode == 'wipe' or w._reference_active() and not w.reference_overlay.get_active())):
            return 'Choose Wipe or a reference without an overlay.'
        if name == 'layout-detach' and 'edit' not in self._scopes(context) and not w.tabs['Export'].get_active():
            return 'Open Edit or Deliver to show the second viewer.'
        if name in ('layout-focus', 'layout-fullscreen') and 'edit' not in self._scopes(context):
            return 'Open Edit to change the viewer layout.'
        if command.section == 'Playback' and not (w.play_button.get_mapped() and w.play_button.is_sensitive()):
            return 'Select an available clip and finish any active export.'
        if command.section == 'View' and name != 'compare' and not w._viewer_zoomable():
            return 'Select an image in a viewer.'
        if name.startswith('graph-') and name not in ('graph-rewind', 'graph-forward'):
            editor = context[1]
            if editor is w.deflicker_editor:
                return 'Deflicker measures brightness automatically and has no editable nodes.'
            if editor is w.retime_editor:
                if not editor.sequence:
                    return 'Select a sequence to edit its speed.'
                if name == 'graph-delete' and not editor.remove.get_sensitive():
                    return 'Select an interior speed node. The endpoints stay in place.'
            elif editor is w.stabilize_graph:
                if not editor.points:
                    return 'Analyze the motion before editing its nodes.'
            elif not editor._editable():
                if editor is w.ramp_editor:
                    return 'Enable Exposure ramp and choose photos with shutter speed, ISO and aperture data.'
                return 'Enable Colour drift and wait for its measurements.'
            if editor.selected is None and name.startswith(('graph-delete', 'graph-up', 'graph-down')):
                return 'Select a node on this graph first.'
        return ''

    def activate(self, name, context=None):
        context = context or self.context()
        reason = self.unavailable(name, context)
        if reason:
            if name.startswith(('graph-', 'settings-', 'focus-', 'view-', 'wipe-')):
                self._window()._toast(reason)
                return True
            return False
        self._origin = context
        try:
            self._window().lookup_action(name).activate(None)
        finally:
            self._origin = None
        return True

    def _execute(self, _action, _parameter, name):
        w = self._window()
        context = self._origin or self.context()
        scope, target = context
        if self.unavailable(name, context):
            return
        if name == 'commands':
            from .shortcuts_ui import build_command_palette
            build_command_palette(w, context).present(w)
        elif name.startswith('page-'):
            w.lookup_action('show-page').activate(GLib.Variant('s', name[5:].title()))
        elif name.startswith('settings-'):
            w.tool_settings.command(name)
        elif name == 'reset-warp-point':
            w.warp_editor.reset(False)
        elif name == 'focus-overview':
            w.graph_views.button.popup()
        elif name.startswith('focus-'):
            if name == 'focus-inspector':
                w.inspector.open(w.inspector.active)
                w.inspector.reveal(w.inspector.active)
            self._focus_target(name).grab_focus()
        elif name.startswith('view-'):
            w.view_modes[name[5:]].set_active(True)
        elif name in ('wipe-left', 'wipe-right'):
            step = -.05 if name == 'wipe-left' else .05
            w._split = min(1., max(0., round(w._split + step, 2)))
            w._redraw_viewers()
            w._toast(f'Wipe at {w._split:.0%}.')
        elif name.startswith('tool-'):
            w._rail_tool(name[5:].replace('-', '_'))
        elif name in ('select', 'blade'):
            w._set_timeline_tool(name)
        elif name == 'split':
            w._split_at_playhead()
        elif name == 'marker':
            w._toggle_marker()
        elif name == 'snap':
            snap = w.timeline_editor.snap_button
            snap.set_active(not snap.get_active())
            w._toast(f"Snapping {'on' if snap.get_active() else 'off'}.")
        elif name in ('delete', 'delete-here'):
            if (scope != 'timeline' and w._cleanup_viewer_tool() == 'spots'
                    and getattr(w, '_spot_selected', None) is not None):
                w._cleanup_remove_spot(w._spot_selected)
            else:
                w.timeline_editor.delete_selected(shift=name == 'delete-here')
        elif name in ('previous-marker', 'next-marker'):
            w.timeline_editor.to_marker(-1 if name == 'previous-marker' else 1)
        elif name in ('previous-section', 'next-section'):
            (w.timeline_editor.to_section_start if name == 'previous-section' else w.timeline_editor.to_section_end)()
        elif name == 'toggle-inclusion':
            target._key(None, Gdk.KEY_space, 0, 0)
        elif name.startswith('trim-'):
            timing = w._preview_timing
            if timing and w._preview_count():
                frame = timing.source_index(min(w._preview_index, timing.output_frames - 1)) + 1
                (w.trim_editor.first if name == 'trim-first' else w.trim_editor.last).set_value(frame)
        elif name == 'compare':
            if self._compare_via_proof():
                w.tool_settings.command('settings-before')
            else:
                w.compare_button.set_active(not w.compare_button.get_active())
        elif name == 'play':
            w.play_button.set_active(not w.play_button.get_active())
        elif name.startswith('pan-'):
            w._viewer_key(target, parse(COMMANDS[name].defaults[0])[0])
        elif name in ('fit', 'actual', 'zoom-in', 'zoom-out'):
            zoom = {'fit': 'fit', 'actual': 'actual', 'zoom-in': 2, 'zoom-out': .5}[name]
            areas = [target] if scope == 'viewer' else [
                area for area in (w.preview_area, w.output_area, w.export_preview) if area.get_mapped()]
            if name == 'actual':
                areas = areas[:1]  # prefer Source if both are visible
            for area in areas:
                w._viewer_zoom(area, zoom)
        elif name.endswith('-frame') or name in ('graph-rewind', 'graph-forward'):
            key, modifiers = parse(COMMANDS[name].defaults[0])
            if scope == 'graph':
                from .retime_ui import step_slider
                step_slider(w, key, modifiers)
            elif scope == 'timeline':
                target._key(None, key, 0, modifiers)
            elif name == 'first-frame':
                w._preview_to_start()
            elif name == 'last-frame':
                w.play_button.set_active(False)
                w.preview_slider.set_value(w.preview_slider.get_adjustment().get_upper())
            else:
                w._step_preview(-1 if name == 'previous-frame' else 1)
        elif name.startswith('graph-'):
            if name in ('graph-previous', 'graph-next'):
                w.graph_views.navigate(target, -1 if name == 'graph-previous' else 1)
            elif target is w.retime_editor:
                if name in ('graph-add', 'graph-delete'):
                    (target.add_at_playhead if name == 'graph-add' else target._remove)()
                else:
                    step = .5 if name.endswith('-far') else .05
                    target._nudge(step if name.startswith('graph-up') else -step)
            else:
                key, modifiers = parse(COMMANDS[name].defaults[0])
                target._key(None, key, 0, modifiers)
