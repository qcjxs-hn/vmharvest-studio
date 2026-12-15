"""「按键盘键」在流程项对话框里能选键，而且**按键盘上印的名字显示**。

两个用户反馈：
1. "没有用哪个键" —— 对话框只给 press/key 定位的积木建按键控件，
   ``action="key"`` 的 match 是 None，控件根本没建，那一行永不出现。
2. "我键盘上的只有 abcd，我不知道对应的数字" —— 下拉项不能摆 keycode 数字，
   要显示 ESC / ENTER / TAB 这些键盘上印着的字。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QWidget, QApplication, QFormLayout  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import keychoices, presets  # noqa: E402
from studio.model import Game  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _dialog():
    from studio.dialogs import FlowItemDialog

    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    return FlowItemDialog(game, {"id": "i1", "block": "keyboard_key"}, None)


def test_function_keys_export_and_parse(app):
    from studio.dialogs import FlowItemDialog
    from studio.model import Flow
    from studio.publish import game_to_flow_json
    from vmharvest.flows import parse_game_flow

    game = Game(key="example", name="Test", width=1280, height=720)
    presets.install_presets(game, keys=["keyboard_key"])
    items = []
    for n in range(1, 13):
        item = dict(id=f"press{n}", block="keyboard_key", kind="block")
        dialog = FlowItemDialog(game, item)
        combo = dialog.box_ovr_key
        idx = combo.findText(f"F{n}")
        assert idx >= 0
        combo.setCurrentIndex(idx)
        item.update(dialog.result_patch())
        assert item["overrides"]["key"] == f"f{n}"
        items.append(item)
        dialog.close()
    game.flows = [Flow(key="flow", items=items)]
    parsed = parse_game_flow(game_to_flow_json(game))
    assert [step.key for step in parsed.steps()] == [f"f{n}" for n in range(1, 13)]


def test_key_retry_has_one_graph_exit_and_keeps_its_settings(app):
    from studio.dialogs import FlowItemDialog
    from studio.flowgraph import FlowGraphView
    from studio.model import Flow

    game = Game(key="test", name="test")
    presets.install_presets(game)
    item = {"id": "menu", "kind": "block", "block": "press_until_visible",
            "label": "精灵前打开主菜单", "unless": {"by": "ocr", "text": "收起"},
            "attempts": 3, "overrides": {"key": "esc", "after_wait": 1.4}}
    confirm = {"id": "confirm", "kind": "block", "block": "wait_text_strict"}
    flow = Flow(key="full", items=[item, confirm], edges=[["menu", "confirm"]])
    game.flows = [flow]
    graph = FlowGraphView()
    graph.bind(game, flow)

    assert graph._branch_of("menu") is None
    assert graph._out_starts("menu") == [graph._port_out("menu")]
    assert graph._edges() == [("menu", "confirm")]
    assert graph._label_of(item)[1] == "看到「收起」就继续\n最多按 3 次 ESC"
    assert game.expanded_steps(flow)[0].action == "branch"

    dialog = FlowItemDialog(game, item, None)
    assert dialog.spin_wait.value() == 1.4
    assert dialog.result_patch()["overrides"]["after_wait"] == 1.4
    dialog.spin_wait.setValue(2.3)
    patch = dialog.result_patch()
    assert patch["attempts"] == 3 and patch["unless"] == item["unless"]
    assert "after_wait" not in patch and patch["overrides"]["after_wait"] == 2.3


def test_key_row_is_present(app):
    """用户反馈 1：这一行必须出现在表单里。"""
    dialog = _dialog()
    form = (dialog.findChild(QWidget, "StepPage1").layout() if dialog.findChild(QWidget, "StepPage1") is not None else dialog.findChild(QFormLayout))
    labels = []
    for i in range(form.rowCount()):
        item = form.itemAt(i, QFormLayout.LabelRole)
        if item and item.widget():
            labels.append(item.widget().text())
    assert any("本次按键" in text for text in labels), labels


def test_dropdown_shows_key_names_not_numbers(app):
    """用户反馈 2：选项必须是人能对上的键名，不能是裸 keycode。

    0-9 那十项**显示名本来就是数字**（那就是键盘上的键），是正当的；
    要挡的是 "82"、"187" 这种 keycode 编码——用户在键盘上找不到。
    """
    dialog = _dialog()
    box = dialog.box_ovr_key
    texts = [box.itemText(i) for i in range(1, box.count()) if box.itemText(i)]
    assert texts, "没有可选项"
    digits = {t for t in texts if t.strip().isdigit()}
    assert digits == set("0123456789"), f"出现了非数字键位的裸 keycode：{digits - set('0123456789')}"
    joined = " ".join(texts).upper()
    for expected in ("ESC", "HOME", "ENTER", "TAB", "CTRL", "A"):
        assert expected in joined, f"缺少 {expected}：{texts}"


def test_choosing_a_named_key_saves_its_value(app):
    dialog = _dialog()
    box = dialog.box_ovr_key
    index = next(i for i in range(box.count()) if box.itemText(i).startswith("ENTER"))
    box.setCurrentIndex(index)
    assert dialog.overrides_patch()["key"] == "enter"


def test_letters_are_available(app):
    """用户："按键盘支持 abcdefg 吗" —— 字母必须能在列表里直接选到。"""
    dialog = _dialog()
    box = dialog.box_ovr_key
    for letter in "abcdefgxyz":
        index = box.findData(letter)
        assert index >= 0, f"列表里没有 {letter.upper()}"
        box.setCurrentIndex(index)
        assert dialog.overrides_patch()["key"] == letter


def test_combo_can_be_picked(app):
    dialog = _dialog()
    box = dialog.box_ovr_key
    index = next(i for i in range(box.count())
                 if box.itemText(i).startswith("Ctrl + A"))
    box.setCurrentIndex(index)
    assert dialog.overrides_patch()["key"] == ["ctrl", "a"]


def test_combo_can_be_typed(app):
    """手打 Ctrl+Shift+S 也要认，且统一转小写（引擎别名表全小写）。"""
    dialog = _dialog()
    dialog.box_ovr_key.setEditText("Ctrl+Shift+S")
    assert dialog.overrides_patch()["key"] == ["ctrl", "shift", "s"]


def test_typing_a_keycode_saves_as_int(app):
    """手输数字要变成 int —— 引擎对 action="key" 保留原始类型。"""
    dialog = _dialog()
    dialog.box_ovr_key.setEditText("66")
    value = dialog.overrides_patch()["key"]
    assert value == 66 and isinstance(value, int)


def test_typing_a_bare_alias_still_works(app):
    dialog = _dialog()
    dialog.box_ovr_key.setEditText("home")
    assert dialog.overrides_patch()["key"] == "home"


def test_not_specified_means_no_override(app):
    dialog = _dialog()
    dialog.box_ovr_key.setCurrentIndex(0)
    assert "key" not in dialog.overrides_patch()


def test_dialog_follows_block_group_color(app):
    """弹窗也按分组上色，不要全是黑的。"""
    from studio.presets import block_color

    dialog = _dialog()
    block = dialog.game.block_by_key("keyboard_key")
    assert dialog._accent.upper() == block_color(block).upper()
    assert dialog._accent.upper() in dialog.styleSheet().upper()
    assert dialog._accent.upper() in dialog._accent_bar.styleSheet().upper()


def test_canvas_and_dialog_share_one_color_rule(app):
    """画布和弹窗必须用同一套规则——两套早晚会不一致。"""
    from studio.flowgraph import FlowGraphView
    from studio.presets import block_color

    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    view = FlowGraphView()
    view.game = game
    for block in game.blocks:
        expected = block_color(block).upper()
        assert view._node_color({"block": block.key, "kind": "block"}).upper() == expected


def test_every_listed_key_is_accepted_by_engine():
    """清单里每一项都得是引擎认的值，否则选了也存不进去。"""
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    for label, value in keychoices.SYSTEM_KEYS:
        raw = {"name": "k", "action": "key", "key": int(value) if value.isdigit() else value}
        rules.Step.parse(raw, "t")   # 不抛就算通过
