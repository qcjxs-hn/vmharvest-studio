"""「截一张图（文件名自定）」：通用截图，文件名和识别文字都在流程项里改。

用户要的是"通用截图积木"：原来那块「截一张业务图（通用）」其实不通用——
写死认「背包」、写死 ``00_shot.png``，换个游戏就得改积木定义，而积木定义
是跨流程共用的，改一处所有流程都跟着变。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Block, Game  # noqa: E402


def _preset(key: str):
    found = [p for p in presets.PRESETS if p.key == key]
    assert found, f"没有 {key} 这块积木"
    return found[0]


def _game() -> Game:
    return Game(key="t", name="t", width=1280, height=720)


def test_generic_shot_exists_in_shot_group():
    preset = _preset("shot_generic")
    assert preset.group == "shot"
    assert "文件名" in preset.label


def test_generic_shot_does_not_hardcode_any_game_text():
    """这是它"通用"的全部意义：认的字不能是某个游戏的界面。"""
    step = _preset("shot_generic").build(_game())[0]
    assert step.action == "shot"
    assert step.match is not None and step.match.by == "ocr"
    assert step.match.text == "截图目标", "必须是中性占位符，不能写死某个游戏的字"


def test_filename_is_ascii_only():
    """引擎 SHOT_NAME 正则是 [A-Za-z0-9_.\\-]+\\.png，中文会被拒。"""
    step = _preset("shot_generic").build(_game())[0]
    assert step.file == "01_capture.png"
    assert step.file.isascii()


def test_engine_accepts_the_generated_step():
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    step = _preset("shot_generic").build(_game())[0]
    parsed = rules.Step.parse(step.as_dict(), "t")
    assert parsed.action == "shot"
    assert parsed.shot_name == "01_capture.png"


def test_filename_and_text_are_overridable_per_flow_item():
    """文件名和识别文字都要能在流程项里改，否则又变成"得改积木定义"。"""
    preset = _preset("shot_generic")
    block = Block(key="shot_generic", label=preset.label,
                  steps=preset.build(_game()))
    params = presets.overridable_params(block)
    assert "file" in params, "文件名必须能覆盖"
    assert "text" in params, "识别文字必须能覆盖"


def test_old_shot_preset_unchanged():
    """老的「截一张业务图（通用）」行为不变，已装它的游戏不受影响。"""
    step = _preset("shot_one").build(_game())[0]
    assert step.match.text == "背包"
    assert step.file == "00_shot.png"


def test_both_shot_presets_have_distinct_keys():
    keys = [p.key for p in presets.PRESETS if p.group == "shot"]
    assert len(keys) == len(set(keys))
    assert "shot_one" in keys and "shot_generic" in keys
