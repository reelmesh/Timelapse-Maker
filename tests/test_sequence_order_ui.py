"""Hover transforms preserve order; only a drop delegates a project edit."""
from types import SimpleNamespace
import pytest


@pytest.mark.parametrize('source,target,expected', [
    (0, 3, [0, -1, -1, -1, 0]),
    (3, 0, [1, 1, 1, 0, 0]),
    (2, 2, [0, 0, 0, 0, 0]),
])
def test_hover_opens_the_target_slot(source, target, expected):
    from timelapse_maker.sequence_order_ui import row_shift
    assert [row_shift(i, source, target) for i in range(5)] == expected


def test_hover_and_cancel_do_not_commit(monkeypatch):
    from timelapse_maker.sequence_order_ui import SequenceOrderDrag
    edits = []
    drag = SequenceOrderDrag(lambda *args: edits.append(args))

    class Row:
        def __init__(self, position):
            self.item = SimpleNamespace(get_position=lambda: position,
                get_item=lambda: SimpleNamespace(ref=position))
            self.ghost = False
            self.offset = 0
            self.classes = set()
        def get_height(self): return 80
        def animate_to(self, value): self.offset = value
        def add_css_class(self, value): self.classes.add(value)
        def remove_css_class(self, value): self.classes.discard(value)
        def queue_draw(self): pass

    rows = [Row(i) for i in range(3)]
    drag.rows.update(rows)
    drag._begin(rows[0]); drag._hover(rows[2])
    assert [row.offset for row in rows] == [0, -88, -88]
    assert rows[0].ghost and 'drop-target' in rows[2].classes
    drag._end()
    assert not edits
    assert all(not row.ghost and row.offset == 0 for row in rows)


def test_drop_delegates_once(monkeypatch):
    from timelapse_maker.sequence_order_ui import GLib, SequenceOrderDrag
    edits = []
    monkeypatch.setattr(GLib, 'timeout_add', lambda *args: 1)
    drag = SequenceOrderDrag(lambda value, item: edits.append((value, item)) or True)
    target = SimpleNamespace(item=object())
    assert drag._drop('sequence-path', target)
    assert edits == [('sequence-path', target.item)]
