"""流程项里能换按键（overrides.key）——引擎已放开，studio 要跟上。

用户报过：三块「模拟器按键」积木的流程项对话框里**没有能指定按哪个键的框**。
根因是 studio 把 press/key 的覆盖参数收窄到只剩 timeout/after_wait，
而引擎那边 `OVERRIDABLE["tap"]` 已经包含 key。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.model import Block, Flow, Game, KeyBinding, Match, Step  # noqa: E402
from studio.presets import (  # noqa: E402
    PLACEHOLDER_PRESS_KEY,
    coord_key_options,
    install_presets,
    overridable_params,
    press_key_options,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _game():
    game = Game(key="t", name="测试", width=1280, height=720)
    game.keys.append(KeyBinding(action="bag", label="背包", key="b", kind="key"))
    game.keys.append(KeyBinding(action="shop", label="商行", key="x", kind="key"))
    # 坐标型键位：能点，但**不能**拿去 press
    game.keys.append(KeyBinding(action="bag_tab_all", label="背包页",
                                kind="coords", x=1243, y=115))
    game.coord_keys["shop_btn"] = [880, 620]
    return game


# --- 1. 参数白名单 ---------------------------------------------------
def test_press_block_exposes_key_override():
    """press 定位的积木，流程项里必须有"换按键"这个参数。"""
    game = _game()
    install_presets(game, keys=["press_key"])
    caps = overridable_params(game.block_by_key("press_key"))
    assert "key" in caps, "引擎已放开 key，studio 不能还藏着"
    assert "after_wait" in caps
    # 不看屏幕的定位方式，识别类参数仍然不该出现
    assert "text" not in caps and "region" not in caps and "offset" not in caps


def test_coord_key_block_exposes_key_override():
    game = _game()
    install_presets(game, keys=["coord_key"])
    caps = overridable_params(game.block_by_key("coord_key"))
    assert "key" in caps


def test_ocr_block_does_not_get_a_key_override():
    """OCR 点击没有"按键"这回事，不该冒出这个框。"""
    game = _game()
    game.blocks.append(Block(key="ocr_block", steps=[
        Step(action="tap", match=Match(by="ocr", text="确定"))]))
    assert "key" not in overridable_params(game.block_by_key("ocr_block"))


def test_literal_key_action_still_offers_key():
    """字面动作 key（系统键 back/home）一直能覆盖，别被这次改动误伤。"""
    game = _game()
    game.blocks.append(Block(key="syskey", steps=[
        Step(action="key", key="back")]))
    assert "key" in overridable_params(game.block_by_key("syskey"))


# --- 2. 默认键名要选对 ------------------------------------------------
def test_press_options_exclude_coord_bindings():
    """坐标型键位是"点哪个坐标"，不是"按哪个键"，不能拿去 press。"""
    game = _game()
    assert press_key_options(game) == ["bag", "shop"]
    assert "bag_tab_all" not in press_key_options(game)


def test_press_default_never_picks_a_coord_binding():
    """用户实测：装出来的积木默认是 bag_tab_all（坐标型），按下去毫无反应。"""
    game = _game()
    install_presets(game, keys=["press_key"])
    assert game.block_by_key("press_key").steps[0].match.key == "bag"


def test_press_default_falls_back_to_placeholder_when_no_keyboard_binding():
    game = Game(key="t", width=1280, height=720)
    game.keys.append(KeyBinding(action="bag_tab_all", kind="coords", x=1, y=1))
    install_presets(game, keys=["press_key"])
    assert game.block_by_key("press_key").steps[0].match.key == PLACEHOLDER_PRESS_KEY


def test_coord_key_default_uses_coord_table_not_binding_table():
    game = _game()
    install_presets(game, keys=["coord_key"])
    assert game.block_by_key("coord_key").steps[0].match.key == "shop_btn"
    assert coord_key_options(game) == ["shop_btn"]


def test_coord_key_default_does_not_steal_a_binding_name():
    """坐标表空的时候，不能拿键位名顶上——那在引擎里查不到坐标。"""
    game = Game(key="t", width=1280, height=720)
    game.keys.append(KeyBinding(action="bag", key="b", kind="key"))
    install_presets(game, keys=["coord_key"])
    name = game.block_by_key("coord_key").steps[0].match.key
    assert name not in press_key_options(game) or game.coord_keys


# --- 3. 对话框 ------------------------------------------------------
def _dialog(game, block_key):
    from studio.dialogs import FlowItemDialog

    flow = Flow(key="main")
    game.flows.append(flow)
    return FlowItemDialog(game, {"id": "x", "block": block_key}, None, flow)


def test_dialog_shows_key_dropdown_with_binding_names(app):
    game = _game()
    install_presets(game, keys=["press_key"])
    dialog = _dialog(game, "press_key")
    assert dialog.box_ovr_key is not None
    items = [dialog.box_ovr_key.itemText(i) for i in range(dialog.box_ovr_key.count())]
    assert items[0].startswith("（不改")
    assert "bag" in items and "shop" in items
    assert "bag_tab_all" not in items, "坐标型键位不能出现在按键下拉里"
    dialog.deleteLater()


def test_dialog_key_dropdown_uses_coord_table_for_key_blocks(app):
    game = _game()
    install_presets(game, keys=["coord_key"])
    dialog = _dialog(game, "coord_key")
    items = [dialog.box_ovr_key.itemText(i) for i in range(dialog.box_ovr_key.count())]
    assert "shop_btn" in items
    assert "bag" not in items, "坐标键只能从坐标表里选"
    dialog.deleteLater()


def test_dialog_emits_key_override_only_when_chosen(app):
    game = _game()
    install_presets(game, keys=["press_key"])
    dialog = _dialog(game, "press_key")
    assert "key" not in dialog.overrides_patch(), "默认不改就不该写 key"
    dialog.box_ovr_key.setCurrentIndex(2)          # shop
    assert dialog.overrides_patch()["key"] == "shop"
    dialog.box_ovr_key.setCurrentIndex(0)          # 改回"不改"
    assert "key" not in dialog.overrides_patch()
    dialog.deleteLater()


def test_dialog_keeps_unknown_key_visible(app):
    """键位被删掉后，已存的覆盖不能悄悄丢掉，要显示出来让用户看见。"""
    game = _game()
    install_presets(game, keys=["press_key"])
    from studio.dialogs import FlowItemDialog

    flow = Flow(key="main")
    game.flows.append(flow)
    item = {"id": "x", "block": "press_key", "overrides": {"key": "gone_key"}}
    dialog = FlowItemDialog(game, item, None, flow)
    texts = [dialog.box_ovr_key.itemText(i) for i in range(dialog.box_ovr_key.count())]
    assert any("gone_key" in t for t in texts)
    assert dialog.overrides_patch()["key"] == "gone_key"
    dialog.deleteLater()


def test_ocr_dialog_has_no_key_dropdown(app):
    game = _game()
    game.blocks.append(Block(key="ocr_block", steps=[
        Step(action="tap", match=Match(by="ocr", text="确定"))]))
    dialog = _dialog(game, "ocr_block")
    assert dialog.box_ovr_key is None
    dialog.deleteLater()
