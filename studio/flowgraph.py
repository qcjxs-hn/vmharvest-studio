"""流程的「图视图」：一块积木 = 一个节点，节点之间画带箭头的连线。

跟 ``FlowCanvas``（纵向积木列表）是**两套视图、一份数据**：
两边读写的都是 ``Flow.items``，切换页签不会丢东西。

为什么单独一个组件而不是改造 FlowCanvas
----------------------------------------
FlowCanvas 是「纵向列表 + 绝对定位」，拖拽换序、复制粘贴、片段展开
全靠它的 y 坐标计算。把它改成图编辑会把那些已经能用的功能全推倒重来。
这里新建一个只读-轻编辑的画布，两者共存。

节点位置存在流程项的 ``_x`` / ``_y`` 里（``items[]._x``），
属于 studio 本地排版信息，**不会导出到 flow.json**（导出只认已知字段）。
没存过的节点按默认的竖排布局自动摆。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import QSizePolicy, QWidget

from .model import Flow, Game

#: 节点尺寸
NODE_W = 200
NODE_H = 68
#: 竖排默认间距
NODE_GAP = 46
#: 左侧留白（给「开始」圆点用）
MARGIN_X = 40
MARGIN_Y = 26
#: 拖拽时吸附的网格
GRID = 8


class FlowGraphView(QWidget):
    """流程的节点图。可拖动节点、可点选；连线自动计算。"""

    changed = Signal()
    nodeSelected = Signal(str)
    nodeDoubleClicked = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        self.flow: Flow | None = None
        #: ``item_id -> (x, y)``，拖动后的位置；没在这里的用自动布局
        self._positions: dict[str, QPoint] = {}
        self._drag_id = ""
        self._drag_offset = QPoint()
        self._selected = ""
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(260)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.ArrowCursor)

    # --- 数据 ---------------------------------------------------------
    def bind(self, game: Game | None, flow: Flow | None) -> None:
        self.game = game
        self.flow = flow
        self._positions.clear()
        self._selected = ""
        self._drag_id = ""
        if flow is not None:
            # 读回上次拖到的位置
            for item in self._items():
                item_id = str(item.get("id") or "")
                x, y = item.get("_x"), item.get("_y")
                if item_id and isinstance(x, (int, float)) and isinstance(y, (int, float)):
                    self._positions[item_id] = QPoint(int(x), int(y))
        self._sync_height()
        self.update()

    def _items(self) -> list[dict]:
        if self.flow is None:
            return []
        return [i for i in self.flow.items
                if i.get("kind", "block") in ("block", "fragment")]

    def _node_rect(self, index: int, item: dict) -> QRectF:
        item_id = str(item.get("id") or "")
        pos = self._positions.get(item_id)
        if pos is None:
            x = MARGIN_X
            y = MARGIN_Y + index * (NODE_H + NODE_GAP)
        else:
            x, y = pos.x(), pos.y()
        return QRectF(x, y, NODE_W, NODE_H)

    def _node_rects(self) -> list[tuple[dict, QRectF]]:
        return [(item, self._node_rect(index, item))
                for index, item in enumerate(self._items())]

    def _sync_height(self) -> None:
        bottom = MARGIN_Y
        for _item, rect in self._node_rects():
            bottom = max(bottom, int(rect.bottom()))
        self.setFixedHeight(max(260, bottom + MARGIN_Y + NODE_GAP))

    def _node_at(self, pos: QPoint) -> str:
        for item, rect in self._node_rects():
            if rect.contains(QPointF(pos)):
                return str(item.get("id") or "")
        return ""

    def _label_of(self, item: dict) -> tuple[str, str]:
        """节点的主标题与副标题。"""
        kind = item.get("kind", "block")
        if kind == "fragment":
            return f"@{item.get('block') or '（片段）'}", "片段"
        key = str(item.get("block") or "")
        block = self.game.block_by_key(key) if self.game is not None else None
        if block is None:
            return key or "（空）", "积木不存在"
        steps = len(block.steps)
        return block.label or key, f"{key} · {steps} 步"

    # --- 绘制 ---------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        try:
            self._paint(painter)
        finally:
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        rects = self._node_rects()
        if not rects:
            painter.setPen(QColor("#6B7A90"))
            font = QFont()
            font.setPixelSize(13)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignCenter,
                             "这个流程还没有积木\n从左边积木库拖一块进来")
            return

        # 连线先画，压在节点下面
        for i in range(len(rects) - 1):
            self._paint_edge(painter, rects[i][1], rects[i + 1][1])

        # 起点圆点
        first = rects[0][1]
        start = QPointF(first.left() - MARGIN_X * 0.45, first.center().y())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#22C55E")))
        painter.drawEllipse(start, 7, 7)
        painter.setBrush(Qt.NoBrush)

        for index, (item, rect) in enumerate(rects):
            self._paint_node(painter, item, rect, index)

    def _paint_edge(self, painter: QPainter, upper: QRectF, lower: QRectF) -> None:
        """从上一个节点底部接到下一个节点顶部，画一条竖向贝塞尔 + 箭头。"""
        start = QPointF(upper.center().x(), upper.bottom())
        end = QPointF(lower.center().x(), lower.top())
        path = QPainterPath(start)
        mid_y = (start.y() + end.y()) / 2
        path.cubicTo(QPointF(start.x(), mid_y), QPointF(end.x(), mid_y), end)

        pen = QPen(QColor("#46557A"))
        pen.setWidthF(2.0)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        self._draw_arrow(painter, end, QColor("#46557A"))

    def _draw_arrow(self, painter: QPainter, tip: QPointF, color: QColor) -> None:
        size = 7.0
        head = QPolygonF([
            QPointF(tip.x(), tip.y()),
            QPointF(tip.x() - size * 0.62, tip.y() - size),
            QPointF(tip.x() + size * 0.62, tip.y() - size),
        ])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPolygon(head)
        painter.setBrush(Qt.NoBrush)

    def _paint_node(self, painter: QPainter, item: dict, rect: QRectF,
                    index: int) -> None:
        item_id = str(item.get("id") or "")
        selected = item_id == self._selected
        disabled = bool(item.get("disabled"))

        # 卡片底
        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#131A28")))
        painter.drawPath(path)

        # 边框：选中时高亮
        pen = QPen(QColor("#7B61FF") if selected else QColor("#26314A"))
        pen.setWidthF(2.0 if selected else 1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        if disabled:
            painter.setOpacity(0.45)

        # 序号徽标
        badge = QRectF(rect.left() + 10, rect.top() + 10, 22, 22)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#7B61FF") if not disabled else QColor("#3A4358")))
        painter.drawEllipse(badge)
        painter.setPen(QColor("#FFFFFF"))
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(badge, Qt.AlignCenter, str(index + 1))

        # 标题 / 副标题
        title, subtitle = self._label_of(item)
        text_left = rect.left() + 40
        text_w = rect.right() - text_left - 12
        font.setBold(True)
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(QColor("#E8EEF9"))
        painter.drawText(QRectF(text_left, rect.top() + 12, text_w, 20),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         _elide(painter, title, text_w))
        font.setBold(False)
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor("#7E8CA6"))
        painter.drawText(QRectF(text_left, rect.top() + 34, text_w, 18),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         _elide(painter, subtitle, text_w))

        if disabled:
            painter.setOpacity(1.0)
            painter.setPen(QColor("#F59E0B"))
            font.setPixelSize(10)
            painter.setFont(font)
            painter.drawText(QRectF(rect.right() - 46, rect.top() + 10, 38, 16),
                             Qt.AlignRight | Qt.AlignVCenter, "已停用")

    # --- 交互 ---------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            item_id = self._node_at(pos)
            if item_id:
                self._drag_id = item_id
                rect = next((r for i, r in self._node_rects()
                             if str(i.get("id") or "") == item_id), None)
                self._drag_offset = (pos - rect.topLeft().toPoint()) if rect else QPoint()
                self._selected = item_id
                self.nodeSelected.emit(item_id)
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
            else:
                self._selected = ""
                self.nodeSelected.emit("")
                self.update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_id:
            pos = event.position().toPoint() - self._drag_offset
            x = max(0, (pos.x() // GRID) * GRID)
            y = max(0, (pos.y() // GRID) * GRID)
            self._positions[self._drag_id] = QPoint(x, y)
            self._sync_height()
            self.update()
        else:
            self.setCursor(Qt.OpenHandCursor if self._node_at(event.position().toPoint())
                           else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_id:
            self._commit_position(self._drag_id)
            self._drag_id = ""
            self.setCursor(Qt.ArrowCursor)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        item_id = self._node_at(event.position().toPoint())
        if item_id:
            self.nodeDoubleClicked.emit(item_id)
        super().mouseDoubleClickEvent(event)

    def _commit_position(self, item_id: str) -> None:
        """把拖动后的坐标写回流程项（``_x``/``_y``，不导出到 flow.json）。"""
        if self.flow is None:
            return
        pos = self._positions.get(item_id)
        if pos is None:
            return
        for item in self._items():
            if str(item.get("id") or "") == item_id:
                item["_x"] = pos.x()
                item["_y"] = pos.y()
                self.changed.emit()
                return

    def reset_layout(self) -> None:
        """清掉手工拖动的位置，回到默认竖排。"""
        if self.flow is None:
            return
        for item in self._items():
            item.pop("_x", None)
            item.pop("_y", None)
        self._positions.clear()
        self._sync_height()
        self.update()
        self.changed.emit()


def _elide(painter: QPainter, text: str, width: float) -> str:
    """太长就截断加省略号，别画到节点外面。"""
    metrics = painter.fontMetrics()
    if metrics.horizontalAdvance(text) <= width:
        return text
    ellipsis = "…"
    result = text
    while result and metrics.horizontalAdvance(result + ellipsis) > width:
        result = result[:-1]
    return (result + ellipsis) if result else ellipsis
