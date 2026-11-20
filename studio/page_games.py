"""页面 2：游戏管理。每个游戏一份独立配置（包名、分辨率、按键、积木、流程）。"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QScrollArea, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from . import themes
from .model import (FailureSetting, Game, LaunchSetting, Match, new_id, now_iso,
                    slugify, unique_key)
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


def _dismiss_action_label(entry: dict) -> str:
    """把一条 dismiss 规则的动作翻成人话，跟引擎 _parse_dismiss 的四种写法对齐。"""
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

        # 弹窗处理：定位找不到东西之前，先按顺序试一遍这里，命中就关掉它
        dis = Card("弹窗处理",
                   "每次找东西失败，先按顺序试这里的规则，命中就关掉再重试。"
                   "最多连关 3 个；公告这类位置乱跳的建议用 ESC 关")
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
        for caption, data in (("点这个字", "tap"), ("按 ESC", "esc"),
                              ("按返回键", "back"), ("按 Home", "home")):
            self.dis_act.addItem(caption, data)
        self.dis_act.setToolTip(
            "点这个字：点 OCR 命中的文字本身（按钮文字要选得够特别，别只写「确定」）\n"
            "按 ESC / 返回键 / Home：适合按钮位置乱跳的公告弹窗，比点坐标稳")
        btn_dis_add = QPushButton("＋ 添加")
        btn_dis_add.clicked.connect(self._add_dismiss)
        dis_add.addWidget(self.dis_text, 0, 0)
        dis_add.addWidget(self.dis_act, 0, 1)
        dis_add.addWidget(btn_dis_add, 0, 2)
        preset_row = QHBoxLayout()
        preset_hint = QLabel("常用一键加：")
        preset_hint.setObjectName("Muted")
        preset_row.addWidget(preset_hint)
        for caption, text, action in DISMISS_PRESETS:
            btn = QPushButton(caption)
            btn.setObjectName("Ghost")
            btn.setFixedHeight(26)
            btn.clicked.connect(lambda _c=False, t=text, a=action: self._preset_dismiss(t, a))
            preset_row.addWidget(btn)
        preset_row.addStretch(1)
        dis.add_layout(preset_row)
        dis.add_layout(dis_add)

        # 突发失败策略：整条流连着崩、画面异常时怎么兜底。
        # 跟单步 on_missing 是两回事——那是某一步找不到，这里是整条流崩了。
        dis.add(Separator())
        fail_title = QLabel("采集时突发失败怎么办")
        fail_title.setStyleSheet("font-weight: 600;")
        dis.add(fail_title)
        fail_hint = QLabel(
            "单独存一份 failure.json，推送时跟流程一起发，采集端优先读它——"
            "改弹窗/兜底不用重发整个流程，flow.json 里也照带一份给老版本用。")
        fail_hint.setObjectName("Dim")
        fail_hint.setWordWrap(True)
        dis.add(fail_hint)

        fail_row = QHBoxLayout()
        fail_row.setSpacing(8)
        self.chk_abort = QCheckBox("整条流连续失败就停")
        self.spin_abort = SafeSpinBox()
        self.spin_abort.setRange(1, 10)
        self.spin_abort.setValue(2)
        self.spin_abort.setFixedWidth(60)
        self.chk_relaunch = QCheckBox("先回桌面重进游戏再重跑")
        self.spin_relaunch = SafeSpinBox()
        self.spin_relaunch.setRange(1, 5)
        self.spin_relaunch.setValue(1)
        self.spin_relaunch.setFixedWidth(60)
        fail_row.addWidget(self.chk_abort)
        fail_row.addWidget(QLabel("连挂"))
        fail_row.addWidget(self.spin_abort)
        fail_row.addWidget(QLabel("步"))
        fail_row.addSpacing(12)
        fail_row.addWidget(self.chk_relaunch)
        fail_row.addWidget(QLabel("最多重来"))
        fail_row.addWidget(self.spin_relaunch)
        fail_row.addWidget(QLabel("轮"))
        fail_row.addStretch(1)
        dis.add_layout(fail_row)

        guard_row = QHBoxLayout()
        guard_row.setSpacing(8)
        guard_hint = QLabel("采集前自检：")
        guard_hint.setObjectName("Muted")
        guard_row.addWidget(guard_hint)
        self.chk_guard_blank = QCheckBox("黑屏")
        self.chk_guard_blank.setToolTip("整屏几乎全黑或全白：游戏挂了/没渲染，先停了报出来，别录一堆废图")
        self.chk_guard_frozen = QCheckBox("画面卡住")
        self.chk_guard_frozen.setToolTip("连拍多张一模一样：卡在加载或卡死，先停了报出来")
        self.spin_frozen = SafeSpinBox()
        self.spin_frozen.setRange(2, 20)
        self.spin_frozen.setValue(3)
        self.spin_frozen.setFixedWidth(60)
        self.chk_guard_empty = QCheckBox("OCR 一个字都认不出")
        self.chk_guard_empty.setToolTip(
            "整张图没有识别到任何文字：多半是分辨率不对或被遮挡。\n"
            "注意：纯画面页（没有文字的场景）也会命中，按需开")
        guard_row.addWidget(self.chk_guard_blank)
        guard_row.addWidget(self.chk_guard_frozen)
        guard_row.addWidget(QLabel("连拍"))
        guard_row.addWidget(self.spin_frozen)
        guard_row.addWidget(QLabel("张一样"))
        guard_row.addWidget(self.chk_guard_empty)
        guard_row.addStretch(1)
        dis.add_layout(guard_row)
        self.detail_layout.addWidget(dis)
        # 信号在卡片建好之后再接：_build_detail 里上面那段是「游戏信息」，
        # 失败策略的控件到这里才存在
        for check in (self.chk_abort, self.chk_relaunch, self.chk_guard_blank,
                      self.chk_guard_frozen, self.chk_guard_empty):
            check.toggled.connect(self._apply_failure)
        for spin in (self.spin_abort, self.spin_relaunch, self.spin_frozen):
            spin.valueChanged.connect(self._apply_failure)

        # 启动方式：按游戏记一份，推 launch.json 热更，**不写进 flow.json**
        launch = Card("启动方式",
                      "这个游戏怎么启动。按游戏存一份，可单独热更——"
                      "换了版本按钮文字变了，推一次 launch.json 就行，不用重发流程")
        launch.add(_hint_label(
            "采集端那台机器的游戏路径（game_exe/launcher）不在这里配：那是机器的属性，"
            "换台机器就不一样。这里只管跨机器通用的部分。"))
        self.f_buttons = QLineEdit()
        self.f_buttons.setPlaceholderText("开始游戏；进入游戏；启动游戏")
        cap = QLabel("进游戏按钮文字")
        cap.setObjectName("Muted")
        launch.add(cap)
        launch.add(self.f_buttons)
        launch.add(_hint_label(
            "填启动器上真正显示的那几个字，按优先级用「；」或「,」分开。"
            "界面上叫什么就写什么——「开始游戏」「进入江湖」「登 录」都行，"
            "不限于某个说法。留空 = 用内置通用词。"))

        # 账号位：每个启动器叫法都不一样（1号客户端 / 2号 / 一号 / 甲服…），
        # 所以不写死数字，让人直接填界面上那几个字。
        self.f_client = QLineEdit()
        self.f_client.setPlaceholderText("留空 = 随便点第一个；例如 2号  或  二号  或  角色B")
        cap2 = QLabel("要开哪一个（可留空）")
        cap2.setObjectName("Muted")
        launch.add(cap2)
        launch.add(self.f_client)
        launch.add(_hint_label(
            "启动器上有多个账号位时，填上你要的那个位子上显示的字，"
            "多个候选用「；」分开。命中不了就按顺序点第一个。"
            "只有一个按钮的游戏留空即可。"))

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

        self.chk_click_launcher = QCheckBox("走启动器时点按钮")
        self.chk_click_launcher.setToolTip(
            "少数启动器自己会进游戏，那就关掉这个。\n"
            "反之（绝大多数情况）要勾上，否则会卡在启动器界面。")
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
        for widget in (self.f_buttons, self.f_client):
            widget.editingFinished.connect(self._apply_launch)
        self.spin_timeout.valueChanged.connect(self._apply_launch)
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
        self._rebuild_advance()
        self._rebuild_dismiss()
        self._load_failure(game)
        self._load_launch(game)

    def _set_enabled(self, value: bool) -> None:
        for widget in (self.f_name, self.f_key, self.f_package, self.f_activity,
                       self.f_w, self.f_h, self.f_icon, self.f_note, self.f_servers,
                       self.f_game_id, self.dis_text, self.dis_act, self.f_buttons):
            widget.setEnabled(value)
        for widget in (self.chk_abort, self.chk_relaunch, self.chk_guard_blank,
                       self.chk_guard_frozen, self.chk_guard_empty,
                       self.chk_click_launcher, self.chk_prefer_launcher):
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
    # 弹窗处理（game.dismiss）
    # ------------------------------------------------------------------
    def _rebuild_dismiss(self) -> None:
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
        label = QLabel(f"看到「{text}」" if text else "看到（未填文字）")
        line.addWidget(label, 1)
        action = _dismiss_action_label(entry)
        act = QLabel(action)
        act.setObjectName("Dim")
        line.addWidget(act)
        up = QPushButton("↑")
        up.setObjectName("Ghost")
        up.setFixedSize(26, 26)
        up.setEnabled(index > 0)
        up.clicked.connect(lambda _c=False, i=index: self._move_dismiss(i, -1))
        line.addWidget(up)
        down = QPushButton("↓")
        down.setObjectName("Ghost")
        down.setFixedSize(26, 26)
        down.setEnabled(index < len(self.current.dismiss) - 1)
        down.clicked.connect(lambda _c=False, i=index: self._move_dismiss(i, 1))
        line.addWidget(down)
        btn = QPushButton("移除")
        btn.setObjectName("Ghost")
        btn.setFixedHeight(26)
        btn.clicked.connect(lambda _c=False, i=index: self._remove_dismiss(i))
        line.addWidget(btn)
        row.setStyleSheet("background: rgba(255,255,255,0.04); border-radius: 8px;")
        return row

    def _append_dismiss(self, entry: dict) -> None:
        game = self.current
        if game is None:
            return
        game.dismiss.append(entry)
        game.updated = now_iso()
        self._rebuild_dismiss()
        self.changed.emit()

    def _dismiss_entry(self, text: str, action: str) -> dict:
        """按动作拼一条 dismiss 规则。

        写法和引擎 ``rules._parse_dismiss`` 对齐（实测过的，不是照文档抄的）：

        * 点文字本身 → **裸 match** ``{"by": "ocr", "text": ...}``
          （不能写成 ``{"match": {...}}``：引擎会把整个 dict 当裸 match 解析，
          取不到 ``by`` 直接报错，整份脚本加载失败）
        * ``{"match": {...}, "press": "esc"}`` 走模拟器映射键
        * ``{"match": {...}, "key": "back"|"home"}`` 走安卓按键（**只能这两个**）
        * ``{"match": {...}, "tap": [x, y]}`` 绝对**整数像素**坐标

        ``match`` 之外不能再加任何键，注释 ``"//"`` 也不行。
        """
        match = {"by": "ocr", "text": text}
        if action == "tap":
            return match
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
    # 突发失败策略（game.failure）
    # ------------------------------------------------------------------
    def _load_failure(self, game: Game) -> None:
        failure = game.failure or FailureSetting()
        self._loading = True
        try:
            self.chk_abort.setChecked(failure.abort_after > 0)
            self.spin_abort.setValue(max(1, failure.abort_after or 2))
            self.chk_relaunch.setChecked(failure.relaunch)
            self.spin_relaunch.setValue(max(1, failure.relaunch_rounds))
            self.chk_guard_blank.setChecked(failure.guard_blank)
            self.chk_guard_frozen.setChecked(failure.guard_frozen)
            self.spin_frozen.setValue(max(2, failure.frozen_frames))
            self.chk_guard_empty.setChecked(failure.guard_empty_ocr)
        finally:
            self._loading = False
        self._sync_failure_enabled()

    def _sync_failure_enabled(self) -> None:
        abort = self.chk_abort.isChecked()
        self.spin_abort.setEnabled(abort)
        self.chk_relaunch.setEnabled(abort)
        self.spin_relaunch.setEnabled(abort and self.chk_relaunch.isChecked())
        self.spin_frozen.setEnabled(self.chk_guard_frozen.isChecked())

    def _apply_failure(self) -> None:
        if self._loading or self.current is None:
            return
        game = self.current
        self._sync_failure_enabled()
        game.failure = FailureSetting(
            abort_after=self.spin_abort.value() if self.chk_abort.isChecked() else 0,
            relaunch=self.chk_relaunch.isChecked(),
            relaunch_rounds=self.spin_relaunch.value(),
            guard_blank=self.chk_guard_blank.isChecked(),
            guard_frozen=self.chk_guard_frozen.isChecked(),
            guard_empty_ocr=self.chk_guard_empty.isChecked(),
            frozen_frames=self.spin_frozen.value(),
        )
        game.updated = now_iso()
        self.changed.emit()

    # ------------------------------------------------------------------
    # 启动方式（game.launch，推 launch.json，不进 flow.json）
    # ------------------------------------------------------------------
    def _load_launch(self, game: Game) -> None:
        launch = game.launch or LaunchSetting()
        self._loading = True
        try:
            self.f_buttons.setText("；".join(launch.launch_buttons))
            self.f_client.setText(launch.client_slot)
            self.spin_timeout.setValue(int(round(launch.launch_timeout_s)))
            self.chk_click_launcher.setChecked(launch.click_launcher)
            self.chk_prefer_launcher.setChecked(launch.prefer_launcher)
            self.chk_check.setChecked(launch.check_after_click)
        finally:
            self._loading = False
        self._refresh_launch_hint()

    def _refresh_launch_hint(self) -> None:
        game = self.current
        if game is None:
            return
        launch = game.launch or LaunchSetting()
        if not launch.as_dict():
            self.launch_hint.setText(
                "现在全是默认值，不会生成 launch.json；改动任意一项就会开始推送。")
            return
        buttons = "、".join(launch.launch_buttons) if launch.launch_buttons else "内置通用词"
        parts = [f"按钮：{buttons}"]
        if launch.client_slot.strip():
            parts.append(f"认「{launch.client_slot.strip()}」那个位子")
        parts.append("点启动器按钮" if launch.click_launcher else "不点启动器按钮")
        if not launch.check_after_click:
            parts.append("点完不核对")
        if not launch.prefer_launcher:
            parts.append("直接启动本体")
        parts.append(f"等窗口 {launch.launch_timeout_s:.0f} 秒")
        self.launch_hint.setText("推送时另附 launch.json —— " + " · ".join(parts))

    def _apply_launch(self) -> None:
        if self._loading or self.current is None:
            return
        game = self.current
        game.launch = LaunchSetting(
            launch_buttons=LaunchSetting.split_buttons(self.f_buttons.text()),
            client_slot=self.f_client.text().strip(),
            click_launcher=self.chk_click_launcher.isChecked(),
            check_after_click=self.chk_check.isChecked(),
            launch_timeout_s=float(self.spin_timeout.value()),
            prefer_launcher=self.chk_prefer_launcher.isChecked(),
        )
        game.updated = now_iso()
        self._refresh_launch_hint()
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
