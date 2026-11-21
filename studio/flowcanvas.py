"""流程画布：积木卡片可以**拖拽换位置**、启用/禁用、双击编辑。

交互
----
* 拖卡片上下移动 → 改变执行顺序（松手立即写回数据并发出 ``changed``）
* 拖左侧「积木库」里的积木到画布 → 插入新的一步
* 拖到某张卡片的**上半 / 下半** → 插到它前面 / 后面（有高亮插入线）
* 卡片右侧按钮：上移、下移、启用/禁用、删除
* 双击卡片 → 打开该积木的步骤编辑
* Ctrl+滚轮缩放，单击空白取消选中

实现上不用 QGraphicsView（大量自绘卡片时重绘慢、拖拽状态难控），
而是用一个 ``QWidget`` 容器 + 绝对定位的卡片，尺寸变化时整体重排。
卡片高度固定，所以插入位置计算是纯算术，不会出现"拖到一半跳一下"。
"""

from __future__ import annotations

import copy

from PySide6.QtCore import (QEasingCurve, QEvent, QPoint, QPointF, QPropertyAnimation,
                            QRect, QRectF, QSize, Qt, QTimer, Signal)
from PySide6.QtGui import (QColor, QDrag, QFont, QFontMetrics, QLinearGradient,
                           QMouseEvent, QPainter, QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QScrollArea, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from . import themes
from .model import Block, Flow, Game, Step, new_id
from .themes import KIND_COLORS
from .widgets import clear_layout

MIME_BLOCK = "application/x-studio-block"
CARD_HEIGHT = 74
CARD_GAP = 12
INSERT_H = 3

#: 当前主题（表单调色用；由应用启动时通过 set_palette 写入）
_PALETTE: dict[str, str] = dict(themes.PALETTE)


def set_palette(palette: dict[str, str]) -> None:
    _PALETTE.clear()
    _PALETTE.update(palette)


def _ink() -> QColor:
    return QColor(_PALETTE.get("text", "#E8EEF9"))


def _ink_soft() -> QColor:
    color = QColor(_PALETTE.get("text", "#E8EEF9"))
    color.setAlpha(150)
    return color


def _surface() -> QColor:
    """卡片底色：深色主题用浅白 6%，浅色主题用黑色 5%。"""
    light = QColor(_PALETTE.get("bg", "#0B0F17")).lightness() > 128
    return QColor(0, 0, 0, 14) if light else QColor(255, 255, 255, 16)


def _kind_of(game: Game, block_key: str) -> str:
    """积木主力定位方式：决定卡片左边的色条。"""
    block = game.block_by_key(block_key)
    if block is not None:
        expect = block.expect
        if expect is not None:
            return expect.by
        for step in block.steps:
            if step.match is not None:
                return step.match.by
    return "press"


def _is_fragment(item: dict) -> bool:
    return item.get("kind") == "fragment" or str(item.get("block") or "").startswith("@")


def _fragment_name(item: dict) -> str:
    return str(item.get("block") or "").lstrip("@")


def _subtitle(game: Game, block_key: str) -> str:
    block = game.block_by_key(block_key)
    if block is None:
        return "未定义的积木"
    parts: list[str] = []
    if block.file:
        parts.append(f"产出 {block.file}")
    if block.use:
        parts.append(f"先执行 {block.use}")
    if block.steps:
        parts.append(f"{len(block.steps)} 步")
    return " · ".join(parts) or "（没有步骤）"


# ---------------------------------------------------------------------------
# 单张积木卡片
# ---------------------------------------------------------------------------
class BlockCard(QFrame):
    clicked = Signal(str)
    #: (item_id, mode)：mode = single / toggle（Ctrl）/ range（Shift）
    pressed = Signal(str, str)
    request_move = Signal(str, int)
    request_delete = Signal(str)
    request_toggle = Signal(str)
    request_edit = Signal(str)
    request_remove_block = Signal(str)    # 从流程里移除这块积木
    request_edit_source = Signal(str)     # 编辑背后的积木定义
    hovered = Signal(str)

    def __init__(self, game: Game, item: dict, index: int, total: int,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self.item = item
        self.index = index
        self.total = total
        self._selected = False
        self._drop_hint = 0  # -1 上方, +1 下方, 0 无
        self._press_pos: QPoint | None = None
        self._drag_started = False
        self.setFixedHeight(CARD_HEIGHT)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("BlockCard")

        block_key = str(item.get("block") or "")
        self.block_key = block_key
        block = game.block_by_key(block_key)
        disabled = bool(item.get("disabled"))
        is_frag = _is_fragment(item)

        if is_frag:
            frag = _fragment_name(item)
            members = game.fragments.get(frag) or []
            self._title = f"@{frag} 片段"
            self._icon = "❏"
            self._sub = f"{len(members)} 块积木：" + "、".join(
                str(m.get("block") if isinstance(m, dict) else m) for m in members[:4])
            self._color = QColor("#22D3EE")
            self._kind = "fragment"
        else:
            # 流程项自己的名字优先（引擎也是 call.label or block.label），
            # 积木库那块照旧显示原名
            self._title = str(item.get("label") or (block.label if block else block_key))
            self._icon = block.icon if block else "▶"
            self._sub = _subtitle(game, block_key)
            self._color = QColor((block.color if block else "#5B8DEF") or "#5B8DEF")
            self._kind = _kind_of(game, block_key)
        if disabled:
            self._color = QColor(self._color).darker(155)
        self._disabled = disabled
        self.setToolTip(f"{self._title}\n{self._sub}\n\n拖动改变顺序 · 双击编辑积木")

        self._build_buttons()

    # --- 子控件 -------------------------------------------------------
    def _build_buttons(self) -> None:
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)

        def small(text: str, tip: str) -> QToolButton:
            button = QToolButton(self)
            button.setText(text)
            button.setToolTip(tip)
            button.setFont(font)
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedSize(22, 22)
            button.setStyleSheet(
                "QToolButton{background: rgba(255,255,255,0.06); border:none;"
                " border-radius:6px; color:#B9C4D8;}"
                "QToolButton:hover{background: rgba(255,255,255,0.18); color:#FFFFFF;}"
            )
            return button

        self.btn_up = small("↑", "上移一位")
        self.btn_down = small("↓", "下移一位")
        self.btn_toggle = small("×" if not self._disabled else "✓",
                                "启用这一步" if self._disabled else "临时禁用这一步")
        self.btn_del = small("×", "删除这一步")
        self.btn_up.clicked.connect(lambda: self.request_move.emit(str(self.item.get("id")), -1))
        self.btn_down.clicked.connect(lambda: self.request_move.emit(str(self.item.get("id")), 1))
        self.btn_toggle.clicked.connect(lambda: self.request_toggle.emit(str(self.item.get("id"))))
        self.btn_del.clicked.connect(lambda: self.request_delete.emit(str(self.item.get("id"))))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        x = self.width() - 4 * 26 - 6
        for button in (self.btn_up, self.btn_down, self.btn_toggle, self.btn_del):
            button.move(x, (self.height() - 22) // 2)
            x += 26

    # --- 状态 ---------------------------------------------------------
    def set_selected(self, value: bool) -> None:
        if self._selected != value:
            self._selected = value
            self.update()

    def set_drop_hint(self, value: int) -> None:
        if self._drop_hint != value:
            self._drop_hint = value
            self.update()

    def set_tool_buttons_visible(self, visible: bool) -> None:
        for button in (self.btn_up, self.btn_down, self.btn_toggle, self.btn_del):
            button.setVisible(visible)
        self.btn_up.setEnabled(self.index > 0)
        self.btn_down.setEnabled(self.index < self.total - 1)

    # --- 绘制 ---------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        radius = 13.0

        if self._disabled:
            body = QColor(0, 0, 0, 8) if _surface().red() == 0 else QColor(255, 255, 255, 10)
            painter.setBrush(body)
            painter.setPen(QPen(_ink_soft(), 1, Qt.DashLine))
        else:
            body = _surface()
            painter.setBrush(body)
            pen_color = QColor(self._color)
            pen_color.setAlpha(210 if self._selected else 70)
            painter.setPen(QPen(pen_color, 1.6 if self._selected else 1))
        painter.drawRoundedRect(rect, radius, radius)

        # 左侧彩色竖条
        stripe = QRectF(1.0, 8.0, 4.0, self.height() - 16.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._color if not self._disabled else QColor(self._color).darker(190))
        painter.drawRoundedRect(stripe, 2, 2)

        # 序号
        painter.setPen(QColor(_ink().red(), _ink().green(), _ink().blue(), 70))
        font = QFont(painter.font())
        font.setPixelSize(26)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(12, 0, 40, self.height()), Qt.AlignVCenter | Qt.AlignLeft,
                         f"{self.index + 1:02d}")

        # 图标
        icon_rect = QRectF(56, (self.height() - 34) / 2, 34, 34)
        grad = QLinearGradient(icon_rect.topLeft(), icon_rect.bottomRight())
        grad.setColorAt(0, QColor(self._color).lighter(115))
        grad.setColorAt(1, QColor(self._color).darker(120))
        painter.setBrush(grad if not self._disabled else QColor(self._color).darker(180))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(icon_rect, 9, 9)
        font.setPixelSize(17)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 235 if not self._disabled else 120))
        painter.drawText(icon_rect, Qt.AlignCenter, self._icon)

        # 标题 + 副标题
        right_pad = 4 * 26 + 16
        text_left = icon_rect.right() + 12
        font.setPixelSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(_ink() if not self._disabled else _ink_soft())
        title = self._title if len(self._title) <= 18 else self._title[:17] + "…"
        painter.drawText(QRectF(text_left, 12, self.width() - text_left - right_pad, 20),
                         Qt.AlignVCenter | Qt.AlignLeft, title)

        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(_ink_soft()) if not self._disabled else QColor(_ink_soft().red(), _ink_soft().green(), _ink_soft().blue(), 100))
        sub = self._sub
        limit = QFontMetrics(font).horizontalAdvance("0") * 0.52
        max_chars = max(6, int((self.width() - text_left - right_pad) / max(limit, 1)))
        if len(sub) > max_chars:
            sub = sub[: max_chars - 1] + "…"
        painter.drawText(QRectF(text_left, 34, self.width() - text_left - right_pad, 18),
                         Qt.AlignVCenter | Qt.AlignLeft, sub)

        # 定位方式徽章
        badge_text = {"press": "键位", "ocr": "OCR", "coords": "坐标",
                      "key": "坐标键", "id": "控件",
                      "fragment": "片段"}.get(self._kind, self._kind)
        badge_color = QColor(KIND_COLORS.get(self._kind, "#7B61FF"))
        badge_color.setAlpha(190 if not self._disabled else 90)
        fm = QFontMetrics(font)
        badge_w = fm.horizontalAdvance(badge_text) + 14
        badge_rect = QRectF(text_left + 0, 54, badge_w, 15)
        fill = QColor(badge_color)
        fill.setAlpha(40)
        painter.setBrush(fill)
        painter.setPen(QPen(badge_color, 0.8))
        painter.drawRoundedRect(badge_rect, 7, 7)
        painter.setPen(badge_color)
        painter.drawText(badge_rect, Qt.AlignCenter, badge_text)

        if self._disabled:
            font.setPixelSize(11)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(_ink_soft())
            painter.drawText(QRectF(badge_rect.right() + 8, 54, 60, 15),
                             Qt.AlignVCenter | Qt.AlignLeft, "已禁用")

        # 插入位置指示线
        if self._drop_hint:
            y = 0.0 if self._drop_hint < 0 else self.height() - INSERT_H
            line = QLinearGradient(0, y, self.width(), y)
            line.setColorAt(0.0, QColor("#22D3EE"))
            line.setColorAt(1.0, QColor("#7B61FF"))
            painter.setBrush(line)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(QRectF(6, y, self.width() - 12, INSERT_H), 1.5, 1.5)
            painter.setBrush(QColor("#22D3EE"))
            painter.drawEllipse(QPointF(8, y + INSERT_H / 2), 3.5, 3.5)
        painter.end()

    # --- 鼠标 ---------------------------------------------------------
    def enterEvent(self, event) -> None:  # noqa: N802
        self.set_tool_buttons_visible(True)
        self.hovered.emit(str(self.item.get("id")))
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.set_tool_buttons_visible(False)
        self._drop_hint = 0
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._press_pos = event.position().toPoint()
            self._drag_started = False
            # 把修饰键一起带出去：canvas 据此决定单选 / 加选 / 连选
            mods = event.modifiers()
            mode = "range" if (mods & Qt.ShiftModifier) else (
                "toggle" if (mods & Qt.ControlModifier) else "single")
            self.pressed.emit(str(self.item.get("id")), mode)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._press_pos is None or not (event.buttons() & Qt.LeftButton):
            return
        if not self._drag_started:
            delta = event.position().toPoint() - self._press_pos
            if abs(delta.y()) < QApplication.startDragDistance():
                return
            self._drag_started = True
            drag = QDrag(self)
            mime = _Mime()
            payload = self._card_payload()
            mime.setData(MIME_BLOCK, payload)
            drag.setMimeData(mime)
            drag.setPixmap(self._drag_pixmap())
            drag.setHotSpot(QPoint(self.width() // 2, 20))
            drag.exec(Qt.MoveAction)
            self._drag_started = False
            self._press_pos = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.request_edit.emit(str(self.item.get("id")))
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        """卡片右键：从流程移除 / 上移下移 / 启用禁用 / 编辑。"""
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        item_id = str(self.item.get("id"))
        is_frag = _is_fragment(self.item)
        act_remove = menu.addAction(themes.icon("trash", "#EF4444", 14), "从流程里移除这一项")
        if not is_frag:
            act_item = menu.addAction(themes.icon("pen", "#B9C4D8", 14),
                                      "本流程里的参数覆盖…")
            act_source = menu.addAction(themes.icon("settings", "#B9C4D8", 14),
                                        "编辑积木定义（影响所有流程）…")
        else:
            act_item = None
            act_source = None
        menu.addSeparator()
        act_up = menu.addAction("上移")
        act_down = menu.addAction("下移")
        act_toggle = menu.addAction("启用" if self._disabled else "临时禁用")
        chosen = menu.exec(event.globalPos())
        if chosen is act_remove:
            self.request_delete.emit(item_id)
        elif act_item is not None and chosen is act_item:
            self.request_edit.emit(item_id)
        elif act_source is not None and chosen is act_source:
            self.request_edit_source.emit(self.block_key)
        elif chosen is act_up:
            self.request_move.emit(item_id, -1)
        elif chosen is act_down:
            self.request_move.emit(item_id, 1)
        elif chosen is act_toggle:
            self.request_toggle.emit(item_id)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._press_pos = None
        super().mouseReleaseEvent(event)

    def _card_payload(self) -> bytes:
        import json
        return json.dumps({"kind": "move", "id": self.item.get("id"),
                           "block": self.block_key,
                           "fragment": _is_fragment(self.item)}).encode("utf-8")

    def _drag_pixmap(self) -> QPixmap:
        ratio = 2
        pix = QPixmap((self.width() - 8) * ratio, CARD_HEIGHT * ratio)
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setOpacity(0.92)
        rect = QRectF(0, 0, self.width() - 8, CARD_HEIGHT)
        painter.setBrush(QColor(30, 38, 56))
        painter.setPen(QPen(QColor(self._color), 1.5))
        painter.drawRoundedRect(rect, 13, 13)
        painter.setBrush(QColor(self._color))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(QRectF(1, 8, 4, CARD_HEIGHT - 16), 2, 2)
        font = QFont(painter.font())
        font.setPixelSize(20)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(16, 0, 44, CARD_HEIGHT), Qt.AlignCenter, self._icon)
        font.setPixelSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(QRectF(64, 14, self.width() - 90, 22), Qt.AlignVCenter, self._title)
        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 140))
        painter.drawText(QRectF(64, 38, self.width() - 90, 18), Qt.AlignVCenter, self._sub)
        painter.end()
        return pix


