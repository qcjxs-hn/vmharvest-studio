"""Select a representative inventory cell and define reusable, cell-relative OCR rules."""
import re

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
)

from . import picker


MODES = {"list": "按顺序返回", "unique": "相同文字只返回一次", "count": "只数命中格"}


def items_summary(items):
    if not items:
        return ""
    filters = ["颜色" if f["type"] == "color" else "图标" for f in items.get("filters", [])]
    joiner = "和" if items.get("combine") == "all" else "或"
    return f'{items["rows"]} 行 × {items["columns"]} 列 · {joiner.join(filters) or "每格"} · {MODES[items["aggregate"]]}'


def pick_pixels(parent, image, title, *, point=False):
    w, h = image.width(), image.height()
    bounds = parent.screen().availableGeometry()
    size = image.size()
    if w < 480 and h < 240:
        size.scale(QSize(480, 240), Qt.KeepAspectRatio)
    if size.width() > bounds.width() or size.height() > bounds.height():
        size.scale(bounds.size(), Qt.KeepAspectRatio)
    geometry = QRect(QPoint(), size)
    geometry.moveCenter(bounds.center())
    capture = picker.Capture(image, geometry.topLeft(), w, h, w, h, title, w / max(1, size.width()))
    overlay = picker.RegionPicker(capture, None, point_mode=point)
    try:
        overlay.setGeometry(geometry)
        overlay.hint.setText(title + ("\n点选，Esc 取消" if point else "\n拖动框选，松手确认，Esc 取消"))
        overlay.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        overlay.hint.adjustSize()
        if overlay.exec():
            return overlay.point() if point else overlay.region_shot()
    finally:
        overlay.deleteLater()


