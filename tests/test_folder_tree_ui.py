"""Media page folder tree: scanning is display-free; widget checks need a display."""
import os
import time

import pytest

from timelapse_maker.folder_tree_ui import format_count, scan_directory


@pytest.fixture
def tree_dir(tmp_path):
    root = tmp_path / 'Pictures'
    shoot = root / 'Drawings' / 'Portrait study'
    shoot.mkdir(parents=True)
    for i in range(3):
        (shoot / f'P{i:04d}.JPG').write_bytes(b'')
    (shoot / 'notes.txt').write_text('x')
    (root / 'Drawings' / 'a.png').write_bytes(b'')
    (root / '.hidden').mkdir()
    (root / 'Imports').mkdir()
    locked = root / 'Locked'
    locked.mkdir()
    locked.chmod(0)
    yield root
    locked.chmod(0o755)


def test_scan_directory(tree_dir):
    assert scan_directory(str(tree_dir / 'Drawings' / 'Portrait study')) == (3, False, [])
    count, capped, subdirs = scan_directory(str(tree_dir))
    names = [os.path.basename(p) for p in subdirs]
    assert count == 0 and not capped and '.hidden' not in names and 'Drawings' in names
    if not os.access(tree_dir / 'Locked', os.R_OK):  # root can read anything
        assert names == ['Drawings', 'Imports']
    assert scan_directory(str(tree_dir / 'missing')) is None
    count, capped, _ = scan_directory(str(tree_dir / 'Drawings' / 'Portrait study'), limit=2)
    assert capped and count <= 2  # stops after the entry limit


def test_format_count():
    assert format_count(0, False) == '' and format_count(412, False) == '412'
    assert format_count(10_000, True) == '10\N{NARROW NO-BREAK SPACE}000+'


@pytest.fixture
def gtk():
    from gi.repository import Gdk, Gtk
    if Gdk.Display.get_default() is None:  # Gtk.init_check() returns True even without a display
        pytest.skip('requires a display')
    return Gtk


def pump(condition, timeout=5.0):
    from gi.repository import GLib
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        context.iteration(False) or time.sleep(0.01)
    return condition()


def rows(tree):
    model = tree.list_view.get_model().get_model()
    return [model.get_item(i) for i in range(model.get_n_items())]


def paths(tree):
    return [row.get_item().get_string() for row in rows(tree)]


def shown(gtk, tree):
    window = gtk.Window(child=tree, default_width=300, default_height=500)
    window.present()
    return window


@pytest.mark.parametrize('explicit_close', [False, True])
def test_folder_executor_closes_once_without_a_gtk_destroy_callback(gtk, monkeypatch, explicit_close):
    import gc
    import weakref
    from timelapse_maker import folder_tree_ui

    calls = []

    class Executor:
        def shutdown(self, *, wait, cancel_futures):
            calls.append((wait, cancel_futures))

    monkeypatch.setattr(folder_tree_ui, 'ThreadPoolExecutor', lambda **_: Executor())
    tree = folder_tree_ui.FolderTree(lambda _: None, lambda: None)
    ref = weakref.ref(tree)
    model = tree.list_view.get_model()
    if explicit_close:
        tree.close()
        tree.close()
        assert calls == [(False, True)]
    del tree
    gc.collect()
    assert ref() is None and model.get_n_items() == 0
    assert calls == [(False, True)]


def count_labels(tree):
    found, child = {}, tree.list_view.get_first_child()
    while child:
        expander = child.get_first_child()
        if expander is not None and expander.has_css_class('folder-row') and expander.get_list_row():
            box = expander.get_child()
            found[expander.get_list_row().get_item().get_string()] = (box.get_last_child().get_label(), expander)
        child = child.get_next_sibling()
    return found


def test_lazy_expansion_and_counts(gtk, tree_dir):
    from timelapse_maker.folder_tree_ui import FolderTree
    tree = FolderTree(lambda _p: None, lambda: None)
    window = shown(gtk, tree)
    tree.set_roots([str(tree_dir), str(tree_dir), str(tree_dir / 'missing')])
    assert paths(tree) == [str(tree_dir)]  # deduped, missing skipped, children not listed yet
    rows(tree)[0].set_expanded(True)
    drawings = str(tree_dir / 'Drawings')
    assert pump(lambda: drawings in paths(tree))
    assert not any('.hidden' in p for p in paths(tree))
    assert pump(lambda: count_labels(tree).get(drawings, ('',))[0] == '1')
    assert count_labels(tree)[str(tree_dir)][0] == ''  # zero images shows nothing
    window.destroy()


def test_set_current_expands_and_marks(gtk, tree_dir):
    from timelapse_maker.folder_tree_ui import FolderTree
    tree = FolderTree(lambda _p: None, lambda: None)
    window = shown(gtk, tree)
    tree.set_roots([str(tree_dir)])
    target = str(tree_dir / 'Drawings' / 'Portrait study')
    tree.set_current(target)
    assert pump(lambda: target in paths(tree))
    selection = tree.list_view.get_model()
    assert pump(lambda: paths(tree)[selection.get_selected()] == target)
    assert pump(lambda: count_labels(tree).get(target, ('', None))[0] == '3')
    labels = count_labels(tree)
    assert labels[target][1].has_css_class('current')
    assert not labels[str(tree_dir)][1].has_css_class('current')

    outside = str(tree_dir.parent / 'elsewhere')
    os.mkdir(outside)
    tree.set_current(outside)
    assert paths(tree)[0] == str(tree_dir) and outside in paths(tree)
    window.destroy()


def test_activate_and_add_callbacks(gtk, tree_dir):
    from timelapse_maker.folder_tree_ui import FolderTree
    activated, added = [], []
    tree = FolderTree(activated.append, lambda: added.append(True))
    tree.set_roots([str(tree_dir)])
    tree.list_view.emit('activate', 0)
    tree.add_button.emit('clicked')
    assert activated == [str(tree_dir)] and added == [True]
    tree.set_status('Scanned · 3 sequences found')
    assert tree.status.get_visible() and tree.status.get_label() == 'Scanned · 3 sequences found'
    tree.set_status('')
    assert not tree.status.get_visible()
