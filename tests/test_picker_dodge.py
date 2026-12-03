"""拾取框的「取消」按钮和提示条要躲开鼠标。

用户报过：游戏窗口右上角那个关闭叉被「取消 (Esc)」压住，点不到——
点下去命中的是取消按钮，不是游戏的叉。

改法：鼠标靠近就挪走。取消按钮走对角（右上 ⇄ 左下），提示条挪到底部。
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication

from studio import picker


class _Origin:
    def x(self):
        return 0

    def y(self):
        return 0


class _Capture:
    origin = _Origin()
    shot_width = 1280
    shot_height = 720

    def describe_mismatch(self) -> str:
        return ""


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def overlay(app):
    return picker.RegionPicker(_Capture(), point_mode=True)


MARGIN = 12


def test_cancel_starts_top_right(overlay):
    btn = overlay.btn_cancel
    assert btn.pos().x() == overlay.width() - btn.width() - MARGIN
    assert btn.pos().y() == MARGIN


def test_cancel_dodges_to_bottom_left(overlay):
    """鼠标压到右上角 → 挪到**对角**左下角（不是右下，右侧常是竖排菜单）。"""
    btn = overlay.btn_cancel
    overlay._dodge_cancel_button(QPoint(overlay.width() - 24, MARGIN + 8))
    assert btn.pos().x() == MARGIN
    assert btn.pos().y() == overlay.height() - btn.height() - MARGIN


def test_cancel_returns_home(overlay):
    btn = overlay.btn_cancel
    overlay._dodge_cancel_button(QPoint(overlay.width() - 24, MARGIN + 8))
    overlay._dodge_cancel_button(QPoint(400, 400))
    assert btn.pos().x() == overlay.width() - btn.width() - MARGIN
    assert btn.pos().y() == MARGIN


def test_cancel_does_not_cover_cursor_after_dodge(overlay):
    """核心保证：挪走之后按钮**不再盖住**鼠标那一点。"""
    btn = overlay.btn_cancel
    cursor = QPoint(overlay.width() - 24, MARGIN + 8)
    overlay._dodge_cancel_button(cursor)
    assert not btn.geometry().contains(cursor)


def test_hint_dodges_to_bottom(overlay):
    hint = overlay.hint
    overlay._dodge_hint(QPoint(MARGIN + 10, MARGIN + 10))
    assert hint.pos().x() == MARGIN
    assert hint.pos().y() == overlay.height() - hint.height() - MARGIN


def test_hint_returns_home(overlay):
    hint = overlay.hint
    overlay._dodge_hint(QPoint(MARGIN + 10, MARGIN + 10))
    overlay._dodge_hint(QPoint(600, 400))
    assert hint.pos() == QPoint(MARGIN, MARGIN)


def test_hint_does_not_cover_cursor_after_dodge(overlay):
    hint = overlay.hint
    cursor = QPoint(MARGIN + 10, MARGIN + 10)
    overlay._dodge_hint(cursor)
    assert not hint.geometry().contains(cursor)


def test_dodge_is_idempotent(overlay):
    """反复在同一处移动不该抖动，也不该改尺寸。"""
    btn = overlay.btn_cancel
    size = btn.size()
    for _ in range(5):
        overlay._dodge_cancel_button(QPoint(overlay.width() - 24, MARGIN + 8))
    assert btn.size() == size
    pos = btn.pos()
    overlay._dodge_cancel_button(QPoint(overlay.width() - 24, MARGIN + 8))
    assert btn.pos() == pos
