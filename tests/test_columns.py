"""The dividers in the file lists, dragged with the mouse."""
import sys
import time
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from trunkline import panes, work


@pytest.fixture
def pane(tmp_path):
    QApplication.instance() or QApplication(sys.argv)
    work.start()
    (tmp_path / "a.txt").write_text("a")
    p = panes.Pane()
    p.resize(700, 300)
    p.show()
    p.go(str(tmp_path))
    end = time.time() + 15
    while not p.model.rows and time.time() < end:
        QApplication.processEvents()
        time.sleep(.01)
    assert p.model.rows
    p.view.show_column(3, True)
    yield p
    p.close()


def widths(p):
    return [p.view.columnWidth(c) for c in range(4)]


def drag(p, c, by):
    """Drag the divider to the right of column c."""
    h = p.view.header()
    at = QPoint(h.sectionViewportPosition(c) + h.sectionSize(c) - 1, h.height() // 2)
    vp = h.viewport()
    QTest.mouseMove(vp, at)
    QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at)
    for step in (by // 2, by):
        QTest.mouseMove(vp, at + QPoint(step, 0))
    QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, at + QPoint(by, 0))
    QApplication.processEvents()


@pytest.mark.parametrize("c", range(4))
@pytest.mark.parametrize("by", (-40, 30))
def test_every_divider_moves_only_its_column(pane, c, by):
    before = widths(pane)
    assert sum(before) == pane.view.viewport().width()       # it fills the list to start with
    drag(pane, 0, -100)                                      # room to the right, so every divider is in view
    before[0] -= 100
    assert widths(pane) == before
    drag(pane, c, by)
    before[c] += by
    assert widths(pane) == before


def test_name_takes_the_change_when_the_list_is_resized(pane):
    name, *others = widths(pane)
    pane.resize(800, 300)
    QApplication.processEvents()
    assert widths(pane) == [name + 100, *others]
    drag(pane, 0, -150)
    pane.resize(700, 300)
    QApplication.processEvents()
    assert widths(pane) == [name - 150, *others]             # what the user chose is kept
    pane.resize(200, 300)
    QApplication.processEvents()
    assert widths(pane) == [pane.view.NAME_MIN, *others]
    pane.resize(700, 300)
    QApplication.processEvents()
    assert widths(pane) == [name - 150, *others]


def test_name_gets_the_space_of_a_hidden_column(pane):
    name, size, modified, mode = widths(pane)
    pane.view.show_column(3, False)
    assert widths(pane) == [name + mode, size, modified, 0]
    pane.view.show_column(3, True)
    assert widths(pane) == [name, size, modified, mode]
