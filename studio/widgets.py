"""通用小部件：卡片、徽章、空状态、可编辑页头、日志面板等。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QWheelEvent
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSizePolicy, QSpinBox,
                               QStyle, QStyleOptionButton, QTextEdit, QToolButton, QVBoxLayout, QWidget)

from . import themes


class ToggleSwitch(QCheckBox):
    """Native checkbox interaction with a sliding switch indicator."""

    def __init__(self, text, parent=None):
        super().__init__(text, parent)
        self.setObjectName("ToggleSwitch")

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        track = self.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, self)
        margin = max(2, track.height() // 6)
        size = track.height() - 2 * margin
        x = track.right() - margin - size + 1 if self.isChecked() else track.left() + margin
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.palette().windowText())
        painter.drawEllipse(x, track.top() + margin, size, size)


# ---------------------------------------------------------------------------
# 防滚动误触的下拉框 / 数字框
# ---------------------------------------------------------------------------
class _SpinWheelGuard:
    """数字框在悬停片刻或键盘操作后才接收滚轮。"""

    #: 鼠标停留多久算"停在这里"（毫秒）
    ARM_DELAY_MS = 400
    #: 是否已激活（可以吃滚轮）
    _wheel_armed = False

    def _init_wheel_guard(self) -> None:
        self._wheel_armed = False
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(self.ARM_DELAY_MS)
        self._hover_timer.timeout.connect(self._arm_wheel)
        self.setFocusPolicy(Qt.StrongFocus)

    def _arm_wheel(self) -> None:
        self._wheel_armed = True

    def enterEvent(self, event) -> None:  # noqa: N802
        # 鼠标进入就起计时：停留够久才允许滚轮改值
        self._hover_timer.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_timer.stop()
        self._wheel_armed = False
        super().leaveEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if not self._wheel_armed:
            # 没停留够：把事件抛上去，让外层滚动条滚页面
            event.ignore()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # 键盘操作也算明确交互，放开滚轮
        self._wheel_armed = True
        super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: N802
        # 失焦后重新上锁：下次滚动页面仍然安全
        self._wheel_armed = False
        self._hover_timer.stop()
        super().focusOutEvent(event)


class SafeComboBox(QComboBox):
    """收起时让页面接收滚轮，展开后的列表自行处理滚动。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        event.ignore()


class SafeSpinBox(_SpinWheelGuard, QSpinBox):
    """滚轮不会误改数字的整数框。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_wheel_guard()


class SafeDoubleSpinBox(_SpinWheelGuard, QDoubleSpinBox):
    """滚轮不会误改数字的小数框。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._init_wheel_guard()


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


def _recycle_bin(parent) -> QWidget | None:
    """拿到（或新建）``parent`` 下面的一个隐藏容器，专门中转待回收的控件。

    同一个父对象共用一个容器，标记属性避免重复创建。容器本身不可见、
    不占布局，等 ``deleteLater`` 的控件被回收后它就是空的，开销可以忽略。
    """
    if parent is None:
        return None
    bin_ = getattr(parent, "_studio_recycle_bin", None)
    try:
        if bin_ is not None and bin_.parent() is parent:
            return bin_
    except RuntimeError:          # C++ 对象已被销毁
        bin_ = None
    bin_ = QWidget(parent)
    bin_.setObjectName("RecycleBin")
    bin_.hide()
    bin_.setAttribute(Qt.WA_DontShowOnScreen, True)
    parent._studio_recycle_bin = bin_
    return bin_


def sip_delete(widget) -> None:
    """立刻销毁一个 Qt 控件（不等事件循环）。

    ``deleteLater()`` 只是往事件队列投递一个 DeferredDelete，**没有事件循环
    就不会执行**。反复重建界面时（同一轮里连续重建两次）旧控件会一直挂着，
    父对象的子对象列表越来越长，``findChildren`` 还会把它们找出来。

    PySide6 6.x 暴露的是 ``shiboken6.delete``（老版本叫 ``PySide6.sip``），
    两个都试；都拿不到就什么都不做，让调用方退回 ``deleteLater`` 的老行为
    ——不能让"立刻回收"变成一个可能抛异常的必需步骤。
    """
    for module_name in ("shiboken6", "PySide6.sip"):
        try:
            module = __import__(module_name, fromlist=["delete"])
        except ImportError:
            continue
        remover = getattr(module, "delete", None)
        if remover is not None:
            remover(widget)
            return


