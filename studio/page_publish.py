"""页面 5：发布与推送。

一次推送做四件事：校验 → 导出 vmharvest 规则包 → 打 zip → 按目标推送。

目标类型（对应 ``model.Target.kind``）：

* ``desktop``   —— 桌面 exe：写进 vmharvest 的 ``local/rules/``，双击 run.bat 就能跑
* ``dispatcher`` —— 云手机/调度器：导出 + 心跳，证明设备能带着这份配置上线
* ``emulator``  —— 模拟器键位：把「动作→键」写进 MuMu/雷电的按键映射
* ``android``   —— 手机 app：生成配置 zip，app 里导入即可接单采集
"""

from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Callable
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlsplit

from PySide6.QtCore import QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from . import publish as pub
from .model import (AndroidInputSetting, Game, InputSetting, Issue, ModelSetting,
                    OcrSetting, SpeedSetting, Target,
                    Workspace, new_id)
from .server import ReleaseServer

from .themes import icon
from .widgets import (Card, clear_layout, EmptyState, hbox, LogView, PageHeader,
                      Pill, SafeComboBox, Separator, ToggleSwitch)


# ---------------------------------------------------------------------------
# 后台推送线程：不卡界面
# ---------------------------------------------------------------------------
class PushWorker(QThread):
    progress = Signal(str, str)          # message, level
    finished_all = Signal(bool, object)  # ok, PushResult

    def __init__(self, ws: Workspace, game: Game, target: Target, token: str,
                 dry_run: bool, deploy_keys: bool, sync_vm: bool = False,
                 notes: str = "", version: str = "", channel: str = "dev") -> None:
        super().__init__()
        self.ws = ws
        self.game = game
        self.target = target
        self.token = token
        self.dry_run = dry_run
        self.deploy_keys = deploy_keys
        self.sync_vm = sync_vm
        self.notes = notes
        self.version = version
        self.channel = channel

    def run(self) -> None:
        def log(message: str) -> None:
            level = "ok" if message.startswith("✓") else (
                "error" if message.startswith("✗") else "info")
            self.progress.emit(message, level)

        log(f"开始推送「{self.game.name}」→ {self.target.name}（{self.target.kind}）")
        try:
            result = pub.push(self.ws, self.game, self.target, token=self.token,
                              dry_run=self.dry_run, log=log, deploy_keys=self.deploy_keys,
                              sync_vm=self.sync_vm, notes=self.notes, version=self.version, channel=self.channel)
        except Exception as error:  # noqa: BLE001  推送失败不能让界面崩
            log(f"✗ 推送中断：{error.__class__.__name__}: {error}")
            self.finished_all.emit(False, None)
            return
        for label, ok, detail in result.steps:
            log(f"{'✓' if ok else '✗'} {label}：{detail}")
        self.finished_all.emit(result.ok, result)


class TargetCard(QFrame):
    """推送目标卡片：一行一张，横向排布信息。"""

    clicked = Signal(str)
    editRequested = Signal(str)

    def __init__(self, target: Target, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.target = target
        self._active = False
        self.setFixedHeight(64)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 10, 8)
        layout.setSpacing(10)
        glyph = {"desktop": "monitor", "dispatcher": "cloud",
                 "emulator": "layers", "app": "phone", "version_server": "cloud"}.get(target.kind, "monitor")
        color = {"desktop": "#5B8DEF", "dispatcher": "#22D3EE",
                 "emulator": "#F59E0B", "app": "#22C55E"}.get(target.kind, "#5B8DEF")
        badge = QLabel()
        badge.setPixmap(icon(glyph, color, 18).pixmap(18, 18))
        badge.setFixedSize(34, 34)
        badge.setAlignment(Qt.AlignCenter)
        c = QColor(color)
        badge.setStyleSheet(f"background: rgba({c.red()},{c.green()},{c.blue()},0.16);"
                            "border-radius: 9px;")
        layout.addWidget(badge)

        column = QVBoxLayout()
        column.setSpacing(1)
        name = QLabel(target.name)
        name.setToolTip(target.name)
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        name.setFont(font)
        column.addWidget(name)
        detail = {"desktop": target.serial or "本机",
                  "dispatcher": target.device_id or "未填设备编号",
                  "emulator": target.window_title or "未绑定窗口",
                  "app": target.publish_url or "exports/script-releases",
                  "version_server": target.release_dir or "请选择服务器数据目录",
                  }.get(target.kind, target.kind)
        sub = QLabel(detail)
        sub.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        sub.setObjectName("Dim")
        sub.setToolTip(detail)
        column.addWidget(sub)
        layout.addLayout(column, 1)
        kind_label = {"desktop": "exe", "dispatcher": "云手机",
                      "emulator": "键位", "app": "app", "version_server": "版本服务器"}.get(target.kind, target.kind)
        layout.addWidget(Pill(kind_label, color))
        edit = QPushButton()
        edit.setObjectName("Ghost")
        edit.setFixedSize(26, 26)
        edit.setIcon(icon("settings", "#B9C4D8", 13))
        edit.setIconSize(QSize(13, 13))
        edit.setToolTip("编辑这个目标")
        edit.clicked.connect(lambda: self.editRequested.emit(self.target.id))
        layout.addWidget(edit)

    def set_active(self, value: bool) -> None:
        self._active = value
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        if self._active:
            painter.setBrush(QColor(123, 97, 255, 44))
            painter.setPen(QColor("#7B61FF"))
            painter.drawRoundedRect(rect, 12, 12)
        else:
            painter.setBrush(QColor(255, 255, 255, 8))
            painter.setPen(QColor(255, 255, 255, 20))
            painter.drawRoundedRect(rect, 12, 12)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clicked.emit(self.target.id)


