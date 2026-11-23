"""流程页操作应以正在编辑的流程为目标，并保留副本的图结构。"""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton

from studio.model import Block, Flow, Game, Workspace
from studio.page_flows import FlowPage


@pytest.fixture
def page():
    app = QApplication.instance() or QApplication([])
    default = Flow(key="default", label="Default")
    edited = Flow(
        key="edited", label="Editing", description="draft",
        items=[{"kind": "block", "id": "a", "block": "first"},
               {"kind": "block", "id": "b", "block": "second"}],
        floating=[{"kind": "block", "id": "f", "block": "third", "_x": 80, "_y": 40}],
        edges=[["a", "b", "then"], ["a", "f", "else"]],
    )
    game = Game(key="example", active_flow="default", flows=[default, edited],
                blocks=[Block(key=key) for key in ("first", "second", "third")])
    widget = FlowPage()
    widget.bind(game)
    widget.show()
    app.processEvents()
    tab = next(b for b in widget.tabs.findChildren(QPushButton)
               if b.isVisible() and b.text().strip() == "Editing")
    QTest.mouseClick(tab, Qt.LeftButton)
    assert widget.current_flow() is edited
    try:
        yield widget
    finally:
        widget.hide()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(widget, QEvent.DeferredDelete)


def test_inline_rename_keeps_edited_tab_selected(page):
    name = next(e for e in page.right_inner.findChildren(QLineEdit)
                if e.isVisible() and e.text() == "Editing")
    QTest.mouseClick(name, Qt.LeftButton)
    QTest.keyClick(name, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClicks(name, "Renamed")
    QTest.keyClick(name, Qt.Key_Return)
    checked = [b.text().strip() for b in page.tabs.findChildren(QPushButton)
               if b.isVisible() and b.isChecked()]
    assert checked == ["Renamed"]
    assert page.flow_title.text() == "Renamed"
    assert page.game.active_flow == "default"


def test_toolbar_copies_editing_flow_with_its_edges(page, tmp_path):
    source = page.current_flow()
    QTest.mouseClick(page.btn_dup, Qt.LeftButton)
    clone = page.current_flow()
    assert clone.key == "edited_copy"
    assert clone.description == "draft"
    assert page.game.active_flow == "default"
    assert source.link_edges() == [["a", "b", "then"], ["a", "f", "else"]]

    path = tmp_path / "workspace.json"
    Workspace(games=[page.game]).save(path)
    restored = Workspace().load(path).games[0].flow_by_key(clone.key)
    first, second = (item["id"] for item in restored.items)
    floating = restored.floating[0]["id"]
    assert len({first, second, floating, "a", "b", "f"}) == 6
    assert restored.link_edges() == [[first, second, "then"], [first, floating, "else"]]
    assert [item["block"] for item in restored.run_order()] == ["first", "second"]
