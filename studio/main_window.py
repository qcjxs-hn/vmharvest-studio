"""主窗口：左侧导航 + 六个页面 + 顶部游戏切换 + 未保存提示。"""

from __future__ import annotations

import sys
from pathlib import Path

import json

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QDialog, QFileDialog,
                               QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPushButton, QSizePolicy, QStackedWidget, QStatusBar,
                               QVBoxLayout, QWidget)
from . import publish
from . import themes
from .dialogs import BlockEditor, BlockPickerDialog, FlowItemDialog, apply_item_patch
from .model import Game, Workspace, demo_workspace, new_id, slugify, unique_key
from .page_flows import FlowPage
from .page_games import GamePage
from .page_keys import KeysPage
from .page_overview import OverviewPage
from .page_publish import PublishPage
from .page_ocr_results import OcrResultsPage
from .page_stats import StatsPage
from .page_settings import SettingsPage
from .page_help import HelpPage
from .themes import app_icon, icon
from .widgets import Dot, Pill, SafeComboBox

NAV = [
    ("overview", "总览", "dashboard"),
    ("games", "游戏", "games"),
    ("keys", "按键映射", "keyboard"),
    ("flows", "流程编排", "flow"),
    ("publish", "发布推送", "rocket"),
    ("result_ocr", "OCR 识别返回", "keyboard"),
    ("stats", "数据看板", "dashboard"),
    ("settings", "设置", "settings"),
    ("help", "功能说明", "help"),
]


def edit_fragment_member(game: Game, members: list, index: int,
                         parent: QWidget | None = None) -> bool:
    """编辑片段里的一个成员（与流程项参数弹窗相同，不改积木定义）。"""
    if not 0 <= index < len(members):
        return False
    entry = members[index]
    if isinstance(entry, str):
        entry = {"block": entry}
    elif isinstance(entry, dict):
        entry = json.loads(json.dumps(entry, ensure_ascii=False))
    else:
        return False
    # 片段成员把步骤的 after_wait 存在 overrides 里（流程项通常放顶层）。
    # 参数弹窗按顶层读取/回写 after_wait，这里做一次往返转换，避免编辑
    # 偏移时把原有的等待时间静默丢掉。
    original = json.loads(json.dumps(entry, ensure_ascii=False))
    original_overrides = original.get("overrides") if isinstance(original, dict) else None
    dialog_entry = json.loads(json.dumps(entry, ensure_ascii=False))
    if (isinstance(dialog_entry, dict) and isinstance(original_overrides, dict)
            and "after_wait" in original_overrides and "after_wait" not in dialog_entry):
        dialog_entry["after_wait"] = original_overrides["after_wait"]
    dialog = FlowItemDialog(game, dialog_entry, parent)
    try:
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        patch = dialog.result_patch()
    finally:
        dialog.deleteLater()
    apply_item_patch(entry, patch)
    if (isinstance(original_overrides, dict) and "after_wait" in original_overrides
            and "after_wait" in patch):
        wait = entry.pop("after_wait", None)
        if wait is not None:
            entry.setdefault("overrides", {})["after_wait"] = wait
    members[index] = entry
    return True


class NavButton(QPushButton):
    def __init__(self, key: str, label: str, glyph: str, parent: QWidget | None = None) -> None:
        super().__init__(f"   {label}", parent)
        self.key = key
        self.glyph = glyph
        self.setObjectName("NavItem")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(18, 18))
        self.setFixedHeight(40)
        self.setIcon(icon(glyph, "#8B9AB5", 18))
        self.toggled.connect(self._sync_icon)

    def _sync_icon(self, checked: bool) -> None:
        self.setIcon(icon(self.glyph, "#FFFFFF" if checked else "#8B9AB5", 18))


