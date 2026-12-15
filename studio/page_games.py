"""页面 2：游戏管理。每个游戏一份独立配置（包名、分辨率、按键、积木、流程）。"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QScrollArea, QSizePolicy, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from . import themes
# 限定区域的「输入框 + 拾取」那一套在 dialogs 里已经有现成的，直接复用：
# 重写一遍等于把"挪开窗口 → 截图 → 框选 → 换算坐标"这一串容易崩的代码
# 复制到第二个地方，以后改一处忘另一处。
from .dialogs import _parse_rect, _rect_text as _region_text, _region_row as _region_pick_row
from .model import (FAILURE_ACTION_LABELS, FAILURE_ACTIONS, FAILURE_TRIGGER_LABELS,
                    FAILURE_TRIGGERS, FailureRule, FailureSetting, Game, LaunchSetting,
                    Match, new_id, now_iso, slugify, unique_key)
from .themes import icon
from .widgets import (Card, clear_layout, EmptyState, hbox, PageHeader, Pill,
                      SafeComboBox, SafeSpinBox, Separator)


#: 「弹窗处理」的常用预设：(按钮文字, 匹配文字, 动作)
#: 动作 ``tap`` 点文字本身，``esc``/``back``/``home`` 走模拟器按键通道。
DISMISS_PRESETS = (
    ("关闭", "关闭", "tap"),
    ("我知道了", "我知道了", "tap"),
    ("公告", "公 告", "esc"),
    ("重试", "重试", "tap"),
)


def _hint_label(text: str) -> QLabel:
    """灰色小字提示，自动换行。"""
    label = QLabel(text)
    label.setObjectName("Dim")
    label.setWordWrap(True)
    return label


#: 突发失败的常用规则，一键加。只是起手式，加完可以再改。
FAILURE_PRESETS = (
    ("卡加载就等", FailureRule(when="frozen", frames=5, action="wait", seconds=30)),
    ("黑屏就停", FailureRule(when="blank", action="stop")),
    ("掉线重进", FailureRule(when="text", text="连接失败", action="relaunch")),
    ("连挂两步停", FailureRule(when="fail_streak", count=2, action="stop")),
    ("连挂回退两步", FailureRule(when="fail_streak", count=2, action="retry_steps", retry_steps=2)),
)


def _ocr_text_cell(page: QWidget, line: QLineEdit, multiline: bool = False,
                   *, popup_trigger: bool = False) -> QHBoxLayout:
    """给一个文字输入框配上「框选识别」按钮。

    本软件里凡是需要填"界面上那串字"的地方都该有它：不用手打，
    框一下让 OCR 读出来，也不会打错字。

    ``multiline=True`` 时用多行输入框——那种「一条一个入口」的列表
    经常要一次填好几个，单行挤不下也看不清。
    """
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    row.addWidget(line, 1)

    button = QPushButton("框选识别")
    button.setObjectName("Ghost")
    button.setCursor(Qt.PointingHandCursor)
    button.setFixedHeight(28)
    button.setToolTip(
        "截一张游戏画面 → 框出那个按钮/文字 → 自动 OCR 读出上面的字填进来。\n"
        "也可以在左边直接手填。")

    def _pick() -> None:
        game = page.current if hasattr(page, "current") else None
        if game is None:
            return
        from .dialogs import _ocr_region_text
        from .picker import _alive

        text, why = _ocr_region_text(game, line.window(), popup_trigger=popup_trigger)
        if not _alive(line):
            return
        if not text:
            if why:                       # 空 why = 用户自己取消的，别弹东西
                QMessageBox.information(page, "没读到文字",
                                        why + "\n\n也可以直接在左边手填。")
            return
        # 多行框：读回来的是连在一起的一串，先按已知的入口名拆开再填
        if multiline:
            names = _split_slot_names(text)
            text = "；".join(names) if len(names) > 1 else text
        line.setText(text)
        line.setFocus()

    button.clicked.connect(_pick)
    row.addWidget(button)
    return row


def _split_slot_names(text: str) -> list[str]:
    """把一次框选读回来的一串字拆成入口名。

    启动器上几个入口常常挨着排（「1号客户端」「2号客户端」），
    一次框进去 OCR 会读成 ``1号客户端2号客户端``。按 ``N号…`` 的规律切开，
    切不出来就原样返回一条。
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = LaunchSetting.split_buttons(raw)
    if len(parts) > 1:
        return parts
    import re
    # 「1号客户端2号客户端」→ ['1号客户端', '2号客户端']
    hits = [m.start() for m in re.finditer(r"(?=[0-9一二三四五六七八九十]+号)", raw)]
    if len(hits) > 1:
        cuts = hits[1:]
        pieces = []
        start = 0
        for cut in cuts:
            pieces.append(raw[start:cut].strip())
            start = cut
        pieces.append(raw[start:].strip())
        return [p for p in pieces if p]
    return [raw]


def _grab_for_anchors(page: QWidget, window_title: str):
    """截一次游戏客户区，返回 ``(png 字节, 宽, 高)``；失败返回 ``None``。

    为什么整轮只截一次：锚点的意义是「**同一帧**画面里的几个点」，
    每题截一张的话，中间画面一变（动画、飘字）坐标就对不上了。
    """
    try:
        from .dialogs import _image_to_png
        from .picker import _capture_blocking, _alive
    except ImportError:
        return None
    top = page.window() if page is not None else None
    was_visible = top.isVisible() if top is not None else False
    was_enabled = top.isEnabled() if top is not None else True
    original_pos = None
    try:
        if top is not None and _alive(top):
            original_pos = top.pos()
            try:
                from .dialogs import _pick_position
                target = _pick_position(top, window_title or "")
            except Exception:          # noqa: BLE001 —— 挪窗口只是体验，失败无所谓
                target = None
            if target is not None:
                top.move(target)
            top.hide()
            from PySide6.QtWidgets import QApplication
            QApplication.processEvents()
        capture = _capture_blocking(0, 0, window_title or "", 320)
        if capture is None:
            return None
        png = _image_to_png(capture.image)
        if not png:
            return None
        return png, int(capture.shot_width), int(capture.shot_height)
    finally:
        if top is not None and _alive(top):
            try:
                if was_visible:
                    top.show()
                    top.raise_()
                    if was_enabled and not top.isEnabled():
                        top.setEnabled(True)
                if original_pos is not None:
                    top.move(original_pos)
            except RuntimeError:
                pass


def _pick_anchor_on_png(png: bytes, width: int, height: int,
                        caption: str, page: QWidget):
    """在一张已截好的 PNG 上点一下，返回游戏坐标 ``(x, y)``；取消返回 ``None``。

    用现成的 :class:`RegionPicker`（取点模式），只换掉它的图——
    不重写"点一下 → 换算 → 返回"这一串，那边已经把截图失败、父窗口被销毁
    这些坑踩过一遍了。
    """
    try:
        from .picker import Capture, RegionPicker
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QImage
    except ImportError:
        return None
    image = QImage.fromData(png, "PNG")
    if image.isNull():
        return None
    capture = Capture(image=image, origin=QPoint(0, 0),
                      shot_width=width, shot_height=height,
                      game_width=width, game_height=height)
    picker = RegionPicker(capture, None, point_mode=True)
    picker.setWindowTitle(caption)
    try:
        if not picker.exec():
            return None
        point = picker.point()
    finally:
        picker.deleteLater()
    if not point or len(point) != 2:
        return None
    return int(point[0]), int(point[1])


def _calibrate_steps(steps, model, new_w: int, new_h: int) -> int:
    """把一段步骤里的坐标按标定出来的模型换算（分支可以嵌套）。"""
    from .calibration import convert_value

    count = 0
    for step in steps or []:
        match = getattr(step, "match", None)
        if match is not None:
            touched = False
            if match.by == "coords" and match.x is not None and match.y is not None:
                match.x, match.y = model.apply_int(match.x, match.y, new_w, new_h)
                touched = True
            if match.region:
                match.region = convert_value(match.region, model, new_w, new_h)
                touched = True
            if touched:
                count += 1
        count += _calibrate_steps(getattr(step, "then_steps", None), model, new_w, new_h)
        count += _calibrate_steps(getattr(step, "else_steps", None), model, new_w, new_h)
    return count


def _dismiss_action_label(entry: dict) -> str:
    if "tap_region" in entry:
        return "点限定区中心"
    if "press" in entry:
        return f"按 {str(entry['press']).upper()}"
    if "key" in entry:
        return {"back": "按返回", "home": "按 Home"}.get(str(entry["key"]), str(entry["key"]))
    if "tap" in entry:
        tap = entry["tap"]
        if isinstance(tap, (list, tuple)) and len(tap) == 2:
            return f"点 ({tap[0]},{tap[1]})"
        return "点坐标"
    return "点这个字"


class _GameCardText(QLabel):
    """长包名也能折行，测量和绘制使用同一组换行规则。"""

    _flags = Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap | Qt.TextWrapAnywhere

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Ignored)
        self.setSizePolicy(policy)

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        bounds = QRect(0, 0, max(1, width), 0)
        return self.fontMetrics().boundingRect(bounds, self._flags, self.text()).height()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        self.style().drawItemText(painter, self.contentsRect(), self._flags, self.palette(),
                                  self.isEnabled(), self.text(), self.foregroundRole())