def signature(image):
    return "".join(image.pixelColor((2*x+1)*image.width()//16, (2*y+1)*image.height()//16).name()[1:]
                   for y in range(8) for x in range(8))


def local_box(box, w, h):
    l, t, r, b = box
    # Use ceil for left/top and floor for right/bottom, to recover the selected pixels on this sample.
    return [min(999, (1000*l+w-1)//w), min(999, (1000*t+h-1)//h),
            min(1000, max((1000*l+w-1)//w + 1, 1000*r//w)),
            min(1000, max((1000*t+h-1)//h + 1, 1000*b//h))]


def spin(value, low, high, suffix=""):
    box = QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    box.setSuffix(suffix)
    return box


def line(*widgets):
    row = QHBoxLayout()
    for widget in widgets:
        row.addWidget(widget)
    return row


def button(title, action):
    item = QPushButton(title)
    item.setAutoDefault(False)
    item.clicked.connect(action)
    return item


class ItemOptions(QDialog):
    def __init__(self, field, items):
        super().__init__(field)
        self.setWindowTitle("逐格识别与物品筛选")
        self.field = field
        self.cell = None
        self.value = {}
        filters = {f["type"]: f for f in items.get("filters", [])}
        color, icon = filters.get("color", {}), filters.get("icon", {})
        self.text_box = items.get("textBox", [])
        self.color_box = color.get("box", [])
        self.icon_box = icon.get("box", [])
        self.icon_data = icon.get("signature", "")
        self.rows = spin(items.get("rows", 1), 1, 64)
        self.columns = spin(items.get("columns", 1), 1, 64)
        self.mode = QComboBox()
        for k, label in MODES.items():
            self.mode.addItem(label, k)
        self.mode.setCurrentIndex(max(0, self.mode.findData(items.get("aggregate"))))
        self.combine = QComboBox()
        self.combine.addItem("任一条件命中", "any")
        self.combine.addItem("所有条件同时命中", "all")
        self.combine.setCurrentIndex(max(0, self.combine.findData(items.get("combine"))))
        self.use_color = QCheckBox("检查颜色")
        self.use_color.setChecked(bool(color))
        self.colors = QLineEdit(", ".join(color.get("colors", [])))
        self.colors.setPlaceholderText("从画面取色，或输入 #RRGGBB，可填多个")
        self.tolerance = spin(color.get("tolerance", 20), 0, 255)
        self.coverage = spin(color.get("coverage", 5), 1, 100, "%")
        self.use_icon = QCheckBox("检查图标")
        self.use_icon.setChecked(bool(icon))
        self.icon_tol = spin(icon.get("tolerance", 20), 0, 255)
        self.preview = QLabel("选择样本格后，可在放大的格子上取色或框选。")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(44)
        self.color_area = button("框选颜色检查区", lambda: self.select("color_box"))
        self.text_area = button("框选文字区", lambda: self.select("text_box"))
        self.icon_area = button("截取图标样本", lambda: self.select("icon_box"))
        form = QFormLayout(self)
        form.addRow(QLabel("先在字段窗口框选列表整体，再按可见完整格子填写行列。"))
        form.addRow("列表布局", line(self.rows, QLabel("行"), self.columns, QLabel("列")))
        form.addRow("选一个代表物品", line(button("从游戏窗口选格", lambda: self.load(True)),
                                      button("从样图选格", lambda: self.load(False))))
        form.addRow("", self.preview)
        form.addRow("每格读取范围", self.text_area)
        form.addRow(self.use_color, line(self.colors, button("从格内取色", self.pick_color)))
        form.addRow("颜色条件", line(self.color_area, QLabel("容差"), self.tolerance, QLabel("最低占比"), self.coverage))
        form.addRow(self.use_icon, line(self.icon_area, QLabel("平均色差上限"), self.icon_tol))
        form.addRow("条件组合", self.combine)
        form.addRow("返回方式", self.mode)
        self.rows.valueChanged.connect(self.clear_sample)
        self.columns.valueChanged.connect(self.clear_sample)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.addButton(button("移除逐格设置", self.remove_settings), QDialogButtonBox.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.refresh()

    def remove_settings(self):
        self.value = {}
        super().accept()

    def clear_sample(self):
        self.cell = None
        self.preview.setText("布局已更新，请重新选择样本格。")

    def refresh(self):
        for widget, box, name in ((self.text_area, self.text_box, "文字"), (self.color_area, self.color_box, "颜色")):
            widget.setText(f"重选{name}区域" if box else f"框选{name}区域（当前整格）")
            widget.setToolTip(", ".join(map(str, box)) or "整格")
        self.icon_area.setText("重选图标样本" if self.icon_data else "截取图标样本")

    def load(self, live):
        if live:
            result = self.field.window_image()
            if not result:
                return
            image = result[0]
        else:
            name, _ = QFileDialog.getOpenFileName(self, "打开流程截图", "", "PNG (*.png)")
            if not name:
                return
            image = QImage(name)
        if image.isNull():
            QMessageBox.warning(self, "样图", "无法读取图片。")
            return
        try:
            region = self.field.region_value()
        except ValueError as exc:
            QMessageBox.warning(self, "识别区域", str(exc))
            return
        if region:
            l,t,r,b = region
            rw,rh = self.field.reference
            w,h = image.width(), image.height()
            x,y = l*w//rw,t*h//rh
            image = image.copy(x,y,(r*w+rw-1)//rw-x,(b*h+rh-1)//rh-y)
        w, h = image.width(), image.height()
        rows, cols = self.rows.value(), self.columns.value()
        if rows > h or cols > w:
            QMessageBox.warning(self, "列表区域太小", "请选择覆盖全部格子的列表区域。")
            return
        point = pick_pixels(self, image, "点一个有代表性的物品", point=True) if rows*cols > 1 else (0, 0)
        if point is None:
            return
        col, row = ((point[0]+1)*cols-1)//w, ((point[1]+1)*rows-1)//h
        l,t = col*w//cols,row*h//rows
        self.cell = image.copy(l,t,(col+1)*w//cols-l,(row+1)*h//rows-t)
        self.preview.setPixmap(QPixmap.fromImage(self.cell).scaled(300, 84, Qt.KeepAspectRatio, Qt.FastTransformation))
        self.preview.setToolTip(f"第 {row+1} 行，第 {col+1} 列")

    def require_cell(self):
        if self.cell is None:
            QMessageBox.information(self, "选择代表物品", "请先从游戏窗口或样图选一个物品格。")
            return False
        return True

    def select(self, attr):
        if not self.require_cell():
            return
        title = {"text_box":"框住格内要读的名称或数值", "color_box":"框住要检查的色条、边框或区域",
                 "icon_box":"紧贴标记图标框选，尽量少包含背景"}[attr]
        box = pick_pixels(self, self.cell, title)
        if box:
            l,t,r,b = box
            setattr(self, attr, local_box(box, self.cell.width(), self.cell.height()))
            if attr == "icon_box":
                self.icon_data = signature(self.cell.copy(l,t,r-l,b-t))
                self.use_icon.setChecked(True)
            self.refresh()

    def pick_color(self):
        if self.require_cell():
            point = pick_pixels(self, self.cell, "点选品质色、色条或边框上的像素", point=True)
            if point is not None:
                color = self.cell.pixelColor(*point).name()
                colors = list(dict.fromkeys(self.palette() + [color]))
                self.colors.setText(", ".join(colors))
                self.use_color.setChecked(True)

    def palette(self):
        return [s.lower() for s in re.split(r"[,，;；\s]+", self.colors.text().strip()) if s]

    def accept(self):
        filters = []
        if self.use_color.isChecked():
            colors = self.palette()
            if not colors or not all(re.fullmatch("#[0-9a-f]{6}", c) for c in colors):
                QMessageBox.warning(self, "检查颜色", "请取色或填写 #RRGGBB，多个颜色用逗号分隔。")
                return
            filters.append(dict(type="color", colors=colors, box=self.color_box,
                                tolerance=self.tolerance.value(), coverage=self.coverage.value()))
        if self.use_icon.isChecked():
            if not self.icon_data:
                QMessageBox.warning(self, "检查图标", "请先从格内截取标记图标。")
                return
            filters.append(dict(type="icon", signature=self.icon_data, box=self.icon_box,
                                tolerance=self.icon_tol.value()))
        self.value = dict(rows=self.rows.value(), columns=self.columns.value(), filters=filters,
                          combine=self.combine.currentData(), aggregate=self.mode.currentData(), textBox=self.text_box)
        super().accept()
