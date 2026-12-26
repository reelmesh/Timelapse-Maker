"""Release editor callbacks after the closed window has finished unrealizing."""


def own_controller(widget, controller):
    """Keep the original controller so teardown can detach it without guessing by type."""
    widget.add_controller(controller)
    if not hasattr(widget, '_editor_controllers'):
        widget._editor_controllers = []
    widget._editor_controllers.append(controller)


def release_controllers(widget):
    controllers = getattr(widget, '_editor_controllers', None)
    if controllers:
        widget._editor_controllers = []
        for controller in reversed(controllers):
            if controller.get_widget() is widget:
                widget.remove_controller(controller)


def release_dialog(dialog):
    """Release one-shot dialogs on ::closed and transient windows after unrealize."""
    from gi.repository import Adw

    transient = isinstance(dialog, Adw.Window)
    if transient and dialog.get_realized():
        return False
    toolbar = dialog.get_content() if transient else dialog.get_child()
    if not isinstance(toolbar, Adw.ToolbarView):
        return False
    dialog.set_focus(None)
    release_controllers(dialog)
    _unlink_widgets((toolbar.get_content(),))
    toolbar.set_content(None)
    if transient:
        dialog.set_content(None)
    else:
        dialog.set_child(None)
    return False


def release_view(window):
    """Unlink the editor on GTK's thread, preserving objects still held by queued work.

    Native parents keep callback-bearing children alive outside Python's cycle
    collector. Unlink only public container children and our own gestures. Leave
    private children of composite controls, such as spin buttons, to GTK.
    """
    from gi.repository import Gtk

    if not window._closed or window.get_realized() or getattr(window, '_view_released', False):
        return False
    window._view_released = True
    for action in window.list_actions():
        window.remove_action(action)
    window.set_content(None)
    window._disconnect_view()
    window._number_controls.close()
    window.tool_rail.close()
    window.timeline_editor.close()
    window.trim_editor.close()
    window.outputs.close()
    release_controllers(window)
    window._checked_catalog.set_filter(None)
    window._checked_filter.set_filter_func(lambda *_: False)
    window.toast_overlay.set_child(None)
    window.workspace_shell.set_child(None)
    # Hidden editors and the detached viewer may already be outside the main tree.
    _unlink_widgets(widget for widget in tuple(vars(window).values()) if isinstance(widget, Gtk.Widget))
    return False


def _unlink_widgets(roots):
    from gi.repository import Adw, Gtk

    seen = set()

    def unlink(widget):
        if widget is None or widget in seen:
            return
        seen.add(widget)
        if isinstance(widget, (Gtk.Box, Gtk.Grid, Adw.WrapBox)):
            # Some editors define remove() as an editing operation.
            container = next(cls for cls in (Gtk.Box, Gtk.Grid, Adw.WrapBox) if isinstance(widget, cls))
            child = widget.get_first_child()
            while child is not None:
                following = child.get_next_sibling()
                unlink(child)
                if child.get_parent() is widget:
                    container.remove(widget, child)
                child = following
        elif isinstance(widget, Gtk.CenterBox):
            for child in (widget.get_start_widget(), widget.get_center_widget(), widget.get_end_widget()):
                unlink(child)
        elif isinstance(widget, Gtk.Paned):
            unlink(widget.get_start_child())
            unlink(widget.get_end_child())
            widget.set_end_child(None)
            widget.set_start_child(None)
        elif isinstance(widget, Gtk.Stack):
            for page in widget.get_pages():
                unlink(page.get_child())
        elif isinstance(widget, Gtk.MenuButton):
            if type(widget.get_popover()) is Gtk.Popover:
                unlink(widget.get_popover())
                widget.set_popover(None)
        elif isinstance(widget, (Gtk.Expander, Gtk.Frame, Gtk.AspectFrame, Gtk.Overlay)):
            unlink(widget.get_child())
        elif isinstance(widget, (Gtk.Revealer, Gtk.ScrolledWindow, Gtk.Viewport, Gtk.Popover)):
            unlink(widget.get_child())
            widget.set_child(None)
        elif isinstance(widget, (Gtk.ListView, Gtk.GridView)):
            widget.set_factory(None)
            widget.set_model(None)
        elif isinstance(widget, Gtk.DrawingArea):
            widget.set_draw_func(None)
        release_controllers(widget)

    for root in roots:
        unlink(root)
    seen.clear()
