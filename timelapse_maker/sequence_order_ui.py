"""Visual-only sequence dragging; the owner commits the order once on drop."""
from weakref import WeakSet

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, GLib, Graphene, Gtk
from .ui_scale import current_scale, scale_css
from .window_lifetime import own_controller, release_controllers


def _row_gap() -> int:
    """The 8 px .sequence-order row gap in workspace.css, after the Interface scale."""
    return int(scale_css("8px", current_scale())[:-2])


def row_shift(position, source, target):
    if source < position <= target:
        return -1
    if target <= position < source:
        return 1
    return 0


class OrderRow(Gtk.Box):
    def __init__(self, **kwargs):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.card = Gtk.Box(**kwargs)
        Gtk.Box.append(self, self.card)
        self.item = None
        self.offset = 0.0
        self.ghost = False
        self._tick = 0
        self._target = 0.0
        self.set_overflow(Gtk.Overflow.VISIBLE)

    def append(self, child):
        self.card.append(child)

    def add_css_class(self, name):
        if name == 'drop-target':
            Gtk.Widget.add_css_class(self, name)
        else:
            self.card.add_css_class(name)

    def remove_css_class(self, name):
        if name == 'drop-target':
            Gtk.Widget.remove_css_class(self, name)
        else:
            self.card.remove_css_class(name)

    def animate_to(self, offset):
        if self._target == offset and self._tick:
            return
        self._target = float(offset)
        settings = self.get_settings()
        if not settings.get_property('gtk-enable-animations'):
            self.offset = self._target
            self.queue_draw()
            return
        self._from = self.offset
        self._started = GLib.get_monotonic_time()
        if not self._tick:
            self._tick = self.add_tick_callback(self._animate)

    def _animate(self, _widget, clock):
        elapsed = max(0, min(1, (clock.get_frame_time() - self._started) / 160000))
        self.offset = self._from + (self._target - self._from) * (1 - (1 - elapsed) ** 3)
        self.queue_draw()
        if elapsed == 1:
            self._tick = 0
            return False
        return True

    def do_snapshot(self, snapshot):
        snapshot.save()
        snapshot.translate(Graphene.Point().init(0, self.offset))
        snapshot.push_opacity(0 if self.ghost else 1)
        Gtk.Box.do_snapshot(self, snapshot)
        snapshot.pop()
        snapshot.restore()


class SequenceOrderDrag:
    def __init__(self, commit):
        self.commit = commit
        self.rows = WeakSet()
        self.source = None
        self.source_ref = None
        self.source_position = 0
        self.source_height = 1
        self.target = None
        self._settling = {}
        self._clear_source = 0

    def attach(self, row, item):
        row.item = item
        self.rows.add(row)
        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        drag.connect('prepare', lambda source, x, y: self._prepare(source, row, x, y))
        drag.connect('drag-begin', lambda *_: self._begin(row))
        drag.connect('drag-end', lambda *_: self._end())
        own_controller(row, drag)
        drop = Gtk.DropTarget.new(str, Gdk.DragAction.MOVE)
        drop.connect('enter', lambda *_: self._hover(row))
        drop.connect('motion', lambda *_: self._hover(row))
        drop.connect('leave', lambda *_: row.remove_css_class('drop-target'))
        drop.connect('drop', lambda _, value, _x, _y: self._drop(value, row))
        own_controller(row, drop)

    def detach(self, row):
        """A recycled row keeps its drag state until the list factory tears it down."""
        self.rows.discard(row)
        if self.source is row:
            self._end()
        if self.target is row:
            self.target = None
        if row._tick:
            row.remove_tick_callback(row._tick)
            row._tick = 0
        release_controllers(row)
        row.item = None

    def bind(self, row, item):
        row.item = item
        row.ghost = self.source is not None and item.get_item().ref == self.source_ref
        previous = self._settling.pop(item.get_item().ref, None)
        if row._tick:
            row.remove_tick_callback(row._tick)
            row._tick = 0
        if previous is not None:
            row.offset = previous - item.get_position() * (max(1, row.get_height()) + _row_gap())
            row._target = row.offset
            row.animate_to(0)
        elif self.source is None:
            row.offset = row._target = 0
        row.queue_draw()

    def _prepare(self, source, row, x, y):
        item = row.item.get_item()
        if item is None:
            return None
        # Freeze before fading the original so the full card follows the pointer.
        source.set_icon(Gtk.WidgetPaintable.new(row).get_current_image(), round(x), round(y))
        return Gdk.ContentProvider.new_for_value(item.clip_id)

    def _begin(self, row):
        if self._clear_source:
            GLib.source_remove(self._clear_source)
            self._clear_source = 0
        self._settling.clear()
        self.source = row
        self.source_ref = row.item.get_item().ref
        self.source_position = row.item.get_position()
        # Include the 8 px gap defined by .sequence-order row in workspace.css.
        self.source_height = max(1, row.get_height()) + _row_gap()
        row.ghost = True
        row.queue_draw()

    def _hover(self, target):
        if self.source is None or target.item.get_item() is None:
            return Gdk.DragAction(0)
        self.target = target
        source_position = self.source_position
        target_position = target.item.get_position()
        height = self.source_height
        for row in self.rows:
            row.remove_css_class('drop-target')
            row.animate_to(row_shift(row.item.get_position(), source_position, target_position) * height)
        target.add_css_class('drop-target')
        return Gdk.DragAction.MOVE

    def _drop(self, value, target):
        self._settling = {row.item.get_item().ref: row.item.get_position() * (max(1, row.get_height()) + _row_gap()) + row.offset
                          for row in self.rows if row.item.get_item() is not None}
        self.source = None
        accepted = self.commit(value, target.item)
        for row in self.rows:
            row.ghost = False
            row.remove_css_class('drop-target')
            if row.item.get_item() is not None and row.item.get_item().ref in self._settling:
                self.bind(row, row.item)
            row.animate_to(0)
        self._clear_source = GLib.timeout_add(200, self._clear_settling)
        return accepted

    def _clear_settling(self):
        self._settling.clear()
        self._clear_source = 0
        return False

    def _end(self):
        self.source = self.target = None
        for row in self.rows:
            row.ghost = False
            row.remove_css_class('drop-target')
            row.animate_to(0)
