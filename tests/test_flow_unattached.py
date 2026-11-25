"""掉线积木（删线后留在列表里、但不会执行）必须被说出来。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from studio.model import Block, Flow, Step, Match  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _flow():
    flow = Flow(key="main")
    for name in ("a", "b", "c"):
        flow.items.append({"id": name, "block": name})
    flow.edges = [["a", "b"], ["b", "c"]]
    return flow


def test_connected_flow_has_nothing_unreachable():
    flow = _flow()
    assert flow.run_order()
    assert len(flow.run_order()) == 3
    assert flow.unreachable_ids() == []


def test_deleting_an_edge_keeps_node_but_stops_it_running():
    """用户的原则：删线只删线——节点还在列表里，但那一段不运行了。"""
    flow = _flow()
    flow.edges = [["a", "b"]]           # 删掉 b→c
    order = [str(i["id"]) for i in flow.run_order()]
    assert order == ["a", "b"], "c 走不到了"
    assert [str(i["id"]) for i in flow.items] == ["a", "b", "c"], "节点还在"
    assert flow.unreachable_ids() == ["c"]


def test_isolated_node_is_reported():
    flow = _flow()
    flow.edges = [["a", "b"]]
    flow.items.append({"id": "d", "block": "d"})
    assert "d" in flow.unreachable_ids()


def test_graph_marks_isolated_nodes(app):
    """图视图要把挂了的节点和不挂的区分开。"""
    from studio.flowgraph import FlowGraphView

    flow = _flow()
    flow.edges = [["a", "b"]]
    view = FlowGraphView()
    view.bind(None, flow)
    assert view.is_isolated_block("c")
    assert not view.is_isolated_block("a")
    assert view.unattached_ids() == ["c"]
    # 空 graph 也要能问，不能崩
    empty = FlowGraphView()
    assert empty.unattached_ids() == []
    view.deleteLater()
    empty.deleteLater()


def test_region_random_click_exposes_region_override(app):
    """「框选区域随机点」在流程项里要能改范围——那是它唯一需要调的东西。"""
    from studio.dialogs import FlowItemDialog
    from studio.model import Game

    game = Game(key="t", name="t", width=1280, height=720)
    block = Block(key="region_random_click", label="框选区域随机点",
                  steps=[Step(action="tap",
                              match=Match(by="coords", x=100, y=100,
                                          region=[60, 60, 140, 140]))])
    game.blocks.append(block)
    item = {"id": "x", "block": "region_random_click"}
    dialog = FlowItemDialog(game, item)
    assert "60,60,140,140" in dialog.edit_ovr_region.placeholderText()
    dialog.edit_ovr_region.setText("70,70,160,160")
    assert dialog.overrides_patch()["region"] == [70, 70, 160, 160]
    dialog.deleteLater()


def test_plain_coord_click_still_hides_region(app):
    """普通坐标点击不该冒出「本次限定区域」——它没有框可选。"""
    from studio.presets import describe_overridable

    from studio.model import Game

    game = Game(key="t", width=1280, height=720)
    game.blocks.append(Block(key="plain", steps=[
        Step(action="tap", match=Match(by="coords", x=1, y=1))]))
    caps = describe_overridable(game, "plain")
    assert "region" not in caps
    assert "offset" not in caps


def test_region_block_keeps_region_and_offset(app):
    from studio.presets import describe_overridable

    from studio.model import Game

    game = Game(key="t", width=1280, height=720)
    game.blocks.append(Block(key="rr", steps=[
        Step(action="tap", match=Match(by="coords", x=1, y=1,
                                       region=[0, 0, 10, 10]))]))
    caps = describe_overridable(game, "rr")
    assert "region" in caps
    assert "offset" in caps