class TargetDialog(QDialog):
    """新建/编辑推送目标。"""

    def __init__(self, target: Target | None = None, parent: QWidget | None = None,
                 settings=None) -> None:
        super().__init__(parent)
        self.target = target or Target(id=new_id(), name="")
        self.setWindowTitle("推送目标" if target else "新建推送目标")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        self.f_name = QLineEdit(self.target.name if target else "")
        self.f_name.setPlaceholderText("如 本机 exe / 云端调度器")
        self.f_kind = SafeComboBox()
        for label, value in (("桌面 exe（本机运行）", "desktop"),
                             ("脚本热更（手机 app 自动更新）", "app"),
                             ("独立版本服务器（发布游戏脚本）", "version_server"),
                             ("调度器 / 云手机（派单）", "dispatcher"),
                             ("模拟器键位（写进按键映射）", "emulator")):
            self.f_kind.addItem(label, value)
        self.f_kind.setCurrentIndex(max(0, self.f_kind.findData(self.target.kind)))
        self.f_device = QLineEdit(self.target.device_id)
        self.f_device.setPlaceholderText("如 mhxzx-phone-01 / pc-local")
        self.f_serial = QLineEdit(self.target.serial)
        self.f_serial.setPlaceholderText("如 emulator-5554 或 127.0.0.1:16416")
        self.f_window = QLineEdit(self.target.window_title)
        self.f_window.setPlaceholderText("如 MuMu安卓设备-1")
        self.f_url = QLineEdit(self.target.dispatch_url)
        self.f_token = QLineEdit()
        self.f_token.setPlaceholderText("调度台登记时生成的设备令牌（≥16 位）")
        self.f_release = QLineEdit(self.target.release_dir)
        self.pick_release = QPushButton("选择目录…")
        self.pick_release.clicked.connect(self._choose_release_dir)
        self.f_release.setPlaceholderText(r"留空则用 exports\script-releases")
        self.f_publish = QLineEdit(self.target.publish_url)
        self.f_publish.setPlaceholderText("手机里填的地址，如 http://10.132.1.26:19010")
        layout_rows = [
            ("名称", self.f_name),
            ("目标类型", self.f_kind),
            ("设备编号", self.f_device),
            ("设备地址", self.f_serial),
            ("模拟器窗口", self.f_window),
            ("调度地址", self.f_url),
            ("设备令牌", self.f_token),
            ("发布目录", self.f_release),
            ("手机访问地址", self.f_publish),
        ]
        #: 字段 -> 它的标签，用来在禁用时一起变暗（否则用户只看到"有些不能填"）
        captions: dict[int, QLabel] = {}
        dev = QCheckBox("推送后立即置为就绪（ready）")
        hint = QLabel("设备令牌只在推送时用在心跳里，不写进任何配置文件。")
        hint.setObjectName("Dim")
        hint.setWordWrap(True)
        self.hint = hint
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(9)
        for row, (caption, widget) in enumerate(layout_rows):
            cap = QLabel(caption)
            cap.setObjectName("Muted")
            grid.addWidget(cap, row, 0)
            grid.addWidget(widget, row, 1)
            if widget is self.f_release:
                grid.addWidget(self.pick_release, row, 2)
            captions[id(widget)] = cap
        self._captions = captions
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        layout.addWidget(dev)
        layout.addWidget(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.save_button = buttons.button(QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.f_kind.currentIndexChanged.connect(self._sync_rows)
        self.f_release.textChanged.connect(self._update_save)
        self._sync_rows()

    def _choose_release_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择独立版本服务器的数据目录或 releases 目录",
                                                    self.f_release.text())
        if selected:
            self.f_release.setText(selected)

    def _update_save(self) -> None:
        directory = self.f_release.text().strip()
        self.save_button.setEnabled(self.f_kind.currentData() != "version_server" or
                                    bool(directory and "://" not in directory))

    #: 字段启用规则：目标类型 -> 哪些字段有意义
    _FIELD_RULES = (
        # (字段属性名, 类型集合, 该字段是干什么的)
        ("f_device", ("dispatcher", "desktop", "app"), "调度台登记的设备编号"),
        ("f_serial", ("desktop", "dispatcher", "emulator"), "安卓设备地址"),
        ("f_window", ("emulator",), "模拟器窗口标题关键字"),
        ("f_url", ("dispatcher",), "调度器地址，心跳用"),
        ("f_token", ("dispatcher",), "调度台签发的设备令牌"),
        # 桌面 exe（vmharvest-agent-pc）和手机 app 一样走 latest.json 热更
        ("f_release", ("app", "desktop", "version_server"), "热更发布目录，写 latest.json 的地方"),
        ("f_publish", ("app", "desktop", "version_server"), "采集端 / 手机里填的访问地址"),
    )

    def _sync_rows(self) -> None:
        kind = self.f_kind.currentData()
        independent = kind == "version_server"
        self.pick_release.setVisible(independent)
        self.f_release.setPlaceholderText("服务器上的数据目录，或其 releases 子目录" if independent
                                          else r"留空则用 exports\script-releases")
        self._captions[id(self.f_release)].setText("服务器数据目录" if independent else "发布目录")
        self._captions[id(self.f_publish)].setText("采集端访问地址" if independent else "手机访问地址")
        self.f_publish.setPlaceholderText("可选，采集端使用的独立版本服务器地址" if independent
                                          else "手机里填的地址，如 http://10.132.1.26:19010")
        self._update_save()
        disabled_names: list[str] = []
        for attr, kinds, purpose in self._FIELD_RULES:
            widget = getattr(self, attr)
            enabled = kind in kinds
            widget.setEnabled(enabled)
            caption = self._captions.get(id(widget))
            if caption is not None:
                # 禁用时把标签一起变暗，用户一眼知道这行跟当前类型无关
                caption.setEnabled(enabled)
            if not enabled:
                disabled_names.append(f"· {caption.text() if caption else attr}"
                                      f"（{purpose}）")
        # 给一个统一说明，而不是让用户对着灰框猜
        if independent:
            self.hint.setText("可选已有的 script-releases 目录或共享目录。Studio 将签名游戏脚本写入 releases，"
                              "独立服务器在 Studio 关闭后继续提供下载。")
        elif disabled_names:
            self.hint.setText(
                "当前类型的推送用不上下面这些字段，已置灰：\n"
                + "\n".join(disabled_names)
                + "\n换「目标类型」它们会自动可用。")
        else:
            self.hint.setText("设备令牌只在推送时用在心跳里，不写进任何配置文件。")

    def result_target(self) -> Target:
        self.target.name = self.f_name.text().strip() or "未命名目标"
        self.target.kind = self.f_kind.currentData() or "desktop"
        self.target.device_id = self.f_device.text().strip()
        self.target.serial = self.f_serial.text().strip()
        self.target.window_title = self.f_window.text().strip()
        self.target.dispatch_url = self.f_url.text().strip()
        self.target.release_dir = self.f_release.text().strip()
        self.target.publish_url = self.f_publish.text().strip()
        return self.target

    def token(self) -> str:
        return self.f_token.text().strip()


class PublishPage(QWidget):
    #: 页面操作反馈：(文本, 级别)
    notify = Signal(str, str)

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ws: Workspace | None = None
        self.game: Game | None = None
        self.current_target: Target | None = None
        self.worker: PushWorker | None = None
        self._tokens: dict[str, str] = {}
        self._target_cards: list[TargetCard] = []
        self._servers: dict[int, ReleaseServer] = {}
        self._io = ThreadPoolExecutor(max_workers=4, thread_name_prefix="publish-io")
        self._jobs: dict[str, tuple[Future, Callable]] = {}
        self._job_timer = QTimer(self)
        self._job_timer.setInterval(40)
        self._job_timer.timeout.connect(self._finish_jobs)
        self._wanted_probe: int | None = None
        self._warn_if_offline = False
        self._loading_games = False
        self._build()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 18)
        outer.setSpacing(16)
        self.header = PageHeader("发布推送", "校验游戏配置，发布到版本服务器或指定采集目标")
        self.btn_new_target = QPushButton("＋ 新目标")
        self.btn_new_target.setObjectName("Ghost")
        self.btn_new_target.clicked.connect(self.add_target)
        self.header.add(self.btn_new_target)
        self.channel_panel = QWidget()
        switch_row = QHBoxLayout(self.channel_panel)
        switch_row.setContentsMargins(0, 0, 0, 0)
        switch_row.addWidget(QLabel("开发"))
        self.channel_box = ToggleSwitch("生产")
        self.channel_box.setToolTip("关闭发布到开发，开启发布到生产。调度器和设备保持不变")
        self.channel_box.toggled.connect(self._channel_changed)
        switch_row.addWidget(self.channel_box)
        self.header.add(self.channel_panel)
        self.btn_push = QPushButton("推送")
        self.btn_push.setObjectName("Primary")
        self.btn_push.setCursor(Qt.PointingHandCursor)
        self.btn_push.clicked.connect(self.start_push)
        self.header.add(self.btn_push)
        outer.addWidget(self.header)

        body = QHBoxLayout()
        body.setSpacing(16)

        # 左列：目标 + 选项
        left = QVBoxLayout()
        left.setSpacing(14)
        card_card = Card("推送目标", "")
        # 推哪个游戏：默认跟顶部「当前游戏」走，也可以在这里直接换，
        # 不用跑回「游戏」页去切。
        pick_row = QHBoxLayout()
        pick_row.setSpacing(8)
        pick_cap = QLabel("推送的游戏")
        pick_cap.setObjectName("Muted")
        self.f_push_game = SafeComboBox()
        self.f_push_game.setToolTip(
            "要推哪个游戏。默认跟着顶部当前游戏走；在这里换了只影响这次推送，\n"
            "不会改顶部的「当前游戏」。")
        self.f_push_game.currentIndexChanged.connect(self._on_push_game_changed)
        pick_row.addWidget(pick_cap)
        pick_row.addWidget(self.f_push_game, 1)
        card_card.add_layout(pick_row)
        self.push_game_hint = QLabel("")
        self.push_game_hint.setObjectName("Dim")
        self.push_game_hint.setWordWrap(True)
        card_card.add(self.push_game_hint)
        self.target_host = QWidget()
        self.target_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.target_layout = QVBoxLayout(self.target_host)
        self.target_layout.setContentsMargins(0, 0, 0, 0)
        self.target_layout.setSpacing(8)
        card_card.add(self.target_host)
        left.addWidget(card_card)

        # OCR 模式：跟着脚本推给 exe / app，推一次就生效
        self.ocr_card = Card("OCR 模式", "写进 flow.json，exe 和 app 都认")
        ocr_row = QHBoxLayout()
        ocr_row.setSpacing(8)
        self.ocr_mode = SafeComboBox()
        for value in OcrSetting.MODES:
            self.ocr_mode.addItem(OcrSetting.LABELS[value], value)
        self.ocr_mode.setToolTip(
            "内置：exe/app 自带模型，完全离线，不依赖网络\n"
            "远程：调 http://主机:8000 的 RapidOCR 服务，多台设备共用\n"
            "关闭：不做文字识别（靠文字判定的步骤会失效）")
        self.ocr_mode.currentIndexChanged.connect(self._on_ocr_mode_changed)
        ocr_row.addWidget(self.ocr_mode, 1)
        self.btn_ocr_probe = QPushButton("测远程")
        self.btn_ocr_probe.setObjectName("Ghost")
        self.btn_ocr_probe.clicked.connect(self._probe_ocr)
        ocr_row.addWidget(self.btn_ocr_probe)
        self.ocr_card.add_layout(ocr_row)

        self.ocr_url = QLineEdit()
        self.ocr_url.setPlaceholderText("远程 OCR 地址，如 http://127.0.0.1:8000")
        self.ocr_url.editingFinished.connect(self._on_ocr_edited)
        self.ocr_card.add(self.ocr_url)

        # 检测精度：这是**真正影响速度**的那一项。引擎实测内置 OCR 每次
        # 3.1~3.5 秒，把检测尺寸改成"限制长边 960"后降到 1.4 秒。
        detect_row = QHBoxLayout()
        detect_row.setSpacing(8)
        detect_row.addWidget(QLabel("内置检测精度"))
        self.ocr_detect = SafeComboBox()
        self.ocr_detect.addItem("默认（识别最全，慢）", "default")
        self.ocr_detect.addItem("限制长边 960（快约 2.5 倍，推荐）", "max960")
        self.ocr_detect.addItem("限制长边 736（最快，可能丢字）", "max736")
        self.ocr_detect.setToolTip(
            "内置 OCR 每次都要把整张截图缩到某个尺寸再识别，尺寸越小越快。\n"
            "默认是「短边至少 736」——1920×1080 会按 1080 高跑，实测 3.1~3.5 秒。\n"
            "改成「限制长边 960」实测 1.4 秒、识别块数不变。\n"
            "⚠ 压到 736 会开始丢字；丢字的表现是「点不到目标」而不是报错。\n"
            "改完建议先跑一次测试流程确认识别正常。")
        self.ocr_detect.currentIndexChanged.connect(self._on_ocr_detect_changed)
        detect_row.addWidget(self.ocr_detect, 1)
        self.ocr_card.add_layout(detect_row)

        self.ocr_hint = QLabel("")
        self.ocr_hint.setObjectName("Dim")
        self.ocr_hint.setWordWrap(True)
        self.ocr_card.add(self.ocr_hint)
        self.ocr_card.setVisible(False)
        left.addWidget(self.ocr_card)

        # --- 视觉检测（vision）：和 OCR 一套套路 ---------------------------
        # 用户："studio 增加像 ocr 一样的开关，让 exe 引擎和 app 可改为远程或自带"
        self.cv_card = Card("图像模型", "写进 flow.json 的 vision 段，exe 和 app 都认")
        cv_mode_row = QHBoxLayout()
        cv_mode_row.setSpacing(8)
        self.cv_mode = SafeComboBox()
        for value in ModelSetting.MODES:
            self.cv_mode.addItem(ModelSetting.LABELS[value], value)
        self.cv_mode.setToolTip(
            "内置：用本地 ONNX 模型（设备数据目录/models/），完全离线\n"
            "远程：调 http://主机:8000 的视觉服务，多台设备共用一份\n"
            "自动：本地优先（快、离线），本地没模型或失败再退远程\n"
            "关闭：不做图像检测（「图像匹配点击/判断」积木会直接失败）")
        self.cv_mode.currentIndexChanged.connect(self._on_cv_mode_changed)
        cv_mode_row.addWidget(self.cv_mode, 1)
        self.btn_cv_probe = QPushButton("测远程")
        self.btn_cv_probe.setObjectName("Ghost")
        self.btn_cv_probe.clicked.connect(self._probe_cv)
        cv_mode_row.addWidget(self.btn_cv_probe)
        self.cv_card.add_layout(cv_mode_row)

        self.cv_url = QLineEdit()
        self.cv_url.setPlaceholderText("远程视觉服务地址，如 http://127.0.0.1:8000")
        self.cv_url.editingFinished.connect(self._on_cv_edited)
        self.cv_card.add(self.cv_url)

        cv_spec_row = QHBoxLayout()
        cv_spec_row.setSpacing(8)
        cv_spec_row.addWidget(QLabel("置信度门槛"))
        self.cv_score = QLineEdit()
        self.cv_score.setPlaceholderText("0~1，默认 0.25")
        self.cv_score.setFixedWidth(110)
        self.cv_score.setToolTip(
            "找到的目标低于这个分数就当没找到。\n"
            "单个模型还能在自己的 manifest.json 里覆盖它。")
        self.cv_score.editingFinished.connect(self._on_cv_score_edited)
        cv_spec_row.addWidget(self.cv_score)
        cv_spec_row.addSpacing(12)
        cv_spec_row.addWidget(QLabel("模型目录"))
        self.cv_models_dir = QLineEdit()
        self.cv_models_dir.setPlaceholderText("默认 models（相对设备数据目录）")
        self.cv_models_dir.editingFinished.connect(self._on_cv_models_edited)
        cv_spec_row.addWidget(self.cv_models_dir, 1)
        self.cv_card.add_layout(cv_spec_row)

        # 随脚本分发模型文件：填了才会拷进 releases/<game>/<version>/models/
        publish_row = QHBoxLayout()
        publish_row.setSpacing(8)
        publish_row.addWidget(QLabel("随脚本分发"))
        self.cv_publish = QLineEdit()
        self.cv_publish.setPlaceholderText("模型文件路径，多个用 ; 分隔（留空 = 不发布）")
        self.cv_publish.setToolTip(
            "填了之后推送时会把这些文件拷到 models/ 并登记进 latest.json，\n"
            "exe 和 app 同步脚本时一并拉取。\n"
            "不含 manifest.json 时按文件名自动生成一份最小清单；\n"
            "要指定 input_size / labels / kind 就把自己的 manifest.json 一起填进来。")
        self.cv_publish.editingFinished.connect(self._on_cv_publish_edited)
        publish_row.addWidget(self.cv_publish, 1)
        self.btn_cv_publish = QPushButton("选择…")
        self.btn_cv_publish.setObjectName("Ghost")
        self.btn_cv_publish.clicked.connect(self._pick_cv_publish)
        publish_row.addWidget(self.btn_cv_publish)
        self.cv_card.add_layout(publish_row)

        self.cv_hint = QLabel("")
        self.cv_hint.setObjectName("Dim")
        self.cv_hint.setWordWrap(True)
        self.cv_card.add(self.cv_hint)
        self.cv_card.setVisible(False)
        left.addWidget(self.cv_card)

        # --- 执行速度（写进 flow.json 的顶层 speed 段）----------------------
        self.speed_card = Card("执行速度", "写进 flow.json 的 speed 段，exe 认")
        speed_row = QHBoxLayout()
        speed_row.setSpacing(8)
        self.speed_preset = SafeComboBox()
        for value in SpeedSetting.PRESETS:
            after, tries, missing = SpeedSetting.TABLE[value]
            self.speed_preset.addItem(
                f"{SpeedSetting.LABELS[value]}　等 {after}s / 重试 {tries} / 失败等 {missing}s",
                value)
        self.speed_preset.setToolTip(
            "整体节奏。标准档就是引擎原来的默认值，不写 speed 段也一样。\n\n"
            "⚠ 注意：这一项省的是「点完等多久」，不是整个流程。\n"
            "引擎实测过：8 步 65 秒的任务里 after_wait 累计只有约 4 秒（占 6%），\n"
            "真正的大头是 OCR 和失败重试。要快，先调上面的「检测精度」。")
        self.speed_preset.currentIndexChanged.connect(self._on_speed_changed)
        speed_row.addWidget(self.speed_preset, 1)
        self.speed_card.add_layout(speed_row)

        self.speed_hint = QLabel("")
        self.speed_hint.setObjectName("Dim")
        self.speed_hint.setWordWrap(True)
        self.speed_card.add(self.speed_hint)
        self.speed_card.setVisible(False)
        left.addWidget(self.speed_card)

        # --- 操作模式（写进 flow.json 的 input 段）------------------------
        self.input_card = Card("操作模式", "写进 flow.json 的 input 段，采集端照做")
        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.input_mode = SafeComboBox()
        for value in InputSetting.MODES:
            self.input_mode.addItem(InputSetting.LABELS[value], value)
        self.input_mode.setToolTip(
            "send：SendInput 真实鼠标，光标会动、要前台\n"
            "post：PostMessage 后台点击，不抢窗口、光标不动\n"
            "auto：先试后台，不行退回真实鼠标（默认）")
        self.input_mode.currentIndexChanged.connect(self._on_input_mode_changed)
        input_row.addWidget(self.input_mode, 1)
        self.input_card.add_layout(input_row)

        # Windows 采集器也会拉取热更脚本，锁鼠标选项跟随整张操作模式卡片。
        self.chk_lock_cursor = QCheckBox("采集期间锁定鼠标（仅 Windows 采集端）")
        self.chk_lock_cursor.setToolTip("将光标限制在游戏窗口内，采集结束后自动解除。手机端忽略此设置。")
        self.chk_lock_cursor.toggled.connect(self._on_input_edited)
        self.input_card.add(self.chk_lock_cursor)

        # --- Android 输入注入方式（写进 input.android）--------------------
        #
        # 和上面那个是**两套东西**：上面决定 exe 用 SendInput 还是 PostMessage，
        # 这里决定 app 用 input 命令还是直接写设备节点。共用一个 mode 会打架
        # （auto 两边都有但含义不同），所以分开放。
        android_row = QHBoxLayout()
        android_row.setSpacing(8)
        android_label = QLabel("手机端注入方式")
        android_row.addWidget(android_label)
        self.android_input_mode = SafeComboBox()
        for value in AndroidInputSetting.MODES:
            self.android_input_mode.addItem(AndroidInputSetting.LABELS[value], value)
        self.android_input_mode.setToolTip(
            "手机 app 上一次点击/滑动怎么送进游戏。\n\n"
            "shell：用系统自带的 input 命令，永远能用，每次起进程慢一点\n"
            "sendevent：直接写触摸设备 /dev/input/eventN，快，需要 root\n"
            "uinput：建虚拟触摸设备，最快，很多机器没有这个节点\n"
            "auto：依次试（默认）")
        self.android_input_mode.currentIndexChanged.connect(
            self._on_android_input_changed)
        android_row.addWidget(self.android_input_mode, 1)
        self.input_card.add_layout(android_row)

        self.android_input_hint = QLabel("")
        self.android_input_hint.setObjectName("Dim")
        self.android_input_hint.setWordWrap(True)
        self.input_card.add(self.android_input_hint)

        self.input_hint = QLabel("")
        self.input_hint.setObjectName("Dim")
        self.input_hint.setWordWrap(True)
        self.input_card.add(self.input_hint)
        self.input_card.setVisible(False)
        left.addWidget(self.input_card)

        option_card = Card("推送选项", "")
        self.chk_dry = QCheckBox("预演（只校验和导出，不真发心跳）")
        self.chk_keys = QCheckBox("同时把键位写进模拟器按键映射")
        self.chk_keys.setChecked(False)
        self.chk_open = QCheckBox("推送成功后打开发布目录")
        self.chk_open.setChecked(False)
        self.chk_open.setToolTip("会弹出资源管理器，容易被误认为\"只是打开了文件夹\"。\n"
                                 "默认关闭；要确认产物时再勾。")
        # 发布服务**不设自动开关**：只在「发布服务」卡片上手动启动/停止，
        # 开关状态跟着本软件走（关软件就停），不留孤儿进程占端口。
        self.chk_sync = QCheckBox("额外复制一份到 vmharvest 的 local/rules")
        self.chk_sync.setToolTip("默认关闭：本应用只写自己的 exports/ 目录。\n"
                                 "勾选后才会往 vmharvest 目录里写文件（不碰 vmfarm）")
        for box in (self.chk_dry, self.chk_keys, self.chk_open, self.chk_sync):
            option_card.add(box)
        left.addWidget(option_card)

        # 发布服务状态（只有 app 目标才显示）
        self.serve_card = Card("发布服务", "app 从这里拉 latest.json")
        serve_row = QHBoxLayout()
        serve_row.setSpacing(8)
        self.serve_pill = Pill("未启动", "#8B9AB5")
        serve_row.addWidget(self.serve_pill)
        serve_row.addStretch(1)
        self.btn_serve = QPushButton("启动服务")
        self.btn_serve.setObjectName("Ghost")
        self.btn_serve.clicked.connect(self.toggle_server)
        serve_row.addWidget(self.btn_serve)
        self.serve_card.add_layout(serve_row)
        self.serve_url = QLabel("")
        self.serve_url.setObjectName("Mono")
        self.serve_url.setWordWrap(True)
        self.serve_url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.serve_card.add(self.serve_url)
        self.serve_hint = QLabel("")
        self.serve_hint.setObjectName("Dim")
        self.serve_hint.setWordWrap(True)
        self.serve_card.add(self.serve_hint)
        # 手动控制的说明：服务跟着本应用走，关掉应用服务就没了
        self.serve_note = QLabel(
            "服务由上面的按钮手动启停，<b>关闭本应用就会停止</b>。"
            "关掉后采集端/app 会报「连接被拒绝」，下次用之前记得再点一次启动。")
        self.serve_note.setObjectName("Dim")
        self.serve_note.setWordWrap(True)
        self.serve_card.add(self.serve_note)
        self.serve_card.setVisible(False)
        left.addWidget(self.serve_card)


        version_card = Card("脚本热更版本", "推送时写入游戏的 latest.json")
        vform = QHBoxLayout()
        vform.setSpacing(8)
        self.f_version = QLineEdit()
        self.f_version.setPlaceholderText("留空自动生成 YYYY.MM.DD.N")
        self.f_notes = QLineEdit()
        self.f_notes.setPlaceholderText("本次改了什么（notes）")
        vform.addWidget(self.f_version, 1)
        vform.addWidget(self.f_notes, 2)
        version_card.add_layout(vform)
        self.version_hint = QLabel("")
        self.version_hint.setObjectName("Dim")
        version_card.add(self.version_hint)
        left.addWidget(version_card)

        self.validate_card = Card("校验结果", "有错误就不允许推送")
        self.issues_host = QWidget()
        self.issues_layout = QVBoxLayout(self.issues_host)
        self.issues_layout.setContentsMargins(0, 0, 0, 0)
        self.issues_layout.setSpacing(6)
        self.validate_card.add(self.issues_host)
        self.btn_revalidate = QPushButton("重新校验")
        self.btn_revalidate.setObjectName("Ghost")
        self.btn_revalidate.clicked.connect(self.refresh_validation)
        self.validate_card.add(self.btn_revalidate)
        left.addWidget(self.validate_card)
        left.addStretch(1)
        left_widget = QWidget()
        left_widget.setLayout(left)
        left_widget.setMinimumWidth(360)
        left_widget.setMaximumWidth(420)
        # 左列内容多（目标+选项+版本+校验），放进滚动区，窗口矮也不会被压扁
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left_scroll.setWidget(left_widget)
        left_scroll.setMinimumWidth(380)
        left_scroll.setMaximumWidth(440)
        body.addWidget(left_scroll)

        # 右列：日志 + 产物
        right = QVBoxLayout()
        right.setSpacing(14)
        run_card = Card("推送过程", "")
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.status_pill = Pill("待推送", "#8B9AB5")
        bar.addWidget(self.status_pill)
        bar.addStretch(1)
        self.btn_cancel = QPushButton("停止")
        self.btn_cancel.setObjectName("Danger")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel)
        bar.addWidget(self.btn_cancel)
        run_card.add_layout(bar)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        run_card.add(self.progress)
        self.log = LogView()
        self.log.setMinimumHeight(230)
        run_card.add(self.log, 1)
        right.addWidget(run_card, 3)

        files_card = Card("最近一次导出", "推出去的文件都在这")
        self.files_host = QWidget()
        self.files_layout = QVBoxLayout(self.files_host)
        self.files_layout.setContentsMargins(0, 0, 0, 0)
        self.files_layout.setSpacing(4)
        self.files_layout.addWidget(EmptyState("还没有推送过", "选好目标点「推送」"))
        files_card.add(self.files_host)
        btn_bar = QHBoxLayout()
        self.btn_open_dir = QPushButton("打开目录")
        self.btn_open_dir.setObjectName("Ghost")
        self.btn_open_dir.clicked.connect(self._open_dir)
        self.btn_save_zip = QPushButton("另存 zip")
        self.btn_save_zip.setObjectName("Ghost")
        self.btn_save_zip.clicked.connect(self._save_zip)
        btn_bar.addWidget(self.btn_open_dir)
        btn_bar.addWidget(self.btn_save_zip)
        btn_bar.addStretch(1)
        files_card.add_layout(btn_bar)
        right.addWidget(files_card, 2)
        body.addLayout(right, 1)
        outer.addLayout(body, 1)
        self._last_result = None

    # ------------------------------------------------------------------
    def bind(self, ws: Workspace | None, game: Game | None) -> None:
        self.ws = ws
        self.game = game
        self._rebuild_game_picker()
        self._rebuild_targets()
        self.refresh_validation()
        self._refresh_version_hint()
        self._refresh_server_card(probe=self.isVisible())
        self._refresh_ocr_card(); self._refresh_cv_card()
        self._refresh_input_card()
        self._refresh_speed_card()

    # ------------------------------------------------------------------
    # 推送哪个游戏
    # ------------------------------------------------------------------
    def _rebuild_game_picker(self) -> None:
        """填下拉框：所有游戏 + 标出当前是哪个。"""
        games = list(self.ws.games) if self.ws else []
        self._loading_games = True
        try:
            self.f_push_game.clear()
            for item in games:
                self.f_push_game.addItem(f"{item.name}（{item.key}）", item.id)
            index = next((i for i, item in enumerate(games)
                          if self.game is not None and item.id == self.game.id), -1)
            if index >= 0:
                self.f_push_game.setCurrentIndex(index)
            elif self.game is None:
                # 页面明确"没有当前游戏"（bind(ws, None)）时，**不许**顺手选中
                # 第一个——那会让「校验结果」「执行速度」这些卡又冒出某个
                # 游戏的内容，看起来像"没选游戏却还在报错"。
                self.f_push_game.setCurrentIndex(-1)
            self.f_push_game.setEnabled(bool(games))
        finally:
            self._loading_games = False
        self._refresh_push_game_hint()

    def _on_push_game_changed(self) -> None:
        if getattr(self, "_loading_games", False) or self.ws is None:
            return
        game_id = self.f_push_game.currentData()
        picked = next((g for g in self.ws.games if g.id == game_id), None)
        if picked is None:
            return
        self.game = picked
        self._refresh_push_game_hint()
        self.refresh_validation()
        self._refresh_version_hint()
        self._refresh_ocr_card(); self._refresh_cv_card()
        self._refresh_input_card()
        self._refresh_speed_card()

    def _refresh_push_game_hint(self) -> None:
        if self.game is None:
            self.push_game_hint.setText("还没有游戏，先去「游戏」页建一个")
            return
        other = ""
        if self.ws is not None and len(self.ws.games) > 1:
            other = f"（共 {len(self.ws.games)} 个游戏，只推这一个）"
        self.push_game_hint.setText(
            f"这次推的是「{self.game.name}」{other}；只是这次，不改顶部的当前游戏。")

    def _rebuild_targets(self) -> None:
        """每行固定高度，宽度跟随滚动区的可用空间。"""
        clear_layout(self.target_layout)
        self._target_cards.clear()
        targets = list(self.ws.targets) if self.ws else []
        if not targets:
            self.target_layout.addWidget(EmptyState("还没有推送目标", "点右上角「新目标」"))
            self.current_target = None
            return
        selected_id = self.current_target.id if self.current_target is not None else None
        self.current_target = next((t for t in targets if t.id == selected_id), targets[0])
        for target in targets:
            card = TargetCard(target, self.target_host)
            self.target_layout.addWidget(card)
            card.clicked.connect(self.select_target)
            card.editRequested.connect(self.edit_target)
            card.set_active(self.current_target is not None and target.id == self.current_target.id)
            self._target_cards.append(card)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._refresh_server_card()

    def select_target(self, ident: str) -> None:
        if self.ws is None:
            return
        targets = self.ws.targets
        self.current_target = next((t for t in targets if t.id == ident), targets[0] if targets else None)
        for card in self._target_cards:
            card.set_active(card.target is self.current_target)
        self._refresh_version_hint()
        self._refresh_server_card()
        self._refresh_ocr_card(); self._refresh_cv_card()
        self._refresh_speed_card()
        self._refresh_input_card()

    # ------------------------------------------------------------------
    # 发布服务（app 目标才有意义）
    # ------------------------------------------------------------------
    @property
    def channel(self):
        return "prod" if self.channel_box.isChecked() else "dev"

    @property
    def channel_label(self):
        return "生产" if self.channel_box.isChecked() else "开发"

    def _channel_changed(self):
        self._refresh_version_hint()
        self._refresh_server_card(probe=self.isVisible())

    def _server_port(self) -> int:
        target = self.current_target
        url = (target.publish_url if target is not None else "") or ""
        try:
            parts = urlsplit(url)
            if parts.port:
                return int(parts.port)
        except ValueError:
            pass
        return 19010

    def _release_root(self) -> Path:
        target = self.current_target
        if target is not None and target.release_dir:
            return Path(pub._expand(target.release_dir))
        root = Path(self.ws.settings.output_root if self.ws else "exports")
        if not root.is_absolute():
            root = Path.cwd() / root
        return root / "script-releases"

    def _run_job(self, key: str, work: Callable, finished: Callable) -> None:
        """后台只处理 I/O，由页面的计时器在 GUI 线程交付结果。"""
        if key not in self._jobs:
            self._jobs[key] = (self._io.submit(work), finished)
            self._job_timer.start()

    def _finish_jobs(self) -> None:
        for key, (future, finished) in list(self._jobs.items()):
            if not future.done():
                continue
            del self._jobs[key]
            try:
                result = future.result()
            except Exception as error:
                self.log.log(f"发布页操作失败：{error}", "error")
                self.notify.emit(str(error), "error")
                if key == f"serve:{self._server_port()}":
                    self._refresh_server_card()
            else:
                finished(result)
        if not self._jobs:
            self._job_timer.stop()

    def _refresh_server_card(self, *, probe: bool = True, warn_if_offline: bool = False) -> None:
        self._wanted_probe = None
        self._warn_if_offline = warn_if_offline
        target = self.current_target
        independent = target is not None and target.kind == "version_server"
        publishing = target is not None and target.kind in ("app", "desktop", "version_server")
        self.channel_panel.setVisible(publishing)
        self.channel_box.setEnabled(self.worker is None)
        self.btn_push.setText("推送到" + self.channel_label if publishing else "推送")
        self.chk_sync.setEnabled(not independent)
        self.chk_keys.setEnabled(not independent)
        # app 和桌面 exe（vmharvest-agent-pc）都走 latest.json 热更，
        # 两者都需要这个服务；只有调度器 / 模拟器键位用不上。
        needs_serve = target is not None and target.kind in ("app", "desktop")
        self.serve_card.setVisible(needs_serve)
        if not needs_serve:
            return
        port = self._server_port()
        running = self._servers.get(port)
        active = running is not None and running.running
        # 本进程没建 server，但端口上确实有个能应答的服务（--resume 恢复的、
        # 或另一个实例）——如实显示"运行中"，否则用户会一直去点启动，
        # 每次都撞上自己报 WinError 10048，看起来就是"点了没反应"。
        if f"serve:{port}" in self._jobs:
            self._set_server_status("操作中…")
        elif active:
            self._set_server_status("运行中")
        elif probe:
            self._wanted_probe = port
            self._set_server_status("检查中…")
            self._probe_server(port)
        else:
            self._set_server_status("未启动")
        url = (target.publish_url or f"http://<本机IP>:{port}").rstrip("/")
        url = url.removesuffix("/releases")
        self.serve_url.setText(f"{url}/releases/{self.channel}/latest.json")
        self.serve_hint.setText(
            "模拟器里填 http://10.0.2.2:%d；真机填 http://<本机内网IP>:%d" % (port, port))

    def _probe_server(self, port: int) -> None:
        def finished(external: str) -> None:
            wanted = self._wanted_probe
            if wanted == port:
                self._set_server_status("运行中（已有服务）" if external else "未启动")
                if self._warn_if_offline and not external:
                    self.log.log(
                        f"提示：发布服务没在运行。采集端拉不到新版本——"
                        f"点上方「启动服务」把 {port} 端口开起来。", "warn")
            elif wanted is not None:
                self._probe_server(wanted)

        probe = self._existing_server
        self._run_job("serve-status", lambda: probe(port), finished)

    def _set_server_status(self, status: str) -> None:
        self.serve_pill.setText(status)
        self.btn_serve.setEnabled(status != "操作中…")
        if status == "运行中":
            self.serve_pill.set_color("#22C55E")
            self.btn_serve.setText("停止服务")
            self.btn_serve.setObjectName("Danger")
        elif status == "运行中（已有服务）":
            self.serve_pill.set_color("#22C55E")
            self.btn_serve.setText("已在运行")
            self.btn_serve.setObjectName("Ghost")
        else:
            # 端口上可能还有别人的服务（上次没关干净的 http.server 之类）
            self.serve_pill.set_color("#8B9AB5")
            self.btn_serve.setText("请稍候" if status == "操作中…" else "启动服务")
            self.btn_serve.setObjectName("Primary")
        # 换 objectName 后要重新应用样式表，否则按钮不变色
        self.btn_serve.style().unpolish(self.btn_serve)
        self.btn_serve.style().polish(self.btn_serve)

    def _ensure_server(self, expect_version: str = "") -> tuple[bool, str]:
        """确保发布服务在跑，并确认端口上返回的就是 ``expect_version``。"""
        target = self.current_target
        if target is None or target.kind not in ("app", "desktop"):
            return True, ""
        port = self._server_port()
        ok, message = self._start_server(self._server_for_target(port), expect_version)
        self._refresh_server_card()
        return ok, message

    def _server_for_target(self, port: int) -> ReleaseServer:
        root = self._release_root()
        server = self._servers.get(port)
        if server is None:
            server = ReleaseServer(root, host="0.0.0.0", port=port)
            self._servers[port] = server
        else:
            server.release_dir = root
        server.channel = self.channel
        return server

    @staticmethod
    def _start_server(server: ReleaseServer, expect_version: str = "") -> tuple[bool, str]:
        if not server.start():
            # 端口被占：最常见的是上一次的应用实例或手动起的 http.server
            hint = (f"{server.error}\n"
                    f"端口 {server.port} 上的旧服务会继续返回**旧脚本**，手机/采集端就永远"
                    f"报「已是最新」。\n做法：关掉占用该端口的程序，或在目标里换个端口。")
            return False, hint
        ok, message = server.local_check(expect_version=expect_version)
        if not ok and "旧版本" in message:
            message += ("\n（该端口被别的进程占用，本应用的服务没能接管。"
                        "关掉它，或在目标里把端口改成别的。）")
        return ok, message

    def toggle_server(self) -> None:
        target = self.current_target
        if target is None or target.kind not in ("app", "desktop"):
            return
        port = self._server_port()
        key = f"serve:{port}"
        if key in self._jobs:
            return
        server = self._server_for_target(port)
        stopping = server.running
        probe = self._existing_server
        start = self._start_server

        def change_service() -> tuple[str, str, str]:
            if stopping:
                server.stop()
                return "未启动", f"发布服务已停止（端口 {port}）", "warn"
            existing = probe(port)
            if existing:
                return ("运行中（已有服务）", f"✓ 端口 {port} 上已经有一个发布服务在跑（{existing}），"
                        "不用再启动。要换端口请在目标里改。", "ok")
            ok, message = start(server)
            return ("运行中" if server.running else "未启动",
                    f"{'✓' if ok else '✗'} {message}", "ok" if ok else "error")

        def finished(result: tuple[str, str, str]) -> None:
            status, message, level = result
            self.log.log(message, level)
            current = self.current_target
            if current and current.kind in ("app", "desktop") and self._server_port() == port:
                self._set_server_status(status)

        self._run_job(key, change_service, finished)
        self._refresh_server_card(probe=False)

    @staticmethod
    def _existing_server(port: int) -> str:
        """端口上已有可用服务就返回说明串，否则空串。"""
        try:
            return ReleaseServer(None, port=port).probe_existing()
        except Exception:  # noqa: BLE001 - 探测失败就当没有
            return ""

    def shutdown_servers(self) -> None:
        for server in list(self._servers.values()):
            server.stop()
        self._servers.clear()

    # ------------------------------------------------------------------
    # OCR 模式（写进 flow.json，推给 exe / app）
    # ------------------------------------------------------------------
    # --- 操作模式（input 段）------------------------------------------
    def _refresh_input_card(self) -> None:
        """桌面、脚本热更和版本服务器共用游戏的 input 设置。"""
        target = self.current_target
        show = target is not None and target.kind in ("app", "desktop", "version_server")
        self.input_card.setVisible(show)
        if self.game is None or not show:
            return
        setting = self.game.input_mode or InputSetting()
        index = self.input_mode.findData(setting.mode)
        self.input_mode.blockSignals(True)
        self.input_mode.setCurrentIndex(max(0, index))
        self.input_mode.blockSignals(False)
        self.chk_lock_cursor.blockSignals(True)
        self.chk_lock_cursor.setChecked(bool(setting.lock_cursor))
        self.chk_lock_cursor.blockSignals(False)
        self.input_hint.setText(
            InputSetting.HINTS.get(setting.mode, "")
            + ("\n锁鼠标：采集期间光标被限制在游戏窗口内，结束自动解锁。"
               if setting.lock_cursor else ""))

        android = setting.android or AndroidInputSetting()
        _ai = self.android_input_mode
        _ai.blockSignals(True)
        _ai.setCurrentIndex(max(0, _ai.findData(android.mode)))
        _ai.blockSignals(False)
        self.android_input_hint.setText(AndroidInputSetting.HINTS.get(android.mode, ""))

    def _on_input_mode_changed(self, _index: int) -> None:
        if self.game is None:
            return
        mode = self.input_mode.currentData() or "auto"
        setting = self.game.input_mode or InputSetting()
        setting.mode = mode
        self.game.input_mode = setting
        self._refresh_input_card()
        self.changed.emit()
        self.notify.emit(
            f"操作模式已改为「{InputSetting.LABELS.get(mode, mode)}」，推送后生效", "ok")

    def _on_android_input_changed(self, _index: int) -> None:
        if self.game is None:
            return
        mode = self.android_input_mode.currentData() or "auto"
        setting = self.game.input_mode or InputSetting()
        setting.android = AndroidInputSetting(mode)
        self.game.input_mode = setting
        self._refresh_input_card()
        self.changed.emit()
        self.notify.emit(
            f"手机端注入方式已改为「{AndroidInputSetting.LABELS.get(mode, mode)}」，"
            "推送后生效", "ok")

    def _on_input_edited(self) -> None:
        if self.game is None:
            return
        setting = self.game.input_mode or InputSetting()
        setting.lock_cursor = bool(self.chk_lock_cursor.isChecked())
        self.game.input_mode = setting
        self._refresh_input_card()
        self.changed.emit()

    # ------------------------------------------------------------------
    # 图像模型（GEES）：和 OCR 一个套路
    # ------------------------------------------------------------------
    def _refresh_cv_card(self) -> None:
        """只有 app / desktop 目标才显示（它们会读 flow.json 的 cv 段）。"""
        target = self.current_target
        show = target is not None and target.kind in ("app", "desktop", "version_server")
        self.cv_card.setVisible(show)
        game = self._game_being_pushed()
        if game is None or not show:
            return
        setting = game.cv or ModelSetting()
        index = self.cv_mode.findData(setting.mode)
        self.cv_mode.blockSignals(True)
        self.cv_mode.setCurrentIndex(max(0, index))
        self.cv_mode.blockSignals(False)
        self.cv_url.setText(setting.remote_url)
        need_url = setting.mode in ("remote", "auto")
        self.cv_url.setEnabled(need_url)
        self.btn_cv_probe.setEnabled(need_url and "cv-health" not in self._jobs)
        self.cv_score.setText("" if setting.score_min == 0.25 else f"{setting.score_min:g}")
        self.cv_score.setPlaceholderText(f"0~1，默认 0.25（当前 {setting.score_min:g}）")
        self.cv_models_dir.setText("" if setting.models_dir == "models" else setting.models_dir)
        self.cv_models_dir.setPlaceholderText("默认 models（相对设备数据目录）")
        self.cv_publish.setText("; ".join(setting.publish_files))
        self._render_cv_hint(setting, game)

    def _render_cv_hint(self, setting: ModelSetting, game: Game) -> None:
        parts = [f"当前：<b>{ModelSetting.LABELS.get(setting.mode, setting.mode)}</b>"]
        if setting.mode == "off":
            parts.append("「图像匹配点击 / 判断」积木会直接失败"
                         "（vision_not_configured），其余积木不受影响。")
        elif setting.mode == "builtin":
            parts.append(f"用 <code>{setting.models_dir}/manifest.json</code> 里的本地 ONNX 模型，"
                         "不联网、不依赖端口。")
        elif setting.mode == "remote":
            parts.append(f"推送后 exe/app 会 POST 到 <code>{setting.remote_url}/detect</code>；"
                         "连不上就没有图像检测能力。")
        else:
            parts.append(f"先试本地 <code>{setting.models_dir}</code> 里的模型，"
                         f"失败再退 <code>{setting.remote_url}</code>——多台机器共用一份时最省事。")
        if setting.publish_files:
            parts.append(f"随脚本分发 <b>{len(setting.publish_files)}</b> 个模型文件，"
                         "推送时拷到 <code>models/</code> 并登记进 latest.json，"
                         "exe/app 同步脚本时一并拉取。")
        self.cv_hint.setText("<br>".join(parts))

    def _on_cv_mode_changed(self, _index: int) -> None:
        game = self._game_being_pushed()
        if game is None:
            return
        mode = self.cv_mode.currentData() or "off"
        setting = game.cv or ModelSetting()
        setting.mode = mode
        game.cv = setting
        self._refresh_cv_card()
        self.changed.emit()
        self.notify.emit(f"图像模型已改为「{ModelSetting.LABELS.get(mode, mode)}」，"
                         "推送后生效", "ok" if mode != "off" else "warn")

    def _on_cv_score_edited(self) -> None:
        game = self._game_being_pushed()
        if game is None:
            return
        text = self.cv_score.text().strip()
        setting = game.cv or ModelSetting()
        if not text:
            setting.score_min = 0.25
        else:
            try:
                value = float(text)
            except ValueError:
                self.notify.emit("置信度门槛要填 0~1 的小数", "warn")
                self._refresh_cv_card()
                return
            setting.score_min = min(1.0, max(0.0, value))
        game.cv = setting
        self._refresh_cv_card()
        self.changed.emit()

    def _on_cv_models_edited(self) -> None:
        game = self._game_being_pushed()
        if game is None:
            return
        setting = game.cv or ModelSetting()
        setting.models_dir = self.cv_models_dir.text().strip() or "models"
        game.cv = setting
        self._refresh_cv_card()
        self.changed.emit()

    def _on_cv_publish_edited(self) -> None:
        game = self._game_being_pushed()
        if game is None:
            return
        setting = game.cv or ModelSetting()
        raw = self.cv_publish.text().replace("；", ";")
        files = [part.strip() for part in raw.split(";") if part.strip()]
        setting.publish_files = files
        game.cv = setting
        self._refresh_cv_card()
        self.changed.emit()
        if files:
            self.notify.emit(f"推送时会随脚本分发 {len(files)} 个模型文件", "ok")

    def _pick_cv_publish(self) -> None:
        """选模型文件；多选，追加到已有列表后面（不覆盖，免得丢配置）。"""
        current = [p for p in self.cv_publish.text().replace("；", ";").split(";") if p.strip()]
        chosen, _ = QFileDialog.getOpenFileNames(
            self, "选择要随脚本分发的模型文件", "",
            "模型与清单 (*.onnx *.pt *.json);;所有文件 (*)")
        if not chosen:
            return
        merged = list(current)
        for path in chosen:
            if path not in merged:
                merged.append(path)
        self.cv_publish.setText("; ".join(p.strip() for p in merged))
        self._on_cv_publish_edited()

    def _on_cv_edited(self) -> None:
        game = self._game_being_pushed()
        if game is None:
            return
        setting = game.cv or ModelSetting()
        url = self.cv_url.text().strip().rstrip("/")
        if url and url != setting.remote_url:
            setting.remote_url = url
            # 填了地址却还是"关闭"，等于白配——顺手切到远程，和 OCR 那边一致
            if setting.mode == "off":
                setting.mode = "remote"
            game.cv = setting
            self._refresh_cv_card()
            self.changed.emit()
            self.notify.emit(f"远程图像服务地址已改为 {url}", "ok")

    def _probe_cv(self) -> None:
        self._probe_health("cv-health", "图像服务", self.cv_url, self.btn_cv_probe)

    def _refresh_ocr_card(self) -> None:
        target = self.current_target
        show = target is not None and target.kind in ("app", "desktop", "version_server")
        self.ocr_card.setVisible(show)
        if self.game is None or not show:
            return
        setting = self.game.ocr or OcrSetting()
        index = self.ocr_mode.findData(setting.mode)
        self.ocr_mode.blockSignals(True)
        self.ocr_mode.setCurrentIndex(max(0, index))
        self.ocr_mode.blockSignals(False)
        self.ocr_url.setText(setting.remote_url)
        need_url = setting.mode in ("remote", "auto")
        self.ocr_url.setEnabled(need_url)
        self.btn_ocr_probe.setEnabled(need_url and "ocr-health" not in self._jobs)
        # 检测精度：(limit, side) → 下拉项
        detect_key = "default"
        if setting.detect is not None:
            limit, side = setting.detect
            if limit == "max":
                detect_key = f"max{side}"
        detect_index = self.ocr_detect.findData(detect_key)
        if detect_index < 0:
            # 不是我们给的三个选项之一（手改过 flow.json）→ 也显示出来，
            # 不能悄悄当成"默认"
            self.ocr_detect.blockSignals(True)
            self.ocr_detect.addItem(
                f"自定义（{'长边' if setting.detect[0] == 'max' else '短边'} "
                f"{setting.detect[1]}）", detect_key)
            self.ocr_detect.blockSignals(False)
            detect_index = self.ocr_detect.count() - 1
        self.ocr_detect.blockSignals(True)
        self.ocr_detect.setCurrentIndex(max(0, detect_index))
        self.ocr_detect.blockSignals(False)
        self._render_ocr_hint(setting)

    def _on_ocr_detect_changed(self, _index: int) -> None:
        """检测精度改了：写进 ocr.detect。"""
        if self.game is None:
            return
        key = str(self.ocr_detect.currentData() or "default")
        setting = self.game.ocr or OcrSetting()
        if key == "default":
            setting.detect = None
        else:
            # max960 / max736 → ("max", 960/736)
            try:
                side = int(key[3:])
            except ValueError:
                setting.detect = None
            else:
                setting.detect = ("max", side)
        self.game.ocr = setting
        self._refresh_ocr_card(); self._refresh_cv_card()
        self.changed.emit()
        if setting.detect is None:
            self.notify.emit("OCR 检测精度：用默认值（识别最全，慢）", "info")
        else:
            self.notify.emit(
                f"OCR 检测精度：限制长边 {setting.detect[1]}，"
                "推送后生效（建议先跑一次测试流程确认识别正常）", "ok")

    def _on_speed_changed(self, _index: int) -> None:
        """速度档位改了：写进 speed 段。"""
        if self.game is None:
            return
        value = str(self.speed_preset.currentData() or "normal")
        setting = self.game.speed or SpeedSetting()
        setting.preset = value
        self.game.speed = setting
        self._refresh_speed_card()
        self.changed.emit()
        after, tries, missing = setting.resolved()
        self.notify.emit(
            f"执行速度：「{SpeedSetting.LABELS.get(value, value)}」"
            f"（等 {after}s / 重试 {tries} / 失败等 {missing}s），推送后生效", "ok")

    def _refresh_speed_card(self) -> None:
        """执行速度卡片：**只要选了游戏就显示**，与目标是哪种无关。

        以前这里写的是 ``target.kind == "desktop"``，于是：

        * 页面默认选中的是目标列表里的**第一个**，如果它是调度器/模拟器键位，
          这张卡片一进页面就是隐藏的——用户只能说"执行速度卡片没有了"；
        * 换个目标就整张卡消失，没有任何地方说明它去哪了。

        但速度是**脚本本身**的属性（写进 flow.json 的 speed 段），
        不该因为换个推送目标就藏起来。目标用不上时在卡片里说明
        "推给桌面 exe 才生效"，比把卡片藏掉清楚得多。
        """
        # 以"页面正在编辑的那个游戏"为准：没有游戏时（bind(ws, None)）必须藏，
        # 不能因为 self.game 上还挂着上一次的引用就显示出来。
        game = self._game_being_pushed()
        show = game is not None
        self.speed_card.setVisible(show)
        if not show:
            return
        target = self.current_target
        target_uses = target is not None and target.kind in ("desktop", "version_server")
        setting = game.speed or SpeedSetting()
        index = self.speed_preset.findData(setting.preset)
        self.speed_preset.blockSignals(True)
        self.speed_preset.setCurrentIndex(max(0, index))
        self.speed_preset.blockSignals(False)
        after, tries, missing = setting.resolved()
        parts = [f"当前实际生效：等 <b>{after}s</b> · 重试 <b>{tries}</b> 次 · "
                 f"找不到时每次等 <b>{missing}s</b>"]
        if setting.is_default():
            parts.append("（标准档 = 引擎默认，<b>不会写进 flow.json</b>，"
                         "和以前完全一样）")
        overrides = []
        if setting.after_wait is not None:
            overrides.append(f"等 {setting.after_wait}s")
        if setting.retries is not None:
            overrides.append(f"重试 {setting.retries} 次")
        if setting.missing_wait is not None:
            overrides.append(f"失败等 {setting.missing_wait}s")
        if overrides:
            parts.append("逐项覆盖：" + "、".join(overrides))
        if not target_uses:
            parts.append(
                "<b>这一项只有桌面 exe 会读</b>：现在选的是"
                f"「{target.name if target else '未选目标'}」，推送时这段不会生效，"
                "但设置会存下来，换成桌面 exe 目标再推就带上了。")
        self.speed_hint.setText("<br>".join(parts))

    def _render_ocr_hint(self, setting: OcrSetting) -> None:
        parts = [f"当前：<b>{OcrSetting.LABELS.get(setting.mode, setting.mode)}</b>"]
        if setting.mode == "auto":
            parts.append(f"先试 <code>{setting.remote_url}</code>，连不上就自动退回内置引擎——"
                         "最省心，推荐。")
        elif setting.mode == "builtin":
            parts.append("不联网、不依赖 8000 端口；模型随 exe/app 一起分发。")
        elif setting.mode == "remote":
            parts.append(f"推送后 exe/app 会调 <code>{setting.remote_url}</code>；"
                         "该地址必须对<b>设备本身</b>可达（模拟器里 127.0.0.1 指模拟器自己）。")
        else:
            parts.append("靠文字判定「到没到那一页 / 关哪个弹窗」的步骤会失效，不建议。")
        self.ocr_hint.setText("<br>".join(parts))

    def _on_ocr_mode_changed(self, _index: int) -> None:
        if self.game is None:
            return
        mode = self.ocr_mode.currentData() or "remote"
        setting = self.game.ocr or OcrSetting()
        setting.mode = mode
        self.game.ocr = setting
        self._refresh_ocr_card(); self._refresh_cv_card()
        self.changed.emit()
        self.notify.emit(f"OCR 模式已改为「{OcrSetting.LABELS.get(mode, mode)}」，"
                         "推送后生效", "ok")

    def _on_ocr_edited(self) -> None:
        if self.game is None:
            return
        setting = self.game.ocr or OcrSetting()
        url = self.ocr_url.text().strip().rstrip("/")
        if url and url != setting.remote_url:
            setting.remote_url = url
            setting.mode = "remote"
            self.game.ocr = setting
            self._refresh_ocr_card(); self._refresh_cv_card()
            self.changed.emit()
            self.notify.emit(f"远程 OCR 地址已改为 {url}", "ok")

    def _probe_ocr(self) -> None:
        self._probe_health("ocr-health", "OCR", self.ocr_url, self.btn_ocr_probe)

    def _probe_health(self, key: str, name: str, field: QLineEdit, button: QPushButton) -> None:
        url = field.text().strip().rstrip("/")
        if not url:
            self.notify.emit(f"先填远程{name}地址", "warn")
            return
        if key in self._jobs:
            return
        button.setEnabled(False)
        button.setText("检测中…")

        def check() -> tuple[str, str, str]:
            try:
                with urlrequest.urlopen(f"{url}/health", timeout=5) as response:
                    body = response.read(8192).decode("utf-8", "replace")
                    return (f"远程{name}可达（状态码 {response.status}）",
                            f"✓ {name}健康检查：{url}/health → {body[:120]}", "ok")
            except urlerror.HTTPError as error:
                message = f"{name} {url} 返回状态码 {error.code}"
                return message, message, "error" if key == "ocr-health" else "warn"
            except Exception as error:
                message = f"连不上{name} {url}：{error}"
                return message, message, "error"

        def finished(result: tuple[str, str, str]) -> None:
            message, detail, level = result
            self.log.log(detail, level)
            button.setText("测远程")
            button.setEnabled(field.isEnabled())
            if field.text().strip().rstrip("/") == url:
                self.notify.emit(message, level)

        self._run_job(key, check, finished)

    def _refresh_version_hint(self) -> None:
        """提示下一个自动版本号。"""
        try:
            target = self.current_target
            if target is not None and target.kind == "version_server" and not target.release_dir.strip():
                self.version_hint.setText("请先选择独立版本服务器的数据目录")
                return
            root = self._release_root()
            game = self._game_being_pushed()
            if target and target.kind in ("app", "desktop", "version_server"):
                root = pub.channel_dir(root, self.channel)
                if game:
                    root = root / game.key
            current = pub.read_latest_version(root)
            nxt = pub.next_version(current)
            self.version_hint.setText(
                f"当前已发布：{current or '（无）'}　→　这次将发布：{nxt}"
                f"　目录：{root}")
        except Exception as error:  # noqa: BLE001
            self.version_hint.setText(f"（无法读取发布目录：{error}）")

    # ------------------------------------------------------------------
    def _game_being_pushed(self) -> Game | None:
        """当前要推的游戏：以顶部下拉为准，其次 ``self.game``。

        为什么不能只用 ``self.game``：主窗口在"流程改了 / 积木改了 / 键位
        改了"这些时机直接调 ``refresh_validation()``，**不会先更新
        ``self.game``**。于是校验结果会停在上一个游戏上——改 A 游戏，
        面板里显示的却是 B 的问题。下拉框是用户在页面上看得见的那个
        "我要推这个"，以它为准才不会错位。
        """
        if self.ws is not None:
            game_id = self.f_push_game.currentData() if hasattr(self, "f_push_game") else None
            if game_id:
                picked = next((g for g in self.ws.games if g.id == game_id), None)
                if picked is not None:
                    # 顺手把 self.game 对齐，避免后面别处再用到过期引用
                    self.game = picked
                    return picked
            elif self.ws.games and not any(g.id == game_id for g in self.ws.games):
                # 下拉框里没有游戏（bind(ws, None)）：这里必须返回 None，
                # 不能退回 self.game——它可能还挂着上一个游戏的引用，
                # 结果就是"没有游戏时校验面板还在报某个游戏的错"。
                return None
        return self.game

    def refresh_validation(self) -> None:
        """校验结果：**只显示当前选中游戏的问题**。

        以前这里是 ``self.game.validate()``，但有 5 个地方（流程改了、积木
        改了、键位改了…）直接调它，那些地方**不会**先更新 ``self.game``——
        于是改 A 游戏的时候，显示的是 B 游戏的问题。用户的原话：
        "检测结果应该是每个游戏对应的"。

        现在按页面顶部「推送哪个游戏」下拉里的 id 现取游戏，而不是用
        可能过期的 ``self.game``；两处都拿不到才退回 ``self.game``。
        """
        clear_layout(self.issues_layout)
        game = self._game_being_pushed()
        if game is None:
            self.issues_layout.addWidget(QLabel("未选择游戏"))
            self.btn_push.setEnabled(False)
            return
        issues: list[Issue] = pub.game_for_release(game).validate()
        errors = [i for i in issues if i.level == "error"]
        warnings = [i for i in issues if i.level == "warn"]
        head = QHBoxLayout()
        # 写上是哪个游戏：同机多个游戏时，不看名字分不清这批问题是谁的
        who = QLabel(game.name or game.key)
        who.setObjectName("Muted")
        head.addWidget(who)
        head.addWidget(Pill(f"{len(errors)} 错误", "#EF4444" if errors else "#22C55E"))
        head.addWidget(Pill(f"{len(warnings)} 提示", "#F59E0B" if warnings else "#8B9AB5"))
        head.addStretch(1)
        holder = QWidget()
        holder.setLayout(head)
        self.issues_layout.addWidget(holder)
        if not issues:
            ok = QLabel("✓ 配置完整，可以推送")
            ok.setStyleSheet("color:#22C55E;")
            self.issues_layout.addWidget(ok)
        for issue in issues[:12]:
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            color = "#EF4444" if issue.level == "error" else "#F59E0B"
            dot = QLabel("●")
            dot.setStyleSheet(f"color:{color}; font-size:10px;")
            line.addWidget(dot)
            text = QLabel(f"{issue.where}：{issue.message}")
            text.setWordWrap(True)
            text.setStyleSheet(f"color:{color};")
            line.addWidget(text, 1)
            self.issues_layout.addWidget(row)
            if issue.hint:
                hint = QLabel(f"    {issue.hint}")
                hint.setObjectName("Dim")
                hint.setWordWrap(True)
                self.issues_layout.addWidget(hint)
        if len(issues) > 12:
            more = QLabel(f"… 还有 {len(issues) - 12} 条")
            more.setObjectName("Dim")
            self.issues_layout.addWidget(more)
        self.btn_push.setEnabled(not errors and self.current_target is not None and self.worker is None)

    # ------------------------------------------------------------------
    def start_push(self) -> None:
        if self.ws is None or self.game is None or self.current_target is None:
            return
        if self.worker is not None and self.worker.isRunning():
            return
        target = self.current_target
        token = self._tokens.get(target.id, "")
        if target.kind == "dispatcher" and not self.chk_dry.isChecked() and len(token) < 16:
            code = self._ask_token(target)
            if code is None:
                return
            token = code
        self.log.log(f"——— 推送 {time.strftime('%H:%M:%S')} ———", "dim")
        self.progress.setVisible(True)
        self.btn_push.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.status_pill.setText("推送中")
        self.status_pill.set_color("#7B61FF")
        channel = self.channel
        if target.kind in ("app", "desktop", "version_server"):
            self.log.log(f"发布环境 {self.channel_label} · /releases/{channel}", "info")
        self.channel_box.setEnabled(False)
        self.worker = PushWorker(self.ws, self.game, target, token,
                                 self.chk_dry.isChecked(), self.chk_keys.isChecked(),
                                 self.chk_sync.isChecked(),
                                 notes=self.f_notes.text().strip(),
                                 version=self.f_version.text().strip(), channel=channel)
        self.worker.progress.connect(self._on_progress)
        self.worker.finished_all.connect(self._on_finished)
        self.worker.start()

    def _ask_token(self, target: Target) -> str | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("设备令牌")
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 16)
        tip = QLabel(f"设备「{target.device_id or '（未填编号）'}」的令牌\n"
                     "在调度控制台「云手机配置」登记后生成，用于心跳鉴权")
        tip.setWordWrap(True)
        tip.setObjectName("Muted")
        layout.addWidget(tip)
        field = QLineEdit()
        field.setPlaceholderText("粘贴设备令牌（≥16 位）")
        field.setEchoMode(QLineEdit.Password)
        layout.addWidget(field)
        show = QCheckBox("显示令牌")
        show.toggled.connect(lambda checked: field.setEchoMode(
            QLineEdit.Normal if checked else QLineEdit.Password))
        layout.addWidget(show)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("使用")
        buttons.button(QDialogButtonBox.Cancel).setText("跳过")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.Accepted:
            return None
        value = field.text().strip()
        if value:
            self._tokens[target.id] = value
        return value

    def _on_progress(self, message: str, level: str) -> None:
        self.log.log(message, level)

    def _on_finished(self, ok: bool, result) -> None:
        self.progress.setVisible(False)
        self.btn_cancel.setEnabled(False)
        self.status_pill.setText("推送成功" if ok else "推送失败")
        self.status_pill.set_color("#22C55E" if ok else "#EF4444")
        worker = self.worker
        self.worker = None
        self.refresh_validation()
        same_target = worker is not None and self.current_target is worker.target
        same_game = worker is not None and self.game is worker.game
        self._last_result = result
        if result is not None and getattr(result, "directory", None):
            self._render_files(result)
            if self.chk_open.isChecked() and ok:
                self._open_dir()
        if ok and result is not None and getattr(result, "version", ""):
            if same_target and same_game:
                if self.f_version.text().strip() == worker.version:
                    self.f_version.clear()
                if self.f_notes.text().strip() == worker.notes:
                    self.f_notes.clear()
            self._refresh_version_hint()
        # 推送只负责生成文件，**不自动启停服务**——服务完全由「发布服务」卡片上的
        # 按钮手动控制。推完如果服务没在跑，就提醒一句，别擅自起进程。
        self._refresh_server_card(warn_if_offline=ok and same_target)

    def _render_files(self, result) -> None:
        clear_layout(self.files_layout)
        directory: Path = result.directory
        try:
            names = sorted(p.name for p in directory.iterdir() if p.is_file())
        except OSError:
            names = []
        head = QLabel(str(directory))
        head.setObjectName("Mono")
        head.setWordWrap(True)
        self.files_layout.addWidget(head)
        for name in names:
            size = (directory / name).stat().st_size
            row = QLabel(f"{name}    {size / 1024:.1f} KB")
            row.setObjectName("Muted")
            self.files_layout.addWidget(row)
        if result.zip_bytes:
            row = QLabel(f"（打包 zip  {len(result.zip_bytes) / 1024:.1f} KB）")
            row.setObjectName("Dim")
            self.files_layout.addWidget(row)

    def _open_dir(self) -> None:
        if not self._last_result or not getattr(self._last_result, "directory", None):
            return
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_result.directory)))

    def _save_zip(self) -> None:
        if not self._last_result or not getattr(self._last_result, "zip_bytes", b""):
            QMessageBox.information(self, "还没有产物", "先成功推送一次")
            return
        name = f"{self.game.key if self.game else 'package'}.zip"
        path, _ = QFileDialog.getSaveFileName(self, "另存配置包", name, "ZIP (*.zip)")
        if not path:
            return
        try:
            Path(path).write_bytes(self._last_result.zip_bytes)
        except OSError as error:
            QMessageBox.warning(self, "保存失败", str(error))
            return
        QMessageBox.information(self, "已保存", path)

    def _cancel(self) -> None:
        # QThread 跑到一半不好强杀，标记它不再接收结果；真实推送步骤都是短的
        self.btn_cancel.setEnabled(False)
        self.log.log("已请求停止（当前步骤结束后不再继续）", "warn")

    def shutdown(self, wait_ms: int = 5000) -> None:
        """关窗前调用：停线程 + 停发布服务，避免对象被销毁时还占着端口。"""
        worker = self.worker
        if worker is not None and worker.isRunning():
            worker.wait(wait_ms)
        self.worker = None
        self._job_timer.stop()
        self._io.shutdown(wait=False, cancel_futures=True)
        # 已开始的启停动作须在关端口前结束。只读的状态和健康检查可自行退出。
        for key, (future, _finished) in self._jobs.items():
            if key.startswith("serve:") and future.running():
                wait([future])
        self._jobs.clear()
        self.shutdown_servers()

    # ------------------------------------------------------------------
    def add_target(self) -> None:
        dialog = TargetDialog(parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        target = dialog.result_target()
        if self.ws is None:
            return
        self.ws.targets.append(target)
        code = dialog.token()
        if code:
            self._tokens[target.id] = code
        self.current_target = target
        self._rebuild_targets()
        self._refresh_version_hint()
        self.refresh_validation()
        self._refresh_ocr_card(); self._refresh_cv_card()
        self._refresh_input_card()
        self._refresh_speed_card()
        self._refresh_server_card()
        self.changed.emit()

    def edit_target(self, ident: str) -> None:
        if self.ws is None:
            return
        target = next((t for t in self.ws.targets if t.id == ident), None)
        if target is None:
            return
        dialog = TargetDialog(target, parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        dialog.result_target()
        code = dialog.token()
        if code:
            self._tokens[target.id] = code
        self._rebuild_targets()
        self._refresh_version_hint()
        self.refresh_validation()
        # 目标类型可能被改了（比如从调度器改成桌面 exe）→ 各张卡的显隐要跟着重算
        self._refresh_ocr_card(); self._refresh_cv_card()
        self._refresh_input_card()
        self._refresh_speed_card()
        self._refresh_server_card()
        self.changed.emit()
