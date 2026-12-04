"""多步积木的覆盖参数只落到第 1 步。

用户："明明积木是两步，为什么流程项参数没有第二步的编辑"

真相：**本来就不该有第二步的编辑**——一处 overrides 只能落到一步。
但以前的实现是坏的：`for step in body` 会把同一个 key 打到每一步上。

实测（修之前）：「退出游戏」是"点退出游戏 → 点确定"两步，
覆盖 text="退出按钮X" 之后两步**都**变成了「退出按钮X」，
确认框那步再也找不到「确定」，点不下去。

界面上只有一组输入框，用户完全看不出它在改两步。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from vmharvest.flows import parse_game_flow  # noqa: E402


def _payload(overrides: dict | None) -> dict:
    item: dict = {"block": "logout"}
    if overrides is not None:
        item["overrides"] = overrides
    return {
        "game": {"key": "gg", "name": "g", "package": "com.example.g",
                 "width": 1280, "height": 720},
        "blocks": {
            "w": {"key": "w", "label": "w", "steps": [
                {"action": "wait", "name": "等", "seconds": 0.1}]},
            "logout": {"key": "logout", "label": "退出游戏", "steps": [
                {"action": "tap", "name": "点退出游戏",
                 "match": {"by": "ocr", "text": "退出游戏"}},
                {"action": "tap", "name": "确认退出",
                 "match": {"by": "ocr", "text": "确定"}}]},
        },
        "flows": {"full": {"label": "full",
                           "blocks": [{"block": "w"}, item]}},
    }


def _texts(overrides: dict | None) -> list[str]:
    game = parse_game_flow(_payload(overrides))
    return [st.match.text for st in game.steps()
            if getattr(st, "match", None) is not None]


def test_no_override_keeps_both_steps():
    assert _texts(None) == ["退出游戏", "确定"]


def test_text_override_hits_only_first_step():
    """改「识别文字」只该改第 1 步，确认框的「确定」必须原样保留。"""
    assert _texts({"text": "退出按钮X"}) == ["退出按钮X", "确定"]


def test_region_override_hits_only_first_step():
    game = parse_game_flow(_payload({"region": [10, 20, 30, 40]}))
    out = [(st.match.region.left if st.match.region else None)
           for st in game.steps()
           if getattr(st, "match", None) is not None]
    assert out[0] == 10
    assert out[1] is None, "第 2 步不该被 region 覆盖"


def test_score_override_hits_only_first_step():
    game = parse_game_flow(_payload({"score_min": 0.9}))
    out = [round(st.match.score_min, 2) for st in game.steps()
           if getattr(st, "match", None) is not None]
    assert out[0] == 0.9
    assert out[1] == 0.6, "第 2 步该保持积木默认"


def test_offset_still_applies():
    """offset 也走同一条规则：只落一步，不能报"没能落到任何一步上"。"""
    game = parse_game_flow(_payload({"offset": [5, 6]}))
    outs = [st.offset for st in game.steps()
            if getattr(st, "match", None) is not None]
    assert outs[0] == (5, 6)
    assert outs[1] in (None, (0, 0))


def test_unsupported_key_still_errors():
    """真的不支持还是要报错——别把"只落一步"改成"静默忽略"。

    自建 payload，不共用 _payload()：模块级共享的 dict 被前面的用例
    改过的话，这里测的就不是本该测的东西了（实测踩过）。
    """
    payload = {
        "game": {"key": "gg", "name": "g", "package": "com.example.g",
                 "width": 1280, "height": 720},
        "blocks": {"logout": {"key": "logout", "label": "退出游戏", "steps": [
            {"action": "tap", "name": "a",
             "match": {"by": "ocr", "text": "退出游戏"}},
            {"action": "tap", "name": "b",
             "match": {"by": "ocr", "text": "确定"}}]}},
        "flows": {"full": {"label": "full", "blocks": [
            {"block": "logout", "overrides": {"stage": "success"}}]}},
    }
    # **展开（.steps()）时才落覆盖**，parse_game_flow 只解析不展开。
    # 一开始只调 parse_game_flow 断言抛错，结果一直"没报错"——
    # 报错在展开阶段，测试本身写错了地方。
    try:
        parse_game_flow(payload).steps()
    except Exception as error:  # noqa: BLE001 - 只要报错就算对
        assert "没能落到任何一步上" in str(error), str(error)
        return
    raise AssertionError("不支持的参数应该报错，却被静默吃掉了")