# QMimeData 的轻量子类（带拖拽文本，方便调试）
def _Mime():
    from PySide6.QtCore import QMimeData

    class _BlockMime(QMimeData):
        def __init__(self) -> None:
            super().__init__()

        def formats(self):  # 保证自定义格式优先
            return [MIME_BLOCK] + [f for f in super().formats() if f != MIME_BLOCK]

    return _BlockMime()


# ---------------------------------------------------------------------------
# 画布
# ---------------------------------------------------------------------------
class FlowCanvas(QWidget):
    """可拖拽的流程列表。"""

    changed = Signal()
    #: 用户可见的操作反馈（文本）：拖入、换序、插入片段等
    hint = Signal(str)
    selectionChanged = Signal(str)
    blockDoubleClicked = Signal(str)
    blockActivated = Signal(str)          # 双击空白或点 + 号时请求打开积木库

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        self.flow: Flow | None = None
        self.cards: list[BlockCard] = []
        #: 当前选中的卡片 id（多选：Ctrl 点击单个切换，Shift 点击连选）
        self.selected_id = ""
        #: 多选集合。单选时只有一个元素，兼容老的 selected_id 用法
        self.selection: list[str] = []
        #: 内部剪贴板：存的是流程项 dict 的深拷贝，跨流程/跨游戏都能粘
        self._clipboard: list[dict] = []
        #: Shift 连选用的锚点
        self._anchor: str = ""
        #: 拖动到边缘自动滚动的定时器与方向（像素/次）
        self._auto_timer: QTimer | None = None
        self._scroll_delta = 0
        self._drag_y = -1
        self._insert_index = -1
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)    # 要能收到 Ctrl+C / Ctrl+V
        self.setMinimumHeight(200)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

    # --- 数据绑定 -----------------------------------------------------
    def bind(self, game: Game | None, flow: Flow | None) -> None:
        self.game = game
        self.flow = flow
        self.selected_id = ""
        self.rebuild()

    def rebuild(self) -> None:
        """重建所有卡片。

        **不要 ``setParent(None)``**：把卡片从父树摘下来会让它变成
        顶层窗口（Windows 上还给原生句柄），而 ``deleteLater()`` 只投递
        一个 DeferredDelete 事件——事件一旦被后续的 ``rebuild()`` 挤掉或者
        没跑到，这些卡片就永远留在 ``QApplication.topLevelWidgets()`` 里。
        实测每重建一次泄漏 5MB，编辑几十次就是 1GB，界面随之卡成一片。
        保持父子关系再 ``deleteLater()``，Qt 会随父对象正常回收。
        """
        for card in self.cards:
            card.hide()
            card.setParent(self)
            card.deleteLater()
        self.cards = []
        if self.game is None or self.flow is None:
            self.setFixedHeight(240)
            self.update()
            return
        items = [i for i in self.flow.items if i.get("kind", "block") in ("block", "fragment")]
        total = len(items)
        selected = set(self.selection) if self.selection else (
            {self.selected_id} if self.selected_id else set())
        for index, item in enumerate(items):
            card = BlockCard(self.game, item, index, total, self)
            card.clicked.connect(self._on_card_clicked)
            card.pressed.connect(self._on_card_pressed)
            card.request_move.connect(self._on_move_request)
            card.request_delete.connect(self._on_delete_request)
            card.request_toggle.connect(self._on_toggle_request)
            card.request_edit.connect(self._on_edit_request)
            card.request_edit_source.connect(self.blockDoubleClicked.emit)
            item_id = str(item.get("id"))
            card.set_selected(item_id in selected)
            if item_id in selected:
                card.set_tool_buttons_visible(True)
            card.show()
            self.cards.append(card)
        self._relayout()
        self.update()

    def _relayout(self) -> None:
        y = 8
        for card in self.cards:
            card.setGeometry(14, y, max(240, self.width() - 28), CARD_HEIGHT)
            y += CARD_HEIGHT + CARD_GAP
        height = y + 8 if self.cards else 240
        self.setFixedHeight(max(240, height))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    # --- 操作 ---------------------------------------------------------
    def _items(self) -> list[dict]:
        if self.flow is None:
            return []
        return [i for i in self.flow.items if i.get("kind", "block") in ("block", "fragment")]

    def _index_of(self, item_id: str) -> int:
        for index, item in enumerate(self._items()):
            if str(item.get("id")) == item_id:
                return index
        return -1

    def _on_card_pressed(self, item_id: str, mode: str) -> None:
        """按下卡片：按修饰键决定单选 / 加选（Ctrl）/ 连选（Shift）。"""
        self.setFocus()          # 让画布拿到键盘焦点，Ctrl+C 才收得到
        if mode == "toggle":
            if item_id in self.selection:
                self.selection.remove(item_id)
                # 取消选中**不动锚点**：用户接着 Shift 连选时，
                # 应该还从原来那个起点算，而不是从刚取消的这项算。
            else:
                self.selection.append(item_id)
                if not self._anchor:
                    self._anchor = item_id
        elif mode == "range" and self._anchor:
            ids = [str(c.item.get("id")) for c in self.cards]
            if self._anchor in ids and item_id in ids:
                lo, hi = sorted((ids.index(self._anchor), ids.index(item_id)))
                self.selection = ids[lo:hi + 1]
            else:
                self.selection = [item_id]
                self._anchor = item_id
        else:
            self.selection = [item_id]
            self._anchor = item_id
        self._sync_selection()

    def _sync_selection(self) -> None:
        """把 selection 同步到卡片外观与内部状态。"""
        picked = set(self.selection)
        for card in self.cards:
            hit = str(card.item.get("id")) in picked
            card.set_selected(hit)
            card.set_tool_buttons_visible(hit)
        self.selected_id = self.selection[-1] if self.selection else ""
        self.selectionChanged.emit(self.selected_id)

    def _on_card_clicked(self, item_id: str) -> None:
        # 老的单击路径：保持单选语义，供右键/程序化调用使用
        if item_id not in self.selection:
            self.selection = [item_id]
            self._anchor = item_id
            self._sync_selection()

    def select_all(self) -> None:
        self.selection = [str(c.item.get("id")) for c in self.cards]
        self._sync_selection()

    def clear_selection(self) -> None:
        self.selection = []
        self.selected_id = ""
        self._sync_selection()

    # --- 复制 / 粘贴 ---------------------------------------------------
    def _picked_items(self) -> list[dict]:
        """按画布顺序取出选中的流程项（保持原有先后）。"""
        picked = set(self.selection)
        return [c.item for c in self.cards if str(c.item.get("id")) in picked]

    def copy_selection(self) -> int:
        """把选中的流程项复制到内部剪贴板，返回条数。"""
        items = self._picked_items()
        if not items:
            return 0
        # 深拷贝：源流程之后被改/删都不影响剪贴板内容
        self._clipboard = [copy.deepcopy({k: v for k, v in item.items() if k != "id"})
                           for item in items]
        return len(self._clipboard)

    def has_clipboard(self) -> bool:
        return bool(self._clipboard)

    def paste_clipboard(self, index: int | None = None,
                        where: str = "below") -> int:
        """把剪贴板内容粘进当前流程，返回粘了几条。

        ``index=None`` 时按 ``where`` 决定粘在哪：

        * ``"below"`` —— 粘在**当前选中项的下方**（默认，符合直觉）；
        * ``"above"`` —— 粘在选中项的上方；
        * 没有选中任何项时粘到末尾。

        跨流程、跨游戏都行：流程项只存 ``{block: key}``，粘贴时按 key 找当前
        游戏的积木；当前游戏没有那块积木就跳过并在返回值里少算。
        """
        if self.flow is None or self.game is None or not self._clipboard:
            return 0
        pasted: list[dict] = []
        for raw in self._clipboard:
            entry = copy.deepcopy(raw)
            entry["id"] = new_id()
            kind = entry.get("kind", "block")
            name = str(entry.get("block") or "").lstrip("@")
            if kind == "block" and name and self.game.block_by_key(name) is None:
                continue        # 当前游戏没有这块积木，跳过而不是留下死引用
            pasted.append(entry)
        if not pasted:
            return 0

        blocks = self._items()
        anchor_index = -1
        if index is None:
            # 按「选中项」定位：多选时以最后一个选中项为锚
            anchor_id = self.selected_id or (self.selection[-1] if self.selection else "")
            anchor_index = self._index_of(anchor_id) if anchor_id else -1
            if anchor_index >= 0:
                index = anchor_index + 1 if where == "below" else anchor_index
        if index is None or index >= len(blocks):
            position = len(self.flow.items) if not blocks else (
                self.flow.items.index(blocks[-1]) + 1)
            target = len(blocks)
        else:
            target = max(0, index)
            position = (self.flow.items.index(blocks[target])
                        if blocks else len(self.flow.items))
        self.flow.items[position:position] = pasted
        self.selection = [str(e["id"]) for e in pasted]
        self._anchor = self.selection[0]
        self.selected_id = self.selection[-1]
        self.rebuild()
        self.changed.emit()
        if not blocks:
            spot = "末尾"
        elif anchor_index >= 0:
            spot = f"第 {anchor_index + 1} 项{'下方' if where == 'below' else '上方'}"
        else:
            spot = "末尾"
        self.hint.emit(f"已粘贴 {len(pasted)} 项到{spot}")
        return len(pasted)

    def delete_selection(self) -> int:
        """删除所有选中的项，返回删了几条。"""
        if self.flow is None:
            return 0
        picked = {str(item.get("id")) for item in self._picked_items()}
        if not picked:
            return 0
        self.flow.items = [i for i in self.flow.items if str(i.get("id")) not in picked]
        self.selection = []
        self.selected_id = ""
        self.rebuild()
        self.changed.emit()
        self.hint.emit(f"已删除 {len(picked)} 项")
        return len(picked)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        """画布快捷键：Ctrl+C 复制、Ctrl+V 粘贴、Delete 删除、Ctrl+A 全选。"""
        mods = event.modifiers()
        key = event.key()
        if mods & Qt.ControlModifier and key == Qt.Key_C:
            count = self.copy_selection()
            self.hint.emit(f"已复制 {count} 项" if count else "先选中要复制的项")
            event.accept()
            return
        if mods & Qt.ControlModifier and key == Qt.Key_V:
            if not self.has_clipboard():
                self.hint.emit("剪贴板是空的——先在某个流程里 Ctrl+C")
            else:
                # Ctrl+Shift+V = 粘到选中项上方，Ctrl+V = 粘到下方
                self.paste_clipboard(where="above" if (mods & Qt.ShiftModifier) else "below")
            event.accept()
            return
        if mods & Qt.ControlModifier and key == Qt.Key_A:
            self.select_all()
            self.hint.emit(f"已全选 {len(self.selection)} 项")
            event.accept()
            return
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            count = self.delete_selection()
            if not count:
                self.hint.emit("先选中要删除的项")
            event.accept()
            return
        if key == Qt.Key_Escape:
            self.clear_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_edit_request(self, item_id: str) -> None:
        """双击流程卡片 → 覆盖**这一项在本流程里的参数**。

        动作类型和积木定义都改不到（那是积木库那块的事）；这里只调
        ``BlockCall`` 的 7 个参数：名字 / 产出图 / 等多久 / 找不到策略 /
        裁切 / 遮罩 / 前置条件。
        """
        self._on_card_clicked(item_id)
        if self.flow is None or self.game is None:
            return
        item = next((i for i in self._items() if str(i.get("id")) == item_id), None)
        if item is None:
            return
        if _is_fragment(item):
            self.blockDoubleClicked.emit(f"@{_fragment_name(item)}")
            return
        from .dialogs import FlowItemDialog

        dialog = FlowItemDialog(self.game, item, self)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        patch = dialog.result_patch()
        for key in ("label", "file", "after_wait", "on_missing", "crop", "masks",
                    "when", "skip_if", "overrides"):
            if key in patch:
                item[key] = patch[key]
            else:
                item.pop(key, None)
        item["disabled"] = patch["disabled"]
        self.rebuild()
        self.changed.emit()
        block = self.game.block_by_key(str(item.get("block")))
        shown = patch.get("label") or (block.label if block else item.get("block"))
        self.hint.emit(f"已更新本流程里「{shown}」的参数（积木本身没变）")

    def _on_move_request(self, item_id: str, delta: int) -> None:
        index = self._index_of(item_id)
        if index < 0 or self.flow is None:
            return
        target = index + delta
        blocks = self._items()
        if not 0 <= target < len(blocks):
            return
        self.move_block(item_id, target)
        self.selected_id = item_id

    def _on_delete_request(self, item_id: str) -> None:
        if self.flow is None:
            return
        self.flow.items = [i for i in self.flow.items if str(i.get("id")) != item_id]
        if self.selected_id == item_id:
            self.selected_id = ""
        self.rebuild()
        self.changed.emit()

    def _on_toggle_request(self, item_id: str) -> None:
        for item in self.flow.items if self.flow else []:
            if str(item.get("id")) == item_id:
                item["disabled"] = not item.get("disabled", False)
                break
        self.rebuild()
        self.changed.emit()

    def move_block(self, item_id: str, target_index: int) -> None:
        """把某张卡片移到目标位置（其它卡片自动让位）。"""
        if self.flow is None:
            return
        blocks = [i for i in self.flow.items if i.get("kind", "block") in ("block", "fragment")]
        moving = next((i for i in blocks if str(i.get("id")) == item_id), None)
        if moving is None:
            return
        blocks.remove(moving)
        target_index = max(0, min(target_index, len(blocks)))
        blocks.insert(target_index, moving)
        # 内联步骤保持原位次关系：把积木序列按原顺序回填到 block 槽位
        iterator = iter(blocks)
        merged: list[dict] = []
        for item in self.flow.items:
            if item.get("kind", "block") in ("block", "fragment"):
                merged.append(next(iterator))
            else:
                merged.append(item)
        self.flow.items = merged
        self.rebuild()
        self.changed.emit()
        self.hint.emit(f"已调整顺序（第 {target_index + 1} 位）")

    def insert_fragment(self, name: str, index: int | None = None) -> str:
        """把片段 `@name` 作为一项插进流程。"""
        if self.flow is None:
            return ""
        item = {"kind": "fragment", "block": f"@{name.lstrip('@')}", "id": new_id()}
        self.flow.items.append(item)
        position = len(self.flow.items) - 1
        if index is not None and index < len(self._items()):
            blocks = self._items()
            position = self.flow.items.index(blocks[max(0, index)])
        self.flow.items.remove(item)
        self.flow.items.insert(position, item)
        self.selected_id = item["id"]
        self.rebuild()
        self.changed.emit()
        where = "末尾" if index is None or index >= len(self._items()) else f"第 {index + 1} 位"
        self.hint.emit(f"已插入片段 @{name.lstrip('@')}（{where}）")
        return str(item["id"])

    def insert_block(self, block_key: str, index: int | None = None) -> str:
        """把积木加进流程（只引用，不改积木库里的定义）。"""
        if self.flow is None:
            return ""
        item = {"kind": "block", "block": block_key, "disabled": False, "id": new_id()}
        if index is None or index >= len(self._items()):
            # 追加到最后一个积木之后（保留末尾的内联步骤在后）
            blocks = self._items()
            if not blocks:
                self.flow.items.append(item)
            else:
                last = blocks[-1]
                position = self.flow.items.index(last) + 1
                self.flow.items.insert(position, item)
        else:
            blocks = self._items()
            if index < len(blocks):
                position = self.flow.items.index(blocks[max(0, index)])
            else:
                position = len(self.flow.items)
            self.flow.items.insert(position, item)
        self.selected_id = item["id"]
        self.rebuild()
        self.changed.emit()
        where = "末尾" if index is None or index >= len(self._items()) else f"第 {index + 1} 位"
        self.hint.emit(f"已加入流程（{where}）")
        return str(item["id"])

    # --- 拖动接收 -----------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MIME_BLOCK):
            event.acceptProposedAction()
            self.setProperty("dropActive", True)
            self.update()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._clear_hints()
        self._stop_auto_scroll()
        self.update()

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(MIME_BLOCK):
            event.ignore()
            return
        index, hint = self._insert_target(event.position().toPoint())
        self._insert_index = index
        self._drag_y = event.position().toPoint().y()
        for card in self.cards:
            card.set_drop_hint(0)
        if self.cards:
            if hint < 0:
                # 线画在第 index 张卡片的顶部
                target = min(index, len(self.cards) - 1)
                self.cards[target].set_drop_hint(-1)
            else:
                # 追加到末尾：线画在最后一根卡片底部
                self.cards[-1].set_drop_hint(1)
        self.update()
        self._auto_scroll(event.position().toPoint())
        event.acceptProposedAction()

    # --- 拖到边缘自动滚动 ---------------------------------------------
    #: 距离可视区上下边缘多少像素开始滚动
    AUTO_SCROLL_EDGE = 48
    #: 每次滚动多少像素（越小越平滑）
    AUTO_SCROLL_STEP = 18

    def _viewport(self):
        """找到包住本画布的滚动区视口（没有就返回 None）。"""
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent.viewport()
            parent = parent.parentWidget()
        return None

    def _auto_scroll(self, pos: QPoint) -> None:
        """拖到可见区之外时，自动把滚动条往上/往下带。

        拖动过程中鼠标可能已经移出画布（甚至移出窗口），此时 ``pos`` 会是
        越界坐标——正好用来判断方向。不带滚轮也能拖到看不见的位置。
        """
        viewport = self._viewport()
        if viewport is None:
            return
        # 画布在视口坐标系里的位置
        local_y = self.mapTo(viewport, pos).y()
        height = viewport.height()
        delta = 0
        if local_y < self.AUTO_SCROLL_EDGE:
            delta = -self.AUTO_SCROLL_STEP
            if local_y < 0:
                # 越往上拖，滚得越快（最多 4 倍）
                delta *= min(4, 1 + abs(local_y) // 120)
        elif local_y > height - self.AUTO_SCROLL_EDGE:
            delta = self.AUTO_SCROLL_STEP
            if local_y > height:
                delta *= min(4, 1 + (local_y - height) // 120)
        if not delta:
            self._stop_auto_scroll()
            return
        self._scroll_delta = delta
        if self._auto_timer is None:
            timer = QTimer(self)
            timer.setInterval(30)
            timer.timeout.connect(self._auto_scroll_tick)
            self._auto_timer = timer
            timer.start()

    def _auto_scroll_tick(self) -> None:
        viewport = self._viewport()
        if viewport is None:
            self._stop_auto_scroll()
            return
        scroll_area = viewport.parentWidget()
        bar = scroll_area.verticalScrollBar() if isinstance(scroll_area, QScrollArea) else None
        if bar is None:
            self._stop_auto_scroll()
            return
        before = bar.value()
        bar.setValue(before + self._scroll_delta)
        if bar.value() == before:
            # 已经到顶/到底，没必要继续定时
            self._stop_auto_scroll()

    def _stop_auto_scroll(self) -> None:
        if self._auto_timer is not None:
            self._auto_timer.stop()
            self._auto_timer = None

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(MIME_BLOCK) or self.flow is None:
            event.ignore()
            return
        import json
        try:
            payload = json.loads(bytes(event.mimeData().data(MIME_BLOCK)).decode("utf-8"))
        except ValueError:
            payload = {}
        index, _hint = self._insert_target(event.position().toPoint())
        self._clear_hints()
        moving_id = str(payload.get("id") or "")
        kind = payload.get("kind")
        if kind == "move" and self._index_of(moving_id) >= 0:
            current = self._index_of(moving_id)
            target = index if index <= current else index - 1
            self.selected_id = moving_id
            self.move_block(moving_id, target)
        else:
            block_key = str(payload.get("block") or "")
            if block_key:
                if payload.get("fragment") or block_key.startswith("@"):
                    self.insert_fragment(block_key.lstrip("@"), index)
                else:
                    self.insert_block(block_key, index)
        self._stop_auto_scroll()
        event.acceptProposedAction()

    def _insert_target(self, pos: QPoint) -> tuple[int, int]:
        """根据落点算「插入到第几项之前」以及提示线画在哪张卡片上。

        返回 ``(index, hint)``：
        * ``index`` —— 新卡片将出现在这个序号（0..len）
        * ``hint``  —— ``-1`` 画在某张卡片顶部、``+1`` 画在底部、``0`` 不画
        """
        if not self.cards:
            return 0, 0
        for order, card in enumerate(self.cards):
            top = card.y()
            middle = top + card.height() / 2
            if pos.y() < middle:
                # 落在第 order 张的上半（或它上方）→ 插到它前面，线画在它顶部
                return order, -1
        # 落在最后一张的下半或更下面 → 追加到末尾，线画在最后一张底部
        return len(self.cards), 1

    def _clear_hints(self) -> None:
        for card in self.cards:
            card.set_drop_hint(0)
        self._insert_index = -1

    # --- 空白区绘制 ---------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        if not self.cards:
            rect = QRectF(14, 8, self.width() - 28, 224)
            painter.setPen(QPen(_ink_soft(), 1.6, Qt.DashLine))
            painter.setBrush(QColor(_ink_soft().red(), _ink_soft().green(), _ink_soft().blue(), 12))
            painter.drawRoundedRect(rect, 14, 14)
            font = QFont(painter.font())
            font.setPixelSize(14)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(_ink())
            painter.drawText(rect.adjusted(0, -18, 0, 0), Qt.AlignCenter,
                             "把左边积木库里的积木拖进来")
            font.setPixelSize(12)
            font.setBold(False)
            painter.setFont(font)
            painter.setPen(_ink_soft())
            painter.drawText(rect.adjusted(0, 26, 0, 0), Qt.AlignCenter,
                             "上下拖动卡片可以换执行顺序")
        painter.end()


# ---------------------------------------------------------------------------
# 积木库（左侧拖拽源）
# ---------------------------------------------------------------------------
class LibraryItem(QFrame):
    pressed = Signal(str)
    doubleClicked = Signal(str)
    menuRequested = Signal(str, object)   # key, 全局坐标

    def __init__(self, block: Block, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.block = block
        self._hover = False
        self._press: QPoint | None = None
        self.setFixedHeight(52)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(f"{block.label}\n{block.description or '拖到右边流程里'}\n右键更多操作")

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1, self.height() - 1)
        color = QColor(self.block.color or "#5B8DEF")
        base = _ink_soft()
        fill = QColor(base.red(), base.green(), base.blue(), 40 if self._hover else 20)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor(color).lighter(120) if self._hover else _ink_soft(),
                            1.2 if self._hover else 1))
        painter.drawRoundedRect(rect, 11, 11)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(1, 7, 4, self.height() - 14), 2, 2)

        icon_rect = QRectF(12, (self.height() - 30) / 2, 30, 30)
        painter.setBrush(QColor(color).darker(115))
        painter.drawRoundedRect(icon_rect, 8, 8)
        font = QFont(painter.font())
        font.setPixelSize(15)
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 235))
        painter.drawText(icon_rect, Qt.AlignCenter, self.block.icon or "▶")

        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(_ink())
        painter.drawText(QRectF(50, 6, self.width() - 62, 20), Qt.AlignVCenter, self.block.label)
        font.setPixelSize(10)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(_ink_soft())
        extra = self.block.file or f"{len(self.block.steps)} 步"
        if self.block.use:
            extra = f"依赖 {self.block.use} · {extra}"
        painter.drawText(QRectF(50, 26, self.width() - 62, 18), Qt.AlignVCenter, extra)

        # 拖拽把手
        painter.setPen(QPen(_ink_soft(), 1.4, Qt.SolidLine, Qt.RoundCap))
        for row in range(3):
            for col in range(2):
                painter.drawPoint(QPointF(self.width() - 16 + col * 5, 18 + row * 8))
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._press = event.position().toPoint()
            self.pressed.emit(self.block.key)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press is None or not (event.buttons() & Qt.LeftButton):
            return
        if (event.position().toPoint() - self._press).manhattanLength() < QApplication.startDragDistance():
            return
        import json
        drag = QDrag(self)
        mime = _Mime()
        mime.setData(MIME_BLOCK, json.dumps({"kind": "new", "block": self.block.key,
                                             "key": self.block.key}).encode("utf-8"))
        drag.setMimeData(mime)
        drag.setPixmap(self._drag_pixmap())
        drag.setHotSpot(QPoint(40, 20))
        drag.exec(Qt.CopyAction)
        self._press = None

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        self.doubleClicked.emit(self.block.key)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.menuRequested.emit(self.block.key, event.globalPos())

    def _drag_pixmap(self) -> QPixmap:
        ratio = 2
        w = min(320, max(220, self.width()))
        pix = QPixmap(w * ratio, 52 * ratio)
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setOpacity(0.95)
        color = QColor(self.block.color or "#5B8DEF")
        painter.setBrush(QColor(28, 36, 54))
        painter.setPen(QPen(color, 1.5))
        painter.drawRoundedRect(QRectF(0, 0, w, 52), 11, 11)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(1, 7, 4, 38), 2, 2)
        font = QFont(painter.font())
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(QRectF(14, 0, w - 24, 52), Qt.AlignVCenter, f"{self.block.icon}  {self.block.label}")
        painter.end()
        return pix


