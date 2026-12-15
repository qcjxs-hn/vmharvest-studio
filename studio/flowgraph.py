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
from PySide6.QtWidgets import QMenu, QScrollArea, QSizePolicy, QWidget

from .flowcanvas import MIME_BLOCK
from .model import Flow, Game, flow_item_names, resolve_jump_target

NODE_W = 200
NODE_H = 68
NODE_GAP = 46
#: 同一层里左右并排两个节点之间的横向间隙。分支两条出路各连一块积木时
#: 它们落在同一层，宽一点才看得清是"分叉"而不是挤在一起。
NODE_COL_GAP = 70
#: 节点左边距。要比 MARGIN_X 大得多：跳转线要从节点左侧绕一条走廊过去
#: （未命中直接跳过好几步时，直线会压在中间节点上）。留 110px 让走廊有地方走。
MARGIN_X = 110
#: 顶部留白。要装得下节点右上角那两个悬停小按钮（MINI + MINI_GAP = 34px），
#: 否则第一个节点的按钮会跑到画布外，看得见却点不到。
MARGIN_Y = 30 + 26 + 8
#: 拖拽吸附网格
GRID = 8
#: 连线的接点半径 / 命中半径
PORT_R = 6.5
#: 出点命中半径。出点长在节点底边、离相邻节点很近，半径太大会挡住"点连线"。
PORT_HIT = 16.0
#: 入点命中半径。入点周围通常空着，放大一些，用户拖线过来才容易对上。
IN_HIT = 26.0
#: 悬停小按钮尺寸。以前 20px，用户反馈"很难点到"——太小了。
#: 26px 接近常见工具栏按钮大小，眼睛看着舒服，鼠标也好落。
MINI = 26
#: 小按钮的命中容差：在按钮矩形外再放宽这么多像素也算点中。
MINI_SLOP = 6.0
#: 小按钮离开节点顶边的距离
MINI_GAP = 8
#: 便签节点尺寸
NOTE_W = 180
NOTE_H = 56


