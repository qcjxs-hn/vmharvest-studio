"""画布编号按**执行顺序**（连线），不是列表下标。

用户："所以为什么从其他流程复制为什么会被编号，而且粘到了流程最后"

两件事：
1. 复制粘贴：没选中任何项时**粘到末尾**（这是设计，避免插错位置），
   所以新节点的列表下标必然很大（43/44…）。
2. 而画布原来把**列表下标**当执行编号画出来，于是从上往下读到的是
   43 → 40 → 44 → 1 → 2，看起来像顺序乱了或存在循环，
   实际连线顺序是干净的 12→13→14→15→16。

用户关心"第几步执行"，所以编号改成按 run_order 画。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.model import Block, Flow, Game  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _view(items, edges):
    from studio.flowgraph import FlowGraphView

    game = Game(key="t", name="t", width=1280, height=720)
    keys = sorted({str(i.get("block")) for i in items})
    game.blocks = [Block(key=k, label=k, steps=[]) for k in keys]
    flow = Flow(key="f", label="f")
    flow.items = [dict(i) for i in items]
    flow.edges = [list(e) for e in edges]
    view = FlowGraphView()
    view.game = game
    view.flow = flow
    return view


def test_numbers_follow_edges_not_list_order(app):
    """列表顺序 a,b,c 但连线是 c→a→b 时，编号必须按连线给。"""
    view = _view(
        [{"id": "a", "block": "a"},
         {"id": "b", "block": "b"},
         {"id": "c", "block": "c"}],
        [["c", "a"], ["a", "b"]],
    )
    nums = view._exec_numbers()
    assert nums["c"] == 1
    assert nums["a"] == 2
    assert nums["b"] == 3


def test_pasted_at_end_does_not_create_huge_numbers(app):
    """复制粘贴到末尾的节点，编号取决于连线位置，不是列表位置。"""
    # 列表里先有 x,y,z，粘贴的 p 在第 4 位；连线是 x→p→y→z
    view = _view(
        [{"id": "x", "block": "x"},
         {"id": "y", "block": "y"},
         {"id": "z", "block": "z"},
         {"id": "p", "block": "p"}],
        [["x", "p"], ["p", "y"], ["y", "z"]],
    )
    nums = view._exec_numbers()
    assert nums == {"x": 1, "p": 2, "y": 3, "z": 4}


def test_numbers_are_contiguous(app):
    view = _view(
        [{"id": "a", "block": "a"}, {"id": "b", "block": "b"},
         {"id": "c", "block": "c"}],
        [["a", "b"], ["b", "c"]],
    )
    assert sorted(view._exec_numbers().values()) == [1, 2, 3]


def test_unreachable_node_has_no_number(app):
    """没接线的节点不给编号——它不会执行，给了号码会误导。"""
    view = _view(
        [{"id": "a", "block": "a"},
         {"id": "b", "block": "b"},
         {"id": "orphan", "block": "orphan"}],
        [["a", "b"]],
    )
    nums = view._exec_numbers()
    assert nums.get("orphan") is None
    assert nums["a"] == 1 and nums["b"] == 2


def test_cycle_uses_first_occurrence(app):
    """循环连线时，节点第一次出现的位置才是它的执行号。"""
    view = _view(
        [{"id": "a", "block": "a"}, {"id": "b", "block": "b"}, {"id": "c", "block": "c"}],
        [["a", "b"], ["b", "c"], ["c", "b"]],
    )
    nums = view._exec_numbers()
    assert nums["a"] == 1
    assert nums["b"] == 2, "b 在循环里出现多次，取第一次"
    assert nums["c"] == 3


def test_empty_flow_returns_empty(app):
    from studio.flowgraph import FlowGraphView

    view = FlowGraphView()
    assert view._exec_numbers() == {}


def test_bad_data_does_not_crash(app):
    """流程数据脏了也不能让画布崩。"""
    from studio.flowgraph import FlowGraphView

    view = FlowGraphView()
    view.flow = object()      # 不是 Flow，run_order 会抛
    assert view._exec_numbers() == {}
