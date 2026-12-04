"""「等画面出现文字」等多久，填在哪一格。

用户："等画面出现文字秒数哪里填？"

这块积木的动作是 ``check``，**没有独立的"等待秒数"参数**——它一边等
一边轮询，等到为止的上限就是 ``timeout``。界面上那一行原来叫「本次超时」，
占位符只说"留空 = 用积木默认"，既不显眼也说不出到底等多久。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QWidget, QApplication, QFormLayout  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Game  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _game() -> Game:
    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    return game


def _dialog(block_key: str):
    from studio.dialogs import FlowItemDialog

    return FlowItemDialog(_game(), {"id": "i", "block": block_key}, None)


def _labels(dialog) -> list[str]:
    form = (dialog.findChild(QWidget, "StepPage1").layout() if dialog.findChild(QWidget, "StepPage1") is not None else dialog.findChild(QFormLayout))
    out = []
    for i in range(form.rowCount()):
        item = form.itemAt(i, QFormLayout.LabelRole)
        if item and item.widget():
            out.append(item.widget().text().replace("<b>", "").replace("</b>", ""))
    return out


def test_wait_text_row_is_renamed_to_be_obvious(app):
    """只有超时这一个时间参数的积木，那一行要说明白"最多等多久"。"""
    dialog = _dialog("wait_text")
    labels = _labels(dialog)
    assert "本次最多等多久" in labels, labels
    assert "本次超时" not in labels


def test_wait_text_placeholder_shows_default(app):
    """占位符要写出当前默认值——"用积木默认"等于没说。"""
    dialog = _dialog("wait_text")
    assert "20 秒" in dialog.edit_ovr_timeout.placeholderText()


def test_typing_a_timeout_overrides_it(app):
    dialog = _dialog("wait_text")
    dialog.edit_ovr_timeout.setText("45")
    assert dialog.overrides_patch()["timeout"] == 45.0


def test_empty_means_use_block_default(app):
    dialog = _dialog("wait_text")
    dialog.edit_ovr_timeout.setText("")
    assert "timeout" not in dialog.overrides_patch()


def test_tap_block_keeps_timeout_name(app):
    """有"点完等多久"的积木，两行要能区分开，不能都叫等待。"""
    dialog = _dialog("ocr_click")
    labels = _labels(dialog)
    assert "本次超时" in labels, labels
    assert "点完等多久" in labels, labels


def test_wait_seconds_block_uses_seconds_not_timeout(app):
    """「等待 N 秒」用的是独立秒数参数，不该被改成"最多等多久"。"""
    dialog = _dialog("wait_seconds")
    labels = _labels(dialog)
    assert "本次等待秒数" in labels, labels
    assert "本次最多等多久" not in labels


def test_timeout_is_an_overridable_param_for_check(app):
    """引擎侧必须真的允许覆盖 timeout，否则界面给了框也存不进去。"""
    pytest.importorskip("vmharvest")
    from vmharvest import blocks

    assert "timeout" in blocks.OVERRIDABLE.get("check", set())