class _GroupLabel(QLabel):
    """积木分组小标题（左侧色条 + 名称 + 已装数量）。"""

    def __init__(self, title: str, count: str, color: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.color = color
        self.setFixedHeight(26)
        self.set_title(title, count)

    def set_title(self, title: str, count: str) -> None:
        self.setText(f"{title}{'  ' + count if count else ''}")

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self.color))
        painter.drawRoundedRect(QRectF(0, 7, 3, 12), 1.5, 1.5)
        font = QFont(painter.font())
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(_ink_soft())
        painter.drawText(QRectF(10, 0, self.width() - 10, 26), Qt.AlignVCenter, self.text())
        painter.end()


class BlockLibrary(QWidget):
    """积木库面板：搜索 + 分组列表 + 新建；右键菜单可编辑/删除/加入流程。"""

    addRequested = Signal(str)          # 双击「加入流程」
    editRequested = Signal(str)
    renameRequested = Signal(str)
    deleteRequested = Signal(str)
    createRequested = Signal()
    #: 一键安装通用积木（None = 全部，或某个分组 key）
    presetsRequested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(6)
        label = QLabel("积木库")
        label.setObjectName("CardTitle")
        head.addWidget(label)
        head.addStretch(1)
        self.btn_new = QPushButton("新建")
        self.btn_new.setCursor(Qt.PointingHandCursor)
        self.btn_new.setToolTip("新建一块积木")
        head.addWidget(self.btn_new)
        layout.addLayout(head)

        # 通用积木一键安装（分组标题右上方的小按钮也能装单组）
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self.btn_presets = QPushButton("装通用积木")
        self.btn_presets.setObjectName("Chip")
        self.btn_presets.setCursor(Qt.PointingHandCursor)
        self.btn_presets.setToolTip("一键加入 14 块通用积木：等待 / OCR 识别点击 / 等待变化 / 防漏点 / 滚动连拍…")
        self.btn_presets.clicked.connect(lambda: self.presetsRequested.emit(None))
        preset_row.addWidget(self.btn_presets, 1)
        self.lbl_presets = QLabel("")
        self.lbl_presets.setObjectName("Dim")
        preset_row.addWidget(self.lbl_presets)
        layout.addLayout(preset_row)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索积木…")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.host = QWidget()
        self.host_layout = QVBoxLayout(self.host)
        self.host_layout.setContentsMargins(0, 0, 4, 0)
        self.host_layout.setSpacing(6)
        self.host_layout.addStretch(1)
        self.scroll.setWidget(self.host)
        layout.addWidget(self.scroll, 1)

        hint = QLabel("拖到右侧流程 · 双击编辑 · 右键更多")
        hint.setObjectName("Dim")
        layout.addWidget(hint)

        self.btn_new.clicked.connect(self.createRequested.emit)
        self.search.textChanged.connect(lambda _t: self._rebuild())

    def _show_menu(self, key: str, pos) -> None:
        """积木右键菜单：编辑 / 重命名 / 加到流程 / 删除。"""
        from PySide6.QtWidgets import QMenu

        block = self.game.block_by_key(key) if self.game else None
        if block is None:
            return
        menu = QMenu(self)
        menu.setObjectName("ContextMenu")
        act_add = menu.addAction(themes.icon("plus", "#B9C4D8", 14), "添加到当前流程（复制一份）")
        act_edit = menu.addAction(themes.icon("pen", "#B9C4D8", 14), "编辑母版步骤…")
        act_rename = menu.addAction("重命名…")
        menu.addSeparator()
        act_delete = menu.addAction(themes.icon("trash", "#EF4444", 14), "删除这个积木")
        chosen = menu.exec(pos)
        if chosen is act_add:
            self.addRequested.emit(key)
        elif chosen is act_edit:
            self.editRequested.emit(key)
        elif chosen is act_rename:
            self.renameRequested.emit(key)
        elif chosen is act_delete:
            self.deleteRequested.emit(key)

    def bind(self, game: Game | None) -> None:
        self.game = game
        self._rebuild()

    def _rebuild(self) -> None:
        # 别 setParent(None)：会让控件变成游离顶层窗口（见 widgets.clear_layout）
        clear_layout(self.host_layout)
        if self.game is None:
            self.host_layout.addStretch(1)
            return
        from .presets import (PRESET_GROUPS, PRESETS, outdated_presets,
                              preset_counts)

        needle = self.search.text().strip().lower()
        preset_keys = {p.key for p in PRESETS}
        counts = preset_counts(self.game)
        # 进度分两笔算清楚：
        #   bulk  —— 一键全装能装的（分母只算这些，避免「装完还显示可点」）
        #   extra —— needs_engine 的，不会被自动装，但要让人看见「有新东西」
        bulk_keys = {p.key for p in PRESETS if not p.needs_engine}
        have_keys = {b.key for b in self.game.blocks}
        total_have = sum(1 for k in bulk_keys if k in have_keys)
        total_all = len(bulk_keys)
        extra_keys = {p.key for p in PRESETS if p.needs_engine}
        extra_new = [k for k in extra_keys if k not in have_keys]
        if extra_new:
            # 别只写 19/19——那看着像"什么都没有了"，新增的积木就藏在里面看不见
            self.lbl_presets.setText(
                f"{total_have}/{total_all} · 另有 {len(extra_new)} 块需新版采集端")
        else:
            self.lbl_presets.setText(f"{total_have}/{total_all}")
        self.lbl_presets.setToolTip(
            "左边是一键安装的进度。\n"
            "「另有 N 块需新版采集端」是条件分支这类，引擎还没支持，\n"
            "不会被自动装上——想要的话在分组下面点「补装」。")
        # 有装过但定义过时的（预设升级过）→ 按钮改成「更新」，否则用户永远不知道
        stale = outdated_presets(self.game)
        if stale:
            self.btn_presets.setText(f"更新通用积木 ({len(stale)})")
            self.btn_presets.setToolTip(
                f"有 {len(stale)} 块通用积木是旧版本（预设已升级），点一下更新。\n"
                "你自己改过的积木不会被覆盖。")
            self.btn_presets.setVisible(True)
            self.btn_presets.setProperty("stale", True)
        else:
            self.btn_presets.setText("装通用积木")
            missing_bulk = total_all - total_have
            if missing_bulk:
                tip = (f"一键加入 {missing_bulk} 块通用积木：等待 / OCR 识别点击 / "
                       "点图形 / 输文字 / 勾选复选框…")
            else:
                tip = "普通通用积木已经装齐了。"
            if extra_new:
                tip += (f"\n\n另外还有 {len(extra_new)} 块（条件分支这类）需要新版采集端，"
                        "不会被自动装上——想要就在对应分组下面点「补装」。")
            self.btn_presets.setToolTip(tip)
            # 按钮该出现时必须出现：
            #   * 有普通积木没装  → 装了它就能补齐
            #   * 只有 needs_engine 的没装 → 也露出来，让用户知道有新东西，
            #     并引导去分组下面补装
            # 以前只在 total_have < total_all 时显示，我把分母改成只数普通积木后
            # 这个条件恒假，按钮就永久消失了——那正是用户说的"没检测到新积木"。
            self.btn_presets.setVisible(bool(missing_bulk or extra_new))
            self.btn_presets.setProperty("stale", False)

        # 先把「通用积木」按分组归拢，剩下的（用户自己建的）放最后一组
        by_key = {b.key: b for b in self.game.blocks}
        buckets: dict[str, list[Block]] = {g.key: [] for g in PRESET_GROUPS}
        buckets["mine"] = []
        for block in self.game.blocks:
            if needle and needle not in f"{block.label} {block.key} {block.description}".lower():
                continue
            # 只有 key 完全等于预设名才算「通用积木」；副本（key 带 _2 后缀）归「我的积木」
            group = next((p.group for p in PRESETS if p.key == block.key), "mine")
            buckets.setdefault(group, []).append(block)

        shown = 0
        for group in PRESET_GROUPS:
            items = buckets.get(group.key, [])
            have, total = counts.get(group.key, 0), counts.get(f"{group.key}_total", 0)
            # 一块都没装、也没搜到 → 不占地方。但「条件分支」这种
            # 引擎还不支持的组要露出来，否则用户根本不知道有这个能力。
            # 注意这里不能用 total 判断：total 只数一键全装会装的，
            # 纯 needs_engine 的组 total 是 0。
            all_presets = [p for p in PRESETS if p.group == group.key]
            needs_engine_only = bool(all_presets) and all(p.needs_engine for p in all_presets)
            if not items and not (needs_engine_only and not needle):
                continue
            caption = f"{have}/手动装" if needs_engine_only and not total else f"{have}/{total}"
            label = _GroupLabel(group.label, caption, group.color, self.host)
            label.setToolTip(group.hint)
            self.host_layout.addWidget(label)
            if needs_engine_only:
                note = QLabel("需要新版采集端才跑得动，不会被「装通用积木」自动装上")
                note.setObjectName("Dim")
                note.setWordWrap(True)
                self.host_layout.addWidget(note)
            if have < len(all_presets) and not needle:
                more = QPushButton(
                    f"＋ 补装「{group.label}」剩余 {len(all_presets) - have} 块")
                more.setObjectName("Chip")
                more.setCursor(Qt.PointingHandCursor)
                more.clicked.connect(lambda _c=False, g=group.key: self.presetsRequested.emit(g))
                self.host_layout.addWidget(more)
            for block in items:
                self._add_item(block)
                shown += 1

        mine = buckets.get("mine", [])
        if mine:
            self.host_layout.addWidget(
                _GroupLabel("我的积木", f"{len(mine)}", "#5B8DEF", self.host))
            for block in mine:
                self._add_item(block)
                shown += 1

        if not shown:
            empty = QLabel("没有匹配的积木" if needle else "还没有积木：点上面「装通用积木」")
            empty.setObjectName("Dim")
            empty.setWordWrap(True)
            self.host_layout.addWidget(empty)
        self.host_layout.addStretch(1)

    def _add_item(self, block: Block) -> None:
        item = LibraryItem(block, self.host)
        item.doubleClicked.connect(self.editRequested.emit)
        item.pressed.connect(lambda _k: None)
        item.menuRequested.connect(self._show_menu)
        self.host_layout.addWidget(item)


