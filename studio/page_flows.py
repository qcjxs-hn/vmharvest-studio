"""页面 3：流程编排。

左边积木库，中间可拖拽的流程画布，右边是选中项的细节（产出图、定位方式、
内联步骤等）。拖卡片换顺序，拖积木加步骤——就是用户说的「堆积木」。
"""

from __future__ import annotations

import ast
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy,
                               QSlider, QSpinBox, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from . import themes
from .flowcanvas import BlockLibrary, FlowCanvas, FlowTabs
from .flowgraph import FlowGraphView
from .model import Flow, Game, InputSetting, Match, new_id, slugify, unique_key
from .themes import KIND_COLORS
from .widgets import (Card, clear_layout, EmptyState, hbox, PageHeader, Pill,
                      SafeComboBox, Separator, ToggleSwitch)

def _python_preview(source: str) -> str:
    try:
        tree = ast.parse(source.removeprefix("\ufeff"))
    except (SyntaxError, ValueError, RecursionError):
        return ""
    entries = [f"{node.name}({', '.join(arg.arg for arg in node.args.args)})"
               for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in {"main", "run"}]
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            check = node.test
            if (len(check.ops) == 1 and isinstance(check.ops[0], ast.Eq)
                    and len(check.comparators) == 1
                    and any(isinstance(name, ast.Name) and name.id == "__name__"
                            and isinstance(value, ast.Constant) and value.value == "__main__"
                            for name, value in [(check.left, check.comparators[0]),
                                                (check.comparators[0], check.left)])):
                entries.append("__main__")
                break
    return f"Python 入口 {'、'.join(entries) or '模块顶层'} · python-v1 · 需要 PC Agent 0.1.2 或更高版本"


def _icon_button(text: str, glyph: str, primary: bool = False,
                 color: str = "#B9C4D8") -> QPushButton:
    """带矢量图标的按钮（图标缺失时会显示方块，所以统一走这里）。"""
    button = QPushButton(text)
    if primary:
        button.setObjectName("Primary")
        color = "#FFFFFF"
    button.setIcon(themes.icon(glyph, color, 16))
    button.setIconSize(QSize(16, 16))
    return button


