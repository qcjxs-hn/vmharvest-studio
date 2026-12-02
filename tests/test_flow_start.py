"""起点（右键「设为起点」）的行为。

绿点画在那个节点左边，run_order 也从它开始往下走。以前起点是
"没有入线的第一块"，有环的时候每个节点都有入线，自动规则只能退回 items[0]，
用户没法表达"从中间那块开始"。
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from studio.model import Flow  # noqa: E402


def _item(item_id: str, block: str = "wait") -> dict:
    return {"kind": "block", "block": block, "id": item_id, "disabled": False}


def _flow(items, edges, start_id: str = "") -> Flow:
    return Flow(key="t", items=items, edges=edges, start_id=start_id)


def test_auto_start_is_first_node_without_incoming():
    flow = _flow([_item("a"), _item("b"), _item("c")],
                 [["a", "b"], ["b", "c"]])
    assert flow.start_node_id() == "a"
    assert [i["id"] for i in flow.run_order()] == ["a", "b", "c"]


def test_auto_start_skips_node_with_incoming():
    """items[0] 有入线时，起点应该是真正没有入线的那块。"""
    flow = _flow([_item("b"), _item("a"), _item("c")],
                 [["a", "b"], ["b", "c"]])
    assert flow.start_node_id() == "a"
    assert [i["id"] for i in flow.run_order()] == ["a", "b", "c"]


def test_manual_start_changes_execution_order():
    flow = _flow([_item("a"), _item("b"), _item("c")],
                 [["a", "b"], ["b", "c"]], start_id="b")
    assert flow.start_node_id() == "b"
    assert [i["id"] for i in flow.run_order()] == ["b", "c"]


def test_manual_start_breaks_cycle_ambiguity():
    """环里每个节点都有入线，自动规则挑不出起点，手动指定才说得清。"""
    flow = _flow([_item("a"), _item("b"), _item("c")],
                 [["a", "b"], ["b", "c"], ["c", "a"]])
    # 自动：全都有入线 → 退回 items[0]
    assert flow.start_node_id() == "a"
    # 手动从 b 开始
    flow.start_id = "b"
    order = [i["id"] for i in flow.run_order()]
    assert order[0] == "b"
    assert set(order) == {"a", "b", "c"}


def test_manual_start_ignored_when_node_gone():
    """指定的那块被删了 → 退回自动规则，不能把整条流程卡成空。"""
    flow = _flow([_item("a"), _item("b")],
                 [["a", "b"]], start_id="deleted")
    assert flow.start_node_id() == "a"
    assert [i["id"] for i in flow.run_order()] == ["a", "b"]


def test_manual_start_ignored_when_not_in_items():
    """游离积木不在 items 里，当起点无效。"""
    flow = _flow([_item("a"), _item("b")],
                 [["a", "b"]], start_id="floating_one")
    flow.floating = [_item("floating_one")]
    assert flow.start_node_id() == "a"


def test_unreachable_id_roundtrip():
    """start_id 要能存进 studio.json 再读回来。"""
    flow = _flow([_item("a"), _item("b")], [["a", "b"]], start_id="b")
    data = flow.as_dict()
    assert data["_start"] == "b"
    back = Flow.from_dict(data)
    assert back.start_id == "b"
    assert back.start_node_id() == "b"


def test_empty_start_not_written():
    flow = _flow([_item("a")], [])
    assert "_start" not in flow.as_dict()


def test_old_data_without_start_still_works():
    """老 studio.json 没有 _start → 起点照旧自动挑。"""
    back = Flow.from_dict({"key": "t", "items": [_item("a"), _item("b")],
                           "_edges": [["a", "b"]]})
    assert back.start_id == ""
    assert back.start_node_id() == "a"


def test_empty_flow_has_no_start():
    flow = Flow(key="t")
    assert flow.start_node_id() == ""
    assert flow.run_order() == []
