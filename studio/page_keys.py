"""页面 3：键位映射。

这里维护的就是 ``flow.json`` 里的 ``keymap`` —— **名字 → 屏幕坐标**：

    {"menu_button": [680, 460], "bag_entry": [672, 474], ...}

流程里写 ``{"by": "key", "key": "bag_entry"}`` 就点这个坐标。
app / 采集引擎完全按这份 keymap 解析，所以这一页只改坐标、不动结构。

旁边那张「坐标表」是给 ``by: key`` 的老写法用的别名表，推送时和 keymap 合并，
同名时不覆盖主表。
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QFormLayout,
                               QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QScrollArea, QSpinBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from . import themes
from .model import Game, KeyBinding, new_id, slugify, unique_key
from .widgets import (Card, clear_layout, EmptyState, hbox, IconButton, PageHeader,
                      Pill, SafeSpinBox, Separator)


class KeyBadge(QFrame):
    """把一个坐标画成小方块。"""

    def __init__(self, x: int, y: int, color: str = "#7B61FF", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._x, self._y = x, y
        self._color = QColor(color)
        self.setFixedSize(74, 34)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        fill = QColor(self._color)
        fill.setAlpha(38)
        painter.setBrush(fill)
        border = QColor(self._color)
        border.setAlpha(170)
        painter.setPen(border)
        painter.drawRoundedRect(rect, 8, 8)
        font = QFont(painter.font())
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(self._color).lighter(145))
        painter.drawText(rect, Qt.AlignCenter, f"{self._x},{self._y}")
        painter.end()


class KeyRow(QFrame):
    """键位表的一行。"""

    editRequested = Signal(str)
    deleteRequested = Signal(str)
    captureRequested = Signal(str)

    def __init__(self, binding: KeyBinding, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.binding = binding
        self._hover = False
        self.setFixedHeight(60)
        self.setMouseTracking(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 12, 8)
        layout.setSpacing(14)

        self.badge = KeyBadge(binding.x, binding.y, binding.color)
        layout.addWidget(self.badge)

        names = QVBoxLayout()
        names.setSpacing(2)
        label = QLabel(f"{binding.label}   <span style='color:#5D6B85'>{binding.action}</span>")
        label.setTextFormat(Qt.RichText)
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        label.setFont(font)
        names.addWidget(label)
        sub = QLabel(f"keymap: \"{binding.action}\": [{binding.x}, {binding.y}]")
        sub.setObjectName("Mono")
        names.addWidget(sub)
        layout.addLayout(names, 1)

        if binding.note:
            note = QLabel(binding.note)
            note.setObjectName("Dim")
            layout.addWidget(note)

        self.btn_capture = QPushButton("设坐标")
        self.btn_capture.setObjectName("Ghost")
        self.btn_capture.setFixedHeight(28)
        self.btn_capture.setToolTip("弹出坐标输入，改 X/Y")
        self.btn_capture.clicked.connect(lambda: self.editRequested.emit(self.binding.id))
        layout.addWidget(self.btn_capture)
        self.btn_del = IconButton("trash", "删除选中的键位", danger=True, parent=self)
        self.btn_del.setObjectName("Ghost")
        self.btn_del.setFixedSize(28, 28)
        self.btn_del.clicked.connect(lambda: self.deleteRequested.emit(self.binding.id))
        layout.addWidget(self.btn_del)
        for button in (self.btn_capture, self.btn_del):
            button.setVisible(False)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.set_buttons(True)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.set_buttons(False)
        self.update()

    def set_buttons(self, value: bool) -> None:
        for button in (self.btn_capture, self.btn_del):
            button.setVisible(value)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        painter.setBrush(QColor(255, 255, 255, 16 if self._hover else 8))
        painter.setPen(QColor(255, 255, 255, 34 if self._hover else 18))
        painter.drawRoundedRect(rect, 11, 11)
        painter.end()


class KeysPage(QWidget):
    #: 页面操作反馈：(文本, 级别)
    notify = Signal(str, str)

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        self.rows: list[KeyRow] = []
        self._build()

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(16)
        self.header = PageHeader(
            "键位映射",
            "两种键位：坐标（进 flow.json 的 keymap）和键盘键（导出 keymap.<游戏>.json，"
            "流程写 by:press）")
        self.btn_add_key = QPushButton("＋ 键盘键")
        self.btn_add_key.setObjectName("Ghost")
        self.btn_add_key.setCursor(Qt.PointingHandCursor)
        self.btn_add_key.setToolTip(
            "像 MuMu 里按 B 开背包：动作名 → 键盘键。导出成 keymap.<游戏>.json")
        self.btn_add_key.clicked.connect(self.add_key_binding)
        self.header.add(self.btn_add_key)
        self.btn_add = QPushButton("＋ 坐标键位")
        self.btn_add.setObjectName("Primary")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self.add_binding)
        self.header.add(self.btn_add)
        outer.addWidget(self.header)

        body = QHBoxLayout()
        body.setSpacing(16)

        table_card = Card("", "")
        table_card.body.setContentsMargins(12, 12, 12, 12)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.summary = QLabel("")
        self.summary.setObjectName("CardTitle")
        bar.addWidget(self.summary)
        bar.addStretch(1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索…")
        self.search.setFixedWidth(150)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._rebuild_rows())
        bar.addWidget(self.search)
        table_card.add_layout(bar)

        tip = QLabel("改坐标后记得保存；推送时只改 keymap，不会动 blocks / flows 的结构")
        tip.setObjectName("Dim")
        tip.setWordWrap(True)
        table_card.add(tip)

        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 4, 0)
        self.rows_layout.setSpacing(6)
        self.rows_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.rows_host)
        table_card.add(scroll, 1)
        body.addWidget(table_card, 3)

        side = QVBoxLayout()
        side.setSpacing(14)
        coord_card = Card("坐标别名表", "by:key 还能用这些名字；同名时不覆盖上面的主表")
        self.coord_table = QTableWidget(0, 3)
        self.coord_table.setHorizontalHeaderLabels(["名字", "X", "Y"])
        self.coord_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.coord_table.verticalHeader().setVisible(False)
        self.coord_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.coord_table.setMinimumHeight(150)
        self.coord_table.cellChanged.connect(self._on_coord_edited)
        coord_card.add(self.coord_table)
        coord_bar = QHBoxLayout()
        add_coord = QPushButton("＋ 添加")
        add_coord.setObjectName("Ghost")
        add_coord.clicked.connect(self._add_coord)
        del_coord = QPushButton("删除选中")
        del_coord.setObjectName("Ghost")
        del_coord.clicked.connect(self._del_coord)
        coord_bar.addWidget(add_coord)
        coord_bar.addWidget(del_coord)
        coord_bar.addStretch(1)
        coord_card.add_layout(coord_bar)
        side.addWidget(coord_card)

        preview_card = Card("导出预览", "坐标 → flow.json ｜ 键盘键 → keymap.<游戏>.json")
        self.preview = QLabel("")
        self.preview.setObjectName("LogView")
        self.preview.setWordWrap(True)
        self.preview.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.preview.setMinimumHeight(150)
        preview_card.add(self.preview)
        side.addWidget(preview_card)
        side.addStretch(1)
        body.addLayout(side, 2)
        outer.addLayout(body, 1)

    # ------------------------------------------------------------------
    def bind(self, game: Game | None) -> None:
        self.game = game
        self.btn_add.setEnabled(game is not None)
        self._rebuild_rows()
        self._refresh_coords()
        self._refresh_preview()

    def _rebuild_rows(self) -> None:
        clear_layout(self.rows_layout)
        self.rows = []
        if self.game is None:
            self.rows_layout.addWidget(EmptyState("未选择游戏", "先在「游戏」页选一个"))
            self.rows_layout.addStretch(1)
            self.summary.setText("")
            return
        needle = self.search.text().strip().lower()
        shown = 0
        # 先把"键盘键"（如 ESC 关面板）列出来——它们不进 keymap，但要看得见
        key_bindings = [k for k in self.game.keys if k.kind == "key"]
        if key_bindings:
            caption = QLabel("键盘键（走模拟器键位，不写进 keymap）")
            caption.setObjectName("Dim")
            self.rows_layout.addWidget(caption)
            for binding in key_bindings:
                if needle and needle not in f"{binding.label} {binding.action}".lower():
                    continue
                self.rows_layout.addWidget(self._key_chip(binding))
                shown += 1
        for binding in self.game.keys:
            if binding.kind != "coords":
                continue
            if needle and needle not in f"{binding.label} {binding.action}".lower():
                continue
            row = KeyRow(binding, self.rows_host)
            row.editRequested.connect(self._edit_binding)
            row.deleteRequested.connect(self._delete_binding)
            self.rows_layout.addWidget(row)
            self.rows.append(row)
            shown += 1
        self.rows_layout.addStretch(1)
        self.summary.setText(f"{len([k for k in self.game.keys if k.kind == 'coords'])} 个键位")
        if self.game.keys and shown == 0:
            self.rows_layout.insertWidget(0, EmptyState("没有匹配的键位", "换个关键词"))

    def _key_chip(self, binding: KeyBinding) -> QWidget:
        """键盘键一行（ESC 等）：显示键帽，可删。"""
        row = QWidget()
        row.setFixedHeight(52)
        line = QHBoxLayout(row)
        line.setContentsMargins(14, 8, 12, 8)
        line.setSpacing(12)
        badge = QLabel(binding.key.upper() if binding.key else "?")
        badge.setAlignment(Qt.AlignCenter)
        badge.setFixedSize(48, 30)
        color = QColor(binding.color or "#EF4444")
        badge.setStyleSheet(
            f"background: rgba({color.red()},{color.green()},{color.blue()},0.18);"
            f"border: 1px solid rgba({color.red()},{color.green()},{color.blue()},0.65);"
            "border-radius: 7px; font-weight: 700; font-size: 11px;")
        line.addWidget(badge)
        column = QVBoxLayout()
        column.setSpacing(1)
        title = QLabel(f"{binding.label}   <span style='color:#5D6B85'>{binding.action}</span>")
        title.setTextFormat(Qt.RichText)
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        title.setFont(font)
        column.addWidget(title)
        sub = QLabel(binding.note or f'press: "{binding.action}"')
        sub.setObjectName("Dim")
        column.addWidget(sub)
        line.addLayout(column, 1)
        edit = QPushButton("改键")
        edit.setObjectName("Ghost")
        edit.setFixedHeight(26)
        edit.setToolTip("改这个键位按哪个键盘键，以及它在 flow.json 里的名字")
        edit.clicked.connect(lambda: self._edit_key(binding))
        line.addWidget(edit)
        remove = IconButton("trash", "删除这个键盘键", danger=True, parent=row)
        remove.clicked.connect(lambda: self._delete_binding(binding.id))
        line.addWidget(remove)
        for child in (badge, title, sub, edit, remove):
            child.show()
        return row

    def _edit_key(self, binding: KeyBinding, is_new: bool = False) -> bool:
        """改一个键盘键：按哪个键、叫什么名、显示什么。返回是否保存了。

        ``is_new=True`` 时 ``binding`` 还**没进** ``game.keys``，只是草稿：
        点了保存才由调用方加进去，取消就丢掉——不然点开没保存也算添加了。

        ``action`` 是流程里 ``{"by":"press","key":"bag"}`` 引用的名字，
        改它会让已有的按键步骤找不到键位，所以要挡重复名。
        """
        if self.game is None:
            return False
        dialog = QDialog(self)
        dialog.setWindowTitle(("新建键盘键" if is_new else f"键盘键 · {binding.label}"))
        dialog.setMinimumWidth(420)
        form = QFormLayout(dialog)
        f_label = QLineEdit(binding.label)
        f_action = QLineEdit(binding.action)
        f_action.setToolTip("流程里写 {\"by\":\"press\",\"key\":\"这里\"}")
        f_key = QLineEdit(binding.key)
        f_key.setMaxLength(8)
        f_key.setPlaceholderText("单个字符如 b，或 back/home/enter/del/esc")
        f_note = QLineEdit(binding.note)
        f_note.setPlaceholderText("备注，如「MuMu 里把 B 拖到背包按钮上」")
        form.addRow("显示名", f_label)
        form.addRow("流程里引用名", f_action)
        form.addRow("键盘键", f_key)
        form.addRow("备注", f_note)
        hint = QLabel(
            "模拟器那边要先把这个键拖到对应按钮上（MuMu 的按键映射），"
            "脚本才能在游戏里按出效果。")
        hint.setObjectName("Dim")
        hint.setWordWrap(True)
        form.addRow("", hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return False
        action = slugify(f_action.text(), binding.action or "key")
        others = [k.action for k in self.game.keys if k is not binding]
        if action in others:
            self.notify.emit(f"「{action}」已经被别的键位用了，名字没改", "warn")
            action = binding.action
        raw_key = f_key.text().strip()
        # 引擎 Keymap.parse 只认单字符或这几个功能键名，这里先挡掉，
        # 免得导出一份引擎读不了的文件。
        if len(raw_key) == 1 or raw_key.lower() in ("back", "home", "enter", "del", "esc"):
            binding.key = raw_key
        else:
            self.notify.emit(
                f"键盘键「{raw_key}」不合法，保留了原来的「{binding.key}」\n"
                "写单个字符（b/V/x）或 back/home/enter/del/esc", "warn")
        binding.action = action
        binding.label = f_label.text().strip() or binding.action
        binding.note = f_note.text().strip()
        if is_new:
            # 草稿还没进数据，由调用方决定加不加；这里只回“保存了”
            return True
        self._rebuild_rows()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已更新「{binding.label}」：按 {binding.key.upper()} 键", "ok")

    def _refresh_coords(self) -> None:
        self.coord_table.blockSignals(True)
        self.coord_table.setRowCount(0)
        main_names = {k.action for k in (self.game.keys if self.game else [])}
        if self.game is not None:
            for name, value in self.game.coord_keys.items():
                if name in main_names:
                    continue
                row = self.coord_table.rowCount()
                self.coord_table.insertRow(row)
                self.coord_table.setItem(row, 0, QTableWidgetItem(name))
                self.coord_table.setItem(row, 1, QTableWidgetItem(str(value[0])))
                self.coord_table.setItem(row, 2, QTableWidgetItem(str(value[1])))
        self.coord_table.blockSignals(False)

    def _refresh_preview(self) -> None:
        """右侧预览：坐标进 flow.json、键盘键导出成独立文件，分开显示。"""
        if self.game is None:
            self.preview.setText("（没有键位）")
            return
        parts: list[str] = []
        if self.game.press_keys():
            payload = self.game.keymap_payload()
            parts.append(
                f"keymap.{self.game.key}.json（模拟器键位表）\n"
                + json.dumps({"keys": payload["keys"]}, ensure_ascii=False, indent=2))
        coords = self.game.keymap_coords()
        if coords:
            parts.append(
                "flow.json 的 keymap（坐标）\n"
                + json.dumps(coords, ensure_ascii=False, indent=2))
        self.preview.setText("\n\n".join(parts) if parts else "（没有键位）")

    # ------------------------------------------------------------------
    def add_binding(self) -> None:
        # 同 add_key_binding：先弹对话框，点了保存才进数据。
        # 用宽度/高度当默认坐标、再判断是否被改过，太绕——直接拿一个
        # 明显是"还没填"的草稿，让用户填完坐标再保存。
        if self.game is None:
            return
        base = unique_key("panel_entry", [k.action for k in self.game.keys])
        draft = KeyBinding(action=base, label=f"新键位 {len(self.game.keys) + 1}",
                           kind="coords", x=self.game.width // 2, y=self.game.height // 2,
                           color=themes.ACCENTS[len(self.game.keys) % len(themes.ACCENTS)])
        if not self._edit_binding_by_id(None, draft):
            return
        self.game.keys.append(draft)
        self._rebuild_rows()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已添加键位「{draft.label}」：({draft.x},{draft.y})", "ok")

    def add_key_binding(self) -> None:
        """新建一个键盘键（kind=key）：导出到 keymap.<游戏>.json。

        **先弹对话框、点了保存才加进数据**。以前是先 append 再弹窗，
        用户点取消那条空键位仍然留在列表里——"点开没点保存也添加了"。
        """
        if self.game is None:
            return
        used = [k.action for k in self.game.keys]
        base = unique_key("key_action", used)
        draft = KeyBinding(
            action=base, label=f"键盘键 {len(self.game.keys) + 1}",
            kind="key", key="b",
            note="",
            color=themes.ACCENTS[len(self.game.keys) % len(themes.ACCENTS)])
        if not self._edit_key(draft, is_new=True):
            return
        self.game.keys.append(draft)
        self._rebuild_rows()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已添加键盘键「{draft.label}」：按 {draft.key.upper()} 键", "ok")

    def _binding(self, ident: str) -> KeyBinding | None:
        if self.game is None:
            return None
        return next((k for k in self.game.keys if k.id == ident), None)

    def _pick_binding_point(self, dialog: QDialog,
                            f_x: SafeSpinBox, f_y: SafeSpinBox) -> None:
        """拾取坐标键位的 X / Y：截图 → 点一下 → 填好。

        **按窗口真实尺寸取点，不做缩放**（和流程项的拾取同一个原则）：
        拾取是从真实窗口上取的，拿脚本里声明的分辨率去缩它，等于凭空
        改动了用户点的位置。取完如果真实尺寸和脚本声明不一致，
        顺手把脚本分辨率对齐过去。
        """
        from .picker import _alive, pick_point_detail

        game = self.game
        if game is None:
            return
        top = self.window()
        original_pos = None
        detail = None
        try:
            if top is not None and _alive(top):
                original_pos = top.pos()
                from PySide6.QtWidgets import QApplication
                QApplication.processEvents()
            detail = pick_point_detail(int(game.width), int(game.height),
                                       window_title=game.window_hint())
        finally:
            if original_pos is not None and _alive(top):
                try:
                    top.move(original_pos)
                except RuntimeError:
                    pass
        if detail is None:
            return
        point, shot = detail
        if game.launch and game.launch.follow_window_size:
            x, y = game.picked_point(point, shot)
            f_x.setRange(0, game.width - 1)
            f_y.setRange(0, game.height - 1)
            f_x.setValue(x)
            f_y.setValue(y)
            return
        # 数字框的范围是按旧分辨率设的，先放宽再写值，
        # 否则新坐标会被夹到旧的边界上（看着就是"拾取不准"）。
        if shot and len(shot) == 2 and shot[0] > 0 and shot[1] > 0:
            f_x.setRange(0, max(int(shot[0]), 1))
            f_y.setRange(0, max(int(shot[1]), 1))
        f_x.setValue(int(point[0]))
        f_y.setValue(int(point[1]))

        if shot and len(shot) == 2:
            if (int(shot[0]), int(shot[1])) != (int(game.width), int(game.height)):
                old = (int(game.width), int(game.height))
                game.width, game.height = int(shot[0]), int(shot[1])
                self.notify.emit(
                    f"已按实际窗口取点：{shot[0]}×{shot[1]}"
                    f"（脚本原写 {old[0]}×{old[1]}，已对齐）", "ok")
                self.changed.emit()

    def _edit_binding(self, ident: str) -> None:
        binding = self._binding(ident)
        if binding is None:
            return
        self._edit_binding_by_id(ident, binding)

    def _edit_binding_by_id(self, ident: str | None, binding: KeyBinding) -> bool:
        """编辑坐标键位。``ident=None`` 表示 ``binding`` 还是草稿（没进数据）。

        返回是否保存了。草稿模式下调用方负责把它加进 ``game.keys``——
        用户点取消时不能留下一条空键位。
        """
        if self.game is None:
            return False
        is_new = ident is None
        dialog = QDialog(self)
        dialog.setWindowTitle(("新建坐标键位" if is_new
                               else f"键位坐标 · {binding.label}"))
        dialog.setMinimumWidth(400)
        form = QFormLayout(dialog)
        f_label = QLineEdit(binding.label)
        f_action = QLineEdit(binding.action)
        f_x = SafeSpinBox(); f_x.setRange(0, self.game.width)
        f_x.setValue(binding.x); f_x.setSuffix(f"  / {self.game.width}")
        f_y = SafeSpinBox(); f_y.setRange(0, self.game.height)
        f_y.setValue(binding.y); f_y.setSuffix(f"  / {self.game.height}")
        f_note = QLineEdit(binding.note)
        f_note.setPlaceholderText("备注，如「MuMu 里也可以按 B」")
        f_note = QLineEdit(binding.note)
        f_note.setPlaceholderText("备注，如「MuMu 里也可以按 B」")
        form.addRow("显示名", f_label)
        form.addRow("keymap 名字", f_action)
        # X / Y 一行 + 拾取点：屏幕上那个按钮在哪，谁也说不准数字，
        # 截图点一下最省事（和流程项里的「本次点击坐标」一样）。
        xy_row = QWidget()
        xy_line = QHBoxLayout(xy_row)
        xy_line.setContentsMargins(0, 0, 0, 0)
        xy_line.setSpacing(6)
        xy_line.addWidget(QLabel("X"))
        xy_line.addWidget(f_x)
        xy_line.addWidget(QLabel("Y"))
        xy_line.addWidget(f_y)
        btn_pick = QPushButton("拾取点")
        btn_pick.setObjectName("Ghost")
        btn_pick.setCursor(Qt.PointingHandCursor)
        btn_pick.setToolTip(
            "截图 → 在画面上点一下要点的位置 → 自动填好 X / Y。\n\n"
            "也可以直接在上面填数字。按窗口真实尺寸取点，不做缩放。")
        btn_pick.clicked.connect(
            lambda: self._pick_binding_point(dialog, f_x, f_y))
        xy_line.addWidget(btn_pick)
        xy_line.addStretch(1)
        form.addRow("坐标", xy_row)
        form.addRow("备注", f_note)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return False
        others = [k.action for k in self.game.keys if k is not binding]
        action = slugify(f_action.text(), "entry")
        binding.action = action if action not in others else binding.action
        binding.label = f_label.text().strip() or binding.action
        binding.x = f_x.value()
        binding.y = f_y.value()
        binding.note = f_note.text().strip()
        if is_new:
            return True
        self._rebuild_rows()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已更新「{binding.label}」：({binding.x},{binding.y})", "ok")
        return True

    def _delete_binding(self, ident: str) -> None:
        if self.game is None:
            return
        binding = self._binding(ident)
        if binding is None:
            return
        used = [b.label for b in self.game.blocks
                for step in b.steps
                if step.match is not None and step.match.by == "key" and step.match.key == binding.action]
        message = f"删除键位「{binding.label}」？"
        if used:
            message += f"\n\n有 {len(used)} 块积木在用它：{'、'.join(used[:4])}"
        if QMessageBox.question(self, "删除键位", message) != QMessageBox.Yes:
            return
        self.game.keys = [k for k in self.game.keys if k.id != ident]
        self._rebuild_rows()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已删除键位「{binding.label}」", "ok")

    # --- 坐标别名表 ---------------------------------------------------
    def _add_coord(self) -> None:
        if self.game is None:
            return
        name = unique_key("coord_key", list(self.game.coord_keys))
        self.game.coord_keys[name] = [self.game.width // 2, self.game.height // 2]
        self._refresh_coords()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已添加坐标别名 {name}", "ok")

    def _del_coord(self) -> None:
        if self.game is None:
            return
        row = self.coord_table.currentRow()
        if row < 0:
            return
        name = self.coord_table.item(row, 0).text()
        self.game.coord_keys.pop(name, None)
        self._refresh_coords()
        self._refresh_preview()
        self.changed.emit()
        self.notify.emit(f"已删除坐标别名 {name}", "ok")

    def _on_coord_edited(self, row: int, column: int) -> None:
        if self.game is None:
            return
        name_item = self.coord_table.item(row, 0)
        if name_item is None:
            return
        name = name_item.text().strip()
        try:
            x = int(self.coord_table.item(row, 1).text())
            y = int(self.coord_table.item(row, 2).text())
        except (AttributeError, ValueError):
            return
        self.game.coord_keys[name] = [max(0, x), max(0, y)]
        self._refresh_preview()
        self.changed.emit()
