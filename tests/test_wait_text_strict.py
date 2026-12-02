"""「等文字出现（没出现就停）」：有就立刻继续，没有就等到超时再停。

用户："有就立即继续，没有等到结束不继续"

三块"等文字"的区别只在 ``on_missing``：

==========  ==========  ==========================================
积木        on_missing  等不到会怎样
==========  ==========  ==========================================
等画面出现  retry       这一步失败（流程按失败策略继续/停下）
有就跳过    skip        不算失败，直接跳过
本块        stop        **明确停下**，后面一步都不跑
==========  ==========  ==========================================
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Block, Game  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _preset(key: str):
    found = [p for p in presets.PRESETS if p.key == key]
    assert found, f"没有 {key} 这块积木"
    return found[0]


def _game() -> Game:
    return Game(key="t", name="t", width=1280, height=720)


def test_block_exists_in_base_group():
    assert _preset("wait_text_strict").group == "base"


def test_uses_check_with_stop(app):
    step = _preset("wait_text_strict").build(_game())[0]
    assert step.action == "check"
    assert step.on_missing == "stop", "没出现必须停下，不是跳过也不是仅报失败"


def test_timeout_controls_the_wait_not_retries():
    """实测：timeout 才是真正的等待上限。

    engine ``locate`` 的循环条件是 ``attempts > retries or 时间到``。
    retries 给小了理论上会抢先放弃；给大到 99 就是明确告诉引擎
    「只按 timeout 算」。这条钉住这个意图。
    """
    step = _preset("wait_text_strict").build(_game())[0]
    assert step.timeout >= 10
    assert step.retries >= 99


def test_three_wait_blocks_are_distinguishable():
    """三块必须在 on_missing 上互不相同，否则就是重复积木。"""
    modes = {k: _preset(k).build(_game())[0].on_missing
             for k in ("wait_text", "wait_text_strict", "skip_if_missing")}
    assert modes == {"wait_text": "retry",
                     "wait_text_strict": "stop",
                     "skip_if_missing": "skip"}


def test_engine_accepts_the_step():
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    step = _preset("wait_text_strict").build(_game())[0]
    parsed = rules.Step.parse(step.as_dict(), "t")
    assert parsed.on_missing == "stop"
    assert parsed.action == "check"


def test_timeout_is_adjustable_per_flow_item(app):
    """「最多等多久」要能在流程项里改。"""
    preset = _preset("wait_text_strict")
    block = Block(key="wait_text_strict", label=preset.label,
                  steps=preset.build(_game()))
    assert "timeout" in presets.overridable_params(block)


def test_installing_adds_no_errors(app):
    preset = _preset("wait_text_strict")
    game = _game()
    game.blocks = [Block(key="wait_text_strict", label=preset.label,
                         steps=preset.build(game))]
    assert [i for i in game.errors() if "没出现就停" in i.where] == []