class FlowPage(QWidget):
    #: 页面操作反馈：(文本, 级别)
    notify = Signal(str, str)

    flowChanged = Signal()      # 当前流程或顺序发生变化（触发「未保存」标记）
    editBlock = Signal(str)     # 请求打开积木编辑器
    newBlock = Signal()
    deleteBlock = Signal(str)
    renameBlock = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game: Game | None = None
        #: 画布上正在编辑的流程（可能不是默认流程）
        self._editing_flow: str = ""
        self._build()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(16)

        self.header = PageHeader("流程编排",
                                 "编排积木，或为当前游戏编写、导入 Python 采集流程")
        self.btn_new_flow = _icon_button("新建积木流程", "plus", primary=True)
        self.btn_new_flow.setCursor(Qt.PointingHandCursor)
        self.btn_new_flow.clicked.connect(self.create_flow)
        self.btn_dup = _icon_button("复制当前流程", "copy")
        self.btn_dup.setObjectName("Ghost")
        self.btn_dup.setCursor(Qt.PointingHandCursor)
        self.btn_dup.clicked.connect(lambda: self.duplicate_flow(self._editing_flow))
        self.header.add(self.btn_dup)
        self.btn_new_python = _icon_button("新建 Python 流程", "plus")
        self.btn_new_python.clicked.connect(self.create_python_flow)
        self.header.add(self.btn_new_python)
        self.btn_import_python = QPushButton("导入 .py 流程")
        self.btn_import_python.clicked.connect(self.import_python_flow)
        self.header.add(self.btn_import_python)
        self.header.add(self.btn_new_flow)
        outer.addWidget(self.header)

        pace_row = QHBoxLayout()
        pace_label = QLabel("拟人操作节奏")
        self.pace_slider = QSlider(Qt.Horizontal)
        self.pace_slider.setObjectName("InputPace")
        self.pace_slider.setRange(0, 20)
        self.pace_slider.setPageStep(5)
        self.pace_slider.setTracking(False)
        self.pace_slider.setFixedWidth(210)
        self.pace_slider.setAccessibleName("当前游戏的拟人操作节奏")
        self.pace_slider.setToolTip("拖到最左端关闭。向右拖动，连续点击、按键和滑动之间的停顿更长。")
        pace_label.setBuddy(self.pace_slider)
        self.pace_value = QLabel("关闭")
        self.pace_value.setObjectName("Muted")
        self.pace_slider.sliderMoved.connect(lambda level: self.pace_value.setText(self._pace_text(level)))
        self.pace_slider.valueChanged.connect(self._change_pace)
        for widget in (pace_label, self.pace_slider, self.pace_value):
            pace_row.addWidget(widget)
        pace_row.addStretch()
        outer.addLayout(pace_row)

        switches = QHBoxLayout()
        self.input_switches = {}
        for field, title, hint in (
            ("natural_click", "自然点击和按键", "识别到目标框时在框内落点。PC 普通窗口先移动鼠标，手机直接点按。"),
            ("adaptive_scroll", "自适应滚动", "滚动连拍依据物品颜色和滚动方向调整距离，列表稳定后再采集。"),
            ("confirm_screen", "操作后确认画面", "使用积木的预期画面或按键停止条件确认结果，再决定是否重试。"),
        ):
            switch = ToggleSwitch(title)
            switch.setToolTip(hint)
            switch.toggled.connect(lambda checked, key=field: self._change_input_switch(key, checked))
            self.input_switches[field] = switch
            switches.addWidget(switch)
        self.input_parameters = QPushButton("操作参数…")
        self.input_parameters.clicked.connect(self._edit_input_parameters)
        switches.addWidget(self.input_parameters)
        from .agent_feedback import show_suggestions
        self.agent_advice = QPushButton("采集建议…")
        self.agent_advice.clicked.connect(lambda: show_suggestions(self, self.game, self.current_flow()))
        switches.addWidget(self.agent_advice)
        switches.addStretch()
        outer.addLayout(switches)

        self.tabs = FlowTabs()
        self.tabs.flowChanged.connect(self._switch_flow)
        self.tabs.createRequested.connect(self.create_flow)
        self.tabs.duplicateRequested.connect(self.duplicate_flow)
        self.tabs.renameRequested.connect(self.rename_flow)
        self.tabs.deleteRequested.connect(self.delete_flow)
        outer.addWidget(self.tabs)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)

        # --- 左：积木库 ------------------------------------------------
        left = Card("", "")
        left.body.setContentsMargins(14, 14, 14, 14)
        self.library = BlockLibrary()
        self.library.createRequested.connect(self.newBlock.emit)
        self.library.editRequested.connect(self.editBlock.emit)
        self.library.addRequested.connect(self._add_block_to_flow)
        self.library.renameRequested.connect(self.renameBlock.emit)
        self.library.deleteRequested.connect(self._confirm_delete)
        self.library.presetsRequested.connect(self.install_presets)
        left.add(self.library, 1)
        left.setMinimumWidth(260)
        left.setMaximumWidth(380)
        splitter.addWidget(left)

        # --- 中：画布 --------------------------------------------------
        center = QFrame()
        center.setObjectName("Stage")
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(16, 14, 16, 14)
        center_layout.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.flow_title = QLabel("流程")
        self.flow_title.setObjectName("CardTitle")
        self.flow_desc = QLabel("")
        self.flow_desc.setObjectName("Muted")
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_col.addWidget(self.flow_title)
        title_col.addWidget(self.flow_desc)
        top.addLayout(title_col)
        top.addStretch(1)
        self.pill_count = Pill("0 步", "#7B61FF")
        self.pill_shots = Pill("0 张图", "#22C55E")
        self.pill_state = Pill("启用", "#22C55E")
        for pill in (self.pill_state, self.pill_count, self.pill_shots):
            top.addWidget(pill)
        self.btn_reset = _icon_button("重排", "refresh")
        self.btn_reset.setObjectName("Ghost")
        self.btn_reset.setToolTip("把顺序恢复成列表顺序（用于撤销误拖）")
        self.btn_reset.clicked.connect(lambda: self.canvas.rebuild())
        self.btn_clear = _icon_button("清空", "trash", color="#EF4444")
        self.btn_clear.setObjectName("Danger")
        self.btn_clear.clicked.connect(self.clear_flow)
        self.btn_frag = _icon_button("插入片段", "layers", color="#22D3EE")
        self.btn_frag.setObjectName("Ghost")
        self.btn_frag.setToolTip("把 fragments 里的片段 @名字 作为一项插进流程")
        self.btn_frag.clicked.connect(self.insert_fragment)
        self.btn_set_default = _icon_button("设为默认", "check", color="#22C55E")
        self.btn_set_default.setObjectName("Ghost")
        self.btn_set_default.setToolTip("推送时用这条流程（写进 flow.json 的 flow 字段）")
        self.btn_set_default.clicked.connect(self.set_as_default)
        top.addWidget(self.btn_frag)
        top.addWidget(self.btn_set_default)
        top.addWidget(self.btn_reset)
        top.addWidget(self.btn_clear)
        center_layout.addLayout(top)
        center_layout.addWidget(Separator())

        # 两种视图，同一份数据：
        #   列表 —— 拖拽换序 / 复制粘贴 / 片段展开（原来那套，功能最全）
        #   图   —— 一块积木一个节点，带箭头连线，节点可拖到任意位置
        self.view_tabs = SafeComboBox()
        self.view_tabs.addItem("列表视图", "list")
        self.view_tabs.addItem("图视图", "graph")
        self.view_tabs.setFixedWidth(120)
        self.view_tabs.setToolTip(
            "两种看法，读写的是同一份流程数据，切换不会丢东西。\n"
            "列表：拖拽排序、复制粘贴、插入片段都在这里。\n"
            "图：看顺序和走向更直观，节点可以拖到任意位置。")
        self.view_tabs.currentIndexChanged.connect(self._on_view_changed)
        top.addWidget(self.view_tabs)

        self.center_stack = QStackedWidget()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.canvas = FlowCanvas()
        self.canvas.changed.connect(self._on_changed)
        self.canvas.hint.connect(lambda text: self.notify.emit(text, "ok"))
        self.canvas.blockDoubleClicked.connect(self.editBlock.emit)
        self.scroll.setWidget(self.canvas)
        self.center_stack.addWidget(self.scroll)

        # 图视图单独一个可滚动区，节点拖开了也要能滚
        self.graph_scroll = QScrollArea()
        self.graph_scroll.setWidgetResizable(True)
        self.graph_scroll.setFrameShape(QFrame.NoFrame)
        # 显式允许纵向滚动条按需出现：widgetResizable=True 时如果不给
        # 尺寸策略，滚动区在某些布局里会被压成只剩视口，内容超出也滚不动。
        self.graph_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.graph_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.graph_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.graph_scroll.setMinimumHeight(260)
        self.graph = FlowGraphView()
        # 图里改的是同一份 Flow.items，列表已经"就是"最新数据，不用重建。
        # 之前接 _on_changed → 每次在图里拖一下/按一下方向键都会 bind()
        # 两个视图，把选中状态、平移、刚摆好的位置全清掉。
        self.graph.changed.connect(self._on_graph_changed)
        self.graph.nodeDoubleClicked.connect(self._edit_graph_node)
        # 图视图里双击空白 / 右键「在此插入积木」→ 打开积木库挑一块
        self.graph.requestAddBlock.connect(self._insert_block_at)
        # 图里的操作结果（"已连接 A → B" / "没连上：..."）用页面通知显示，
        # 不然连没连上完全看不出来
        self.graph.message.connect(
            lambda text, level: self.notify.emit(text, level))
        self.graph_scroll.setWidget(self.graph)
        self.center_stack.addWidget(self.graph_scroll)

        center_layout.addWidget(self.center_stack, 1)
        hint = QLabel(
            "拖到「＋ 拖到这里接到流程末尾」会接入并执行。拖到其他空白处可暂存积木，"
            "以后可拖入末尾框或右键选「接到流程末尾」。")
        hint.setWordWrap(True)
        hint.setObjectName("Dim")
        center_layout.addWidget(hint)
        splitter.addWidget(center)

        # --- 右：细节 --------------------------------------------------
        self.right = Card("", "")
        self.right.body.setContentsMargins(16, 16, 16, 16)
        self.right_scroll = QScrollArea()
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setFrameShape(QFrame.NoFrame)
        self.right_inner = QWidget()
        self.right_layout = QVBoxLayout(self.right_inner)
        self.right_layout.setContentsMargins(0, 0, 6, 0)
        self.right_layout.setSpacing(12)
        self.right_scroll.setWidget(self.right_inner)
        self.right.add(self.right_scroll, 1)
        self.right.setMinimumWidth(280)
        self.right.setMaximumWidth(400)
        splitter.addWidget(self.right)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([290, 700, 330])
        self.editors = QStackedWidget()
        self.editors.addWidget(splitter)
        python_page = QWidget()
        py_layout = QVBoxLayout(python_page)
        self.python_title = QLabel()
        self.python_title.setObjectName("CardTitle")
        py_layout.addWidget(self.python_title)
        controls = QHBoxLayout()
        language = QLabel("可导入 Python 采集脚本，也可在 run(ctx) 中用 ctx.shot、ctx.tap 编写步骤。")
        language.setWordWrap(True)
        controls.addWidget(language, 1)
        python_help = QPushButton("Python 流程帮助")
        python_help.clicked.connect(self.show_python_help)
        controls.addWidget(python_help)
        reload_source = QPushButton("从 .py 重新载入")
        reload_source.clicked.connect(lambda: self.import_python_flow(replace=True))
        controls.addWidget(reload_source)
        save_source = QPushButton("另存 .py 草稿")
        save_source.clicked.connect(self.save_python_draft)
        controls.addWidget(save_source)
        validate = QPushButton("校验源码")
        validate.clicked.connect(self.validate_python)
        controls.addWidget(validate)
        self.python_default = QPushButton("设为默认")
        self.python_default.clicked.connect(self.set_as_default)
        controls.addWidget(self.python_default)
        py_layout.addLayout(controls)
        self.python_editor = QPlainTextEdit()
        self.python_editor.setAccessibleName("Python 流程源码")
        self.python_editor.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.python_editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.python_editor.setTabStopDistance(self.python_editor.fontMetrics().horizontalAdvance(" ") * 4)
        self.python_editor.textChanged.connect(self._python_edited)
        py_layout.addWidget(self.python_editor, 1)
        self.python_status = QLabel()
        self.python_status.setWordWrap(True)
        py_layout.addWidget(self.python_status)
        self.editors.addWidget(python_page)
        outer.addWidget(self.editors, 1)

        self._render_right()

    # ------------------------------------------------------------------
    @staticmethod
    def _pace_text(level: int) -> str:
        return f"最短间隔 {level / 10:g} 秒 · 当前游戏" if level else "关闭"

    def _change_pace(self, level: int) -> None:
        if self.game is None:
            return
        setting = self.game.input_mode or InputSetting()
        setting.pace_level = level
        self.game.input_mode = setting
        self.pace_value.setText(self._pace_text(level))
        self.flowChanged.emit()

    def _edit_input_parameters(self) -> None:
        if self.game is None:
            return
        setting = self.game.input_mode or InputSetting()
        dialog = QDialog(self)
        dialog.setWindowTitle("当前游戏的操作参数")
        layout = QFormLayout(dialog)
        fields = {}
        for key, label, low, high, _ in setting.TUNING:
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setValue(getattr(setting, key))
            layout.addRow(label, spin)
            fields[key] = spin
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() == QDialog.Accepted:
            for key, spin in fields.items():
                setattr(setting, key, spin.value())
            self.game.input_mode = setting
            self.flowChanged.emit()

    def _change_input_switch(self, field: str, checked: bool) -> None:
        if self.game is None:
            return
        setting = self.game.input_mode or InputSetting()
        setattr(setting, field, checked)
        self.game.input_mode = setting
        self.flowChanged.emit()

    def bind(self, game: Game | None) -> None:
        self.game = game
        enabled = game is not None
        level = game.input_mode.pace_level if game and game.input_mode else 0
        with QSignalBlocker(self.pace_slider):
            self.pace_slider.setValue(level)
        self.pace_slider.setEnabled(enabled)
        self.input_parameters.setEnabled(enabled)
        self.agent_advice.setEnabled(enabled)
        for field, switch in self.input_switches.items():
            with QSignalBlocker(switch):
                switch.setChecked(bool(game and game.input_mode and getattr(game.input_mode, field)))
            switch.setEnabled(enabled)
        self.pace_value.setText(self._pace_text(level))
        for widget in (self.btn_new_flow, self.btn_new_python, self.btn_import_python,
                       self.btn_dup, self.btn_clear):
            widget.setEnabled(enabled)
        self.library.bind(game)
        if game is None:
            self.editors.setCurrentIndex(0)
            self.tabs.bind(None, "")
            self.canvas.bind(None, None)
            self.flow_title.setText("流程")
            self.flow_desc.setText("先在「游戏」页选一个游戏")
            self._render_right()
            return
        self._editing_flow = game.active_flow
        self.tabs.bind(game, game.active_flow)
        self._refresh_canvas()

    def current_flow(self) -> "Flow | None":
        """画布上正在编辑的流程（优先 _editing_flow，回落到默认流程）。"""
        if self.game is None:
            return None
        return (self.game.flow_by_key(self._editing_flow)
                or self.game.active())

    def _on_view_changed(self) -> None:
        """列表 ⇄ 图 只切显示的页，数据是同一份，不用重建。"""
        mode = self.view_tabs.currentData()
        self.center_stack.setCurrentIndex(1 if mode == "graph" else 0)
        if mode == "graph" and self.game is not None:
            # 切过来时按当前流程重新绑一下，免得停在别的流程的旧画面上
            self.graph.bind(self.game, self.current_flow())
            # 重新绑完要按新内容算高度，否则滚动区还按旧高度算范围，
            # 节点多了就滚不到底
            self.graph.refresh_size()

    def _refresh_canvas(self) -> None:
        if self.game is None:
            return
        flow = self.current_flow()
        is_python = flow is not None and flow.python_source is not None
        self.editors.setCurrentIndex(1 if is_python else 0)
        if is_python:
            self.python_title.setText(f"{self.game.name} / {flow.label or flow.key}  ·  {flow.key}.py")
            self.python_default.setVisible(flow.key != self.game.active_flow)
            self.python_editor.blockSignals(True)
            try:
                self.python_editor.setPlainText(flow.python_source)
            finally:
                self.python_editor.blockSignals(False)
            self.python_status.setText(_python_preview(flow.python_source))
            return

        if flow is not None and not self.game.active_flow:
            self._editing_flow = flow.key
        self.canvas.bind(self.game, flow)
        self.graph.bind(self.game, flow)
        # 绑定后立刻按内容算高度：QScrollArea 靠控件的最小高度判断能滚多远，
        # 不算的话内容超出视口也滚不动（滚轮/滚动条都没反应）
        self.graph.refresh_size()
        if flow is None:
            self.flow_title.setText("还没有流程")
            self.flow_desc.setText("点右上角「新流程」创建")
            self.pill_count.setText("0 步")
            self.pill_shots.setText("0 张图")
            return
        self.flow_title.setText(flow.label)
        self.flow_desc.setText(flow.description or "（没有描述）")
        count = len([i for i in flow.items if i.get("kind", "block") == "block"])
        self.pill_count.setText(f"{count} 块积木")
        # 「删线只删线」的后果要明说：节点还留在列表里，但走不到的不会执行、
        # 也不会导出。不说的话用户以为改了、其实推出去的脚本里没有它。
        stuck = len(flow.unreachable_ids())
        if stuck:
            self.pill_count.setText(f"{count} 块积木 · {stuck} 块掉线")
            self.pill_count.setToolTip(
                f"有 {stuck} 块积木没有连线（入点出点都空着），"
                "它们不会执行、也不会写进 flow.json。\n"
                "在图视图里右键那块积木，可以「接到上一块后面」。")
            self.pill_count.set_color("#F59E0B")
        else:
            self.pill_count.setToolTip("流程里一共有多少块积木")
            self.pill_count.set_color("#7B61FF")
        shots = self.game.shots_of_flow(flow)
        self.pill_shots.setText(f"{len(shots)} 张图")
        self.pill_shots.set_color("#22C55E" if shots else "#F59E0B")
        is_default = flow.key == self.game.active_flow
        if is_default:
            self.pill_state.setText("默认·推送用")
            self.pill_state.set_color("#22C55E")
        elif not flow.enabled:
            self.pill_state.setText("已停用")
            self.pill_state.set_color("#8B9AB5")
        else:
            self.pill_state.setText("非默认")
            self.pill_state.set_color("#F59E0B")
        # 非默认时给一个一键设为默认的入口
        if hasattr(self, "btn_set_default"):
            self.btn_set_default.setVisible(not is_default)
        self._render_right()

    # ------------------------------------------------------------------
    def _render_right(self) -> None:
        clear_layout(self.right_layout)
        flow = self.current_flow() if self.game else None
        if self.game is None or flow is None:
            self.right_layout.addWidget(EmptyState("未选择流程", "选一个游戏和一个流程"))
            self.right_layout.addStretch(1)
            return

        # 产出图片
        box = QVBoxLayout()
        box.setSpacing(6)
        title = QLabel("这个流程会产出")
        title.setObjectName("CardTitle")
        box.addWidget(title)
        shots = self.game.shots_of_flow(flow)
        if shots:
            for name in shots:
                row = QLabel(f"•  {name}")
                row.setObjectName("Mono")
                box.addWidget(row)
        else:
            warn = QLabel("没有截图 —— 调度器会拒收空成功单")
            warn.setWordWrap(True)
            warn.setStyleSheet("color:#F59E0B;")
            box.addWidget(warn)
        self.right_layout.addLayout(box)
        self.right_layout.addWidget(Separator())

        # 流程属性
        form_widget = QWidget()
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)
        name = QLineEdit(flow.label)
        name.editingFinished.connect(lambda: self._set_flow_label(flow, name.text()))
        desc = QLineEdit(flow.description)
        desc.setPlaceholderText("这个流程是干什么的")
        desc.editingFinished.connect(lambda: self._set_flow_desc(flow, desc.text()))
        self.enable_box = SafeComboBox()
        self.enable_box.addItems(["启用", "停用"])
        self.enable_box.setCurrentIndex(0 if flow.enabled else 1)
        self.enable_box.currentIndexChanged.connect(
            lambda index: self._set_flow_enabled(flow, index == 0))
        for widget in (name, desc, self.enable_box):
            widget.setMinimumWidth(140)
        form.addRow("名称", name)
        form.addRow("描述", desc)
        form.addRow("状态", self.enable_box)
        self.right_layout.addWidget(form_widget)
        form_widget.show()
        self.right_layout.addWidget(Separator())

        # 执行预览（当前编辑的流程，不是默认流程）
        steps = self.game.expanded_steps(flow)
        preview_title = QLabel(f"展开后共 {len(steps)} 步")
        preview_title.setObjectName("CardTitle")
        self.right_layout.addWidget(preview_title)
        preview_host = QWidget()
        preview_layout = QVBoxLayout(preview_host)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(3)
        for index, step in enumerate(steps):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            num = QLabel(f"{index + 1:02d}")
            num.setObjectName("Dim")
            num.setFixedWidth(22)
            text = QLabel(step.name)
            text.setObjectName("Muted")
            line.addWidget(num)
            line.addWidget(text, 1)
            if step.match is not None:
                badge = Pill({"press": "键位", "ocr": "OCR", "coords": "坐标",
                              "key": "坐标键", "id": "控件"}.get(step.match.by, step.match.by),
                             KIND_COLORS.get(step.match.by, "#7B61FF"))
                line.addWidget(badge)
            preview_layout.addWidget(row)
        preview_scroll = QScrollArea()
        preview_scroll.setWidgetResizable(True)
        preview_scroll.setFrameShape(QFrame.NoFrame)
        preview_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        preview_scroll.setMinimumHeight(160)
        preview_scroll.setWidget(preview_host)
        self.right_layout.addWidget(preview_scroll, 1)

    def _set_flow_label(self, flow: Flow, text: str) -> None:
        if text.strip() and text.strip() != flow.label:
            flow.label = text.strip()
            self.tabs.bind(self.game, self._editing_flow)
            self.flow_title.setText(flow.label)
            self.flowChanged.emit()

    def _set_flow_desc(self, flow: Flow, text: str) -> None:
        if text.strip() != flow.description:
            flow.description = text.strip()
            self.flow_desc.setText(flow.description or "（没有描述）")
            self.flowChanged.emit()

    def _set_flow_enabled(self, flow: Flow, enabled: bool) -> None:
        flow.enabled = enabled
        self._refresh_canvas()
        self.flowChanged.emit()

    # ------------------------------------------------------------------
    def _on_changed(self) -> None:
        self._refresh_canvas()
        self.flowChanged.emit()

    def _on_graph_changed(self) -> None:
        """图里改了数据：只同步列表的显示和右栏统计，**不重建图自己**。

        数据是同一份 ``Flow.items``，图已经把改动写进去了；这里再
        ``graph.bind()`` 只会把选中/平移/位置清掉，看起来像"一操作就跳"。
        """
        if self.game is None:
            return
        flow = self.current_flow()
        # 列表那边要跟着变：它读的也是同一份 items，重绑一次只是刷新显示
        self.canvas.bind(self.game, flow)
        if flow is not None:
            count = len([i for i in flow.items if i.get("kind", "block") == "block"])
            self.pill_count.setText(f"{count} 块积木")
            shots = self.game.shots_of_flow(flow)
            self.pill_shots.setText(f"{len(shots)} 张图")
            self.pill_shots.set_color("#22C55E" if shots else "#F59E0B")
        self.graph.refresh_size()
        self._render_right()
        self.flowChanged.emit()

    def _switch_flow(self, key: str) -> None:
        if self.game is None:
            return
        self._editing_flow = key
        self.tabs.bind(self.game, key)
        self._refresh_canvas()
        self.flowChanged.emit()

    def _add_block_to_flow(self, block_key: str) -> None:
        """右键「添加到当前流程」。"""
        if self.game is None or self.current_flow() is None:
            return
        self.canvas.insert_block(block_key)
        self._on_changed()
        block = self.game.block_by_key(block_key)
        self.notify.emit(f"已把「{block.label if block else block_key}」加入当前流程", "ok")

    def _confirm_delete(self, block_key: str) -> None:
        """积木库右键删除：先确认影响面，再交给主窗口执行。"""
        if self.game is None:
            return
        block = self.game.block_by_key(block_key)
        if block is None:
            return
        used = sum(1 for f in self.game.flows for i in f.items if i.get("block") == block_key)
        dependent = [b.label for b in self.game.blocks if b.use == block_key]
        frags = [n for n, body in self.game.fragments.items() if block_key in body]
        lines = [f"删除积木「{block.label}」？"]
        if used:
            lines.append(f"· 有 {used} 处流程在用，会一起移除")
        if dependent:
            lines.append(f"· 被 {'、'.join(dependent[:3])} 当作前置")
        if frags:
            lines.append(f"· 片段 {'、'.join('@' + n for n in frags)} 里有它")
        if len(lines) > 1 or True:
            box = QMessageBox(self)
            box.setWindowTitle("删除积木")
            box.setIcon(QMessageBox.Warning)
            box.setText("\n".join(lines))
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.button(QMessageBox.Yes).setText("删除")
            box.button(QMessageBox.No).setText("取消")
            if box.exec() != QMessageBox.Yes:
                return
        self.deleteBlock.emit(block_key)

    def install_presets(self, group: str | None = None) -> None:
        """一键安装 / 更新通用积木（``group=None`` 处理全部，否则只处理这一组）。

        已存在的积木分两种情况：

        * **定义和当前预设一致** → 跳过（不做无意义的写盘）；
        * **定义过时**（预设升级过，比如复选框从按坐标改成按文字+offset）
          → 只有用户确实点「更新」时才覆盖。
        """
        from .presets import PRESET_GROUPS, install_presets, outdated_presets

        if self.game is None:
            return
        stale = outdated_presets(self.game)
        if group:
            from .presets import PRESETS
            stale = [k for k in stale if any(p.key == k and p.group == group for p in PRESETS)]

        # 有过时的就本次一并刷新（按钮上已经写明了「更新 N 块」）
        result = install_presets(self.game, groups=[group] if group else None,
                                 overwrite=False)
        refreshed: list[str] = []
        if stale:
            patch = install_presets(self.game, keys=stale, overwrite=True)
            refreshed = patch["added"]
        added, skipped = result["added"], result["skipped"]
        self.library.bind(self.game)      # 刷新分组计数 / 按钮文案
        self.flowChanged.emit()
        if not added and not refreshed:
            self.notify.emit("通用积木都是最新的，没有需要装的", "info")
            return
        label = next((g.label for g in PRESET_GROUPS if g.key == group), "通用积木")
        parts: list[str] = []
        if added:
            parts.append(f"新装 {len(added)} 块")
        if refreshed:
            parts.append(f"更新 {len(refreshed)} 块旧定义")
        note = "、".join(parts) + label
        if skipped and not refreshed:
            note += f"（{len(skipped)} 块已是最新）"
        self.notify.emit(note + " ——拖进流程即可，记得按提示改文字/文件名", "ok")

    def _python_edited(self) -> None:
        flow = self.current_flow()
        if flow is None or flow.python_source is None:
            return
        flow.python_source = self.python_editor.toPlainText()
        self.python_status.clear()
        self.flowChanged.emit()

    def validate_python(self) -> None:
        flow = self.current_flow()
        if flow is None or flow.python_source is None:
            return
        try:
            flow.validate_python()
        except ValueError as exc:
            self.python_status.setText(str(exc))
            return
        self.python_status.setText("语法校验通过 · " + _python_preview(flow.python_source))

    def show_python_help(self) -> None:
        QMessageBox.information(
            self, "Python 采集流程",
            'def run(ctx):\n'
            '    if ctx.visible("背包"):\n'
            '        ctx.shot("01_bag.png")\n\n'
            'PC Agent 为 run(ctx) 提供本次任务的会话。用 ctx.visible 和 ctx.check 检查画面，'
            '用 ctx.tap、ctx.press、ctx.swipe、ctx.wheel 和 ctx.wait 操作或等待。\n\n'
            'ctx.sections 提供本次任务选定的采集项，ctx.output_dir 指向本单的输出目录。'
            'ctx.shot 拍下的业务图由该会话登记并随任务结果交付。\n\n'
            '也可以导入含 main() 或 if __name__ == "__main__" 的独立脚本。'
            'Studio 检查 Python 语法。发布后由 PC Agent 0.1.2 或更高版本在隔离进程中执行。')

    def create_python_flow(self) -> None:
        from .python_flow import DEFAULT_PYTHON_SOURCE

        if self.game is not None:
            self._new_python_flow("python_flow", f"Python 流程 {len(self.game.flows) + 1}",
                                  DEFAULT_PYTHON_SOURCE)

    def import_python_flow(self, *, replace: bool = False) -> None:
        from .python_flow import MAX_SOURCE_BYTES

        if self.game is None:
            return
        flow = self.current_flow()
        if replace and (flow is None or flow.python_source is None):
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "选择当前游戏的 Python 流程", "", "Python 流程 (*.py)")
        if not filename:
            return
        path = Path(filename)
        try:
            with path.open("rb") as handle:
                data = handle.read(MAX_SOURCE_BYTES + 1)
            if len(data) > MAX_SOURCE_BYTES:
                raise ValueError("源码超过 64 KiB")
            source = data.decode("utf-8")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法读取 Python 流程", str(exc))
            return
        if replace:
            if flow.python_source != source and QMessageBox.question(
                    self, "替换当前源码", f"使用 {path.name} 替换「{flow.label or flow.key}」的源码？"
            ) != QMessageBox.Yes:
                return
            flow.python_source = source
            self._refresh_canvas()
            self.flowChanged.emit()
        else:
            self._new_python_flow(slugify(path.stem, "python_flow"), path.stem, source)
        self.validate_python()

    def save_python_draft(self) -> None:
        from .publish import write_atomic

        flow = self.current_flow()
        if flow is None or flow.python_source is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "另存 Python 流程草稿", f"{flow.key}.py", "Python 流程 (*.py)")
        if not filename:
            return
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".py")
        try:
            write_atomic(path, flow.python_source.encode("utf-8"))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "保存草稿失败", str(exc))
            return
        self.notify.emit(f"草稿已保存到 {path}", "ok")

    def _new_python_flow(self, base_key: str, label: str, source: str) -> None:
        # 为重复文件名的序号留出空间。
        key = unique_key(base_key[:42], [f.key for f in self.game.flows])
        flow = Flow(key=key, label=label, python_source=source)
        self.game.flows.append(flow)
        if self.game.flow_by_key(self.game.active_flow) is None:
            self.game.active_flow = key
        self._editing_flow = key
        self.tabs.bind(self.game, key)
        self._refresh_canvas()
        self.python_editor.setFocus()
        self.flowChanged.emit()

    def create_flow(self) -> None:
        if self.game is None:
            return
        taken = [f.key for f in self.game.flows]
        key = unique_key("flow", taken)
        flow = Flow(key=key, label=f"新流程 {len(self.game.flows) + 1}",
                    description="", items=[], color=themes.ACCENTS[len(self.game.flows) % 8])
        self.game.flows.append(flow)
        # 新流程是空的，不要抢走"默认流程"——否则一推送就把能用的流程换成了空流程。
        # 只有当前还没有默认流程时才设成默认。
        if not self.game.active_flow or self.game.flow_by_key(self.game.active_flow) is None:
            self.game.active_flow = key
        self._editing_flow = key      # 界面上切过去编辑，但不动默认流程
        self.tabs.bind(self.game, key)
        self._refresh_canvas()
        self.flowChanged.emit()
        self.notify.emit(f"已新建「{flow.label}」——把左边积木拖进来，再点「设为默认」才推送它", "ok")

    def duplicate_flow(self, key: str) -> None:
        if self.game is None:
            return
        source = self.game.flow_by_key(key) or self.current_flow()
        if source is None:
            return
        clone = Flow.from_dict(source.as_dict())
        clone.id = new_id()
        clone.key = unique_key(f"{source.key}_copy", [f.key for f in self.game.flows])
        clone.label = f"{source.label} 副本"
        # 画布连线按节点 ID 引用，副本里的流程项、游离节点和连线要一起换号。
        node_ids = {}
        for item in (*clone.items, *clone.floating):
            previous_id = str(item.get("id") or "")
            item["id"] = new_id()
            if previous_id:
                node_ids[previous_id] = item["id"]
        for edge in clone.edges:
            edge[0] = node_ids.get(edge[0], edge[0])
            edge[1] = node_ids.get(edge[1], edge[1])
        self.game.flows.append(clone)
        self._editing_flow = clone.key
        self.tabs.bind(self.game, clone.key)
        self._refresh_canvas()
        self.flowChanged.emit()
        self.notify.emit(f"已复制为「{clone.label}」", "ok")

    def _edit_graph_node(self, item_id: str) -> None:
        """图视图双击节点 → 跟列表视图双击卡片走同一条编辑路径。

        列表视图双击打开的是 ``FlowItemDialog``（改这一项在本流程里的参数：
        名字 / 产出图 / 等待 / 找不到策略…），不是积木编辑器。
        图视图原来把 item id 直接丢给 ``editBlock``，那个信号要的是**积木 key**，
        于是报「流程里引用了不存在的积木：<item id>」。
        这里转交给画布的同名处理器，保证两边行为一致。
        """
        scroll = self.graph_scroll.verticalScrollBar()
        position = scroll.value()
        self.canvas._on_edit_request(item_id)
        scroll.setValue(position)

    def _insert_block_at(self, where: dict) -> None:
        """图视图里双击空白 / 右键插入 → 挑一块积木放到那个位置。"""
        from PySide6.QtCore import QPoint

        if self.game is None or not self.game.blocks:
            self.notify.emit("积木库是空的，先去左边「装通用积木」", "warn")
            return
        keys = [b.key for b in self.game.blocks]
        labels = [f"{b.label}  ({b.key})" for b in self.game.blocks]
        choice, ok = QInputDialog.getItem(
            self, "在图上插入积木", "选一块（点一下就插入）：", labels, 0, False)
        if not ok or not choice:
            return
        index = labels.index(choice)
        pos = QPoint(int(where.get("x", 40)), int(where.get("y", 30)))
        # add_block 自己会 emit changed → _on_graph_changed 负责同步列表和统计，
        # 这里再 emit 一次 flowChanged 是重复刷
        self.graph.add_block(keys[index], pos)
        self.graph.refresh_size()
        self.library.bind(self.game)
        block = self.game.blocks[index]
        self.notify.emit(
            f"已放上「{block.label}」——它还没接入流程，拖到两个节点之间才生效", "ok")

    def insert_fragment(self) -> None:
        """把片段 ``@名字`` 插进当前流程（协议 fragments）。"""
        if self.game is None:
            return
        if not self.game.fragments:
            QMessageBox.information(
                self, "还没有片段",
                "片段是可复用的积木序列（协议里的 fragments）。\n"
                "导入一份带 fragments 的 flow.json 之后就能在这里插入。")
            return
        names = list(self.game.fragments)
        choice, ok = QInputDialog.getItem(self, "插入片段", "选择片段：", names, 0, False)
        if not ok or not choice:
            return
        self.canvas.insert_fragment(choice)
        self._on_changed()
        self.notify.emit(f"已插入片段 @{choice}", "ok")

    def set_as_default(self) -> None:
        """把当前编辑的流程设为默认（推送时用它）。"""
        if self.game is None:
            return
        flow = self.current_flow()
        if flow is None:
            return
        if not flow.enabled:
            QMessageBox.information(self, "流程已停用",
                                    "这条流程被标记成停用了，先把它改回「启用」再设为默认。")
            return
        if flow.python_source is None and not self.game.shots_of_flow(flow):
            box = QMessageBox(self)
            box.setWindowTitle("这条流程没有截图")
            box.setIcon(QMessageBox.Warning)
            box.setText(f"「{flow.label}」目前不会产出任何业务图。")
            box.setInformativeText(
                "调度器要求成功单至少带一张业务图，app 采集也需要图。\n"
                "仍然要把它设为默认吗？")
            box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
            box.button(QMessageBox.Yes).setText("仍然设为默认")
            box.button(QMessageBox.No).setText("取消")
            if box.exec() != QMessageBox.Yes:
                return
        self.game.active_flow = flow.key
        self._editing_flow = flow.key
        self.tabs.bind(self.game, flow.key)
        self._refresh_canvas()
        self.flowChanged.emit()
        self.notify.emit(f"「{flow.label}」已设为默认流程，推送时将使用它", "ok")

    def delete_flow(self, key: str) -> None:
        """删除流程（至少留一个；删默认流程时自动切换）。"""
        if self.game is None:
            return
        flow = self.game.flow_by_key(key)
        if flow is None:
            return
        if len(self.game.flows) <= 1:
            QMessageBox.information(self, "不能删除",
                                    "至少要保留一个流程。可以先新建一个再删这个。")
            return
        box = QMessageBox(self)
        box.setWindowTitle("删除流程")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"删除流程「{flow.label}」？")
        box.setInformativeText("删除后不可恢复（重新保存工作区前可用「重新载入」找回）。")
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.button(QMessageBox.Yes).setText("删除")
        box.button(QMessageBox.No).setText("取消")
        if box.exec() != QMessageBox.Yes:
            return
        self.game.flows = [f for f in self.game.flows if f.key != key]
        if self.game.active_flow == key:
            self.game.active_flow = self.game.flows[0].key
        self.tabs.bind(self.game, self.game.active_flow)
        self._refresh_canvas()
        self.flowChanged.emit()
        self.notify.emit(f"已删除流程「{flow.label}」", "ok")

    def rename_flow(self, key: str) -> None:
        if self.game is None:
            return
        flow = self.game.flow_by_key(key)
        if flow is None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("重命名流程")
        dialog.setMinimumWidth(360)
        layout = QFormLayout(dialog)
        label = QLineEdit(flow.label)
        key_edit = QLineEdit(flow.key)
        layout.addRow("显示名称", label)
        layout.addRow("流程 key", key_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        flow.label = label.text().strip() or flow.label
        new_key = slugify(key_edit.text(), "flow")
        others = [f.key for f in self.game.flows if f is not flow]
        flow.key = new_key if new_key not in others else flow.key
        if self.game.active_flow == key:
            self.game.active_flow = flow.key
        self._editing_flow = flow.key
        self.tabs.bind(self.game, flow.key)
        self._refresh_canvas()
        self.flowChanged.emit()
        self.notify.emit(f"流程已重命名为「{flow.label}」", "ok")

    def clear_flow(self) -> None:
        if self.game is None or self.current_flow() is None:
            return
        flow = self.current_flow()
        if not flow.items:
            return
        if QMessageBox.question(self, "清空流程",
                                f"把「{flow.label}」里的 {len(flow.items)} 项全部移除？") != QMessageBox.Yes:
            return
        flow.items = []
        self._refresh_canvas()
        self.flowChanged.emit()
        self.notify.emit(f"已清空「{flow.label}」", "warn")
