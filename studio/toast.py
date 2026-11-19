"""操作反馈：右上角浮出的 Toast + 底部状态栏兜底。

为什么需要
----------
很多操作（拖入积木、切换默认流程、保存、删除…）原来要么完全没反馈，要么只写进
窗口最底下那行小字，用户点了按钮看不出发生了什么。

Toast 原则
----------
* 出现即明确：绿=成功、黄=提醒、红=失败、蓝=普通信息
* 不挡操作：从右上角淡入，停留 2.2~3.5 秒自动淡出，可点掉
* 同类消息合并刷新技术栈：连续拖 5 块积木不会叠 5 个框，只更新文字与计数
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QGraphicsOpacityEffect, QWidget

LEVEL_COLORS = {
    "ok": "#22C55E",
    "warn": "#F59E0B",
    "error": "#EF4444",
    "info": "#22D3EE",
}


class Toast(QWidget):
    """单个浮层提示。"""

    closed = Signal()

    WIDTH = 320
    HEIGHT = 46
    MARGIN = 18
    #: 顶栏高度：Toast 放在它下面，避免挡住「功能说明 / 保存」等按钮
    TOP_OFFSET = 68

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setCursor(Qt.PointingHandCursor)
        self._text = ""
        self._level = "info"
        self._count = 0
        #: 淡出结束的信号连接只建立一次（见 _start_fade_out）
        self._finish_connected = False
        #: 当前这一次动画是不是"淡出"（决定结束后要不要隐藏）
        self._fading_out = False
        self.hide()
        self.effect = QGraphicsOpacityEffect(self)
        self.effect.setOpacity(0.0)
        self.setGraphicsEffect(self.effect)
        self._fade = QPropertyAnimation(self.effect, b"opacity", self)
        self._fade.setDuration(160)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._start_fade_out)
        self.raise_()

    # ---------------------------------------------------------------
    def show_message(self, text: str, level: str = "info", duration_ms: int | None = None) -> None:
        same = (text == self._text and level == self._level)
        self._text = text
        self._level = level if level in LEVEL_COLORS else "info"
        self._count = self._count + 1 if same else 0
        self._relayout()
        self.show()
        self.raise_()
        self._fade.stop()
        self._fade.setStartValue(self.effect.opacity())
        self._fade.setEndValue(1.0)
        self._fade.start()
        if duration_ms is None:
            duration_ms = {"error": 4200, "warn": 3200}.get(self._level, 2200)
        self._hide_timer.start(duration_ms)

    def _relayout(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        width = min(self.WIDTH, max(220, parent.width() - 40))
        self.setGeometry(parent.width() - width - self.MARGIN, self.TOP_OFFSET,
                         width, self.HEIGHT)

    def _start_fade_out(self) -> None:
        self._fade.stop()
        self._fade.setStartValue(self.effect.opacity())
        self._fade.setEndValue(0.0)
        # 只连一次，用标志区分"淡出结束要不要隐藏"。原来每次淡出都
        # disconnect() + connect()，在还没有连接时 disconnect 会打
        # "Failed to disconnect (None)" 警告，纯噪音。
        if not self._finish_connected:
            self._fade.finished.connect(self._on_fade_finished)
            self._finish_connected = True
        self._fading_out = True
        self._fade.start()

    def _on_fade_finished(self) -> None:
        if not self._fading_out:
            return          # 这次是淡入结束，什么都不用做
        self._fading_out = False
        self._finish()

    def _finish(self) -> None:
        self.hide()
        self._text = ""
        self._count = 0
        self.closed.emit()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._hide_timer.stop()
        self._start_fade_out()

    # ---------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        color = QColor(LEVEL_COLORS.get(self._level, LEVEL_COLORS["info"]))
        rect = self.rect().adjusted(1, 1, -1, -1)

        painter.setBrush(QColor(22, 28, 42, 246))
        border = QColor(color)
        border.setAlpha(190)
        painter.setPen(QPen(border, 1.3))
        painter.drawRoundedRect(rect, 10, 10)

        # 左侧色条
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRect(1, 10, 3, self.height() - 20), 1.5, 1.5)

        # 状态点
        painter.setBrush(color)
        painter.drawEllipse(self.width() - 20, 9, 6, 6)

        font = QFont(painter.font())
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(color)
        label = {"ok": "成功", "warn": "注意", "error": "失败", "info": "提示"}[self._level]
        painter.drawText(QRect(16, 0, 44, self.height()), Qt.AlignVCenter, label)

        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor("#DCE4F2"))
        text = self._text if not self._count else f"{self._text}（×{self._count + 1}）"
        fm = painter.fontMetrics()
        available = self.width() - 16 - 48 - 26
        elided = fm.elidedText(text, Qt.ElideRight, available)
        painter.drawText(QRect(64, 0, available, self.height()),
                         Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.end()
