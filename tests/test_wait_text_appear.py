"""「等某块区域出现文字（不看内容）」：验证码这类随机内容怎么等。

用户："我要等待的就是验证码" → "不用看是什么只看出没出现"

验证码是随机 6 位数字，出现前不知道内容，没法写进 ``text``。
引擎为此新增 ``match.by = "any_text"``：只看区域里有没有字，不比对内容。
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


def test_block_exists_and_uses_any_text():
    step = _preset("wait_text_appear").build(_game())[0]
    assert step.action == "check"
    assert step.match is not None
    assert step.match.by == "any_text"
    assert step.match.region, "any_text 必须有区域"


def test_no_text_to_fill():
    """这块积木**不需要**填要认的文字——它不看内容。"""
    step = _preset("wait_text_appear").build(_game())[0]
    assert not step.match.text


def test_missing_text_means_stop():
    step = _preset("wait_text_appear").build(_game())[0]
    assert step.on_missing == "stop"


def test_engine_accepts_and_round_trips(app):
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    step = _preset("wait_text_appear").build(_game())[0]
    payload = step.as_dict()
    assert "region" in payload["match"], f"region 丢了：{payload['match']}"
    parsed = rules.Step.parse(payload, "t")
    assert parsed.match.by == "any_text"
    assert parsed.match.region is not None


def test_engine_rejects_any_text_without_region():
    """没有区域的 any_text 等于"整屏有字就通过"，必须在加载期拦下。"""
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    with pytest.raises(rules.RuleError):
        rules.Step.parse({"name": "x", "action": "check",
                          "match": {"by": "any_text"}}, "t")


def test_engine_matches_any_text_in_region():
    """区域里有字就命中，区域外的不算，低置信度的不算。"""
    pytest.importorskip("vmharvest")
    from vmharvest.rules import Step, TextBlock
    from vmharvest.runner import Observation

    step = Step.parse({"name": "等", "action": "check",
                       "match": {"by": "any_text", "region": [500, 300, 900, 400]},
                       "timeout": 5.0}, "t")
    inside = TextBlock("483920", 600, 330, 780, 370, 0.95)
    outside = TextBlock("别的字", 50, 50, 150, 90, 0.95)
    low = TextBlock("x", 600, 330, 700, 370, 0.1)

    def hits(blocks):
        obs = Observation(png=b"")
        obs.blocks = blocks
        return obs.find(step.match) is not None

    assert hits([inside]), "区域内有字应当命中（不管是什么字）"
    assert not hits([outside]), "区域外的不算"
    assert not hits([low]), "置信度过低的不算"


def test_installing_adds_no_errors(app):
    preset = _preset("wait_text_appear")
    game = _game()
    game.blocks = [Block(key="wait_text_appear", label=preset.label,
                         steps=preset.build(game))]
    assert [i for i in game.errors() if "出现文字" in i.where] == []


def test_region_is_adjustable_per_flow_item(app):
    """区域要能在流程项里改——默认框不对应任何具体游戏。"""
    preset = _preset("wait_text_appear")
    block = Block(key="wait_text_appear", label=preset.label,
                  steps=preset.build(_game()))
    assert "region" in presets.overridable_params(block)