class GameCard(QFrame):
    """游戏卡片（左侧列表项）。"""

    clicked = Signal(str)

    def __init__(self, game: Game, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self._active = False
        self.setMinimumHeight(76)
        self.setCursor(Qt.PointingHandCursor)
        layout = QGridLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setHorizontalSpacing(10)
        layout.setVerticalSpacing(3)
        self.badge = QLabel(game.icon or "🎮")
        self.badge.setFixedSize(44, 44)
        self.badge.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.badge, 0, 0, 2, 1)
        name = _GameCardText(game.name)
        font = QFont()
        font.setPixelSize(14)
        font.setBold(True)
        name.setFont(font)
        layout.addWidget(name, 0, 1)
        sub = _GameCardText(f"{game.package} · {game.width}×{game.height}")
        sub.setObjectName("Dim")
        layout.addWidget(sub, 1, 1, 1, 2)
        flows = QLabel(f"{len(game.flows)} 流程")
        flows.setObjectName("Dim")
        layout.addWidget(flows, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
        layout.setColumnStretch(1, 1)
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
        self.btn_pick_size = QPushButton("拾取窗口")
        self.btn_pick_size.setObjectName("Ghost")
        self.btn_pick_size.setToolTip("拾取脚本参考尺寸，已有坐标按比例换算；运行时跟随各界面的实际大小。")
        self.btn_pick_size.clicked.connect(self._pick_window_size)
        res_line.addWidget(self.btn_pick_size)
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

        redaction = Card("截图打码", "共用区域应用于这个游戏的业务截图。可在流程里的截图积木上追加或替换。")
        self.redaction_button = QPushButton()
        self.redaction_button.clicked.connect(self._edit_redaction)
        redaction.add(self.redaction_button)
        batch_button = QPushButton("多图打码 · 逐张设置 / 批量应用…")
        batch_button.clicked.connect(self._batch_redaction)
        redaction.add(batch_button)
        self.detail_layout.addWidget(redaction)

        # 「进游戏推进序列」（advance）已经去掉了：进游戏交给 flow 流程做，
        # 在这页再配一份会跟流程打架——两份都想点按钮，谁先谁后说不清。
        # 数据里的 advance 字段仍然照常读写（老脚本不丢），只是这里不再给入口。

        # 弹窗处理：定位找不到东西之前，先按顺序试一遍这里，命中就关掉它
        dis = Card("弹窗处理",
                   "每次找东西失败，先按顺序试这里的规则，命中就关掉再重试。"
                   "最多连关 3 个；公告这类位置乱跳的建议用 ESC 关")
        self.popup_inbox = QPushButton("弹窗收件箱…")
        self.popup_inbox.clicked.connect(self._open_popup_inbox)
        self._inbox_timer = QTimer(self)
        self._inbox_timer.timeout.connect(self._refresh_inbox)
        self._inbox_timer.start(10000)
        dis.add(self.popup_inbox)
        self.dis_host = QWidget()
        self.dis_layout = QVBoxLayout(self.dis_host)
        self.dis_layout.setContentsMargins(0, 0, 0, 0)
        self.dis_layout.setSpacing(6)
        dis.add(self.dis_host)
        dis_add = QGridLayout()
        dis_add.setHorizontalSpacing(8)
        dis_add.setVerticalSpacing(6)
        self.dis_text = QLineEdit()
        self.dis_text.setPlaceholderText("弹窗上认得出的字，如「今日不再提示」「版本公告」")
        self.dis_act = SafeComboBox()
        for caption, data in (("点这个字", "tap"), ("点击限定区", "tap_region"), ("按 ESC", "esc"),
                              ("按返回键", "back"), ("按 Home", "home")):
            self.dis_act.addItem(caption, data)
        self.dis_act.setToolTip(
            "点这个字会点击 OCR 命中的文字。点击限定区可以单独拾取按钮位置。")
        btn_dis_add = QPushButton("＋ 添加")
        btn_dis_add.clicked.connect(self._add_dismiss)
        dis_add.addLayout(_ocr_text_cell(self, self.dis_text, popup_trigger=True), 0, 0)
        dis_add.addWidget(self.dis_act, 0, 1)
        dis_add.addWidget(btn_dis_add, 0, 2)
        preset_row = QHBoxLayout()
        preset_hint = QLabel("常用一键加：")
        preset_hint.setObjectName("Muted")
        preset_row.addWidget(preset_hint)
        for caption, text, action in DISMISS_PRESETS:
            btn = QPushButton(caption)
            btn.setObjectName("Compact")
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _c=False, t=text, a=action: self._preset_dismiss(t, a))
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        dis.add_layout(preset_row)
        dis.add_layout(dis_add)

        # 突发失败策略：一串「什么情况 → 就干什么」的规则，按顺序试。
        # 跟单步 on_missing 是两回事——那是某一步找不到，这里是采集整体出岔子。
        dis.add(Separator())
        fail_title = QLabel("采集时突发失败怎么办")
        fail_title.setStyleSheet("font-weight: 600;")
        dis.add(fail_title)
        dis.add(_hint_label(
            "跟流程一样是个列表：从上往下试，第一条命中的执行。想加几条加几条——"
            "卡加载、掉线、黑屏、连续失败，各写一条。"
            "单独存一份 failure.json，改它不用重发整个流程。"))
        self.rule_host = QWidget()
        self.rule_layout = QVBoxLayout(self.rule_host)
        self.rule_layout.setContentsMargins(0, 0, 0, 0)
        self.rule_layout.setSpacing(6)
        dis.add(self.rule_host)

        rule_add = QGridLayout()
        rule_add.setHorizontalSpacing(8)
        rule_add.setVerticalSpacing(6)
        self.rule_when = SafeComboBox()
        for key in FAILURE_TRIGGERS:
            self.rule_when.addItem(FAILURE_TRIGGER_LABELS[key], key)
        self.rule_arg = QLineEdit()
        self.rule_arg.setPlaceholderText("要认的文字，如「连接失败」「服务器维护」")
        self.rule_action = SafeComboBox()
        for key in FAILURE_ACTIONS:
            self.rule_action.addItem(FAILURE_ACTION_LABELS[key], key)
        btn_rule_add = QPushButton("＋ 添加规则")
        btn_rule_add.clicked.connect(self._add_rule)
        rule_add.addWidget(self.rule_when, 0, 0)
        rule_add.addLayout(_ocr_text_cell(self, self.rule_arg), 0, 1)
        rule_add.addWidget(self.rule_action, 0, 2)
        rule_add.addWidget(btn_rule_add, 0, 3)
        rule_add.setColumnStretch(1, 1)
        dis.add_layout(rule_add)
        self.rule_when.currentIndexChanged.connect(self._sync_rule_arg)
        self._sync_rule_arg()

        preset_rules = QHBoxLayout()
        preset_rules.setSpacing(6)
        lbl = QLabel("常用一键加：")
        lbl.setObjectName("Muted")
        preset_rules.addWidget(lbl)
        for caption, rule in FAILURE_PRESETS:
            btn = QPushButton(caption)
            btn.setObjectName("Compact")
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _c=False, r=rule: self._preset_rule(r))
            preset_rules.addWidget(btn)
        preset_rules.addStretch(1)
        dis.add_layout(preset_rules)
        self.detail_layout.addWidget(dis)

        # 启动方式：按游戏记一份，推 launch.json 热更，**不写进 flow.json**
        launch = Card("启动方式",
                      "你想开哪几个，就加哪几条。按游戏存一份，可单独热更——"
                      "换了版本按钮文字变了，推一次 launch.json 就行，不用重发流程")
        launch.add(_hint_label(
            "采集端那台机器的游戏路径（game_exe/launcher）不在这里配：那是机器的属性，"
            "换台机器就不一样。这里只管「这次要开哪些入口」。"))

        self.launch_host = QWidget()
        self.launch_layout = QVBoxLayout(self.launch_host)
        self.launch_layout.setContentsMargins(0, 0, 0, 0)
        self.launch_layout.setSpacing(6)
        launch.add(self.launch_host)

        add = QHBoxLayout()
        self.f_slot = QLineEdit()
        self.f_slot.setPlaceholderText("要开的那个入口叫什么，如 1号客户端 / 开始游戏")
        btn_slot_add = QPushButton("＋ 添加")
        btn_slot_add.clicked.connect(self._add_slot)
        add.addLayout(_ocr_text_cell(self, self.f_slot, multiline=True), 1)
        add.addWidget(btn_slot_add)
        launch.add_layout(add)
        launch.add(_hint_label(
            "一条 = 一个要开的入口。启动器上有 5 个但只想开 2 个，就只加 2 条；"
            "开哪几个你说了算，跟启动器上摆着几个无关。"
            "留空 = 用内置通用词。框选识别可以一次框进多个，会自动拆成几条。"))

        self.spin_timeout = SafeSpinBox()
        self.spin_timeout.setRange(10, 600)
        self.spin_timeout.setSingleStep(10)
        self.spin_timeout.setSuffix(" 秒")
        self.spin_timeout.setFixedWidth(110)
        self.chk_check = QCheckBox("先点一下确认按钮，再检查有没有进去")
        self.chk_check.setToolTip(
            "勾上后：点完按钮等一会儿，确认游戏窗口真的出来了才算成功；\n"
            "没出来就报「点了没进去」，而不是闷头继续跑。")
        timeout_row = QHBoxLayout()
        timeout_row.addWidget(QLabel("点了之后最多等"))
        timeout_row.addWidget(self.spin_timeout)
        timeout_row.addSpacing(16)
        timeout_row.addWidget(self.chk_check)
        timeout_row.addStretch(1)
        launch.add_layout(timeout_row)

        stop_row = QHBoxLayout()
        stop_row.addWidget(QLabel("空闲预启动停在"))
        self.stop_page_thumb = QLabel()
        self.stop_page_thumb.setFixedSize(100, 58)
        self.stop_page_thumb.setAlignment(Qt.AlignCenter)
        stop_row.addWidget(self.stop_page_thumb)
        self.stop_page_status = QLabel("未设置（沿用启动到游戏窗口）")
        self.stop_page_status.setWordWrap(True)
        stop_row.addWidget(self.stop_page_status, 1)
        self.btn_pick_stop_page = QPushButton("拾取停止页面")
        self.btn_pick_stop_page.clicked.connect(self._pick_stop_page)
        stop_row.addWidget(self.btn_pick_stop_page)
        self.btn_clear_stop_page = QPushButton("清除")
        self.btn_clear_stop_page.clicked.connect(self._clear_stop_page)
        stop_row.addWidget(self.btn_clear_stop_page)
        launch.add_layout(stop_row)
        launch.add(_hint_label("先把启动器打开到希望停留的页面，再拾取该页独有且稳定的文字或图案。"
                               "识别到页面后停止预启动；没有任务时不填写区服。"))
        self.cbo_prewarm_flow = SafeComboBox()
        self.cbo_task_flow = SafeComboBox()
        for caption, combo in (("入口之后的预启动流程", self.cbo_prewarm_flow),
                               ("接单后继续的流程", self.cbo_task_flow)):
            line = QHBoxLayout()
            line.addWidget(QLabel(caption))
            line.addWidget(combo, 1)
            launch.add_layout(line)
            combo.currentIndexChanged.connect(self._apply_launch)
        self.f_launch_required_fields = QLineEdit()
        self.f_launch_required_fields.setPlaceholderText("如 server，或 region, server")
        field_line = QHBoxLayout()
        field_line.addWidget(QLabel("接单后必需参数"))
        field_line.addWidget(self.f_launch_required_fields, 1)
        launch.add_layout(field_line)
        self.f_launch_required_fields.editingFinished.connect(self._apply_launch)
        launch.add(_hint_label("先执行上方入口按钮，再执行预启动流程，到达拾取页面后等待任务。"
                               "预启动流程只能使用不需要任务信息的步骤。"
                               "流程在「流程编排」中配置，所有游戏共用执行机制。"
                               "接单流程用 {{server}}、{{region}} 等任务参数；缺少必需参数时停止，避免选错区服。"))

        launch.add(Separator())

        # 采集端从 launch.hid 读取窗口设备的鼠标模式。
        self.cbo_hid_mode = SafeComboBox()
        for value in LaunchSetting.HID_MODES:
            self.cbo_hid_mode.addItem(LaunchSetting.HID_LABELS[value], value)
        self.cbo_hid_mode.setToolTip("选择采集端向绑定窗口发送鼠标操作的方式。")
        self.cbo_hid_mode.currentIndexChanged.connect(self._on_hid_mode_changed)
        hid_row = QHBoxLayout()
        hid_row.setSpacing(8)
        cap_hid = QLabel("窗口鼠标")
        cap_hid.setObjectName("Muted")
        hid_row.addWidget(cap_hid)
        hid_row.addWidget(self.cbo_hid_mode, 1)
        launch.add_layout(hid_row)

        self.hid_hint = _hint_label("")
        self.hid_hint.setVisible(False)
        launch.add(self.hid_hint)

        self.chk_click_launcher = QCheckBox("走启动器时点按钮")
        self.chk_click_launcher.setToolTip(
            "少数启动器自己会进游戏，那就关掉这个。\n"
            "反之（绝大多数情况）要勾上，否则会卡在启动器界面。")

        # 点启动按钮用哪种输入方式。跟发布页那个「操作模式」是两回事：
        # 那个管整个采集过程（写进 flow.json 的 input 段），
        # 这个只管启动器上那一下，跟 launch.json 走。
        self.cbo_click_mode = SafeComboBox()
        for value in LaunchSetting.CLICK_MODES:
            self.cbo_click_mode.addItem(LaunchSetting.CLICK_LABELS[value], value)
        self.cbo_click_mode.setToolTip(
            "只决定「点启动器上那个按钮」用什么方式，不影响采集过程。\n"
            "启动器常和游戏本体不是同一个程序，能接受的点法也不一样——\n"
            "有的启动器 PostMessage 没反应，必须用真实鼠标。")
        click_mode_row = QHBoxLayout()
        click_mode_row.setSpacing(8)
        cap3 = QLabel("点启动按钮用")
        cap3.setObjectName("Muted")
        click_mode_row.addWidget(cap3)
        click_mode_row.addWidget(self.cbo_click_mode, 1)
        launch.add_layout(click_mode_row)

        # 游戏窗口标题：**拾取时按它找窗口**。
        # 为什么必须有这一项：实测「鹿鼎记怀旧」的窗口标题是
        # 「鹿鼎记 · 自动上号截图」——按游戏名匹配永远找不到窗口，
        # 用户点「框选识别」只会得到"没找到游戏窗口"，明明窗口就在眼前。
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        cap_title = QLabel("游戏窗口标题")
        cap_title.setObjectName("Muted")
        title_row.addWidget(cap_title)
        self.f_window_title = QLineEdit()
        self.f_window_title.setPlaceholderText(
            "留空 = 按游戏名找。窗口标题和游戏名不一样时填它（一部分即可）")
        self.f_window_title.editingFinished.connect(self._on_window_title_edited)
        title_row.addWidget(self.f_window_title, 1)
        btn_pick_window = QPushButton("从窗口列表选")
        btn_pick_window.setObjectName("Ghost")
        btn_pick_window.setCursor(Qt.PointingHandCursor)
        btn_pick_window.setToolTip(
            "列出当前所有可见窗口，点一个就填进来。\n"
            "找不到游戏窗口时，多半是标题和游戏名不一样。")
        btn_pick_window.clicked.connect(self._pick_window_title)
        title_row.addWidget(btn_pick_window)
        launch.add_layout(title_row)
        self.window_title_hint = _hint_label("")
        launch.add(self.window_title_hint)

        launch.add(_hint_label(
            "这只管启动器上那一下。采集过程用什么方式，在「发布推送」页的"
            "「操作模式」里配——两者互不影响。"))

        # 窗口大小：跟脚本走，不跟机器走。
        # 为什么：窗口尺寸和脚本里 region 的坐标是配套的——1280×720 下框的
        # 那块，到 1920×1080 就不是那块了。谁写的脚本谁知道该用多大。
        size_row = QHBoxLayout()
        size_row.setSpacing(8)
        cap_size = QLabel("启动后窗口大小")
        cap_size.setObjectName("Muted")
        size_row.addWidget(cap_size)
        self.cbo_window_size = SafeComboBox()
        for width, height in LaunchSetting.COMMON_SIZES:
            if width == 0:
                self.cbo_window_size.addItem("不固定（用模拟器自己的）", [0, 0])
            else:
                self.cbo_window_size.addItem(f"{width} × {height}", [width, height])
        self.cbo_window_size.addItem("跟随当前界面（自动换算坐标）", "follow")
        self.cbo_window_size.addItem("自定义…", "custom")
        self.cbo_window_size.setToolTip(
            "启动后把游戏窗口客户区固定成这个尺寸。\n\n"
            "为什么重要：脚本里「限定区域」的坐标是按某个分辨率框的，\n"
            "1280×720 下框的那块，窗口变成 1920×1080 就不是那块了——\n"
            "所有带区域的步骤会稳定失败。固定窗口大小就不会跑偏。")
        self.cbo_window_size.currentIndexChanged.connect(self._on_window_size_changed)
        size_row.addWidget(self.cbo_window_size, 1)
        self.spin_size_w = SafeSpinBox()
        self.spin_size_w.setRange(LaunchSetting.SIZE_LIMITS[0][0],
                                  LaunchSetting.SIZE_LIMITS[0][1])
        self.spin_size_w.setFixedWidth(90)
        self.spin_size_h = SafeSpinBox()
        self.spin_size_h.setRange(LaunchSetting.SIZE_LIMITS[1][0],
                                  LaunchSetting.SIZE_LIMITS[1][1])
        self.spin_size_h.setFixedWidth(90)
        self.spin_size_w.valueChanged.connect(self._on_window_size_spin)
        self.spin_size_h.valueChanged.connect(self._on_window_size_spin)
        size_row.addWidget(self.spin_size_w)
        size_row.addWidget(QLabel("×"))
        size_row.addWidget(self.spin_size_h)
        launch.add_layout(size_row)
        launch.add(_hint_label(
            "不固定 = 不动窗口（默认，和以前一样）。固定之后，只要这台机器的\n"
            "模拟器能开出这个尺寸，每次启动都会调成它——换台机器也一致。"))

        self.chk_prefer_launcher = QCheckBox("有启动器就优先用启动器")
        self.chk_prefer_launcher.setToolTip(
            "有些游戏必须先开启动器才能进；关掉就总是直接启动游戏本体")
        check_row = QHBoxLayout()
        check_row.addWidget(self.chk_click_launcher)
        check_row.addSpacing(16)
        check_row.addWidget(self.chk_prefer_launcher)
        check_row.addStretch(1)
        launch.add_layout(check_row)
        self.launch_hint = _hint_label("")
        launch.add(self.launch_hint)
        self.detail_layout.addWidget(launch)
        self.spin_timeout.valueChanged.connect(self._apply_launch)
        self.cbo_click_mode.currentIndexChanged.connect(self._apply_launch)
        for check in (self.chk_click_launcher, self.chk_prefer_launcher, self.chk_check):
            check.toggled.connect(self._apply_launch)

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
        self._refresh_redaction()
        self._rebuild_dismiss()
        self._load_failure(game)
        self._load_launch(game)

    def _set_enabled(self, value: bool) -> None:
        for widget in (self.f_name, self.f_key, self.f_package, self.f_activity,
                       self.f_w, self.f_h, self.btn_pick_size, self.f_icon, self.f_note, self.f_servers,
                       self.f_game_id, self.dis_text, self.dis_act, self.f_slot,
                       self.rule_when, self.rule_arg, self.rule_action,
                       self.chk_click_launcher, self.chk_prefer_launcher, self.chk_check,
                       self.cbo_click_mode):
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
            if flow.python_source is not None:
                self.tile_steps.setText("Python 脚本")
                self.active_hint.setText(f"当前默认流程：{flow.label} · 产出由 Python 脚本决定")
                return
            shots = game.shots_of_flow(flow)
            self.active_hint.setText(
                f"当前默认流程：{flow.label} · 展开 {steps} 步 · 产出 {len(shots)} 张业务图")
        else:
            self.active_hint.setText("还没有默认流程，去「流程编排」页建一个")

    # advance（进游戏推进序列）不再在这页配：进游戏由 flow 流程做。
    # 数据字段照旧读写，只是这里没有编辑入口了。


    # ------------------------------------------------------------------
    # 弹窗处理（game.dismiss）
    # ------------------------------------------------------------------
    def _open_popup_inbox(self) -> None:
        from .agent_feedback import open_inbox
        open_inbox(self)
        self._refresh_inbox()

    def _refresh_inbox(self) -> None:
        if self.current is None or not self.popup_inbox.isVisible():
            return
        from .agent_feedback import inbox_entries
        count = len(inbox_entries(self.current.key))
        self.popup_inbox.setText(f"弹窗收件箱（{count}）" if count else "弹窗收件箱…")

    def _refresh_redaction(self):
        count = len(self.current.redaction.get("regions", []))
        self.redaction_button.setText(f"编辑共用打码区域 · {count} 处" if count else "框选共用打码区域…")

    def _edit_redaction(self):
        from .redaction_editor import RedactionDialog
        game = self.current
        if game is None:
            return
        dialog = RedactionDialog(game, game.redaction, self, shared=True)
        if dialog.exec() == QDialog.Accepted:
            game.redaction = dialog.policy()
            game.updated = now_iso()
            self._refresh_redaction()
            self.changed.emit()
        dialog.deleteLater()

    def _batch_redaction(self):
        from .redaction_editor import BatchRedactionDialog, shot_targets
        game = self.current
        if not game:
            return
        targets = shot_targets(game)
        if not targets:
            QMessageBox.information(self, "多图打码", "请先在流程中添加业务截图积木。")
            return
        dialog = BatchRedactionDialog(game, targets, self)
        if dialog.exec() == QDialog.Accepted:
            dialog.apply_changes()
            self._refresh_redaction()
            game.updated = now_iso()
            self.changed.emit()
        dialog.deleteLater()

    def _rebuild_dismiss(self) -> None:
        self._refresh_inbox()
        clear_layout(self.dis_layout)
        game = self.current
        if game is None:
            return
        if not game.dismiss:
            hint = QLabel("还没配弹窗处理：遇到「公告 / 活动推送 / 断线重连」这类弹窗，"
                          "找东西会一直失败到超时")
            hint.setObjectName("Dim")
            hint.setWordWrap(True)
            self.dis_layout.addWidget(hint)
            return
        for index, entry in enumerate(game.dismiss):
            self.dis_layout.addWidget(self._dismiss_row(index, entry))

    def _dismiss_row(self, index: int, entry: dict) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(10, 6, 10, 6)
        line.setSpacing(8)
        num = QLabel(f"{index + 1}")
        num.setObjectName("Dim")
        line.addWidget(num)
        match = entry.get("match") if isinstance(entry.get("match"), dict) else entry
        text = str(match.get("text") or "").strip()
        label = _GameCardText(f"看到「{text}」" if text else "看到（未填文字）")
        line.addWidget(label, 1)
        action = _dismiss_action_label(entry)
        act = QLabel(action)
        act.setObjectName("Dim")
        line.addWidget(act)
        edit = QPushButton("编辑")
        edit.setObjectName("Compact")
        edit.setFixedHeight(26)
        edit.setMinimumWidth(52)
        edit.setToolTip("改这条规则：认到什么字、怎么关掉它")
        edit.clicked.connect(lambda _c=False, i=index: self._edit_dismiss(i))
        line.addWidget(edit)
        up = QPushButton("上移")
        up.setObjectName("Compact")
        up.setFixedHeight(26)
        up.setMinimumWidth(52)
        up.setEnabled(index > 0)
        up.clicked.connect(lambda _c=False, i=index: self._move_dismiss(i, -1))
        line.addWidget(up)
        down = QPushButton("下移")
        down.setObjectName("Compact")
        down.setFixedHeight(26)
        down.setMinimumWidth(52)
        down.setEnabled(index < len(self.current.dismiss) - 1)
        down.clicked.connect(lambda _c=False, i=index: self._move_dismiss(i, 1))
        line.addWidget(down)
        btn = QPushButton("移除")
        btn.setObjectName("Compact")
        btn.setFixedHeight(26)
        btn.clicked.connect(lambda _c=False, i=index: self._remove_dismiss(i))
        line.addWidget(btn)
        row.setStyleSheet("background: rgba(255,255,255,0.04); border-radius: 8px;")
        return row

    def _edit_dismiss(self, index: int | None, *, new_entry: dict | None = None) -> None:
        """编辑识别条件和弹窗动作。"""
        game = self.current
        if game is None or (index is not None and not 0 <= index < len(game.dismiss)):
            return
        entry = game.dismiss[index] if index is not None else new_entry
        if entry is None:
            return
        match = entry.get("match") if isinstance(entry.get("match"), dict) else entry
        old_text = str(match.get("text") or "")
        old_region = match.get("region")
        click_region = entry.get("tap_region")
        old_action = "tap"
        if entry.get("key"):
            old_action = str(entry.get("key")).lower()
        elif entry.get("press"):
            old_action = str(entry["press"])
        elif "tap_region" in entry or "tap" in entry:
            old_action = "tap_region"
            if click_region is None and isinstance(entry.get("tap"), (list, tuple)) and len(entry["tap"]) == 2:
                x, y = entry["tap"]
                click_region = [x, y, x + 1, y + 1]

        dialog = QDialog(self)
        dialog.setWindowTitle(f"编辑弹窗规则 {index + 1}" if index is not None else "添加弹窗规则")
        dialog.setMinimumWidth(500)
        form = QFormLayout(dialog)
        f_text = QLineEdit(old_text)
        f_text.setPlaceholderText("弹窗上认得出的字，如「今日不再提示」「版本公告」")
        # 限定区域：**只在弹窗真的会出现的那块里找**。
        # 像「公告」这种字，游戏主界面上往往也有一个常驻的公告按钮，
        # 全屏搜会被它骗到——每次找东西失败都以为有弹窗，然后按一下 ESC，
        # 结果把正常界面关掉了。框住弹窗区域就没有这个问题。
        f_region = QLineEdit(_region_text(old_region))
        f_region.setPlaceholderText(
            "左,上,右,下，留空时全屏识别")
        f_action = SafeComboBox()
        for caption, data in (("按 ESC 键", "esc"),
                              ("点这段文字本身", "tap"),
                              ("点击限定区", "tap_region"),
                              ("按返回键", "back"),
                              ("按 Home 键", "home")):
            f_action.addItem(caption, data)
        if f_action.findData(old_action) < 0:
            f_action.addItem(_dismiss_action_label(entry), old_action)
        f_action.setCurrentIndex(f_action.findData(old_action))
        form.addRow("认到这段字", _ocr_text_cell(self, f_text, popup_trigger=True))
        form.addRow("识别限定区", _region_pick_row(dialog, f_region, game, "提示文字"))
        form.addRow("怎么关掉", f_action)
        f_click = QLineEdit(_region_text(click_region))
        f_click.setPlaceholderText("拾取要点击的按钮，或填写 左,上,右,下")
        click_row = _region_pick_row(dialog, f_click, game, "按钮位置")
        form.addRow("点击限定区", click_row)

        def show_click_region():
            form.setRowVisible(click_row, f_action.currentData() == "tap_region")

        f_action.currentIndexChanged.connect(show_click_region)
        show_click_region()
        hint = QLabel("识别文字只填提示中的关键短句，例如「客户端版本过低」。"
                      "选择「点击限定区」后，识别到提示就点击按钮框中心。")
        hint.setObjectName("Dim")
        hint.setWordWrap(True)
        form.addRow("", hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")

        def save_rule():
            if not f_text.text().strip():
                QMessageBox.warning(dialog, "弹窗规则", "请填写识别文字。")
                return
            for field, required, label in ((f_region, False, "识别限定区"),
                                           (f_click, True, "点击限定区")):
                if required and f_action.currentData() != "tap_region":
                    continue
                if not required and not field.text().strip():
                    continue
                rect = _parse_rect(field.text())
                if not rect or not (0 <= rect[0] < rect[2] <= game.width
                                    and 0 <= rect[1] < rect[3] <= game.height):
                    QMessageBox.warning(dialog, "弹窗规则", f"请在游戏画面内拾取{label}。")
                    field.setFocus()
                    return
            dialog.accept()

        buttons.accepted.connect(save_rule)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return

        text = f_text.text().strip()
        region = _parse_rect(f_region.text())
        action = str(f_action.currentData())
        updated_match = dict(match, text=text)
        updated_match.pop("region", None)
        if region:
            updated_match["region"] = region
        new_rect = _parse_rect(f_click.text()) if action == "tap_region" else None
        if action == old_action and (action != "tap_region" or new_rect == click_region):
            # 保留导入规则的原始按键或单点坐标，以及匹配选项。
            updated = dict(entry)
        else:
            updated = self._dismiss_entry(text, action, region, new_rect)
        if "match" in updated:
            updated["match"] = updated_match
        else:
            updated = updated_match
        if index is None:
            self._append_dismiss(updated)
            self.dis_text.clear()
            return
        game.dismiss[index] = updated
        game.updated = now_iso()
        self._rebuild_dismiss()
        self.changed.emit()
        where = "（限定区域内）" if region else "（全屏，建议框住弹窗区域）"
        self.notify.emit(f"已更新弹窗规则 {index + 1}：「{text}」{where}", "ok")

    def _append_dismiss(self, entry: dict) -> None:
        game = self.current
        if game is None:
            return
        game.dismiss.append(entry)
        game.updated = now_iso()
        self._rebuild_dismiss()
        self.changed.emit()

    def _dismiss_entry(self, text: str, action: str,
                       region: list[int] | None = None, click_region: list[int] | None = None) -> dict:
        """按动作拼一条 dismiss 规则。

        写法和引擎 ``rules._parse_dismiss`` 对齐（实测过的，不是照文档抄的）：

        * 点文字本身 → **裸 match** ``{"by": "ocr", "text": ...}``
          （不能写成 ``{"match": {...}}``：引擎会把整个 dict 当裸 match 解析，
          取不到 ``by`` 直接报错，整份脚本加载失败）
        * ``{"match": {...}, "press": "esc"}`` 走模拟器映射键
        * ``{"match": {...}, "key": "back"|"home"}`` 走安卓按键（**只能这两个**）
        * 点击限定区保存按钮框 ``tap_region``，发布时写成 ``tap: [x, y]`` 中心点

        ``match`` 之外不能再加任何键，注释 ``"//"`` 也不行。

        ``region`` 是**限定区域**：只在框里找这几个字。像「公告」这种字，
        主界面上常有一个常驻按钮，全屏搜会被它骗到——明明没弹窗却每步都
        按一次 ESC，把正常界面关掉。
        """
        match: dict = {"by": "ocr", "text": text}
        if region:
            match["region"] = [int(v) for v in region]
        if action == "tap":
            return match
        if action == "tap_region":
            return {"match": match, "tap_region": click_region}
        if action == "esc":
            return {"match": match, "press": "esc"}
        if action in ("back", "home"):
            return {"match": match, "key": action}
        raise ValueError(f"不支持的弹窗动作：{action!r}")

    def _add_dismiss(self) -> None:
        text = self.dis_text.text().strip()
        if self.current is None or not text:
            return
        action = self.dis_act.currentData() or "tap"
        if action == "tap_region":
            self._edit_dismiss(None, new_entry=self._dismiss_entry(text, action))
            return
        self.dis_text.clear()
        self._append_dismiss(self._dismiss_entry(text, action))

    def _preset_dismiss(self, text: str, action: str) -> None:
        if self.current is None:
            return
        for entry in self.current.dismiss:
            match = entry.get("match") if isinstance(entry.get("match"), dict) else entry
            if str(match.get("text") or "").strip() == text:
                QMessageBox.information(self, "已经有了", f"「{text}」这条已经在列表里了")
                return
        self._append_dismiss(self._dismiss_entry(text, action))

    def _remove_dismiss(self, index: int) -> None:
        if self.current is None or not 0 <= index < len(self.current.dismiss):
            return
        self.current.dismiss.pop(index)
        self.current.updated = now_iso()
        self._rebuild_dismiss()
        self.changed.emit()

    def _move_dismiss(self, index: int, delta: int) -> None:
        if self.current is None:
            return
        target = index + delta
        items = self.current.dismiss
        if not (0 <= index < len(items) and 0 <= target < len(items)):
            return
        items[index], items[target] = items[target], items[index]
        self.current.updated = now_iso()
        self._rebuild_dismiss()
        self.changed.emit()

    # ------------------------------------------------------------------
    # 突发失败策略（game.failure）：一串「什么情况 → 就干什么」的规则
    # ------------------------------------------------------------------
    def _load_failure(self, game: Game) -> None:
        self._rebuild_rules()

    def _sync_rule_arg(self) -> None:
        """只有「屏幕上有某段字」这条规则需要填文字。"""
        is_text = self.rule_when.currentData() == "text"
        self.rule_arg.setVisible(is_text)
        self.rule_arg.setEnabled(is_text)

    def _rebuild_rules(self) -> None:
        clear_layout(self.rule_layout)
        game = self.current
        if game is None:
            return
        rules = game.failure.rules if game.failure is not None else []
        if not rules:
            self.rule_layout.addWidget(_hint_label(
                "还没配规则：卡加载、掉线、黑屏出现时不会有任何兜底，"
                "会一路失败到超时。"))
            return
        for index, rule in enumerate(rules):
            self.rule_layout.addWidget(self._rule_row(index, rule))

    def _rule_row(self, index: int, rule: FailureRule) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(10, 6, 10, 6)
        line.setSpacing(8)
        num = QLabel(f"{index + 1}")
        num.setObjectName("Dim")
        line.addWidget(num)
        text = QLabel(rule.summary())
        text.setWordWrap(True)
        line.addWidget(text, 1)
        # 和弹窗处理那几行一样：只有上移/下移/移除时配错一条就得删掉重加。
        edit = QPushButton("编辑")
        edit.setObjectName("Compact")
        edit.setFixedHeight(26)
        edit.setMinimumWidth(52)
        edit.setToolTip("改这条规则：触发条件、阈值和动作")
        edit.clicked.connect(lambda _c=False, i=index: self._edit_rule(i))
        line.addWidget(edit)
        up = QPushButton("上移")
        up.setObjectName("Compact")
        up.setFixedHeight(26)
        up.setMinimumWidth(52)
        up.setEnabled(index > 0)
        up.clicked.connect(lambda _c=False, i=index: self._move_rule(i, -1))
        line.addWidget(up)
        down = QPushButton("下移")
        down.setObjectName("Compact")
        down.setFixedHeight(26)
        down.setMinimumWidth(52)
        down.setEnabled(index < len(self.current.failure.rules) - 1)
        down.clicked.connect(lambda _c=False, i=index: self._move_rule(i, 1))
        line.addWidget(down)
        btn = QPushButton("移除")
        btn.setObjectName("Compact")
        btn.setFixedHeight(26)
        btn.clicked.connect(lambda _c=False, i=index: self._remove_rule(i))
        line.addWidget(btn)
        row.setStyleSheet("background: rgba(255,255,255,0.04); border-radius: 8px;")
        return row

    def _edit_rule(self, index: int) -> None:
        """改一条突发失败规则。

        和弹窗处理一样，以前这行只有上移/下移/移除——阈值写错（比如
        「连续 2 步」想改成 3 步）就得整条删掉重加。
        """
        game = self.current
        if game is None or game.failure is None:
            return
        rules = game.failure.rules
        if not (0 <= index < len(rules)):
            return
        rule = rules[index]

        dialog = QDialog(self)
        dialog.setWindowTitle(f"编辑失败规则 {index + 1}")
        dialog.setMinimumWidth(480)
        form = QFormLayout(dialog)

        f_when = SafeComboBox()
        for key in FAILURE_TRIGGERS:
            f_when.addItem(FAILURE_TRIGGER_LABELS[key], key)
        f_when.setCurrentIndex(max(0, f_when.findData(rule.when)))

        f_text = QLineEdit(rule.text)
        f_text.setPlaceholderText("要认的文字，如「连接失败」「服务器维护」")
        f_count = SafeSpinBox()
        f_count.setRange(1, 50)
        f_count.setValue(max(1, int(rule.count)))
        f_count.setSuffix(" 步")
        f_frames = SafeSpinBox()
        f_frames.setRange(2, 60)
        f_frames.setValue(max(2, int(rule.frames)))
        f_frames.setSuffix(" 张")

        f_action = SafeComboBox()
        for key in FAILURE_ACTIONS:
            f_action.addItem(FAILURE_ACTION_LABELS[key], key)
        f_action.setCurrentIndex(max(0, f_action.findData(rule.action)))
        f_seconds = SafeSpinBox()
        f_seconds.setRange(1, 600)
        f_seconds.setValue(max(1, int(rule.seconds)))
        f_seconds.setSuffix(" 秒")
        f_rounds = SafeSpinBox()
        f_rounds.setRange(1, 20)
        f_rounds.setValue(max(1, int(rule.rounds)))
        f_rounds.setSuffix(" 轮")
        f_retry_steps = SafeSpinBox()
        f_retry_steps.setObjectName("FailureRetrySteps")
        f_retry_steps.setRange(1, 1000)
        f_retry_steps.setValue(max(1, int(rule.retry_steps)))
        f_retry_steps.setSuffix(" 步（含当前步）")
        f_max_hits = SafeSpinBox()
        f_max_hits.setObjectName("FailureMaxHits")
        f_max_hits.setRange(1, 100)
        f_max_hits.setValue(max(1, int(rule.max_hits)))
        f_max_hits.setSuffix(" 次")

        form.addRow("当出现", f_when)
        form.addRow("要认的文字", _ocr_text_cell(self, f_text))
        form.addRow("连续几步失败", f_count)
        form.addRow("连拍几张一样", f_frames)
        form.addRow("就执行", f_action)
        form.addRow("等多久", f_seconds)
        form.addRow("最多重来", f_rounds)
        form.addRow("重试最近几步", f_retry_steps)
        form.addRow("规则最多触发", f_max_hits)

        def sync_rows() -> None:
            """只显示当前「当」和「就」用得上的那几行。"""
            when = f_when.currentData()
            action = f_action.currentData()
            for widget, visible in (
                    (f_text, when == "text"),
                    (f_count, when == "fail_streak"),
                    (f_frames, when == "frozen"),
                    (f_seconds, action == "wait"),
                    (f_rounds, action == "relaunch"),
                    (f_retry_steps, action == "retry_steps"),
                    (f_max_hits, action in {"retry", "retry_steps", "wait", "dismiss"})):
                widget.setVisible(visible)
                # QFormLayout 里隐藏控件后标签还占着行，一并藏
                label = form.labelForField(widget) if form.labelForField(widget) else None
                if label is not None:
                    label.setVisible(visible)

        f_when.currentIndexChanged.connect(lambda _i: sync_rows())
        f_action.currentIndexChanged.connect(lambda _i: sync_rows())

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        sync_rows()
        if dialog.exec() != QDialog.Accepted:
            return

        when = str(f_when.currentData() or "text")
        action = str(f_action.currentData() or "stop")
        if when == "text" and not f_text.text().strip():
            self.notify.emit("「要认的文字」不能为空，规则没改", "warn")
            return
        rule.when = when
        rule.action = action
        rule.text = f_text.text().strip()
        rule.count = int(f_count.value())
        rule.frames = int(f_frames.value())
        rule.seconds = float(f_seconds.value())
        rule.rounds = int(f_rounds.value())
        rule.retry_steps = int(f_retry_steps.value())
        rule.max_hits = int(f_max_hits.value())
        game.updated = now_iso()
        self._rebuild_rules()
        self.changed.emit()
        self.notify.emit(f"已更新失败规则 {index + 1}：{rule.summary()}", "ok")

    def _ensure_failure(self) -> FailureSetting:
        game = self.current
        if game.failure is None:
            game.failure = FailureSetting()
        return game.failure

    def _append_rule(self, rule: FailureRule) -> None:
        if self.current is None:
            return
        self._ensure_failure().rules.append(rule)
        self.current.updated = now_iso()
        self._rebuild_rules()
        self.changed.emit()

    def _add_rule(self) -> None:
        if self.current is None:
            return
        when = self.rule_when.currentData() or "text"
        action = self.rule_action.currentData() or "stop"
        text = self.rule_arg.text().strip()
        if when == "text" and not text:
            QMessageBox.information(self, "还差一步",
                                    "选了「屏幕上有某段字」，得在中间填上要认的文字。\n"
                                    "只想按画面状态兜底的话，把左边换成「画面一直没变」之类。")
            return
        self.rule_arg.clear()
        self._append_rule(FailureRule(when=when, action=action, text=text))

    def _preset_rule(self, rule: FailureRule) -> None:
        if self.current is None:
            return
        existing = self._ensure_failure().rules
        # 同样的情况 + 同样的动作就别重复加了
        if any(r.when == rule.when and r.action == rule.action
               and r.text.strip() == rule.text.strip() for r in existing):
            QMessageBox.information(self, "已经有了", f"「{rule.summary()}」这条已经在列表里了")
            return
        self._append_rule(FailureRule.from_dict(rule.as_dict()))

    def _remove_rule(self, index: int) -> None:
        if self.current is None or self.current.failure is None:
            return
        rules = self.current.failure.rules
        if not 0 <= index < len(rules):
            return
        rules.pop(index)
        self.current.updated = now_iso()
        self._rebuild_rules()
        self.changed.emit()

    def _move_rule(self, index: int, delta: int) -> None:
        if self.current is None or self.current.failure is None:
            return
        rules = self.current.failure.rules
        target = index + delta
        if not (0 <= index < len(rules) and 0 <= target < len(rules)):
            return
        rules[index], rules[target] = rules[target], rules[index]
        self.current.updated = now_iso()
        self._rebuild_rules()
        self.changed.emit()

    # ------------------------------------------------------------------
    # 启动方式（game.launch，推 launch.json，不进 flow.json）
    #   一条 slot = 一个要开的入口。几个客户端就加几条。
    # ------------------------------------------------------------------
    def _load_launch(self, game: Game) -> None:
        launch = game.launch or LaunchSetting()
        self._loading = True
        try:
            self.spin_timeout.setValue(int(round(launch.launch_timeout_s)))
            self.chk_click_launcher.setChecked(launch.click_launcher)
            self.chk_prefer_launcher.setChecked(launch.prefer_launcher)
            self.chk_check.setChecked(launch.check_after_click)
            index = self.cbo_click_mode.findData(launch.click_mode)
            self.cbo_click_mode.setCurrentIndex(max(0, index))
            _hi = self.cbo_hid_mode.findData(launch.hid_mode)
            self.cbo_hid_mode.setCurrentIndex(max(0, _hi))
            self.f_window_title.setText(launch.window_title)
            for combo, selected, empty in (
                    (self.cbo_prewarm_flow, launch.prewarm_flow, "仅执行上方入口按钮"),
                    (self.cbo_task_flow, launch.task_flow, "未设置")):
                combo.clear()
                combo.addItem(empty, "")
                for flow in game.flows:
                    if flow.enabled:
                        combo.addItem(flow.label or flow.key, flow.key)
                if selected and combo.findData(selected) < 0:
                    combo.addItem(f"{selected}（流程不存在，请重新选择）", selected)
                combo.setCurrentIndex(max(0, combo.findData(selected)))
            self.f_launch_required_fields.setText(", ".join(launch.required_fields))
        finally:
            self._loading = False
        self._sync_click_mode()
        self._sync_window_size()
        self._sync_hid_hint()
        self._rebuild_slots()
        self._refresh_launch_hint()
        self._refresh_window_title_hint()
        self._refresh_stop_page()

    def _refresh_stop_page(self) -> None:
        import base64
        from PySide6.QtGui import QPixmap

        page = self.current.launch.stop_page if self.current and self.current.launch else {}
        self.stop_page_thumb.clear()
        self.btn_clear_stop_page.setEnabled(bool(page))
        if not page:
            self.stop_page_status.setText("未设置（沿用启动到游戏窗口）")
            return
        try:
            pixmap = QPixmap()
            if not pixmap.loadFromData(base64.b64decode(page.get("image_png", ""))):
                raise ValueError("无法读取样图")
            self.stop_page_thumb.setPixmap(pixmap.scaled(100, 58, Qt.KeepAspectRatio,
                                                        Qt.SmoothTransformation))
            self.stop_page_status.setText("已拾取：到达此画面后等待任务")
        except (ValueError, TypeError):
            self.stop_page_status.setText("样图无效，请重新拾取")

    def _pick_stop_page(self) -> None:
        if self.current is None or getattr(self, "_stop_page_picking", False):
            return
        from PySide6.QtWidgets import QApplication
        from .picker import CaptureError, pick_region_with_image, _alive
        from .launchpage import stop_page_from_snapshot

        game = self.current
        top = self.window()
        visible = top.isVisible()
        enabled = top.isEnabled()
        snapshot = None
        error = ""
        self._stop_page_picking = True
        self.btn_pick_stop_page.setEnabled(False)
        self.stop_page_status.setText("正在读取目标窗口画面…")
        try:
            top.hide()
            QApplication.processEvents()
            snapshot = pick_region_with_image(game.width, game.height, game.window_hint(),
                                              allow_launcher=True, raise_on_error=True)
        except CaptureError as exc:
            error = str(exc)
        finally:
            if _alive(self):
                self._stop_page_picking = False
                self.btn_pick_stop_page.setEnabled(True)
                self._refresh_stop_page()
            if _alive(top) and visible:
                top.show()
                if enabled and not top.isEnabled():
                    top.setEnabled(True)
        if not _alive(self) or self.current is not game:
            return
        if error:
            self.stop_page_status.setText(f"拾取失败：{error}")
            self.notify.emit(error, "warn")
            return
        if snapshot is None:
            return
        try:
            page = stop_page_from_snapshot(snapshot)
        except ValueError as exc:
            QMessageBox.information(self, "重新拾取停止页面", str(exc))
            return
        self._ensure_launch().stop_page = page
        self._ensure_launch().phase_configured = True
        self.current.updated = now_iso()
        self._refresh_stop_page()
        self._refresh_launch_hint()
        self.changed.emit()

    def _clear_stop_page(self) -> None:
        if self.current is None:
            return
        self._ensure_launch().stop_page = {}
        self._ensure_launch().phase_configured = True
        self.current.updated = now_iso()
        self._refresh_stop_page()
        self._refresh_launch_hint()
        self.changed.emit()

    def _on_hid_mode_changed(self, _index: int) -> None:
        self._apply_launch()

    def _sync_hid_hint(self) -> None:
        """显示所选鼠标模式在采集端的使用条件。"""
        mode = self.cbo_hid_mode.currentData() or "off"
        if mode == "window":
            self.hid_hint.setText("需要采集器 0.1.35 或以上。每台设备独立记录位置和按键，"
                                  "整段手势发给绑定窗口。适用于接受 Win32 鼠标消息的程序。")
            self.hid_hint.setVisible(True)
        elif mode == "touch":
            self.hid_hint.setText("需要采集器 0.1.37 或以上。请并排显示窗口，"
                                  "每台设备可以独立轻触、长按或滑动；触摸可能改变系统焦点。")
            self.hid_hint.setVisible(True)
        elif mode == "multimouse":
            self.hid_hint.setText(
                "每台采集设备独占一个 MultiMouse 席位，点击和拖动发到各自绑定的窗口。"
                "目标窗口须提供 MultiMouse.Seat.v2 接收端。")
            self.hid_hint.setVisible(True)
        elif mode == "parallel":
            self.hid_hint.setText(
                "采集端按设备序号分配 VirtualHid 鼠标。请在采集电脑安装 VirtualHid 驱动，"
                "并在 MouseMux V3 中开启 Multiplex 和本机 Web SDK。")
            self.hid_hint.setVisible(True)
        else:
            self.hid_hint.setVisible(False)
            self.hid_hint.setText("")

    def _sync_click_mode(self) -> None:
        """不点启动器按钮时，选点法没意义，置灰但保留值。"""
        self.cbo_click_mode.setEnabled(self.chk_click_launcher.isChecked())

    def _rebuild_slots(self) -> None:
        clear_layout(self.launch_layout)
        game = self.current
        if game is None:
            return
        slots = game.launch.slots if game.launch is not None else []
        if not slots:
            self.launch_layout.addWidget(_hint_label(
                "还没配入口：会按内置通用词点一下。要精确指定就加一条。"))
            return
        for index, name in enumerate(slots):
            self.launch_layout.addWidget(self._slot_row(index, name))

    def _slot_row(self, index: int, name: str) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(10, 6, 10, 6)
        line.setSpacing(8)
        num = QLabel(f"{index + 1}")
        num.setObjectName("Dim")
        line.addWidget(num)
        label = QLabel(f"开「{name}」")
        label.setWordWrap(True)
        line.addWidget(label, 1)
        up = QPushButton("上移")
        up.setObjectName("Compact")
        up.setFixedHeight(26)
        up.setMinimumWidth(52)
        up.setEnabled(index > 0)
        up.clicked.connect(lambda _c=False, i=index: self._move_slot(i, -1))
        line.addWidget(up)
        down = QPushButton("下移")
        down.setObjectName("Compact")
        down.setFixedHeight(26)
        down.setMinimumWidth(52)
        down.setEnabled(index < len(self.current.launch.slots) - 1)
        down.clicked.connect(lambda _c=False, i=index: self._move_slot(i, 1))
        line.addWidget(down)
        btn = QPushButton("移除")
        btn.setObjectName("Compact")
        btn.setFixedHeight(26)
        btn.clicked.connect(lambda _c=False, i=index: self._remove_slot(i))
        line.addWidget(btn)
        row.setStyleSheet("background: rgba(255,255,255,0.04); border-radius: 8px;")
        return row

    def _ensure_launch(self) -> LaunchSetting:
        game = self.current
        if game.launch is None:
            game.launch = LaunchSetting()
        return game.launch

    def _append_slots(self, names: list[str]) -> None:
        if self.current is None:
            return
        slots = self._ensure_launch().slots
        added = 0
        for name in names:
            if name and name not in slots:
                slots.append(name)
                added += 1
        if not added:
            return
        self.current.updated = now_iso()
        self._rebuild_slots()
        self._refresh_launch_hint()
        self.changed.emit()

    def _add_slot(self) -> None:
        if self.current is None:
            return
        raw = self.f_slot.text().strip()
        if not raw:
            return
        # 一次框选进来好几个（比如「1号客户端2号客户端」）也要能拆开
        names = LaunchSetting.split_buttons(raw)
        if len(names) <= 1:
            names = _split_slot_names(raw)
        self.f_slot.clear()
        self._append_slots([n for n in names if n])

    def _remove_slot(self, index: int) -> None:
        if self.current is None or self.current.launch is None:
            return
        slots = self.current.launch.slots
        if not 0 <= index < len(slots):
            return
        slots.pop(index)
        self.current.updated = now_iso()
        self._rebuild_slots()
        self._refresh_launch_hint()
        self.changed.emit()

    def _move_slot(self, index: int, delta: int) -> None:
        if self.current is None or self.current.launch is None:
            return
        slots = self.current.launch.slots
        target = index + delta
        if not (0 <= index < len(slots) and 0 <= target < len(slots)):
            return
        slots[index], slots[target] = slots[target], slots[index]
        self.current.updated = now_iso()
        self._rebuild_slots()
        self.changed.emit()

    def _on_window_title_edited(self) -> None:
        """窗口标题改了：存进 launch（**不写 launch.json**，只给 studio 找窗口用）。"""
        if self._loading or self.current is None:
            return
        launch = self._ensure_launch()
        launch.window_title = self.f_window_title.text().strip()
        self.current.updated = now_iso()
        self._refresh_window_title_hint()
        self.changed.emit()

    def _refresh_window_title_hint(self) -> None:
        game = self.current
        if game is None:
            return
        explicit = (game.launch.window_title if game.launch else "") or ""
        if explicit:
            hwnd = 0
            try:
                from .picker import find_game_window
                hint = game.window_hint()
                hwnd = find_game_window(hint, allow_launcher=True)
                shown = "找得到" if hwnd else "现在找不到"
                self.window_title_hint.setText(
                    f"拾取时按「{hint}」找窗口：{shown}。"
                    "（这项只给 studio 找窗口用，不会写进 launch.json）")
            except Exception:  # noqa: BLE001 —— 列窗口失败不该影响表单
                self.window_title_hint.setText(
                    f"拾取时按「{hint}」找窗口。（这项只给 studio 找窗口用）")
        else:
            self.window_title_hint.setText(
                f"留空 = 按游戏名「{game.name}」找窗口。\n"
                "游戏窗口标题和游戏名不一样时（很常见），这里必须填窗口上那几个字。")

    def _pick_window_size(self) -> None:
        from PySide6.QtCore import QSignalBlocker
        from .picker import CaptureError
        from .window_size_picker import pick_client_size

        game = self.current
        if game is None:
            return
        try:
            size = pick_client_size(self)
        except CaptureError as exc:
            self.notify.emit(str(exc), "warn")
            return
        if size is None or self.current is not game:
            return
        width, height = size
        min_w, max_w = self.f_w.minimum(), self.f_w.maximum()
        min_h, max_h = self.f_h.minimum(), self.f_h.maximum()
        if not (min_w <= width <= max_w and min_h <= height <= max_h):
            self.notify.emit(f"拾取到 {width}×{height}，脚本参考尺寸支持宽 {min_w}–{max_w}、高 {min_h}–{max_h}。", "warn")
            return
        count = game.rescale(width, height)
        launch = self._ensure_launch()
        launch.follow_window_size = True
        launch.window_size = None
        with QSignalBlocker(self.f_w), QSignalBlocker(self.f_h):
            self.f_w.setValue(width)
            self.f_h.setValue(height)
        self._sync_window_size()
        self._rebuild_list()
        game.updated = now_iso()
        self._after_resolution_change()
        self.notify.emit(f"参考尺寸 {width}×{height}，已换算 {count} 处坐标；运行时跟随当前界面。", "ok")

    def _pick_window_title(self) -> None:
        """列出当前可见窗口，点一个填进「游戏窗口标题」。"""
        from .picker import describe_visible_windows, find_game_window

        listing = describe_visible_windows(16)
        dialog = QDialog(self)
        dialog.setWindowTitle("选游戏窗口")
        dialog.setMinimumWidth(460)
        box = QVBoxLayout(dialog)
        box.addWidget(_hint_label(
            "下面是当前看得见的窗口。点游戏那个——填进来的是它的标题。\n"
            "填完 studio 就会按这个标题找窗口，框选/拾取才能用。"))
        from PySide6.QtWidgets import QListWidget
        listing_widget = QListWidget()
        titles: list[str] = []
        for line in listing.splitlines():
            text = line.strip().lstrip("·").strip()
            if not text or text.startswith("……"):
                continue
            # "标题　1280×720" → 只留标题
            title = text.rsplit("　", 1)[0].strip()
            if title:
                titles.append(title)
                listing_widget.addItem(text)
        box.addWidget(listing_widget, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("用这个")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        listing_widget.itemDoubleClicked.connect(lambda _i: dialog.accept())
        if dialog.exec() != QDialog.Accepted:
            return
        row = listing_widget.currentRow()
        if not 0 <= row < len(titles):
            return
        self.f_window_title.setText(titles[row])
        self._on_window_title_edited()
        hwnd = find_game_window(self.f_window_title.text(), allow_launcher=True)
        self.notify.emit(
            f"已把窗口标题设为「{titles[row]}」" + ("，现在能找到这个窗口" if hwnd
                                              else "，但当前找不到这个窗口"),
            "ok" if hwnd else "warn")

    def _refresh_launch_hint(self) -> None:
        game = self.current
        if game is None:
            return
        launch = game.launch or LaunchSetting()
        if not launch.as_dict():
            self.launch_hint.setText(
                "现在全是默认值，不会生成 launch.json；改动任意一项就会开始推送。")
            return
        parts = []
        if launch.stop_page:
            parts.append("空闲时停在拾取页面")
        if launch.task_flow:
            parts.append(f"接单后继续：{launch.task_flow}")
        parts.append(f"要开 {len(launch.slots)} 个：" + "、".join(launch.slots)
                     if launch.slots else "入口：内置通用词")
        parts.append("点启动器按钮" if launch.click_launcher else "不点启动器按钮")
        if launch.click_launcher and launch.click_mode != "auto":
            parts.append(f"用{launch.CLICK_LABELS.get(launch.click_mode, launch.click_mode)}")
        if not launch.check_after_click:
            parts.append("点完不核对")
        if not launch.prefer_launcher:
            parts.append("直接启动本体")
        parts.append(f"等窗口 {launch.launch_timeout_s:.0f} 秒")
        if launch.follow_window_size:
            parts.append("窗口跟随当前界面")
        elif launch.window_size is not None:
            parts.append(f"窗口固定 {launch.window_size[0]}×{launch.window_size[1]}")
        self.launch_hint.setText("推送时另附 launch.json —— " + " · ".join(parts))

    def _apply_launch(self) -> None:
        if self._loading or self.current is None:
            return
        game = self.current
        launch = self._ensure_launch()
        launch.click_launcher = self.chk_click_launcher.isChecked()
        launch.check_after_click = self.chk_check.isChecked()
        launch.click_mode = self.cbo_click_mode.currentData() or "auto"
        launch.launch_timeout_s = float(self.spin_timeout.value())
        launch.prefer_launcher = self.chk_prefer_launcher.isChecked()
        launch.prewarm_flow = self.cbo_prewarm_flow.currentData() or ""
        launch.task_flow = self.cbo_task_flow.currentData() or ""
        if launch.prewarm_flow or launch.task_flow or launch.stop_page:
            launch.phase_configured = True
        launch.required_fields = list(dict.fromkeys(
            s.strip().lower() for s in self.f_launch_required_fields.text().replace("，", ",").split(",")
            if s.strip()))
        launch.window_size = self._window_size_value()
        launch.follow_window_size = self.cbo_window_size.currentData() == "follow"
        launch.hid_mode = self.cbo_hid_mode.currentData() or "off"
        self._sync_click_mode()
        self._sync_hid_hint()
        game.updated = now_iso()
        self._refresh_launch_hint()
        self.changed.emit()

    def _window_size_value(self) -> tuple[int, int] | None:
        """当前选的窗口尺寸；``(0, 0)``（不固定）返回 None。"""
        data = self.cbo_window_size.currentData()
        if data == "custom":
            width = int(self.spin_size_w.value())
            height = int(self.spin_size_h.value())
            return (width, height) if width and height else None
        if not isinstance(data, (list, tuple)) or len(data) != 2:
            return None
        width, height = int(data[0]), int(data[1])
        if not width or not height:
            return None
        return width, height

    def _on_window_size_changed(self, _index: int) -> None:
        """下拉换了尺寸：同步两个数字框，并写回 launch。"""
        custom = self.cbo_window_size.currentData() == "custom"
        self.spin_size_w.setVisible(custom)
        self.spin_size_h.setVisible(custom)
        data = self.cbo_window_size.currentData()
        if isinstance(data, (list, tuple)) and len(data) == 2:
            for spin, value in ((self.spin_size_w, data[0]), (self.spin_size_h, data[1])):
                spin.blockSignals(True)
                if value:
                    spin.setValue(int(value))
                spin.blockSignals(False)
        elif custom:
            # 切到"自定义"时给个合理起点，别让用户从 320 开始点
            if self.spin_size_w.value() <= LaunchSetting.SIZE_LIMITS[0][0]:
                self.spin_size_w.setValue(1280)
            if self.spin_size_h.value() <= LaunchSetting.SIZE_LIMITS[1][0]:
                self.spin_size_h.setValue(720)
        self._apply_launch()

    def _on_window_size_spin(self, _value: int) -> None:
        """自定义尺寸的数字框改了。"""
        if self.cbo_window_size.currentData() != "custom":
            return
        self._apply_launch()

    def _sync_window_size(self) -> None:
        """把 game.launch.window_size 回填到界面。"""
        launch = (self.current.launch if self.current else None) or LaunchSetting()
        size = launch.window_size
        self.cbo_window_size.blockSignals(True)
        if launch.follow_window_size:
            index = self.cbo_window_size.findData("follow")
        elif size is None:
            index = self.cbo_window_size.findData([0, 0])
        else:
            index = self.cbo_window_size.findData([size[0], size[1]])
        if index < 0:
            # 不在常用列表里 → 切到"自定义"并填上
            index = self.cbo_window_size.findData("custom")
            self.cbo_window_size.setCurrentIndex(index)
            for spin, value in ((self.spin_size_w, size[0]), (self.spin_size_h, size[1])):
                spin.blockSignals(True)
                spin.setValue(int(value))
                spin.blockSignals(False)
        else:
            self.cbo_window_size.setCurrentIndex(index)
        self.cbo_window_size.blockSignals(False)
        custom = self.cbo_window_size.currentData() == "custom"
        self.spin_size_w.setVisible(custom)
        self.spin_size_h.setVisible(custom)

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
        # 分辨率变了 → **所有坐标跟着按比例换算**。
        # 不换算的话键位/积木/区域全部超界，引擎会拒绝加载整份脚本。
        new_w, new_h = self.f_w.value(), self.f_h.value()
        if (new_w, new_h) != (game.width, game.height):
            self._change_resolution(game, (new_w, new_h))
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

    def _change_resolution(self, game: Game, new_size: tuple[int, int]) -> None:
        """改分辨率：比例换算 / 按锚点标定 / 不换算，三选一。

        默认是**比例换算**——游戏画面等比拉伸铺满窗口时它就是精确的
        （实测 0.5~2.6px，只有取整量级）。但游戏也可能重新排版：
        按钮到右边距不变、整块菜单整体平移、某个按钮单独挪了位置，
        这时纯比例会系统性偏掉，所以才留「先标定」这个口子。
        """
        new_w, new_h = int(new_size[0]), int(new_size[1])
        old = (int(game.width), int(game.height))
        box = QMessageBox(self)
        box.setWindowTitle("分辨率变了，要换算坐标吗")
        box.setIcon(QMessageBox.Question)
        box.setText(f"分辨率 {old[0]}×{old[1]} → {new_w}×{new_h}。\n\n"
                    "游戏里所有坐标（键位、积木里的点、流程里的区域）都会按比例\n"
                    f"换算一遍（x×{new_w / max(1, old[0]):.3f}、"
                    f"y×{new_h / max(1, old[1]):.3f}）。")
        box.setInformativeText(
            "游戏的画面是等比拉伸铺满窗口的，所以按比例换算后位置就是准的，\n"
            "不用重新拾取——直接点「是」即可。\n\n"
            "✓ 只在这些情况下才需要「先标定」：\n"
            "   · 游戏在这个分辨率下**重新排版**了（按钮位置不是等比缩的）\n"
            "   · 改完发现某个按钮就是点不中\n\n"
            "标定 = 在游戏里点几个按钮，让 studio 量出真实的缩放/平移，\n"
            "并报出「误差多少像素」。标定过的锚点会存进游戏配置，"
            "下次改分辨率直接复用。")
        btn_prop = box.addButton("是，按比例换算", QMessageBox.YesRole)
        btn_cal = box.addButton("先标定…", QMessageBox.ActionRole)
        btn_no = box.addButton("不换算", QMessageBox.NoRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(btn_prop)
        box.exec()
        clicked = box.clickedButton()

        if clicked is btn_cal:
            model = self._run_calibration(game, old, (new_w, new_h))
            if model is None:
                return                    # 用户取消了标定，分辨率都不改
            count = self._rescale_with(game, model, (new_w, new_h))
            self.notify.emit(
                f"分辨率改成 {new_w}×{new_h}，按 {count} 处坐标换好了"
                f"（{model.describe()}）", "ok")
            return
        if clicked is btn_prop:
            count = game.rescale(new_w, new_h)
            game.updated = now_iso()
            self._after_resolution_change()
            self.notify.emit(f"分辨率改成 {new_w}×{new_h}，已换算 {count} 处坐标", "ok")
            self.changed.emit()
            return
        if clicked is btn_no:
            game.width, game.height = new_w, new_h
            game.updated = now_iso()
            self.notify.emit(
                f"分辨率改成 {new_w}×{new_h}（**没有换算坐标**，"
                "超界的坐标会让引擎拒绝加载）", "warn")
            self.changed.emit()
            return
        # 取消：把输入框里的分辨率退回原来的值，别显示一个没生效的数字
        self._loading = True
        try:
            self.f_w.setValue(old[0])
            self.f_h.setValue(old[1])
        finally:
            self._loading = False

    def _run_calibration(self, game: Game, old: tuple[int, int],
                         new: tuple[int, int]):
        """打开标定框，返回换算函数；用户取消/截不到图返回 ``None``。

        **先看有没有存下来的锚点**：标定过一次之后，锚点说的就是
        "这个按钮在旧画面和新画面各在哪"，只要这次的分辨率对得上，
        直接复用、不用再点一遍。复用失败（锚点不够、残差太大）才弹框。
        """
        saved = list(getattr(game, "calibration", []) or [])
        if saved:
            from .calibration import reuse_saved
            model = reuse_saved(saved, old, new)
            if model is not None:
                self.notify.emit(
                    f"用上次标定存的 {len(saved)} 个锚点直接换算（{model.describe()}）", "ok")
                return model
        try:
            from .calib_dialog import open_calibration
        except ImportError:
            return None
        from PySide6.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return open_calibration(self, game, old, new)
        finally:
            QApplication.restoreOverrideCursor()

    def _rescale_with(self, game: Game, model, new_size: tuple[int, int]) -> int:
        """用标定出来的换算函数改分辨率（比纯比例多认缩放/平移/切变）。"""
        from .calibration import convert_value

        new_w, new_h = int(new_size[0]), int(new_size[1])
        game.width, game.height = new_w, new_h
        changed = 0
        for binding in game.keys:
            if binding.kind != "coords":
                continue
            binding.x, binding.y = model.apply_int(binding.x, binding.y, new_w, new_h)
            changed += 1
        for name, value in list(game.coord_keys.items()):
            if isinstance(value, (list, tuple)) and len(value) == 2:
                game.coord_keys[name] = list(model.apply_int(value[0], value[1], new_w, new_h))
                changed += 1
        for block in game.blocks:
            changed += _calibrate_steps(block.steps, model, new_w, new_h)
        policies = [game.redaction]
        for items in [*(flow.items for flow in game.flows), *(flow.floating for flow in game.flows),
                      *game.fragments.values()]:
            policies.extend(item["redaction"] for item in items if isinstance(item, dict) and "redaction" in item)
        for policy in [*policies, *(child for p in policies for child in p.get("by_file", {}).values())]:
            for zone in policy.get("regions", []):
                zone["region"] = convert_value(zone["region"], model, new_w, new_h)
                changed += 1
        for flow in game.flows:
            for item in flow.items:
                ovr = item.get("overrides")
                if not isinstance(ovr, dict):
                    continue
                for key in ("region", "crop"):
                    if ovr.get(key):
                        ovr[key] = convert_value(ovr[key], model, new_w, new_h)
                        changed += 1
                if isinstance(ovr.get("offset"), (list, tuple)):
                    ovr["offset"] = list(model.apply_int(ovr["offset"][0], ovr["offset"][1]))
                    changed += 1
        for entry in game.dismiss:
            if not isinstance(entry, dict):
                continue
            inner = entry.get("match") if isinstance(entry.get("match"), dict) else entry
            if inner.get("region"):
                inner["region"] = convert_value(inner["region"], model, new_w, new_h)
                changed += 1
            for key in ("tap_region", "tap"):
                if entry.get(key):
                    entry[key] = convert_value(entry[key], model, new_w, new_h)
                    changed += 1
        launch = getattr(game, "launch", None)
        if launch is not None and launch.window_size is not None:
            launch.window_size = (new_w, new_h)
        game.updated = now_iso()
        self._after_resolution_change()
        self.changed.emit()
        return changed

    def _after_resolution_change(self) -> None:
        """改完分辨率只刷新**受影响的显示**，不整个重建界面。

        重建会把用户正在填的表单洗掉。
        """
        self._refresh_launch_hint()
        self._rebuild_dismiss()
        self._rebuild_rules()
        self._refresh_stats()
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
