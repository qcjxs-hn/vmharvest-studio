"""标定对话框的界面行为测试（offscreen，不弹真窗口）。"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.calibration import Affine, Anchor  # noqa: E402

OLD = (1370, 771)
NEW = (1280, 720)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _dialog(anchors, on_pick=None):
    from studio.calib_dialog import CalibrationDialog
    from studio.model import Game

    game = Game(key="t", name="测试游戏")
    return CalibrationDialog(game, OLD, NEW, anchors, on_pick or (lambda t: None))


def test_no_anchors_explains_what_is_needed(app):
    dialog = _dialog([])
    text = dialog.result.toPlainText()
    assert "至少 2 个锚点" in text
    assert not dialog.btn_ok.isEnabled(), "没有锚点不能拿去换算"
    dialog.deleteLater()


def test_two_anchors_can_judge_translation(app):
    anchors = [Anchor("设置", 1243, 280, 1330, 300),
               Anchor("邮件", 1160, 112, 1240, 120)]
    dialog = _dialog(anchors)
    text = dialog.result.toPlainText()
    assert "纯比例" in text
    assert dialog.chosen is not None
    dialog.deleteLater()


def test_uniform_shift_is_reported_as_translation(app):
    """整排同向同量偏 → 对话框要说出"整体平移"，并给出统一的位移。"""
    anchors = []
    for i, (x, y) in enumerate([(120, 120), (1330, 300), (300, 620), (900, 150)]):
        anchors.append(Anchor(f"b{i}", round(x * NEW[0] / OLD[0]) + 8,
                              round(y * NEW[1] / OLD[1]) - 3, x, y))
    dialog = _dialog(anchors)
    text = dialog.result.toPlainText()
    assert "整体平移" in text
    name, model = dialog.chosen
    assert name == "translation"
    assert abs(model.c - 8) <= 1.5 and abs(model.f + 3) <= 1.5
    assert dialog.btn_ok.isEnabled()
    dialog.deleteLater()


def test_rogue_button_blocks_apply(app):
    """有个按钮自己跑了 → 提示单独识别，且不鼓励整体应用。"""
    anchors = []
    for i, (x, y) in enumerate([(120, 120), (1330, 300), (300, 620), (900, 150)]):
        nx = round(x * NEW[0] / OLD[0])
        ny = round(y * NEW[1] / OLD[1])
        if i == 1:
            nx += 140
            ny += 90
        anchors.append(Anchor(f"b{i}", nx, ny, x, y))
    dialog = _dialog(anchors)
    text = dialog.result.toPlainText()
    assert "自己动" in text
    assert "单独" in text
    dialog.deleteLater()


def test_offsets_listed_per_anchor(app):
    """每个锚点的偏差要逐条列出来，方便对上号。"""
    anchors = [Anchor("设置", 1243, 280, 1330, 300),
               Anchor("邮件", 1160, 112, 1240, 120)]
    dialog = _dialog(anchors)
    text = dialog.result.toPlainText()
    assert "设置" in text and "邮件" in text
    assert "比例公式下偏" in text
    dialog.deleteLater()


def test_accepted_model_is_a_transform(app):
    anchors = [Anchor(f"b{i}", round(x * NEW[0] / OLD[0]), round(y * NEW[1] / OLD[1]), x, y)
               for i, (x, y) in enumerate([(120, 120), (1330, 300), (300, 620)])]
    dialog = _dialog(anchors)
    model = dialog.accepted_model()
    assert isinstance(model, Affine)
    nx, ny = model.apply_int(1330, 300, *NEW)
    assert nx == round(1330 * NEW[0] / OLD[0])
    dialog.deleteLater()
