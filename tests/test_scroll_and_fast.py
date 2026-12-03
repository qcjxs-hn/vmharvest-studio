"""scroll_shots 的 match 可选；fast 由速度档位驱动并推到 flow.json 顶层。

这两个都是线上事故的回归测试：

* 三个滚动积木的 ``match`` 为空 → 引擎裸 ``assert`` 抛一个**消息为空**的
  AssertionError，用户完全看不出是哪块积木、为什么失败，而且一张截图都没有。
* 「极速」档只调了三个等待时间，按键/截图前那次整屏 OCR 校验一次都没省
  （实测一次 2.8 秒），选了极速还是很慢。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from studio import publish  # noqa: E402
from studio.model import Flow, Game, SpeedSetting  # noqa: E402
from vmharvest.rules import Step  # noqa: E402


# --- scroll_shots 的 match 可选 -----------------------------------------
def test_scroll_shots_without_match_parses():
    """没有 match 也要能解析——滚动本身不需要识别任何文字。"""
    step = Step.parse({
        "name": "坐骑滚动", "action": "scroll_shots",
        "from": [1220, 380], "to": [1220, 200],
        "file": "05_mount_{n}.png",
    }, "t")
    assert step.match is None
    assert step.from_point == (1220, 380)
    assert step.to_point == (1220, 200)


def test_scroll_shots_with_match_still_parses():
    step = Step.parse({
        "name": "背包滚动", "action": "scroll_shots",
        "match": {"by": "ocr", "text": "背包"},
        "from": [360, 980], "to": [360, 380],
        "file": "01_bag_{n}.png",
    }, "t")
    assert step.match is not None
    assert step.match.text == "背包"


def test_scroll_shots_runner_has_no_bare_assert():
    """runner._scroll_shots 里不能再有那条裸 assert。"""
    src = (_ENGINE / "vmharvest" / "runner.py").read_text(encoding="utf-8")
    assert "assert step.match is not None and step.from_point" not in src


# --- fast 由档位驱动 -----------------------------------------------------
@pytest.mark.parametrize("preset,expect", [
    ("slow", False), ("normal", False), ("fast", False), ("turbo", True),
])
def test_fast_follows_preset(preset, expect):
    setting = SpeedSetting(preset=preset)
    assert setting.resolved_fast() is expect


def test_fast_explicit_override_wins():
    assert SpeedSetting(preset="turbo", fast=False).resolved_fast() is False
    assert SpeedSetting(preset="normal", fast=True).resolved_fast() is True


def _game_with(speed: SpeedSetting) -> Game:
    game = Game(key="fengyan", name="fengyan",
                package="com.example.g", width=1280, height=720)
    game.speed = speed
    game.flows = [Flow(key="full", label="full",
                       items=[{"kind": "block", "block": "wait_text_appear",
                               "id": "a"}])]
    return game


def test_publish_writes_top_level_fast_for_turbo():
    """引擎读的是顶层 ``data.get("fast")``，不是 speed 段里的。"""
    doc = publish.game_to_flow_json(_game_with(SpeedSetting(preset="turbo")))
    assert doc.get("fast") is True
    assert doc.get("speed") == {"preset": "turbo"}


def test_publish_omits_fast_for_normal():
    doc = publish.game_to_flow_json(_game_with(SpeedSetting(preset="normal")))
    assert "fast" not in doc


def test_publish_writes_fast_even_when_speed_section_is_default():
    """normal 档 is_default() 不写 speed 段，但单独勾了 fast 仍要写。"""
    doc = publish.game_to_flow_json(_game_with(SpeedSetting(preset="normal", fast=True)))
    assert doc.get("fast") is True
    assert "speed" not in doc
