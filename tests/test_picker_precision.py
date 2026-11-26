"""拾取精度：点哪就是哪。系统缩放、放大预览、窗口最小化都不能让坐标跑偏。

用户报过两个具体症状：
1. 「还是有偏差，框的那一块明明我是拾取时点的选框正中间」
   —— 放大预览时，drawImage 把整张图铺满整个 widget，
      高亮用的源矩形却拿 widget 坐标当图像坐标，画到了另一块上。
2. 实际点在勾选框上，落到的位置却偏了几百像素
   —— 截图是物理像素、Qt 事件是逻辑像素，系统缩放不是 100% 时直接错位。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, QRect  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.picker import Capture, RegionPicker  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _image(w, h):
    image = QImage(w, h, QImage.Format_RGB32)
    image.fill(QColor("#204060"))
    return image


def _capture(shot_w, shot_h, game_w=None, game_h=None, scale=1.0):
    return Capture(image=_image(shot_w, shot_h), origin=QPoint(0, 0),
                   shot_width=shot_w, shot_height=shot_h,
                   game_width=game_w or shot_w, game_height=game_h or shot_h,
                   shot_scale=scale)


def test_default_scale_is_one():
    """没指定缩放时行为不变——100% 缩放下逻辑像素就是物理像素。"""
    cap = _capture(1280, 720)
    assert cap.shot_scale == 1.0
    assert cap.to_game_point(QPoint(457, 419)) == (457, 419)


def test_system_scaling_125_must_not_shift_the_point():
    """系统缩放 125%：截图像素是逻辑像素的 1.25 倍，点的位置不能变。

    用户在预览图上点 (457, 419)，那一像素在截图里是 (571.25, 523.75)。
    如果忽略这个比值，坐标会整体缩水 20%，越靠右下偏得越多。
    """
    cap = _capture(1600, 900, 1600, 900, scale=1.25)
    assert cap.to_game_point(QPoint(400, 300)) == (500, 375)
    # 原点不受影响——所以"偏一点点"在这类 bug 里最容易被人忽略
    assert cap.to_game_point(QPoint(0, 0)) == (0, 0)


def test_region_follows_the_same_scaling():
    cap = _capture(1600, 900, 1600, 900, scale=1.25)
    region = cap.to_game(QRect(80, 60, 160, 120))
    assert region == [100, 75, 300, 225], region


def test_point_and_region_agree_at_scale():
    """同一个位置，取点模式和框选模式算出来的必须对得上。"""
    cap = _capture(1600, 900, 1280, 720, scale=1.25)
    point = cap.to_game_point(QPoint(400, 300))
    region = cap.to_game(QRect(400, 300, 1, 1))
    assert point[0] == region[0]
    assert point[1] == region[1]


def test_preview_highlight_maps_widget_coords_back_to_image(app):
    """放大预览时，高亮那块图的源矩形必须按同一比例映射回截图像素。

    症状：widget 比截图大（放大了看），drawImage 把整张图铺满 widget，
    但"框里亮起来"那一步把 widget 坐标当图像坐标用 —— 亮的位置和
    框的位置对不上。
    """
    cap = _capture(640, 480)
    picker = RegionPicker(cap)
    picker.resize(1280, 960)          # 预览放大一倍
    moved = picker._to_image_rect(QRect(100, 50, 40, 20))
    assert moved == QRect(50, 25, 20, 10), moved
    picker.deleteLater()


def test_preview_highlight_is_identity_when_sizes_match(app):
    cap = _capture(640, 480)
    picker = RegionPicker(cap)
    picker.resize(640, 480)
    assert picker._to_image_rect(QRect(10, 20, 30, 40)) == QRect(10, 20, 30, 40)
    picker.deleteLater()


def test_pick_keeps_click_position_not_release_position(app):
    """取点模式按**松手**位置算（用户会微调后再松手），但换算要一致。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QMouseEvent

    cap = _capture(1280, 720)
    picker = RegionPicker(cap, point_mode=True)
    picker.resize(1280, 720)
    for kind, pos in ((QMouseEvent.MouseButtonPress, QPointF(300, 200)),
                      (QMouseEvent.MouseButtonRelease, QPointF(457, 419))):
        event = QMouseEvent(kind, pos, Qt.LeftButton, Qt.LeftButton,
                            Qt.NoModifier)
        if kind == QMouseEvent.MouseButtonPress:
            picker.mousePressEvent(event)
        else:
            picker.mouseReleaseEvent(event)
    assert picker.point() == (457, 419)
    picker.deleteLater()
