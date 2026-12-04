"""流程项里按步骤编辑：两步三页，每步各一组控件。

用户："影响所有流程你不觉得很离谱吗？我希望流程项编辑可以编辑积木的完整
步骤，有两步就可以编辑两步，一步就编辑一步"

以前：一处 overrides 只落到第 1 步，想改「确定」那一步只能去积木库改，
一改影响所有流程。现在：

* 引擎支持 ``overrides.steps``：``{"steps": {"2": {"text": "立即退出"}}}``
* studio 对话框**每步一页**，留空 = 保持积木原样
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from studio import presets
from studio.model import Block, Game

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from vmharvest.flows import parse_game_flow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _game() -> Game:
    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    return game


def _block(game: Game, key: str = "ocr_click_twice") -> Block:
    preset = presets.preset_by_key(key)
    block = Block(key=key, label=preset.label, steps=preset.build(game))
    game.blocks = [block]
    return block


# --- 对话框：每步一页 -------------------------------------------------
def _dialog(game: Game, key: str = "ocr_click_twice"):
    from studio.dialogs import FlowItemDialog

    return FlowItemDialog(game, {"id": "i", "block": key}, None)


def test_two_step_block_has_two_tabs(app):
    game = _game()
    _block(game)
    dialog = _dialog(game)
    assert dialog._step_tabs.count() == 2


def test_tab_titles_name_the_step(app):
    game = _game()
    _block(game)
    dialog = _dialog(game)
    titles = [dialog._step_tabs.tabText(i) for i in range(dialog._step_tabs.count())]
    assert titles[0].startswith("第 1 步")
    assert titles[1].startswith("第 2 步")


def test_each_step_has_its_own_controls(app):
    game = _game()
    _block(game)
    dialog = _dialog(game)
    assert dialog._step_widgets[1]["text"] is not None
    assert dialog._step_widgets[2]["text"] is not None
    assert dialog._step_widgets[1]["text"] is not dialog._step_widgets[2]["text"]


def test_step_2_only_offers_what_it_can_change(app):
    """第 2 步按**它自己**的能力集建控件，不是整块积木的并集。"""
    game = _game()
    _block(game)
    dialog = _dialog(game)
    caps = set(presets.step_overridable(dialog.block.steps[1]))
    for name, widget in dialog._step_widgets[2].items():
        if widget is not None:
            assert name in caps, f"第 2 步不该有 {name} 的控件"


def test_step_1_controls_still_reachable(app):
    """第 1 步的控件名不变——老代码和测试都按 self.edit_ovr_* 取。"""
    game = _game()
    _block(game)
    dialog = _dialog(game)
    assert dialog.edit_ovr_text is not None
    assert dialog._step_widgets[1]["text"] is dialog.edit_ovr_text


# --- 保存 -------------------------------------------------------------
def test_empty_step_2_writes_nothing(app):
    game = _game()
    _block(game)
    dialog = _dialog(game)
    assert "steps" not in dialog.overrides_patch()


def test_editing_step_2_writes_steps_group(app):
    game = _game()
    _block(game)
    dialog = _dialog(game)
    dialog._step_widgets[2]["text"].setText("立即退出")
    patch = dialog.overrides_patch()
    assert patch == {"steps": {"2": {"text": "立即退出"}}}


def test_editing_both_steps(app):
    game = _game()
    _block(game)
    dialog = _dialog(game)
    dialog.edit_ovr_text.setText("点退出")
    dialog._step_widgets[2]["text"].setText("立即退出")
    patch = dialog.overrides_patch()
    assert patch["text"] == "点退出"
    assert patch["steps"]["2"]["text"] == "立即退出"


# --- 引擎：真的各改各的 -----------------------------------------------
def _payload(overrides: dict) -> dict:
    return {
        "game": {"key": "gg", "name": "g", "package": "com.example.g",
                 "width": 1280, "height": 720},
        "blocks": {"logout": {"key": "logout", "label": "退出游戏", "steps": [
            {"action": "tap", "name": "点退出游戏",
             "match": {"by": "ocr", "text": "退出游戏"}},
            {"action": "tap", "name": "确认退出",
             "match": {"by": "ocr", "text": "确定"}}]}},
        "flows": {"full": {"label": "full",
                           "blocks": [{"block": "logout", "overrides": overrides}]}},
    }


def _texts(overrides: dict) -> list[str]:
    game = parse_game_flow(_payload(overrides))
    return [st.match.text for st in game.steps()
            if getattr(st, "match", None) is not None]


def test_engine_rewrites_step_2_only():
    assert _texts({"steps": {"2": {"text": "立即退出"}}}) == ["退出游戏", "立即退出"]


def test_engine_rewrites_both_steps():
    got = _texts({"steps": {"1": {"text": "退A"}, "2": {"text": "退B"}}})
    assert got == ["退A", "退B"], got


def test_engine_keeps_flat_override_to_first_step():
    """老格式（平铺）继续只落第 1 步，不能回退成"改两步"。"""
    assert _texts({"text": "X"}) == ["X", "确定"]


def test_engine_rejects_out_of_range_step():
    with pytest.raises(Exception, match="只有 2 步"):
        parse_game_flow(_payload({"steps": {"3": {"text": "x"}}})).steps()


def test_engine_rejects_bad_step_key():
    with pytest.raises(Exception, match="步骤序号"):
        parse_game_flow(_payload({"steps": {"abc": {"text": "x"}}}))