def clear_layout(layout) -> None:
    """清空一个布局里所有控件，并且**保证它们真的会被回收**。

    为什么需要这个函数
    ------------------
    常见写法是 ``widget.setParent(None); widget.deleteLater()``。这在 Windows
    上会留下泄漏：``setParent(None)`` 把控件从父树摘下来，它就变成了一个
    顶层窗口（还会拿到原生窗口句柄），而 ``deleteLater()`` 只是往事件队列
    投递一个 DeferredDelete——反复重建界面时这些事件会排队堆积，那些控件
    就一直挂在 ``QApplication.topLevelWidgets()`` 里释放不掉。

    实测：反复切流程时每次重建泄漏 5 MB（38 张卡片全部变成游离顶层窗口），
    编辑几十次就吃掉 1 GB，界面随之卡死。正确做法是**保留父子关系**，
    只隐藏 + deleteLater，让 Qt 走正常的父对象回收路径。

    子布局里的控件也一并处理（递归）。
    """
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.hide()
            # 关键一步：把它挪到一个**一次性的隐藏容器**下面再 deleteLater。
            #
            # 为什么不能只是 hide()：控件虽然不显示，却仍然挂在原来的父对象
            # 子对象树里，findChildren() 照样找得到。界面上"看起来清空了"，
            # 实际上每次重建都在往父对象上堆一份——重复校验/反复切流程时
            # 会越积越多，读到的还可能是上一轮留下的那个。
            #
            # 为什么不能 setParent(None)：那会把控件变成顶层窗口（拿到原生
            # 句柄），Windows 上就是实打实的泄漏。所以给它一个隐藏的、
            # 同样会被回收的中间父对象。
            recycle = _recycle_bin(widget.parentWidget())
            if recycle is not None:
                widget.setParent(recycle)
            # deleteLater 要等事件循环才会真的回收；没跑事件循环时（单元测试、
            # 或者同一轮里连续重建两次）它们会一直挂在父对象上。
            # 已经有中转容器兜着，直接 delete 也是安全的。
            widget.deleteLater()
            try:
                sip_delete(widget)
            except Exception:      # noqa: BLE001 —— 拿不到 sip 就退回 deleteLater
                pass
            continue
        child = item.layout()
        if child is not None:
            clear_layout(child)
            child.deleteLater()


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


# ---------------------------------------------------------------------------
# 图标按钮：图形自己画，不依赖字体
# ---------------------------------------------------------------------------
class IconButton(QToolButton):
    """小方块图标按钮，图标是**画出来的**，不是字体字符。

    为什么要自己画：按钮上写 ``×`` 这类字符，字体里缺那个字形时就显示成
    空白方块——用户看到的是"删除按钮没有图标"，而且换个字体又可能变样。
    自己画线就没有这个问题，各处风格也统一。

    支持的图标：``close``（×）、``check``（✓）、``up``（↑）、``down``（↓）、
    ``trash``（垃圾桶）。
    """

    def __init__(self, icon: str, tip: str = "", size: int = 22,
                 danger: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = icon
        self._danger = danger
        self._hover = False
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        if tip:
            self.setToolTip(tip)
        self.setAttribute(Qt.WA_Hover, True)

    def set_icon(self, icon: str) -> None:
        if icon != self._icon:
            self._icon = icon
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect()
        # 底色：悬停时提亮
        base = QColor("#EF4444" if self._danger else "#FFFFFF")
        alpha = 0.22 if self._hover else 0.06
        base.setAlphaF(alpha)
        painter.setPen(Qt.NoPen)
        painter.setBrush(base)
        painter.drawRoundedRect(rect, 6, 6)

        color = QColor("#FFFFFF" if self._hover else "#B9C4D8")
        if self._danger and self._hover:
            color = QColor("#FF6B6B")
        pen = QPen(color)
        pen.setWidthF(1.7)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        # 图标画在中间，四周留 7px
        box = rect.adjusted(7, 7, -7, -7)
        x1, y1 = box.left(), box.top()
        x2, y2 = box.right(), box.bottom()
        cx, cy = box.center().x(), box.center().y()

        if self._icon == "close":
            painter.drawLine(x1, y1, x2, y2)
            painter.drawLine(x2, y1, x1, y2)
        elif self._icon == "check":
            path = QPainterPath()
            path.moveTo(x1, cy)
            path.lineTo(cx - 1, y2)
            path.lineTo(x2, y1)
            painter.drawPath(path)
        elif self._icon == "up":
            painter.drawLine(cx, y2, cx, y1)
            painter.drawLine(x1, y1 + 3, cx, y1)
            painter.drawLine(x2, y1 + 3, cx, y1)
        elif self._icon == "down":
            painter.drawLine(cx, y1, cx, y2)
            painter.drawLine(x1, y2 - 3, cx, y2)
            painter.drawLine(x2, y2 - 3, cx, y2)
        elif self._icon == "trash":
            painter.drawLine(x1, y1, x2, y1)              # 盖子
            painter.drawLine(cx - 2, y1, cx - 2, y1 - 3)  # 提手
            painter.drawLine(cx + 2, y1, cx + 2, y1 - 3)
            painter.drawLine(cx - 2, y1 - 3, cx + 2, y1 - 3)
            body = box.adjusted(1, 4, -1, 0)
            painter.drawRoundedRect(body, 1.5, 1.5)
            painter.drawLine(cx - 2, body.top() + 3, cx - 2, body.bottom() - 3)
            painter.drawLine(cx + 2, body.top() + 3, cx + 2, body.bottom() - 3)
        painter.end()
