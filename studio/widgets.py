"""通用小部件：卡片、徽章、空状态、可编辑页头、日志面板等。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QSizePolicy, QTextEdit, QVBoxLayout, QWidget)

from . import themes


class Card(QFrame):
    """圆角卡片容器，自带标题行。"""

    def __init__(self, title: str = "", subtitle: str = "", parent: QWidget | None = None,
                 accent: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._accent = accent
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(18, 16, 18, 16)
        self.body.setSpacing(12)
        self.header = QHBoxLayout()
        self.header.setSpacing(10)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("CardTitle")
        self.sub_label = QLabel(subtitle)
        self.sub_label.setObjectName("CardSub")
        title_row = QVBoxLayout()
        title_row.setSpacing(2)
        title_row.addWidget(self.title_label)
        if subtitle:
            title_row.addWidget(self.sub_label)
        self.header.addLayout(title_row)
        self.header.addStretch(1)
        if title:
            self.body.addLayout(self.header)

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.body.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout, stretch: int = 0) -> None:
        self.body.addLayout(layout, stretch)

    def add_action(self, widget: QWidget) -> None:
        self.header.addWidget(widget)

    def set_accent(self, color: str) -> None:
        self._accent = color

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self._accent:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self._accent))
        painter.drawRoundedRect(0, 16, 3, self.height() - 32, 1.5, 1.5)
        painter.end()


class StatTile(QFrame):
    """指标卡：大数字 + 说明 + 可选渐变进度。"""

    def __init__(self, label: str, value: str, hint: str = "", color: str = "#7B61FF",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._color = color
        self._ratio = 0.0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)
        self.value_label = QLabel(value)
        font = QFont()
        font.setPixelSize(26)
        font.setBold(True)
        self.value_label.setFont(font)
        self.label = QLabel(label)
        self.label.setObjectName("Muted")
        self.hint = QLabel(hint)
        self.hint.setObjectName("Dim")
        layout.addWidget(self.value_label)
        layout.addWidget(self.label)
        layout.addWidget(self.hint)
        layout.addStretch(1)

    def set_value(self, value: str, hint: str = "") -> None:
        self.value_label.setText(value)
        if hint:
            self.hint.setText(hint)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawRoundedRect(1, 14, 3, rect.height() - 28, 1.5, 1.5)
        painter.end()


class Pill(QLabel):
    """状态小胶囊。"""

    def __init__(self, text: str = "", color: str = "#22C55E", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Pill")
        self.set_color(color)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

    def set_color(self, color: str) -> None:
        c = QColor(color)
        self.setStyleSheet(
            f"#Pill{{background: rgba({c.red()},{c.green()},{c.blue()},0.16);"
            f" color: {color}; border: 1px solid rgba({c.red()},{c.green()},{c.blue()},0.45);"
            f" border-radius: 10px; padding: 2px 9px; font-size: 11px; font-weight: 600;}}")


class EmptyState(QWidget):
    """空状态提示。"""

    def __init__(self, title: str, hint: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 36, 24, 36)
        layout.setSpacing(8)
        label = QLabel(title)
        font = QFont()
        font.setPixelSize(14)
        font.setBold(True)
        label.setFont(font)
        label.setAlignment(Qt.AlignCenter)
        layout.addWidget(label)
        if hint:
            sub = QLabel(hint)
            sub.setObjectName("Muted")
            sub.setAlignment(Qt.AlignCenter)
            sub.setWordWrap(True)
            layout.addWidget(sub)


class LogView(QTextEdit):
    """只读日志，带级别着色。"""

    MAX_LINES = 800

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("LogView")
        self.setReadOnly(True)
        self.setLineWrapMode(QTextEdit.NoWrap)
        self.document().setMaximumBlockCount(self.MAX_LINES)

    def log(self, message: str, level: str = "info") -> None:
        color = {"ok": "#22C55E", "error": "#EF4444", "warn": "#F59E0B",
                 "dim": "#5D6B85"}.get(level, "#8B9AB5")
        from html import escape
        self.append(f'<span style="color:{color}">{escape(message)}</span>')
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())


class PageHeader(QWidget):
    """页头：标题 + 副标题 + 右侧操作区。"""

    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.title = QLabel(title)
        self.title.setObjectName("PageTitle")
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("PageSub")
        left = QVBoxLayout()
        left.setSpacing(3)
        left.addWidget(self.title)
        if subtitle:
            left.addWidget(self.subtitle)
        layout.addLayout(left)
        layout.addStretch(1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(8)
        layout.addLayout(self.actions)

    def add(self, widget: QWidget) -> QWidget:
        self.actions.addWidget(widget)
        return widget


class InlineEdit(QLabel):
    """点一下就变输入框的标题。"""

    edited = Signal(str)

    def __init__(self, text: str = "", placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._placeholder = placeholder
        self.setCursor(Qt.IBeamCursor)
        self.setToolTip("点击编辑")

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        from PySide6.QtWidgets import QInputDialog
        value, ok = QInputDialog.getText(self, "编辑", self._placeholder or "名称", text=self.text())
        if ok and value.strip():
            self.setText(value.strip())
            self.edited.emit(value.strip())


class Separator(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Separator")
        self.setFixedHeight(1)


def hbox(*widgets, spacing: int = 8, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QHBoxLayout:
    layout = QHBoxLayout()
    layout.setSpacing(spacing)
    layout.setContentsMargins(*margins)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        elif isinstance(widget, QWidget):
            layout.addWidget(widget)
        else:
            layout.addLayout(widget)
    return layout


class Dot(QWidget):
    """状态小圆点。"""

    def __init__(self, color: str = "#22C55E", size: int = 8, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self.setFixedSize(size, size)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        glow = QColor(self._color)
        glow.setAlpha(60)
        painter.setBrush(glow)
        painter.drawEllipse(self.rect())
        painter.setBrush(self._color)
        painter.drawEllipse(self.rect().adjusted(2, 2, -2, -2))
        painter.end()
