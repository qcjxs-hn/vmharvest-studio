"""端到端：studio 导出的 overrides.key，引擎能不能接住并落到 match.key。

这是唯一能证明"两边真的对上了"的测试——studio 侧单测只能证明它写出来了。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ENGINE = Path(r"E:\deepseek\vmharvest")
pytestmark = pytest.mark.skipif(not (ENGINE / "vmharvest" / "blocks.py").is_file(),
                                reason="引擎仓库不在本机")


@pytest.fixture(scope="module")
def engine():
    sys.path.insert(0, str(ENGINE))
    import importlib

    blocks = importlib.import_module("vmharvest.blocks")
    rules = importlib.import_module("vmharvest.rules")
    return blocks, rules


def test_engine_whitelist_has_key_for_tap(engine):
    """studio 给 tap 加了「本次按键」，引擎必须真的收。"""
    blocks, _rules = engine
    assert "key" in blocks.OVERRIDABLE["tap"]


def test_press_override_lands_on_match_key(engine):
    """press 定位：键名要落到 match.key —— 那才是 runner 执行时读的字段。"""
    blocks, rules = engine
    step = rules.Step(name="按", action="tap",
                      match=rules.Match(by="press", key="bag"))
    blocks._apply_overrides([step], {"key": "shop"}, "flows.t.blocks[0]", "blk")
    assert step.match.key == "shop"
    assert step.key != "shop", "不能误改字面动作的 step.key"


def test_coord_key_override_lands_on_match_key(engine):
    blocks, rules = engine
    step = rules.Step(name="按", action="tap",
                      match=rules.Match(by="key", key="a"))
    blocks._apply_overrides([step], {"key": "b"}, "flows.t.blocks[0]", "blk")
    assert step.match.key == "b"


def test_literal_key_action_keeps_old_behaviour(engine):
    """字面动作 key（系统键）的老行为不能变。"""
    blocks, rules = engine
    step = rules.Step(name="系统键", action="key", key="back")
    blocks._apply_overrides([step], {"key": "home"}, "flows.t.blocks[0]", "blk")
    assert step.key == "home"


def test_override_on_non_key_block_still_errors(engine):
    """覆盖落到"没有按键"的积木上，仍然要报错——这条防线不能松。"""
    blocks, rules = engine
    step = rules.Step(name="点", action="tap",
                      match=rules.Match(by="ocr", text="确定"))
    with pytest.raises(rules.RuleError):
        blocks._apply_overrides([step], {"key": "bag"}, "flows.t.blocks[0]", "blk")


def test_studio_export_roundtrip_through_engine(engine):
    """studio 写出来的流程项 dict，原样喂给引擎的展开逻辑。"""
    blocks, rules = engine
    # studio 侧形状：{"block": ..., "overrides": {"key": "shop"}}
    overrides = {"key": "shop"}
    step = rules.Step(name="按 bag", action="tap",
                      match=rules.Match(by="press", key="bag"))
    blocks._apply_overrides([step], overrides, "flows.main.blocks[0]", "press_key")
    assert step.match.key == "shop"
    # 日志里显示的名字不会撒谎
    assert rules.Match(by="press", key=step.match.key).label() == "按键 shop"
