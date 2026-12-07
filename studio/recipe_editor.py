"""跨游戏积木的逐字段编辑器。复杂条件和操作数组可原样复制。"""
import json
from copy import deepcopy

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .advanced_presets import RECIPES


class RecipeButton(QPushButton):
    changed = Signal(dict)

    def __init__(self, step, game, override=None, parent=None):
        super().__init__("配置" + RECIPES[step.action].label + "…", parent)
        self.recipe = RECIPES[step.action]
        self.game = game
        self.is_instance = False
        self.defaults = deepcopy(self.recipe.defaults | step.options)
        self.override = deepcopy(override)
        self.clicked.connect(self.configure)

    def configure(self):
        from .dialogs import _region_row
        dlg = QDialog(self)
        dlg.setWindowTitle(self.recipe.label)
        dlg.resize(710, 650)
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
        current = self.defaults | (self.override or {})
        for key, description in self.recipe.fields.items():
            value = current[key]
            prototype = self.recipe.defaults[key]
            if key == "region":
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
            label = QLabel(f"{description}（{key}）")
            label.setWordWrap(True)
            form.addRow(label, row)
            fields[key] = read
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
