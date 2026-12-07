"""审计：积木能覆盖的每个参数，流程项对话框里都得有输入框。

用户："检查其他积木是否有类似问题，没有对应的输入框"

这条测试盯的是**能力和界面脱节**：引擎 ``OVERRIDABLE`` 说某个动作能覆盖
``duration_ms``，但对话框没给框，用户就只能去改积木定义——那会波及所有
流程。历史问题：
- 「等画面出现文字」只有超时一个时间参数，那行却叫「本次超时」，
  大家不知道"等多久"填哪
- 「向下划一屏」「防节电唤醒」的 ``duration_ms`` 一直没框
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QWidget, QApplication, QFormLayout  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Block, Game  # noqa: E402

#: 表单行标题 → overrides 里的参数名
ROW_PARAM = {
    "上报通道": "stage_route",
    "本次识别文字": "text",
    "本次要输入的内容": "value",
    "本次限定区域": "region",
    "本次置信度": "score_min",
    "至少几个字": "min_chars",
    "上报哪个阶段": "stage",
    "匹配方式": "contains",
    "本次相对位移": "offset",
    "本次等待秒数": "seconds",
    "本次最多等多久": "timeout",
    "本次超时": "timeout",
    "本次按键": "key",
    "产出文件名": "file",
    "点完等多久": "after_wait",
    "按键后等多久": "after_wait",
    "本次点击坐标": "coords",
    "裁切区域": "crop",
    "遮罩区域": "masks",
    "跳过区块": "skip",
    "轮完再点": "after_text",
    "划屏时长": "duration_ms",
    "本次采集参数": "options",
    "本次滚动连拍": "scroll",
}


#: 第 2 步起的行名 → 参数名（那一页不带"本次"前缀，也不给用不上的框）
STEP_ROW_PARAM = {
    "上报通道": "stage_route",
    "识别文字": "text",
    "要输入的内容": "value",
    "限定区域": "region",
    "置信度": "score_min",
    "至少几个字": "min_chars",
    "上报哪个阶段": "stage",
    "匹配方式": "contains",
    "相对位移": "offset",
    "等待秒数": "seconds",
    "最多等多久": "timeout",
    "划屏时长(毫秒)": "duration_ms",
}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _game() -> Game:
    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    return game


def _shown_params(dialog) -> set[str]:
    """对话框里**所有页签**能填的参数。

    多步积木是**每步一页**：第 1 步在主表单上，第 2 步起在
    ``dialog._step_widgets[n]`` 里。只扫第一页会把"只有第 2 步才有的参数"
    当成缺失（比如 dismiss_popup 第 1 步是按键、第 2 步才是点击）。
    """
    shown: set[str] = set()
    # 老的单页参数名（第 1 步）
    form = (dialog.findChild(QWidget, "StepPage1").layout() if dialog.findChild(QWidget, "StepPage1") is not None else dialog.findChild(QFormLayout))
    if form is not None:
        for i in range(form.rowCount()):
            item = form.itemAt(i, QFormLayout.LabelRole)
            if item and item.widget():
                text = item.widget().text().replace("<b>", "").replace("</b>", "")
                # 第 2 步起的行名没有"本次"前缀，这里两种都认
                mapped = ROW_PARAM.get(text) or STEP_ROW_PARAM.get(text)
                if mapped:
                    shown.add(mapped)
    if dialog.spin_ovr_x is not None:
        shown.add("coords")
    # 第 2 步起：按句柄表判断"这一页有没有这个参数的控件"
    for index, widgets in getattr(dialog, "_step_widgets", {}).items():
        if index == 1:
            continue
        for name, widget in widgets.items():
            if widget is not None:
                shown.add(name)
    return shown


@pytest.mark.parametrize("preset_key", [p.key for p in presets.PRESETS])
def test_every_overridable_param_has_a_widget(app, preset_key):
    """每块积木：能覆盖的参数 ⊆ 界面上有框的参数。"""
    from studio.dialogs import FlowItemDialog

    game = _game()
    preset = presets.preset_by_key(preset_key)
    block = Block(key=preset_key, label=preset.label, steps=preset.build(game))
    game.blocks = [block]

    caps = set(presets.overridable_params(block))
    dialog = FlowItemDialog(game, {"id": "i", "block": preset_key}, None)
    shown = _shown_params(dialog)

    missing = caps - shown
    assert not missing, f"{preset_key} 这些参数没有输入框：{sorted(missing)}"


def test_swipe_duration_is_adjustable(app):
    """滑多快以前只能在积木定义里改，现在流程项能调。"""
    from studio.dialogs import FlowItemDialog

    game = _game()
    dialog = FlowItemDialog(game, {"id": "i", "block": "swipe_to_bottom"}, None)
    dialog.spin_duration.setValue(600)
    assert dialog.overrides_patch()["duration_ms"] == 600


def test_swipe_duration_left_alone_means_no_override(app):
    from studio.dialogs import FlowItemDialog

    game = _game()
    dialog = FlowItemDialog(game, {"id": "i", "block": "swipe_to_bottom"}, None)
    assert "duration_ms" not in dialog.overrides_patch()


def test_duration_row_hidden_for_blocks_without_it(app):
    """没有滑动时长可调的积木，不该冒出「划屏时长」这一行。"""
    from studio.dialogs import FlowItemDialog

    game = _game()
    dialog = FlowItemDialog(game, {"id": "i", "block": "ocr_click"}, None)
    assert "duration_ms" not in _shown_params(dialog)
