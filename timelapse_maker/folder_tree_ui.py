"""Media page "Photo folders" tree; a pure widget that knows nothing about the window."""
import os
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

from .engine import IMAGE_SUFFIXES  # noqa: E402

SCAN_LIMIT = 10_000


def scan_directory(path: str, limit: int = SCAN_LIMIT) -> tuple[int, bool, list[str]] | None:
    """One level only: (image count, capped, visible readable subdirectories), or None if unreadable."""
    count, subdirs = 0, []
    try:
        with os.scandir(path) as entries:
            for seen, entry in enumerate(entries, 1):
                if seen > limit:
                    return count, True, sorted(subdirs, key=str.casefold)
                if entry.name.startswith('.'):
                    continue
                try:
                    if entry.is_dir():  # symlinked directories are listed; nothing ever recurses
                        if os.access(entry.path, os.R_OK | os.X_OK):
                            subdirs.append(entry.path)
                    elif os.path.splitext(entry.name)[1].lower() in IMAGE_SUFFIXES:
                        count += 1
                except OSError:
                    pass
    except OSError:
        return None
    return count, False, sorted(subdirs, key=str.casefold)


def format_count(count: int, capped: bool) -> str:
    return f'{count:,}'.replace(',', '\N{NARROW NO-BREAK SPACE}') + ('+' if capped else '') if count else ''


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class FolderTree(Gtk.Box):
    """Lazy directory tree with background per-folder image counts and an "Add folder…" footer."""

    def __init__(self, on_activate: Callable[[str], None], on_add: Callable[[], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class('folder-tree')
        self._on_activate = on_activate
        self._scans: dict[str, tuple[int, bool, list[str]] | None] = {}
        self._waiting: dict[str, list[Gio.ListStore]] = {}
        self._queued: set[str] = set()
        self._bound: dict[Gtk.ListItem, str] = {}
        self._current: str | None = None
        self._closed = False
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='folder-scan')
        # A standalone tree can be collected during GTK disposal. Never call back into
        # Python from GtkWidget::destroy after the cycle collector has cleared wrappers.
        self._stop_scans = weakref.finalize(self, self._executor.shutdown, wait=False, cancel_futures=True)

        header = Gtk.Label(label='Photo folders', xalign=0)
        header.add_css_class('panel-header')
        self.append(header)

        self._roots = Gio.ListStore(item_type=Gtk.StringObject)
        # TreeListModel keeps its factory until the native model itself is gone.
        ref = weakref.ref(self)
        def children(item):
            tree = ref()
            return tree._children(item) if tree is not None and not tree._closed else None
        self._tree = Gtk.TreeListModel.new(self._roots, False, False, children)
        self._selection = Gtk.SingleSelection(model=self._tree, autoselect=False, can_unselect=True)
        # Native children and factories can outlive their Python owner. A bound
        # handler here would retain the whole tree and prevent its finalizer.
        def dispatch(sender, item, callback):
            tree = ref()
            if tree is not None:
                callback(tree, sender, item)
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', dispatch, FolderTree._setup)
        factory.connect('bind', dispatch, FolderTree._bind)
        factory.connect('unbind', dispatch, FolderTree._unbind)
        self.list_view = Gtk.ListView(model=self._selection, factory=factory, single_click_activate=False)
        self.list_view.update_property([Gtk.AccessibleProperty.LABEL], ['Photo folders'])
        self.list_view.connect('activate', dispatch, FolderTree._activated)
        self.append(Gtk.ScrolledWindow(child=self.list_view, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))

        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        footer.add_css_class('folder-tree-footer')
        content = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        content.append(Gtk.Image(icon_name='list-add-symbolic'))
        content.append(Gtk.Label(label='Add folder…'))
        self.add_button = Gtk.Button(child=content)
        self.add_button.update_property([Gtk.AccessibleProperty.LABEL], ['Add folder…'])
        self.add_button.connect('clicked', lambda _button: on_add())
        footer.append(self.add_button)
        self.status = Gtk.Label(xalign=0, wrap=True, ellipsize=Pango.EllipsizeMode.END, lines=2, visible=False)
        self.status.add_css_class('dim-label')
        footer.append(self.status)
        self.append(footer)

    # Public API

    def set_roots(self, paths: list[str]) -> None:
        roots = list(dict.fromkeys(os.path.abspath(p) for p in paths if os.path.isdir(p)))
        self._scans.clear()  # re-reading the roots is the refresh point for listings and counts
        self._roots.splice(0, self._roots.get_n_items(), [Gtk.StringObject.new(p) for p in roots])
        self._reveal()

    def set_current(self, path: str | None) -> None:
        self._current = os.path.abspath(path) if path else None
        if self._current and not any(_is_within(self._current, r) for r in self._root_paths()):
            self._roots.append(Gtk.StringObject.new(self._current))
        for item, item_path in self._bound.items():
            self._mark(item, item_path)
        if self._current is None:
            self._selection.unselect_all()
        self._reveal()

    def set_status(self, text: str) -> None:
        self.status.set_label(text)
        self.status.set_visible(bool(text))

    # Model

    def _root_paths(self) -> list[str]:
        return [self._roots.get_item(i).get_string() for i in range(self._roots.get_n_items())]

    def _children(self, item: Gtk.StringObject) -> Gio.ListStore | None:
        path = item.get_string()
        if path in self._scans:
            result = self._scans[path]
            if not result or not result[2]:
                return None
            store = Gio.ListStore(item_type=Gtk.StringObject)
            store.splice(0, 0, [Gtk.StringObject.new(p) for p in result[2]])
            return store
        store = Gio.ListStore(item_type=Gtk.StringObject)  # filled when the background scan lands
        self._waiting.setdefault(path, []).append(store)
        self._request(path)
        return store

    def _request(self, path: str) -> None:
        if path in self._scans or path in self._queued or self._closed:
            return
        self._queued.add(path)
        ref = weakref.ref(self)

        def work():
            result = scan_directory(path)
            GLib.idle_add(lambda: FolderTree._landed(ref, path, result))
        self._executor.submit(work)

    @staticmethod
    def _landed(ref, path, result) -> bool:
        self = ref()
        if self is None or self._closed:
            return GLib.SOURCE_REMOVE
        self._queued.discard(path)
        self._scans[path] = result
        for store in self._waiting.pop(path, []):
            if result and result[2]:
                store.splice(0, 0, [Gtk.StringObject.new(p) for p in result[2]])
        for item, item_path in list(self._bound.items()):
            if item_path == path:
                self._show(item, path)
        self._reveal()
        return GLib.SOURCE_REMOVE

    def _reveal(self) -> None:
        """Expand ancestors of the current folder level by level; resumes as listings arrive."""
        target = self._current
        if not target:
            return
        position, depth = 0, 0
        while position < self._tree.get_n_items():
            row = self._tree.get_item(position)
            if row.get_depth() < depth:
                return  # walked past the parent's children: not listed (hidden, capped or gone)
            path = row.get_item().get_string()
            if row.get_depth() == depth and _is_within(target, path):
                if path == target:
                    self._selection.select_item(position, True)
                    self.list_view.scroll_to(position, Gtk.ListScrollFlags.FOCUS, None)
                    return
                if path not in self._scans:
                    self._request(path)
                    return
                row.set_expanded(True)
                depth += 1
            position += 1

    # Rows

    def _setup(self, _factory, item: Gtk.ListItem) -> None:
        box = Gtk.Box(spacing=6)
        box.append(Gtk.Image(icon_name='folder-symbolic'))
        box.append(Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        count = Gtk.Label(xalign=1)
        for name in ('folder-count', 'numeric', 'dim-label'):
            count.add_css_class(name)
        box.append(count)
        expander = Gtk.TreeExpander(child=box)
        expander.add_css_class('folder-row')
        item.set_child(expander)

    def _bind(self, _factory, item: Gtk.ListItem) -> None:
        row = item.get_item()
        path = row.get_item().get_string()
        self._bound[item] = path
        expander = item.get_child()
        expander.set_list_row(row)
        expander.get_child().get_first_child().get_next_sibling().set_label(os.path.basename(path) or path)
        expander.set_tooltip_text(path)
        self._show(item, path, refresh=False)
        self._mark(item, path)
        self._request(path)

    def _unbind(self, _factory, item: Gtk.ListItem) -> None:
        self._bound.pop(item, None)
        item.get_child().set_list_row(None)

    def _show(self, item: Gtk.ListItem, path: str, refresh: bool = True) -> None:
        result = self._scans.get(path)
        text = format_count(result[0], result[1]) if result else ''
        expander = item.get_child()
        expander.get_child().get_last_child().set_label(text)
        name = os.path.basename(path) or path
        item.set_accessible_label(f'{name}, {text} images' if text else name)
        if refresh and not expander.get_list_row().get_expanded():
            row = expander.get_list_row()  # re-evaluates expandability now the listing is known
            expander.set_list_row(None)
            expander.set_list_row(row)

    def _mark(self, item: Gtk.ListItem, path: str) -> None:
        expander = item.get_child()
        if path == self._current:
            expander.add_css_class('current')
        else:
            expander.remove_css_class('current')

    def _activated(self, _view, position: int) -> None:
        self._on_activate(self._tree.get_item(position).get_item().get_string())

    def close(self) -> None:
        """Stop scans when the window closes, even if a model still references the tree."""
        if self._closed:
            return
        self._closed = True
        self._stop_scans()
        self._queued.clear()
        self._waiting.clear()
        self._scans.clear()
