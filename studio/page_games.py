"""页面 2：游戏管理。每个游戏一份独立配置（包名、分辨率、按键、积木、流程）。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea,
                               QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from . import themes
from .model import Game, Match, new_id, now_iso, slugify, unique_key
from .themes import icon
from .widgets import (Card, clear_layout, EmptyState, hbox, PageHeader, Pill,
                      SafeComboBox, SafeSpinBox, Separator)


class GameCard(QFrame):
    """游戏卡片（左侧列表项）。"""

    clicked = Signal(str)

    def __init__(self, game: Game, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self._active = False
        self.setFixedHeight(76)
        self.setCursor(Qt.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(12)
        self.badge = QLabel(game.icon or "🎮")
        self.badge.setFixedSize(44, 44)
        self.badge.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.badge)
        column = QVBoxLayout()
        column.setSpacing(3)
        name = QLabel(game.name)
        font = QFont()
        font.setPixelSize(14)
        font.setBold(True)
        name.setFont(font)
        column.addWidget(name)
        sub = QLabel(f"{game.package} · {game.width}×{game.height}")
        sub.setObjectName("Dim")
        column.addWidget(sub)
        layout.addLayout(column, 1)
        flows = QLabel(f"{len(game.flows)} 流程")
        flows.setObjectName("Dim")
        layout.addWidget(flows)
        self._refresh_style()

    def _refresh_style(self) -> None:
        color = QColor(self.game.accent or "#5B8DEF")
        self.badge.setStyleSheet(
            f"background: rgba({color.red()},{color.green()},{color.blue()},0.20);"
            f"border: 1px solid rgba({color.red()},{color.green()},{color.blue()},0.55);"
            "border-radius: 12px; font-size: 20px;")

    def set_active(self, value: bool) -> None:
        self._active = value
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        if self._active:
            color = QColor(self.game.accent or "#5B8DEF")
            grad = QLinearGradient(0, 0, self.width(), 0)
            fill = QColor(color)
            fill.setAlpha(48)
            transparent = QColor(color)
            transparent.setAlpha(8)
            grad.setColorAt(0.0, fill)
            grad.setColorAt(1.0, transparent)
            painter.setBrush(grad)
            painter.setPen(QPen(color, 1.3))
            painter.drawRoundedRect(rect, 13, 13)
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(0, 16, 3, self.height() - 32, 1.5, 1.5)
        else:
            painter.setBrush(QColor(255, 255, 255, 10))
            painter.setPen(QPen(QColor(255, 255, 255, 22), 1))
            painter.drawRoundedRect(rect, 13, 13)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clicked.emit(self.game.id)
        super().mousePressEvent(event)


class GamePage(QWidget):
    #: 页面操作反馈：(文本, 级别)
    notify = Signal(str, str)

    changed = Signal()
    deleteRequested = Signal(str)
    createRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.games: list[Game] = []
        self.current: Game | None = None
        self._loading = False
        self._build()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(16)

        self.header = PageHeader("游戏配置", "每个游戏一份独立配置；切游戏只改包名、分辨率和按键")
        btn_new = QPushButton("＋ 新游戏")
        btn_new.setObjectName("Primary")
        btn_new.setCursor(Qt.PointingHandCursor)
        btn_new.clicked.connect(self.createRequested.emit)
        self.header.add(btn_new)
        self.btn_dup = QPushButton("复制当前游戏")
        self.btn_dup.setObjectName("Ghost")
        self.btn_dup.clicked.connect(self._duplicate)
        self.header.add(self.btn_dup)
        self.btn_del = QPushButton("删除")
        self.btn_del.setObjectName("Danger")
        self.btn_del.clicked.connect(self._delete)
        self.header.add(self.btn_del)
        outer.addWidget(self.header)

        body = QHBoxLayout()
        body.setSpacing(16)

        # 左：列表
        list_card = Card("", "")
        list_card.body.setContentsMargins(10, 10, 10, 10)
        self.list_host = QWidget()
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(self.list_host)
        list_card.add(scroll, 1)
        list_card.setFixedWidth(330)
        body.addWidget(list_card)

        # 右：详情
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_host = QWidget()
        self.detail_layout = QVBoxLayout(self.detail_host)
        self.detail_layout.setContentsMargins(0, 0, 6, 0)
        self.detail_layout.setSpacing(14)
        right_scroll.setWidget(self.detail_host)
        body.addWidget(right_scroll, 1)
        outer.addLayout(body, 1)

        self._build_detail()

    def _build_detail(self) -> None:
        # 基本信息
        info = Card("基本信息", "包名和分辨率决定坐标怎么换算")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        self.f_name = QLineEdit()
        self.f_key = QLineEdit()
        self.f_package = QLineEdit()
        self.f_package.setPlaceholderText("com.example.game")
        self.f_activity = QLineEdit()
        self.f_activity.setPlaceholderText("可留空")
        self.f_w = SafeSpinBox(); self.f_w.setRange(100, 4096)
        self.f_h = SafeSpinBox(); self.f_h.setRange(100, 4096)
        self.f_icon = QLineEdit(); self.f_icon.setMaxLength(2); self.f_icon.setFixedWidth(64)
        self.f_accent = SafeComboBox()
        for name, value in (("靛紫", "#7B61FF"), ("蓝", "#5B8DEF"), ("青", "#22D3EE"),
                            ("绿", "#22C55E"), ("橙", "#F59E0B"), ("粉", "#EC4899"),
                            ("红", "#EF4444"), ("紫", "#A855F7")):
            self.f_accent.addItem(name, value)
        self.f_emulator = SafeComboBox()
        for name, value in (("MuMu 模拟器", "mumu"), ("雷电模拟器", "ld"),
                            ("夜神模拟器", "nox"), ("通用 / 真机", "generic")):
            self.f_emulator.addItem(name, value)
        self.f_servers = QLineEdit()
        self.f_servers.setPlaceholderText("区服，逗号分隔，如 一梦诛仙,瑶光映雪")
        # 调度器 game_id：采集端（手机 app / 电脑端 EXE）按这个数字认游戏。
        # 不填也能用（采集端会按名字猜 + 内置表兜底），但填了最稳，
        # 尤其装到远程机上、拉不到调度器游戏表的时候。
        self.f_game_id = QLineEdit()
        self.f_game_id.setPlaceholderText("如 9005，可留空")
        self.f_game_id.setFixedWidth(120)
        self.f_game_id.setToolTip(
            "调度器里的 game_id（8001 天龙经典 / 9004 梦幻新诛仙 / 9005 烽烟破晓…）。\n"
            "发布时会写进 flow.json 的 game.dispatcher_game_id，\n"
            "采集端据此自动选中本游戏，不用再手工配。")
        self.f_note = QLineEdit()
        self.f_note.setPlaceholderText("备注，如实测确认的键位")

        rows = [
            ("游戏名称", self.f_name), ("游戏 key", self.f_key),
            ("包名", self.f_package), ("启动 Activity", self.f_activity),
        ]
        for row, (caption, widget) in enumerate(rows):
            cap = QLabel(caption)
            cap.setObjectName("Muted")
            grid.addWidget(cap, row, 0)
            grid.addWidget(widget, row, 1, 1, 3)
        res_row = grid.rowCount()
        cap = QLabel("分辨率")
        cap.setObjectName("Muted")
        grid.addWidget(cap, res_row, 0)
        res_box = QWidget()
        res_line = QHBoxLayout(res_box)
        res_line.setContentsMargins(0, 0, 0, 0)
        res_line.addWidget(self.f_w)
        res_line.addWidget(QLabel("×"))
        res_line.addWidget(self.f_h)
        res_line.addSpacing(16)
        res_line.addWidget(QLabel("图标"))
        res_line.addWidget(self.f_icon)
        res_line.addSpacing(8)
        res_line.addWidget(QLabel("主题色"))
        res_line.addWidget(self.f_accent)
        res_line.addStretch(1)
        grid.addWidget(res_box, res_row, 1, 1, 3)
        emu_row = grid.rowCount()
        cap = QLabel("模拟器")
        cap.setObjectName("Muted")
        grid.addWidget(cap, emu_row, 0)
        emu_box = QWidget()
        emu_line = QHBoxLayout(emu_box)
        emu_line.setContentsMargins(0, 0, 0, 0)
        emu_line.addWidget(self.f_emulator, 1)
        emu_line.addSpacing(8)
        emu_cap = QLabel("调度器 game_id")
        emu_cap.setObjectName("Muted")
        emu_line.addWidget(emu_cap)
        emu_line.addWidget(self.f_game_id)
        grid.addWidget(emu_box, emu_row, 1)
        grid.addWidget(QLabel("区服"), emu_row, 2)
        grid.addWidget(self.f_servers, emu_row, 3)
        note_row = grid.rowCount()
        cap = QLabel("备注")
        cap.setObjectName("Muted")
        grid.addWidget(cap, note_row, 0)
        grid.addWidget(self.f_note, note_row, 1, 1, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        info.add_layout(grid)
        self.detail_layout.addWidget(info)

        for widget in (self.f_name, self.f_key, self.f_package, self.f_activity,
                       self.f_servers, self.f_game_id, self.f_note):
            widget.editingFinished.connect(self._apply_fields)
        for widget in (self.f_icon, self.f_w, self.f_h):
            if isinstance(widget, QLineEdit):
                widget.editingFinished.connect(self._apply_fields)
            else:
                widget.valueChanged.connect(self._apply_fields)
        for combo in (self.f_accent, self.f_emulator):
            combo.currentIndexChanged.connect(self._apply_fields)

        # 统计
        stats = Card("这个游戏里有什么", "")
        row = QHBoxLayout()
        row.setSpacing(12)
        self.tile_keys = Pill("0 个按键", "#7B61FF")
        self.tile_blocks = Pill("0 块积木", "#22D3EE")
        self.tile_flows = Pill("0 个流程", "#22C55E")
        self.tile_steps = Pill("0 步", "#F59E0B")
        for pill in (self.tile_keys, self.tile_blocks, self.tile_flows, self.tile_steps):
            row.addWidget(pill)
        row.addStretch(1)
        stats.add_layout(row)
        self.active_hint = QLabel("")
        self.active_hint.setObjectName("Muted")
        stats.add(self.active_hint)
        self.detail_layout.addWidget(stats)

        # 进游戏推进序列
        adv = Card("进游戏推进序列", "登录页 → 启动页 → 角色页，逐个尝试 OCR 文字并点击")
        self.adv_host = QWidget()
        self.adv_layout = QVBoxLayout(self.adv_host)
        self.adv_layout.setContentsMargins(0, 0, 0, 0)
        self.adv_layout.setSpacing(6)
        adv.add(self.adv_host)
        add_row = QHBoxLayout()
        self.adv_text = QLineEdit()
        self.adv_text.setPlaceholderText("要点的按钮文字，如「踏入仙途」")
        btn_add = QPushButton("＋ 添加")
        btn_add.clicked.connect(self._add_advance)
        add_row.addWidget(self.adv_text, 1)
        add_row.addWidget(btn_add)
        adv.add_layout(add_row)
        self.detail_layout.addWidget(adv)

        # 导出/危险区
        tools = Card("快照与迁移", "把当前游戏导出成独立文件，或从文件导入")
        bar = QHBoxLayout()
        bar.setSpacing(8)
        btn_export = QPushButton("导出这个游戏")
        btn_export.setObjectName("Ghost")
        btn_export.clicked.connect(self._export_game)
        btn_import = QPushButton("从文件导入")
        btn_import.setObjectName("Ghost")
        btn_import.clicked.connect(self._import_game)
        bar.addWidget(btn_export)
        bar.addWidget(btn_import)
        bar.addStretch(1)
        tools.add_layout(bar)
        self.detail_layout.addWidget(tools)
        self.detail_layout.addStretch(1)

    # ------------------------------------------------------------------
    def bind(self, games: list[Game]) -> None:
        self.games = games
        current_id = self.current.id if self.current else ""
        self._rebuild_list()
        target = next((g for g in games if g.id == current_id), games[0] if games else None)
        self.select(target.id if target else "")

    def _rebuild_list(self) -> None:
        clear_layout(self.list_layout)
        if not self.games:
            self.list_layout.addWidget(EmptyState("还没有游戏", "点右上角「新游戏」创建"))
        for game in self.games:
            card = GameCard(game, self.list_host)
            card.clicked.connect(self.select)
            card.set_active(bool(self.current and game.id == self.current.id))
            self.list_layout.addWidget(card)
        self.list_layout.addStretch(1)

    def select(self, game_id: str) -> None:
        game = next((g for g in self.games if g.id == game_id), None)
        self.current = game
        for index in range(self.list_layout.count()):
            widget = self.list_layout.itemAt(index).widget()
            if isinstance(widget, GameCard):
                widget.set_active(bool(game and widget.game.id == game.id))
                widget.show()
        if game is None:
            self._set_enabled(False)
            return
        self._set_enabled(True)
        self._loading = True
        self.f_name.setText(game.name)
        self.f_key.setText(game.key)
        self.f_package.setText(game.package)
        self.f_activity.setText(game.activity)
        self.f_w.setValue(game.width)
        self.f_h.setValue(game.height)
        self.f_icon.setText(game.icon)
        index = self.f_accent.findData(game.accent)
        self.f_accent.setCurrentIndex(max(0, index))
        index = self.f_emulator.findData(game.emulator)
        self.f_emulator.setCurrentIndex(max(0, index))
        self.f_servers.setText("，".join(game.servers) if any("，" in s for s in game.servers)
                               else ", ".join(game.servers))
        self.f_game_id.setText(str(game.dispatcher_game_id or ""))
        self.f_note.setText(game.note)
        self._loading = False
        self._refresh_stats()
        self._rebuild_advance()

    def _set_enabled(self, value: bool) -> None:
        for widget in (self.f_name, self.f_key, self.f_package, self.f_activity,
                       self.f_w, self.f_h, self.f_icon, self.f_note, self.f_servers,
                       self.f_game_id):
            widget.setEnabled(value)
        self.btn_del.setEnabled(value)
        self.btn_dup.setEnabled(value)

    def _refresh_stats(self) -> None:
        game = self.current
        if game is None:
            return
        self.tile_keys.setText(f"{len(game.keys)} 个按键")
        self.tile_blocks.setText(f"{len(game.blocks)} 块积木")
        self.tile_flows.setText(f"{len(game.flows)} 个流程")
        steps = len(game.expanded_steps())
        self.tile_steps.setText(f"{steps} 步")
        flow = game.active()
        if flow is not None:
            shots = game.shots_of_flow(flow)
            self.active_hint.setText(
                f"当前默认流程：{flow.label} · 展开 {steps} 步 · 产出 {len(shots)} 张业务图")
        else:
            self.active_hint.setText("还没有默认流程，去「流程编排」页建一个")

    def _rebuild_advance(self) -> None:
        clear_layout(self.adv_layout)
        game = self.current
        if game is None:
            return
        if not game.advance:
            hint = QLabel("没有推进序列：登录页如果不认识，会停在原地不动")
            hint.setObjectName("Dim")
            self.adv_layout.addWidget(hint)
            return
        for index, match in enumerate(game.advance):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 6, 10, 6)
            line.setSpacing(10)
            num = QLabel(f"{index + 1}")
            num.setObjectName("Dim")
            line.addWidget(num)
            text = QLabel(match.summary())
            line.addWidget(text, 1)
            region = QLabel(f"区域 {match.region}" if match.region else "全屏")
            region.setObjectName("Dim")
            line.addWidget(region)
            btn = QPushButton("移除")
            btn.setObjectName("Ghost")
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _c=False, i=index: self._remove_advance(i))
            line.addWidget(btn)
            row.setStyleSheet("background: rgba(255,255,255,0.04); border-radius: 8px;")
            self.adv_layout.addWidget(row)

    def _add_advance(self) -> None:
        game = self.current
        text = self.adv_text.text().strip()
        if game is None or not text:
            return
        game.advance.append(Match(by="ocr", text=text))
        self.adv_text.clear()
        self._rebuild_advance()
        self.changed.emit()

    def _remove_advance(self, index: int) -> None:
        if self.current is None or not 0 <= index < len(self.current.advance):
            return
        self.current.advance.pop(index)
        self._rebuild_advance()
        self.changed.emit()

    # ------------------------------------------------------------------
    def _apply_fields(self) -> None:
        if self._loading or self.current is None:
            return
        game = self.current
        game.name = self.f_name.text().strip() or game.name
        new_key = slugify(self.f_key.text(), "game")
        if new_key != game.key:
            if new_key in [g.key for g in self.games if g is not game]:
                self.f_key.setText(game.key)
                QMessageBox.warning(self, "key 重复", f"已经有游戏叫 {new_key}")
            else:
                game.key = new_key
        game.package = self.f_package.text().strip()
        game.activity = self.f_activity.text().strip()
        game.width = self.f_w.value()
        game.height = self.f_h.value()
        game.icon = self.f_icon.text().strip() or "🎮"
        game.accent = self.f_accent.currentData() or "#5B8DEF"
        game.emulator = self.f_emulator.currentData() or "mumu"
        raw = self.f_servers.text().replace("，", ",")
        game.servers = [s.strip() for s in raw.split(",") if s.strip()]
        # 填错就还原成上次的值，别让一个手滑的字母卡住整个表单
        text = self.f_game_id.text().strip()
        if not text:
            game.dispatcher_game_id = 0
        else:
            try:
                game.dispatcher_game_id = max(0, int(text))
            except ValueError:
                game.dispatcher_game_id = 0
                self.f_game_id.setText("")
                QMessageBox.warning(self, "game_id 不合法",
                                    f"{text!r} 不是数字。可以是空，或 8001/9004/9005 这样的编号。")
        game.note = self.f_note.text().strip()
        game.updated = now_iso()
        self._rebuild_list()
        self.select(game.id)
        self.changed.emit()

    def create_game(self) -> Game:
        taken = [g.key for g in self.games]
        key = unique_key("newgame", taken)
        game = Game(key=key, name="新游戏", package="com.example.game",
                    accent=themes.ACCENTS[len(self.games) % len(themes.ACCENTS)])
        self.games.append(game)
        self.current = game
        self._rebuild_list()
        self.select(game.id)
        self.changed.emit()
        return game

    def _duplicate(self) -> None:
        if self.current is None:
            return
        import copy
        clone = Game.from_dict(copy.deepcopy(self.current.as_dict()))
        clone.id = new_id()
        clone.key = unique_key(f"{self.current.key}_copy", [g.key for g in self.games])
        clone.name = f"{self.current.name} 副本"
        for block in clone.blocks:
            block.id = new_id()
            for step in block.steps:
                step.id = new_id()
        for flow in clone.flows:
            flow.id = new_id()
            for item in flow.items:
                item["id"] = new_id()
        for binding in clone.keys:
            binding.id = new_id()
        self.games.append(clone)
        self.current = clone
        self._rebuild_list()
        self.select(clone.id)
        self.changed.emit()

    def _delete(self) -> None:
        if self.current is None:
            return
        if len(self.games) <= 1:
            QMessageBox.information(self, "不能删除", "至少留一个游戏")
            return
        if QMessageBox.question(self, "删除游戏",
                                f"删除「{self.current.name}」及其全部积木和流程？") != QMessageBox.Yes:
            return
        ident = self.current.id
        self.games = [g for g in self.games if g.id != ident]
        self.current = None
        self.bind(self.games)
        self.deleteRequested.emit(ident)
        self.changed.emit()

    def _export_game(self) -> None:
        if self.current is None:
            return
        import json
        path, _ = QFileDialog.getSaveFileName(self, "导出游戏配置",
                                              f"{self.current.key}.game.json", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(self.current.as_dict(), handle, ensure_ascii=False, indent=2)
        except OSError as error:
            QMessageBox.warning(self, "导出失败", str(error))
            return
        QMessageBox.information(self, "已导出", path)

    def _import_game(self) -> None:
        import json
        path, _ = QFileDialog.getOpenFileName(self, "导入游戏配置", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as handle:
                raw = json.load(handle)
            game = Game.from_dict(raw)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "导入失败", str(error))
            return
        game.id = new_id()
        game.key = unique_key(game.key, [g.key for g in self.games])
        self.games.append(game)
        self.current = game
        self._rebuild_list()
        self.select(game.id)
        self.changed.emit()
