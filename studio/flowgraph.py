"""流程的「图视图」：节点 = 积木，连线 = 顺序。

跟 ``FlowCanvas``（纵向列表）是**同一份数据的两个视图**，两边都能改：

* 列表里拖动 = 快捷调整顺序（画出来就是一条链）；
* 图里拖动节点、拖连线 = 精细调整，**最终都落回 ``Flow.items`` 的顺序**。

为什么不用 ``_next`` 存独立的图结构
----------------------------------
试过让 ``_next`` 当独立的真相，但那样有两个真相：列表顺序和图上的连线
一旦不一致，没人说得清到底按哪个执行。引擎 ``run_steps`` 是**按列表顺序
执行**的，所以列表才是唯一的真相，连线只是它的画法。

于是所有图操作都归约为"调整列表顺序"：

* 拖动节点到另一个节点上方 → 把它移到那个位置
* 拖连线 A→B → 把 A 移到 B 的前面（"A 之后走 B"）
* 断开连线 A→B → 把它们拆成两段（中间插入顺序分界）

节点位置 ``_x``/``_y`` 是纯排版信息，**不进 flow.json**。
"""

from __future__ import annotations

import uuid

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QPainter,
                           QPainterPath, QPen, QPolygonF)
from PySide6.QtWidgets import QMenu, QSizePolicy, QWidget

from .flowcanvas import MIME_BLOCK
from .model import Flow, Game

NODE_W = 200
NODE_H = 68
NODE_GAP = 46
MARGIN_X = 56
MARGIN_Y = 30
#: 拖拽吸附网格
GRID = 8
#: 连线的接点半径 / 命中半径
PORT_R = 5.0
PORT_HIT = 11.0
#: 悬停小按钮尺寸
MINI = 20
#: 便签节点尺寸
NOTE_W = 180
NOTE_H = 56