class Sidebar(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(214)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 14)
        layout.setSpacing(4)

        brand = QWidget()
        brand.setObjectName("SidebarBrand")
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(6, 10, 6, 12)
        brand_layout.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(app_icon(128).pixmap(34, 34))
        logo.setFixedSize(34, 34)
        brand_layout.addWidget(logo)
        column = QVBoxLayout()
        column.setSpacing(0)
        title = QLabel("vmharvest")
        title.setObjectName("BrandTitle")
        sub = QLabel("STUDIO")
        sub.setObjectName("BrandSub")
        column.addWidget(title)
        column.addWidget(sub)
        brand_layout.addLayout(column, 1)
        layout.addWidget(brand)

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, NavButton] = {}
        for key, label, glyph in NAV:
            button = NavButton(key, label, glyph, self)
            self.group.addButton(button)
            self.buttons[key] = button
            layout.addWidget(button)
        layout.addStretch(1)

        self.version = QLabel("v1.0 · 独立项目")
        self.version.setObjectName("BrandSub")
        self.version.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.version)


class MainWindow(QMainWindow):
    def __init__(self, workspace_path: Path | None = None) -> None:
        super().__init__()
        self.ws = Workspace()
        self.dirty = False
        self.current_page = "overview"
        self.setWindowTitle("vmharvest-studio")
        self.setWindowIcon(app_icon(256))
        self.resize(1440, 900)
        self.setMinimumSize(1180, 740)
        self._build()
        self._install_workspace(workspace_path)

    # ------------------------------------------------------------------
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.sidebar = Sidebar()
        outer.addWidget(self.sidebar)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # 顶栏：游戏切换 + 保存状态
        top = QFrame()
        top.setObjectName("TopBar")
        top.setFixedHeight(56)
        top_layout = QHBoxLayout(top)
        top_layout.setContentsMargins(26, 10, 22, 10)
        top_layout.setSpacing(12)
        game_label = QLabel("当前游戏")
        game_label.setObjectName("Muted")
        top_layout.addWidget(game_label)
        self.game_combo = SafeComboBox()
        self.game_combo.setMinimumWidth(280)
        self.game_combo.setFixedHeight(34)
        self.game_combo.currentIndexChanged.connect(self._on_game_combo)
        top_layout.addWidget(self.game_combo)
        btn_new_game = QPushButton("＋")
        btn_new_game.setObjectName("Ghost")
        btn_new_game.setFixedSize(34, 34)
        btn_new_game.setToolTip("新建游戏")
        btn_new_game.clicked.connect(self._new_game)
        top_layout.addWidget(btn_new_game)
        top_layout.addStretch(1)
        self.btn_help = QPushButton("  功能说明")
        self.btn_help.setObjectName("Ghost")
        self.btn_help.setCursor(Qt.PointingHandCursor)
        self.btn_help.setFixedHeight(34)
        self.btn_help.setToolTip("看不懂某个功能？点这里（F1）")
        self.btn_help.setIcon(icon("help", "#B9C4D8", 16))
        self.btn_help.setIconSize(QSize(16, 16))
        self.btn_help.clicked.connect(lambda: self.goto("help"))
        top_layout.addWidget(self.btn_help)
        self.save_pill = Pill("已保存", "#22C55E")
        top_layout.addWidget(self.save_pill)
        self.btn_save = QPushButton("保存")
        self.btn_save.setObjectName("Primary")
        self.btn_save.setCursor(Qt.PointingHandCursor)
        self.btn_save.setFixedHeight(34)
        self.btn_save.clicked.connect(self.save_workspace)
        top_layout.addWidget(self.btn_save)
        right_layout.addWidget(top)

        self.stack = QStackedWidget()
        self.overview = OverviewPage()
        self.games_page = GamePage()
        self.keys_page = KeysPage()
        self.flows_page = FlowPage()
        self.publish_page = PublishPage()
        self.ocr_results = OcrResultsPage()
        self.ocr_results.changed.connect(self._mark_dirty)
        self.stats_page = StatsPage()
        self.settings_page = SettingsPage()
        self.help_page = HelpPage()
        for page in (self.overview, self.games_page, self.keys_page,
                     self.flows_page, self.publish_page, self.ocr_results, self.stats_page, self.settings_page,
                     self.help_page):
            self.stack.addWidget(page)
        right_layout.addWidget(self.stack, 1)
        outer.addWidget(right, 1)

        # 信号
        self.sidebar.group.buttonClicked.connect(
            lambda button: self.goto(button.key))
        self.overview.goto.connect(self.goto)
        self.overview.pushRequested.connect(lambda: self.goto("publish"))
        self.games_page.changed.connect(self._game_changed)
        self.games_page.createRequested.connect(self._new_game)
        self.games_page.deleteRequested.connect(lambda _i: self._game_changed())
        self.keys_page.changed.connect(self._mark_dirty)
        self.flows_page.flowChanged.connect(self._flow_changed)
        self.flows_page.editBlock.connect(self.edit_block)
        self.flows_page.newBlock.connect(self.new_block)
        self.flows_page.deleteBlock.connect(self.delete_block)
        self.flows_page.renameBlock.connect(self.rename_block)
        self.publish_page.changed.connect(self._mark_dirty)
        self.settings_page.changed.connect(self._settings_changed)
        self.settings_page.themeChanged.connect(self.apply_theme)
        self.settings_page.reloadRequested.connect(self._load_demo_workspace)
        self.settings_page.saveAsRequested.connect(lambda: self.save_workspace(as_new=True))

        # 各页面的操作反馈统一走 Toast
        for page in (self.games_page, self.keys_page, self.flows_page,
                     self.publish_page, self.settings_page):
            if hasattr(page, "notify"):
                page.notify.connect(self.notify)

        bar = QStatusBar()
        self.setStatusBar(bar)
        self.status_dot = Dot("#22C55E", 8)
        bar.addWidget(self.status_dot)
        self.status_text = QLabel("就绪")
        self.status_text.setObjectName("Dim")
        bar.addWidget(self.status_text)
        bar.addPermanentWidget(QLabel("Ctrl+S 保存 · Ctrl+1~7 切页 · F1 功能说明"))

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(1200)
        self._save_timer.timeout.connect(self._autosave)

        # 右上角操作反馈浮层
        from .toast import Toast

        self._toast = Toast(self)

    # ------------------------------------------------------------------
    def _install_workspace(self, path: Path | None) -> None:
        if path and Path(path).is_file():
            try:
                self.ws.load(path)
            except Exception as error:  # noqa: BLE001
                QMessageBox.warning(self, "工作区读取失败",
                                    f"{error}\n\n将改用示例工作区")
                self.ws = demo_workspace()
        else:
            self.ws = demo_workspace()
        self.apply_theme(self.ws.settings.theme, save=False)
        self._refresh_all()
        self.goto("overview")
        self._set_dirty(False)
        if self.ws.path:
            base = Path(".").resolve()
            try:
                rel = Path(self.ws.path).resolve().relative_to(base)
                name = str(rel)
            except ValueError:
                name = str(self.ws.path)
            self.setWindowTitle(f"vmharvest-studio — {name}"
                                + (" *" if self.dirty else ""))
            self.notify(f"已载入工作区 {name}", "info")

    def _current_game(self) -> Game | None:
        index = self.game_combo.currentIndex()
        if 0 <= index < len(self.ws.games):
            return self.ws.games[index]
        return self.ws.games[0] if self.ws.games else None

    def _refresh_all(self) -> None:
        # 优先用记下来的那个游戏。不能只靠 _current_game()：combo 是这一轮
        # 才重建的，清空后它只会回落到第一个游戏，等于每次启动都从头选。
        game = self.ws.game(self.ws.active_game) or self._current_game()
        self.game_combo.blockSignals(True)
        self.game_combo.clear()
        for item in self.ws.games:
            self.game_combo.addItem(f"{item.icon}  {item.name}", item.id)
        if game is not None:
            index = self.game_combo.findData(game.id)
            self.game_combo.setCurrentIndex(max(0, index))
        self.game_combo.blockSignals(False)
        # 选中项写回工作区：下次开软件直接回到这个游戏
        if game is not None:
            self.ws.active_game = game.id
        self.overview.bind(self.ws, game)
        self.games_page.bind(self.ws.games)
        if game is not None:
            self.games_page.select(game.id)
        self.ocr_results.bind(game)
        self.stats_page.bind(game)
        self.keys_page.bind(game)
        self.flows_page.bind(game)
        self.publish_page.bind(self.ws, game)
        self.settings_page.bind(self.ws)

    # ------------------------------------------------------------------
    def goto(self, key: str) -> None:
        index = next((i for i, (k, *_rest) in enumerate(NAV) if k == key), 0)
        self.current_page = key
        self.stack.setCurrentIndex(index)
        button = self.sidebar.buttons.get(key)
        if button is not None and not button.isChecked():
            button.setChecked(True)
        if key == "overview":
            game = self._current_game()
            self.overview.bind(self.ws, game)
        if key == "result_ocr":
            self.ocr_results.bind(self._current_game())
        if key == "help":
            self.help_page.reset()

    def apply_theme(self, name: str, save: bool = True) -> None:
        theme = themes.theme(name)
        QApplication.instance().setStyleSheet(themes.stylesheet(name))
        # 自绘部件（流程卡片、积木库）也要跟着换墨色
        from .flowcanvas import set_palette
        set_palette(theme.palette)
        if save:
            self.ws.settings.theme = name
            self.settings_page.bind(self.ws)
            self._mark_dirty()
        # 重新渲染自绘内容
        try:
            self.flows_page.canvas.rebuild()
            self.flows_page.library.bind(self.flows_page.game)
            self.keys_page._rebuild_rows()
        except Exception:  # noqa: BLE001  换主题不应该让程序崩
            pass

    def _on_game_combo(self, _index: int) -> None:
        game = self._current_game()
        # 记下用户选的游戏，重启后回到这里（存 id 而不是索引：游戏增删后
        # 索引会错位，id 不会）
        if game is not None:
            self.ws.active_game = game.id
        self.ocr_results.bind(game)
        self.stats_page.bind(game)
        self.keys_page.bind(game)
        self.flows_page.bind(game)
        self.publish_page.bind(self.ws, game)
        self.overview.bind(self.ws, game)
        if game is not None:
            self.games_page.select(game.id)

    def _new_game(self) -> None:
        game = self.games_page.create_game()
        self._refresh_all()
        self.game_combo.setCurrentIndex(self.game_combo.findData(game.id))
        self._game_changed()
        self.goto("games")

    def import_flow_json(self) -> None:
        """导入一份已有的 flow.json（比如 app 上正在跑的那个版本）。"""
        path, _ = QFileDialog.getOpenFileName(self, "导入 flow.json", "", "JSON (*.json)")
        if not path:
            return
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            game = publish.game_from_flow_json(raw, name=Path(path).parent.name, source_dir=Path(path).parent)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "导入失败", str(error))
            return
        taken = [g.key for g in self.ws.games]
        if game.key in taken:
            game.key = unique_key(game.key, taken)
        self.ws.games.append(game)
        self._refresh_all()
        self.game_combo.setCurrentIndex(self.game_combo.findData(game.id))
        self._game_changed()
        self.goto("flows")
        self.notify(f"已导入 {Path(path).name}", "ok")

    def _game_changed(self) -> None:
        game = self._current_game()
        self.ocr_results.bind(game)
        self.stats_page.bind(game)
        self.keys_page.bind(game)
        self.flows_page.bind(game)
        self.publish_page.bind(self.ws, game)
        self.overview.bind(self.ws, game)
        current = self.game_combo.currentData()
        self.game_combo.blockSignals(True)
        self.game_combo.clear()
        for item in self.ws.games:
            self.game_combo.addItem(f"{item.icon}  {item.name}", item.id)
        self.game_combo.setCurrentIndex(max(0, self.game_combo.findData(current)))
        self.game_combo.blockSignals(False)
        self._mark_dirty()

    def _flow_changed(self) -> None:
        if self.current_page == "overview":
            self.overview.bind(self.ws, self._current_game())
        self.publish_page.refresh_validation()
        self._mark_dirty()

    def _settings_changed(self) -> None:
        game = self._current_game()
        self.overview.bind(self.ws, game)
        self._mark_dirty()

    def _load_demo_workspace(self) -> None:
        if self.dirty and QMessageBox.question(
                self, "重新载入", "当前有未保存的改动，确定丢弃并载入示例？") != QMessageBox.Yes:
            return
        self.ws = demo_workspace()
        self.ws.path = None
        self.apply_theme(self.ws.settings.theme, save=False)
        self._refresh_all()
        self._set_dirty(False)
        self.setWindowTitle("vmharvest-studio — 示例工作区")

    # ------------------------------------------------------------------
    def notify(self, message: str, level: str = "ok", *, status: bool = True) -> None:
        """统一的操作反馈：右上角 Toast + 底部状态栏。

        level: ok / warn / error / info。所有按钮动作都应走这里，
        不要再只写状态栏（那行太小，用户点了看不见反馈）。
        """
        if not hasattr(self, "_toast"):
            return
        self._toast.show_message(message, level)
        if status:
            if hasattr(self, "status_text"):
                self.status_text.setText(message)
            try:
                self.statusBar().showMessage(message, 4000)
            except (RuntimeError, AttributeError):
                pass

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        toast = getattr(self, "_toast", None)
        if toast is not None:
            toast._relayout()

    def _mark_dirty(self) -> None:
        self._set_dirty(True)
        self._save_timer.start()

    def _set_dirty(self, value: bool) -> None:
        self.dirty = value
        self.save_pill.setText("未保存" if value else "已保存")
        self.save_pill.set_color("#F59E0B" if value else "#22C55E")
        title = self.windowTitle()
        base = title.rstrip(" *")
        self.setWindowTitle(base + (" *" if value else ""))

    def _autosave(self) -> None:
        if self.ws.path is not None:
            self.save_workspace(quiet=True)

    def save_workspace(self, as_new: bool = False, quiet: bool = False) -> bool:
        target = self.ws.path
        if as_new or target is None:
            suggestion = str(target) if target else str(Path.cwd() / "workspaces" / "studio.json")
            path, _ = QFileDialog.getSaveFileName(self, "保存工作区", suggestion, "JSON (*.json)")
            if not path:
                return False
            target = Path(path)
        try:
            self.ws.save(target)
        except Exception as error:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(error))
            return False
        self._set_dirty(False)
        self.settings_page.bind(self.ws)
        self.setWindowTitle(f"vmharvest-studio — {target.name}")
        if not quiet:
            self.notify(f"已保存到 {target.name}", "ok")
        self._save_timer.stop()
        return True

    # ------------------------------------------------------------------
    def edit_block(self, block_key: str) -> None:
        game = self._current_game()
        if game is None:
            return
        # 流程里的片段项传进来的是 "@core"，它不是一个积木
        if str(block_key).startswith("@"):
            self.edit_fragment(str(block_key).lstrip("@"))
            return
        block = game.block_by_key(block_key)
        if block is None:
            QMessageBox.information(self, "找不到积木",
                                    f"流程里引用了不存在的积木：{block_key}\n"
                                    "可以在「流程编排」里右键这张卡片删掉它。")
            return
        # 把"从哪条流程进来"传下去：分支的跳转目标要列这条流程的项名
        current_flow = (self.flows_page.current_flow()
                        if hasattr(self, "flows_page") else None)
        dialog = BlockEditor(game, block, self, flow=current_flow)
        accepted = self._run_modal(dialog)
        if accepted:
            self.flows_page.bind(game)
            self.publish_page.refresh_validation()
            self._mark_dirty()

    def _run_modal(self, dialog) -> bool:
        """跑一个模态对话框，**保证主窗口在结束后恢复可用**。

        为什么需要这一层
        ----------------
        Qt 的模态对话框靠 ``EnableWindow(parent, FALSE)`` 实现：主窗口被
        禁用，键盘鼠标都进不来。正常关闭时 Qt 会自己还原，但嵌套场景
        （主窗口 → 积木编辑 → 流程项参数 → 区域拾取器）里，中间某一层
        被 ``hide()`` 过又 ``show()`` 回来时，这个"要不要还原"的判断会错，
        主窗口就永远停在 disabled——
        现象：进程活着、界面在、点哪都没反应、连关闭按钮都点不动。

        这里在对话框结束后无条件检查一次，把状态掰回来。
        """
        try:
            return dialog.exec() == QDialog.Accepted
        finally:
            self._restore_enabled()

    def _restore_enabled(self) -> None:
        """确保主窗口是可用的。只碰自己，不去遍历别的窗口。"""
        try:
            if not self.isEnabled():
                self.setEnabled(True)
            # 有些情况下窗口还在但焦点被隐藏的影子窗口拿走了
            if self.isVisible() and not self.isActiveWindow():
                self.raise_()
                self.activateWindow()
        except RuntimeError:
            pass

    def edit_fragment(self, name: str) -> None:
        """编辑片段：片段是积木序列，用普通对话框编辑它的成员。"""
        game = self._current_game()
        if game is None:
            return
        if name not in game.fragments:
            QMessageBox.information(self, "找不到片段", f"没有叫 {name} 的片段")
            return
        from PySide6.QtWidgets import (QComboBox, QDialogButtonBox, QFormLayout, QLabel,
                                       QPushButton, QWidget)

        dialog = QDialog(self)
        dialog.setWindowTitle(f"编辑片段 @{name}")
        dialog.setMinimumWidth(620)
        form = QFormLayout(dialog)
        form.setSpacing(10)
        members = list(game.fragments.get(name) or [])

        def render() -> None:
            while form.rowCount():
                form.removeRow(0)
            title = QLabel(f"@{name} 由 {len(members)} 块积木组成（按顺序执行）")
            title.setObjectName("Muted")
            title.setWordWrap(True)
            form.addRow(title)
            hint = QLabel("每行右侧「编辑」可改这一块的文字、区域、相对位移等本次参数；不会改积木定义。")
            hint.setObjectName("Muted")
            hint.setWordWrap(True)
            form.addRow(hint)
            for index, entry in enumerate(members):
                item = QWidget()
                line = QHBoxLayout(item)
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(8)
                label = QLabel(f"{index + 1}. {entry}")
                label.setObjectName("Mono")
                line.addWidget(label, 1)
                ed = QPushButton("编辑"); ed.setFixedWidth(54)
                ed.setToolTip("修改这一块在本片段里的文字、区域、偏移等参数（不改积木定义）")
                ed.clicked.connect(lambda _c=False, i=index: edit(i))
                line.addWidget(ed)
                up = QPushButton("↑"); up.setFixedWidth(30)
                up.clicked.connect(lambda _c=False, i=index: move(i, -1))
                down = QPushButton("↓"); down.setFixedWidth(30)
                down.clicked.connect(lambda _c=False, i=index: move(i, 1))
                rm = QPushButton("×"); rm.setFixedWidth(30)
                rm.setObjectName("Danger")
                rm.clicked.connect(lambda _c=False, i=index: remove(i))
                for widget in (up, down, rm):
                    line.addWidget(widget)
                form.addRow(item)
            add_row = QWidget()
            add_line = QHBoxLayout(add_row)
            add_line.setContentsMargins(0, 0, 0, 0)
            add_line.setSpacing(8)
            picker = SafeComboBox()
            for block in game.blocks:
                picker.addItem(f"{block.label} ({block.key})", block.key)
            btn = QPushButton("＋ 加入片段")
            btn.clicked.connect(lambda: add(picker.currentData()))
            add_line.addWidget(picker, 1)
            add_line.addWidget(btn)
            form.addRow("追加积木", add_row)

        def move(index: int, delta: int) -> None:
            target = index + delta
            if 0 <= target < len(members):
                members[index], members[target] = members[target], members[index]
                render()

        def remove(index: int) -> None:
            if 0 <= index < len(members):
                members.pop(index)
                render()

        def add(key: str | None) -> None:
            if key:
                members.append(key)
                render()

        def edit(index: int) -> None:
            if edit_fragment_member(game, members, index, dialog):
                render()

        render()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = dialog.layout()
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        game.fragments[name] = members
        self.flows_page.bind(game)
        self.publish_page.refresh_validation()
        self._mark_dirty()
        self.notify(f"片段 @{name} 已更新（{len(members)} 块）", "ok")

    def delete_block(self, block_key: str) -> None:
        """删除积木：流程里引用它的地方一并清掉，并告诉用户影响面。"""
        game = self._current_game()
        if game is None:
            return
        block = game.block_by_key(block_key)
        if block is None:
            return
        used_flows = [f.label for f in game.flows
                      for item in f.items if item.get("block") == block_key]
        used_by_blocks = [b.label for b in game.blocks if b.use == block_key]
        used_in_frags = [name for name, body in game.fragments.items() if block_key in body]
        message = f"删除积木「{block.label}」？"
        impacts: list[str] = []
        if used_flows:
            impacts.append(f"{len(used_flows)} 处流程引用（{'、'.join(used_flows[:3])}…）")
        if used_by_blocks:
            impacts.append(f"被积木 {'、'.join(used_by_blocks[:3])} 当作前置")
        if used_in_frags:
            impacts.append(f"片段 {'、'.join('@' + n for n in used_in_frags)} 里有它")
        if impacts:
            message += "\n\n会同时移除：\n  " + "\n  ".join(impacts)
        if QMessageBox.question(self, "删除积木", message) != QMessageBox.Yes:
            return
        game.blocks = [b for b in game.blocks if b.key != block_key]
        for flow in game.flows:
            flow.items = [i for i in flow.items if i.get("block") != block_key]
        for other in game.blocks:
            if other.use == block_key:
                other.use = ""
        for name, body in list(game.fragments.items()):
            game.fragments[name] = [b for b in body if b != block_key]
        self.flows_page.bind(game)
        self.publish_page.refresh_validation()
        self._mark_dirty()
        self.notify(f"已删除积木「{block.label}」", "ok")

    def rename_block(self, block_key: str) -> None:
        """右键改名：key 会跟着变，引用也一起改。"""
        game = self._current_game()
        if game is None:
            return
        block = game.block_by_key(block_key)
        if block is None:
            return
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(self, "重命名积木", "显示名称：", text=block.label)
        if not ok or not name.strip():
            return
        block.label = name.strip()
        self.flows_page.bind(game)
        self._mark_dirty()

    def new_block(self) -> None:
        game = self._current_game()
        if game is None:
            return
        picker = BlockPickerDialog(game, self)
        if picker.exec() != QDialog.Accepted:
            return
        block = picker.result_block()
        taken = [b.key for b in game.blocks]
        block_key = unique_key(block.key, taken)
        old = block.key
        block.key = block_key
        if block.use == old:
            block.use = ""
        game.blocks.append(block)
        dialog = BlockEditor(game, block, self)
        if dialog.exec() == QDialog.Accepted:
            self.flows_page.bind(game)
            self.publish_page.refresh_validation()
            self._mark_dirty()
            self.notify(f"已创建积木「{block.label}」", "ok")

    # ------------------------------------------------------------------
    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_F1:
            self.goto("help")
            return
        if event.modifiers() & Qt.ControlModifier:
            key = event.key()
            if key == Qt.Key_S:
                self.save_workspace()
                return
            mapping = {Qt.Key_1: "overview", Qt.Key_2: "games", Qt.Key_3: "keys",
                       Qt.Key_4: "flows", Qt.Key_5: "publish", Qt.Key_6: "settings",
                       Qt.Key_7: "help"}
            if key in mapping:
                self.goto(mapping[key])
                return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        # 先问「要不要保存」，用户可能点取消——那就不该停服务。
        if self.dirty:
            prompt = ("有未保存的改动，保存后退出？" if self.ws.path else
                      "工作区还没有保存到文件，现在保存吗？")
            answer = QMessageBox.question(
                self, "还没保存", prompt,
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if answer == QMessageBox.Cancel or (
                    answer == QMessageBox.Save and not self.save_workspace(quiet=True)):
                event.ignore()
                return
        # 确定要退出了才停后台：发布服务、设备轮询都跟着本进程走，
        # 关掉软件就一起关，不留孤儿进程占着 19010。
        self.overview.shutdown()
        self.publish_page.shutdown()
        super().closeEvent(event)
