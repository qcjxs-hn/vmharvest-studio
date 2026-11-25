"""模型选择测试：偏差形态 → 自动选比例 / 平移 / 仿射 / 逐点识别。

这些测试就是在回答"怎么判断该用哪种算法"：
量到偏差，看形态，自动挑，并用**没参与拟合**的锚点比最大误差。
"""

from __future__ import annotations

import math

import pytest

from studio.calibration import (
    MODEL_LABELS,
    Anchor,
    choose_model,
    diagnose,
    report,
    translation_model,
)

OLD = (1370, 771)
NEW = (1280, 720)


def make(offsets, a=1.0, b=0.0, noise=0):
    """按偏差形态造锚点。

    ``offsets`` 是统一的 (dx, dy) 或每点的 (dx, dy)。
    新位置 = 旧位置**按比例缩放后**再加偏差——比例缩放是"零假设"，
    偏差才是我们要诊断的信号（不要把它算成算子的输入）。
    """
    pts = [(120, 120), (1330, 300), (1240, 690), (300, 400),
           (700, 650), (150, 620), (1250, 110)]
    sx, sy = NEW[0] / OLD[0], NEW[1] / OLD[1]
    anchors = []
    for i, (x, y) in enumerate(pts):
        dx, dy = offsets if isinstance(offsets, tuple) else offsets[i]
        nx = round(x * sx * a + b + dx + (noise if i % 2 else 0))
        ny = round(y * sy * a + b + dy)
        anchors.append(Anchor(f"btn{i}", nx, ny, x, y))
    return anchors


def test_no_offset_keeps_proportional():
    """偏差都在 1px 内 → 比例公式就够，不做过拟合。"""
    anchors = [Anchor(f"p{i}", round(x * NEW[0] / OLD[0]),
                      round(y * NEW[1] / OLD[1]), x, y)
               for i, (x, y) in enumerate([(100, 100), (600, 300), (1200, 600),
                                           (300, 700), (900, 150)])]
    diag = diagnose(anchors, OLD, NEW)
    assert diag.kind == "negligible"
    name, _model, _ranked, _ = choose_model(anchors, OLD, NEW)
    assert name == "proportional"


def test_uniform_shift_is_recognised():
    """所有点同向同量偏 → 诊断成"整体平移"，并选出平移模型。"""
    anchors = make((8, -3))
    diag = diagnose(anchors, OLD, NEW)
    assert diag.kind == "translation", diag.describe()
    name, model, ranked, _ = choose_model(anchors, OLD, NEW)
    assert name == "translation"
    assert model.c == pytest.approx(8, abs=1.5)
    assert model.f == pytest.approx(-3, abs=1.5)
    # 留出的验证点误差要小于比例公式
    prop = next(r for r in ranked if r.model == "proportional")
    picked = next(r for r in ranked if r.model == "translation")
    assert picked.max_error <= prop.max_error


def test_gradient_is_recognised():
    """偏差随位置变大 → 诊断成梯度，仿射胜出。"""
    pts = [(120, 120, 0, 0), (1330, 300, 40, 10), (1240, 690, 36, 25),
           (300, 400, 8, 12), (700, 650, 20, 24), (150, 620, 4, 22)]
    anchors = [Anchor(f"g{i}", round(x * 0.9 + dx), round(y * 0.9 + dy), x, y)
               for i, (x, y, dx, dy) in enumerate(pts)]
    diag = diagnose(anchors, OLD, NEW)
    assert diag.kind in ("gradient", "outlier"), diag.describe()
    name, model, ranked, _ = choose_model(anchors, OLD, NEW)
    # 形态是"整块缩放"，仿射或平移都该明显好于纯比例
    assert name in ("affine", "translation")
    prop = next(r for r in ranked if r.model == "proportional")
    picked = next(r for r in ranked if r.model == name)
    assert picked.score() <= prop.score()


def test_single_rogue_button_is_flagged():
    """只有个别按钮乱跑 → 不许整体换算，给出单独识别的建议。"""
    anchors = make((0, 0))
    anchors[2] = Anchor(anchors[2].text, anchors[2].new_x + 120,
                        anchors[2].new_y + 90, anchors[2].old_x, anchors[2].old_y)
    diag = diagnose(anchors, OLD, NEW)
    assert diag.kind == "outlier", diag.describe()
    name, model, _ranked, diag2 = choose_model(anchors, OLD, NEW)
    assert name == "proportional", "有离群点就别整体换算"
    assert "单独识别" in (diag2.detail + model.note) or "自己动" in diag2.detail


def test_report_mentions_every_candidate():
    """报告要说清诊断、每个候选的误差、最后选谁。"""
    text = report(make((8, -3)), OLD, NEW)
    for label in (MODEL_LABELS["proportional"], MODEL_LABELS["translation"]):
        assert label in text
    assert "最终" in text


def test_validation_set_is_not_the_fit_set():
    """验证点必须真正留出来——不能让拟合点自己给自己打分。"""
    anchors = make((8, -3))
    _name, model, ranked, _ = choose_model(anchors, OLD, NEW)
    used = [r for r in ranked if r.model == "translation"][0]
    assert used.validation_count > 0
    assert used.validation_count < len(anchors)


def test_translation_uses_median_not_mean():
    """一个离群点不该把平移量带歪——所以取中位数。"""
    dx, dy = translation_model([(8, -3), (9, -3), (7, -4), (200, 300)])
    assert dx == pytest.approx(8.5, abs=1.0)
    assert dy == pytest.approx(-3.0, abs=1.0)


def test_scores_sort_by_max_error():
    """排序按**最大**误差，一个偏远按钮不能被平均掉。"""
    anchors = make((8, -3))
    _name, _model, ranked, _ = choose_model(anchors, OLD, NEW)
    scores = [r.score() for r in ranked]
    assert scores == sorted(scores)
    for item in ranked:
        assert item.max_error + 1e-9 >= item.mean_error
