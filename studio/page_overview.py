"""页面 1：总览。一眼看到当前游戏、环境是否就绪、下一步该做什么。"""

from __future__ import annotations

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)
from . import publish as pub
from .model import Game, Workspace
from .themes import icon
from .widgets import (Card, clear_layout, Dot, PageHeader, Pill, Separator,
                      StatTile, hbox)


def _ocr_detail(body: str) -> str:
    """把 OCR 服务的 ``/health`` 响应压成一句人话。

    以前直接把原始响应截 110 个字塞进界面，于是环境状态里常年挂着一串
    ``{"status":"ok","error":null,"models":{...}}``——用户看到的是 JSON，
    不是"这服务到底行不行"。

    认得出就报可用部分的摘要；认不出就什么都不显示（状态行已经写了
    "在线"，再糊一串原文只是噪音）。
    """
    import json

    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""

    parts: list[str] = []
    status = data.get("status")
    if isinstance(status, str) and status.lower() in {"ok", "healthy", "up"}:
        parts.append("正常")
    error = data.get("error")
    if error:
        parts.append(f"有报错：{str(error)[:40]}")

    models = data.get("models")
    if isinstance(models, dict):
        ready = [name for name, ok in models.items() if ok]
        total = len(models)
        if total:
            parts.append(f"{len(ready)}/{total} 个模型就绪")
    elif isinstance(models, list):
        parts.append(f"{len(models)} 个模型")

    version = data.get("version")
    if isinstance(version, str) and version:
        parts.append(f"v{version}")
    return " · ".join(parts)


