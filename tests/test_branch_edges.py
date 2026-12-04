"""分支的两个出口（命中/未命中）都要生效。

用户："为什么没走分支「坐标点击」"

真相：**它根本没被导出。**

图上从区服判断拉了两条线：
    区服判断 --then--> 点击屏幕开始
    区服判断 --else--> 坐标点击

但 run_order() 只跟 `outgoing[node][0]`（第一条），于是 else 那条支路
连同它后面整串积木**不在执行顺序里**，推送时被静默丢弃。
导出侧也从来没写过 `then_to` / `else_to`，引擎那边分支只能拿到空字符串。

三处一起修：
1. run_order：主线 + 两条支路（支路遇到主线节点就停，避免重复）
2. publish：把连线转成 then_to/else_to（引擎按**名字**跳）
3. 引擎 BlockCall：认流程项上的 then_to/else_to（以前直接丢）
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from studio import publish  # noqa: E402
from studio.model import Block, Flow, Game  # noqa: E402
from vmharvest.flows import parse_game_flow  # noqa: E402
from vmharvest.runner import _build_jump_index  # noqa: E402


def _item(item_id: str, block: str, label: str = "") -> dict:
    entry = {"kind": "block", "block": block, "id": item_id}
    if label:
        entry["label"] = label
    return entry


def _flow() -> Flow:
    """a → 分支 → then: t1 → tail ;  else: e1 → tail ;  tail 是汇合点。"""
    return Flow(key="f", label="f", items=[
        _item("a", "wait", "开始"),
        _item("br", "branch_if_text_only", "判断"),
        _item("t1", "ocr_click", "命中支路"),
        _item("e1", "coord_click", "未命中支路"),
        _item("tail", "keyboard_key", "收尾"),
    ], edges=[
        ["a", "br"],
        ["br", "t1", "then"],
        ["br", "e1", "else"],
        ["t1", "tail"],
        ["e1", "tail"],
    ])


def _game(flow: Flow) -> Game:
    """搭一个最小的游戏。

    ``Block.steps`` 要 ``Step`` 对象（不是 dict）——``Block.as_dict`` 会调
    ``step.as_dict()``，传 dict 会炸 AttributeError。
    """
    from studio.model import Match, Step

    def step(**kw) -> Step:
        match = kw.pop("match", None)
        st = Step(**kw)
        if match is not None:
            st.match = Match(**match)
        return st

    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    game.blocks = [
        Block(key="wait", label="等",
              steps=[step(action="wait", name="等", seconds=0.1)]),
        Block(key="branch_if_text_only", label="判断",
              steps=[step(action="branch", name="判断",
                          match={"by": "ocr", "text": "某某"})]),
        Block(key="ocr_click", label="点击",
              steps=[step(action="tap", name="点",
                          match={"by": "ocr", "text": "x"})]),
        Block(key="coord_click", label="坐标点击",
              steps=[step(action="tap", name="按坐标点击",
                          match={"by": "coords", "x": 1, "y": 2})]),
        Block(key="keyboard_key", label="按键",
              steps=[step(action="key", name="按", key="back")]),
    ]
    game.flows = [flow]
    return game


# --- run_order --------------------------------------------------------
def test_both_branches_are_in_order():
    """else 那条支路以前整条丢失；现在两条都在。"""
    ids = [str(i.get("id")) for i in _flow().run_order()]
    assert "t1" in ids, ids
    assert "e1" in ids, ids


def test_no_duplicates_and_no_loss():
    """主线走一遍、支路各走一遍，汇合点不能重复展开。"""
    ids = [str(i.get("id")) for i in _flow().run_order()]
    assert len(ids) == len(set(ids)), ids
    assert set(ids) == {"a", "br", "t1", "e1", "tail"}


def test_branch_targets_reports_both_sides():
    targets = _flow().branch_targets()
    assert targets["br"] == {"then": "t1", "else": "e1"}


# --- 导出 -------------------------------------------------------------
def test_export_writes_then_to_and_else_to():
    flow = _flow()
    doc = publish.flow_to_json(flow, _game(flow))
    branch = next(b for b in doc["blocks"]
                  if isinstance(b, dict) and b.get("block") == "branch_if_text_only")
    assert branch["then_to"] == "命中支路"
    assert branch["else_to"] == "未命中支路"


def test_export_includes_else_branch_block():
    flow = _flow()
    doc = publish.flow_to_json(flow, _game(flow))
    names = [b if isinstance(b, str) else b.get("block") for b in doc["blocks"]]
    assert "coord_click" in names, names


# --- 引擎 -------------------------------------------------------------
def _payload() -> dict:
    flow = _flow()
    game = _game(flow)
    return publish.game_to_flow_json(game)


def test_engine_reads_then_to_from_flow_item():
    """BlockCall 以前不认 then_to/else_to，流程项上写的被直接丢掉。"""
    steps = parse_game_flow(_payload()).steps()
    branch = next(s for s in steps if s.action == "branch")
    assert branch.then_to, "then_to 丢了"
    assert branch.else_to, "else_to 丢了"


def test_engine_can_resolve_both_jump_targets():
    """两个目标都要能在跳转索引里找到——找不到时引擎只打一句警告就继续往下。"""
    steps = parse_game_flow(_payload()).steps()
    logs: list[str] = []
    index = _build_jump_index(steps, logs.append)
    branch = next(s for s in steps if s.action == "branch")
    assert branch.then_to in index, (branch.then_to, sorted(index))
    assert branch.else_to in index, (branch.else_to, sorted(index))