# ---------------------------------------------------------------------------
# 流程条（多个流程之间切换 / 新建 / 复制）
# ---------------------------------------------------------------------------
class FlowTabs(QWidget):
    flowChanged = Signal(str)
    createRequested = Signal()
    duplicateRequested = Signal(str)
    renameRequested = Signal(str)
    deleteRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        self.current = ""
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(8)

    def bind(self, game: Game | None, current: str) -> None:
        self.game = game
        self.current = current
        self._rebuild()

    def _rebuild(self) -> None:
        clear_layout(self.layout)
        if self.game is None:
            return
        group: list[QPushButton] = []
        for flow in self.game.flows:
            button = QPushButton(f"  {flow.label}  ")
            button.setObjectName("Chip")
            button.setCheckable(True)
            button.setChecked(flow.key == self.current)
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(f"{flow.description or flow.label}\n右键：复制 / 重命名 / 删除")
            if not flow.enabled:
                button.setText(f"  {flow.label}（停用）  ")
            button.clicked.connect(lambda _c=False, k=flow.key: self.flowChanged.emit(k))
            button.setContextMenuPolicy(Qt.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda pos, k=flow.key, b=button: self._menu(k, b.mapToGlobal(pos)))
            self.layout.addWidget(button)
            group.append(button)
        add = QPushButton("＋ 新流程")
        add.setObjectName("Chip")
        add.setCursor(Qt.PointingHandCursor)
        add.clicked.connect(self.createRequested.emit)
        self.layout.addWidget(add)
        self.layout.addStretch(1)

    def _menu(self, key: str, pos) -> None:
        """流程标签右键：复制 / 重命名 / 删除。"""
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        act_dup = menu.addAction("复制这个流程")
        act_rename = menu.addAction("重命名…")
        menu.addSeparator()
        act_delete = menu.addAction("删除这个流程")
        chosen = menu.exec(pos)
        if chosen is act_dup:
            self.duplicateRequested.emit(key)
        elif chosen is act_rename:
            self.renameRequested.emit(key)
        elif chosen is act_delete:
            self.deleteRequested.emit(key)
