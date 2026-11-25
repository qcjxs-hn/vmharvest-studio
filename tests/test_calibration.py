"""标定模块的行为测试：比例、仿射拟合、退化兜底、残差验证。"""

from __future__ import annotations

import math

import pytest

from studio.calibration import (
    MIN_AFFINE_ANCHORS,
    RESIDUAL_WARN_PX,
    Affine,
    Anchor,
    calibrate,
    convert_value,
    solve_affine,
)

OLD = (1370, 771)
NEW = (1280, 720)


def test_proportional_matches_game_rescale():
    """没有锚点 / 锚点不够 → 纯比例，和 Game.rescale 的算法一致。"""
    model = calibrate([], OLD, NEW)
    assert model.solved_with == 0
    assert model.apply(1330, 300) == pytest.approx(
        (1330 * NEW[0] / OLD[0], 300 * NEW[1] / OLD[1]))
    assert model.apply_int(1330, 300, *NEW) == (1243, 280)


def test_two_anchors_are_not_enough():
    anchors = [Anchor("设置", 1243, 280, 1330, 300),
               Anchor("邮件", 1200, 100, 1285, 107)]
    model = calibrate(anchors, OLD, NEW)
    assert model.solved_with == 0, "两个点解不出 6 个未知数"
    assert "凑不出" in model.note


def test_three_anchors_recover_a_stretch():
    """三个不共线锚点能精确还原"等比拉伸铺满"这个变换。"""
    anchors = []
    for text, (ox, oy) in [("设置", (1330, 300)), ("邮件", (1240, 120)),
                           ("背包", (200, 600))]:
        nx = ox * NEW[0] / OLD[0]
        ny = oy * NEW[1] / OLD[1]
        anchors.append(Anchor(text, round(nx), round(ny), ox, oy))
    model = calibrate(anchors, OLD, NEW)
    assert model.solved_with == MIN_AFFINE_ANCHORS
    assert model.a == pytest.approx(NEW[0] / OLD[0], abs=1e-3)
    assert model.e == pytest.approx(NEW[1] / OLD[1], abs=1e-3)
    assert model.b == pytest.approx(0, abs=1e-3)
    assert model.d == pytest.approx(0, abs=1e-3)
    # 取整带来的残差不会超过 1px
    assert model.max_residual <= 1.0


def test_affine_recovers_shift_and_scale():
    """整块菜单一起缩放+平移：比例公式会偏，仿射能补回来。"""
    # a 取得离比例 (0.934/0.934) 远一点，否则"比例公式偏多少"这条看不出差别
    a, b = 0.88, 5.0
    old_pts = [(60, 60), (640, 360), (1220, 660), (300, 500)]
    anchors = [Anchor(f"p{i}", round(x * a + b), round(y * a + b), x, y)
               for i, (x, y) in enumerate(old_pts)]
    model = calibrate(anchors, OLD, NEW)
    assert model.solved_with == len(old_pts)
    assert model.a == pytest.approx(a, abs=1e-3)
    assert model.c == pytest.approx(b, abs=1.0)
    assert model.max_residual <= 1.0
    # 比例公式在这组数据上会偏几十像素，仿射不会
    prop = Affine.proportional(*OLD, *NEW)
    px, py = prop.apply(*old_pts[2])
    assert abs(px - (old_pts[2][0] * a + b)) > 20
    assert model.apply_int(*old_pts[2], *NEW) == (round(old_pts[2][0] * a + b),
                                                  round(old_pts[2][1] * a + b))


def test_residual_flags_individually_moved_button():
    """个别按钮自己挪了 → 残差会暴露出来，别整体换算。"""
    anchors = [
        Anchor("设置", 1243, 280, 1330, 300),
        Anchor("邮件", 1200, 100, 1285, 107),
        Anchor("背包", 190, 560, 200, 600),
    ]
    model = calibrate(anchors, OLD, NEW)
    assert model.is_usable()
    # 再塞一个完全不听话的
    anchors.append(Anchor("充值", 900, 600, 1330, 300))
    model = calibrate(anchors, OLD, NEW)
    assert not model.is_usable(), "个别按钮乱跑必须被残差抓到"
    assert model.max_residual > RESIDUAL_WARN_PX


def test_collinear_anchors_fall_back():
    """共线锚点解不出仿射，要退回纯比例并说明原因，不能崩。"""
    anchors = [Anchor("a", 500, 200, 500, 220),
               Anchor("b", 501, 400, 501, 440),
               Anchor("c", 502, 600, 502, 660)]
    model = calibrate(anchors, OLD, NEW)
    assert model.solved_with == 0
    assert "共线" in model.note or "竖线" in model.note


def test_solve_affine_returns_none_for_degenerate():
    assert solve_affine([(0, 0, 1, 1), (10, 10, 2, 2), (20, 20, 3, 3)]) is None


def test_convert_value_shapes():
    model = Affine.proportional(*OLD, *NEW)
    assert convert_value([1330, 300], model, *NEW) == [1243, 280]
    left, top, right, bottom = convert_value([100, 100, 300, 300], model, *NEW)
    assert 0 <= left < right <= NEW[0]
    assert 0 <= top < bottom <= NEW[1]
    # 空值原样返回
    assert convert_value(None, model, *NEW) is None


def test_convert_value_never_flips_rect():
    """缩得很小时区域不能翻转成 left>=right。"""
    tiny = Affine.proportional(*OLD, 100, 50)
    left, top, right, bottom = convert_value([990, 490, 1000, 500], tiny, 100, 50)
    assert left < right and top < bottom
    assert right <= 100 and bottom <= 50


def test_anchor_roundtrip():
    a = Anchor("设置", 1243, 280, 1330, 300)
    again = Anchor.from_dict(a.as_dict())
    assert (again.text, again.new_x, again.new_y) == ("设置", 1243, 280)
    assert (again.old_x, again.old_y) == (1330, 300)
    bare = Anchor.from_dict({"text": "x", "new_x": "12", "new_y": None})
    assert bare.new_x == 12 and bare.new_y == 0 and not bare.has_old


def test_describe_is_readable():
    anchors = [Anchor("设置", 1243, 280, 1330, 300),
               Anchor("邮件", 1160, 112, 1240, 120),
               Anchor("背包", 187, 560, 200, 600)]
    text = calibrate(anchors, OLD, NEW).describe()
    assert "锚点" in text and "偏差" in text
