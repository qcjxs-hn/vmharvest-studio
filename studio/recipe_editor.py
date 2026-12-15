"""跨游戏积木的逐字段编辑器。复杂条件和操作数组可原样复制。"""
import json
import re
from copy import deepcopy

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
                               QColorDialog, QSpinBox, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .advanced_presets import RECIPES


def _detail_sample(parent, game, key, initial):
    from .ocr_item_options import pick_pixels
    from .picker import game_window_image

    row = QWidget(parent)
    layout = QVBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    is_color = key == "selection_color"
    edit = QLineEdit(initial if is_color else json.dumps(initial, ensure_ascii=False))
    layout.addWidget(edit)
    buttons = QHBoxLayout()
    layout.addLayout(buttons)

    def pick(live):
        if live:
            snapshot = game_window_image(parent, game)
            if not snapshot:
                return
            image = snapshot[0]
        else:
            path, _ = QFileDialog.getOpenFileName(parent, "打开列表样图", "", "图片 (*.png *.jpg *.bmp)")
            image = QImage(path) if path else QImage()
        if image.isNull():
            return
        image = image.scaled(game.width, game.height, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if is_color:
            pixel = pick_pixels(parent, image, "点选已选中卡片的高亮边框", point=True)
            if pixel:
                edit.setText(image.pixelColor(*pixel).name())
            return
        if key == "quality_box":
            card = pick_pixels(parent, image, "先框一张完整卡片")
            if not card:
                return
            l, t, r, b = card
            image = image.copy(l, t, r-l, b-t)
            box = pick_pixels(parent, image, "框选显示品质色的区域")
            if box:
                edit.setText(json.dumps([round(v * 1000 / size) for v, size in
                                         zip(box, (image.width(), image.height()) * 2)]))
            return
        box = pick_pixels(parent, image, "框住锁图标中固定不变的图案")
        if not box:
            return
        l, t, r, b = box
        if not (4 <= r-l <= 64 and 4 <= b-t <= 64):
            QMessageBox.warning(parent, "锁图标", "请紧贴锁图标内部框选 4～64 像素的区域。")
            return
        points = [[x, y, image.pixelColor(l+x, t+y).name()]
                  for y in (i*(b-t-1)//3 for i in range(4))
                  for x in (i*(r-l-1)//3 for i in range(4))]
        edit.setText(json.dumps(points))

    for label, live in (("从游戏窗口拾取", True), ("从样图拾取", False)):
        button = QPushButton(label)
        button.clicked.connect(lambda checked=False, use_window=live: pick(use_window))
        buttons.addWidget(button)
    return row, edit.text if is_color else lambda: json.loads(edit.text() or "[]")


class ReadFieldsEditor(QWidget):
    def __init__(self, game, values, parent=None):
        super().__init__(parent)
        self.game = game
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        buttons = QHBoxLayout()
        for label, slot in (("添加字段", self.add_field), ("删除", self.remove_field),
                            ("从游戏窗口框选", lambda: self.pick_area(True)),
                            ("从样图框选", lambda: self.pick_area(False))):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["变量名", "读取内容", "识别区域", "可缺省"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(max(44, self.fontMetrics().height() + 28))
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setColumnWidth(1, 82)
        self.table.setColumnWidth(3, 62)
        self.table.setMinimumHeight(145)
        layout.addWidget(self.table)
        hint = QLabel(f"游戏基准 {game.width} × {game.height}。选中一行再框选，区域留空读整张图。"
                      "勾选「可缺省」后，读不到该字段时继续执行。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        for field in values:
            self.add_row(field)
        if values:
            self.table.setCurrentCell(0, 0)

    def add_row(self, field):
        table = self.table
        row = table.rowCount()
        table.insertRow(row)
        name = QTableWidgetItem(field.get("name", ""))
        name.setData(Qt.UserRole, deepcopy(field))
        table.setItem(row, 0, name)
        kind = QComboBox()
        kind.addItem("文字", "text")
        kind.addItem("数字", "number")
        selected = field.get("type", "text")
        if kind.findData(selected) < 0:
            kind.addItem(str(selected), selected)
        kind.setCurrentIndex(kind.findData(selected))
        table.setCellWidget(row, 1, kind)
        table.setItem(row, 2, QTableWidgetItem(", ".join(map(str, field.get("region") or []))))
        optional = QTableWidgetItem()
        optional.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        optional.setCheckState(Qt.Checked if field.get("optional") else Qt.Unchecked)
        table.setItem(row, 3, optional)
        return row

    def add_field(self):
        row = self.add_row({})
        self.table.setCurrentCell(row, 0)
        self.table.editItem(self.table.item(row, 0))

    def remove_field(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())

    def pick_area(self, live):
        from .ocr_item_options import pick_pixels
        from . import picker

        row = self.table.currentRow()
        if row < 0:
            QMessageBox.information(self, "选择字段", "请先添加或选中要框选的字段。")
            return
        if live:
            result = picker.game_window_image(self.window(), self.game)
            if not result:
                return
            image, title = result
        else:
            path, _ = QFileDialog.getOpenFileName(self, "打开游戏画面样图", "", "图片 (*.png *.jpg *.jpeg *.bmp)")
            if not path:
                return
            image, title = QImage(path), "样图"
            if image.isNull():
                QMessageBox.warning(self, "打开失败", "无法读取这张图片。")
                return
        box = pick_pixels(self, image, f"{title}　框选「{self.table.item(row, 0).text() or '字段'}」的文字")
        if box:
            rect = self.game.ocr_result_region(box, [image.width(), image.height()])
            self.table.item(row, 2).setText(", ".join(map(str, rect)))

    def values(self):
        fields = []
        names = set()
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 0).text().strip()
            if not name or name in names:
                self.table.setCurrentCell(row, 0)
                raise ValueError(f"第 {row+1} 行需要填写唯一的变量名。")
            names.add(name)
            kind = self.table.cellWidget(row, 1).currentData()
            raw = self.table.item(row, 2).text().strip()
            try:
                rect = [int(n) for n in re.split(r"[,，\s]+", raw)] if raw else []
                if rect and not (len(rect) == 4 and 0 <= rect[0] < rect[2] <= self.game.width
                                  and 0 <= rect[1] < rect[3] <= self.game.height):
                    raise ValueError
            except ValueError:
                self.table.setCurrentCell(row, 2)
                raise ValueError(f"第 {row+1} 行区域应为游戏基准内的左、上、右、下四个坐标。") from None
            field = dict(self.table.item(row, 0).data(Qt.UserRole) or {})
            field.update(name=name, region=rect)
            if kind != "text" or "type" in field:
                field["type"] = kind
            optional = self.table.item(row, 3).checkState() == Qt.Checked
            if optional or "optional" in field:
                field["optional"] = optional
            fields.append(field)
        return fields


class RecipeButton(QPushButton):
    changed = Signal(dict)

    def __init__(self, step, game, override=None, parent=None):
        super().__init__("配置" + RECIPES[step.action].label + "…", parent)
        self.action = step.action
        self.recipe = RECIPES[step.action]
        self.game = game
        self.is_instance = False
        self.defaults = deepcopy(self.recipe.defaults | step.options)
        self.override = deepcopy(override)
        self.clicked.connect(self.configure)

    def configure(self):
        from .dialogs import _region_row
        if self.action in ("screen_query", "qr_capture", "icon_property"):
            if self.action == "screen_query":
                from .screen_query_editor import ScreenQueryDialog as Editor
            elif self.action == "qr_capture":
                from .return_editors import QrCaptureDialog as Editor
            else:
                from .return_editors import IconPropertyDialog as Editor
            dlg = Editor(self.game, self.defaults | (self.override or {}), self)
            if dlg.exec():
                if dlg.reset_requested:
                    self.override = None
                    self.changed.emit(deepcopy(self.defaults if self.is_instance else self.recipe.defaults))
                else:
                    self.override = dlg.result_options if dlg.result_options != self.defaults else None
                    self.changed.emit(dlg.result_options)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(self.recipe.label)
        current = self.defaults | (self.override or {})
        if self.action == "select_slot":
            current["region"] = self.game.ocr_result_region(current["region"], current.get("reference"))
        dlg.resize(710, min(650, 295 + 44 * len(current["fields"])) if self.action == "read_fields" else 650)
        layout = QVBoxLayout(dlg)
        info = QLabel(self.recipe.purpose + "\n" + self.recipe.example)
        info.setWordWrap(True)
        layout.addWidget(info)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        widget = QWidget()
        form = QFormLayout(widget)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        scroll.setWidget(widget)
        layout.addWidget(scroll)
        fields = {}
        window_rows = {}
        outcome_rows = {}
        item_rows = {}
        for key, description in self.recipe.fields.items():
            value = current[key]
            prototype = self.recipe.defaults[key]
            if self.action == "assess_action" and key == "learning":
                from .outcome_editor import OutcomeEditor
                row = OutcomeEditor(value, dlg)
                form.addRow(description, row)
                fields[key] = row.values
                outcome_rows[key] = row
                continue
            if self.action == "assess_action" and key == "mode":
                row = QComboBox()
                for title, code in (("记录操作前画面", "before"), ("判断结果", "check"), ("只采样", "collect")):
                    row.addItem(title, code)
                row.setCurrentIndex(max(0, row.findData(value)))
                form.addRow(description, row)
                fields[key] = row.currentData
                outcome_rows[key] = row
                continue
            if self.action == "read_fields" and key == "fields":
                editor = ReadFieldsEditor(self.game, value, dlg)
                form.addRow(editor)
                fields[key] = editor.values
                continue
            if self.action == "image_collage":
                if key in ("threshold", "columns", "width"):
                    row = QSpinBox()
                    row.setRange(*{"threshold": (0, 9999), "columns": (1, 12), "width": (80, 1280)}[key])
                    row.setValue(value)
                    read = row.value
                elif key == "group":
                    row = QComboBox()
                    row.setEditable(True)
                    groups = {s.image_group for b in self.game.blocks for s in b.steps}
                    for flow in self.game.flows:
                        for item in flow.items:
                            if isinstance(item, dict):
                                groups.add(item.get("image_group", ""))
                    row.addItems([""] + sorted(filter(None, groups)))
                    row.lineEdit().setPlaceholderText("全部大类，可选择或填写一个大类")
                    row.setCurrentText(value)
                    read = lambda w=row: w.currentText().strip()
                elif key == "fill":
                    row = QComboBox()
                    for label, mode in (("纯色", "solid"), ("透明", "transparent"), ("重复最后一张", "repeat")):
                        row.addItem(label, mode)
                    row.setCurrentIndex(max(0, row.findData(value)))
                    read = row.currentData
                else:
                    row = QPushButton(value)
                    def pick(_, w=row):
                        from PySide6.QtGui import QColor
                        color = QColorDialog.getColor(QColor(w.text()), dlg, "选择背景色")
                        if color.isValid():
                            w.setText(color.name())
                    row.clicked.connect(pick)
                    read = row.text
                form.addRow(description, row)
                fields[key] = read
                continue
            from .advanced_presets import WINDOW_CHOICES
            if self.action == "select_slot" and key == "direction":
                row = QComboBox()
                row.addItem("横排（从左到右）", "horizontal")
                row.addItem("竖排（从上到下）", "vertical")
                row.setCurrentIndex(max(0, row.findData(value)))
                read = row.currentData
            elif self.action == "select_slot" and key == "count":
                row = QSpinBox()
                row.setRange(1, 100)
                row.setValue(value)
                read = row.value
            elif self.action in ("window_control", "frame_export") and key in WINDOW_CHOICES:
                row = QComboBox()
                for label, code in WINDOW_CHOICES[key]:
                    row.addItem(label, code)
                row.setCurrentIndex(max(0, row.findData(value)))
                read = row.currentData
            elif self.action == "window_control" and key in ("timeout_ms", "monitor_index", "black_retry_frames"):
                row = QSpinBox()
                if key == "timeout_ms":
                    row.setRange(50, 30000)
                    row.setSuffix(" 毫秒")
                elif key == "black_retry_frames":
                    row.setRange(1, 60)
                    row.setSuffix(" 帧")
                else:
                    row.setRange(0, 64)
                    row.setSpecialValueText("自动跟随目标窗口")
                row.setValue(value)
                read = row.value
            elif self.action == "frame_export" and key in ("frames", "interval_ms"):
                row = QSpinBox()
                row.setRange(*( (2,60) if key=="frames" else (20,10000) ))
                row.setValue(value)
                read = row.value
            elif self.action == "foreach_item" and key in ("lock_marker", "selection_color", "quality_box"):
                row, read = _detail_sample(dlg, self.game, key, value)
            elif self.action == "foreach_item" and key == "reference":
                row = QLabel(f"{self.game.width} × {self.game.height}（游戏设置）")
                read = lambda: [self.game.width, self.game.height]
            elif key in ("region", "detail_name"):
                box = QLineEdit(",".join(map(str, value)))
                row = _region_row(dlg, box, self.game, description)
                read = lambda b=box: [int(i.strip()) for i in b.text().split(",") if i.strip()]
            elif isinstance(prototype, bool):
                row = QCheckBox()
                row.setChecked(value)
                read = row.isChecked
            elif isinstance(prototype, (dict, list)):
                row = QPlainTextEdit(json.dumps(value, ensure_ascii=False, indent=2))
                row.setMinimumHeight(100)
                read = lambda b=row: json.loads(b.toPlainText())
            else:
                row = QLineEdit(str(value))
                read = lambda b=row, t=type(prototype): t(b.text().strip())
            if key in {"body", "next", "actions", "move", "recovery", "trigger"}:
                editor = row
                menu = QComboBox()
                menu.addItem("插入操作或已有流程…", None)
                examples = [
                    ("点击识别到的文字", {"op":"tap","match":{"text":"全部"}}),
                    ("点击当前条目", {"op":"tap_item"}),
                    ("截图", {"op":"shot","file":"item_{item_id}.png"}),
                    ("等待", {"op":"wait","ms":400}),
                    ("返回", {"op":"key","key":"back"}),
                    ("拖动", {"op":"drag","from":[400,600],"to":[400,220],"ms":450}),
                    ("按下、移动、保持并释放", {"op":"gesture","path":[{"point":[200,300],"hold_ms":300},{"point":[420,300],"hold_ms":500}]}),
                    ("PC 鼠标悬停", {"op":"hover","point":[200,300],"ms":500}),
                    ("PC 滚轮缩放", {"op":"wheel","point":[400,300],"clicks":1}),
                ]
                for title, op in examples:
                    menu.addItem(title, op)
                for flow in self.game.flows:
                    if flow.python_source is None:
                        menu.addItem("流程 · " + (flow.label or flow.key), {"op":"flow","flow":flow.key})
                def insert(index, combo=menu, target=editor):
                    if index < 1:
                        return
                    selected = combo.itemData(index)
                    combo.setCurrentIndex(0)
                    try:
                        body = json.loads(target.toPlainText())
                        if not isinstance(body,list):
                            raise ValueError("需要操作数组")
                    except ValueError as exc:
                        QMessageBox.warning(dlg, "请先修正操作列表", str(exc))
                        return
                    body.append(selected)
                    target.setPlainText(json.dumps(body,ensure_ascii=False,indent=2))
                menu.activated.connect(insert)
                row = QWidget()
                group = QVBoxLayout(row)
                group.setContentsMargins(0,0,0,0)
                group.addWidget(editor)
                group.addWidget(menu)
            label = QLabel(description if self.action in ("window_control", "assess_action") else
                           "同时保存到 fields.json" if self.action == "read_fields" and key == "output" else f"{description}（{key}）")
            label.setWordWrap(True)
            form.addRow(label, row)
            fields[key] = read
            if self.action == "foreach_item":
                item_rows[key] = row
            if self.action == "window_control":
                window_rows[key] = row
            if self.action == "assess_action":
                outcome_rows[key] = row
        if self.action == "select_slot":
            from .slot_editor import SlotGuardEditor
            guard = SlotGuardEditor(dlg, self.game, current)
            form.addRow(guard)
        if item_rows:
            common = {"region","cols","max_pages","next","detail_mode"}
            basic = {"rows","identity","include","scope","body"}
            def show_item_options():
                detail = fields["detail_mode"]()
                for key, widget in item_rows.items():
                    form.setRowVisible(widget, key in common or ((key not in basic) if detail else (key in basic)))
            item_rows["detail_mode"].toggled.connect(show_item_options)
            show_item_options()
        if outcome_rows:
            def show_outcome_options():
                mode = fields["mode"]()
                shown = {"mode", "slot"}
                if mode != "before":
                    shown.update(("region", "timeout_ms", "unknown_to", "max_visits"))
                if mode == "check":
                    shown.update(("learning", "interval_ms", "confirm_frames", "failure_to", "save_pair"))
                for name, row in outcome_rows.items():
                    form.setRowVisible(row, name in shown)
            outcome_rows["mode"].currentIndexChanged.connect(show_outcome_options)
            show_outcome_options()
        if window_rows:
            def show_window_options():
                operation = fields["operation"]()
                source = fields["source"]()
                shown = {"operation", "variable"}
                if operation == "input":
                    shown.add("input")
                elif operation == "capture":
                    shown.add("source")
                    if source == "background":
                        shown.update(("background_first", "background_fallback"))
                    uses_wgc = source == "wgc" or (source == "background" and
                        (fields["background_first"]() == "wgc" or fields["background_fallback"]() != "stop"))
                    if uses_wgc:
                        shown.add("cursor_capture")
                    if uses_wgc or source == "dxgi":
                        shown.add("timeout_ms")
                    if source == "dxgi":
                        shown.update(("monitor_index", "retry_black"))
                        if fields["retry_black"]():
                            shown.add("black_retry_frames")
                for name, field in window_rows.items():
                    form.setRowVisible(field, name in shown)
            for name in ("operation", "source", "background_first", "background_fallback"):
                window_rows[name].currentIndexChanged.connect(show_window_options)
            window_rows["retry_black"].toggled.connect(show_window_options)
            show_window_options()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.RestoreDefaults)
        buttons.rejected.connect(dlg.reject)

        def save():
            result = {}
            for key, getter in fields.items():
                try:
                    value = getter()
                    if type(value) is not type(self.recipe.defaults[key]):
                        raise ValueError("值的类型与示例不符")
                    if key == "region" and value and (len(value) != 4 or value[2] <= value[0] or value[3] <= value[1]):
                        raise ValueError("区域应为 [左,上,右,下]")
                except (TypeError, ValueError) as exc:
                    QMessageBox.warning(dlg, "请检查参数", f"{key} · {exc}")
                    return
                result[key] = value
            if self.action == "select_slot":
                box = result["region"]
                if not box or not (0 <= box[0] < box[2] <= self.game.width and 0 <= box[1] < box[3] <= self.game.height):
                    QMessageBox.warning(dlg, "请拾取角色区域", "框选含全部角色的位置，四边须位于游戏客户区内。")
                    return
                span = box[2] - box[0] if result["direction"] == "horizontal" else box[3] - box[1]
                if span < result["count"] or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", result["field"]):
                    QMessageBox.warning(dlg, "请检查选位参数", "每个位置至少需要一个像素。任务字段填写 role_slot 这样的字段名。")
                    return
                try:
                    safety = guard.values()
                except ValueError as exc:
                    QMessageBox.warning(dlg, "请检查选位验证", str(exc))
                    return
                if safety or "guard" in self.defaults:
                    result["guard"] = safety
            if self.action in ("frame_export", "select_slot"):
                result["reference"] = [self.game.width, self.game.height]
            self.override = result if result != self.defaults else None
            self.changed.emit(result)
            dlg.accept()

        def reset():
            self.override = None
            self.changed.emit(deepcopy(self.defaults if self.is_instance else self.recipe.defaults))
            dlg.accept()

        buttons.accepted.connect(save)
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(reset)
        layout.addWidget(buttons)
        dlg.exec()
