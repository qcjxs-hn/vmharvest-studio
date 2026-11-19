"""页面 6：设置。工作区文件、adb、OCR、调度器地址、主题。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout,
                               QWidget, QFrame)

from . import themes
from .model import MODES, Settings, Workspace
from .widgets import Card, hbox, PageHeader, Pill, SafeComboBox, SafeSpinBox, Separator


class SettingsPage(QWidget):
    #: 页面操作反馈：(文本, 级别)
    notify = Signal(str, str)

    changed = Signal()
    themeChanged = Signal(str)
    reloadRequested = Signal()
    saveAsRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ws: Workspace | None = None
        self._loading = False
        self._build()

    def _build(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(16)
        scroll.setWidget(host)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.header = PageHeader("设置", "这些是全局参数；每个游戏的差异在「游戏」页")
        self.path_pill = Pill("未保存", "#F59E0B")
        self.header.add(self.path_pill)
        layout.addWidget(self.header)

        # 工作区
        ws_card = Card("工作区文件", "所有游戏、按键、流程都存在这一个 JSON 里")
        form = QFormLayout()
        form.setSpacing(10)
        self.f_ws = QLineEdit()
        self.f_ws.setReadOnly(True)
        self.f_ws.setPlaceholderText("（尚未保存）")
        form.addRow("当前文件", self.f_ws)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        btn_save = QPushButton("另存为…")
        btn_save.setObjectName("Ghost")
        btn_save.clicked.connect(self.saveAsRequested.emit)
        btn_reload = QPushButton("重新载入")
        btn_reload.setObjectName("Ghost")
        btn_reload.clicked.connect(self.reloadRequested.emit)
        btn_demo = QPushButton("载入示例工作区")
        btn_demo.setObjectName("Ghost")
        btn_demo.clicked.connect(self._load_demo)
        bar.addWidget(btn_save)
        bar.addWidget(btn_reload)
        bar.addWidget(btn_demo)
        bar.addStretch(1)
        form.addRow("", self._wrap(bar))
        ws_card.add_layout(form)
        layout.addWidget(ws_card)
        self._demo_buttons = (btn_demo, btn_reload)

        # 运行环境
        env_card = Card("运行环境", "推送出去的配置会引用这些地址")
        form2 = QFormLayout()
        form2.setSpacing(10)
        self.f_adb = QLineEdit()
        self.f_adb.setPlaceholderText("adb（在 PATH 里就写 adb，否则写完整路径）")
        self.f_adb_port = SafeSpinBox(); self.f_adb_port.setRange(1, 65535)
        self.f_ocr = QLineEdit()
        self.f_ocr.setPlaceholderText("http://127.0.0.1:8000")
        self.f_dispatch = QLineEdit()
        self.f_dispatch.setPlaceholderText("http://127.0.0.1:19000")
        self.f_mode = SafeComboBox()
        for value, label in (("adb", "adb（电脑控模拟器，默认）"),
                             ("key-post", "key-post（定向投递，不抢焦点，多开可并发）"),
                             ("key-window", "key-window（SendInput，需前台+焦点）"),
                             ("auto", "auto（自动探测）"),
                             ("readonly", "readonly（只截图）"),
                             ("self", "self（手机控自己）"),
                             ("accessibility", "accessibility（无障碍）")):
            self.f_mode.addItem(label, value)
        self.f_hold = SafeSpinBox(); self.f_hold.setRange(10, 500); self.f_hold.setSuffix(" ms")
        self.f_hold.setToolTip("按键按住时长；MuMu 实测 60ms 稳定")
        self.f_out = QLineEdit()
        self.f_vm = QLineEdit()
        self.f_vm.setPlaceholderText("vmharvest 目录（存在时会自动同步规则到 local/rules）")
        form2.addRow("adb 路径", self.f_adb)
        form2.addRow("adb 端口", self.f_adb_port)
        form2.addRow("OCR 服务", self.f_ocr)
        form2.addRow("调度器地址", self.f_dispatch)
        form2.addRow("默认运行模式", self.f_mode)
        form2.addRow("按键按住", self.f_hold)
        form2.addRow("导出目录", self.f_out)
        form2.addRow("vmharvest 目录", self.f_vm)
        env_card.add_layout(form2)
        layout.addWidget(env_card)

        # 外观
        look = Card("外观", "深色适合长时间盯屏，浅色适合截图汇报")
        look_form = QFormLayout()
        self.f_theme = SafeComboBox()
        for value, label in (("midnight", "午夜蓝（默认）"), ("graphite", "石墨灰"),
                             ("daylight", "日间白")):
            self.f_theme.addItem(label, value)
        self.f_theme.setFixedWidth(220)
        self.f_theme.currentIndexChanged.connect(
            lambda _i: self.themeChanged.emit(self.f_theme.currentData()))
        look_form.addRow("主题", self.f_theme)
        look.add_layout(look_form)
        layout.addWidget(look)

        about = Card("关于", "")
        text = QLabel(
            "vmharvest-studio —— 独立的可视化配置应用。\n\n"
            "• 只读写自己的目录，**不修改** vmfarm / vmharvest / Capture-Dispatcher\n"
            "• 推送时导出 vmharvest 原生规则（schema 2），已用真实解析器验证\n"
            "• 调度器推送走 /internal/mobile/devices/<id>/heartbeat，令牌不落盘")
        text.setObjectName("Muted")
        text.setWordWrap(True)
        about.add(text)
        layout.addWidget(about)
        layout.addStretch(1)

        for widget in (self.f_adb, self.f_adb_port, self.f_ocr, self.f_dispatch,
                       self.f_mode, self.f_hold, self.f_out, self.f_vm):
            if isinstance(widget, QLineEdit):
                widget.editingFinished.connect(self._apply)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._apply)
            else:
                widget.valueChanged.connect(self._apply)

    def _wrap(self, layout) -> QWidget:
        widget = QWidget()
        widget.setLayout(layout)
        return widget

    # ------------------------------------------------------------------
    def bind(self, ws: Workspace | None) -> None:
        self.ws = ws
        self._loading = True
        if ws is None:
            return
        s = ws.settings
        self.f_ws.setText(str(ws.path) if ws.path else "")
        self.path_pill.setText("未保存" if not ws.path else ws.path.name)
        self.path_pill.set_color("#F59E0B" if not ws.path else "#22C55E")
        self.f_adb.setText(s.adb_path)
        self.f_adb_port.setValue(int(s.adb_port))
        self.f_ocr.setText(s.ocr_url)
        self.f_dispatch.setText(s.dispatcher_url)
        index = self.f_mode.findData(s.mode)
        self.f_mode.setCurrentIndex(max(0, index))
        self.f_hold.setValue(int(s.hold_ms))
        self.f_out.setText(s.output_root)
        self.f_vm.setText(s.vmharvest_dir)
        index = self.f_theme.findData(s.theme)
        self.f_theme.setCurrentIndex(max(0, index))
        self._loading = False

    def _apply(self) -> None:
        if self._loading or self.ws is None:
            return
        s = self.ws.settings
        s.adb_path = self.f_adb.text().strip() or "adb"
        s.adb_port = self.f_adb_port.value()
        s.ocr_url = self.f_ocr.text().strip()
        s.dispatcher_url = self.f_dispatch.text().strip()
        s.mode = self.f_mode.currentData() or "adb"
        s.hold_ms = self.f_hold.value()
        s.output_root = self.f_out.text().strip() or "exports"
        s.vmharvest_dir = self.f_vm.text().strip()
        s.theme = self.f_theme.currentData() or "midnight"
        self.changed.emit()
        self.notify.emit("设置已保存", "ok")

    def _load_demo(self) -> None:
        self.reloadRequested.emit()
