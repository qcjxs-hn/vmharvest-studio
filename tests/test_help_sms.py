"""功能说明页要有「验证码怎么填」这一节。

用户："是用的按文字找输入框输入积木吗？补到 studio 的功能说明页"

验证码这套逻辑原来只散在代码注释里（``inputspec.is_code_placeholder``、
``worker_service._wait_code``），界面上完全看不到。用户最容易犯的错是
把验证码填成具体数字——那样永远打的是死值，不会去取真码。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QWidget, QApplication, QLabel  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio.page_help import TOPICS  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_topic_exists():
    keys = [key for key, _t, _s in TOPICS]
    assert "sms" in keys, keys


def test_page_renders_the_section(app):
    from studio.page_help import HelpPage

    page = HelpPage()
    page.resize(900, 700)
    page.show()
    app.processEvents()
    texts = " ".join(w.text() for w in page.findChildren(QLabel) if w.text())
    assert "验证码" in texts
    assert "{{code}}" in texts, "要告诉用户填 {{code}}"


def test_page_warns_against_typing_real_digits(app):
    """最关键的一条：填具体数字会变成死值。"""
    from studio.page_help import HelpPage

    page = HelpPage()
    page.resize(900, 700)
    page.show()
    app.processEvents()
    texts = " ".join(w.text() for w in page.findChildren(QLabel) if w.text())
    assert "不要填具体数字" in texts
    assert "固定内容" in texts


def test_page_names_the_right_block(app):
    """要用的是「按文字找输入框并输入」这块。"""
    from studio.page_help import HelpPage

    page = HelpPage()
    page.resize(900, 700)
    page.show()
    app.processEvents()
    texts = " ".join(w.text() for w in page.findChildren(QLabel) if w.text())
    assert "按文字找输入框并输入" in texts


def test_page_mentions_order_matters(app):
    """验证码只能走到那一步才取，顺序错了会卡在等码上。"""
    from studio.page_help import HelpPage

    page = HelpPage()
    page.resize(900, 700)
    page.show()
    app.processEvents()
    texts = " ".join(w.text() for w in page.findChildren(QLabel) if w.text())
    assert "顺序很重要" in texts


def test_input_value_has_its_own_field(app):
    """验证码要填在「本次要输入的内容」，这一格必须存在。

    历史上 studio 的 OVERRIDABLE_BY_ACTION 里根本没有 input / input_by_ocr，
    导致这格完全没暴露。用户只能绕道「调度器字段 → 作为要输入的内容」，
    而那是"取调度器下发的字段名"，填 {{code}} 引擎直接拒绝：
      dynamic.field 只能是小写字母数字下划线：'{{code}}'
    """
    from PySide6.QtWidgets import QFormLayout

    from studio.dialogs import FlowItemDialog
    from studio.model import Game
    from studio import presets

    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    dialog = FlowItemDialog(game, {"id": "i", "block": "input_by_ocr"}, None)
    form = (dialog.findChild(QWidget, "StepPage1").layout() if dialog.findChild(QWidget, "StepPage1") is not None else dialog.findChild(QFormLayout))
    labels = [form.itemAt(i, QFormLayout.LabelRole).widget().text()
              for i in range(form.rowCount())
              if form.itemAt(i, QFormLayout.LabelRole)
              and form.itemAt(i, QFormLayout.LabelRole).widget()]
    assert any("本次要输入的内容" in t for t in labels), labels

    dialog.edit_ovr_value.setText("{{code}}")
    assert dialog.overrides_patch()["value"] == "{{code}}"


def test_value_override_reaches_engine_as_code_placeholder():
    agent_pc = Path(__file__).resolve().parents[2] / "vmharvest-agent-pc"
    if not (agent_pc / "vmharvest_agent_pc").is_dir():
        pytest.skip(f"找不到 {agent_pc}")
    sys.path.insert(0, str(agent_pc))
    from vmharvest_agent_pc.inputspec import is_code_placeholder
    from vmharvest import blocks, rules

    body = [rules.Step.parse({"name": "输入内容", "action": "input",
                              "text": "替换成要输的内容"}, "t")]
    blocks._apply_overrides(body, {"value": "{{code}}"}, "t.o", "blk")
    assert body[0].text == "{{code}}"
    assert is_code_placeholder(body[0].text), "引擎要认得出这是取码"


def test_code_as_dynamic_field_is_rejected():
    """{{code}} 当调度器字段名必须被拒——它是取码标记，不是字段名。"""
    from vmharvest import blocks

    with pytest.raises(blocks.RuleError):
        blocks.check_dynamic({"field": "{{code}}", "target": "value"}, "t")


def test_code_hint_keywords_match_engine():
    """说明页写的关键词必须和引擎真认得的一致。

    自己把 agent-pc 加到 sys.path，不靠 PYTHONPATH——否则这条会静默
    skip 掉（skip 掉的测试等于没测）。
    """
    agent_pc = Path(__file__).resolve().parents[2] / "vmharvest-agent-pc"
    if not (agent_pc / "vmharvest_agent_pc").is_dir():
        pytest.skip(f"找不到 {agent_pc}")
    sys.path.insert(0, str(agent_pc))
    from vmharvest_agent_pc.inputspec import is_code_placeholder

    for value in ("{{code}}", "验证码", "校验码", "动态码"):
        assert is_code_placeholder(value), value
    # 反过来：裸数字不该被当成取码
    assert not is_code_placeholder("123456")