class FlowGraphView(QWidget):
    """节点图：多选、拖放、连线、右键菜单、快捷键、便签。

    所有编辑最终都落到 ``Flow.items`` 的顺序上，和列表视图保持一致。
    """

    changed = Signal()
    selectionChanged = Signal(list)       # 选中的 item id 列表
    nodeDoubleClicked = Signal(str)       # 编辑这块积木
    requestAddBlock = Signal(object)      # 请求插入积木（参数：插入位置 {x,y}）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        self.flow: Flow | None = None
        self._positions: dict[str, QPoint] = {}
        self.selection: list[str] = []
        self._anchor = ""
        # 拖拽状态
        self._drag_id = ""
        self._drag_offset = QPoint()
        self._drag_moved = False
        self._drag_multi_start: dict[str, QPoint] = {}
        self._press_pos = QPoint()
        # 框选
        self._brush_start: QPoint | None = None
        self._brush_current: QPoint | None = None
        self._brush_add = False
        # 连线拖拽
        self._link_from = ""
        self._link_to: QPointF | None = None
        # 选中的连线 (from, to)；None 表示没选中线
        self._selected_edge: tuple[str, str] | None = None
        # 悬停
        self._hover_id = ""
        self._mouse_pos = QPoint()
        # 剪贴板（跨流程/跨游戏）
        self._clipboard: list[dict] = []
        # 撤销栈：存整份 items 的深拷贝
        self._undo: list[list[dict]] = []
        self._redo: list[list[dict]] = []
        # 画布平移
        self._pan = QPoint(0, 0)
        self._pan_start: tuple[QPoint, QPoint] | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(280)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAcceptDrops(True)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------
    def bind(self, game: Game | None, flow: Flow | None) -> None:
        self.game = game
        self.flow = flow
        self._positions.clear()
        self.selection = []
        self._anchor = ""
        self._drag_id = ""
        self._link_from = ""
        self._hover_id = ""
        self._selected_edge = None
        self._pan = QPoint(0, 0)
        if flow is not None:
            for item in self._items():
                item_id = str(item.get("id") or "")
                x, y = item.get("_x"), item.get("_y")
                if item_id and isinstance(x, (int, float)) and isinstance(y, (int, float)):
                    self._positions[item_id] = QPoint(int(x), int(y))
        self.update()

    def _items(self) -> list[dict]:
        """参与流程的项，**按列表顺序**。备注便签不参与执行，单独拎出来。"""
        if self.flow is None:
            return []
        return [i for i in self.flow.items
                if i.get("kind", "block") in ("block", "fragment")]

    def _notes(self) -> list[dict]:
        if self.flow is None:
            return []
        return [i for i in self.flow.items if i.get("kind") == "note"]

    def _all_nodes(self) -> list[dict]:
        return self._items() + self._notes()

    def _by_id(self, item_id: str) -> dict | None:
        return next((i for i in self._all_nodes() if str(i.get("id") or "") == item_id), None)

    def _pos_of(self, item_id: str) -> QPoint:
        pos = self._positions.get(item_id)
        if pos is not None:
            return pos
        index = next((n for n, i in enumerate(self._items())
                      if str(i.get("id") or "") == item_id), 0)
        return QPoint(MARGIN_X, MARGIN_Y + index * (NODE_H + NODE_GAP))

    def _rect_of(self, item_id: str) -> QRectF:
        item = self._by_id(item_id)
        w, h = (NOTE_W, NOTE_H) if (item or {}).get("kind") == "note" else (NODE_W, NODE_H)
        pos = self._pos_of(item_id) + self._pan
        return QRectF(pos.x(), pos.y(), w, h)

    def _node_rects(self) -> list[tuple[dict, QRectF]]:
        return [(item, self._rect_of(str(item.get("id") or "")))
                for item in self._items()]

    def _node_at(self, pos: QPoint) -> str:
        for item, rect in reversed(self._node_rects() + [
                (n, self._rect_of(str(n.get("id") or ""))) for n in self._notes()]):
            if rect.contains(QPointF(pos)):
                return str(item.get("id") or "")
        return ""

    # --- 连线 = 列表相邻关系 -----------------------------------------
    def _edges(self) -> list[tuple[str, str]]:
        """相邻两项之间的连线。**就是列表顺序**，没有别的来源。"""
        items = self._items()
        return [(str(a.get("id") or ""), str(b.get("id") or ""))
                for a, b in zip(items, items[1:])]

    def _port_out(self, item_id: str) -> QPointF:
        rect = self._rect_of(item_id)
        return QPointF(rect.center().x(), rect.bottom())

    def _port_in(self, item_id: str) -> QPointF:
        rect = self._rect_of(item_id)
        return QPointF(rect.center().x(), rect.top())

    # ------------------------------------------------------------------
    # 撤销
    # ------------------------------------------------------------------
    def _snapshot(self) -> list[dict]:
        import copy
        return copy.deepcopy(self.flow.items) if self.flow is not None else []

    def _push_undo(self) -> None:
        if self.flow is None:
            return
        self._undo.append(self._snapshot())
        if len(self._undo) > 50:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self) -> None:
        if self.flow is None or not self._undo:
            return
        self._redo.append(self._snapshot())
        self.flow.items = self._undo.pop()
        self._reload_positions()
        self.changed.emit()

    def redo(self) -> None:
        if self.flow is None or not self._redo:
            return
        self._undo.append(self._snapshot())
        self.flow.items = self._redo.pop()
        self._reload_positions()
        self.changed.emit()

    def _reload_positions(self) -> None:
        self._positions.clear()
        self.selection = []
        for item in self._all_nodes():
            item_id = str(item.get("id") or "")
            x, y = item.get("_x"), item.get("_y")
            if item_id and isinstance(x, (int, float)) and isinstance(y, (int, float)):
                self._positions[item_id] = QPoint(int(x), int(y))
        self.update()
        self.selectionChanged.emit([])

    # ------------------------------------------------------------------
    # 编辑
    # ------------------------------------------------------------------
    def add_block(self, block_key: str, at: QPoint | None = None,
                  near: str = "") -> str:
        """插入一块积木。

        ``near`` 给了就把新积木插到那个节点**后面**（"在它这里插入"）；
        不给且有落点坐标时，按落点的纵向位置插进对应的顺序里——
        以前一律追加到末尾，用户在图中间右键插入，结果跑到最后去了。
        """
        if self.flow is None:
            return ""
        self._push_undo()
        item_id = uuid.uuid4().hex[:10]
        item = {"kind": "block", "block": block_key, "disabled": False, "id": item_id}
        insert_at = len(self.flow.items)
        anchor_id = near or (self._nearest_node_by_y(at) if at is not None else "")
        anchor = self._by_id(anchor_id) if anchor_id else None
        if anchor is not None and anchor in self.flow.items:
            insert_at = self.flow.items.index(anchor)
            if at is not None:
                # 落点在节点下半部 → 插到它后面
                rect = self._rect_of(str(anchor.get("id") or ""))
                if at.y() > (rect.top() - self._pan.y()) + rect.height() / 2:
                    insert_at += 1
            else:
                insert_at += 1
        self.flow.items.insert(insert_at, item)
        pos = self._snap(at) if at is not None else QPoint(
            MARGIN_X, MARGIN_Y + len(self._items()) * (NODE_H + NODE_GAP))
        self._positions[item_id] = pos
        item["_x"], item["_y"] = pos.x(), pos.y()
        self.selection = [item_id]
        self.update()
        self.selectionChanged.emit(list(self.selection))
        self.changed.emit()
        return item_id

    def _nearest_node_by_y(self, at: QPoint) -> str:
        """找落点附近最近的那个节点（按纵向距离），用来决定插到哪。"""
        best = ""
        best_dist = None
        for item, rect in self._node_rects():
            center = rect.center()
            dist = abs(center.y() - at.y())
            if rect.left() - 200 <= at.x() <= rect.right() + 200:
                if best_dist is None or dist < best_dist:
                    best, best_dist = str(item.get("id") or ""), dist
        return best

    def add_note(self, text: str = "备注", at: QPoint | None = None) -> str:
        if self.flow is None:
            return ""
        self._push_undo()
        item_id = uuid.uuid4().hex[:10]
        item = {"kind": "note", "text": text, "id": item_id}
        self.flow.items.append(item)
        pos = self._snap(at) if at is not None else QPoint(MARGIN_X + NODE_W + 60, MARGIN_Y)
        self._positions[item_id] = pos
        item["_x"], item["_y"] = pos.x(), pos.y()
        self.selection = [item_id]
        self.update()
        self.selectionChanged.emit(list(self.selection))
        self.changed.emit()
        return item_id

    def delete_selection(self) -> int:
        if self.flow is None or not self.selection:
            return 0
        self._push_undo()
        gone = set(self.selection)
        self.flow.items = [i for i in self.flow.items
                           if str(i.get("id") or "") not in gone]
        count = len(gone)
        for item_id in gone:
            self._positions.pop(item_id, None)
        self.selection = []
        self.update()
        self.selectionChanged.emit([])
        self.changed.emit()
        return count

    def duplicate_selection(self) -> int:
        """复制一份，插在原节点**后面**（顺序也跟着复制）。"""
        if self.flow is None or not self.selection:
            return 0
        import copy
        self._push_undo()
        new_ids = []
        for item_id in list(self.selection):
            item = self._by_id(item_id)
            if item is None:
                continue
            clone = copy.deepcopy(item)
            clone["id"] = uuid.uuid4().hex[:10]
            index = self.flow.items.index(item) if item in self.flow.items else len(self.flow.items)
            self.flow.items.insert(index + 1, clone)
            pos = self._pos_of(item_id) + QPoint(24, 24)
            self._positions[clone["id"]] = pos
            clone["_x"], clone["_y"] = pos.x(), pos.y()
            new_ids.append(clone["id"])
        self.selection = new_ids
        self.update()
        self.selectionChanged.emit(list(self.selection))
        self.changed.emit()
        return len(new_ids)

    def copy_selection(self) -> int:
        import copy
        self._clipboard = [copy.deepcopy(self._by_id(i))
                           for i in self.selection if self._by_id(i) is not None]
        return len(self._clipboard)

    def paste(self) -> int:
        if self.flow is None or not self._clipboard:
            return 0
        import copy
        self._push_undo()
        new_ids = []
        for row in self._clipboard:
            clone = copy.deepcopy(row)
            clone["id"] = uuid.uuid4().hex[:10]
            self.flow.items.append(clone)
            x = int(clone.get("_x") or MARGIN_X) + 32
            y = int(clone.get("_y") or MARGIN_Y) + 32
            clone["_x"], clone["_y"] = x, y
            self._positions[clone["id"]] = QPoint(x, y)
            new_ids.append(clone["id"])
        self.selection = new_ids
        self.update()
        self.selectionChanged.emit(list(self.selection))
        self.changed.emit()
        return len(new_ids)

    def toggle_disabled(self) -> None:
        self._push_undo()
        for item_id in self.selection:
            item = self._by_id(item_id)
            if item is not None and item.get("kind") != "note":
                item["disabled"] = not bool(item.get("disabled"))
        self.update()
        self.changed.emit()

    def rename(self, item_id: str, label: str) -> None:
        item = self._by_id(item_id)
        if item is None:
            return
        self._push_undo()
        if label.strip():
            item["label"] = label.strip()
        else:
            item.pop("label", None)
        self.update()
        self.changed.emit()

    def set_note_text(self, item_id: str, text: str) -> None:
        item = self._by_id(item_id)
        if item is None or item.get("kind") != "note":
            return
        self._push_undo()
        item["text"] = text
        self.update()
        self.changed.emit()

    def move_before(self, item_id: str, target_id: str) -> None:
        """把 ``item_id`` 移到 ``target_id`` **前面**——这就是"连线 A→B"的含义。"""
        if self.flow is None or item_id == target_id:
            return
        item = self._by_id(item_id)
        target = self._by_id(target_id)
        if item is None or target is None or item not in self.flow.items or target not in self.flow.items:
            return
        self._push_undo()
        self.flow.items.remove(item)
        index = self.flow.items.index(target)
        self.flow.items.insert(index, item)
        self.update()
        self.changed.emit()

    def move_to_index(self, item_id: str, index: int) -> None:
        if self.flow is None:
            return
        item = self._by_id(item_id)
        if item is None or item not in self.flow.items:
            return
        self._push_undo()
        self.flow.items.remove(item)
        index = max(0, min(index, len(self.flow.items)))
        self.flow.items.insert(index, item)
        self.update()
        self.changed.emit()

    def tidy_layout(self) -> None:
        """一键排整齐：按列表顺序竖排成一条链。"""
        if self.flow is None or not self._items():
            return
        self._push_undo()
        for n, item_id in enumerate(str(i.get("id") or "") for i in self._items()):
            pos = QPoint(MARGIN_X, MARGIN_Y + n * (NODE_H + NODE_GAP))
            self._positions[item_id] = pos
            item = self._by_id(item_id)
            if item is not None:
                item["_x"], item["_y"] = pos.x(), pos.y()
        note_x = MARGIN_X + NODE_W + 60
        for n, item in enumerate(self._notes()):
            pos = QPoint(note_x, MARGIN_Y + n * (NOTE_H + 20))
            self._positions[str(item.get("id") or "")] = pos
            item["_x"], item["_y"] = pos.x(), pos.y()
        self.update()
        self.changed.emit()

    def reset_layout(self) -> None:
        if self.flow is None:
            return
        self._push_undo()
        for item in self._all_nodes():
            item.pop("_x", None)
            item.pop("_y", None)
        self._positions.clear()
        self.update()
        self.changed.emit()

    def _snap(self, pos: QPoint) -> QPoint:
        return QPoint(max(0, (pos.x() // GRID) * GRID),
                      max(0, (pos.y() // GRID) * GRID))


    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------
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
                             "这个流程还没有节点\n从左边拖积木进来，或双击空白处")
            return

        # 连线
        for src, dst in self._edges():
            self._paint_edge(painter, src, dst)
        # 正在拖的连线
        if self._link_from and self._link_to is not None:
            pen = QPen(QColor("#7B61FF"))
            pen.setWidthF(2.2)
            pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            start = self._port_out(self._link_from)
            painter.drawPath(self._link_path(start, self._link_to))

        # 起点圆点（挂在列表第一个节点上）
        items = self._items()
        if items:
            rect = self._rect_of(str(items[0].get("id") or ""))
            start = QPointF(rect.left() - 22, rect.center().y())
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor("#22C55E")))
            painter.drawEllipse(start, 7, 7)
            painter.setBrush(Qt.NoBrush)

        for index, (item, rect) in enumerate(rects):
            if item.get("kind") == "note":
                self._paint_note(painter, item, rect)
            else:
                self._paint_node(painter, item, rect, index)

        # 框选矩形（最后画，压在最上面）
        if self._brush_start is not None and self._brush_current is not None:
            box = QRectF(QPointF(self._brush_start),
                         QPointF(self._brush_current)).normalized()
            fill = QColor("#7B61FF")
            fill.setAlpha(38)
            painter.setPen(QPen(QColor("#7B61FF"), 1.4, Qt.DashLine))
            painter.setBrush(QBrush(fill))
            painter.drawRect(box)
            painter.setBrush(Qt.NoBrush)

    def _link_path(self, start: QPointF, end: QPointF) -> QPainterPath:
        """从出点竖直落下、从入点竖直接入的三次贝塞尔。

        控制点都取各自端点的 x，保证"出门竖直、进屋竖直"。
        两端横向错得远、纵向又错得少时，纯竖直控制点会把线拉成又宽又扁的
        S 形，贴着两个节点的**侧边**走、甚至压到边框上。这时把纵向控制
        距离拉长（至少到两节点间距的一半），曲线就会绕到节点外面去，
        不会刮到边框。

        纵向几乎齐平时（并排两个节点），中点本来就是横着走的，
        得给控制点一个最小竖直偏移，否则退化成一条斜线穿过节点。
        """
        path = QPainterPath(start)
        dy = end.y() - start.y()
        dx = abs(end.x() - start.x())
        if abs(dy) >= 24:
            mid = (start.y() + end.y()) / 2
            if dx > dy * 1.6:
                # 横向远大于纵向：把控制点往外拉，让线绕开节点侧边
                reach = max(abs(dy) / 2, NODE_GAP)
                c1 = QPointF(start.x(), start.y() + reach)
                c2 = QPointF(end.x(), end.y() - reach)
            else:
                c1 = QPointF(start.x(), mid)
                c2 = QPointF(end.x(), mid)
        else:
            drop = 40.0
            c1 = QPointF(start.x(), start.y() + drop)
            c2 = QPointF(end.x(), end.y() - drop)
        path.cubicTo(c1, c2, end)
        return path

    def _paint_edge(self, painter: QPainter, src: str, dst: str) -> None:
        start = self._port_out(src)
        end = self._port_in(dst)
        selected = self._selected_edge == (src, dst)
        color = QColor("#7B61FF") if selected else QColor("#46557A")
        pen = QPen(color)
        pen.setWidthF(3.2 if selected else 1.8)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._link_path(start, end))
        self._draw_arrow(painter, end, color)

    def _draw_arrow(self, painter: QPainter, tip: QPointF, color: QColor) -> None:
        """箭头扎进入点：三角形尖端落在 ``tip``，底边在它**上方**。

        入点都在节点顶边上，线从上方下来扎进去，所以底边在上面。
        原来把三角形画成"底边在 tip、尖朝上"，看起来像从节点里往外飞。
        """
        size = 7.0
        head = QPolygonF([QPointF(tip.x(), tip.y()),
                          QPointF(tip.x() - size * 0.62, tip.y() - size),
                          QPointF(tip.x() + size * 0.62, tip.y() - size)])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPolygon(head)
        painter.setBrush(Qt.NoBrush)

    def _paint_node(self, painter: QPainter, item: dict, rect: QRectF,
                    index: int) -> None:
        item_id = str(item.get("id") or "")
        selected = item_id in self.selection
        disabled = bool(item.get("disabled"))
        hovered = item_id == self._hover_id

        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#131A28")))
        painter.drawPath(path)
        pen = QPen(QColor("#7B61FF") if selected else
                   (QColor("#3C4A6B") if hovered else QColor("#26314A")))
        pen.setWidthF(2.0 if selected else 1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        if disabled:
            painter.setOpacity(0.45)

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

        title, subtitle = self._label_of(item)
        text_left = rect.left() + 40
        text_w = rect.right() - text_left - 12
        font.setBold(True)
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(QColor("#E8EEF9"))
        painter.drawText(QRectF(text_left, rect.top() + 12, text_w, 20),
                         Qt.AlignLeft | Qt.AlignVCenter, _elide(painter, title, text_w))
        font.setBold(False)
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor("#7E8CA6"))
        painter.drawText(QRectF(text_left, rect.top() + 34, text_w, 18),
                         Qt.AlignLeft | Qt.AlignVCenter, _elide(painter, subtitle, text_w))

        # 出边接点
        port = self._port_out(item_id)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#7B61FF") if hovered else QColor("#3C4A6B")))
        painter.drawEllipse(port, PORT_R, PORT_R)
        painter.setBrush(Qt.NoBrush)

        if disabled:
            painter.setOpacity(1.0)
            painter.setPen(QColor("#F59E0B"))
            font.setPixelSize(10)
            painter.setFont(font)
            painter.drawText(QRectF(rect.right() - 46, rect.top() + 10, 38, 16),
                             Qt.AlignRight | Qt.AlignVCenter, "已停用")

        # 悬停小按钮（编辑 / 删除）
        if hovered:
            self._paint_mini_buttons(painter, rect, disabled)

    def _mini_rects(self, rect: QRectF) -> dict[str, QRectF]:
        top = rect.top() - MINI - 6
        return {
            "edit": QRectF(rect.right() - MINI * 2 - 6, top, MINI, MINI),
            "delete": QRectF(rect.right() - MINI, top, MINI, MINI),
        }

    def _paint_mini_buttons(self, painter: QPainter, rect: QRectF, disabled: bool) -> None:
        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        for name, box in self._mini_rects(rect).items():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor("#7B61FF") if name == "edit"
                                    else QColor("#EF4444")))
            painter.drawRoundedRect(box, 5, 5)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(box, Qt.AlignCenter, "✎" if name == "edit" else "✕")

    def _paint_note(self, painter: QPainter, item: dict, rect: QRectF) -> None:
        item_id = str(item.get("id") or "")
        selected = item_id in self.selection
        path = QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#2A2416")))
        painter.drawPath(path)
        pen = QPen(QColor("#F59E0B") if selected else QColor("#5C4A1E"))
        pen.setWidthF(2.0 if selected else 1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        font = QFont()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor("#E8D9A8"))
        text = str(item.get("text") or "备注")
        painter.drawText(rect.adjusted(10, 8, -10, -8),
                         Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                         _elide_block(painter, text, rect.width() - 20, 3))

    # ------------------------------------------------------------------
    # 标签
    # ------------------------------------------------------------------
    def _label_of(self, item: dict) -> tuple[str, str]:
        kind = item.get("kind", "block")
        if kind == "note":
            return "备注", ""
        if kind == "fragment":
            return f"@{item.get('block') or '（片段）'}", "片段"
        key = str(item.get("block") or "")
        block = self.game.block_by_key(key) if self.game is not None else None
        own = str(item.get("label") or "").strip()
        if block is None:
            return own or key or "（空）", "积木不存在"
        title = own or (block.label or "").strip() or key
        return title, self._subtitle(item, block)

    def _subtitle(self, item: dict, block) -> str:
        names = self._real_step_names(item, block)
        if not names:
            return f"{len(block.steps)} 步"
        if len(names) <= 2:
            return " → ".join(names)
        return f"{' → '.join(names[:2])} 等 {len(names)} 步"

    def _real_step_names(self, item: dict, block) -> list[str]:
        raw = [s.name.strip() for s in block.steps if s.name.strip()]
        if self.flow is None or self.game is None:
            return raw
        try:
            steps = self._expand_one(item)
        except Exception:  # noqa: BLE001
            return raw
        names = [s.name.strip() for s in steps if s.name.strip()]
        return names or raw

    def _expand_one(self, item: dict) -> list:
        from .model import Flow

        probe = Flow(key=self.flow.key, label=self.flow.label, items=[dict(item)])
        saved = self.game.flows
        self.game.flows = [*(f for f in saved if f is not self.flow), probe]
        try:
            return self.game.expanded_steps(probe)
        finally:
            self.game.flows = saved

    # ------------------------------------------------------------------
    # 交互
    # ------------------------------------------------------------------
    def _mini_at(self, pos: QPoint) -> tuple[str, str]:
        """命中了哪个节点的哪个小按钮。

        不能只查 ``_hover_id``：鼠标第一次进到按钮上时 hover 状态可能还没更新，
        直接按坐标把所有节点的小按钮区域扫一遍更可靠。
        """
        for item in self._items():
            node_id = str(item.get("id") or "")
            for name, box in self._mini_rects(self._rect_of(node_id)).items():
                if box.contains(QPointF(pos)):
                    return node_id, name
        return "", ""

    def _port_hit(self, pos: QPoint) -> tuple[str, str]:
        """命中了哪个接点。返回 ``(节点id, in|out)``。"""
        for item in self._items():
            if item.get("kind") == "note":
                continue
            item_id = str(item.get("id") or "")
            out = self._port_out(item_id)
            if (QPointF(pos) - out).manhattanLength() < PORT_HIT * 2:
                return item_id, "out"
            inn = self._port_in(item_id)
            if (QPointF(pos) - inn).manhattanLength() < PORT_HIT * 2:
                return item_id, "in"
        return "", ""

    def _edge_at(self, pos: QPoint) -> tuple[str, str] | None:
        """点到某条连线了吗。返回 ``(from, to)``。

        采样点必须和 ``_link_path`` 画的是同一条曲线（竖直三次贝塞尔），
        以前按直线插值算，点和线画的位置对不上，点不准。
        """
        point = QPointF(pos)
        for src, dst in self._edges():
            path = self._link_path(self._port_out(src), self._port_in(dst))
            for step in range(1, 25):
                p = path.pointAtPercent(step / 24)
                if (point - p).manhattanLength() < 9:
                    return (src, dst)
        return None

    def delete_selected_edge(self) -> bool:
        """删掉当前选中的连线 = 让两端不再相邻。"""
        edge = self._selected_edge
        if edge is None or self.flow is None:
            return False
        src, dst = edge
        src_item = self._by_id(src)
        dst_item = self._by_id(dst)
        if src_item is None or dst_item is None:
            self._selected_edge = None
            return False
        self._push_undo()
        # 把 dst 挪到 src 前面：src 和 dst 就不相邻了（等于剪断这条线）
        self.flow.items.remove(dst_item)
        index = self.flow.items.index(src_item)
        self.flow.items.insert(index, dst_item)
        self._selected_edge = None
        self.update()
        self.changed.emit()
        return True

    def detach_after(self, item_id: str) -> None:
        """断开这个节点**之后**的连线：把它挪到列表末尾，后面就没邻居了。

        连线就是列表相邻关系，所以"删掉一条 A→B 的线"= 让 A 和 B 不相邻。
        最直观的做法是把 A 挪到末尾（它后面就没有连线了）。
        """
        if self.flow is None:
            return
        item = self._by_id(item_id)
        if item is None or item not in self.flow.items:
            return
        self._push_undo()
        self.flow.items.remove(item)
        self.flow.items.append(item)
        self.update()
        self.changed.emit()

    def detach_before(self, item_id: str) -> None:
        """断开这个节点**之前**的连线：把它挪到列表最前面。"""
        if self.flow is None:
            return
        item = self._by_id(item_id)
        if item is None or item not in self.flow.items:
            return
        self._push_undo()
        self.flow.items.remove(item)
        self.flow.items.insert(0, item)
        self.update()
        self.changed.emit()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if event.button() == Qt.LeftButton:
            # 小按钮
            node_id, btn = self._mini_at(pos)
            if node_id:
                if btn == "edit":
                    self.nodeDoubleClicked.emit(node_id)
                elif btn == "delete":
                    self.selection = [node_id]
                    self.delete_selection()
                return
            # 点到连线 → 选中这条线（Delete 可删）
            edge = self._edge_at(pos)
            if edge is not None:
                self._selected_edge = edge
                self.selection = []
                self.selectionChanged.emit([])
                self.update()
                return
            self._selected_edge = None
            # 接点 → 拖连线
            port_id, side = self._port_hit(pos)
            if port_id and side == "out":
                self._link_from = port_id
                self._link_to = QPointF(pos)
                self.update()
                return
            item_id = self._node_at(pos)
            if item_id:
                if event.modifiers() & Qt.ControlModifier:
                    if item_id in self.selection:
                        self.selection.remove(item_id)
                    else:
                        self.selection.append(item_id)
                    self._anchor = item_id
                elif event.modifiers() & Qt.ShiftModifier and self._anchor:
                    ids = [str(i.get("id") or "") for i in self._items()]
                    if self._anchor in ids and item_id in ids:
                        a, b = sorted((ids.index(self._anchor), ids.index(item_id)))
                        self.selection = ids[a:b + 1]
                elif item_id not in self.selection:
                    self.selection = [item_id]
                    self._anchor = item_id
                self._drag_id = item_id
                self._press_pos = pos
                self._drag_moved = False
                self._drag_offset = pos - self._rect_of(item_id).topLeft().toPoint()
                self._drag_multi_start = {
                    i: self._pos_of(i) for i in self.selection}
                self.setCursor(Qt.ClosedHandCursor)
                self.update()
                self.selectionChanged.emit(list(self.selection))
                return
        if event.button() == Qt.MiddleButton:
            self._pan_start = (pos, QPoint(self._pan))
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() == Qt.LeftButton:
            # 左键点到空白 → 开始框选
            self._selected_edge = None
            self._brush_start = pos
            self._brush_current = pos
            self._brush_add = bool(event.modifiers() & Qt.ControlModifier)
            if not self._brush_add:
                self.selection = []
                self.selectionChanged.emit([])
            self.update()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._link_from:
            self._link_to = QPointF(pos)
            self.update()
            return
        if self._drag_id:
            if (pos - self._press_pos).manhattanLength() > 3:
                self._drag_moved = True
            delta = pos - self._press_pos
            for node_id, start in self._drag_multi_start.items():
                target = self._snap(start + delta)
                self._positions[node_id] = target
                item = self._by_id(node_id)
                if item is not None:
                    item["_x"], item["_y"] = target.x(), target.y()
            self.update()
            return
        if self._pan_start is not None:
            origin, pan0 = self._pan_start
            self._pan = pan0 + (pos - origin)
            self.update()
            return
        if self._brush_start is not None:
            self._brush_current = pos
            self.update()
            return
        # 悬停：先把鼠标位置记下来，小按钮和节点都按它判断
        self._mouse_pos = pos
        hover_id = self._hover_target_at(pos)
        if hover_id != self._hover_id:
            self._hover_id = hover_id
            self.update()
        if self._port_hit(pos)[0]:
            self.setCursor(Qt.CrossCursor)
        elif hover_id:
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def _hover_target_at(self, pos: QPoint) -> str:
        """鼠标所在的节点——**包括它上方的悬停小按钮区域**。

        小按钮画在节点外面（``rect.top() - 26``），如果只认节点矩形，
        鼠标一移到按钮上 hover 就断了，按钮当场消失，永远点不到。
        """
        item_id = self._node_at(pos)
        if item_id:
            return item_id
        for item in self._items():
            node_id = str(item.get("id") or "")
            rect = self._rect_of(node_id)
            zone = QRectF(rect.left(), rect.top() - MINI - 8, rect.width(), MINI + 10)
            if zone.contains(QPointF(pos)):
                return node_id
        return ""

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._link_from:
            target = self._node_at(pos)
            if target and target != self._link_from:
                # "连一条 A→B 的线" = 把 A 挪到 B 前面，让它们相邻
                self.move_before(self._link_from, target)
            self._link_from = ""
            self._link_to = None
            self.update()
            return
        if self._drag_id:
            if self._drag_moved:
                # 拖到别的节点上方 → 按落点调整列表顺序（连线跟着变）
                self._reorder_by_drop(self._drag_id, pos)
                self.changed.emit()
            self._drag_id = ""
            self._drag_multi_start = {}
            self.setCursor(Qt.ArrowCursor)
            return
        if getattr(self, "_pan_start", None) is not None:
            self._pan_start = None
            self.setCursor(Qt.ArrowCursor)
            return
        if self._brush_start is not None:
            # 一次都没移动过时 _brush_current 是 None；getattr 的默认值
            # 在这种情况下不生效（属性存在、值是 None），会炸 QPointF(None)
            current = self._brush_current if self._brush_current is not None else pos
            box = QRectF(QPointF(self._brush_start), QPointF(current)).normalized()
            picked = [str(i.get("id") or "") for i, rect in self._node_rects()
                      if box.intersects(rect)]
            if box.width() > 4 or box.height() > 4:
                if self._brush_add:
                    self.selection = list(dict.fromkeys(self.selection + picked))
                else:
                    self.selection = picked
                self.selectionChanged.emit(list(self.selection))
            self._brush_start = None
            self._brush_current = None
            self.update()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        item_id = self._node_at(pos)
        if item_id:
            item = self._by_id(item_id)
            if item is not None and item.get("kind") != "note":
                self.nodeDoubleClicked.emit(item_id)
            return
        # 双击空白 → 请求插入积木
        self.requestAddBlock.emit({"x": pos.x() - self._pan.x(),
                                   "y": pos.y() - self._pan.y()})

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.ControlModifier)
        if key in (Qt.Key_Delete, Qt.Key_Backspace):
            if self._selected_edge is not None:
                self.delete_selected_edge()
            else:
                self.delete_selection()
        elif ctrl and key == Qt.Key_A:
            self.selection = [str(i.get("id") or "") for i in self._items()]
            self.selectionChanged.emit(list(self.selection))
            self.update()
        elif ctrl and key == Qt.Key_C:
            self.copy_selection()
        elif ctrl and key == Qt.Key_V:
            self.paste()
        elif ctrl and key == Qt.Key_D:
            self.duplicate_selection()
        elif ctrl and key == Qt.Key_Z:
            self.undo()
        elif ctrl and key == Qt.Key_Y:
            self.redo()
        elif key == Qt.Key_Escape:
            self.selection = []
            self.selectionChanged.emit([])
            self.update()
        elif key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            step = GRID * 4
            dx = -step if key == Qt.Key_Left else (step if key == Qt.Key_Right else 0)
            dy = -step if key == Qt.Key_Up else (step if key == Qt.Key_Down else 0)
            for node_id in self.selection:
                pos = self._pos_of(node_id) + QPoint(dx, dy)
                pos = QPoint(max(0, pos.x()), max(0, pos.y()))
                self._positions[node_id] = pos
                item = self._by_id(node_id)
                if item is not None:
                    item["_x"], item["_y"] = pos.x(), pos.y()
            self.update()
            self.changed.emit()
        else:
            super().keyPressEvent(event)

    # --- 右键菜单 -----------------------------------------------------
    def _selected_items(self) -> list[dict]:
        return [i for i in self._items() if str(i.get("id") or "") in self.selection]

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        pos = event.pos()
        item_id = self._node_at(pos)
        if item_id and item_id not in self.selection:
            self.selection = [item_id]
            self.selectionChanged.emit(list(self.selection))
            self.update()
        menu = QMenu(self)
        count = len(self.selection)
        if count == 1:
            item = self._by_id(self.selection[0]) or {}
            if item.get("kind") == "note":
                menu.addAction("编辑备注…", lambda: self._ask_note(item))
            else:
                menu.addAction("编辑积木…", lambda: self.nodeDoubleClicked.emit(self.selection[0]))
                menu.addAction("重命名…", lambda: self._ask_rename(self.selection[0]))
                label = "启用" if item.get("disabled") else "停用"
                menu.addAction(label, self.toggle_disabled)
            menu.addSeparator()
        if count >= 1:
            menu.addAction(f"复制 ({count})", self.duplicate_selection)
            menu.addAction(f"剪切 ({count})", self._cut)
            menu.addAction(f"删除 ({count})", self.delete_selection)
            menu.addSeparator()
        menu.addAction("粘贴", self.paste)
        menu.addSeparator()
        menu.addAction("在此插入积木…", lambda: self.requestAddBlock.emit(
            {"x": pos.x() - self._pan.x(), "y": pos.y() - self._pan.y()}))
        menu.addAction("添加备注便签", lambda: self.add_note(
            "在这里写备注", QPoint(pos.x() - self._pan.x(), pos.y() - self._pan.y())))
        menu.addSeparator()
        menu.addAction("全选", lambda: self._select_all())
        menu.addAction("自动整理布局", self.tidy_layout)
        menu.addAction("恢复默认布局", self.reset_layout)
        if self._undo:
            menu.addAction("撤销", self.undo)
        if self._redo:
            menu.addAction("重做", self.redo)
        menu.exec(event.globalPos())

    def _cut(self) -> None:
        self.copy_selection()
        self.delete_selection()

    def _reorder_by_drop(self, item_id: str, drop_pos: QPoint) -> None:
        """松手时按落点决定插入到列表哪个位置。

        落到某节点**上半部** → 插到它前面；**下半部** → 插到它后面。
        落点在空白处就保持原地不动（纯视觉摆放，不改顺序）。
        """
        target = self._node_at(drop_pos)
        if not target or target == item_id:
            return
        item = self._by_id(item_id)
        target_item = self._by_id(target)
        if item is None or target_item is None:
            return
        if item.get("kind") == "note" or target_item.get("kind") == "note":
            return
        rect = self._rect_of(target)
        after = drop_pos.y() > rect.center().y()
        old = self.flow.items.index(item)
        self.flow.items.remove(item)
        index = self.flow.items.index(target_item)
        new = index + (1 if after else 0)
        if new == old:
            # 顺序没变，别压撤销栈（否则一次次拖拽把栈塞满，撤销要按很多下）
            self.flow.items.insert(old, item)
            return
        self._push_undo()
        self.flow.items.insert(new, item)
        self.changed.emit()

    def _select_all(self) -> None:
        self.selection = [str(i.get("id") or "") for i in self._all_nodes()]
        self.selectionChanged.emit(list(self.selection))
        self.update()

    def _ask_rename(self, item_id: str) -> None:
        from PySide6.QtWidgets import QInputDialog

        item = self._by_id(item_id) or {}
        current = str(item.get("label") or "")
        text, ok = QInputDialog.getText(self, "重命名节点",
                                        "这在本流程里叫什么（留空用积木原名）：", text=current)
        if ok:
            self.rename(item_id, text)

    def _ask_note(self, item: dict) -> None:
        from PySide6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getMultiLineText(self, "编辑备注", "备注内容：",
                                                 str(item.get("text") or ""))
        if ok:
            self.set_note_text(str(item.get("id") or ""), text)

    # --- 拖放 ---------------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MIME_BLOCK):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MIME_BLOCK):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802
        if not event.mimeData().hasFormat(MIME_BLOCK) or self.flow is None:
            super().dropEvent(event)
            return
        import json

        try:
            payload = json.loads(
                bytes(event.mimeData().data(MIME_BLOCK)).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            super().dropEvent(event)
            return
        block_key = str(payload.get("block") or "")
        if not block_key:
            super().dropEvent(event)
            return
        pos = event.position().toPoint()
        # _rect_of 已经含 _pan；这里传给 add_block 的是**画布坐标**，
        # 要减掉平移量，否则平移过之后落点会偏。
        self.add_block(block_key, QPoint(pos.x() - self._pan.x(),
                                         pos.y() - self._pan.y()))
        self.refresh_size()
        event.acceptProposedAction()

    def wheelEvent(self, event) -> None:  # noqa: N802
        """交给外面的 QScrollArea 滚。

        原来自己维护 ``_pan`` 累加，滚几下坐标就跑到很远，
        节点跑出可视区再也滚不回来（没有任何边界）。这里交还事件，
        让滚动区按内容高度正常滚；画布高度由内容算出来（见 _content_height）。
        """
        event.ignore()

    def _content_height(self) -> int:
        """所有节点下边界 + 余量，给外层滚动区定高度。"""
        bottom = MARGIN_Y
        for item in self._all_nodes():
            bottom = max(bottom, int(self._rect_of(str(item.get("id") or "")).bottom()))
        return max(320, bottom + MARGIN_Y + 40)

    def refresh_size(self) -> None:
        """内容变化后调整自身高度，让滚动区知道要滚多远。"""
        self.setMinimumHeight(self._content_height())
        self.update()


def _elide(painter: QPainter, text: str, width: float) -> str:
    metrics = painter.fontMetrics()
    if metrics.horizontalAdvance(text) <= width:
        return text
    result = text
    while result and metrics.horizontalAdvance(result + "…") > width:
        result = result[:-1]
    return (result + "…") if result else "…"


def _elide_block(painter: QPainter, text: str, width: float, lines: int) -> str:
    """粗略按行数截断长备注。"""
    metrics = QFontMetrics(painter.font())
    per_line = max(1, int(width / max(1, metrics.averageCharWidth())))
    limit = per_line * lines
    flat = text.replace("\n", " ")
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"
