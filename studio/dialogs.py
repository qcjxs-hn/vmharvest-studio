"""积木编辑器：编辑一块积木的步骤（点开背包 / 截图 / 关面板）。

这是「每块积木怎么开」的地方。流程页只负责「开哪几块」。
所有字段都跟 vmharvest 的 ``Step`` 一一对应，保存后导出即可执行。
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sys
import unicodedata
from dataclasses import replace

from PySide6.QtCore import QPoint, QRect, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
                               QGridLayout,
                                QTabWidget, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QScrollArea,
                               QSpinBox, QSplitter, QVBoxLayout, QWidget)

from .advanced_presets import RECIPES
from .recipe_editor import RecipeButton
from .scroll_options import ScrollOptionsButton
from .presets import STAGE_CHOICES
from . import themes
from .model import (ACTION_LABELS, Block, Game, Match, Match as MatchModel,
                    Step, _parse_dynamic, new_id, slugify, valid_step_timeout)
from .themes import KIND_COLORS, icon
from .widgets import (Card, clear_layout, EmptyState, hbox, Pill, SafeComboBox,
                      SafeDoubleSpinBox, SafeSpinBox, Separator)

ACTION_ORDER = [*RECIPES, "tap", "long_press", "shot", "swipe", "swipe_to", "scroll_shots",
                "wait", "key", "input", "check", "navigate", "report_stage"]


#: ``FlowItemDialog.result_patch()`` 可以写回流程项/片段成员的字段。
ITEM_PATCH_KEYS = (
    "label", "file", "_auto_shot_file", "after_wait", "on_missing", "crop", "masks",
    "redaction", "unless", "image_group", "fallback_text", "attempts", "when",
    "skip_if", "overrides", "dynamic",
)


def apply_item_patch(item: dict, patch: dict) -> None:
    """把流程项参数弹窗的补丁写回一个流程项或片段成员。"""
    for key in ITEM_PATCH_KEYS:
        if key in patch:
            item[key] = patch[key]
        else:
            item.pop(key, None)
    item["disabled"] = bool(patch.get("disabled", False))


def _stage_route_box(value, *, inherit=False):
    box = SafeComboBox()
    if inherit:
        box.addItem("用积木默认", "")
    for label, route in (("自动（跟随任务）", "auto"), ("PC（任务状态）", "pc"),
                         ("手机（设备心跳）", "mobile")):
        box.addItem(label, route)
    box.setCurrentIndex(max(0, box.findData(value)))
    return box


class StepRowWidget(QFrame):
    """步骤列表里的一行：序号 + 名称 + 定位方式 + 产出。"""

    def __init__(self, step: Step, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(8)
        num = QLabel(f"{index + 1:02d}")
        num.setObjectName("Dim")
        num.setFixedWidth(22)
        layout.addWidget(num)
        icon_label = QLabel()
        icon_label.setPixmap(icon("bolt" if step.action != "shot" else "layers",
                                  "#8B9AB5", 16).pixmap(16, 16))
        layout.addWidget(icon_label)
        name = QLabel(step.name)
        name.setObjectName("CardTitle")
        layout.addWidget(name, 1)
        if step.file:
            file_label = QLabel(step.file)
            file_label.setObjectName("Dim")
            layout.addWidget(file_label)
        if step.match is not None:
            kind = {"press": "键位", "ocr": "OCR", "coords": "坐标",
                    "key": "坐标键", "id": "控件"}.get(step.match.by, step.match.by)
            layout.addWidget(Pill(kind, KIND_COLORS.get(step.match.by, "#7B61FF")))
        if step.on_missing != "retry":
            layout.addWidget(Pill("跳过失败" if step.on_missing == "skip" else "失败即停",
                                  "#F59E0B" if step.on_missing == "skip" else "#EF4444"))


class MatchEditor(QWidget):
    """定位方式编辑器：切 by 时只显示相关字段。"""

    changed = Signal()

    def __init__(self, game: Game, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self.match: Match | None = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        self._row = 0
        self._widgets: list[QWidget] = []

    def bind(self, match: Match | None) -> None:
        self.match = match
        self._clear()
        if match is None:
            self._hide_all = True
            self.setVisible(False)
            return
        self.setVisible(True)
        self._hide_all = False

        self.by = SafeComboBox()
        for kind in ("press", "ocr", "coords", "key", "id"):
            label, _tip = MatchEditor.labels(kind)
            self.by.addItem(label, kind)
        index = max(0, self.by.findData(match.by))
        self.by.setCurrentIndex(index)
        self.by.setToolTip(MatchEditor.labels(match.by)[1])
        self.by.currentIndexChanged.connect(self._on_by_changed)
        self._add_row("定位方式", self.by)

        if match.by == "press":
            self.key = SafeComboBox()
            options = self.game.key_options()
            for action in options:
                binding = next((k for k in self.game.keys if k.action == action), None)
                self.key.addItem(f"{binding.label if binding else action}  ·  {action}", action)
            if match.key and match.key not in options:
                self.key.addItem(f"{match.key}（按键表里没有）", match.key)
            position = max(0, self.key.findData(match.key))
            self.key.setCurrentIndex(position)
            self.key.currentIndexChanged.connect(self._emit)
            self._add_row("按键", self.key)
            tip = QLabel("按 MuMu 里配好的键位操作，最快")
            tip.setObjectName("Dim")
            tip.setWordWrap(True)
            tip.setMinimumWidth(0)
            self._add_widget(tip)
        elif match.by == "ocr":
            self.text = QLineEdit(match.text)
            self.text.setPlaceholderText("要识别的文字，如「整理」")
            self.text.editingFinished.connect(self._emit)
            self._add_row("文字", _text_with_ocr_row(self, self.text, lambda: self.game))
            self.contains = QCheckBox("包含即可（不要求完全相同）")
            self.contains.setChecked(match.contains)
            self.contains.toggled.connect(self._emit)
            self._add_widget(self.contains)
            self.region = QLineEdit(",".join(str(v) for v in match.region) if match.region else "")
            self.region.setPlaceholderText("可选：left,top,right,bottom")
            self.region.editingFinished.connect(self._emit)
            self._add_row("限定区域", _region_row(self, self.region, self.game))
            self.score = SafeDoubleSpinBox()
            self.score.setRange(0.0, 1.0)
            self.score.setSingleStep(0.05)
            self.score.setValue(match.score_min)
            self.score.valueChanged.connect(self._emit)
            self._add_row("最低置信度", self.score)
        elif match.by == "coords":
            self.x = SafeSpinBox(); self.x.setRange(0, 9999); self.x.setValue(int(match.x or 0))
            self.y = SafeSpinBox(); self.y.setRange(0, 9999); self.y.setValue(int(match.y or 0))
            self.x.valueChanged.connect(self._emit)
            self.y.valueChanged.connect(self._emit)
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(6)
            line.addWidget(QLabel("X"))
            line.addWidget(self.x)
            line.addWidget(QLabel("Y"))
            line.addWidget(self.y)
            self._add_row("坐标", row)
            tip = QLabel(f"画面 {self.game.width}×{self.game.height}，从左上角算")
            tip.setObjectName("Dim")
            self._add_widget(tip)
        elif match.by == "key":
            self.keyname = QLineEdit(match.key)
            self.keyname.setPlaceholderText("坐标表里的键名，如 main_back_arrow")
            self.keyname.editingFinished.connect(self._emit)
            self._add_row("键名", self.keyname)
            known = ", ".join(self.game.coord_keys) or "（坐标表是空的）"
            tip = QLabel(f"已有坐标键：{known}")
            tip.setObjectName("Dim")
            tip.setWordWrap(True)
            self._add_widget(tip)
        elif match.by == "id":
            self.res_id = QLineEdit(match.resource_id)
            self.res_id.setPlaceholderText("com.example:id/button")
            self.res_id.editingFinished.connect(self._emit)
            self._add_row("控件 ID", self.res_id)

    @staticmethod
    def labels(kind: str) -> tuple[str, str]:
        return {
            "press": ("模拟器键位 (press)", "按模拟器里配好的键盘映射，最快"),
            "ocr": ("文字识别 (ocr)", "用 OCR 找文字再点，最稳但最慢"),
            "coords": ("屏幕坐标 (coords)", "固定坐标点按"),
            "key": ("坐标键 (key)", "从坐标表按键名取坐标，坐标集中维护"),
            "id": ("控件 ID (id)", "按 resource-id 找控件"),
        }.get(kind, (kind, ""))

    # --- 布局工具 -----------------------------------------------------
    def _add_row(self, label: str, widget: QWidget) -> None:
        caption = QLabel(label)
        caption.setObjectName("Muted")
        caption.setFixedWidth(78)
        self.grid.addWidget(caption, self._row, 0, Qt.AlignTop)
        self.grid.addWidget(widget, self._row, 1)
        self._row += 1
        self._widgets.extend([caption, widget])

    def _add_widget(self, widget: QWidget) -> None:
        self.grid.addWidget(widget, self._row, 0, 1, 2)
        self._row += 1
        self._widgets.append(widget)

    def _clear(self) -> None:
        for widget in self._widgets:
            # 不 setParent(None)：那会让控件变成游离顶层窗口，泄漏并拖垮界面
            widget.hide()
            widget.deleteLater()
        self._widgets = []
        self._row = 0

    # --- 事件 ---------------------------------------------------------
    def _on_by_changed(self) -> None:
        if self.match is None:
            return
        new_kind = self.by.currentData()
        m = self.match
        m.by = new_kind
        if new_kind == "press" and not m.key:
            options = self.game.key_options()
            m.key = options[0] if options else "bag"
        if new_kind == "ocr" and not m.text:
            m.text = ""
        if new_kind == "coords":
            m.x = m.x or 0
            m.y = m.y or 0
        self.bind(m)
        self.changed.emit()

    def _emit(self) -> None:
        if self.match is None:
            return
        m = self.match
        if m.by == "press" and hasattr(self, "key"):
            m.key = self.key.currentData() or m.key
        elif m.by == "ocr":
            m.text = self.text.text()
            m.contains = self.contains.isChecked()
            m.score_min = round(self.score.value(), 3)
            m.region = self._parse_region(self.region.text())
        elif m.by == "coords":
            m.x = self.x.value()
            m.y = self.y.value()
        elif m.by == "key":
            m.key = self.keyname.text().strip()
        elif m.by == "id":
            m.resource_id = self.res_id.text().strip()
        self.changed.emit()

    @staticmethod
    def _parse_region(text: str) -> list[int] | None:
        parts = [p.strip() for p in text.replace("，", ",").split(",") if p.strip()]
        if len(parts) != 4:
            return None
        try:
            values = [int(float(p)) for p in parts]
        except ValueError:
            return None
        if not (values[0] < values[2] and values[1] < values[3]):
            return None
        return values


class BlockEditor(QDialog):
    """编辑一块积木的全部内容。"""

    def __init__(self, game: Game, block: Block, parent: QWidget | None = None,
                 flow=None) -> None:
        super().__init__(parent)
        self.game = game
        self.block = block
        #: 从哪条流程打开的。只用它列出"跳转目标"的候选名字；
        #: 积木本身不属于流程，没有 flow 时下拉框退化成手输。
        self.flow = flow
        self.current_index = 0
        self.setWindowTitle(f"编辑积木 · {block.label}")
        self.setMinimumSize(980, 680)
        self.setModal(True)
        self._build()
        self._refresh_list()

    # ------------------------------------------------------------------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(10)
        icon_box = QLabel(self.block.icon)
        icon_box.setFixedSize(38, 38)
        icon_box.setAlignment(Qt.AlignCenter)
        color = QColor(self.block.color)
        icon_box.setStyleSheet(
            f"background: rgba({color.red()},{color.green()},{color.blue()},0.22);"
            f"border: 1px solid rgba({color.red()},{color.green()},{color.blue()},0.6);"
            "border-radius: 10px; font-size: 18px;")
        head.addWidget(icon_box)
        title = QLabel(self.block.label)
        title.setObjectName("PageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.pill_kind = Pill("", "#7B61FF")
        head.addWidget(self.pill_kind)
        outer.addLayout(head)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)

        # --- 左：基本属性 -----------------------------------------------
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.NoFrame)
        left_host = QWidget()
        left = QVBoxLayout(left_host)
        left.setContentsMargins(0, 0, 10, 0)
        left.setSpacing(12)

        general = Card("积木属性", "这一步「做什么、产什么」")
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(8)
        self.f_label = QLineEdit(self.block.label)
        self.f_key = QLineEdit(self.block.key)
        self.f_icon = QLineEdit(self.block.icon)
        self.f_icon.setMaxLength(2)
        self.f_icon.setFixedWidth(60)
        self.f_desc = QLineEdit(self.block.description)
        self.f_file = QLineEdit(self.block.file)
        self.f_file.setPlaceholderText("可选：产出的业务图，如 02_inventory.png")
        self.f_use = SafeComboBox()
        self.f_use.addItem("（不依赖其它积木）", "")
        for other in self.game.blocks:
            if other.key != self.block.key:
                self.f_use.addItem(f"{other.label} ({other.key})", other.key)
        index = self.f_use.findData(self.block.use)
        self.f_use.setCurrentIndex(max(0, index))
        self.f_color = SafeComboBox()
        for name, value in (("靛紫", "#7B61FF"), ("蓝", "#5B8DEF"), ("青", "#06B6D4"),
                            ("绿", "#22C55E"), ("橙", "#F59E0B"), ("粉", "#EC4899"),
                            ("红", "#EF4444"), ("灰", "#64748B")):
            self.f_color.addItem(name, value)
        self.f_color.setCurrentIndex(max(0, self.f_color.findData(self.block.color)))

        for row, (caption, widget) in enumerate((
                ("显示名称", self.f_label), ("积木 key", self.f_key),
                ("图标", self.f_icon), ("配色", self.f_color),
                ("说明", self.f_desc), ("产出图", self.f_file),
                ("先执行", self.f_use))):
            cap = QLabel(caption)
            cap.setObjectName("Muted")
            form.addWidget(cap, row, 0)
            form.addWidget(widget, row, 1)
        form.setColumnStretch(1, 1)
        general.add_layout(form)
        left.addWidget(general)

        cond = Card("完成判定", "OCR 能看到这段文字，才算真的进到这一页")
        self.f_expect = MatchEditor(self.game)
        self.f_expect.bind(self.block.expect or Match(by="ocr", text=""))
        cond.add(self.f_expect)
        btn_clear_expect = QPushButton("清除判定")
        btn_clear_expect.setObjectName("Ghost")
        btn_clear_expect.clicked.connect(self._clear_expect)
        cond.add(btn_clear_expect)
        left.addWidget(cond)
        left.addStretch(1)
        left_scroll.setWidget(left_host)
        splitter.addWidget(left_scroll)

        # --- 右：步骤 ---------------------------------------------------
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar_title = QLabel("步骤")
        bar_title.setObjectName("CardTitle")
        bar.addWidget(bar_title)
        bar.addStretch(1)
        self.btn_add_step = QPushButton("＋ 添加步骤")
        self.btn_add_step.setObjectName("Primary")
        self.btn_add_step.clicked.connect(self._add_step)
        self.btn_del_step = QPushButton("删除")
        self.btn_del_step.setObjectName("Danger")
        self.btn_del_step.clicked.connect(self._delete_step)
        # 用文字不用 ↑/↓：符号字形在某些字体下会渲染成空框，
        # 36px 的固定宽度又容易把文字挤没，之前踩过这个坑
        self.btn_up = QPushButton("上移")
        self.btn_up.setFixedHeight(26)
        self.btn_up.setMinimumWidth(52)
        self.btn_up.clicked.connect(lambda: self._move_step(-1))
        self.btn_down = QPushButton("下移")
        self.btn_down.setFixedHeight(26)
        self.btn_down.setMinimumWidth(52)
        self.btn_down.clicked.connect(lambda: self._move_step(1))
        for widget in (self.btn_add_step, self.btn_up, self.btn_down, self.btn_del_step):
            bar.addWidget(widget)
        right_layout.addLayout(bar)

        body = QSplitter(Qt.Horizontal)
        body.setChildrenCollapsible(False)
        self.step_list = QListWidget()
        self.step_list.setSpacing(2)
        self.step_list.currentRowChanged.connect(self._select_step)
        body.addWidget(self.step_list)

        editor_scroll = QScrollArea()
        editor_scroll.setWidgetResizable(True)
        editor_scroll.setFrameShape(QFrame.NoFrame)
        self.editor_host = QWidget()
        self.editor_layout = QVBoxLayout(self.editor_host)
        self.editor_layout.setContentsMargins(10, 0, 0, 0)
        self.editor_layout.setSpacing(12)
        editor_scroll.setWidget(self.editor_host)
        body.addWidget(editor_scroll)
        body.setSizes([300, 360])
        right_layout.addWidget(body, 1)
        splitter.addWidget(right)
        splitter.setSizes([420, 540])
        outer.addWidget(splitter, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存")
        buttons.button(QDialogButtonBox.Save).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    # ------------------------------------------------------------------
    def _refresh_list(self) -> None:
        blocker = QSignalBlocker(self.step_list)
        self.step_list.clear()
        for index, step in enumerate(self.block.steps):
            item = QListWidgetItem()
            widget = StepRowWidget(step, index)
            item.setSizeHint(QSize(240, 46))
            self.step_list.addItem(item)
            self.step_list.setItemWidget(item, widget)
        self.step_list.setCurrentRow(min(self.current_index, max(0, len(self.block.steps) - 1)))
        del blocker
        self._select_step(self.step_list.currentRow())

    def _build_branch(self, step: Step, row) -> None:
        """条件分支的两段子步骤 + 跳回主流程。

        左边一半是「命中」要做什么，右边一半是「没命中」要做什么。
        两段里都能再加分支（递归），所以这是个类似流程图的树。
        """
        hint = QLabel(
            "拿上面的文字去画面上找：找得到走「命中」，找不到走「没命中」。\n"
            "文字可以是写死的，也可以写 {{server}} —— 采集端会换成调度器下发的值。")
        hint.setObjectName("Dim")
        hint.setWordWrap(True)
        row("说明", hint)

        pair = QWidget()
        pair_line = QHBoxLayout(pair)
        pair_line.setContentsMargins(0, 0, 0, 0)
        pair_line.setSpacing(10)
        for attr, caption in (("then_steps", "命中时做这些"),
                              ("else_steps", "没命中做这些")):
            pair_line.addWidget(self._branch_column(step, attr, caption), 1)
        row("分支", pair)

        # --- 真 if/else 的两条出口 ---------------------------------------
        # 目标是**流程项的名字**（flow.json 里也只出现名字，id 是 studio 本地
        # 字段）。引擎按三级匹配：精确名 / "名字 · " 前缀 / 来源积木，
        # 所以指向一个多步积木也能落到它的第一步。
        for attr, caption, side_hint in (
                ("then_to", "命中后跳到", "命中时先跑上面的步骤，再跳到这里"),
                ("else_to", "没命中跳到", "没命中时先跑上面的步骤，再跳到这里")):
            picker = SafeComboBox()
            picker.addItem("（不跳，继续往下）", "")
            candidates = self._jump_candidates()
            for name in candidates:
                picker.addItem(name, name)
            current = str(getattr(step, attr) or "").strip()
            found = picker.findData(current)
            if current and found < 0:
                # 现场没这条流程（或目标已被删）→ 也要显示出来，不能悄悄丢掉
                picker.addItem(f"{current}（当前流程里找不到）", current)
                found = picker.count() - 1
            picker.setCurrentIndex(max(0, found))
            picker.currentIndexChanged.connect(
                lambda _i, a=attr, p=picker: self._apply(step, **{a: p.currentData() or ""}))
            # row() 只收一个提示，这里把两句合成一段（原来是当四个参数传进去，
            # 直接 TypeError 把「编辑积木」整个弹崩了）
            row(caption, picker,
                f"{side_hint}。目标是**这条流程里某一项的名字**。"
                "积木可以在多条流程里复用，所以换个流程打开时这里可能列不出全部候选。")

        # 跳回主流程：填了就从那个步骤重新开始（用于"换完区服重来一遍"）
        jump = QHBoxLayout()
        jump.setSpacing(8)
        jump_edit = QLineEdit(step.jump_to)
        jump_edit.setPlaceholderText("留空 = 跑完继续后面的步骤；填步骤名 = 跳回那一步")
        jump_edit.editingFinished.connect(
            lambda: self._apply(step, jump_to=jump_edit.text().strip()))
        names = SafeComboBox()
        names.addItem("（不跳，继续往下）", "")
        for other in self.block.steps:
            if other is not step and other.name.strip():
                names.addItem(other.name, other.name)
        names.setCurrentIndex(max(0, names.findData(step.jump_to)))
        names.currentIndexChanged.connect(
            lambda _i: (jump_edit.setText(names.currentData() or ""),
                        self._apply(step, jump_to=names.currentData() or "")))
        jump.addWidget(jump_edit, 1)
        jump.addWidget(names)
        holder = QWidget()
        holder.setLayout(jump)
        row("跑完跳回", holder,
            "填了步骤名就从那一步重新开始。用 max_loops 限制次数，防止死循环")

        loops = SafeSpinBox()
        loops.setRange(1, 50)
        loops.setValue(max(1, int(step.max_loops)))
        loops.setSuffix(" 次")
        loops.valueChanged.connect(lambda v: self._apply(step, max_loops=v))
        row("最多循环", loops, "跳回去这件事最多做几次，防止「跳回去 → 又不匹配 → 再跳」死循环")

    def _jump_candidates(self) -> list[str]:
        """跳转目标候选：这条流程里每一项的名字，顺序与执行顺序一致。

        名字算法必须和引擎 ``_origin_label`` 完全一致（见 model.flow_item_names），
        否则界面上选的名字引擎认不出来。
        """
        from .model import flow_item_names

        if self.flow is None:
            return []
        return flow_item_names(
            list(self.flow.items),
            lambda key: (self.game.block_by_key(key).label
                         if self.game.block_by_key(key) else ""))

    def _branch_column(self, step: Step, attr: str, caption: str) -> QWidget:
        """分支的一边：标题 + 步骤摘要 + 添加/删除。

        嵌套的子步骤这里只做**列表级**编辑（加一步、删一步）。
        再深的嵌套请到「流程编排」页看——这里塞一个完整的积木编辑器
        会变成对话框套对话框，容易出问题。
        """
        from .widgets import Card as _Card

        column = QWidget()
        box = QVBoxLayout(column)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        head = QLabel(caption)
        head.setStyleSheet("font-weight: 600;")
        box.addWidget(head)

        rows = getattr(step, attr)
        if not rows:
            empty = QLabel("（空）")
            empty.setObjectName("Dim")
            box.addWidget(empty)
        for index, child in enumerate(rows):
            line = QHBoxLayout()
            line.setSpacing(6)
            label = QLabel(f"{index + 1}. {child.name} · "
                           f"{ACTION_LABELS.get(child.action, (child.action,))[0]}")
            label.setWordWrap(True)
            line.addWidget(label, 1)
            btn = QPushButton("删")
            btn.setObjectName("Ghost")
            btn.setFixedHeight(24)
            btn.setMinimumWidth(34)
            btn.clicked.connect(lambda _c=False, i=index, a=attr: self._remove_branch_step(step, a, i))
            line.addWidget(btn)
            holder = QWidget()
            holder.setLayout(line)
            box.addWidget(holder)

        add = QHBoxLayout()
        add.setSpacing(6)
        picker = SafeComboBox()
        for key in ("tap", "wait", "key", "check", "branch"):
            picker.addItem(ACTION_LABELS.get(key, (key,))[0], key)
        add.addWidget(picker, 1)
        plus = QPushButton("＋")
        plus.setObjectName("Ghost")
        plus.setFixedHeight(24)
        plus.setMinimumWidth(34)
        plus.clicked.connect(lambda _c=False, a=attr, p=picker: self._add_branch_step(step, a, p.currentData()))
        add.addWidget(plus)
        holder2 = QWidget()
        holder2.setLayout(add)
        box.addWidget(holder2)
        return column

    def _add_branch_step(self, step: Step, attr: str, action: str) -> None:
        rows = getattr(step, attr)
        index = len(rows) + 1
        child = Step(name={"tap": "点击", "wait": "等待", "key": "按键",
                           "check": "检查", "branch": "分支"}.get(action, "步骤"),
                     action=action)
        if action in ("tap", "check", "branch"):
            child.match = Match(by="ocr", text="")
        rows.append(child)
        self._refresh_quiet()
        self._select_step(self.current_index)

    def _remove_branch_step(self, step: Step, attr: str, index: int) -> None:
        rows = getattr(step, attr)
        if 0 <= index < len(rows):
            rows.pop(index)
            self._refresh_quiet()
            self._select_step(self.current_index)

    def _select_step(self, index: int) -> None:
        self.current_index = max(0, index)
        clear_layout(self.editor_layout)
        if not self.block.steps:
            self.editor_layout.addWidget(EmptyState("还没有步骤", "点上方「添加步骤」开始"))
            self.editor_layout.addStretch(1)
            self.btn_del_step.setEnabled(False)
            return
        self.btn_del_step.setEnabled(True)
        step = self.block.steps[min(index, len(self.block.steps) - 1)]
        self._build_step_editor(step)

    def _build_step_editor(self, step: Step) -> None:
        card = Card("这一步", ACTION_LABELS.get(step.action, ("动作", ""))[1])
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        def row(caption: str, widget: QWidget, tip: str = "") -> None:
            r = grid.rowCount()
            cap = QLabel(caption)
            cap.setObjectName("Muted")
            if tip:
                cap.setToolTip(tip)
                widget.setToolTip(tip)
            grid.addWidget(cap, r, 0)
            grid.addWidget(widget, r, 1)

        name = QLineEdit(step.name)
        name.editingFinished.connect(lambda: self._apply(step, name=name.text()))
        row("步骤名", name)

        action = SafeComboBox()
        for key in ACTION_ORDER:
            label = ACTION_LABELS.get(key, (key, ""))[0]
            action.addItem(label, key)
        action.setCurrentIndex(max(0, action.findData(step.action)))
        action.currentIndexChanged.connect(lambda _i: self._change_action(step, action.currentData()))
        row("动作", action)

        # 定位方式（按动作决定是否显示）
        match_box = QWidget()
        match_layout = QVBoxLayout(match_box)
        match_layout.setContentsMargins(0, 0, 0, 0)
        needs_match = step.action in ("tap", "long_press", "shot", "check", "branch")
        if needs_match:
            if step.match is None:
                step.match = Match(by="press", key=(self.game.key_options() or ["bag"])[0])
            editor = MatchEditor(self.game, match_box)
            editor.bind(step.match)
            editor.changed.connect(self._refresh_quiet)
            match_layout.addWidget(editor)
            match_box.setVisible(True)
        else:
            match_box.setVisible(False)
        row("定位", match_box)

        if step.action == "shot":
            file_edit = QLineEdit(step.file)
            file_edit.setPlaceholderText("如 02_inventory.png（数字前缀是调度器排序用的）")
            file_edit.editingFinished.connect(lambda: self._apply(step, file=file_edit.text().strip()))
            row("文件名", file_edit)
            btn_pick = QPushButton("用积木产出图")
            btn_pick.setObjectName("Ghost")

            def use_block_file() -> None:
                if self.block.file:
                    step.file = self.block.file
                    file_edit.setText(self.block.file)
            btn_pick.clicked.connect(use_block_file)
            row("", btn_pick)
        elif step.action in RECIPES:
            control = RecipeButton(step, self.game, parent=self)
            control.changed.connect(lambda value: self._apply(step, options=value))
            row("采集参数", control)
        elif step.action == "scroll_shots":
            options = ScrollOptionsButton(self, self.game, step)
            options.changed.connect(step.apply_scroll_options)
            options.changed.connect(lambda _values: self._refresh_quiet())
            row("滚动连拍", options)
        elif step.action == "wait":
            spin = SafeDoubleSpinBox(); spin.setRange(0.1, 600); spin.setSingleStep(0.5)
            spin.setValue(step.seconds); spin.setSuffix(" 秒")
            spin.valueChanged.connect(lambda v: self._apply(step, seconds=round(v, 2)))
            row("等待", spin)
        elif step.action == "key":
            combo = SafeComboBox()
            for value in ("back", "home", "enter", "del"):
                combo.addItem(value, value)
            combo.setCurrentIndex(max(0, combo.findData(step.key)))
            combo.currentIndexChanged.connect(lambda _i: self._apply(step, key=combo.currentData()))
            row("系统键", combo)
        elif step.action == "report_stage":
            route = _stage_route_box(step.stage_route)
            route.currentIndexChanged.connect(lambda _: self._apply(step, stage_route=route.currentData()))
            row("上报通道", route)
            stage_edit = QLineEdit(step.stage)
            stage_edit.editingFinished.connect(lambda: self._apply(step, stage=stage_edit.text().strip()))
            row("上报哪个阶段", stage_edit)
        elif step.action == "input":
            text = QLineEdit(step.text)
            text.editingFinished.connect(lambda: self._apply(step, text=text.text()))
            row("文字", text)
        elif step.action in ("swipe", "swipe_to", "scroll_shots"):
            if step.action == "swipe_to":
                dirbox = SafeComboBox()
                for value, label in (("up", "上"), ("down", "下"), ("left", "左"), ("right", "右")):
                    dirbox.addItem(label, value)
                dirbox.setCurrentIndex(max(0, dirbox.findData(step.direction)))
                dirbox.currentIndexChanged.connect(lambda _i: self._apply(step, direction=dirbox.currentData()))
                row("方向", dirbox)
                dist = SafeDoubleSpinBox(); dist.setRange(0.05, 0.95); dist.setSingleStep(0.05)
                dist.setValue(step.distance)
                dist.valueChanged.connect(lambda v: self._apply(step, distance=round(v, 2)))
                row("距离（屏高比例）", dist)
            else:
                for caption, attr in (("起点", "from_point"), ("终点", "to_point")):
                    current = getattr(step, attr) or [0, 0]
                    box = QWidget()
                    line = QHBoxLayout(box)
                    line.setContentsMargins(0, 0, 0, 0)
                    sx = SafeSpinBox(); sx.setRange(0, 9999); sx.setValue(current[0])
                    sy = SafeSpinBox(); sy.setRange(0, 9999); sy.setValue(current[1])
                    line.addWidget(QLabel("X")); line.addWidget(sx)
                    line.addWidget(QLabel("Y")); line.addWidget(sy)
                    sx.valueChanged.connect(
                        lambda v, a=attr, w=sy: self._apply(step, **{a: [v, w.value()]}))
                    sy.valueChanged.connect(
                        lambda v, a=attr, w=sx: self._apply(step, **{a: [w.value(), v]}))
                    row(caption, box)
        elif step.action == "navigate":
            spin = SafeSpinBox(); spin.setRange(1, 20); spin.setValue(step.max_steps)
            spin.valueChanged.connect(lambda v: self._apply(step, max_steps=v))
            row("最多按几次", spin)
        elif step.action == "branch":
            self._build_branch(step, row)

        # 通用：失败策略 / 等待 / 超时
        on_missing = SafeComboBox()
        for value, label in (("retry", "重试后报错"), ("skip", "跳过这一步"), ("stop", "立即停止")):
            on_missing.addItem(label, value)
        on_missing.setCurrentIndex(max(0, on_missing.findData(step.on_missing)))
        on_missing.currentIndexChanged.connect(lambda _i: self._apply(step, on_missing=on_missing.currentData()))
        row("找不到时", on_missing, "on_missing：找不到目标后的行为")

        after = SafeDoubleSpinBox(); after.setRange(0, 60); after.setSingleStep(0.5)
        after.setValue(step.after_wait); after.setSuffix(" 秒")
        after.valueChanged.connect(lambda v: self._apply(step, after_wait=round(v, 2)))
        row("点完等待", after, "after_wait：给界面留出响应时间")

        timeout = SafeDoubleSpinBox()
        timeout.setDecimals(3)
        timeout.setRange(0.001, sys.float_info.max)
        timeout.setValue(step.timeout)
        timeout.setSuffix(" 秒")
        timeout.valueChanged.connect(lambda v: self._apply(step, timeout=v))
        row("超时", timeout)

        # 相对位移：点「文字旁边那个 OCR 认不出的控件」（协议复选框的方框等）
        offset_row = QHBoxLayout()
        offset_row.setSpacing(6)
        off_x = SafeSpinBox(); off_x.setRange(-1000, 1000); off_x.setSuffix(" px")
        off_y = SafeSpinBox(); off_y.setRange(-1000, 1000); off_y.setSuffix(" px")
        if step.offset:
            off_x.setValue(int(step.offset[0]))
            off_y.setValue(int(step.offset[1]))

        def _apply_offset() -> None:
            dx, dy = off_x.value(), off_y.value()
            # 都是 0 就等于没写，别在 json 里留垃圾
            self._apply(step, offset=[dx, dy] if (dx or dy) else None)

        off_x.valueChanged.connect(lambda _v: _apply_offset())
        off_y.valueChanged.connect(lambda _v: _apply_offset())
        offset_row.addWidget(QLabel("向左/右"))
        offset_row.addWidget(off_x)
        offset_row.addWidget(QLabel("向上/下"))
        offset_row.addWidget(off_y)
        offset_row.addStretch(1)
        offset_widget = QWidget()
        offset_widget.setLayout(offset_row)
        row("相对位移", offset_widget,
            "offset：相对识别到的文字中心的位移。\n"
            "用于点文字旁边那个 OCR 认不出的控件——比如「已阅读并同意」"
            "左边的复选框方框，填 dx=-118 就往左 118 像素。\n"
            "分辨率变了、弹窗挪位置了都会自动跟上，比硬编码坐标稳。")

        grid.setColumnStretch(1, 1)
        card.add_layout(grid)
        self.editor_layout.addWidget(card)

        prep = QLabel(json.dumps(step.as_dict(), ensure_ascii=False, indent=2))
        prep.setObjectName("LogView")
        prep.setWordWrap(True)
        prep.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.editor_layout.addWidget(prep)
        self.editor_layout.addStretch(1)

    # ------------------------------------------------------------------
    def _apply(self, step: Step, **changes) -> None:
        for key, value in changes.items():
            setattr(step, key, value)
        self._refresh_quiet()
        self._update_pill(step)
        self._rebuild_current_row(step)

    def _change_action(self, step: Step, action: str) -> None:
        step.action = action
        if action in RECIPES:
            from copy import deepcopy
            step.options = deepcopy(RECIPES[action].defaults)
            step.match = None
        if action in ("tap", "long_press", "shot", "check") and step.match is None:
            step.match = Match(by="press", key=(self.game.key_options() or ["bag"])[0])
        if action == "shot" and not step.file:
            step.file = self.block.file or f"{slugify(step.name or 'shot', 'shot')}.png"
        self._refresh_quiet()
        self._select_step(self.current_index)

    def _refresh_quiet(self) -> None:
        """只刷新列表文字，不重建当前编辑器（避免输入时丢焦点）。"""
        for index, step in enumerate(self.block.steps):
            item = self.step_list.item(index)
            if item is None:
                continue
            widget = StepRowWidget(step, index)
            self.step_list.setItemWidget(item, widget)

    def _rebuild_current_row(self, step: Step) -> None:
        self._update_pill(step)

    def _update_pill(self, step: Step) -> None:
        if step.match is not None:
            kind = {"press": "键位", "ocr": "OCR", "coords": "坐标",
                    "key": "坐标键", "id": "控件"}.get(step.match.by, step.match.by)
            self.pill_kind.setText(kind)
            self.pill_kind.set_color(KIND_COLORS.get(step.match.by, "#7B61FF"))
        else:
            self.pill_kind.setText(ACTION_LABELS.get(step.action, (step.action, ""))[0])
            self.pill_kind.set_color("#7B61FF")

    def _clear_expect(self) -> None:
        self.block.expect = None
        self.f_expect.bind(None)

    # ------------------------------------------------------------------
    def _add_step(self) -> None:
        step = Step(name="新步骤", action="tap",
                    match=Match(by="press", key=(self.game.key_options() or ["bag"])[0]),
                    after_wait=1.0, on_missing="skip")
        self.block.steps.append(step)
        self.current_index = len(self.block.steps) - 1
        self._refresh_list()

    def _delete_step(self) -> None:
        if not self.block.steps:
            return
        index = min(self.current_index, len(self.block.steps) - 1)
        if QMessageBox.question(self, "删除步骤", f"删除「{self.block.steps[index].name}」？") != QMessageBox.Yes:
            return
        self.block.steps.pop(index)
        self.current_index = max(0, index - 1)
        self._refresh_list()

    def _move_step(self, delta: int) -> None:
        if not self.block.steps:
            return
        index = min(self.current_index, len(self.block.steps) - 1)
        target = index + delta
        if not 0 <= target < len(self.block.steps):
            return
        self.block.steps[index], self.block.steps[target] = self.block.steps[target], self.block.steps[index]
        self.current_index = target
        self._refresh_list()

    # ------------------------------------------------------------------
    def accept(self) -> None:
        label = self.f_label.text().strip()
        if not label:
            QMessageBox.warning(self, "缺少名称", "积木需要显示名称")
            return
        old_key = self.block.key
        new_key = slugify(self.f_key.text(), "block")
        if new_key != old_key:
            taken = [b.key for b in self.game.blocks if b is not self.block]
            if new_key in taken:
                QMessageBox.warning(self, "key 重复", f"已经有积木叫 {new_key} 了")
                return
            renamed = {old_key: new_key}
            self.block.key = new_key
            # 同步引用
            for other in self.game.blocks:
                if other.use == old_key:
                    other.use = new_key
            for flow in self.game.flows:
                for item in flow.items:
                    if item.get("block") == old_key:
                        item["block"] = new_key
        self.block.label = label
        self.block.icon = self.f_icon.text().strip() or "▶"
        self.block.color = self.f_color.currentData() or "#5B8DEF"
        self.block.description = self.f_desc.text().strip()
        self.block.file = self.f_file.text().strip()
        self.block.use = self.f_use.currentData() or ""
        if self.block.use == self.block.key:
            self.block.use = ""
        super().accept()


class BlockPickerDialog(QDialog):
    """新建积木时的模板选择。"""

    def __init__(self, game: Game, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self.choice = "press"
        self.setWindowTitle("新建积木")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        title = QLabel("这块积木用来做什么？")
        title.setObjectName("CardTitle")
        layout.addWidget(title)
        sub = QLabel("模板只是起个头，进去后随便改")
        sub.setObjectName("Muted")
        layout.addWidget(sub)
        self.combo = SafeComboBox()
        for name, key in (("打开页面并按模拟器键位截图", "press"),
                          ("点文字定位的按钮", "ocr"),
                          ("点固定坐标", "coords"),
                          ("回到主界面（无截图）", "nav"),
                          ("空白积木", "blank")):
            self.combo.addItem(name, key)
        layout.addWidget(self.combo)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("积木名称，如「福利」")
        layout.addWidget(self.name_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("创建")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def result_block(self) -> Block:
        import copy
        template = self.combo.currentData()
        name = self.name_edit.text().strip() or "新积木"
        key_base = slugify(name, "block")
        block = Block(key=key_base, label=name, icon="▶",
                      color=themes.ACCENTS[len(self.game.blocks) % len(themes.ACCENTS)])
        first_key = (self.game.key_options() or ["bag"])[0]
        if template == "press":
            block.icon = "▶"
            block.file = f"{slugify(name, 'panel')}.png"
            block.steps = [Step(name=f"打开{name}", action="tap",
                                match=Match(by="press", key=first_key),
                                after_wait=2.0, on_missing="skip")]
            block.expect = Match(by="ocr", text="")
            block.description = f"按 {first_key} 打开{name}"
        elif template == "ocr":
            block.icon = "🔍"
            block.steps = [Step(name=f"点击{name}", action="tap",
                                match=Match(by="ocr", text=name), after_wait=1.0)]
        elif template == "coords":
            block.icon = "◎"
            block.steps = [Step(name=f"点{name}", action="tap",
                                match=Match(by="coords", x=360, y=640), after_wait=1.0)]
        elif template == "nav":
            block.icon = "↩"
            block.color = "#64748B"
            close = next((b for b in self.game.blocks if b.key in ("close_panel", "back_to_main")), None)
            if close is not None:
                block.use = ""
                block.steps = copy.deepcopy(close.steps)
                block.label = close.label + "（副本）"
            else:
                block.steps = [Step(name="返回", action="navigate", nav_keys=["back"],
                                    max_steps=3, on_missing="skip")]
        return block


# ---------------------------------------------------------------------------
# 流程里某一项的「参数覆盖」（不碰动作类型，也不碰积木定义）
# ---------------------------------------------------------------------------
class FlowItemDialog(QDialog):
    """覆盖「这一项在本流程里」的参数。

    分工（对应 vmharvest 的 ``BlockCall``）：

    * **积木定义**（动作类型、步骤、识别文字…）→ 积木库那块，**这里改不到**；
    * **流程项参数** → ``file`` / ``masks`` / ``crop`` / ``after_wait`` /
      ``on_missing`` / ``when`` / ``skip_if``，只影响本流程这一次怎么跑。

    界面上把「积木本身是什么」显式写出来，避免误以为在改积木。
    """

    #: 系统键下拉里"不覆盖"那一项的文本。存盘时要认出来跳过，
    #: 不能把这句提示当成键名写进 overrides。
    _KEY_UNSET_TEXT = "（不改，用积木里的）"

    #: 常见组合键：``(显示名, 值列表)``。放最前面，选一下就有。
    #: 值是**列表**，存进 flow.json 是 ``["ctrl", "a"]``，
    #: 引擎按 ``input keyevent 113 29`` 一次发出去。
    COMMON_COMBOS: tuple[tuple[str, list[str]], ...] = (
        ("Ctrl + A（全选）", ["ctrl", "a"]),
        ("Ctrl + C（复制）", ["ctrl", "c"]),
        ("Ctrl + V（粘贴）", ["ctrl", "v"]),
        ("Ctrl + X（剪切）", ["ctrl", "x"]),
        ("Ctrl + Z（撤销）", ["ctrl", "z"]),
        ("Ctrl + S（保存）", ["ctrl", "s"]),
        ("Ctrl + F（查找）", ["ctrl", "f"]),
        ("Shift + Tab（反向切换）", ["shift", "tab"]),
        ("Alt + Tab（切换窗口）", ["alt", "tab"]),
        ("Ctrl + Enter（提交）", ["ctrl", "enter"]),
    )

    def _apply_accent(self) -> None:
        """把分组色应用到整个弹窗：标题条、输入框焦点、下拉高亮。

        只覆盖需要的几个选择器，其余仍走全局样式表——整套重写一遍
        很容易把主题切换弄坏。
        """
        self.setStyleSheet(f"""
            QDialog {{ background: #0B0F17; }}
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
                border: 1px solid {self._accent};
            }}
            QComboBox::drop-down {{ border-left: 1px solid {self._accent}40; }}
            QPushButton#Primary {{
                background: {self._accent};
                border: none;
                color: #FFFFFF;
            }}
            QPushButton#Primary:hover {{ background: {self._accent}D0; }}
        """)

    def __init__(self, game: Game, item: dict, parent: QWidget | None = None,
                 flow=None) -> None:
        super().__init__(parent)
        self.game = game
        self.item = item
        #: 这项属于哪个流程。给了才能列出"跳转目标"的候选（流程项名字）。
        #: 不给就退化成只有积木内步骤可选（老行为）。
        self.flow = flow
        self.block = game.block_by_key(str(item.get("block") or ""))
        origin = self.block.label if self.block else str(item.get("block"))
        self.setWindowTitle(f"流程项参数 · {origin}")
        self.setMinimumWidth(500)

        # 弹窗跟随积木的分组色（和画布节点、积木库图标同一个颜色）。
        # 全局样式表把所有 QDialog 都刷成 bg 那种深黑，一打开分不出
        # 这是哪一类积木的弹窗；用分组色画一条标题条 + 强调输入框焦点，
        # 至少一眼知道在处理「稳健性」还是「截图产出」。
        from .presets import block_color

        self._accent = block_color(self.block)
        self._apply_accent()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        # 顶部一条分组色的细线：暗色主题里最省地方又看不丢的标记
        self._accent_bar = QFrame(self)
        self._accent_bar.setFixedHeight(3)
        self._accent_bar.setStyleSheet(
            f"background:{self._accent}; border-radius:1px;")
        layout.addWidget(self._accent_bar)

        title = QLabel(f"「{origin}」在本流程里的参数")
        title.setObjectName("CardTitle")
        layout.addWidget(title)

        # 明确告知：动作类型和识别文字都是积木定死的
        # 多步积木要把序号标出来：下面的覆盖参数**只会落到第 1 步**，
        # 不标序号用户会以为自己在改整个积木（实测就踩过：改「识别文字」
        # 以为改的是确认框，实际改的是第一步）。
        steps = list(self.block.steps) if self.block else []
        multi = len(steps) > 1
        detail: list[str] = []
        for index, step in enumerate(steps, 1):
            label = ACTION_LABELS.get(step.action, (step.action, ""))[0]
            target = step.match.summary() if step.match is not None else ""
            line = f"{label}：{target}" if target else label
            if multi:
                mark = "（下面调的都是这一步）" if index == 1 else "（不受下面的参数影响）"
                line = f"第 {index} 步 {line}{mark}"
            detail.append(line)
        info = QLabel(
            "<b>积木定义（这里改不了）</b><br>"
            + "<br>".join(f"· {line}" for line in detail)
            + "<br><br>要改<b>点哪段文字/动作</b>，请到左侧积木库双击这块积木（会影响所有流程）。<br>"
              "下面只调<b>本流程这一次</b>的执行参数，不会改动积木本身。"
            + ("<br><b>这块积木有 " + str(len(steps)) + " 步，下面的参数只作用于第 1 步</b>，"
               "其余步骤保持积木原样；要分别调，请在积木库里拆成两块。"
               if len(steps) > 1 else ""))
        info.setObjectName("Muted")
        info.setTextFormat(Qt.RichText)
        info.setWordWrap(True)
        layout.addWidget(info)
        layout.addWidget(Separator())

        # 「本流程里叫」是整块积木的名字，不属于某一步，放在页签外面
        # ---- 按步骤分页 -------------------------------------------------
        #
        # 一块积木常常是"点按钮 → 点确定"两步，用户要在流程项里**分别**改
        # 每一步的文字/区域。以前只有一组输入框，覆盖只落到第 1 步，
        # 想改第 2 步只能去积木库改——那会影响所有流程，用户明确说过离谱。
        #
        # 现在每一步一页。第 1 步的控件仍然挂在 self.edit_ovr_* 上
        # （老代码/测试都按这个名字取），第 2 步起放在 self._step_widgets[n]。
        #
        # 实现上没动下面三百行"加行"逻辑：那一段用的都是局部名 `form`，
        # 这里让 `form` 先指向第 1 步的 QFormLayout，后面再按步骤切换。
        self._step_tabs = QTabWidget()
        self._step_tabs.setDocumentMode(True)
        _block_steps = list(self.block.steps) if self.block is not None else []
        self._repeat_key = (len(_block_steps) == 1 and _block_steps[0].is_key_press
                            and (item.get("block") == "press_until_visible" or "attempts" in item))
        form_widget = QWidget()
        # 主表单（第 1 步那页）起个名字：控件多了以后
        # ``dialog.findChild(QFormLayout)`` 会拿到**最后创建**的那个
        # （也就是第 2 步的页），老代码和老测试都靠 findChild 拿主表单，
        # 有名字才能稳定取到。
        form_widget.setObjectName("StepPage1")
        form = QFormLayout(form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(9)

        self.edit_name = QLineEdit(str(item.get("label") or ""))
        self.edit_name.setPlaceholderText(f"留空 = 用积木原名「{origin}」")

        self._step_file = (len(_block_steps) == 1 and _block_steps[0].action == "shot"
                           and not item.get("file"))
        ovr = item.get("overrides") if isinstance(item.get("overrides"), dict) else {}
        step_file = ovr.get("file") if self._step_file else ""
        self.edit_file = QLineEdit(str(step_file or item.get("file") or ""))
        self.edit_file.setPlaceholderText("留空 = 用积木默认的产出图")

        self.spin_wait = SafeDoubleSpinBox()
        self.spin_wait.setRange(-1.0, 60.0)
        self.spin_wait.setDecimals(1)
        self.spin_wait.setSingleStep(0.1)
        self.spin_wait.setSuffix(" 秒")
        self.spin_wait.setSpecialValueText("（用积木默认）")
        raw = item.get("after_wait")
        if self._repeat_key:
            overrides = item.get("overrides") or {}
            raw = overrides.get("after_wait", overrides.get("steps", {}).get("1", {}).get("after_wait", raw))
        self.spin_wait.setValue(float(raw) if raw is not None else -1.0)

        self.box_missing = SafeComboBox()
        self.box_missing.addItems([
            "（用积木默认）", "retry · 找不到就失败", "skip · 跳过继续", "stop · 停下"])
        missing = str(item.get("on_missing") or "")
        self.box_missing.setCurrentIndex({"": 0, "retry": 1, "skip": 2, "stop": 3}.get(missing, 0))

        self.edit_crop = QLineEdit(_rect_text(item.get("crop") or (ovr.get("crop") if self._step_file else None)))
        self.edit_crop.setPlaceholderText("左,上,右,下 —— 留空 = 不裁")

        # 划屏时长：决定"划得有多快"。慢一点划得更远（惯性），
        # 也更能让游戏识别成拖拽而不是轻扫。两块滑动积木都能调，
        # 以前只在积木定义里改——那会波及所有流程。
        self.spin_duration = SafeDoubleSpinBox()
        self.spin_duration.setRange(-1.0, 5000.0)
        self.spin_duration.setDecimals(0)
        self.spin_duration.setSingleStep(50)
        self.spin_duration.setSuffix(" 毫秒")
        self.spin_duration.setSpecialValueText("（用积木默认）")

        self.edit_masks = QLineEdit(_masks_text(item.get("masks") or (ovr.get("masks") if self._step_file else None)))
        self.redaction = item.get("redaction", {})
        self.edit_masks.setPlaceholderText("左,上,右,下; 左,上,右,下 —— 留空 = 不遮")

        self.edit_when = QLineEdit(_match_text(item.get("when")))
        unless = item.get("unless") or {}
        self.edit_unless = QLineEdit(_match_text(unless))
        self.edit_unless.setPlaceholderText("例如 OCR:收起")
        self.edit_unless_region = QLineEdit(_rect_text(unless.get("region")))
        self.edit_image_group = QLineEdit(str(item.get("image_group") or ""))
        self.edit_fallback_text = QLineEdit(str(item.get("fallback_text") or ""))
        self.spin_attempts = SafeSpinBox()
        self.spin_attempts.setRange(1, 20)
        self.spin_attempts.setValue(int(item.get("attempts", 1)))
        self.edit_when.setPlaceholderText(
            "OCR:主界面　或　coords:x,y　或　用右边按钮拾取（推荐）")

        # --- 调度器字段：分支 / 输入类积木才用 -----------------------------
        # 分支的判据文字常按区服换；输入积木要填的内容本身就来自调度器
        # （手机号、验证码…），写死在脚本里没意义。
        self.edit_dyn_field: QLineEdit | None = None
        self.box_dyn_target: SafeComboBox | None = None
        self._dyn_row: QWidget | None = None
        if _needs_dynamic(self.block):
            dyn = item.get("dynamic") if isinstance(item.get("dynamic"), dict) else {}
            self.edit_dyn_field = QLineEdit(str(dyn.get("field") or ""))
            self.edit_dyn_field.setPlaceholderText(
                "调度器下发的 key，如 server / account —— 留空 = 不用调度器字段")
            self.box_dyn_target = SafeComboBox()
            self.box_dyn_target.addItem("替换识别文字（OCR text）", "text")
            self.box_dyn_target.addItem("作为要输入的内容（value）", "value")
            # 默认按积木类型来：输入积木填的是"内容"，分支积木换的是"判据文字"。
            # 用户改过就按存下来的来。
            _default = "value" if self._has_input_step() else "text"
            _t = str(dyn.get("target") or _default)
            self.box_dyn_target.setCurrentIndex(
                max(0, self.box_dyn_target.findData(_t)))
            self.box_dyn_target.setToolTip(
                "替换识别文字：把这块积木**要识别的文字**换成下发的值。\n"
                "作为要输入的内容：把下发的值填进输入框（手机号、验证码这类）。")

        # --- 本次真正要覆盖的参数（engine 的 BlockCall.overrides） -----------
        # 只列出这块积木里带 match 的步骤里能覆盖的键；动作类型永远不出现。
        self.edit_ovr_text = QLineEdit(str(ovr.get("text") or ""))
        #: 「本次要输入的内容」。填验证码就填 {{code}}，
        #: 见 page_help 的「验证码怎么填」。
        self.edit_ovr_value = QLineEdit(str(ovr.get("value") or ""))
        self.edit_ovr_value.setPlaceholderText(
            "留空 = 用积木默认；验证码填 {{code}}")
        self.edit_ovr_region = QLineEdit(_rect_text(ovr.get("region")))
        self.edit_ovr_score = QLineEdit(
            "" if ovr.get("score_min") in (None, "") else str(ovr.get("score_min")))
        #: 「至少几个字」：只给 any_text（等某块区域出现文字）用。
        #: 只判"区域里有字"在两种情况下不够：区域里本来就有固定背景文字
        #: （比如"验证码"三个字），一出现就命中；OCR 偶尔认出一个噪点字符
        #: 也算"有字"。填 6 才是"等 6 位验证码真的出来"。
        self.edit_ovr_min_chars = QLineEdit(
            "" if ovr.get("min_chars") in (None, "") else str(ovr.get("min_chars")))
        self.edit_ovr_min_chars.setPlaceholderText(
            "留空 = 区域里有任意一个字就算")
        #: 「上报阶段」积木的阶段名。用可编辑下拉：常用值一点就有，
        #: 也能自己填——阶段名是脚本作者和调度器的约定，引擎只校验格式。
        #: 「跳过区块」：扫描时**不点**的区域，多个用分号隔开。
        #: 典型用法：服务器列表里混着「已有角色」这种不该碰的按钮。
        self.edit_ovr_skip = QLineEdit()
        self.edit_ovr_skip.setPlaceholderText(
            "左,上,右,下 —— 多个用 ; 隔开；留空 = 不跳过")
        # 回填必须在**创建之后**——之前插到创建前面，一打开流程项就
        # AttributeError: 'FlowItemDialog' object has no attribute 'edit_ovr_skip'
        _raw_skip = ovr.get("skip")
        if isinstance(_raw_skip, list) and _raw_skip:
            self.edit_ovr_skip.setText("; ".join(_rect_text(r) for r in _raw_skip))
        #: 「收尾再点一项」：逐个点完之后，再单独点这个字。
        #: 也能填 {{server}} 这种调度器占位符——运行时由采集端替换。
        self.edit_ovr_after = QLineEdit(str(ovr.get("after_text") or ""))
        self.edit_ovr_after.setPlaceholderText(
            "留空 = 不点；可填 {{server}} 这类调度器字段")
        self.box_ovr_route = _stage_route_box(ovr.get("stage_route", ""), inherit=True)
        self.box_ovr_stage = SafeComboBox()
        self.box_ovr_stage.addItem("用积木默认", "")
        self.box_ovr_stage.setEditable(True)
        for _label, _value in STAGE_CHOICES:
            self.box_ovr_stage.addItem(_label, _value)
        default_stage = (_block_steps[0].stage if _block_steps and
                         _block_steps[0].action == "report_stage" else "")
        _cur_stage = str(ovr.get("stage") or default_stage)
        if _cur_stage:
            _idx = self.box_ovr_stage.findData(_cur_stage)
            if _idx >= 0:
                self.box_ovr_stage.setCurrentIndex(_idx)
            else:
                self.box_ovr_stage.setEditText(_cur_stage)
        raw_timeout = ovr.get("timeout", ovr.get("steps", {}).get("1", {}).get("timeout"))
        self.edit_ovr_timeout = QLineEdit("" if raw_timeout is None else str(raw_timeout))
        raw_duration = ovr.get("duration_ms")
        self.spin_duration.setValue(float(raw_duration) if raw_duration is not None else -1.0)
        # 积木里配的默认超时：显示在占位符里，用户才知道"留空"等于多少。
        # 「等画面出现文字」默认 20 秒，光说"用积木默认"等于没说。
        default_timeout = max(
            (float(getattr(step, "timeout", 0) or 0)
             for step in (self.block.steps if self.block else [])),
            default=0.0)
        self.chk_ovr_contains = SafeComboBox()
        self.chk_ovr_contains.addItems(["（不改）", "包含即可", "必须完全相同"])
        contains = ovr.get("contains")
        self.chk_ovr_contains.setCurrentIndex(0 if contains is None else (1 if contains else 2))

        # --- 本次按键（只对 press / key 定位）------------------------------
        # 引擎 `OVERRIDABLE["tap"]` 里有 key，落点按定位方式分：
        # press/key 落到 match.key，字面动作 key 落到 step.key。
        #
        # 为什么是**下拉**而不是文本框：这里能填的只有键位表 / 坐标表里
        # 已有的名字。填一个表里没有的，引擎加载时 `keymap.get()` 拿到 None，
        # 表现为"这个按键不可用"或"这一步永远找不到"——下拉能直接避免。
        self.box_ovr_key: SafeComboBox | None = None
        self._ovr_key_kind = ""
        press_match = None
        literal_key = ""          # action="key"（系统键）时，键名在 step.key 上
        for step in (self.block.steps if self.block else []):
            if getattr(step, "action", "") == "key":
                literal_key = str(getattr(step, "key", "") or "")
                break
            m = getattr(step, "match", None)
            if m is not None and m.by in ("press", "key"):
                press_match = m
                break
        if literal_key:
            # 系统键：按**键名**显示（ESC / ENTER / TAB…），不摆 keycode 数字。
            # 键盘上印的是字母，没人记得住 82 是菜单键。
            # 仍然可编辑：特殊键可以直接填数字，或者填 alias。
            from .keychoices import SYSTEM_KEYS, describe

            self._ovr_key_kind = "system"
            box = SafeComboBox()
            box.setEditable(True)
            box.addItem(self._KEY_UNSET_TEXT, "")
            # 常用组合键放最前面：Ctrl+A 这类在模拟器里很常见
            self._key_combo: list[str] = []
            for label, value in self.COMMON_COMBOS:
                box.addItem(label, value)
            box.insertSeparator(box.count())
            for label, value in SYSTEM_KEYS:
                box.addItem(label, value)
            raw_key = ovr.get("key")
            if isinstance(raw_key, (list, tuple)) and raw_key:
                combo = "+".join(str(part) for part in raw_key)
                box.setEditText(describe(raw_key))
                # 记下组合键的原始形态，保存时原样写回（别退化成字符串）
                self._key_combo = [str(part) for part in raw_key]
            elif raw_key not in (None, ""):
                current = str(raw_key)
                index = box.findData(current)
                if index >= 0:
                    box.setCurrentIndex(index)
                else:
                    # 自定义 keycode：用**说明**显示，别只甩一个数字
                    box.setEditText(describe(current))
            else:
                box.setCurrentIndex(0)
            box.setToolTip(
                "单键：选键盘上那个键就行。\n"
                "组合键：选「Ctrl+A」这类，或者手打 Ctrl+A / ctrl+a。\n"
                "也可以直接填数字（Android keycode）。\n"
                "当前积木默认按：" + describe(literal_key))
            self.box_ovr_key = box
        elif press_match is not None:
            from .presets import coord_key_options, press_key_options

            self._ovr_key_kind = press_match.by
            options = (press_key_options(self.game) if press_match.by == "press"
                       else coord_key_options(self.game))
            self.box_ovr_key = SafeComboBox()
            self.box_ovr_key.addItem(f"（不改，用积木里的「{press_match.key}」）", "")
            for name in options:
                self.box_ovr_key.addItem(name, name)
            current = str(ovr.get("key") or "")
            index = self.box_ovr_key.findData(current) if current else 0
            if current and index < 0:
                # 表里没有（比如键位被删了）：原样显示出来，别悄悄丢掉
                self.box_ovr_key.addItem(f"{current}（表里没有）", current)
                index = self.box_ovr_key.count() - 1
            self.box_ovr_key.setCurrentIndex(max(0, index))
            self.box_ovr_key.setToolTip(
                ("可选的键位来自「按键」页配好的键盘键。" if press_match.by == "press"
                 else "可选的键名来自「按键」页的坐标表。")
                + "\n只能选表里有的：填一个表里没有的名字，引擎查不到会按失败处理。")

        # --- 本次点击坐标（只对 by=coords）--------------------------------
        # 坐标点击点哪里，在流程项里就该能改。以前只能去积木库改积木定义，
        # 而那会波及所有用这块积木的流程。
        #
        # 引擎**没有**开放 x/y 覆盖（blocks.OVERRIDABLE 里没有），但有
        # `offset`：对 coords 是绝对的 ``point + offset``。所以这里填的坐标
        # 存成 "相对积木里那个原点的差值"，不用改引擎就能生效。
        self.spin_ovr_x: SafeSpinBox | None = None
        self.spin_ovr_y: SafeSpinBox | None = None
        self._base_xy: tuple[int, int] | None = None
        cur_match = None
        for step in (self.block.steps if self.block else []):
            if step.match is not None and step.match.by == "coords":
                cur_match = step.match
                break
        if cur_match is not None:
            self._base_xy = (int(cur_match.x or 0), int(cur_match.y or 0))

        # 「本次相对位移」：识别到文字后往旁边挪多少。
        # 典型用法是"识别『我已详细阅读并同意』这段字，再往左挪到复选框上"——
        # 换分辨率或弹窗挪位置时，往往只需要在这里微调，不必去改积木定义
        # （改积木会影响所有引用它的流程）。
        offset_raw = ovr.get("offset")
        off_x = off_y = 0
        if isinstance(offset_raw, (list, tuple)) and len(offset_raw) == 2:
            try:
                off_x, off_y = int(offset_raw[0]), int(offset_raw[1])
            except (TypeError, ValueError):
                off_x = off_y = 0
        self.spin_ovr_off_x = SafeSpinBox()
        self.spin_ovr_off_x.setRange(-4000, 4000)
        # 步进一次跳 1 像素太细：偏移量常常是几十像素（-58 这种），
        # 点几十下才到位。单步 1、长按连跳 5，既能微调也不折磨人；
        # 想一步到位可以直接在框里输入数字。
        self.spin_ovr_off_x.setSingleStep(1)
        self.spin_ovr_off_x.setValue(off_x)
        self.spin_ovr_off_x.setSuffix(" px")
        self.spin_ovr_off_x.setKeyboardTracking(False)
        self.spin_ovr_off_y = SafeSpinBox()
        self.spin_ovr_off_y.setRange(-4000, 4000)
        self.spin_ovr_off_y.setSingleStep(1)
        self.spin_ovr_off_y.setValue(off_y)
        self.spin_ovr_off_y.setSuffix(" px")
        self.spin_ovr_off_y.setKeyboardTracking(False)
        self.spin_ovr_off_x.setToolTip(
            "相对识别到的文字框中心，往右为正、往左为负。\n"
            "例：文字在复选框右边 58 像素 → 填 -58")
        self.spin_ovr_off_y.setToolTip("相对文字框中心，往下为正、往上为负。")

        # 坐标点击的「本次点击坐标」：显示的是**最终落点**，
        # 内部换算成相对积木原点的 offset（引擎只认 offset，没有 x/y 覆盖）。
        #
        # 坐标类积木不再显示「本次相对位移」——两个框填的是同一个数，
        # 摆两个只会让人不知道改哪个。这里一个框就是全部。
        if self._base_xy is not None:
            base_x, base_y = self._base_xy
            self.spin_ovr_x = SafeSpinBox()
            self.spin_ovr_x.setRange(0, max(1, int(getattr(self.game, "width", 720) or 720)))
            self.spin_ovr_x.setSingleStep(1)
            self.spin_ovr_x.setKeyboardTracking(False)
            self.spin_ovr_x.setValue(base_x + off_x)
            self.spin_ovr_x.setToolTip(
                f"积木里的原点是 ({base_x}, {base_y})。\n"
                "这里填这次实际要点的位置——手填或点「拾取点」都行。\n"
                "保存后会换算成相对原点的差值（引擎只认那个）。")
            self.spin_ovr_y = SafeSpinBox()
            self.spin_ovr_y.setRange(0, max(1, int(getattr(self.game, "height", 1280) or 1280)))
            self.spin_ovr_y.setSingleStep(1)
            self.spin_ovr_y.setKeyboardTracking(False)
            self.spin_ovr_y.setValue(base_y + off_y)

        cur_text = ""
        cur_region = ""
        for step in (self.block.steps if self.block else []):
            if step.match is not None and step.match.by == "ocr":
                cur_text = step.match.text
                cur_region = _rect_text(step.match.region)
                break
        # 坐标型积木如果带 region（「框选区域随机点」），这里也要能改——
        # 不然流程项里只能改"点哪"，改不了"随机范围有多大"，
        # 而范围大小恰恰是那块积木唯一需要调的东西。
        self._picked_size = None
        self._default_ocr_text = cur_text
        self._default_ocr_region = _parse_rect(cur_region)
        cur_coords_region = ""
        if cur_match is not None and cur_match.region:
            cur_coords_region = _rect_text(cur_match.region)
        self.edit_ovr_text.setPlaceholderText(
            f"留空 = 用积木默认「{cur_text}」" if cur_text else "留空 = 不覆盖")
        self.edit_ovr_region.setPlaceholderText(
            f"左,上,右,下 —— 留空 = 用积木默认"
            f"{(' ' + (cur_region or cur_coords_region)) if (cur_region or cur_coords_region) else ''}")
        self.edit_ovr_score.setPlaceholderText("0~1 —— 留空 = 用积木默认")
        self.edit_ovr_timeout.setPlaceholderText(
            "秒 —— 留空 = 用积木默认"
            + (f"（当前 {default_timeout:g} 秒）" if default_timeout else ""))

        self.chk_disabled = QCheckBox("在本流程里临时禁用")

        # --- 这块积木「这一次」到底能调什么 ---------------------------------
        # 照引擎 blocks.OVERRIDABLE：wait 只有 seconds，tap 才有 text/region…
        # 不按能力裁剪的话，「等待 N 秒」也会显示「本次识别文字」这种填了没用的行。
        from .presets import describe_overridable

        caps = describe_overridable(self.game, str(item.get("block") or ""))
        #: 保存时也要用：只写"这块积木真能覆盖的参数"，别把界面上摆着
        #: 但不属于它的值（比如 dismiss_popup 不该有 stage）写进 overrides。
        self._caps = dict(caps)
        self.edit_ovr_seconds = QLineEdit()
        raw_seconds = ovr.get("seconds")
        if raw_seconds is not None:
            self.edit_ovr_seconds.setText(str(raw_seconds))
        self.edit_ovr_seconds.setPlaceholderText("秒 —— 留空 = 用积木默认")

        has_match = bool({"text", "region", "score_min", "contains"} & set(caps))
        rows_added = 0
        # 「本流程里叫」是整块积木的名字，不专属于某一步，但**放回主表单**：
        # 老代码和老测试都用 ``dialog.findChild(QFormLayout)`` 拿主表单再看行，
        # 单独做一个 form 会让它们找到空的那个。
        form.addRow("本流程里叫", self.edit_name)

        if "text" in caps:
            form.addRow("<b>本次识别文字</b>", self.edit_ovr_text)
            rows_added += 1
        if "value" in caps:
            # 「往输入框里打什么」。以前这一格完全没暴露，用户只能绕道
            # 「调度器字段 → 作为要输入的内容」——那是"取调度器下发的某个
            # 字段"，填 {{code}} 这种不是字段名的东西引擎会直接拒绝。
            # 填验证码正是这一格该干的事（见功能说明页「验证码怎么填」）。
            form.addRow("<b>本次要输入的内容</b>", self.edit_ovr_value)
            rows_added += 1
        if "key" in caps and self.box_ovr_key is not None:
            form.addRow("<b>本次按键</b>", self.box_ovr_key)
            rows_added += 1
        if "region" in caps:
            form.addRow("<b>本次限定区域</b>", _region_row(self, self.edit_ovr_region,
                                                       self.game, "本次限定区域"))
            rows_added += 1
        if "skip" in caps:
            skip_row = QWidget()
            skip_line = QHBoxLayout(skip_row)
            skip_line.setContentsMargins(0, 0, 0, 0)
            skip_line.setSpacing(6)
            skip_line.addWidget(self.edit_ovr_skip, 1)
            btn_pick_skip = QPushButton("拾取")
            btn_pick_skip.setObjectName("Ghost")
            btn_pick_skip.setCursor(Qt.PointingHandCursor)
            btn_pick_skip.setToolTip(
                "框一块**不要点**的区域。\n\n"
                "扫描积木会在 region 里逐个点，但落在这些框里的字会被跳过——\n"
                "比如服务器列表里的「已有角色」不该碰。\n\n"
                "多次拾取会累加（用分号隔开）。")
            btn_pick_skip.clicked.connect(self._pick_skip_region)
            skip_line.addWidget(btn_pick_skip)
            form.addRow("<b>跳过区块</b>", skip_row)
            rows_added += 1
        if "after_text" in caps:
            after_row = QWidget()
            after_line = QHBoxLayout(after_row)
            after_line.setContentsMargins(0, 0, 0, 0)
            after_line.setSpacing(6)
            after_line.addWidget(self.edit_ovr_after, 1)
            btn_pick_after = QPushButton("拾取")
            btn_pick_after.setObjectName("Ghost")
            btn_pick_after.setCursor(Qt.PointingHandCursor)
            btn_pick_after.setToolTip(
                "框一项「轮完之后再点它」的文字。\n\n"
                "典型用法：目标项在列表里每个选项下面都会出现（比如每个\n"
                "区服下面都有「天下无双」），逐个点的时候一点到它就停了。\n"
                "把目标项用「跳过区块」框住、再在这里选它，它就会躲过逐个点，\n"
                "留到最后单独点。\n\n"
                "也可以直接手打文字，或填 {{server}} 这类调度器字段。")
            btn_pick_after.clicked.connect(self._pick_after_text)
            after_line.addWidget(btn_pick_after)
            form.addRow("<b>轮完再点</b>", after_row)
            rows_added += 1
        if "score_min" in caps:
            form.addRow("本次置信度", self.edit_ovr_score)
            rows_added += 1
        if "min_chars" in caps:
            form.addRow("<b>至少几个字</b>", self.edit_ovr_min_chars)
            rows_added += 1
        if "stage" in getattr(self, "_caps", {}):
            form.addRow("<b>上报通道</b>", self.box_ovr_route)
            form.addRow("<b>上报哪个阶段</b>", self.box_ovr_stage)
            rows_added += 1
        if "contains" in caps:
            form.addRow("匹配方式", self.chk_ovr_contains)
            rows_added += 1
        # 本次点击坐标：只有 by=coords 才有。既能手填，也能截图拾取。
        if self.spin_ovr_x is not None and self.spin_ovr_y is not None:
            coord_row = QWidget()
            coord_line = QHBoxLayout(coord_row)
            coord_line.setContentsMargins(0, 0, 0, 0)
            coord_line.setSpacing(6)
            coord_line.addWidget(QLabel("X"))
            coord_line.addWidget(self.spin_ovr_x)
            coord_line.addWidget(QLabel("Y"))
            coord_line.addWidget(self.spin_ovr_y)
            btn_pick_coord = QPushButton("拾取点")
            btn_pick_coord.setObjectName("Ghost")
            btn_pick_coord.setCursor(Qt.PointingHandCursor)
            btn_pick_coord.setToolTip(
                "截图 → 在画面上点一下要点的位置 → 自动填好 X / Y。\n\n"
                "也可以直接在上面填数字。")
            btn_pick_coord.clicked.connect(self._pick_click_point)
            coord_line.addWidget(btn_pick_coord)
            coord_line.addStretch(1)
            form.addRow("<b>本次点击坐标</b>", coord_row)
            rows_added += 1
        if "offset" in caps:
            offset_row = QWidget()
            offset_line = QHBoxLayout(offset_row)
            offset_line.setContentsMargins(0, 0, 0, 0)
            offset_line.setSpacing(6)
            offset_line.addWidget(QLabel("左右"))
            offset_line.addWidget(self.spin_ovr_off_x)
            offset_line.addWidget(QLabel("上下"))
            offset_line.addWidget(self.spin_ovr_off_y)
            offset_line.addStretch(1)

            btn_pick_offset = QPushButton("拾取点")
            btn_pick_offset.setObjectName("Ghost")
            btn_pick_offset.setCursor(Qt.PointingHandCursor)
            btn_pick_offset.setToolTip(
                "截图 → 直接在画面上点一下要点的位置（比如复选框）→\n"
                "自动算出「相对位移」= 点击位置 − 识别到的文字框中心。\n\n"
                "不用再手猜数字：手填只能试一次跑一次，这个一次到位。")
            btn_pick_offset.clicked.connect(self._pick_offset_point)
            offset_line.addWidget(btn_pick_offset)

            form.addRow("<b>本次相对位移</b>", offset_row)
            rows_added += 1
        if "seconds" in caps:
            form.addRow("<b>本次等待秒数</b>", self.edit_ovr_seconds)
            rows_added += 1
        if "timeout" in caps:
            # 「等画面出现文字」这类**没有独立秒数**的积木，等待上限就是
            # 超时。以前这行叫「本次超时」、占位符只说"留空 = 用积木默认"，
            # 用户根本不知道"到底等多久"该填哪——填的就是这一格。
            only_timeout = ("seconds" not in caps and "after_wait" not in caps)
            label = "<b>本次最多等多久</b>" if only_timeout else "本次超时"
            form.addRow(label, self.edit_ovr_timeout)
            rows_added += 1
        self.recipe_options = None
        if _block_steps and _block_steps[0].action in RECIPES:
            configured = ovr.get("steps", {}).get("1", {}).get("options", ovr.get("options"))
            self.recipe_options = RecipeButton(_block_steps[0], self.game, configured, self)
            self.recipe_options.is_instance = True
            if self.recipe_options.action == "select_slot":
                self.recipe_options.setText("选角 · 框选位置和设置选中确认…")
                form.addRow("本次采集参数", self.recipe_options)
                preview = QLabel()
                preview.setWordWrap(True)
                preview.setTextFormat(Qt.PlainText)

                def describe_slot(options):
                    spec = self.recipe_options.defaults | (options or {})
                    box = game.ocr_result_region(spec["region"], spec.get("reference"))
                    total = spec["count"]
                    if box and type(total) is int and total > 0:
                        l, t, r, b = box
                        nx, ny = (total, 1) if spec["direction"] == "horizontal" else (1, total)
                        points = [f"{i+1}号 ({l+(2*(i%nx)+1)*(r-l)//(2*nx)},"
                                  f"{t+(2*(i//nx)+1)*(b-t)//(2*ny)})" for i in range(min(total, 6))]
                        hint = "  ".join(points) + (" …" if total > 6 else "")
                    else:
                        hint = "请先框选整排角色，让每格中心落在角色上。"
                    guard = spec.get("guard", {})
                    mode = {"change": "画面变化确认", "text": "文字确认"}.get(guard.get("mode"), "仅点击并等待")
                    preview.setText(f"按任务字段 {spec['field']} 选位，序号从 1 开始。\n"
                                    f"{hint}\n{mode}，最多重试 {guard.get('retries', 0)} 次。"
                                    "如需再点「进入」，请在后面接点击积木。")
                self.recipe_options.changed.connect(describe_slot)
                describe_slot(configured)
                form.addRow("点击预览", preview)
            else:
                form.addRow("本次采集参数", self.recipe_options)
            rows_added += 1
        self.scroll_options = None
        if _block_steps and _block_steps[0].action == "scroll_shots":
            configured = {**ovr.get("scroll", {}), **ovr.get("steps", {}).get("1", {}).get("scroll", {})}
            self.scroll_options = ScrollOptionsButton(self, self.game, _block_steps[0], configured)
            form.addRow("本次滚动连拍", self.scroll_options)
            rows_added += 1
        if "duration_ms" in caps:
            form.addRow("<b>划屏时长</b>", self.spin_duration)
            rows_added += 1
        form.addRow(_form_separator())
        self.pending_ocr_fields = []
        if "file" in caps:
            shot_step = _block_steps[0] if len(_block_steps) == 1 else None
            if shot_step and shot_step.action == "shot" and shot_step.match and shot_step.match.by == "ocr":
                name_row = QHBoxLayout()
                name_row.addWidget(self.edit_file, 1)
                self.fill_shot_name = QPushButton("按识别文字填入")
                self.fill_shot_name.setAutoDefault(False)
                name_row.addWidget(self.fill_shot_name)
                form.addRow("产出文件名", name_row)
                # Include other floating nodes too: they may subsequently join the same flow.
                self._used_shot_names = set()
                if flow is not None:
                    others = [i for i in (*flow.items, *flow.floating)
                              if i is not item and (not item.get("id") or i.get("id") != item["id"])]
                    scope = replace(flow, items=others)
                    self._used_shot_names = {n.lower() for n, _ in game.shot_sources_of_flow(scope)}
                prefix = re.match(r"([0-9]{2})_", str(shot_step.file or ""))
                self._shot_prefix = prefix.group(1) if prefix else "00"
                saved_name = self.edit_file.text().strip()
                self._auto_shot_name = not saved_name or item.get("_auto_shot_file") == saved_name
                self.edit_file.textEdited.connect(self._manual_shot_name)
                self.edit_ovr_text.textChanged.connect(self._suggest_shot_name)
                self.fill_shot_name.clicked.connect(lambda: self._suggest_shot_name(force=True))
                self._suggest_shot_name(initialize=bool(saved_name))
            else:
                form.addRow("产出文件名", self.edit_file)
            rows_added += 1
            if self.block and (self.block.key == "conditional_ocr" or self.block.key.startswith("conditional_ocr_")):
                self.ocr_source_box = SafeComboBox()
                self.ocr_source_box.addItem("选择已配置的返回字段…", "")
                for rule in self.game.result_ocr:
                    for source in [rule, *rule.get("fallbackSources", [])]:
                        for src in source["source"].split(";"):
                            name = src.strip().replace("{n}", "1")
                            self.ocr_source_box.addItem(f'{rule["fieldName"]} · {src.strip()}', name)
                self.ocr_source_box.activated.connect(
                    lambda i: self.edit_file.setText(self.ocr_source_box.itemData(i)) if i else None)
                controls = QHBoxLayout()
                controls.addWidget(self.ocr_source_box, 1)
                new_field = QPushButton("新建字段…")
                new_field.clicked.connect(self._new_ocr_field)
                controls.addWidget(new_field)
                form.addRow("条件 OCR", controls)
        if "after_wait" in caps:
            form.addRow("按键后等多久" if self._repeat_key else "点完等多久", self.spin_wait)
            rows_added += 1
        form.addRow("找不到时", self.box_missing)
        if "crop" in caps:
            form.addRow("裁切区域", _region_row(self, self.edit_crop, self.game, "裁切区域"))
            rows_added += 1
        if "masks" in caps:
            self.edit_masks.setPlaceholderText("旧版裁切后坐标。整屏框选请用下方「截图打码」")
            mask_row = QWidget()
            mask_line = QHBoxLayout(mask_row)
            mask_line.setContentsMargins(0, 0, 0, 0)
            mask_line.setSpacing(6)
            mask_line.addWidget(self.edit_masks, 1)
            btn_pick_mask = QPushButton("拾取")
            btn_pick_mask.setObjectName("Ghost")
            btn_pick_mask.setCursor(Qt.PointingHandCursor)
            btn_pick_mask.setToolTip(
                "框一块不要出现在截图里的区域。\n\n"
                "可多次拾取，区域会累加（用分号隔开）。\n"
                "遮罩使用裁切后的坐标；填了裁切区域时会自动换算。")
            btn_pick_mask.clicked.connect(self._pick_masks_region)
            mask_line.addWidget(btn_pick_mask)
            form.addRow("遮罩区域", mask_row)
            rows_added += 1
        form.addRow("前置条件", _when_row(self, self.edit_when))
        form.addRow("停止按键的条件" if self._repeat_key else "命中时跳过", self.edit_unless)
        form.addRow("检查区域" if self._repeat_key else "跳过条件区域",
                    _region_row(self, self.edit_unless_region, self.game))
        if self._repeat_key:
            form.addRow("最多按几次", self.spin_attempts)
        if any(s.action in ("shot", "scroll_shots") for s in _block_steps) or (self.block and self.block.file):
            self.redaction_button = QPushButton()
            self.redaction_button.clicked.connect(self._edit_redaction)
            self._refresh_redaction()
            form.addRow("截图打码", self.redaction_button)
            form.addRow("截图大类", self.edit_image_group)
        if any(s.action == "tap" and s.match and s.match.by == "ocr" for s in _block_steps):
            form.addRow("备用按钮文字", self.edit_fallback_text)
        # 调度器字段：只有分支积木才加这一行（key 输入框 + 「用在哪里」下拉）
        if self.edit_dyn_field is not None and self.box_dyn_target is not None:
            dyn_row = QWidget()
            dyn_line = QHBoxLayout(dyn_row)
            dyn_line.setContentsMargins(0, 0, 0, 0)
            dyn_line.setSpacing(8)
            dyn_line.addWidget(self.edit_dyn_field, 1)
            dyn_line.addWidget(self.box_dyn_target)
            form.addRow("调度器字段", dyn_row)
            self._dyn_row = dyn_row
        form.addRow("", self.chk_disabled)
        # 第 1 步那一页：标题用积木里的步骤名
        _first_title = "第 1 步"
        if _block_steps:
            _first_title = f"第 1 步 · {getattr(_block_steps[0], 'name', '') or _block_steps[0].action}"
        self._step_tabs.addTab(form_widget, _first_title)
        layout.addWidget(self._step_tabs)

        # 第 2 步及之后：每步一页，控件按这一步自己的能力集生成。
        # 第 1 步已经用上面的 300 行建好了（挂在 self.edit_ovr_* 上），
        # 这里只建其余的。
        self._step_widgets: dict[int, dict] = {1: self._first_step_widgets()}
        for _n, _st in enumerate(_block_steps[1:], start=2):
            self._step_widgets[_n] = self._build_step_page(_n, _st)

        tip = QLabel(
            "下面只列<b>这块积木这次真能调</b>的参数（按它的动作类型）："
            "「等待」只能改秒数，「点击 / 检查」才能改识别文字和区域。"
            "动作类型由积木定义，这里改不了。")
        tip.setObjectName("Dim")
        tip.setTextFormat(Qt.RichText)
        tip.setWordWrap(True)
        layout.addWidget(tip)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def invalid_fields(self) -> list[str]:
        """填了但格式不对的字段（保存前拦下来，不能静默丢弃）。"""
        bad: list[str] = []
        if self.item.get("block") == "press_until_visible" and not self.edit_unless.text().strip():
            bad.append("请填写按键停止条件")
        if self.edit_unless.text().strip() and not _parse_match(self.edit_unless.text()):
            bad.append("命中时跳过")
        if self.edit_unless_region.text().strip() and not _parse_rect(self.edit_unless_region.text()):
            bad.append("跳过条件区域")
        if self.edit_crop.text().strip() and _parse_rect(self.edit_crop.text()) is None:
            bad.append("裁切区域")
        if self.edit_masks.text().strip() and _parse_masks(self.edit_masks.text()) is None:
            bad.append("遮罩区域")
        if self.edit_when.text().strip() and _parse_match(self.edit_when.text()) is None:
            bad.append("前置条件")
        if self.edit_ovr_region.text().strip() and _parse_rect(self.edit_ovr_region.text()) is None:
            bad.append("本次限定区域")
        score = self.edit_ovr_score.text().strip()
        if score:
            try:
                value = float(score)
                if not 0 <= value <= 1:
                    bad.append("本次置信度")
            except ValueError:
                bad.append("本次置信度")
        min_chars = self.edit_ovr_min_chars.text().strip()
        if min_chars:
            try:
                value = int(min_chars)
                if not 1 <= value <= 200:
                    bad.append("至少几个字")
            except ValueError:
                bad.append("至少几个字")
        for index, widgets in self._step_widgets.items():
            field = widgets.get("timeout")
            if field is not None and (raw := field.text().strip()) and not valid_step_timeout(raw):
                bad.append("本次超时" if index == 1 else f"第 {index} 步超时")
        seconds_text = self.edit_ovr_seconds.text().strip()
        if seconds_text:
            try:
                value = float(seconds_text)
                if not 0 < value <= 600:
                    bad.append("本次等待秒数")
            except ValueError:
                bad.append("本次等待秒数")
        return bad

    def _first_step_widgets(self) -> dict:
        """第 1 步的控件句柄表。

        第 1 步的控件是上面那三百行直接建在 ``self.edit_ovr_*`` 上的
        （老代码和测试都按这个名字取），这里只做一张"名字 → 控件"的映射，
        让保存逻辑能用和后面几步一致的写法取值。
        """
        return {
            "text": getattr(self, "edit_ovr_text", None),
            "value": getattr(self, "edit_ovr_value", None),
            "region": getattr(self, "edit_ovr_region", None),
            "score_min": getattr(self, "edit_ovr_score", None),
            "min_chars": getattr(self, "edit_ovr_min_chars", None),
            "stage": getattr(self, "box_ovr_stage", None),
            "stage_route": self.box_ovr_route,
            "timeout": getattr(self, "edit_ovr_timeout", None),
            "contains": getattr(self, "chk_ovr_contains", None),
            "key": getattr(self, "box_ovr_key", None),
            "seconds": getattr(self, "edit_ovr_seconds", None),
            "offset": (getattr(self, "spin_ovr_off_x", None),
                       getattr(self, "spin_ovr_off_y", None)),
            "coords": (getattr(self, "spin_ovr_x", None),
                       getattr(self, "spin_ovr_y", None)),
            "duration_ms": getattr(self, "spin_duration", None),
        }

    def _build_step_page(self, index: int, step) -> dict:
        """给第 ``index`` 步建一页控件，返回句柄表。

        只建这一步**真能覆盖**的参数（``step_overridable``），不给它
        用不上的框——第 1 步那套是按整块积木的并集建的，第 2 步起按单步裁，
        这样"这一页能改什么"和引擎实际会接受什么严格一致。
        """
        from .presets import step_overridable

        page = QWidget()
        box = QFormLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(9)
        caps = step_overridable(step)
        widgets: dict = {}

        title = getattr(step, "name", "") or step.action
        box.addRow(QLabel(f"<b>{title}</b>（{step.action}）"))

        if "text" in caps:
            w = QLineEdit()
            _m = getattr(step, "match", None)
            cur = getattr(_m, "text", "") if _m is not None else ""
            w.setPlaceholderText(f"留空 = 不覆盖（积木默认「{cur}」）" if cur
                                 else "留空 = 不覆盖")
            box.addRow("<b>识别文字</b>", w)
            widgets["text"] = w
        if "value" in caps:
            w = QLineEdit()
            w.setPlaceholderText("留空 = 不覆盖；验证码填 {{code}}")
            box.addRow("<b>要输入的内容</b>", w)
            widgets["value"] = w
        if "region" in caps:
            w = QLineEdit()
            _m = getattr(step, "match", None)
            cur = _rect_text(getattr(_m, "region", None)) if _m is not None else ""
            w.setPlaceholderText(f"左,上,右,下 —— 留空 = 不覆盖"
                                 f"{(' ' + cur) if cur else ''}")
            box.addRow("<b>限定区域</b>", _region_row(self, w, self.game, "限定区域"))
            widgets["region"] = w
        if "score_min" in caps:
            w = QLineEdit()
            w.setPlaceholderText("0~1 —— 留空 = 不覆盖")
            box.addRow("置信度", w)
            widgets["score_min"] = w
        if "min_chars" in caps:
            w = QLineEdit()
            w.setPlaceholderText("留空 = 不覆盖")
            box.addRow("至少几个字", w)
            widgets["min_chars"] = w
        if "stage" in caps:
            group = (self.item.get("overrides") or {}).get("steps", {}).get(str(index), {})
            route = _stage_route_box(group.get("stage_route", ""), inherit=True)
            box.addRow("上报通道", route)
            widgets["stage_route"] = route
            w = SafeComboBox()
            w.addItem("用积木默认", "")
            w.setEditable(True)
            for _label, _value in STAGE_CHOICES:
                w.addItem(_label, _value)
            cur_stage = str(group.get("stage") or "")
            if cur_stage:
                _i = w.findData(cur_stage)
                if _i >= 0:
                    w.setCurrentIndex(_i)
                else:
                    w.setEditText(cur_stage)
            box.addRow("上报哪个阶段", w)
            widgets["stage"] = w
        if "contains" in caps:
            w = SafeComboBox()
            w.addItems(["（不改）", "包含即可", "必须完全相同"])
            box.addRow("匹配方式", w)
            widgets["contains"] = w
        if "timeout" in caps:
            group = (self.item.get("overrides") or {}).get("steps", {}).get(str(index), {})
            raw_timeout = group.get("timeout")
            w = QLineEdit("" if raw_timeout is None else str(raw_timeout))
            _cur = float(getattr(step, "timeout", 0) or 0)
            w.setPlaceholderText("秒 —— 留空 = 不覆盖"
                                 + (f"（当前 {_cur:g} 秒）" if _cur else ""))
            box.addRow("<b>最多等多久</b>", w)
            widgets["timeout"] = w
        if "seconds" in caps:
            w = QLineEdit()
            _cur = float(getattr(step, "seconds", 0) or 0)
            w.setPlaceholderText("秒 —— 留空 = 不覆盖"
                                 + (f"（当前 {_cur:g} 秒）" if _cur else ""))
            box.addRow("<b>等待秒数</b>", w)
            widgets["seconds"] = w
        if step.action in RECIPES:
            existing = (self.item.get("overrides") or {}).get("steps", {}).get(str(index), {})
            button = RecipeButton(step, self.game, existing.get("options"), self)
            button.is_instance = True
            widgets["options"] = button
            box.addRow("本次采集参数", button)
        if step.action == "scroll_shots":
            existing = (self.item.get("overrides") or {}).get("steps", {}).get(str(index), {})
            button = ScrollOptionsButton(self, self.game, step, existing.get("scroll"))
            widgets["scroll"] = button
            box.addRow("本次滚动连拍", button)
        if "duration_ms" in caps:
            w = SafeDoubleSpinBox()
            w.setRange(-1.0, 5000.0)
            w.setSpecialValueText("（不改）")
            w.setValue(-1.0)
            box.addRow("划屏时长(毫秒)", w)
            widgets["duration_ms"] = w
        if "offset" in caps:
            ox, oy = SafeSpinBox(), SafeSpinBox()
            for s_, name in ((ox, "左右"), (oy, "上下")):
                s_.setRange(-4000, 4000)
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(6)
            line.addWidget(QLabel("左右"))
            line.addWidget(ox)
            line.addWidget(QLabel("上下"))
            line.addWidget(oy)
            line.addStretch(1)
            box.addRow("相对位移", row)
            widgets["offset"] = (ox, oy)
        if not widgets:
            box.addRow(QLabel("这一步没有能单独调的参数"))
        else:
            # 留空 = 不覆盖，所以每页都得能"清空"
            hint = QLabel("留空的项保持积木原样")
            hint.setObjectName("Dim")
            box.addRow(hint)

        self._step_tabs.addTab(page, f"第 {index} 步 · {title}")
        return widgets

    def _has_input_step(self) -> bool:
        """这块积木里有没有"输入文字"的步骤？

        有的话默认把调度器字段当成"要输入的内容"，而不是"要识别的文字"。
        """
        if self.block is None:
            return False
        stack = list(self.block.steps)
        while stack:
            step = stack.pop()
            if getattr(step, "action", "") == "input":
                return True
            stack.extend(getattr(step, "then_steps", []) or [])
            stack.extend(getattr(step, "else_steps", []) or [])
        return False

    def _refresh_redaction(self):
        count = len(self.redaction.get("regions", []))
        common = len(self.game.redaction.get("regions", []))
        label = f"只用本项 {count} 处" if self.redaction.get("replace") else f"共用 {common} 处 + 本项 {count} 处"
        individual = len(self.redaction.get("by_file", {}))
        if individual:
            label = f"默认区域 · 另有 {individual} 张在「多图打码」单独设置"
        self.redaction_button.setText(label + " · 框选与预览…")

    def _edit_redaction(self):
        from .redaction_editor import RedactionDialog
        editor = RedactionDialog(self.game, self.redaction, self)
        if editor.exec() == QDialog.Accepted:
            overrides = self.redaction.get("by_file")
            self.redaction = editor.policy()
            if overrides:
                self.redaction.setdefault("regions", [])
                self.redaction["by_file"] = overrides
            self._refresh_redaction()
        editor.deleteLater()

    def _manual_shot_name(self, text):
        self._auto_shot_name = not text.strip()

    def _suggest_shot_name(self, _text=None, *, force=False, initialize=False):
        from pypinyin import lazy_pinyin

        text = self.edit_ovr_text.text().strip()
        raw = text or self._default_ocr_text
        # A runtime variable is resolved on the device, so it cannot name a fixed Studio output.
        spelling = "" if "{{" in raw else "".join(lazy_pinyin(unicodedata.normalize("NFKC", raw))).lower()
        stem = re.sub(r"[^a-z0-9]+", "_", spelling).strip("_")[:80].rstrip("_")
        self.fill_shot_name.setEnabled(bool(stem))
        if initialize or (not force and not self._auto_shot_name):
            return
        name = ""
        if stem and (text or force):
            base = self._shot_prefix + "_" + stem
            name = base + ".png"
            n = 2
            while name in self._used_shot_names:
                name = f"{base}_{n}.png"
                n += 1
        self._auto_shot_name = True
        self.edit_file.setText(name)

    def _new_ocr_field(self):
        from .page_ocr_results import FieldDialog
        source = self.edit_file.text().strip() or self.block.steps[0].file
        existing = {row["fieldKey"] for row in self.game.result_ocr + self.pending_ocr_fields}
        editor = FieldDialog(self.game, {"source": source}, existing, self)
        if editor.exec():
            rule = editor.value
            self.pending_ocr_fields.append(rule)
            name = rule["source"].split(";")[0].strip().replace("{n}", "1")
            self.edit_file.setText(name)
            first = self.ocr_source_box.count()
            for source in [rule, *rule.get("fallbackSources", [])]:
                for src in source["source"].split(";"):
                    self.ocr_source_box.addItem(rule["fieldName"] + " · " + src.strip(), src.strip().replace("{n}", "1"))
            self.ocr_source_box.setCurrentIndex(first)

    def _pick_skip_region(self) -> None:
        """框选成功后，把新区域追加到已有的跳过区块。"""
        region = _pick_with_move(self, self.game)
        if region is not None:
            current = self.edit_ovr_skip.text().strip()
            self.edit_ovr_skip.setText("; ".join(filter(None, (current, _rect_text(region)))))

    def _pick_masks_region(self) -> None:
        """框选遮罩并追加；旧 masks 使用裁切后坐标，这里自动换算。"""
        region = _pick_with_move(self, self.game)
        if region is None:
            return
        crop = _parse_rect(self.edit_crop.text())
        if crop:
            left, top, right, bottom = crop
            x1, y1 = max(region[0], left), max(region[1], top)
            x2, y2 = min(region[2], right), min(region[3], bottom)
            if x2 <= x1 or y2 <= y1:
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(
                    self, "遮罩区域",
                    "框选的区域不在裁切区域内。\n"
                    "旧版遮罩使用裁切后的坐标，请先在裁切区域里面框选。")
                return
            region = [x1 - left, y1 - top, x2 - left, y2 - top]
        current = self.edit_masks.text().strip()
        self.edit_masks.setText("; ".join(filter(None, (current, _rect_text(region)))))

    def _pick_after_text(self) -> None:
        """从框选的那一帧读取可选项，编辑器一直保持打开。"""
        from .ocr_probe import list_png_texts
        from .picker import pick_region_with_image

        with _moved_for_pick(self, self.game):
            snap = pick_region_with_image(self.game.width, self.game.height,
                                          window_title=self.game.window_hint())
        if snap is None:
            return

        def recognize(ocr):
            return list_png_texts(_ocr_crop_png(snap.image, snap.shot_region), ocr)

        texts = _run_ocr(self, recognize)
        if texts is None:
            return
        if not texts:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.information(
                self, "没认出文字",
                "这块区域里没识别出文字。\n\n"
                "检查「设置」页里的 OCR 服务地址是否填了、服务是否启动；"
                "也可以直接手动输入。")
            return

        from PySide6.QtWidgets import QInputDialog

        choice, ok = QInputDialog.getItem(
            self, "挑一项", "轮完之后再点哪一项：", texts, 0, False)
        if ok and choice:
            self.edit_ovr_after.setText(choice)

    def _pick_click_point(self) -> None:
        """拾取「本次点击坐标」：截图 → 点一下 → 填好 X / Y。

        **按窗口真实尺寸取点，不做缩放**（用户："拾取应该跟现有分辨率"）。
        拾取是从真实窗口上取的，拿脚本里声明的分辨率去缩它，等于凭空改动了
        用户点的位置——看着拾取很准，跑起来却偏。

        拾完如果真实尺寸和脚本声明不一致，**直接把脚本分辨率改成真实的**，
        让坐标系和窗口对齐，而不是每次都换算。
        """
        from .picker import pick_point_detail

        if self.spin_ovr_x is None or self.spin_ovr_y is None:
            return
        with _moved_for_pick(self, self.game):
            detail = pick_point_detail(self.game.width, self.game.height,
                                       window_title=self.game.window_hint())
        if detail is None:
            return
        point, shot = detail
        if self.game.launch and self.game.launch.follow_window_size:
            point = self.game.picked_point(point, shot)
            self.spin_ovr_x.setMaximum(self.game.width - 1)
            self.spin_ovr_y.setMaximum(self.game.height - 1)
            self.spin_ovr_x.setValue(point[0])
            self.spin_ovr_y.setValue(point[1])
            return
        self._picked_size = shot
        self.spin_ovr_x.setMaximum(shot[0])
        self.spin_ovr_y.setMaximum(shot[1])
        self.spin_ovr_x.setValue(int(point[0]))
        self.spin_ovr_y.setValue(int(point[1]))

        old = (self.game.width, self.game.height)
        if shot != old:
            QMessageBox.information(
                self, "已按实际窗口尺寸取点",
                f"拾取坐标为 ({point[0]}, {point[1]})，游戏窗口为 {shot[0]}×{shot[1]}。\n"
                f"点「保存」后，本游戏的分辨率将从 {old[0]}×{old[1]} 改为 "
                f"{shot[0]}×{shot[1]}。")

    def _pick_offset_point(self) -> None:
        """点取「相对位移」：截一张游戏画面，让用户直接点要点的位置。

        自动算出 offset = 点击位置 − 识别到的文字框中心。

        为什么要这么做：offset 的基准是 **OCR 返回的文字框中心**，那不是
        眼睛能直接读出来的东西——用户只能"猜一个数、跑一次、看偏多少"，
        来回好几轮。这里把基准点算出来，用户只要点一下目标控件，
        差值自动填好，一次到位。

        基准点怎么来：
        1. 先按当前「限定区域」把那一块裁出来单独识别（和引擎的做法一致，
           整图识别会丢掉小字）；
        2. 在识别结果里找「识别文字」命中的那一段，取它的中心。
        """
        from .picker import pick_point_with_capture
        from .ocr_probe import text_block_centre

        with _moved_for_pick(self, self.game):
            picked = pick_point_with_capture(self.game.width, self.game.height,
                                              window_title=self.game.window_hint())
        if picked is None:
            return
        point, capture = picked
        text = self.edit_ovr_text.text().strip() or self._default_ocr_text
        region = _parse_rect(self.edit_ovr_region.text()) or self._default_ocr_region
        if region:
            region = _region_to_shot(region, self.game, capture.shot_width, capture.shot_height)

        def recognize(ocr):
            data = bytes(capture.image.constBits())
            centre = text_block_centre(data, capture.shot_width, capture.shot_height,
                                       text, region, ocr)
            return centre or ()

        centre = _run_ocr(self, recognize) if text else ()
        if centre is None:
            return
        if not centre:
            QMessageBox.information(
                self, "没找到基准点",
                "没能在「本次限定区域」里认出识别文字，算不出相对位移。\n\n"
                f"你已经点的位置是 ({point[0]}, {point[1]})。\n"
                "可以先把上面两行填好（识别文字 / 限定区域），再点「拾取点」。")
            return

        dx = point[0] - centre[0]
        dy = point[1] - centre[1]
        dx, dy = self.game.picked_point((dx, dy), (capture.shot_width, capture.shot_height), offset=True)
        self.spin_ovr_off_x.setValue(dx)
        self.spin_ovr_off_y.setValue(dy)
        QMessageBox.information(
            self, "算好了",
            f"识别到的文字中心：({centre[0]}, {centre[1]})\n"
            f"你点的位置：({point[0]}, {point[1]})\n\n"
            f"相对位移 = [{dx}, {dy}]（已填好）")

    def _chosen_key(self):
        """当前选的按键。系统键手输数字要转成 **int**，别写成字符串。

        引擎 ``_apply_overrides`` 对 ``action="key"`` 的落点保留原始类型，
        ``str("82")`` 会被 rules.py 白名单拒掉（白名单只认别名或整数）。
        模拟器键位/坐标表的键名则一律保持字符串。
        """
        box = self.box_ovr_key
        if box is None:
            return ""
        if self._ovr_key_kind == "system" and box.isEditable():
            text = box.currentText().strip()
            if not text:
                return ""
            # 「（不改，用积木里的）」那一项的文本就是这句提示，别当键名存。
            # 注意不能用 currentIndex()==0 判断：setEditText 之后索引还是 0，
            # 手输的内容会被误判成"没填"。
            if text == self._KEY_UNSET_TEXT:
                return ""
            from .keychoices import parse_combo

            # 选中项是组合键（data 是 list）就用它——**但只当用户没改过文字时**。
            # setEditText("Ctrl+Shift+S") 之后 currentData 仍是上一次选中的
            # ['ctrl','a']，直接信 data 会把用户手打的内容悄悄盖掉。
            data = box.currentData()
            selected_text = box.itemText(box.currentIndex()) if box.currentIndex() >= 0 else ""
            text_changed = text != selected_text.strip()
            if isinstance(data, (list, tuple)) and data and not text_changed:
                return [str(part) for part in data]
            # 手打 "Ctrl+A"：按 + 拆成组合键
            if "+" in text:
                parts = parse_combo(text)
                return parts if len(parts) > 1 else (parts[0] if parts else "")
            # 手输的可能是键名（ENTER）、alias（enter）或数字（66），都认
            from .keychoices import value_of

            text = value_of(text)
            try:
                return int(text)
            except ValueError:
                return text
        chosen = box.currentData()
        return "" if chosen in (None, "") else str(chosen)

    def overrides_patch(self) -> dict:
        """本次要覆盖的参数（engine 的 ``BlockCall.overrides``）。

        只放真正填了的项；动作类型（action/steps）永远不出现——引擎会直接
        拒绝，等于把积木换成另一种动作。
        """
        ovr: dict = {}
        if self._repeat_key and self.spin_wait.value() >= 0:
            ovr["after_wait"] = round(self.spin_wait.value(), 3)
        text = self.edit_ovr_text.text().strip()
        if text:
            ovr["text"] = text
        # 要输入的内容：空 = 用积木默认，不写进 overrides
        value = self.edit_ovr_value.text().strip()
        if value:
            ovr["value"] = value
        region = _parse_rect(self.edit_ovr_region.text())
        if region:
            ovr["region"] = region
        score = self.edit_ovr_score.text().strip()
        if score:
            try:
                ovr["score_min"] = round(float(score), 3)
            except ValueError:
                pass
        min_chars = self.edit_ovr_min_chars.text().strip()
        if min_chars:
            try:
                ovr["min_chars"] = int(min_chars)
            except ValueError:
                pass
        # 跳过区块：分号隔开的多个矩形
        if "skip" in getattr(self, "_caps", {}):
            raw_skip = self.edit_ovr_skip.text().strip()
            if raw_skip:
                rects = []
                for part in raw_skip.replace("；", ";").split(";"):
                    rect = _parse_rect(part.strip())
                    if rect:
                        rects.append(rect)
                if rects:
                    ovr["skip"] = rects
        # 轮完再点：空串表示不点，就不写这一键（保持和积木默认一致）
        if "after_text" in getattr(self, "_caps", {}):
            after = self.edit_ovr_after.text().strip()
            if after:
                ovr["after_text"] = after

        # 上报阶段：**只有当这块积木真的支持 stage 时才写**。
        #
        # 不加这个判断的后果（线上 15:01 全挂）：任何积木打开对话框点保存，
        # 都会把下拉框里的默认值 success 写进 overrides。引擎收到
        # "dismiss_popup 的 overrides 里有 stage" → RuleError
        # "没能落到任何一步上" → 整份流程跑不起来。
        # 只写"这块积木能覆盖的参数"才安全。
        if "stage" in getattr(self, "_caps", {}):
            route = self.box_ovr_route.currentData()
            if route:
                ovr["stage_route"] = route
            stage = self._stage_value(self.box_ovr_stage)
            if stage:
                ovr["stage"] = stage
        timeout_text = self.edit_ovr_timeout.text().strip()
        if timeout_text:
            try:
                ovr["timeout"] = round(float(timeout_text), 3)
            except ValueError:
                pass
        contains_index = self.chk_ovr_contains.currentIndex()
        if contains_index:
            ovr["contains"] = contains_index == 1
        # 点击位置：**引擎只认 offset**（blocks.OVERRIDABLE 里没有 x/y），
        # 对 coords 是绝对的 `point + offset`。
        #
        # 坐标类积木只有「本次点击坐标」一个框（相对位移已按积木类型隐藏），
        # 填的落点减掉积木原点就是 offset；OCR 积木反过来，只有相对位移。
        if self._base_xy is not None and self.spin_ovr_x is not None \
                and self.spin_ovr_y is not None:
            base_x, base_y = self._base_xy
            off = [int(self.spin_ovr_x.value()) - base_x,
                   int(self.spin_ovr_y.value()) - base_y]
        else:
            off = [int(self.spin_ovr_off_x.value()),
                   int(self.spin_ovr_off_y.value())]
        # 两个都是 0 就当没填（回落到积木默认），避免写一堆无意义的 0
        if off[0] or off[1]:
            ovr["offset"] = off
        # 换按键：引擎按定位方式落到 match.key（press/key）或 step.key
        # （字面动作 key）。空字符串 = 不改，不写进 overrides。
        if self.box_ovr_key is not None:
            chosen = self._chosen_key()
            if chosen not in (None, ""):
                ovr["key"] = chosen
        seconds_text = self.edit_ovr_seconds.text().strip()
        if seconds_text:
            try:
                ovr["seconds"] = round(float(seconds_text), 3)
            except ValueError:
                pass
        # 划屏时长：-1 是"用积木默认"的哨兵值，不能写进 overrides
        duration = float(self.spin_duration.value())
        if duration >= 0:
            ovr["duration_ms"] = int(round(duration))

        if self._step_file and self.edit_file.text().strip():
            ovr["file"] = self.edit_file.text().strip()
        if self.recipe_options is not None and self.recipe_options.override is not None:
            ovr["options"] = self.recipe_options.override
        if self.scroll_options is not None and self.scroll_options.overrides:
            ovr["scroll"] = dict(self.scroll_options.overrides)

        # ---- 第 2 步及之后 -------------------------------------------------
        #
        # 每步各自一份参数，写进 overrides["steps"]["<序号>"]。
        # 第 1 步仍走上面那套平铺写法（引擎按"只落第 1 步"处理），
        # 这样老脚本、老测试一个字都不用动。
        extra: dict[str, dict] = {}
        for index, widgets in sorted(getattr(self, "_step_widgets", {}).items()):
            if index == 1:
                continue
            group = self._collect_step_group(widgets)
            if group:
                extra[str(index)] = group
        if extra:
            ovr["steps"] = extra
        return ovr

    @staticmethod
    def _stage_value(box) -> str:
        text = box.currentText().strip()
        if text == box.itemText(box.currentIndex()):
            return box.currentData() or ""
        return text

    @staticmethod
    def _collect_step_group(widgets: dict) -> dict:
        """收某一页（第 2 步及之后）填了的参数。留空 = 不覆盖。"""
        out: dict = {}
        for key in ("text", "value", "region", "score_min", "min_chars",
                    "timeout", "seconds"):
            w = widgets.get(key)
            if w is None:
                continue
            raw = w.currentText().strip() if hasattr(w, "currentText") \
                else w.text().strip()
            if not raw:
                continue
            if key == "region":
                rect = _parse_rect(raw)
                if rect:
                    out["region"] = rect
            elif key in ("score_min", "timeout", "seconds"):
                try:
                    out[key] = round(float(raw), 3)
                except ValueError:
                    pass
            elif key == "min_chars":
                try:
                    out[key] = int(raw)
                except ValueError:
                    pass
            else:
                out[key] = raw
        if "options" in widgets and widgets["options"].override is not None:
            out["options"] = widgets["options"].override
        if "scroll" in widgets and widgets["scroll"].overrides:
            out["scroll"] = dict(widgets["scroll"].overrides)
        if "stage" in widgets:
            stage = FlowItemDialog._stage_value(widgets["stage"])
            if stage:
                out["stage"] = stage
            route = widgets["stage_route"].currentData()
            if route:
                out["stage_route"] = route
        w = widgets.get("contains")
        if w is not None and w.currentIndex():
            out["contains"] = w.currentIndex() == 1
        w = widgets.get("duration_ms")
        if w is not None and float(w.value()) >= 0:
            out["duration_ms"] = int(round(float(w.value())))
        off = widgets.get("offset")
        if off is not None:
            ox, oy = off
            if int(ox.value()) or int(oy.value()):
                out["offset"] = [int(ox.value()), int(oy.value())]
        return out

    def accept(self) -> None:  # noqa: D401 - Qt 槽函数
        """保存前校验：格式不对就提示并留在对话框里。"""
        bad = self.invalid_fields()
        if bad:
            hint = ""
            QMessageBox.warning(
                self, "格式不对",
                "下面这些填了但格式认不出，请改好再保存（或清空表示不用）：\n\n· "
                + "\n· ".join(bad)
                + "\n\n<b>前置条件</b> 写 OCR:文字 或 coords:x,y\n"
                  "<b>区域</b> 写 左,上,右,下（如 100,200,600,900）"
                + hint)
            return
        if hasattr(self, "ocr_source_box"):
            name = self.edit_file.text().strip() or self.block.steps[0].file
            patterns = [re.escape(p.strip()).replace(r"\{n\}", "[0-9]+")
                        for rule in self.game.result_ocr + self.pending_ocr_fields
                        for source in [rule, *rule.get("fallbackSources", [])] for p in source["source"].split(";")]
            if not any(re.fullmatch(pattern, name) for pattern in patterns):
                QMessageBox.warning(self, "请选择返回字段", "这张图还没有对应的字段。请选择已有字段，或点「新建字段」设置识别范围和条件。")
                return
        if self.pending_ocr_fields:
            self.game.result_ocr.extend(self.pending_ocr_fields)
            self.pending_ocr_fields.clear()
        if self._picked_size is not None:
            self.game.width, self.game.height = self._picked_size
        super().accept()

    def result_patch(self) -> dict:
        """要写回流程项的字段（空值 = 删掉该覆盖，回落到积木默认）。"""
        patch: dict = {}
        if getattr(self, "_auto_shot_name", False) and self.edit_file.text().strip():
            patch["_auto_shot_file"] = self.edit_file.text().strip()
        if self.spin_attempts.value() > 1:
            patch["attempts"] = self.spin_attempts.value()
        unless_text = self.edit_unless.text().strip()
        original = self.item.get("unless")
        unless = dict(original) if original and unless_text == _match_text(original) else _parse_match(unless_text)
        if unless:
            region = _parse_rect(self.edit_unless_region.text())
            if region:
                unless["region"] = region
            elif unless.get("by") == "ocr":
                unless.pop("region", None)
            patch["unless"] = unless
        if group := self.edit_image_group.text().strip():
            patch["image_group"] = group
        if fallback := self.edit_fallback_text.text().strip():
            patch["fallback_text"] = fallback
        name = self.edit_name.text().strip()
        origin = self.block.label if self.block else ""
        if name and name != origin:
            patch["label"] = name
        file_name = self.edit_file.text().strip()
        if file_name and not self._step_file:
            patch["file"] = file_name
        wait = float(self.spin_wait.value())
        if wait >= 0 and not self._repeat_key:
            patch["after_wait"] = round(wait, 3)
        missing = ["", "retry", "skip", "stop"][self.box_missing.currentIndex()]
        if missing:
            patch["on_missing"] = missing
        crop = _parse_rect(self.edit_crop.text())
        if crop:
            patch["crop"] = crop
        masks = _parse_masks(self.edit_masks.text())
        if self.redaction:
            patch["redaction"] = self.redaction
        if masks:
            patch["masks"] = masks
        original_when = self.item.get("when")
        text = self.edit_when.text()
        when = original_when if text == _match_text(original_when) else _parse_match(text)
        if when:
            patch["when"] = when
        # 调度器字段：只有分支积木才有这一行；留空就删掉（回落到"不看调度器"）
        if self.edit_dyn_field is not None and self.box_dyn_target is not None:
            dynamic = _parse_dynamic({
                "field": self.edit_dyn_field.text().strip(),
                "target": self.box_dyn_target.currentData() or "text",
            })
            if dynamic:
                patch["dynamic"] = dynamic
        ovr = self.overrides_patch()
        if ovr:
            patch["overrides"] = ovr
        patch["disabled"] = bool(self.chk_disabled.isChecked())
        return patch


def _when_row(dialog: QWidget, line: QLineEdit) -> QWidget:
    """前置条件行：输入框 + 「拾取勾选框」按钮。

    为什么需要这个按钮
    ------------------
    "已勾选就跳过"要靠颜色判据（``color:左,上,右,下@占比``），但那个
    **占比阈值不是人能心算出来的**——得先量出"未勾时亮像素占多少"，
    才知道阈值该取多少。让用户手写 ``color:488,421,508,440@0.08``
    等于让人做一次图像统计，不现实。

    所以做成点选：框住复选框，程序自己量当前画面的亮像素占比，
    按"当前是空心的（未勾）"来反推一个合理阈值，再填进输入框。
    """
    holder = QWidget()
    box = QHBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(6)
    box.addWidget(line, 1)

    button = QPushButton("拾取勾选框")
    button.setObjectName("Ghost")
    button.setCursor(Qt.PointingHandCursor)
    button.setToolTip(
        "两步量出分界值，不用你猜任何数字：\n\n"
        "1. 框住复选框本身 → 量「未勾选」时的亮度占比；\n"
        "2. 按提示去游戏里勾上 → 再量一次「已勾选」；\n"
        "3. 自动取两次的中间值作为分界，填进前置条件。\n\n"
        "生成后：未勾 → 执行点击；已勾 → 自动跳过。")

    def _pick() -> None:
        from .picker import _alive
        from .ocr_probe import bright_ratio_of

        game = _game_of(dialog)
        if game is None:
            QMessageBox.information(dialog, "没有游戏", "先选中一个游戏再拾取。")
            return

        # --- 第 1 步：框出复选框 ---
        region = _pick_with_move(dialog, game)
        if not region:
            return
        if not _alive(line):
            return

        # --- 第 2 步：量「未勾选」状态 ---
        QMessageBox.information(
            dialog, "第 1/2 步",
            "接下来要量两次亮度，才能算出分界值。\n\n"
            "先确认游戏里的复选框是**没勾**的状态，然后点确定。\n"
            "（如果现在已经勾上了，请先去游戏里取消勾选）")
        unchecked = bright_ratio_of(game.name, region)
        if unchecked is None:
            QMessageBox.information(
                dialog, "量不出来",
                "读不到游戏画面，可能窗口被挡住了。把它放到前台再试。")
            return

        # --- 第 3 步：让用户勾上，再量一次 ---
        QMessageBox.information(
            dialog, "第 2/2 步",
            "现在去游戏里**把复选框勾上**，勾好之后回来点确定。\n\n"
            "（这一步是量'已勾选'长什么样，只量一次，不会动你的设置）")
        checked = bright_ratio_of(game.name, region)
        if checked is None:
            QMessageBox.information(dialog, "量不出来", "读不到游戏画面。")
            return

        low, high = sorted((unchecked, checked))
        if high - low < 0.02:
            QMessageBox.warning(
                dialog, "两次几乎一样",
                f"未勾 = {unchecked:.1%}，已勾 = {checked:.1%}，差别太小。\n\n"
                "可能的原因：\n"
                "· 框的位置没有盖住那个方框（请重框，只框小方框本身）\n"
                "· 勾选前后画面本来就没变化\n\n"
                "这个区域的亮度不足以区分勾没勾，换个框法再试。")
            return

        # 分界值取两次的中间：离两边都最远，最不容易误判
        threshold = round((low + high) / 2, 3)
        line.setText(
            f"color:{region[0]},{region[1]},{region[2]},{region[3]}@{threshold}")

        # 顺手对调：如果拾取时其实是"已勾"那一次更暗，说明亮=未勾，
        # 判据要反过来——这里用注释提醒，不自动改，免得用户困惑。
        hint = ""
        if checked < unchecked:
            hint = ("\n\n注意：这次量到「已勾」反而更暗，说明你这个复选框是"
                    "「勾上后变深色」。前置条件仍按「亮像素少=未勾」生成，"
                    "如果实际判断反了，把输入框里的条件删掉改用其它方式。")
        QMessageBox.information(
            dialog, "填好了",
            f"未勾选时亮像素占比 = {unchecked:.1%}\n"
            f"已勾选时亮像素占比 = {checked:.1%}\n\n"
            f"分界值取中间：{threshold:.1%}\n"
            f"  ≤ {threshold:.1%} → 认为还没勾 → 执行点击\n"
            f"  >  {threshold:.1%} → 认为已经勾了 → 自动跳过"
            + hint)

    button.clicked.connect(_pick)
    box.addWidget(button)
    return holder


@contextmanager
def _moved_for_pick(dialog: QWidget, game):
    """移开编辑器。隐藏正在 exec 的对话框会让 Qt 提前结束本次编辑。"""
    from .picker import _alive

    top = dialog.window()
    original = top.pos()
    target = _pick_position(top, game.window_hint())
    if target is not None:
        top.move(target)
    try:
        yield
    finally:
        if target is not None and _alive(top):
            top.move(original)


def _pick_with_move(dialog: QWidget, game):
    from .picker import pick_region

    with _moved_for_pick(dialog, game):
        return pick_region(int(game.width), int(game.height), window_title=game.window_hint())


def _game_of(dialog: QWidget):
    """从对话框往上找 game 属性（FlowItemDialog / BlockEditor 都带）。"""
    node = dialog
    depth = 0
    while node is not None and depth < 8:
        game = getattr(node, "game", None)
        if game is not None:
            return game
        node = node.parent() if hasattr(node, "parent") else None
        depth += 1
    return None


def _region_row(dialog: QWidget, line: QLineEdit, game: Game,
                what: str = "区域") -> QWidget:
    """「输入框 + 拾取」组合行。

    全屏游戏下没人知道该填什么数字，所以给一个按钮：截图 → 在图上拖方框 →
    自动把 ``[左,上,右,下]`` 填回来（已按游戏分辨率换算好）。
    """
    holder = QWidget()
    box = QHBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(6)
    box.addWidget(line, 1)

    button = QPushButton("拾取")
    button.setObjectName("Ghost")
    button.setCursor(Qt.PointingHandCursor)
    button.setToolTip(
        "点一下：把本窗口挪开 → 截一张游戏画面 → 在图上拖方框 → 自动填回坐标。\n"
        "适合全屏游戏：直接把要识别的区域框出来，不用猜数字。\n\n"
        "如果这个按钮会让程序崩溃，可以改用命令行工具截图后手填：\n"
        "  python tools\\pick_coords.py <游戏窗口标题>")

    def _pick() -> None:
        from .picker import _alive

        region = _pick_with_move(line.window(), game)
        if not _alive(line):
            return
        if region is None:
            return
        line.setText(",".join(str(v) for v in region))
        line.setFocus()

    button.clicked.connect(_pick)
    box.addWidget(button)
    return holder


def _region_to_shot(region, game, shot_w: int, shot_h: int) -> list[int]:
    """把**游戏坐标**的框换算回**截图坐标**。

    ``pick_region`` / ``Capture.to_game`` 交给外面的是游戏分辨率下的坐标
    （因为 flow.json 里的 region 就是这个语义）。但框选识别要拿它去原始截图上
    裁剪，截图尺寸往往和脚本声明的分辨率不一致（启动器 1920×1080 vs 脚本
    1370×771），不换算就会裁到画面另一块，一个字都读不到。
    """
    gw = max(1, int(game.width))
    gh = max(1, int(game.height))
    if (gw, gh) == (shot_w, shot_h):
        return [int(v) for v in region]
    sx = shot_w / gw
    sy = shot_h / gh
    left = round(int(region[0]) * sx)
    top = round(int(region[1]) * sy)
    right = round(int(region[2]) * sx)
    bottom = round(int(region[3]) * sy)
    left = max(0, min(left, shot_w - 1))
    top = max(0, min(top, shot_h - 1))
    right = max(left + 1, min(right, shot_w))
    bottom = max(top + 1, min(bottom, shot_h))
    return [left, top, right, bottom]


def _ocr_region_text(game, dialog: QWidget | None = None, *, popup_trigger: bool = False) -> tuple[str, str]:
    """框一块画面 → OCR 读出里面的字。

    返回 ``(文字, 失败原因)``。成功时原因为空；用户取消时两者都为空。

    两个曾经踩过的坑：

    1. **必须用拾取器自己的那张截图去裁剪**。事后再截一次游戏窗口不可靠：
       拾取器是置顶全屏窗口，一关 studio 主窗口就恢复显示，这时 BitBlt
       可能截到没刷新的画面。``pick_region_with_image`` 直接把那张图带回来。
    2. **框的坐标要用截图坐标**，不是换算后的游戏坐标。脚本写 1370×771、
       窗口实际 1920×1080 时，游戏坐标 y≈615 拿去裁 1080 高的图，裁到的是
       画面中间那块空白——一个字都认不出来。``region_shot`` 就是这个。
    """
    from .picker import find_game_window, pick_region_with_image

    # 先把**看得见的窗口**列出来（标题 + 尺寸），失败时原样告诉用户，
    # 别只说"没找到"——用户明明看着窗口在那儿，这句话等于没信息。
    # 这是实测踩过的：游戏是启动器拉起的，窗口标题和游戏名不一样
    # （「鹿鼎记怀旧」的游戏窗口可能叫别的），按名字匹配永远对不上。
    hwnd = find_game_window(game.window_hint(), allow_launcher=True,
                            expected_size=(int(game.width), int(game.height)))
    if not hwnd:
        from .picker import describe_visible_windows
        listing = describe_visible_windows(12)
        return "", (f"没找到「{game.name}」的窗口：按这个名字匹配不到任何可见窗口。\n\n"
                    f"当前屏幕上看得见的窗口：\n{listing}\n"
                    "游戏窗口的标题往往和游戏名不一样（比如启动器叫「XX启动器」、"
                    "游戏叫「XX」）。到「游戏」页把「窗口标题」填成列表里那个名字即可；\n"
                    "或者直接把游戏窗口切到前台再点一次框选。\n\n"
                    "也可以直接在左边手填。")

    snap = pick_region_with_image(int(game.width), int(game.height),
                                  window_title=game.window_hint(), allow_launcher=True)
    if snap is None:
        # 用户取消，或者截图失败。两种都不该弹窗（截图失败极少见）
        return "", ""
    if not snap.is_usable:
        return "", ("抓到的画面是空的或只有 1×1（窗口可能刚最小化/切换过）。\n"
                    "把游戏窗口切到前台、别最小化，再点一次框选识别。")

    from .ocr_probe import list_png_texts, read_png_region_text

    def recognize(ocr):
        png = _ocr_crop_png(snap.image, snap.shot_region)
        if popup_trigger:
            return list_png_texts(png, ocr=ocr)
        return read_png_region_text(png, ocr=ocr)

    text = _run_ocr(dialog, recognize)
    if text is None:
        return "", ""
    if not text:
        return "", ("框里没认出字。\n"
                    "• 框太小或框歪了（把整行字都框进去，宽一点没关系）\n"
                    "• OCR 服务没开（「设置」页里配的地址）\n"
                    "• 那块本来就没什么字")
    if popup_trigger:
        # 采集器逐块匹配，同一个提示框里的标题、正文和按钮不能连成一个条件。
        if len(text) == 1:
            return text[0], ""
        from PySide6.QtWidgets import QInputDialog

        selected, accepted = QInputDialog.getItem(
            dialog, "选择弹窗识别文字", "请选择一段能识别这个弹窗的文字，按钮位置可单独拾取。",
            text, 0, False)
        return (selected if accepted else ""), ""
    return text, ""


def _ocr_crop_png(image, region) -> bytes:
    from .ocr_probe import CROP_MARGIN

    left, top, right, bottom = region
    box = QRect(left, top, right - left, bottom - top)
    box = box.adjusted(-CROP_MARGIN, -CROP_MARGIN, CROP_MARGIN, CROP_MARGIN)
    box = box.intersected(image.rect())
    return _image_to_png(image.copy(box)) if not box.isEmpty() else b""


def _run_ocr(parent, recognize):
    """让用户可以取消慢请求。后台线程只持有截图及识别参数。"""
    from concurrent.futures import Future
    from threading import Thread

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QProgressDialog
    from .ocr_probe import _service_ocr
    from .picker import _alive

    # 在主线程取当前工作区配置。后台请求只持有地址和截图。
    owner = parent
    while owner is not None and getattr(owner, "ws", None) is None:
        owner = owner.parentWidget()
    url = owner.ws.settings.ocr_url if owner is not None else None
    result = Future()

    def worker():
        try:
            result.set_result(recognize(_service_ocr(url)))
        except Exception as error:
            result.set_exception(error)

    progress = QProgressDialog("正在识别所选画面…", "取消", 0, 0, parent)
    progress.setWindowTitle("OCR 识别")
    progress.setMinimumDuration(0)
    poll = QTimer(progress)

    def finish_if_ready():
        if result.done():
            progress.accept()

    poll.timeout.connect(finish_if_ready)
    poll.start(30)
    Thread(target=worker, daemon=True, name="studio-ocr").start()
    try:
        if progress.exec() == QDialog.Accepted and result.done():
            return result.result()
        return None
    finally:
        if _alive(progress):
            poll.stop()
            progress.deleteLater()


def _image_to_png(image) -> bytes:
    """把 QImage 编成 PNG 字节——OCR 服务只吃图片字节。"""
    if image is None or image.isNull():
        return b""
    try:
        from PySide6.QtCore import QBuffer, QByteArray
    except ImportError:
        return b""
    array = QByteArray()
    buffer = QBuffer(array)
    buffer.open(QBuffer.WriteOnly)
    try:
        image.save(buffer, "PNG")
        return bytes(array.data())
    finally:
        buffer.close()


def _text_with_ocr_row(dialog: QWidget, line: QLineEdit, game_of) -> QWidget:
    """「输入框 + 框选识别」组合行：手填或框选都行。

    ``game_of`` 是个取当前 Game 的小函数（页面上的当前游戏会变，
    不能在建控件时就把 game 定死）。
    """
    holder = QWidget()
    box = QHBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(6)
    box.addWidget(line, 1)

    button = QPushButton("框选识别")
    button.setObjectName("Ghost")
    button.setCursor(Qt.PointingHandCursor)
    button.setToolTip(
        "点一下：截一张游戏画面 → 把那个按钮/文字框出来 → 自动 OCR 读出上面的字填进来。\n"
        "不用手打，也不会打错字。\n\n"
        "也可以在左边直接手填。")
    button.setFixedHeight(28)

    def _pick() -> None:
        game = game_of()
        if game is None:
            return
        from .picker import _alive

        text, why = _ocr_region_text(game, line.window())
        if not _alive(line):
            return
        if not text:
            if why:                       # 空 why = 用户自己取消的，别弹东西
                QMessageBox.information(dialog, "没读到文字",
                                        why + "\n\n也可以直接在左边手填。")
            return
        line.setText(text)
        line.setFocus()

    button.clicked.connect(_pick)
    box.addWidget(button)
    return holder


def _pick_position(dialog: QWidget, game_title: str = "") -> "QPoint | None":
    """算拾取前把对话框挪到哪，既留在视线里、又不挡住游戏画面。

    之前写死 ``move(12, 12)``，对话框直接跳到屏幕左上角，用户会觉得
    "这东西怎么跑出软件了"。这里按实际情况算：

    1. 游戏窗口所在的那块区域要避开（截图要的是它，盖住就白截了）；
    2. 其余区域里，选**离对话框原来位置最近**的位置——这样看起来
       只是"稍微让了一下"，而不是飞走。

    返回屏幕坐标；算不出来就返回 None（原地不动）。
    """
    try:
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QGuiApplication

        screen = dialog.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return None
        avail = screen.availableGeometry()
        dw, dh = dialog.width(), dialog.height()
        origin = dialog.pos()

        # 游戏窗口在屏幕上的区域
        game_rect = None
        try:
            from .picker import find_game_window, window_client_rect
        except Exception:  # noqa: BLE001
            find_game_window = window_client_rect = None
        if find_game_window is not None:
            hwnd = find_game_window(game_title or "")
            if hwnd:
                rect = window_client_rect(hwnd)
                if rect:
                    game_rect = QRect(*rect)

        # 候选位置：四个角 + 原位置。挑一个不与游戏区域重叠、
        # 且离原位置最近的。
        margin = 16
        candidates = [
            QPoint(avail.left() + margin, avail.top() + margin),
            QPoint(avail.right() - dw - margin, avail.top() + margin),
            QPoint(avail.left() + margin, avail.bottom() - dh - margin),
            QPoint(avail.right() - dw - margin, avail.bottom() - dh - margin),
            origin,
        ]
        best = None
        best_score = None
        for point in candidates:
            box = QRect(point, dialog.size())
            if game_rect is not None and box.intersects(game_rect):
                continue                      # 会挡到游戏画面
            if not avail.contains(box.topLeft()):
                continue
            # 分数 = 离原位置的曼哈顿距离，越小越好
            score = abs(point.x() - origin.x()) + abs(point.y() - origin.y())
            if best_score is None or score < best_score:
                best, best_score = point, score
        return best
    except Exception:  # noqa: BLE001 —— 算不出来就原地不动，不要因此出错
        return None


def _needs_dynamic(block: Block | None) -> bool:
    """这块积木需不需要「调度器字段」？

    两类需要：

    * **分支**（``action == "branch"``）—— 判据文字常按区服换（不同区服
      登录界面上写的字不一样）。
    * **输入**（``action == "input"``）—— 要填的内容本来就来自调度器
      （手机号、验证码、角色名…），写死在脚本里毫无意义。

    其他积木暂时不需要，这一行就不出现。
    """
    if block is None:
        return False
    stack = list(block.steps)
    while stack:
        step = stack.pop()
        if getattr(step, "action", "") in ("branch", "input"):
            return True
        # 分支可以嵌套，往里一层层找
        stack.extend(getattr(step, "then_steps", []) or [])
        stack.extend(getattr(step, "else_steps", []) or [])
    return False


def _form_separator() -> QWidget:
    """QFormLayout 里的整行分隔线（QFormLayout 没有 addSeparator）。"""
    holder = QWidget()
    box = QHBoxLayout(holder)
    box.setContentsMargins(0, 4, 0, 4)
    box.addWidget(Separator())
    return holder


def _rect_text(value) -> str:
    if isinstance(value, (list, tuple)) and len(value) == 4:
        return ",".join(str(int(v)) for v in value)
    return ""


def _masks_text(value) -> str:
    if isinstance(value, list):
        rows = [_rect_text(row) for row in value if _rect_text(row)]
        return "; ".join(rows)
    return ""


def _match_text(value) -> str:
    if not isinstance(value, dict):
        return ""
    by = str(value.get("by") or "")
    if by == "ocr":
        return f"OCR:{value.get('text', '')}"
    if by == "coords":
        return f"coords:{value.get('x', 0)},{value.get('y', 0)}"
    if by == "color":
        region = value.get("region") or [0, 0, 0, 0]
        ratio = value.get("bright_ratio_max")
        if ratio is None:
            ratio = value.get("bright_ratio", 0)
        try:
            region_text = ",".join(str(int(v)) for v in region)
            return f"color:{region_text}@{float(ratio)}"
        except (TypeError, ValueError):
            return ""
    return ""


def _parse_rect(text: str):
    """``左,上,右,下`` → ``[int, int, int, int]``；格式不对返回 None。"""
    parts = [p.strip() for p in _normalise(text).split(",")]
    if len(parts) != 4:
        return None
    try:
        values = [int(float(p)) for p in parts]
    except ValueError:
        return None
    if not (values[0] < values[2] and values[1] < values[3]):
        return None
    return values


def _normalise(text: str) -> str:
    """全角标点/空格统一成半角，用户从别处复制粘贴时也能认。"""
    raw = str(text or "")
    for full, half in (("：", ":"), ("，", ","), ("；", ";"), ("　", " "),
                       ("（", "("), ("）", ")")):
        raw = raw.replace(full, half)
    return raw.strip()


def _parse_masks(text: str):
    rows = [_parse_rect(chunk) for chunk in _normalise(text).split(";") if chunk.strip()]
    rows = [r for r in rows if r is not None]
    return rows or None


def _parse_match(text: str):
    raw = _normalise(text)
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith("ocr:"):
        body = raw.split(":", 1)[1].strip()
        return Match(by="ocr", text=body).as_dict() if body else None
    if lowered.startswith("coords:"):
        body = raw.split(":", 1)[1].strip()
        parts = [p.strip() for p in body.split(",")]
        if len(parts) == 2:
            try:
                return Match(by="coords", x=int(float(parts[0])), y=int(float(parts[1]))).as_dict()
            except ValueError:
                return None
    if lowered.startswith("color:"):
        # 写法：color:左,上,右,下@0.08
        # 含义：这一块里的"亮像素占比"≤ 8% 才算命中。
        # 典型用途："复选框还是空心的（没勾）" —— 勾上之后框内变亮，
        # 占比超过上限，前置条件不成立，那一步就自动跳过。
        body = raw.split(":", 1)[1].strip()
        if "@" not in body:
            return None
        region_part, ratio_part = body.rsplit("@", 1)
        region = _parse_rect(region_part)
        if region is None:
            return None
        try:
            ratio = float(ratio_part)
        except ValueError:
            return None
        if not 0 <= ratio <= 1:
            return None
        return {
            "by": "color",
            "region": region,
            "bright_ratio_max": round(ratio, 3),
            "brightness": 120,
        }
    return None
