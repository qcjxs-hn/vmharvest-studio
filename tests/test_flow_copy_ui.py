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


def test_game_pace_slider_survives_save_and_publish(page, tmp_path):
    from studio.publish import game_from_flow_json, game_to_flow_json

    game = page.game
    old_input = game_to_flow_json(game).get("input")
    assert page.pace_value.text() == "关闭"
    QTest.keyClick(page.pace_slider, Qt.Key_End)
    assert game.input_mode.pace_level == 20
    assert "2 秒" in page.pace_value.text()

    path = tmp_path / "workspace.json"
    Workspace(games=[game]).save(path)
    saved = Workspace().load(path).games[0]
    published = game_to_flow_json(saved)
    assert published["input"]["pace_level"] == 20
    assert game_from_flow_json(published).input_mode.pace_level == 20

    other = Game(key="other")
    page.bind(other)
    assert page.pace_slider.value() == 0
    page.bind(game)
    assert page.pace_slider.value() == 20
    QTest.keyClick(page.pace_slider, Qt.Key_Home)
    assert page.pace_value.text() == "关闭"
    assert game_to_flow_json(game).get("input") == old_input
    page.bind(None)
    assert not page.pace_slider.isEnabled()


def test_interaction_switches_are_independent_and_per_game(page, tmp_path):
    from studio.publish import game_from_flow_json, game_to_flow_json
    first = page.game
    second = Game(key="another")
    for field in page.input_switches:
        page.input_switches[field].click()
        exported = game_to_flow_json(first)
        wire = exported["input"]
        assert wire[field] and "pace_level" not in wire
        assert sum(bool(wire.get(k)) for k in page.input_switches) == 1
        assert getattr(game_from_flow_json(exported).input_mode, field)
        page.bind(second)
        assert not any(w.isChecked() for w in page.input_switches.values())
        page.bind(first)
        assert page.input_switches[field].isChecked()
        page.input_switches[field].click()
    first.input_mode.contact_ms = 120
    first.input_mode.stable_frames = 4
    path = Workspace(games=[first,second]).save(tmp_path/"workspace.json")
    saved, other = Workspace().load(path).games
    assert saved.input_mode.contact_ms == 120 and saved.input_mode.stable_frames == 4
    assert "input" not in game_to_flow_json(other)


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