class FlowGraphView(QWidget):
    """节点图：多选、拖放、连线、右键菜单、快捷键、便签。

    所有编辑最终都落到 ``Flow.items`` 的顺序上，和列表视图保持一致。
    """

    changed = Signal()
    selectionChanged = Signal(list)       # 选中的 item id 列表
    nodeDoubleClicked = Signal(str)       # 编辑这一项在本流程里的参数（item id）
    requestAddBlock = Signal(object)      # 请求插入积木（参数：插入位置 {x,y}）
    #: 图里要告诉用户一句话：``(文本, 级别)``，级别 ok/warn/info
    message = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        self.flow: Flow | None = None
        self._positions: dict[str, QPoint] = {}
        self._paint_nodes: dict[str, dict] | None = None
        self._paint_steps: dict[int, list] | None = None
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
        #: 拖着的是分支的哪个出口（``then`` / ``else``；普通出点为空串）。
        #: 用户从左边那个口拉线，就只画左边那根，另一个口不动。
        self._link_side = ""
        #: 拖入点重连时：被拖的那个"下游"节点
        self._relink_to = ""
        # 选中的连线 (from, to)；None 表示没选中线
        self._selected_edge: tuple[str, str] | None = None
        # 悬停
        self._hover_id = ""
        self._mouse_pos = QPoint()
        self._tail_hover = False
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
        self._link_to = None
        self._link_side = ""
        self._relink_to = ""
        self._hover_id = ""
        self._selected_edge = None
        self._tail_hover = False
        self._pan = QPoint(0, 0)
        if flow is not None:
            for item in self._all_nodes():
                item_id = str(item.get("id") or "")
                x, y = item.get("_x"), item.get("_y")
                if item_id and isinstance(x, (int, float)) and isinstance(y, (int, float)):
                    self._positions[item_id] = QPoint(int(x), int(y))
            for item in self._floating():
                item_id = str(item.get("id") or "")
                if item_id and item_id not in self._positions:
                    self._positions[item_id] = self._pos_of(item_id)
        self.update()

    def _items(self) -> list[dict]:
        """参与执行的积木和片段，按列表顺序排列。"""
        if self.flow is None:
            return []
        return [item for item in self.flow.items
                if item.get("kind", "block") in ("block", "fragment")]

    def _notes(self) -> list[dict]:
        if self.flow is None:
            return []
        return [i for i in self.flow.items if i.get("kind") == "note"]

    def _floating(self) -> list[dict]:
        """还没接进流程的积木（画成虚线框，不执行）。

        和 ``_items()`` 一样挡脏数据：已经在 ``flow.items`` 里出现的不算游离，
        否则会画出"有编号的虚线框"这种自相矛盾的状态。

        游离积木**可以先连一根线**（用户常先画好"游离积木 → 流程节点"再把它
        接进去）。真正接进流程的条件见 ``_floating_ready_to_join()``：
        入点能摸到流程、出点有下文。
        """
        if self.flow is None:
            return []
        in_flow = {str(i.get("id") or "") for i in self.flow.items}
        return [i for i in self.flow.floating
                if str(i.get("id") or "") not in in_flow]

    def _is_isolated(self, item_id: str) -> bool:
        """入点和出点**都没连**吗？（真正孤零零的一块积木）"""
        if self.flow is None:
            return False
        for edge in self.flow.link_edges():
            if edge[0] == item_id or edge[1] == item_id:
                return False
        return True

    def is_isolated_block(self, item_id: str) -> bool:
        """流程里的这块积木是不是**掉线了**（入点和出点都没线）。

        和 ``_is_isolated`` 的区别是"在哪"：

        * ``_is_isolated`` 只看连线，游离积木也算；
        * 这里问的是"它还在流程里、但已经没有任何连线"——也就是用户
          说的"删了线之后留在流程列表里的那一块"。它在列表里、
          有编号，但**不会被执行**（``run_order()`` 从没有上游的那块
          开始顺着连线走，走不到它）。

        这个状态以前是隐形的：用户删完线，看着列表里还在、以为还会跑。
        """
        if self.flow is None or item_id not in {
                str(i.get("id") or "") for i in self.flow.items}:
            return False
        return self._is_isolated(item_id)

    def unattached_ids(self) -> list[str]:
        """流程里**掉线**的那几块（入点出点都没连），按流程顺序。

        它们虽然在 ``items`` 里，但 ``run_order()`` 走不到，导出时会被
        「按 run_order 写」的逻辑跳过——界面必须把这个事实说出来，
        否则用户以为改了、其实推出去的脚本里根本没有它。
        """
        if self.flow is None:
            return []
        return [str(i.get("id") or "") for i in self.flow.items
                if self.is_isolated_block(str(i.get("id") or ""))]

    def _all_nodes(self) -> list[dict]:
        return self._items() + self._notes() + self._floating()

    def _by_id(self, item_id: str) -> dict | None:
        if self._paint_nodes is not None:
            return self._paint_nodes.get(item_id)
        return next((i for i in self._all_nodes() if str(i.get("id") or "") == item_id), None)

    def _pos_of(self, item_id: str) -> QPoint:
        pos = self._positions.get(item_id)
        if pos is not None:
            return pos
        # 没有存过位置：流程节点按顺序往下排；游离积木和备注摆到右边，
        # 一眼能看出"这帮人还没接进流程"
        for index, i in enumerate(self._items()):
            if str(i.get("id") or "") == item_id:
                return QPoint(MARGIN_X, MARGIN_Y + index * (NODE_H + NODE_GAP))
        for index, i in enumerate(self._floating()):
            if str(i.get("id") or "") == item_id:
                return QPoint(MARGIN_X + NODE_W + 80,
                              MARGIN_Y + index * (NODE_H + NODE_GAP))
        return QPoint(MARGIN_X + NODE_W + 80, MARGIN_Y)

    def _rect_of(self, item_id: str) -> QRectF:
        item = self._by_id(item_id)
        w, h = (NOTE_W, NOTE_H) if (item or {}).get("kind") == "note" else (NODE_W, NODE_H)
        pos = self._pos_of(item_id) + self._pan
        return QRectF(pos.x(), pos.y(), w, h)

    def _node_rects(self) -> list[tuple[dict, QRectF]]:
        return [(item, self._rect_of(str(item.get("id") or "")))
                for item in self._items()]

    def _node_at(self, pos: QPoint) -> str:
        """命中的节点 id（流程节点 / 备注 / 游离积木都算）。"""
        for item in reversed(self._all_nodes()):
            item_id = str(item.get("id") or "")
            if self._rect_of(item_id).contains(QPointF(pos)):
                return item_id
        return ""

    # --- 连线 ---------------------------------------------------------
    def _edges(self) -> list[tuple[str, str]]:
        """画在图上的连线对 ``(from, to)``。

        照 AntV G6 的数据模型：**连线是独立数据**（存在 ``flow.edges``），
        不是"两项相邻"推导出来的。所以：

        * 删线 = 从 ``flow.edges`` 里删一条，节点/顺序/位置全都不动
        * 加线 = 往 ``flow.edges`` 里加一条
        * 老数据没有 ``_edges`` → ``ensure_edges()`` 按列表顺序生成一条链

        分支的跳转线（``then_to`` / ``else_to``）单独叠加在上面。
        """
        if self.flow is not None:
            self.flow.ensure_edges()
        seen: set[tuple[str, str]] = set()
        result: list[tuple[str, str]] = []

        # 1) 用户维护的连线（分支连线可能带第三位出口名，这里只要端点）
        if self.flow is not None:
            for edge in self.flow.link_edges():
                src, dst = edge[0], edge[1]
                if (src, dst) not in seen:
                    seen.add((src, dst))
                    result.append((src, dst))

        # 2) 分支的跳转线
        for src, dst in self._jump_edges():
            if (src, dst) not in seen:
                seen.add((src, dst))
                result.append((src, dst))
        return result

    def _jump_edges_of(self, item_id: str) -> list[tuple[str, str, str]]:
        """分支的跳转线：``[(src, dst, 'then'|'else')]``。

        **只认显式配的** ``then_to`` / ``else_to``。

        以前没配的时候会"按列表顺序自动取下一个、再下一个"补两条线。
        那些线不在 ``flow.edges`` 里，所以**删不掉**——用户点删除没反应，
        而且每次重绘又把它们画回来。现在没配就是没配，不画。

        分支的普通连线（用户在 ``flow.edges`` 里画的）走另一条路，
        由 `_paint_edge` 从底部两个点分别画出去。
        """
        branch = self._branch_of(item_id)
        if not branch:
            return []
        names = self._flow_item_names()
        items = self._items()
        out: list[tuple[str, str, str]] = []
        for key, side in (("then_to", "then"), ("else_to", "else")):
            target = str(branch.get(key) or "").strip()
            if not target:
                continue
            index = resolve_jump_target(target, names)
            if index is None or not (0 <= index < len(items)):
                continue
            other = str(items[index].get("id") or "")
            if other and other != item_id:
                out.append((item_id, other, side))
        return out

    def _jump_is_explicit(self, item_id: str) -> bool:
        """分支有没有真的配跳转目标（区分"用户配的"和"图上自动补的"）。"""
        branch = self._branch_of(item_id)
        if not branch:
            return False
        return bool(str(branch.get("then_to") or "").strip()
                    or str(branch.get("else_to") or "").strip())

    def _jump_edges(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for item in self._items():
            for src, dst, _side in self._jump_edges_of(str(item.get("id") or "")):
                out.append((src, dst))
        return out

    def _flow_item_names(self) -> list[str]:
        """本流程每项的名字，顺序与 ``_items()`` 一致。

        必须和引擎 ``_origin_label`` 的取值规则一模一样，否则用户在图上选的
        目标引擎认不出来（见 model.flow_item_names）。
        """
        def block_label(key: str) -> str:
            block = self.game.block_by_key(key) if self.game is not None else None
            return (block.label or "") if block is not None else ""

        return flow_item_names(self._items(), block_label)

    def _side_of_edge(self, src: str, dst: str) -> str:
        """这条线是分支的哪条出口；不是跳转线就返回空串。"""
        for s, d, side in self._jump_edges_of(src):
            if d == dst:
                return side
        return ""

    def _out_starts(self, item_id: str) -> list[QPointF]:
        """这个节点出发的线该从哪个点开始：分支两个，普通一个。

        "正在拖的预览线"和"松手后的成品线"必须都走这里，否则拖的时候
        从正中间出、松手后从两个点出，看着像两个东西。
        """
        if self._branch_of(item_id) is not None:
            return list(self._branch_ports(item_id).values())
        return [self._port_out(item_id)]

    def _port_out(self, item_id: str) -> QPointF:
        rect = self._rect_of(item_id)
        return QPointF(rect.center().x(), rect.bottom())

    def _port_in(self, item_id: str) -> QPointF:
        rect = self._rect_of(item_id)
        return QPointF(rect.center().x(), rect.top())

    # --- 分支 ----------------------------------------------------------
    def _branch_of(self, item_id: str) -> dict | None:
        """找出控制流程出口的分支。积木内部的判断可以在后续步骤汇合。"""
        item = self._by_id(item_id)
        if item is None or item.get("kind") == "note":
            return None
        try:
            steps = self._expand_one(item)
        except Exception:  # noqa: BLE001
            return None
        branches = [s for s in steps if s.action == "branch"]
        if not branches:
            return None
        branch = next((s for s in branches if s.then_to or s.else_to or s.jump_to), None)
        if branch is None:
            if steps[-1].action == "branch":
                branch = steps[-1]
            elif self.flow and any(len(e) > 2 and e[0] == item_id and e[2] in ("then", "else")
                                   for e in self.flow.link_edges()):
                # 已连接的分支口仍可见、可编辑。
                branch = branches[0]
        if branch is None:
            return None
        # Match 没有 label()，只有 Step 有；分支的说明就用步骤名
        label = str(branch.name or "").strip()
        if not label and branch.match is not None:
            label = str(getattr(branch.match, "text", "") or "").strip()
        return {
            "then": len(branch.then_steps),
            "else": len(branch.else_steps),
            "jump_to": (branch.jump_to or "").strip(),
            "then_to": (branch.then_to or "").strip(),
            "else_to": (branch.else_to or "").strip(),
            "label": label,
            "max_loops": int(branch.max_loops or 3),
        }

    def _branch_ports(self, item_id: str) -> dict[str, QPointF]:
        """分支节点的两个出口点：**底部左右各一个**。

        命中在左下、未命中在右下。放底部是因为流程是往下走的，
        从底部出去最自然，两根线也各自分开、不会挤在一个点上。
        """
        rect = self._rect_of(item_id)
        return {
            "then": QPointF(rect.center().x() - 34, rect.bottom()),
            "else": QPointF(rect.center().x() + 34, rect.bottom()),
        }

    # ------------------------------------------------------------------
    # 撤销
    # ------------------------------------------------------------------
    def _snapshot(self) -> dict:
        """撤销快照：items / floating / edges 都要存。

        漏掉 edges 的话，删了线按撤销，节点回来了但线不回来。
        """
        import copy
        if self.flow is None:
            return {"items": [], "floating": [], "edges": [], "start_id": ""}
        return {"items": copy.deepcopy(self.flow.items),
                "floating": copy.deepcopy(self.flow.floating),
                "edges": copy.deepcopy(self.flow.edges),
                "start_id": self.flow.start_id}

    def _push_undo(self) -> None:
        if self.flow is None:
            return
        self._undo.append(self._snapshot())
        if len(self._undo) > 50:
            self._undo.pop(0)
        self._redo.clear()

    def _restore(self, snap: dict) -> None:
        self.flow.items = snap.get("items", [])
        self.flow.floating = snap.get("floating", [])
        self.flow.edges = snap.get("edges", [])
        self.flow.start_id = snap.get("start_id", "")
        self._reload_positions()

    def undo(self) -> None:
        if self.flow is None or not self._undo:
            return
        self._redo.append(self._snapshot())
        self._restore(self._undo.pop())

    def redo(self) -> None:
        if self.flow is None or not self._redo:
            return
        self._undo.append(self._snapshot())
        self._restore(self._redo.pop())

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
        self.changed.emit()

    # ------------------------------------------------------------------
    # 编辑
    # ------------------------------------------------------------------
    def add_block(self, block_key: str, at: QPoint | None = None,
                  near: str = "") -> str:
        """在图上新建一块积木。

        默认建**游离节点**（还没接进流程）：放在点的地方，不进 ``flow.items``，
        所以不会执行、也不会自动跟别人连上线。用户把它拖到两个节点之间，
        才真正接进流程（见 ``_attach_floating``）。

        以前是无条件 ``items.append``，于是"拖到空白处"也立刻被排进流程、
        自己长出两根线——用户根本没说要它在那个位置执行。

        ``near`` 给了 = 明确指定"插到那个节点后面"，那就直接接进流程。
        """
        if self.flow is None:
            return ""
        self._push_undo()
        item_id = uuid.uuid4().hex[:10]
        item = {"kind": "block", "block": block_key, "disabled": False, "id": item_id}
        pos = self._snap(at) if at is not None else QPoint(
            MARGIN_X, MARGIN_Y + len(self._all_nodes()) * (NODE_H + NODE_GAP))
        item["_x"], item["_y"] = pos.x(), pos.y()
        self._positions[item_id] = pos
        self._by_id_cache = None

        if near:
            # 明确指定了位置 → 直接接进流程
            anchor = self._by_id(near)
            insert_at = len(self.flow.items)
            if anchor is not None and anchor in self.flow.items:
                insert_at = self.flow.items.index(anchor) + 1
            self.flow.items.insert(insert_at, item)
        else:
            self.flow.floating.append(item)
        self.selection = [item_id]
        self.update()
        self.selectionChanged.emit(list(self.selection))
        self.changed.emit()
        return item_id

    def is_floating(self, item_id: str) -> bool:
        """这个节点是不是还在**游离区**（没接进流程）。

        注意别和"两个口都没连"混在一起：
        * 这里问的是**归属**——它还在 ``flow.floating`` 里，没进 ``flow.items``。
        * "两个口都没连"是**接入判定**，见 ``_is_isolated()`` / 
          ``_floating_ready_to_join()``：决定它够不够格接进流程。

        游离积木可以先连一根线（比如"游离积木 → 流程节点"），这时它仍然
        是游离的，只是有了一个待接的位置。
        """
        if self.flow is None:
            return False
        return any(str(i.get("id") or "") == item_id for i in self.flow.floating)

    def _drop_floating(self, item_id: str) -> bool:
        """按 **id** 把一项从 floating 里摘掉（不是按 dict 相等）。

        ``list.remove(dict)`` 是按值比较的：两份内容相同的 dict 会删错那个。
        而且如果同一 id 在 floating 里出现了多次（重排/粘贴的历史遗留），
        只删一次也摘不干净，那项就会同时留在 items 和 floating 里，
        画出来就是"有执行序号的虚线框"。这里一次清干净。
        """
        if self.flow is None:
            return False
        before = len(self.flow.floating)
        self.flow.floating = [i for i in self.flow.floating
                              if str(i.get("id") or "") != item_id]
        return len(self.flow.floating) != before

    def _tail_box(self, rects=None) -> QRectF:
        if rects is None:
            rects = self._node_rects()
        if not rects:
            return QRectF(MARGIN_X + self._pan.x(), MARGIN_Y + self._pan.y(), NODE_W, 36)
        bottom = max((rect for _, rect in rects), key=lambda r: r.bottom())
        return QRectF(bottom.left(), bottom.bottom() + NODE_GAP, NODE_W, 36)

    def _library_tail_hit(self, pos: QPointF) -> bool:
        rects = self._node_rects()
        slot = self._tail_box(rects)
        if slot.adjusted(0, -NODE_GAP, 0, 0).contains(pos):
            return True
        if rects and self.flow:
            order = self.flow.run_order()
            return bool(order and self._rect_of(str(order[-1]["id"])).contains(pos))
        return False

    def _append_at_tail(self, item: dict) -> bool:
        """Append to the execution chain and position the card at the visible drop target."""
        order = self.flow.run_order()
        tail = str(order[-1]["id"]) if order else ""
        members = {str(i["id"]) for i in self.flow.items if i.get("id")}
        links = self.flow.link_edges()
        if tail and any(e[0] == tail and e[1] in members for e in links):
            self.message.emit("流程末端有循环，请在目标出口手动连线。", "warn")
            return False
        pos = self._tail_box().topLeft().toPoint() - self._pan
        self._drop_floating(item["id"])
        self.flow.items.append(item)
        if tail:
            # Give the chosen executable successor priority over still-pending floating links.
            edge = next((e for e in self.flow.edges if e[:2] == [tail, item["id"]]), None)
            if edge is not None:
                self.flow.edges.remove(edge)
            self.flow.edges.insert(0, edge or [tail, item["id"]])
        self._positions[item["id"]] = pos
        item["_x"], item["_y"] = pos.x(), pos.y()
        self._by_id_cache = None
        self.selection = [item["id"]]
        self.update()
        self.selectionChanged.emit(list(self.selection))
        self.changed.emit()
        return True

    def _attach_floating(self, item_id: str, before_id: str = "") -> bool:
        """把游离积木接进流程。

        ``before_id`` 给了就插在它前面，没给就追加到末尾。
        接进流程后它就属于 ``flow.items``，前后的线自动出现（这就是连线）。
        """
        if self.flow is None:
            return False
        item = next((i for i in self.flow.floating
                     if str(i.get("id") or "") == item_id), None)
        if item is None:
            return False
        if not before_id:
            self._push_undo()
            if self._append_at_tail(item):
                return True
            self._undo.pop()
            return False
        self._drop_floating(item_id)
        if before_id:
            target = self._by_id(before_id)
            if target is not None and target in self.flow.items:
                self.flow.items.insert(self.flow.items.index(target), item)
            else:
                self.flow.items.append(item)
        else:
            self.flow.items.append(item)
        self._by_id_cache = None
        return True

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
        before = len(self.flow.items) + len(self.flow.floating)
        self.flow.items = [i for i in self.flow.items
                           if str(i.get("id") or "") not in gone]
        self.flow.floating = [i for i in self.flow.floating
                              if str(i.get("id") or "") not in gone]
        count = before - len(self.flow.items) - len(self.flow.floating)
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

    def paste(self, at: QPoint | None = None) -> int:
        """粘贴剪贴板里的节点。

        ``at`` 是**画布坐标**（已经减过平移）的落点。给了就把第一项放在
        那里、其余依次往下排，并按纵坐标插进流程顺序的对应位置——
        以前一律 append 到末尾，用户右键点在流程中间粘贴，结果跑到最后去了。

        不给（Ctrl+V 快捷键）就先追加到末尾，靠 ``_relayout_by_order``
        把顺序和视觉位置对齐。
        """
        if self.flow is None or not self._clipboard:
            return 0
        import copy

        self._push_undo()
        new_ids: list[str] = []
        # 落点：给了就从那里开始往下排，不给就接着最后一个节点往下
        if at is not None:
            base_x, base_y = self._snap(at).x(), self._snap(at).y()
        else:
            items = self._items()
            if items:
                last = self._pos_of(str(items[-1].get("id") or ""))
                base_x, base_y = last.x(), last.y() + NODE_H + NODE_GAP
            else:
                base_x, base_y = MARGIN_X, MARGIN_Y

        clones: list[dict] = []
        for offset, row in enumerate(self._clipboard):
            clone = copy.deepcopy(row)
            clone["id"] = uuid.uuid4().hex[:10]
            y = base_y + offset * (NODE_H + NODE_GAP)
            clone["_x"], clone["_y"] = base_x, y
            self._positions[clone["id"]] = QPoint(base_x, y)
            clones.append(clone)
            new_ids.append(clone["id"])

        # 按落点的纵坐标找到该插进列表的哪一段：
        # 落点在某节点上半部 → 插在它前面；下半部 → 插在它后面。
        items = self._items()
        insert_at = len(self.flow.items)
        for other in items:
            other_pos = self._pos_of(str(other.get("id") or ""))
            if base_y < other_pos.y() + NODE_H / 2:
                try:
                    insert_at = self.flow.items.index(other)
                except ValueError:
                    insert_at = len(self.flow.items)
                break
        for offset, clone in enumerate(clones):
            self.flow.items.insert(insert_at + offset, clone)

        # 顺序定好之后再把所有节点的纵向位置重新对齐（x 保持原样），
        # 免得贴进来的新节点和原有节点重叠。
        self.selection = new_ids
        self._relayout_by_order()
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

    def set_selection_as_start(self) -> bool:
        """把选中的那一块设成执行起点（图上绿点会挪过去）。

        只认单选、只认流程内的积木：多选的时候"设哪个"没有意义，游离积木
        还没接进流程、当起点等于让整条流程从一块不存在的节点开始跑。
        """
        if self.flow is None or len(self.selection) != 1:
            return False
        item_id = self.selection[0]
        if item_id not in {str(i.get("id") or "") for i in self._items()}:
            return False
        self._push_undo()
        self.flow.start_id = item_id
        self.update()
        self.changed.emit()
        return True

    def clear_start(self) -> bool:
        """取消手动起点，退回自动规则（没有入线的第一块）。"""
        if self.flow is None or not self.flow.start_id:
            return False
        self._push_undo()
        self.flow.start_id = ""
        self.update()
        self.changed.emit()
        return True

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
        """一键排整齐：**按连线**分层排，不是按列表顺序排成一列。

        以前这里只按 ``flow.items`` 的顺序往下排一串。连线变成独立数据
        之后就不够了：一个分支积木可以同时连到下面两块积木，一条线还得
        绕回上面去，节点也会互相压住。

        现在照 dagre / G6 布局的思路：
        1. **分层**：沿连线往下走，每条边让下游至少比上游深一层（最长路径）。
           一条链自然是 1、2、3 竖着排；分支两个出口连到两个不同节点时，
           它们会落在同一层，左右并排。
        2. **分列**：每一层里的节点按"从哪个父节点来"分列。命中口（``then``）
           那条链排在左边一列，未命中口（``else``）排在右边一列；两条支链
           的后续节点各自回到自己那一列，不会挤成一条。
        3. 没有连线的孤立节点接在最后一层后面，备注便签放右侧。
        """
        if self.flow is None or not self._items():
            return
        self._push_undo()

        ids = [str(i.get("id") or "") for i in self._items()]
        alive = set(ids)
        edges = [(e[0], e[1], e[2] if len(e) > 2 else "")
                 for e in self.flow.link_edges()
                 if e[0] in alive and e[1] in alive]

        depth = self._layer_depths(ids, edges)
        col_pitch = NODE_W + NODE_COL_GAP
        row_pitch = NODE_H + NODE_GAP
        columns = self._layer_columns(ids, edges, depth)
        for item_id in ids:
            pos = QPoint(MARGIN_X + columns[item_id] * col_pitch,
                         MARGIN_Y + depth[item_id] * row_pitch)
            self._positions[item_id] = pos
            item = self._by_id(item_id)
            if item is not None:
                item["_x"], item["_y"] = pos.x(), pos.y()

        note_x = self._right_edge() + 60
        for n, item in enumerate(self._notes()):
            pos = QPoint(note_x, MARGIN_Y + n * (NOTE_H + 20))
            self._positions[str(item.get("id") or "")] = pos
            item["_x"], item["_y"] = pos.x(), pos.y()
        self._layout_floating_column()
        self.update()
        self.changed.emit()

    def _layer_depths(self, ids: list[str],
                      edges: list[tuple[str, str, str]]) -> dict[str, int]:
        """每条连线让下游至少深一层（最长路径分层）。

        起点是"没有入边"的节点。整个流程成环（谁都有入边）时，从列表
        第一个节点当起点，否则谁都不会被排进去。

        碰到环要**停下来**：沿一条路径往回走时，如果下一个节点已经在
        当前路径上，这条边就不再加深层级（否则 1→2→3→1 会一圈一圈把
        层深撑到几百，整个图摊成一条看不到头的竖条）。
        """
        outgoing: dict[str, list[str]] = {}
        incoming: set[str] = set()
        for src, dst, _side in edges:
            outgoing.setdefault(src, []).append(dst)
            incoming.add(dst)
        roots = [i for i in ids if i not in incoming]
        start = roots[0] if roots else (ids[0] if ids else "")
        if not start:
            return {i: 0 for i in ids}

        depth: dict[str, int] = {start: 0}

        def relax(node: str, d: int, path: frozenset[str]) -> None:
            for nxt in outgoing.get(node, []):
                if nxt in path:
                    # 回到当前路径上的节点 = 环，不再往下加深
                    continue
                want = d + 1
                if depth.get(nxt, -1) < want:
                    depth[nxt] = want
                    relax(nxt, want, path | {nxt})

        relax(start, 0, frozenset({start}))

        # 没从起点走到的（断链、环里的孤立段）接在最后一层后面，逐个往下排
        fallback = (max(depth.values()) + 1) if depth else 0
        for item_id in ids:
            if item_id not in depth:
                depth[item_id] = fallback
                fallback += 1
        return depth

    def _layer_columns(self, ids: list[str],
                       edges: list[tuple[str, str, str]],
                       depth: dict[str, int]) -> dict[str, int]:
        """每个节点排第几列（0 是主列）。

        规则很简单，但确实能复现"分支左右分开"的样子：

        * 同一层的节点按入边分列。一个节点有多个父节点时，认**列表里最靠前**
          的那个父节点。
        * 父节点有几条出边，就把它下面的层从左到右分给它们：
          命中口（``then``）永远占最左，未命中口（``else``）往右排。
        * 一条支链的后续节点继承它上一列的列位置，所以 5 下面接的 6 会
          一直待在 5 那一列，不会跳回中轴压住别的链。
        """
        incoming: dict[str, list[tuple[str, str]]] = {}
        children: dict[str, list[tuple[str, str]]] = {}
        index = {item_id: n for n, item_id in enumerate(ids)}
        for src, dst, side in edges:
            incoming.setdefault(dst, []).append((src, side))
            children.setdefault(src, []).append((dst, side))

        columns: dict[str, int] = {}
        # 按层从浅到深处理，父节点一定先于子节点确定列位
        for item_id in sorted(ids, key=lambda i: (depth.get(i, 0), index[i])):
            parents = incoming.get(item_id) or []
            if not parents:
                columns[item_id] = 0
                continue
            parent, side = min(parents, key=lambda p: index.get(p[0], 1 << 30))
            if parent not in columns:
                columns[item_id] = 0
                continue
            siblings = self._sorted_siblings(children.get(parent) or [], index)
            slot = next((n for n, (dst, _s) in enumerate(siblings)
                         if dst == item_id), 0)
            columns[item_id] = columns[parent] + slot
        return columns

    @staticmethod
    def _sorted_siblings(children: list[tuple[str, str]],
                         index: dict[str, int]) -> list[tuple[str, str]]:
        """同一个父节点的出边怎么左右排：命中口最左，其余按列表顺序。"""
        return sorted(children,
                      key=lambda c: (0 if c[1] == "then" else 1,
                                     index.get(c[0], 1 << 30)))

    def _right_edge(self) -> int:
        """当前所有节点里最右边的 x，用来给备注/游离积木找列。"""
        rights = [self._rect_of(str(i.get("id") or "")).right()
                  for i in self._all_nodes() if i.get("id")]
        return int(max(rights)) if rights else MARGIN_X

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

    def _exec_numbers(self) -> dict[str, int]:
        """节点 id → **执行编号**（第几步跑）。

        为什么要按 ``run_order`` 而不是列表位置
        -------------------------------------
        原来画布上的号码是 ``_items()`` 的列表下标。但**真正执行**是按
        ``flow.run_order()``（沿连线走）——两套顺序一旦不一致，画布上的
        号码就没有任何意义，还会误导：

        实测某流程从别处粘进来 5 个节点后，画面上从上往下读到的号码是
        ``43 → 40 → 44 → 1 → 2``，看起来像"顺序乱了 / 有循环"，
        其实连线顺序是干净的 12→13→14→15→16，只是它们在列表里的位置
        本来就是 43/40/44/1/2。

        用户关心的是"第几步执行"，不是"在编辑器列表里排第几"。
        所以号码改成执行顺序；走不到（没接线）的节点不给号，
        画成虚线"未接入"——那本来就是"不会执行"的意思。
        """
        if self.flow is None:
            return {}
        try:
            order = self.flow.run_order()
        except Exception:  # noqa: BLE001 - 画布不能因为数据脏就崩
            return {}
        numbers: dict[str, int] = {}
        for index, item in enumerate(order):
            item_id = str(item.get("id") or "")
            # 同一个节点可能出现多次（循环连线，run_order 最多算 3 次）。
            # 第一次出现的位置才是它的执行号；后面的是"又跑了一遍"。
            if item_id and item_id not in numbers:
                numbers[item_id] = index + 1
        return numbers

    def _paint(self, painter: QPainter) -> None:
        # 端口、分支和节点标题会反复读取同一项。缓存只在此次绘制内有效。
        self._paint_nodes = {}
        self._paint_steps = {}
        try:
            for item in self._all_nodes():
                self._paint_nodes.setdefault(str(item.get("id") or ""), item)
            self._paint_graph(painter)
        finally:
            self._paint_nodes = None
            self._paint_steps = None

    def _paint_graph(self, painter: QPainter) -> None:
        rects = self._node_rects()
        floating = self._floating()
        if self.flow is not None:
            box = self._tail_box(rects)
            color = QColor("#24C9BE" if self._tail_hover else "#657893")
            painter.setPen(QPen(color, 2 if self._tail_hover else 1, Qt.DashLine))
            painter.setBrush(QColor("#17363C") if self._tail_hover else QColor("#121B29"))
            painter.drawRoundedRect(box, 8, 8)
            painter.setPen(color)
            painter.drawText(box, Qt.AlignCenter, "＋ 拖到这里接到流程末尾")
        if not rects and not floating and not self._notes():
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
        # 选中的连线上画一个 ✕ 按钮（点它就剪断）
        if self._selected_edge is not None and self._selected_edge in self._edges():
            self._paint_edge_mini(painter, *self._selected_edge)
        # 正在拖的连线
        if self._link_from and self._link_to is not None:
            pen = QPen(QColor("#7B61FF"))
            pen.setWidthF(2.2)
            pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            # 只画用户按住的那一个出口出去的线。分支有两个出点，但拖的
            # 时候手只在一个口上——两个都画出来会像"从积木正中间出来两根"。
            # （松手后才有两根，因为那时两个口都连上了同一个下游。）
            if self._link_side:
                starts = [self._branch_ports(self._link_from)[self._link_side]]
            else:
                starts = self._out_starts(self._link_from)
            for start in starts:
                painter.drawPath(self._link_path(start, self._link_to))

        # 起点圆点：画在**真正会先跑的那块**左边。
        # 以前画在 items[0] 上，但 run_order 是从"没有入线的第一块"开始的，
        # 两者可以不是同一块——那样绿点就指错了地方。
        if self.flow is not None and self._items():
            start_id = self.flow.start_node_id()
            rect = self._rect_of(start_id) if start_id else None
            if rect is not None:
                start = QPointF(rect.left() - 22, rect.center().y())
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(QColor("#22C55E")))
                painter.drawEllipse(start, 7, 7)
                painter.setBrush(Qt.NoBrush)

        # 编号按**执行顺序**（run_order），不是列表下标——见 _exec_numbers。
        exec_no = self._exec_numbers()
        for item, rect in rects:
            if item.get("kind") == "note":
                self._paint_note(painter, item, rect)
            else:
                self._paint_node(painter, item, rect,
                                 exec_no.get(str(item.get("id") or "")))

        # 游离积木：虚线框 + 「未接入」角标，一眼看出它还没进流程
        for item in floating:
            self._paint_floating(painter, item,
                                 self._rect_of(str(item.get("id") or "")))

        # 备注便签：之前**根本没画**——_node_rects() 只返回 _items()，
        # 便签不在里面，所以「添加备注便签」加了也看不见，用户以为功能坏了。
        for item in self._notes():
            self._paint_note(painter, item,
                             self._rect_of(str(item.get("id") or "")))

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
        """从出点连到入点的三次贝塞尔。

        节点位置是用户摆的，目标可能在下方、也可能在上方，所以不能假设
        "线总是往下走"：

        * 往下走：控制点各取端点 x，出门竖直、进屋竖直。
        * 往上走（目标在上）：从出点先往下探一小段，再从侧面绕上去，
          否则曲线会直接斜穿过节点。
        * 横向错得远而纵向错得少：把纵向控制距离拉长，让曲线绕到节点
          外侧，不贴着边框走。

        注意这里必须用 ``abs(dy)``：以前写的是 ``dx > dy * 1.6``，目标在
        上方时 dy 是负数，判断永远为假，线就斜穿过去了。
        """
        path = QPainterPath(start)
        dy = end.y() - start.y()
        dx = abs(end.x() - start.x())

        if dy < -24:
            # 目标在上方：从出点先**竖直往下探**一段，再从侧面绕上去。
            # 控制点 1 必须是 (start.x, 更下方)——竖直的，0 斜率，
            # 这样线出门那一段是垂直向下的，不会一上来就斜。
            side = -1.0 if end.x() < start.x() else 1.0
            swing = max(70.0, dx * 0.6)
            c1 = QPointF(start.x(), start.y() + 80.0)
            c2 = QPointF(end.x() + side * swing, end.y() - 80.0)
            path.cubicTo(c1, c2, end)
            return path

        if abs(dy) >= 24:
            mid = (start.y() + end.y()) / 2
            if dx > abs(dy) * 1.6:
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
        """画 src→dst 这条线。

        三种情况：

        * **跳转线**（分支配了 ``then_to`` / ``else_to``）：从底部两个出口
          之一出发，弯到目标节点顶部。命中绿、未命中橙。
        * **分支的顺序线**：分支没配跳转时，两根出点都汇到下一个节点
          （引擎语义：两段跑完都继续往下）。
        * **普通顺序线**：一个出点到底部中间，直线下去。
        """
        selected = self._selected_edge == (src, dst)
        side = self._side_of_edge(src, dst)

        if side:
            # 跳转线：两端可能隔得远，走"绕开中间节点"的曲线
            start = self._branch_ports(src)[side]
            end = self._port_in(dst)
            color = (QColor("#22C55E") if side == "then" else QColor("#F59E0B"))
            if selected:
                color = QColor("#7B61FF")
            pen = QPen(color)
            pen.setWidthF(3.2 if selected else 2.2)
            pen.setCapStyle(Qt.RoundCap)
            if side == "else":
                pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(self._jump_path(start, end))
            self._draw_arrow(painter, end, color)
            return

        branch = self._branch_of(src)
        color = QColor("#7B61FF") if selected else QColor("#46557A")
        end = self._port_in(dst)
        pen = QPen(color)
        pen.setWidthF(3.2 if selected else 1.8)
        pen.setCapStyle(Qt.RoundCap)

        if branch is not None:
            # 分支的普通连线：**一条线画一根**，从它自己那个出口出发。
            # 用户从左边口拖的线，连上后就该只有左边那根；以前这里把
            # 两个出口都画了一遍，于是"拖的时候一根、连上变两根"。
            side = self.flow.edge_side(src, dst) if self.flow is not None else ""
            ports = self._branch_ports(src)
            start = ports.get(side) if side else None
            if start is not None:
                pen.setColor(QColor("#22C55E") if side == "then"
                             else QColor("#F59E0B"))
                pen.setStyle(Qt.SolidLine if side == "then" else Qt.DashLine)
            starts = [start] if start is not None else self._out_starts(src)
            for point in starts:
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(self._link_path(point, end))
            self._draw_arrow(painter, end, pen.color())
            self._paint_branch_labels(painter, src, branch)
            return

        start = self._port_out(src)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._link_path(start, end))
        self._draw_arrow(painter, end, color)

    def _paint_branch_labels(self, painter: QPainter, item_id: str,
                             branch: dict) -> None:
        """在两个出点**下方**标「命中 N 步 / 未命中 M 步」。"""
        rect = self._rect_of(item_id)
        font = QFont()
        font.setPixelSize(10)
        painter.setFont(font)
        painter.setPen(QColor("#22C55E"))
        painter.drawText(QRectF(rect.center().x() - 100, rect.bottom() + 8, 96, 14),
                         Qt.AlignRight | Qt.AlignVCenter,
                         f"命中 {branch['then']} 步")
        painter.setPen(QColor("#F59E0B"))
        painter.drawText(QRectF(rect.center().x() + 4, rect.bottom() + 8, 96, 14),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         f"未命中 {branch['else']} 步")

    def _jump_path(self, start: QPointF, end: QPointF) -> QPainterPath:
        """跳转线：从分支出口到目标节点顶部。

        跳转常常**跨过中间的节点**（未命中直接跳过好几步），直线穿过去会
        压在中间那些节点的身上，看着像它们也参与了。所以统一从**左侧**
        绕出去，再从目标节点左上方收回来。
        """
        path = QPainterPath(start)
        # 往左绕：出口在底部左右两侧，左侧统一让出 60px 走廊
        corridor = max(16.0, min(start.x(), end.x()) - 78.0)
        dy = end.y() - start.y()
        if dy >= 0:
            c1 = QPointF(corridor, start.y() + dy * 0.35)
            c2 = QPointF(corridor, end.y() - dy * 0.25)
        else:
            # 往上跳（循环回前面）：先下探再绕上去
            c1 = QPointF(corridor, start.y() + 48.0)
            c2 = QPointF(corridor, end.y() - 48.0)
        path.cubicTo(c1, c2, end)
        return path

    def _edge_mid_point(self, src: str, dst: str) -> QPointF:
        """这条线上放"剪断"按钮的位置。

        不放在正中间：正中间往往紧挨箭头，按钮会把箭头盖住。
        取 35% 处，离起点近一点，线上还有空间。
        """
        end = self._port_in(dst)
        branch = self._branch_of(src)
        if branch is not None:
            ports = self._branch_ports(src)
            path = self._branch_link_path(ports["then"], end)
        else:
            path = self._link_path(self._port_out(src), end)
        return path.pointAtPercent(0.35)

    def _edge_mini_rect(self, src: str, dst: str) -> QRectF:
        mid = self._edge_mid_point(src, dst)
        size = 22
        return QRectF(mid.x() - size / 2, mid.y() - size / 2, size, size)

    def _paint_edge_mini(self, painter: QPainter, src: str, dst: str) -> None:
        """选中连线的中点画一个剪刀按钮：点它就能剪断。"""
        box = self._edge_mini_rect(src, dst)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#EF4444")))
        painter.drawEllipse(box)
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(box, Qt.AlignCenter, "✕")

    def _edge_mini_at(self, pos: QPoint) -> tuple[str, str] | None:
        edge = self._selected_edge
        if edge is None:
            return None
        return edge if self._edge_mini_rect(*edge).contains(QPointF(pos)) else None

    def _branch_link_path(self, start: QPointF, end: QPointF) -> QPainterPath:
        """从**底部**出口到下游入点的曲线。

        出口在节点底边（左=命中、右=未命中），下游在正下方，所以线
        往下走一小段再收向中心线，不需要往外绕。
        """
        path = QPainterPath(start)
        dy = max(1.0, end.y() - start.y())
        # 先竖直下沉一小段，再收向目标 —— 两根线自然分开、不交叉
        c1 = QPointF(start.x(), start.y() + dy * 0.45)
        c2 = QPointF(end.x(), end.y() - dy * 0.35)
        path.cubicTo(c1, c2, end)
        return path

    def _paint_branch_labels(self, painter: QPainter, item_id: str,
                             branch: dict) -> None:
        """在两个出口点**下方**标「命中 N 步 / 未命中 M 步」。"""
        rect = self._rect_of(item_id)
        font = QFont()
        font.setPixelSize(10)
        painter.setFont(font)
        painter.setPen(QColor("#22C55E"))
        painter.drawText(QRectF(rect.center().x() - 100, rect.bottom() + 6, 96, 14),
                         Qt.AlignRight | Qt.AlignVCenter,
                         f"命中 {branch['then']} 步")
        painter.setPen(QColor("#F59E0B"))
        painter.drawText(QRectF(rect.center().x() + 4, rect.bottom() + 6, 96, 14),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         f"未命中 {branch['else']} 步")

    def _draw_arrow(self, painter: QPainter, tip: QPointF, color: QColor) -> None:
        """箭头扎进入点：三角形尖端落在 ``tip``，底边在它**上方**。

        节点是**在连线之后**才画的，所以画在入点正上的箭头会被节点盖住
        （以前箭头看起来"没有"就是这个原因）。这里把整个三角形往上挪
        一个节点边框的量，让它完整露在节点外面。
        """
        size = 7.0
        lift = size + 2.0
        head = QPolygonF([QPointF(tip.x(), tip.y() - lift),
                          QPointF(tip.x() - size * 0.62, tip.y() - lift - size),
                          QPointF(tip.x() + size * 0.62, tip.y() - lift - size)])
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(color))
        painter.drawPolygon(head)
        painter.setBrush(Qt.NoBrush)

    def _paint_node(self, painter: QPainter, item: dict, rect: QRectF,
                    index: int | None) -> None:
        """``index`` 是**执行编号**（第几步跑）；None = 连线走不到、不会执行。"""
        item_id = str(item.get("id") or "")
        selected = item_id in self.selection
        disabled = bool(item.get("disabled"))
        hovered = item_id == self._hover_id

        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#131A28")))
        painter.drawPath(path)
        # 节点自己的颜色：和积木库里那块积木同色（见 _node_color）。
        # 选中时用它画边框，一眼能看出选中的是哪一类积木。
        node_color = QColor(self._node_color(item))
        pen = QPen(node_color if selected else
                   (QColor("#3C4A6B") if hovered else QColor("#26314A")))
        pen.setWidthF(2.0 if selected else 1.2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        if disabled:
            painter.setOpacity(0.45)

        font = QFont()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        # ``index`` 是**执行编号**（第几步跑），None = 连线走不到、不会执行。
        # 那种节点不画号码——给个号码反而让人以为它会跑。
        label = str(index) if index is not None else "—"
        # 序号圆圈按位数加宽：22px 的圆里塞不下两位数（"39" 会被挤变形、
        # "100" 直接溢出圆外），短的一位数才用正圆，长的用圆角胶囊。
        width = max(22.0, QFontMetrics(font).horizontalAdvance(label) + 12.0)
        badge = QRectF(rect.left() + 10, rect.top() + 10, width, 22)
        painter.setPen(Qt.NoPen)
        if index is None:
            badge_color = QColor("#3A4358")
        else:
            badge_color = node_color if not disabled else QColor("#3A4358")
        painter.setBrush(QBrush(badge_color))
        painter.drawRoundedRect(badge, 11, 11)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(badge, Qt.AlignCenter, label)

        title, subtitle = self._label_of(item)
        text_left = rect.left() + 18 + width + 8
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
        lines = subtitle.split("\n", 1)
        top = rect.top() + (30 if len(lines) == 2 else 34)
        for line_index, line in enumerate(lines):
            painter.drawText(QRectF(text_left, top + line_index * 15, text_w, 18),
                             Qt.AlignLeft | Qt.AlignVCenter, _elide(painter, line, text_w))

        # 入点（顶部中间）：连线扎进来的地方。以前只画出点，用户看到
        # 线连到节点上却找不到"点"，以为接不上。
        in_port = self._port_in(item_id)
        painter.setPen(QPen(QColor("#5A6A8E") if not hovered else QColor("#9B8BFF"),
                            PORT_R))
        painter.setBrush(QBrush(QColor("#0F1522")))
        painter.drawEllipse(in_port, PORT_R, PORT_R)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(Qt.NoPen)

        # 掉线的积木：还在 ``items`` 里（所以有编号、在列表里），但入点出点
        # 都没线 → run_order 走不到它，导出时会被跳过，**不会执行**。
        # 用户删完线以后最容易忽略这个状态，必须在节点上直接说清楚。
        if self.is_isolated_block(item_id):
            painter.setPen(QPen(QColor("#F59E0B"), 1.6, Qt.DashLine))
            painter.setBrush(QBrush(QColor("#2A1F10")))
            tag = QRectF(rect.right() - 74, rect.top() + 8, 64, 18)
            painter.drawRoundedRect(tag, 9, 9)
            painter.setPen(QColor("#F59E0B"))
            font.setPixelSize(10)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(tag, Qt.AlignCenter, "不会运行")
            painter.setPen(Qt.NoPen)
            painter.setBrush(Qt.NoBrush)

        # 出边接点：分支节点画两个（右侧 命中/未命中），普通节点画一个（底部）
        branch = self._branch_of(item_id)
        if branch is not None:
            for name, port in self._branch_ports(item_id).items():
                color = QColor("#22C55E") if name == "then" else QColor("#F59E0B")
                if not hovered:
                    color = color.darker(140)
                painter.setBrush(QBrush(color))
                painter.drawEllipse(port, PORT_R, PORT_R)
            painter.setBrush(Qt.NoBrush)
        else:
            port = self._port_out(item_id)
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

    def _paint_floating(self, painter: QPainter, item: dict, rect: QRectF) -> None:
        """游离积木：和普通节点一样的排版，但用虚线框 + 「未接入」角标。

        虚线是给眼睛看的唯一区别——它不在流程里，不会被引擎执行。
        """
        item_id = str(item.get("id") or "")
        selected = item_id in self.selection
        hovered = item_id == self._hover_id

        path = QPainterPath()
        path.addRoundedRect(rect, 12, 12)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#0F1522")))
        painter.drawPath(path)

        pen = QPen(QColor("#7B61FF") if selected else
                   (QColor("#5A6A8E") if hovered else QColor("#48546E")))
        pen.setWidthF(2.0 if selected else 1.6)
        pen.setStyle(Qt.DashLine)
        pen.setDashPattern([4, 3])
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        # 角标：一个小 "+"，表示"还没进来"
        badge = QRectF(rect.left() + 10, rect.top() + 10, 22, 22)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QBrush(QColor("#3A4460")))
        painter.drawEllipse(badge)
        painter.setPen(QColor("#A9B6CE"))
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(badge, Qt.AlignCenter, "+")

        title, subtitle = self._label_of(item)
        text_left = rect.left() + 40
        text_w = rect.right() - text_left - 12
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#C8D3E6"))
        painter.drawText(QRectF(text_left, rect.top() + 12, text_w, 20),
                         Qt.AlignLeft | Qt.AlignVCenter, _elide(painter, title, text_w))
        font.setBold(False)
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor("#6B7A94"))
        painter.drawText(QRectF(text_left, rect.top() + 34, text_w, 18),
                         Qt.AlignLeft | Qt.AlignVCenter,
                         _elide(painter, "未接入流程 · 拖到某个积木上才生效", text_w))

        # 上下两点都要画。游离积木如果是**分支**，出点也是底部左右两个
        # （和流程里的分支一样），否则用户看不出它有两个出口。
        edge_color = QColor("#9B8BFF") if hovered else QColor("#6B7A94")
        painter.setPen(QPen(edge_color, 1.6))
        painter.setBrush(QBrush(QColor("#0F1522")))
        painter.drawEllipse(self._port_in(item_id), PORT_R, PORT_R)
        painter.setBrush(Qt.NoBrush)

        branch = self._branch_of(item_id)
        painter.setPen(Qt.NoPen)
        if branch is not None:
            for name, port in self._branch_ports(item_id).items():
                color = QColor("#22C55E") if name == "then" else QColor("#F59E0B")
                if not hovered:
                    color = color.darker(140)
                painter.setBrush(QBrush(color))
                painter.drawEllipse(port, PORT_R, PORT_R)
            painter.setBrush(Qt.NoBrush)
        else:
            painter.setPen(QPen(edge_color, 1.6))
            painter.setBrush(QBrush(QColor("#0F1522")))
            painter.drawEllipse(self._port_out(item_id), PORT_R, PORT_R)
            painter.setBrush(Qt.NoBrush)

        if hovered:
            self._paint_mini_buttons(painter, rect, False)

    def _mini_rects(self, rect: QRectF) -> dict[str, QRectF]:
        """两个悬停小按钮的位置：编辑在左、删除在右，贴在节点顶边上方。

        按钮之间留 6px，别连成一片——不然想点编辑容易点到删除。
        """
        top = rect.top() - MINI - MINI_GAP
        return {
            "edit": QRectF(rect.right() - MINI * 2 - 6, top, MINI, MINI),
            "delete": QRectF(rect.right() - MINI, top, MINI, MINI),
        }

    def _paint_mini_buttons(self, painter: QPainter, rect: QRectF, disabled: bool) -> None:
        """画两个小按钮：图标用笔画出来，不依赖字体（`✎`/`✕` 缺字形会变空白）。"""
        for name, box in self._mini_rects(rect).items():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor("#7B61FF") if name == "edit"
                                    else QColor("#EF4444")))
            painter.drawRoundedRect(box, 6, 6)
            pen = QPen(QColor("#FFFFFF"))
            pen.setWidthF(1.8)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            inner = box.adjusted(8, 8, -8, -8)
            x1, y1 = inner.left(), inner.top()
            x2, y2 = inner.right(), inner.bottom()
            if name == "edit":
                # 铅笔：一条斜线 + 笔尖
                painter.drawLine(x1, y2, x2 - 2, y1 + 2)
                painter.drawLine(x1, y2, x1 + 3, y2)
                painter.drawLine(x1 + 3, y2, x2 - 2, y1 + 2)
            else:
                painter.drawLine(x1, y1, x2, y2)
                painter.drawLine(x2, y1, x1, y2)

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
    #: 没有分组信息时的兜底色（就是原来的紫色）。
    _NODE_COLOR_FALLBACK = "#7B61FF"

    def _node_color(self, item: dict) -> str:
        """这个流程节点该用什么颜色——和积木库里那块积木**保持一致**。

        以前画布上所有节点的序号圆圈都是同一个紫色，看不出哪块是
        「稳健性」、哪块是「截图产出」。积木库那边明明按分组上了色
        （``PRESET_GROUPS`` 的 ``color``），画布却不用，同一个东西两副面孔。

        规则本身在 :func:`presets.block_color`——**参数弹窗也用那一份**，
        两边各写一套很容易只跟上一处。
        """
        from .presets import block_color

        kind = str(item.get("kind") or "block")
        if kind == "note":
            return "#6B7A90"
        if kind == "fragment":
            return "#5D6B85"
        return block_color(self.game.block_by_key(str(item.get("block") or ""))
                           if self.game is not None else None)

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
        condition = item.get("unless") or {}
        if condition and len(block.steps) == 1 and block.steps[0].is_key_press:
            step = block.steps[0]
            overrides = item.get("overrides") or {}
            per_step = overrides.get("steps", {}).get("1", {})
            default_key = step.match.key if step.action == "tap" else step.key
            key = overrides.get("key", per_step.get("key", default_key))
            key_label = "+".join(map(str, key)) if isinstance(key, list) else str(key)
            text = condition.get("text") if condition.get("by") == "ocr" else ""
            stop = f"看到「{text}」就继续" if text else "满足条件就继续"
            return f"{stop}\n最多按 {item.get('attempts', 1)} 次 {key_label.upper()}"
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

        if self._paint_steps is not None and id(item) in self._paint_steps:
            return self._paint_steps[id(item)]
        probe = Flow(key=self.flow.key, label=self.flow.label, items=[dict(item)])
        saved = self.game.flows
        self.game.flows = [*(f for f in saved if f is not self.flow), probe]
        try:
            # 画布的连线只表达流程走向；按键积木自己负责重试。
            steps = self.game.expanded_steps(probe, expand_retries=False)
        finally:
            self.game.flows = saved
        if self._paint_steps is not None:
            self._paint_steps[id(item)] = steps
        return steps

    # ------------------------------------------------------------------
    # 交互
    # ------------------------------------------------------------------
    def _mini_at(self, pos: QPoint) -> tuple[str, str]:
        """命中了哪个节点的哪个小按钮。

        不能只查 ``_hover_id``：鼠标第一次进到按钮上时 hover 状态可能还没更新，
        直接按坐标把所有节点的小按钮区域扫一遍更可靠。

        要扫 ``_all_nodes()`` 而不是 ``_items()``：游离积木不参与执行，但它的
        编辑/删除按钮照样要能点（用户报"游离积木右上角两个小按钮很难点到"，
        其中一个原因就是这里压根没把它算进去）。

        命中用**外扩后**的矩形：按钮本身只有 22px，还能再宽容一圈，
        点到按钮边缘外面 5px 也算。
        """
        point = QPointF(pos)
        for item in self._all_nodes():
            node_id = str(item.get("id") or "")
            for name, box in self._mini_rects(self._rect_of(node_id)).items():
                if box.adjusted(-MINI_SLOP, -MINI_SLOP,
                                MINI_SLOP, MINI_SLOP).contains(point):
                    return node_id, name
        return "", ""

    def _port_hit(self, pos: QPoint) -> tuple[str, str]:
        """命中了哪个接点。返回 ``(节点id, in|out)``。"""
        item_id, side, _port = self._port_hit_detail(pos)
        return (item_id, side)

    def _port_hit_detail(self, pos: QPoint) -> tuple[str, str, str]:
        """命中了哪个接点，**并且是哪一个口**。返回 ``(节点id, in|out, 口名)``。

        判定用**欧氏**距离：曼哈顿的判定区是菱形，斜着点明明在圆点上，
        算出来却超了半径，用户觉得"对不准"。

        半径分两种：**入点比出点更大**。出点长在节点底边上、离下一项很近，
        半径大了会挡住点连线；入点周围通常空着，放大到 24px 才好点中。

        分支节点有两个出点（底部左右），两个都要能命中，而且要说出是
        哪一个（``then`` / ``else``）——用户从左边那个拉线，就只能有左边
        那根线跟着鼠标走，不能两根一起出来。``口名`` 对普通出点是空串。
        """
        point = QPointF(pos)
        best = ("", "", "")
        best_dist = 1e9
        for item in self._items() + self._floating():
            if item.get("kind") == "note":
                continue
            item_id = str(item.get("id") or "")
            # 入点：判定放宽
            port_in = self._port_in(item_id)
            dist_in = ((point.x() - port_in.x()) ** 2
                       + (point.y() - port_in.y()) ** 2) ** 0.5
            if dist_in < IN_HIT and dist_in < best_dist:
                best, best_dist = (item_id, "in", ""), dist_in
            # 出点：分支有两个，普通节点一个
            ports = self._branch_ports(item_id) if self._branch_of(item_id) is not None else {}
            for name, port in (ports.items() if ports else [("", self._port_out(item_id))]):
                dist = ((point.x() - port.x()) ** 2
                        + (point.y() - port.y()) ** 2) ** 0.5
                if dist < PORT_HIT and dist < best_dist:
                    best, best_dist = (item_id, "out", name), dist
        return best

    def _edge_at(self, pos: QPoint) -> tuple[str, str] | None:
        """点到某条连线了吗。返回 ``(from, to)``。

        采样点必须和 ``_paint_edge`` 画出来的是同一条曲线，否则线画在那、
        点却点不中。分支连线只画它自己那个出口那一根，这里也只算那一根。
        """
        point = QPointF(pos)
        # 判定距离用欧氏距离，曼哈顿会把斜向的容差放大到 ~1.4 倍
        best = None
        best_dist = 10.0
        for src, dst in self._edges():
            end = self._port_in(dst)
            branch = self._branch_of(src)
            if branch is not None:
                side = self.flow.edge_side(src, dst) if self.flow is not None else ""
                start = self._branch_ports(src).get(side) if side else None
                starts = [start] if start is not None else self._out_starts(src)
                paths = [self._link_path(s, end) for s in starts]
            else:
                paths = [self._link_path(self._port_out(src), end)]
            for path in paths:
                for step in range(0, 31):
                    p = path.pointAtPercent(step / 30)
                    dist = ((point - p).x() ** 2 + (point - p).y() ** 2) ** 0.5
                    if dist < best_dist:
                        best, best_dist = (src, dst), dist
        return best

    def delete_selected_edge(self) -> bool:
        """删掉选中的连线。**只删线：连线数据删一条，积木一个都不动。**

        照 AntV G6 的数据模型——连线是独立对象（``{source, target}``），
        删一条就是 ``removeEdgeData``，节点、位置、顺序全都不受影响。

        分支的跳转线（``then_to`` / ``else_to``）例外：线就是那个字段，
        清空字段即可。
        """
        edge = self._selected_edge
        if edge is None or self.flow is None:
            return False
        src, dst = edge

        # 1) 跳转线：清掉分支上对应的字段
        side = self._side_of_edge(src, dst)
        if side:
            for item in (self._by_id(src),):
                if item is None:
                    continue
                block = (self.game.block_by_key(str(item.get("block") or ""))
                         if self.game is not None else None)
                if block is None:
                    continue
                for branch in _iter_all_branches(block.steps):
                    if str(getattr(branch, side + "_to", "") or "").strip() != \
                            _target_name_for(self, dst):
                        continue
                    self._push_undo()
                    setattr(branch, side + "_to", "")
                    self._selected_edge = None
                    self.update()
                    self.changed.emit()
                    return True

        # 2) 普通连线：从连线数据里删掉它。**节点原地不动、成员不变。**
        #
        #    连线是独立数据（照 G6 的模型），删一条就是删一条。
        #    这里**不要**顺手把下游变成游离积木——"游离"的定义是
        #    **入点和出点都没连**（用户明确的规则）。删一条线之后另一端
        #    通常还连着，它就不算游离，留在流程列表里。
        #    删线导致"从起点走不到"的节点，导出时会按 run_order 跳过，
        #    不需要在数据上把它挪出去。
        self._push_undo()
        if not self.flow.remove_edge(src, dst):
            self._undo.pop()          # 没删成就别留空快照
            self._selected_edge = None
            self.update()
            return False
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
            # 1) 选中连线上的 ✕ 按钮 → 剪断
            if self._edge_mini_at(pos) is not None:
                self.delete_selected_edge()
                return
            # 2) 节点上的悬停小按钮
            node_id, btn = self._mini_at(pos)
            if node_id:
                if btn == "edit":
                    # 铅笔 = **流程项参数**（改这一项在本流程里的名字/产出图/
                    # 等待/找不到策略…），和"编辑积木"（改积木本身）不是一回事。
                    # 流程里的积木和游离积木都走这个弹窗。
                    self.nodeDoubleClicked.emit(node_id)
                elif btn == "delete":
                    self.selection = [node_id]
                    self.delete_selection()
                return
            # 3) 接点 → 拖出连线 / 重连。要排在线段判定**前面**：接点就长在
            #    节点边上，线段端点也在这里，先判线段会把"拖新线"吃成"选中旧线"
            port_id, side, port_side = self._port_hit_detail(pos)
            if port_id and side == "out":
                self._link_from = port_id
                self._link_side = port_side
                self._link_to = QPointF(pos)
                self._selected_edge = None
                self.update()
                return
            if port_id and side == "in":
                # 拖入点 = 重连：这条线的"下游"是 port_id，改接到别处去
                self._relink_to = port_id
                self._link_to = QPointF(pos)
                # 画出它现在连着谁，拖的时候有根线跟着走
                src = self._upstream_of(port_id)
                self._link_from = src
                self._selected_edge = None
                self.update()
                return
            # 4) 点到连线 → 选中（选中后中点出现 ✕，Delete 也能删）
            edge = self._edge_at(pos)
            if edge is not None:
                self._selected_edge = edge
                self.selection = []
                self.selectionChanged.emit([])
                self.update()
                return
            self._selected_edge = None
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
            if not self._drag_moved:
                if (pos - self._press_pos).manhattanLength() <= 3:
                    return
                self._push_undo()
                self._drag_moved = True
            self._tail_hover = (len(self.selection) == 1 and self.is_floating(self._drag_id)
                                and self._tail_box().contains(QPointF(pos)))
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
        port_id, port_side = self._port_hit(pos)
        if port_id:
            self.setCursor(Qt.CrossCursor)
            self.setToolTip(self._port_tooltip(port_id, port_side))
        elif hover_id:
            self.setCursor(Qt.OpenHandCursor)
            self.setToolTip("")
        else:
            self.setCursor(Qt.ArrowCursor)
            self.setToolTip("")
        super().mouseMoveEvent(event)

    def _port_tooltip(self, item_id: str, side: str) -> str:
        """鼠标停在接点上时给一句说明。

        分支的两个出点长得一样（只有颜色不同），没有文字提示的话用户
        不知道哪个是命中、哪个是未命中。
        """
        branch = self._branch_of(item_id)
        if side == "in":
            return "入点：把别的积木连到这里"
        if branch is not None:
            ports = self._branch_ports(item_id)
            pos = self._mouse_pos if hasattr(self, "_mouse_pos") else QPoint()
            # 判断更靠近哪个点
            d_then = (QPointF(pos) - ports["then"]).manhattanLength()
            d_else = (QPointF(pos) - ports["else"]).manhattanLength()
            if d_then <= d_else:
                return (f"命中出口（绿）：画面有「{branch.get('label') or '条件'}」时走这条\n"
                        f"命中段有 {branch['then']} 步")
            return (f"未命中出口（橙）：画面没有「{branch.get('label') or '条件'}」时走这条\n"
                    f"未命中段有 {branch['else']} 步")
        return "出点：从这里拖线连到别的积木"

    def _floating_ready_to_join(self, floating_id: str) -> tuple[str, str]:
        """游离积木是否**可以接进流程**。返回 ``(上游流程节点, 下游流程节点)``。

        规则（用户要的）：
        * **入点**必须能摸到流程——顺着入边往上走，穿过别的游离积木，
          找到的流程节点就是"上游"。没有上游，就不知道该插在哪。
        * **出点**必须有连线——连到流程节点最好（下游确定），连到别的
          游离积木也算（那是"下面还有东西"，整串一起接）。
          出点空着 = 断头，说明用户还没画完，先不接。

        下游能摸到流程节点时返回它，摸不到（接在末端）返回空串，
        由调用方把整串接到流程末尾。
        """
        if self.flow is None:
            return "", ""
        items = {str(i.get("id") or "") for i in self.flow.items}
        edges = self.flow.link_edges()
        upstream: dict[str, list[str]] = {}
        downstream: dict[str, list[str]] = {}
        for edge in edges:
            src, dst = edge[0], edge[1]
            downstream.setdefault(src, []).append(dst)
            upstream.setdefault(dst, []).append(src)

        def walk(start: str, table: dict[str, list[str]]) -> str:
            seen = {start}
            queue = list(table.get(start) or [])
            while queue:
                node = queue.pop(0)
                if node in seen:
                    continue
                seen.add(node)
                if node in items:
                    return node
                queue.extend(table.get(node) or [])
            return ""

        up = walk(floating_id, upstream)
        down = walk(floating_id, downstream)
        # 出点一条线都没有 = 断头，还不该接
        if not (downstream.get(floating_id) or []):
            return up, ""
        return up, down

    def _join_floating(self, floating_id: str, prefer_after: str = "") -> str:
        """把游离积木接进流程。要求**入点能摸到流程**、**出点有连线**。

        ``prefer_after`` 是刚连上的那个锚点，两头都连上时优先插在它后面；
        没给就用入边的来源。

        和流程之间还**夹着别的游离积木**时（``4 → A → B``），会把整串按
        连线顺序一起接进来——不然只接了这一块，另一块仍孤零零挂在外面。
        """
        if self.flow is None:
            return ""
        item = self._by_id(floating_id)
        if item is None:
            return ""
        up, down = self._floating_ready_to_join(floating_id)
        if not up:
            return ""      # 入点没接上流程，外面会给提示
        if not down and not (self.flow.link_edges() and self._has_outgoing(floating_id)):
            return ""      # 出点空着（断头）
        chain = self._floating_chain(floating_id, up)
        if floating_id not in chain:
            chain.append(floating_id)
        anchor = self._by_id(up)
        if anchor is None or anchor not in self.flow.items:
            return ""
        self._push_undo()
        insert_after = anchor
        names: list[str] = []
        for node_id in chain:
            node = self._by_id(node_id)
            if node is None or node in self.flow.items:
                continue
            # **不动位置**：接入流程只改"它在流程里的位置（顺序）"，
            # 用户在图上把它摆在哪就是哪。以前这里顺手把它挪到锚点下方，
            # 用户看到的是"连上线积木就被拉走了"。
            self._drop_floating(node_id)
            index = self.flow.items.index(insert_after)
            self.flow.items.insert(index + 1, node)
            names.append(self._label_of(node)[0])
            insert_after = node
        if not names:
            return ""
        anchor_name = self._label_of(anchor)[0]
        joined = "、".join(f"「{n}」" for n in names)
        return f"{joined}已接入流程，排在「{anchor_name}」后面"

    def _has_outgoing(self, node_id: str) -> bool:
        """这个节点有没有出边（不管通向哪）。"""
        if self.flow is None:
            return False
        return any(edge[0] == node_id for edge in self.flow.link_edges())

    def _floating_chain(self, start: str, up: str) -> list[str]:
        """从流程节点 ``up`` 顺着连线走，返回中间那串**游离积木**的 id。

        走到流程节点或断头就停。``start`` 所在那条支路优先。
        """
        if self.flow is None:
            return []
        items = {str(i.get("id") or "") for i in self.flow.items}
        downstream: dict[str, list[str]] = {}
        for edge in self.flow.link_edges():
            downstream.setdefault(edge[0], []).append(edge[1])

        chain: list[str] = []
        seen: set[str] = {up}
        node = up
        while True:
            nxt = [d for d in (downstream.get(node) or []) if d not in seen]
            if not nxt:
                break
            # 有多条岔路时，优先走含 start 的那条
            pick = next((d for d in nxt if d == start or self._reaches(d, start, downstream)),
                        nxt[0])
            if pick in items:
                break
            chain.append(pick)
            seen.add(pick)
            node = pick
        return chain

    @staticmethod
    def _reaches(node: str, target: str, downstream: dict[str, list[str]]) -> bool:
        """从 ``node`` 沿着出边能不能走到 ``target``。"""
        seen = {node}
        queue = list(downstream.get(node) or [])
        while queue:
            cur = queue.pop(0)
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            queue.extend(downstream.get(cur) or [])
        return False

    def _node_near(self, pos: QPoint, margin: int = 18) -> str:
        """点到节点**外面一点点**也算命中。

        松手容错：拖线时鼠标经常停在节点边缘或刚出边界，严格的"点在矩形
        内"会判成没命中，线就白画了。这里把矩形外扩 ``margin`` 像素再判，
        优先取中心最近的，避免两个节点外扩区域重叠时选错。
        """
        point = QPointF(pos)
        best = ""
        best_dist = None
        for item in self._all_nodes():
            if item.get("kind") == "note":
                continue
            item_id = str(item.get("id") or "")
            rect = self._rect_of(item_id).adjusted(-margin, -margin, margin, margin)
            if not rect.contains(point):
                continue
            center = self._rect_of(item_id).center()
            dist = (point - center).manhattanLength()
            if best_dist is None or dist < best_dist:
                best, best_dist = item_id, dist
        return best

    def _hover_target_at(self, pos: QPoint) -> str:
        """鼠标所在的节点——**包括它上方的悬停小按钮区域**。

        小按钮画在节点外面（``rect.top() - 26``），如果只认节点矩形，
        鼠标一移到按钮上 hover 就断了，按钮当场消失，永远点不到。
        """
        item_id = self._node_at(pos)
        if item_id:
            return item_id
        # 游离积木也算：它的编辑/删除按钮同样要能悬停出来
        for item in self._all_nodes():
            node_id = str(item.get("id") or "")
            rect = self._rect_of(node_id)
            zone = QRectF(rect.left(), rect.top() - MINI - MINI_GAP - MINI_SLOP,
                          rect.width(), MINI + MINI_GAP + MINI_SLOP)
            if zone.contains(QPointF(pos)):
                return node_id
        return ""

    def _upstream_of(self, item_id: str) -> str:
        """列表里排在这个节点前面、并且直接连着它的那个节点。"""
        items = self._items()
        for index, item in enumerate(items):
            if str(item.get("id") or "") == item_id and index > 0:
                return str(items[index - 1].get("id") or "")
        return ""

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._relink_to:
            # 重连：把 _relink_to 这个下游节点接到松手的那个节点后面
            target = self._node_at(pos)
            relink = self._relink_to
            self._relink_to = ""
            self._link_from = ""
            self._link_side = ""
            self._link_to = None
            if (target and target != relink and self.flow is not None
                    and not self.is_floating(relink)):
                target_item = self._by_id(target)
                relink_item = self._by_id(relink)
                if (target_item is not None and relink_item is not None
                        and target_item in self.flow.items
                        and relink_item in self.flow.items
                        and not self.is_floating(target)):
                    moved = self._by_id(relink)
                    if moved in self.flow.items:
                        old = self.flow.items.index(moved)
                        self.flow.items.remove(moved)
                        new = self.flow.items.index(target_item) + 1
                        if new == old:
                            self.flow.items.insert(old, moved)
                        else:
                            self._push_undo()
                            self.flow.items.insert(new, moved)
                            self.changed.emit()
            self.update()
            return
        if self._link_from:
            # 目标判定要宽容：用户常常在节点**边缘**、或者刚出边界一点点
            # 就松手，_node_at 用的是"点在矩形内"，这时候命不中，于是
            # 拖出来的线看着画了却什么都没发生。
            target = self._node_at(pos)
            if not target:
                port_id, _side = self._port_hit(pos)
                if port_id:
                    target = port_id
            if not target:
                target = self._node_near(pos)
            source = self._link_from
            source_side = self._link_side
            self._link_from = ""
            self._link_side = ""
            self._link_to = None
            if not target:
                self.message.emit("没连上：松手的位置不在任何积木上", "warn")
            elif target == source:
                self.message.emit("没连上：起点和终点是同一块积木", "warn")
            elif self.flow is not None:
                # 拖出点 → 入点 = 加一条连线。连线是独立数据（G6 模型），
                # 加线本身不动位置、不动顺序。分支出口名一起存下来，
                # 画的时候只画从那个口出去的一根。
                self._push_undo()
                added = self.flow.add_edge(source, target,
                                           side=source_side if source_side else "")
                src_name = self._label_of(self._by_id(source) or {})[0]
                dst_name = self._label_of(self._by_id(target) or {})[0]
                if not added:
                    # 这条线本来就在。**仍然要试着接游离积木**：用户常见的
                    # 情形是两根线早都画好了、只是当时不满足条件没接入，
                    # 现在条件够了再拉一下应该能接进去。以前这里直接
                    # 报"已经连着"就返回，于是游离积木永远接不进去。
                    joined = ""
                    free = next((f for f in (source, target) if self.is_floating(f)), "")
                    if free:
                        joined = self._join_floating(free)
                    self.update()
                    self.changed.emit()
                    if joined:
                        self.message.emit(joined, "ok")
                    elif not free:
                        self._undo.pop()
                        self.message.emit("这两块积木已经连着", "info")
                    else:
                        up, _down = self._floating_ready_to_join(free)
                        missing = []
                        if not up:
                            missing.append("入点（接上流程的那根）")
                        if not self._has_outgoing(free):
                            missing.append("出点（下一块积木）")
                        if missing:
                            fname = self._label_of(self._by_id(free) or {})[0]
                            self.message.emit(
                                f"「{fname}」还差{' 和 '.join(missing)}没连上，"
                                "两头都连上才会接进流程", "info")
                        else:
                            self._undo.pop()
                            self.message.emit("这两块积木已经连着", "info")
                else:
                    # 游离积木：**入点接上流程、出点有下文**才接进去。
                    # 以前还要求锚点本身是流程节点，于是"流程 → 游离A → 游离B"
                    # 这种从流程拉到游离积木的操作永远不触发接入。
                    # 现在只要这一头是游离的就试，锚点是不是流程由
                    # `_floating_ready_to_join` 统一判断（它会穿过别的游离积木）。
                    joined = ""
                    pending = ""
                    for free_id in (source, target):
                        if not self.is_floating(free_id):
                            continue
                        joined = self._join_floating(free_id)
                        if not joined:
                            up, down = self._floating_ready_to_join(free_id)
                            has_out = self._has_outgoing(free_id)
                            missing = []
                            if not up:
                                missing.append("入点（接上流程的那根）")
                            if not has_out:
                                missing.append("出点（下一块积木）")
                            fname = self._label_of(self._by_id(free_id) or {})[0]
                            pending = (f"「{fname}」还差{' 和 '.join(missing)}没连上，"
                                       "两头都连上才会接进流程")
                        break
                    self.update()
                    self.changed.emit()
                    if joined:
                        self.message.emit(joined, "ok")
                    elif pending:
                        self.message.emit(pending, "info")
                    elif added:
                        self.message.emit(f"已连接「{src_name}」→「{dst_name}」", "ok")
            self.update()
            return
        if self._drag_id:
            item = self._by_id(self._drag_id)
            append = (self._drag_moved and len(self.selection) == 1 and self.is_floating(self._drag_id)
                      and self._tail_box().contains(QPointF(pos)))
            self._drag_id = ""
            self._tail_hover = False
            self._drag_multi_start = {}
            self.setCursor(Qt.ArrowCursor)
            if self._drag_moved and not (append and self._append_at_tail(item)):
                self.refresh_size()
                self.changed.emit()
            self._drag_moved = False
            self.update()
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
        """右键：点在线上 → 连线菜单；点在节点上 → 节点菜单；空白 → 通用菜单。"""
        pos = event.pos()
        item_id = self._node_at(pos)
        kind = self._menu_kind_at(pos)
        if kind == "edge":
            edge = self._edge_at(pos)
            if edge is not None:
                self._selected_edge = edge
                self.selection = []
                self.selectionChanged.emit([])
                self.update()
                self._edge_menu(edge, event.globalPos())
                return
        if item_id and item_id not in self.selection:
            self.selection = [item_id]
            self.selectionChanged.emit(list(self.selection))
            self.update()
        self._build_node_menu(pos).exec(event.globalPos())

    def _first_item_id(self) -> str:
        items = self._items()
        return str(items[0].get("id") or "") if items else ""

    def _detach_selection(self) -> int:
        """把选中的流程节点摘出流程，变成游离积木（不执行、不连线）。"""
        if self.flow is None or not self.selection:
            return 0
        gone = [self._by_id(i) for i in self.selection]
        gone = [g for g in gone if g is not None and g in self.flow.items]
        if not gone:
            return 0
        self._push_undo()
        for item in gone:
            self.flow.items.remove(item)
            self.flow.floating.append(item)
        self.update()
        self.changed.emit()
        return len(gone)

    def _menu_kind_at(self, pos: QPoint) -> str:
        """右键该弹哪种菜单：``node`` / ``edge`` / ``blank``。

        单独抽出来是为了能测——``contextMenuEvent`` 末尾会 ``exec()``，
        离屏下会阻塞。
        """
        if self._node_at(pos):
            return "node"
        if self._edge_at(pos) is not None:
            return "edge"
        return "blank"

    def _build_node_menu(self, pos: QPoint) -> QMenu:
        menu = QMenu(self)
        count = len(self.selection)
        floating = [i for i in self.selection if self.is_floating(i)]
        if count == 1:
            item = self._by_id(self.selection[0]) or {}
            if item.get("kind") == "note":
                menu.addAction("编辑备注…", lambda: self._ask_note(item))
            elif floating:
                # 游离积木：最要紧的是"怎么把它接进去"，别只给通用项
                head = menu.addAction("游离积木 · 还没接进流程")
                head.setEnabled(False)
                menu.addSeparator()
                # 图里所有"编辑"都是**编辑这一项在本流程里的参数**，
                # 和节点右上角的铅笔按钮同一个弹窗。要改积木本身（加步骤、
                # 改动作）请去左边的积木库——那里才是积木库的事。
                menu.addAction("编辑流程项…",
                               lambda: self.nodeDoubleClicked.emit(self.selection[0]))
                menu.addAction("接到流程末尾", lambda: self._attach_floating(
                    self.selection[0]))
                menu.addAction("挪到第一个", lambda: self._attach_floating(
                    self.selection[0], self._first_item_id()))
                menu.addAction("重命名…", lambda: self._ask_rename(self.selection[0]))
                menu.addSeparator()
            else:
                menu.addAction("编辑流程项…",
                               lambda: self.nodeDoubleClicked.emit(self.selection[0]))
                menu.addAction("重命名…", lambda: self._ask_rename(self.selection[0]))
                label = "启用" if item.get("disabled") else "停用"
                menu.addAction(label, self.toggle_disabled)
                # 掉线的积木（删过线）：它在列表里但不会执行，先把它说清楚，
                # 再给一个"接回去"的入口——不然用户只能猜为什么没生效。
                if self.is_isolated_block(self.selection[0]):
                    warn = menu.addAction("⚠ 这块没连线，不会执行")
                    warn.setEnabled(False)
                    _ids = [str(i.get("id") or "") for i in self._items()]
                    _idx = _ids.index(self.selection[0]) if self.selection[0] in _ids else -1
                    if _idx > 0:
                        menu.addAction("接到上一块后面",
                                       lambda: self.restore_link(self.selection[0]))
                # 这个节点和它上一项之间**没有线**（被删过 / 从没连过）：
                # 给个显眼的入口。线删掉之后右键也点不到它，只能在节点上恢复。
                _ids = [str(i.get("id") or "") for i in self._items()]
                _idx = _ids.index(self.selection[0]) if self.selection[0] in _ids else -1
                if _idx > 0:
                    _prev = _ids[_idx - 1]
                    if (_prev, self.selection[0]) not in self._edges():
                        menu.addAction("接上和上一块积木之间的连线",
                                       lambda: self.restore_link(self.selection[0]))
                menu.addAction("移出流程（变成游离积木）", self._detach_selection)
                # 起点：绿点画在那块左边，流程就从它开始沿连线往下跑。
                # 自动规则是"没有入线的第一块"，有环的时候挑不出来，得能手点。
                _cur_start = self.flow.start_node_id() if self.flow else ""
                _picked = str(self.flow.start_id or "") if self.flow else ""
                if len(self.selection) == 1:
                    if self.selection[0] == _cur_start:
                        _mark = menu.addAction("✓ 已经是起点（从这里开始执行）")
                        _mark.setEnabled(False)
                    else:
                        menu.addAction("设为起点（从这里开始执行）",
                                       self.set_selection_as_start)
                    if _picked:
                        _cur_item = self._by_id(_cur_start)
                        _cur_name = (self._label_of(_cur_item)[0]
                                     if _cur_item else _cur_start)
                        menu.addAction(f"取消手动起点（回到自动：「{_cur_name}」）",
                                       self.clear_start)
            menu.addSeparator()
        if count >= 1:
            menu.addAction(f"复制 ({count})", self.duplicate_selection)
            menu.addAction(f"剪切 ({count})", self._cut)
            menu.addAction(f"删除 ({count})", self.delete_selection)
            menu.addSeparator()
        # 右键粘贴：贴在鼠标点的地方，不是流程末尾
        paste_at = QPoint(pos.x() - self._pan.x(), pos.y() - self._pan.y())
        if self._clipboard:
            menu.addAction(f"粘贴到此处 ({len(self._clipboard)})",
                           lambda: self.paste(paste_at))
        else:
            menu.addAction("粘贴（剪贴板为空）", self.paste).setEnabled(False)
        menu.addSeparator()
        menu.addAction("在此插入积木…", lambda: self.requestAddBlock.emit(
            {"x": pos.x() - self._pan.x(), "y": pos.y() - self._pan.y()}))
        menu.addAction("添加备注便签…", lambda: self._add_note_here(
            QPoint(pos.x() - self._pan.x(), pos.y() - self._pan.y())))
        menu.addSeparator()
        menu.addAction("全选", lambda: self._select_all())
        menu.addAction("自动整理布局", self.tidy_layout)
        menu.addAction("恢复默认布局", self.reset_layout)
        menu.addAction("按列表顺序补全所有连线", self.restore_all_links)
        if self._undo:
            menu.addAction("撤销", self.undo)
        if self._redo:
            menu.addAction("重做", self.redo)
        return menu

    def _edge_menu(self, edge: tuple[str, str], global_pos) -> None:
        """右键连线的菜单：断开、把下游挪走。

        拆成 build + exec 两段：``_build_edge_menu`` 可测（不会阻塞），
        这里只负责弹出来。
        """
        self._build_edge_menu(edge).exec(global_pos)

    def _build_edge_menu(self, edge: tuple[str, str]) -> QMenu:
        src, dst = edge
        src_item = self._by_id(src) or {}
        dst_item = self._by_id(dst) or {}
        src_name = self._label_of(src_item)[0]
        dst_name = self._label_of(dst_item)[0]

        menu = QMenu(self)
        header = menu.addAction(f"连线：{src_name} → {dst_name}")
        header.setEnabled(False)
        header.setObjectName("edge_header")
        menu.addSeparator()
        menu.addAction("删除这条连线（下面那段不跑）",
                       lambda: self._cut_edge(edge)).setObjectName("edge_cut")
        menu.addSeparator()
        menu.addAction(f"只把「{dst_name}」挪到下一个之后",
                       lambda: self._move_after_next(dst)).setObjectName("edge_move_next")
        menu.addAction(f"把「{dst_name}」挪到末尾",
                       lambda: self._move_to_end(dst)).setObjectName("edge_move_end")
        menu.addSeparator()
        menu.addAction("撤销", self.undo).setObjectName("edge_undo")
        return menu

    def _cut_edge(self, edge: tuple[str, str]) -> bool:
        """断开**指定的**那条线。

        菜单里不能绑 ``delete_selected_edge``：它读 ``self._selected_edge``，
        菜单弹出期间这个状态可能被别的操作清掉，点了没反应。把边直接
        闭包进来最稳。
        """
        self._selected_edge = edge
        return self.delete_selected_edge()

    def _move_after_next(self, item_id: str) -> None:
        """把节点挪到它的**下一个**之后——只拆开这一条线，少动别人。

        "删线"在列表模型里只能靠挪开实现。挪到末尾会把它的邻居关系
        全打乱；挪到下一个之后只影响紧邻的两条线，副作用最小。
        """
        if self.flow is None:
            return
        item = self._by_id(item_id)
        if item is None or item not in self.flow.items:
            return
        items = self._items()
        index = next((n for n, i in enumerate(items)
                      if str(i.get("id") or "") == item_id), -1)
        if index < 0 or index + 1 >= len(items):
            return
        following = items[index + 1]
        self._push_undo()
        self.flow.items.remove(item)
        self.flow.items.insert(self.flow.items.index(following) + 1, item)
        self._selected_edge = None
        self.update()
        self.changed.emit()

    def restore_link(self, item_id: str) -> bool:
        """把某个节点和它**上一项**之间的线接回去。

        连线是独立数据，删了就删了，"恢复"就是重新加一条。这里默认接到
        列表里它前面那一项上——绝大多数情况用户要的就是这个。
        """
        if self.flow is None:
            return False
        items = self._items()
        index = next((n for n, i in enumerate(items)
                      if str(i.get("id") or "") == item_id), -1)
        if index <= 0:
            return False
        prev = str(items[index - 1].get("id") or "")
        self._push_undo()
        if not self.flow.add_edge(prev, item_id):
            self._undo.pop()
            return False
        self.update()
        self.changed.emit()
        return True

    def restore_all_links(self) -> int:
        """按列表顺序把所有缺失的相邻连线补回来。"""
        if self.flow is None:
            return 0
        self._push_undo()
        items = self._items()
        n = 0
        for a, b in zip(items, items[1:]):
            src = str(a.get("id") or "")
            dst = str(b.get("id") or "")
            if src and dst and self.flow.add_edge(src, dst):
                n += 1
        if not n:
            self._undo.pop()
            return 0
        self.update()
        self.changed.emit()
        return n

    def _move_to_end(self, item_id: str) -> None:
        if self.flow is None:
            return
        item = self._by_id(item_id)
        if item is None or item not in self.flow.items:
            return
        if self.flow.items[-1] is item:
            return
        self._push_undo()
        self.flow.items.remove(item)
        self.flow.items.append(item)
        self._selected_edge = None
        self.update()
        self.changed.emit()

    def _cut(self) -> None:
        self.copy_selection()
        self.delete_selection()

    def _relayout_by_order(self) -> None:
        """按当前列表顺序重新竖排**流程节点**，并把游离积木排到右边。

        只在**顺序真的变了**的地方调用（粘贴、接进流程）。拖动节点不调
        这个——用户拖出来的位置就是他要的位置，不能被自动对齐冲掉。
        """
        for n, item in enumerate(self._items()):
            item_id = str(item.get("id") or "")
            pos = self._pos_of(item_id)
            new_y = MARGIN_Y + n * (NODE_H + NODE_GAP)
            if pos.y() == new_y:
                continue
            new_pos = QPoint(pos.x(), new_y)
            self._positions[item_id] = new_pos
            item["_x"], item["_y"] = new_pos.x(), new_pos.y()

    def _layout_floating_column(self) -> None:
        """把游离积木排到流程右侧一列。

        游离积木不执行，夹在流程节点中间时看起来像流程的一环
        （"1、虚线、虚线、2"），连线还会从它身上穿过去。排到右边就一目
        了然：那边是"还没接进来的"。
        """
        free = self._floating()
        if not free:
            return
        column_x = MARGIN_X + NODE_W + 90
        for n, item in enumerate(free):
            item_id = str(item.get("id") or "")
            new_pos = QPoint(column_x, MARGIN_Y + n * (NODE_H + NODE_GAP))
            self._positions[item_id] = new_pos
            item["_x"], item["_y"] = new_pos.x(), new_pos.y()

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

    def _add_note_here(self, at: QPoint) -> None:
        """空白处右键添加便签：先问内容，再放在点的位置。

        以前是直接 ``add_note("在这里写备注")`` 不问内容，加上便签压根
        没被绘制，用户以为这个功能是坏的。
        """
        from PySide6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getMultiLineText(
            self, "添加备注便签", "写点什么（只是画在图上，不会被引擎执行）：", "")
        if not ok:
            return
        if not text.strip():
            text = "备注"
        item_id = self.add_note(text, at)
        self.refresh_size()
        self.selection = [item_id]
        self.selectionChanged.emit([item_id])
        self.update()

    # --- 拖放 ---------------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MIME_BLOCK):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasFormat(MIME_BLOCK):
            self._tail_hover = self._library_tail_hit(event.position())
            self.update()
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event) -> None:
        self._tail_hover = False
        self.update()
        event.accept()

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
        self._tail_hover = False
        if self._library_tail_hit(QPointF(pos)):
            self._push_undo()
            item = {"kind": "block", "block": block_key, "disabled": False, "id": uuid.uuid4().hex[:10]}
            if not self._append_at_tail(item):
                self._undo.pop()
                event.ignore()
                self.update()
                return
        else:
            self.add_block(block_key, pos - self._pan)
        self.refresh_size()
        event.acceptProposedAction()

    def wheelEvent(self, event) -> None:  # noqa: N802
        """滚轮：滚的是外层 QScrollArea。

        只写 ``event.ignore()`` 不管用——那只是把事件**标成未处理**，
        Qt 不会替你转给滚动区（本控件的父级是 viewport，不是 QScrollArea），
        所以滚轮完全没反应。这里显式找到所在的滚动区并转发。

        也不用自己维护平移：以前累加 ``_pan`` 没有边界，滚几下坐标就跑到
        很远，节点再也滚不回来。滚动区按控件高度算范围，有天然边界。
        """
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is None:
            event.ignore()
            return
        dy = event.angleDelta().y()
        dx = event.angleDelta().x()
        if not dy and not dx:
            event.ignore()
            return
        # 触控板会给出细分刻度，别把不足一格的全部丢掉
        moved = False
        if dy:
            bar = area.verticalScrollBar()
            step = int(bar.singleStep() or 20) * 3
            pixels = (dy / 120.0) * step
            new = bar.value() - int(round(pixels))
            if new != bar.value():
                bar.setValue(new)
                moved = True
        if dx and not moved and not dy:
            hbar = area.horizontalScrollBar()
            step = int(hbar.singleStep() or 20) * 3
            hbar.setValue(hbar.value() - int(round((dx / 120.0) * step)))
            moved = hbar.maximum() > hbar.minimum()
        if moved:
            event.accept()
        else:
            event.ignore()

    def _content_height(self) -> int:
        """所有节点下边界 + 余量，给外层滚动区定高度。"""
        bottom = MARGIN_Y
        for item in self._all_nodes():
            bottom = max(bottom, int(self._rect_of(str(item.get("id") or "")).bottom()))
        return max(320, bottom + MARGIN_Y + 40)

    def refresh_size(self) -> None:
        """内容变化后调整自身高度，让滚动区知道要滚多远。

        除了改自己的最小高度，还要通知外层滚动区重新算范围——只改
        minimumHeight 不会立刻触发重算，得等下一次布局，表现就是
        "内容明明超出去了，滚动条却不动"。
        """
        height = self._content_height()
        if self.minimumHeight() != height:
            self.setMinimumHeight(height)
            self.updateGeometry()
        self.update()
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        if parent is not None:
            # 让滚动区按新的 widget 尺寸重算滚动范围
            parent.widget().updateGeometry()
            parent.viewport().update()


def _iter_all_branches(steps):
    """递归列出所有分支步骤（含 then/else 里嵌套的）。"""
    for step in steps:
        yield from _iter_all_branches(step.then_steps)
        yield from _iter_all_branches(step.else_steps)
        if step.action == "branch":
            yield step


def _target_name_for(view, item_id: str) -> str:
    """某个流程节点"叫什么"，用来和分支的 then_to / else_to 比对。"""
    names = view._flow_item_names()
    items = view._items()
    for index, item in enumerate(items):
        if str(item.get("id") or "") == item_id and index < len(names):
            return names[index]
    return ""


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