class EnvWorker(QThread):
    """后台探测环境（adb / OCR / 调度器），不卡界面。"""

    done = Signal(dict)
    def __init__(self, ws: Workspace, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ws = ws

    def run(self) -> None:
        result: dict[str, dict] = {}
        try:
            self._run(result)
        except Exception as error:  # noqa: BLE001  探测失败不能崩线程
            result.setdefault("adb", {"ok": False, "message": "探测异常",
                                      "detail": str(error)[:110], "rows": []})
        self.done.emit(result)

    def _run(self, result: dict[str, dict]) -> None:
        adb = self.ws.settings.adb_path or "adb"
        ok, message, rows = pub.list_adb_devices(adb)
        result["adb"] = {"ok": ok, "message": message if ok else message,
                         "detail": ", ".join(r["serial"] for r in rows) or "没有设备",
                         "rows": rows}
        from urllib import request as urlrequest
        from urllib import error as urlerror
        url = (self.ws.settings.ocr_url or "").rstrip("/")
        if url:
            try:
                with urlrequest.urlopen(f"{url}/health", timeout=4) as resp:
                    body = resp.read(4096).decode("utf-8", "replace")
                result["ocr"] = {"ok": True, "message": "在线",
                                 "detail": _ocr_detail(body)}
            except (urlerror.URLError, OSError, TimeoutError) as error:
                result["ocr"] = {"ok": False, "message": "连不上", "detail": str(error)[:110]}
        else:
            result["ocr"] = {"ok": False, "message": "未配置", "detail": ""}
        base = (self.ws.settings.dispatcher_url or "").rstrip("/")
        if base:
            try:
                with urlrequest.urlopen(f"{base}/dashboard/", timeout=4) as resp:
                    result["dispatcher"] = {"ok": resp.status == 200, "message": "在线",
                                            "detail": "控制台可访问"}
            except urlerror.HTTPError as error:
                # 404 也说明服务在：只是没有 /dashboard 这个页面。
                result["dispatcher"] = {"ok": True, "message": "在线",
                                        "detail": f"服务有响应（状态码 {error.code}）"}
            except (urlerror.URLError, OSError, TimeoutError) as error:
                result["dispatcher"] = {"ok": False, "message": "连不上", "detail": str(error)[:110]}
        else:
            result["dispatcher"] = {"ok": False, "message": "未配置", "detail": ""}


class EnvRow(QFrame):
    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(48)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(10)
        self.dot = Dot("#5D6B85", 9)
        layout.addWidget(self.dot)
        name = QLabel(title)
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        name.setFont(font)
        layout.addWidget(name)
        layout.addStretch(1)
        self.state = QLabel("检查中…")
        self.state.setObjectName("Muted")
        layout.addWidget(self.state)
        self.detail = QLabel("")
        self.detail.setObjectName("Dim")
        layout.addWidget(self.detail)

    def set(self, ok: bool, state: str, detail: str) -> None:
        self.dot.set_color("#22C55E" if ok else "#EF4444")
        self.state.setText(state)
        color = "#22C55E" if ok else "#EF4444"
        self.state.setStyleSheet(f"color:{color};")
        self.detail.setText(detail)


class FlowRow(QFrame):
    """流程一览里的一行：外层布局 + 内层自绘卡片（两层，避免宽度互相撑开）。"""

    def __init__(self, label: str, count: str, state: str, color: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = _FlowCard(label, count, state, color, self)
        outer.addWidget(card)


class _FlowCard(QFrame):
    """自绘底色的一行（子控件逐个涂背景会出灰块，所以自己画）。"""

    def __init__(self, label: str, count: str, state: str, color: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self.setFixedHeight(42)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 4, 10, 4)
        layout.setSpacing(10)
        name = QLabel(label)
        name.setMinimumWidth(0)
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        font = QFont()
        font.setPixelSize(13)
        font.setBold(True)
        name.setFont(font)
        name.setToolTip(label)
        layout.addWidget(name, 1)
        info = QLabel(count)
        info.setObjectName("Dim")
        info.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        layout.addWidget(info)
        pill = Pill(state, color)
        pill.setFixedWidth(52)
        layout.addWidget(pill)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        painter.setBrush(QColor(255, 255, 255, 10))
        painter.setPen(QColor(255, 255, 255, 22))
        painter.drawRoundedRect(rect, 9, 9)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawRoundedRect(1, 9, 3, self.height() - 20, 1.5, 1.5)
        painter.end()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        painter.setBrush(QColor(255, 255, 255, 10))
        painter.setPen(QColor(255, 255, 255, 22))
        painter.drawRoundedRect(rect, 9, 9)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawRoundedRect(1, 9, 3, self.height() - 20, 1.5, 1.5)
        painter.end()


class HeroCard(QFrame):
    """顶部大卡：当前游戏 + 流程 + 一键推送。"""

    pushRequested = Signal()
    flowsRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(20)
        self.badge = QLabel("🎮")
        self.badge.setFixedSize(72, 72)
        self.badge.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.badge)
        column = QVBoxLayout()
        column.setSpacing(6)
        self.title = QLabel("还没有游戏")
        font = QFont()
        font.setPixelSize(22)
        font.setBold(True)
        self.title.setFont(font)
        column.addWidget(self.title)
        self.subtitle = QLabel("")
        self.subtitle.setObjectName("Muted")
        column.addWidget(self.subtitle)
        pills = QHBoxLayout()
        pills.setSpacing(8)
        self.pill_flow = Pill("", "#7B61FF")
        self.pill_steps = Pill("", "#22D3EE")
        self.pill_shots = Pill("", "#22C55E")
        for pill in (self.pill_flow, self.pill_steps, self.pill_shots):
            pills.addWidget(pill)
        pills.addStretch(1)
        column.addLayout(pills)
        layout.addLayout(column, 1)
        buttons = QVBoxLayout()
        buttons.setSpacing(8)
        self.btn_push = QPushButton("推送到设备")
        self.btn_push.setObjectName("Primary")
        self.btn_push.setCursor(Qt.PointingHandCursor)
        self.btn_push.setMinimumHeight(38)
        self.btn_push.clicked.connect(self.pushRequested.emit)
        self.btn_flow = QPushButton("编辑流程")
        self.btn_flow.setObjectName("Ghost")
        self.btn_flow.setCursor(Qt.PointingHandCursor)
        self.btn_flow.setMinimumHeight(32)
        self.btn_flow.clicked.connect(self.flowsRequested.emit)
        buttons.addWidget(self.btn_push)
        buttons.addWidget(self.btn_flow)
        layout.addLayout(buttons)

    def update_game(self, game: Game | None) -> None:
        if game is None:
            self.title.setText("还没有游戏")
            self.subtitle.setText("去「游戏」页创建第一个游戏")
            self.badge.setText("🎮")
            return
        color = QColor(game.accent)
        self.badge.setStyleSheet(
            f"background: rgba({color.red()},{color.green()},{color.blue()},0.20);"
            f"border: 1px solid rgba({color.red()},{color.green()},{color.blue()},0.6);"
            "border-radius: 18px; font-size: 32px;")
        self.badge.setText(game.icon)
        self.title.setText(game.name)
        self.subtitle.setText(f"{game.package} · {game.width}×{game.height} · "
                              f"{len(game.blocks)} 块积木 / {len(game.flows)} 个流程")
        flow = game.active()
        if flow is not None:
            self.pill_flow.setText(f"默认流程 {flow.label}")
            if flow.python_source is not None:
                self.pill_steps.setText("Python 脚本")
                self.pill_shots.setText("产出由脚本决定")
                self.pill_shots.set_color("#22C55E")
                return
            self.pill_steps.setText(f"{len(game.expanded_steps())} 步")
            shots = game.shots_of_flow(flow)
            self.pill_shots.setText(f"{len(shots)} 张业务图")
            self.pill_shots.set_color("#22C55E" if shots else "#F59E0B")
        else:
            self.pill_flow.setText("没有流程")
            self.pill_steps.setText("0 步")
            self.pill_shots.setText("0 张业务图")


class FeatureCard(QFrame):
    """「能做什么」卡片。"""

    clicked = Signal()

    def __init__(self, glyph: str, title: str, desc: str, color: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._color = color
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(112)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        badge = QLabel()
        badge.setPixmap(icon(glyph, color, 20).pixmap(20, 20))
        badge.setFixedSize(34, 34)
        badge.setAlignment(Qt.AlignCenter)
        c = QColor(color)
        badge.setStyleSheet(f"background: rgba({c.red()},{c.green()},{c.blue()},0.16);"
                            "border-radius: 10px;")
        head.addWidget(badge)
        name = QLabel(title)
        font = QFont()
        font.setPixelSize(14)
        font.setBold(True)
        name.setFont(font)
        head.addWidget(name)
        head.addStretch(1)
        layout.addLayout(head)
        text = QLabel(desc)
        text.setObjectName("Muted")
        text.setWordWrap(True)
        layout.addWidget(text)
        layout.addStretch(1)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clicked.emit()


class OverviewPage(QWidget):
    goto = Signal(str)
    pushRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ws: Workspace | None = None
        self.game: Game | None = None
        self.worker: EnvWorker | None = None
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

        header = PageHeader("总览", "配好一处，推到各处：桌面 exe、调度器、模拟器键位、手机 app")
        btn_env = QPushButton("重新检测环境")
        btn_env.setObjectName("Ghost")
        btn_env.clicked.connect(self.probe_env)
        header.add(btn_env)
        layout.addWidget(header)

        self.hero = HeroCard()
        self.hero.pushRequested.connect(self.pushRequested.emit)
        self.hero.flowsRequested.connect(lambda: self.goto.emit("flows"))
        layout.addWidget(self.hero)

        stats = QHBoxLayout()
        stats.setSpacing(14)
        self.tile_games = StatTile("游戏", "0", "每个游戏一份配置", "#7B61FF")
        self.tile_devices = StatTile("在线设备", "0", "已连接的安卓设备", "#22C55E")
        self.tile_blocks = StatTile("积木", "0", "可复用的动作组", "#22D3EE")
        self.tile_flows = StatTile("流程", "0", "积木的有序组合", "#F59E0B")
        for tile in (self.tile_games, self.tile_devices, self.tile_blocks, self.tile_flows):
            stats.addWidget(tile, 1)
        layout.addLayout(stats)

        middle = QHBoxLayout()
        middle.setSpacing(14)

        env_card = Card("环境状态", "推送前先看这里")
        self.env_rows = {}
        for key, title in (("adb", "安卓连接"), ("ocr", "文字识别服务"),
                           ("dispatcher", "调度器")):
            row = EnvRow(title)
            self.env_rows[key] = row
            env_card.add(row)
        env_card.setMinimumWidth(440)
        middle.addWidget(env_card, 5, Qt.AlignTop)

        flow_card = Card("流程一览", "点流程可以直接去编辑")
        self.flows_host = QWidget()
        self.flows_layout = QVBoxLayout(self.flows_host)
        self.flows_layout.setContentsMargins(0, 0, 0, 0)
        self.flows_layout.setSpacing(6)
        flow_card.add(self.flows_host)
        flow_card.setMinimumWidth(420)
        middle.addWidget(flow_card, 4, Qt.AlignTop)
        layout.addLayout(middle)

        features = QHBoxLayout()
        features.setSpacing(14)
        cards = [
            ("flow", "拖拽排流程", "积木拖进流程，上下拖动换顺序", "#7B61FF"),
            ("keys", "按键映射", "B=背包、V=镶嵌，按一下就能抓键", "#22C55E"),
            ("publish", "一键推送", "校验通过才下发，坏配置不出门", "#22D3EE"),
            ("games", "多游戏配置", "换游戏只换按键表，流程不动", "#F59E0B"),
        ]
        for key, title, desc, color in cards:
            card = FeatureCard({"flow": "flow", "keys": "keyboard",
                                "publish": "rocket", "games": "games"}[key], title, desc, color)
            card.clicked.connect(lambda k=key: self.goto.emit(k))
            features.addWidget(card, 1)
        layout.addLayout(features)
        layout.addStretch(1)

        footer = QLabel("vmharvest-studio · 独立配置应用，不修改 vmfarm / vmharvest / Capture-Dispatcher")
        footer.setObjectName("Dim")
        footer.setAlignment(Qt.AlignCenter)
        layout.addWidget(footer)

    # ------------------------------------------------------------------
    def bind(self, ws: Workspace | None, game: Game | None) -> None:
        self.ws = ws
        self.game = game
        self.hero.update_game(game)
        if ws is None:
            return
        self.tile_games.set_value(str(len(ws.games)), "个游戏配置")
        self.tile_blocks.set_value(str(len(game.blocks)) if game else "0", "块可复用积木")
        self.tile_flows.set_value(str(len(game.flows)) if game else "0", "个流程")
        # 流程一览
        clear_layout(self.flows_layout)
        if game is None:
            empty = QLabel("没有游戏")
            empty.setObjectName("Dim")
            self.flows_layout.addWidget(empty)
        else:
            for flow in game.flows:
                total = len([i for i in flow.items if i.get("kind", "block") == "block"])
                shots = len(game.shots_of_flow(flow))
                active = game.active() is not None and game.active().key == flow.key
                state = "默认" if active else ("停用" if not flow.enabled else "可用")
                color = "#22C55E" if active else ("#8B9AB5" if not flow.enabled else "#22D3EE")
                detail = f"{total} 块 · {shots} 张图"
                if flow.python_source is not None:
                    detail = "Python 脚本 · 产出由脚本决定"
                self.flows_layout.addWidget(
                    FlowRow(flow.label, detail, state, color))
        self.probe_env()

    def probe_env(self) -> None:
        if self.ws is None:
            return
        if self.worker is not None and self.worker.isRunning():
            return
        for row in self.env_rows.values():
            row.set(False, "检查中…", "")
        self.worker = EnvWorker(self.ws, self)
        self.worker.done.connect(self._on_env)
        self.worker.start()

    def shutdown(self, wait_ms: int = 3000) -> None:
        """关窗前调用，避免线程还在跑时对象被销毁。"""
        worker = self.worker
        if worker is not None and worker.isRunning():
            worker.wait(wait_ms)
        self.worker = None

    def _on_env(self, result: dict) -> None:
        for key, row in self.env_rows.items():
            info = result.get(key)
            if info is None:
                row.set(False, "未检测", "")
                continue
            row.set(bool(info.get("ok")), info.get("message", ""), info.get("detail", ""))
        adb = result.get("adb", {})
        rows = adb.get("rows") or []
        self.tile_devices.set_value(str(len(rows)),
                                    "、".join(r["serial"] for r in rows[:2]) or "没有设备")
