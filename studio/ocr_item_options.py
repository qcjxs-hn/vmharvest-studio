"""Select a representative inventory cell and define reusable, cell-relative OCR rules."""
import re
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QMessageBox, QPushButton, QSpinBox, QScrollArea, QVBoxLayout, QWidget,
)

from . import picker
from .ocr_item_preview import cell_crop, preview
from .ocr_regions import ReturnRegions


MODES = {"list": "按顺序返回", "unique": "相同文字只返回一次", "count": "只数命中格"}


def items_summary(items):
    if not items:
        return ""
    filters = [{"color":"颜色", "icon":"图标", "text":"文字"}.get(f.get("type"), "条件") for f in items.get("filters", [])]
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


class GridPreview(QLabel):
    selected = Signal(int, int)

    def __init__(self):
        super().__init__("载入截图后，点格子选择样本")
        self.setMinimumSize(190, 120)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background: #141c29; border-radius: 6px")
        self.image = None
        self.full_image = None
        self.roi = None
        self.cells = (1, 1)
        self.hits = None
        self.current = (0, 0)

    def fitted(self, image):
        size = image.size().scaled(self.size(), Qt.KeepAspectRatio)
        rect = QRect(QPoint(), size)
        rect.moveCenter(self.rect().center())
        return rect

    def image_rect(self):
        if self.full_image is None or self.roi is None:
            return self.fitted(self.image)
        frame = self.fitted(self.full_image)
        l, t, r, b = self.roi
        w, h = self.full_image.width(), self.full_image.height()
        x, y = l*frame.width()//w, t*frame.height()//h
        return QRect(frame.x()+x, frame.y()+y,
                     max(1, (r*frame.width()+w-1)//w-x), max(1, (b*frame.height()+h-1)//h-y))

    def paintEvent(self, event):
        if self.image is None:
            super().paintEvent(event)
            return
        rect = self.image_rect()
        painter = QPainter(self)
        if self.full_image is not None:
            painter.drawImage(self.fitted(self.full_image), self.full_image)
        else:
            painter.drawImage(rect, self.image)
        rows, cols = self.cells
        for row in range(rows):
            for col in range(cols):
                x, y = rect.x()+col*rect.width()//cols, rect.y()+row*rect.height()//rows
                w = (col+1)*rect.width()//cols-col*rect.width()//cols
                h = (row+1)*rect.height()//rows-row*rect.height()//rows
                cell = QRect(x, y, w, h).adjusted(0,0,-1,-1)
                if self.hits is not None:
                    hit = (row,col) in self.hits
                    painter.fillRect(cell, QColor(16,200,114,72) if hit else QColor(8,12,20,142))
                painter.setPen(QColor(236,240,250,160))
                painter.drawRect(cell)
        row,col = self.current
        painter.setPen(QPen(QColor("#ffcf52"), 3))
        painter.drawRect(QRect(QPoint(rect.x()+col*rect.width()//cols,rect.y()+row*rect.height()//rows),
                               QPoint(rect.x()+(col+1)*rect.width()//cols-1,rect.y()+(row+1)*rect.height()//rows-1)).adjusted(1,1,-1,-1))
        painter.end()

    def mousePressEvent(self, event):
        if self.image is not None:
            rect, pt = self.image_rect(), event.position().toPoint()
            if rect.contains(pt):
                rows,cols = self.cells
                self.selected.emit(((pt.y()-rect.y()+1)*rows-1)//rect.height(),
                                   ((pt.x()-rect.x()+1)*cols-1)//rect.width())


def filter_mask(area, colors, tolerance):
    from PIL import Image, ImageChops
    mask = Image.new("L", area.size)
    bands = area.split()
    for color in colors:
        rgb = bytes.fromhex(color[1:])
        chans = [band.point([255 if abs(v-ref) <= tolerance else 0 for v in range(256)])
                 for band, ref in zip(bands, rgb)]
        mask = ImageChops.lighter(mask, ImageChops.darker(chans[0], ImageChops.darker(chans[1], chans[2])))
    return mask


class TextCondition(QWidget):
    changed = Signal()
    removed = Signal()

    def __init__(self, owner, rule):
        super().__init__()
        self.owner = owner
        self.box = rule.get("box", [])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 4)
        self.match = QComboBox()
        for label,key in (("包含任一词","contains"), ("包含全部词","all_words"),
                          ("完全等于任一词","exact"), ("不含任何指定词","none")):
            self.match.addItem(label,key)
        self.match.setCurrentIndex(max(0,self.match.findData(rule.get("match","contains"))))
        self.terms = QLineEdit(" | ".join(rule.get("terms",[])))
        self.terms.setPlaceholderText("例如 续费 | 续购，多个词用 | 分隔")
        self.area = button("", self.pick)
        self.refresh()
        layout.addLayout(line(self.match, button("删除", self.removed.emit)))
        layout.addWidget(self.terms)
        layout.addWidget(self.area)
        self.match.currentIndexChanged.connect(lambda *_: self.changed.emit())
        self.terms.textChanged.connect(lambda *_: self.changed.emit())

    def refresh(self):
        self.area.setText("重选文字判断区" if self.box else "框选文字判断区（当前整格）")

    def pick(self):
        if self.owner.require_cell():
            cell = self.owner.cell
            box = pick_pixels(self.owner, cell, "框住要判断的按钮、标签或状态文字")
            if box:
                self.box = local_box(box,cell.width(),cell.height())
                self.refresh()
                self.changed.emit()

    def value(self):
        terms = list(dict.fromkeys(t.strip() for t in re.split(r"[|｜]",self.terms.text()) if t.strip()))
        if not terms:
            raise ValueError("请给每条文字条件填入至少一个判断词。")
        return dict(type="text", match=self.match.currentData(), terms=terms, box=self.box)


class ItemOptions(QDialog):
    preview_done = Signal(object, object, str)

    def __init__(self, field, items):
        super().__init__(field)
        self.setWindowTitle("逐格识别与物品筛选")
        self.field = field
        self.cell = None
        self.source = None
        self.sample = None
        self.region = None
        self.pixels = None
        self.grid = GridPreview()
        self.grid.selected.connect(self.select_cell)
        self.status = QLabel("可直接从游戏窗口抓图，也可打开已采集的原图。")
        self.status.setWordWrap(True)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.test_rules)
        self.value = {}
        filters = {f["type"]: f for f in items.get("filters", [])}
        color, icon = filters.get("color", {}), filters.get("icon", {})
        self.text_boxes = list(items.get("textBoxes") or ([items["textBox"]] if items.get("textBox") else []))
        self.preview_task = None
        self.visual_hits = None
        self.text_conditions = []
        self.text_panel = QWidget()
        self.text_layout = QVBoxLayout(self.text_panel)
        self.text_layout.setContentsMargins(0,0,0,0)
        self.use_text = QCheckBox("判断文字（OCR）")
        saved = [f for f in items.get("filters",[]) if f.get("type") == "text"]
        self.use_text.setChecked(bool(saved))
        for rule in saved or [{}]:
            self.add_condition(rule)
        self.separator = QComboBox()
        for label, sep in (("间隔点"," · "), ("空格"," "), ("换行","\n"), ("直接连接","")):
            self.separator.addItem(label,sep)
        self.separator.setCurrentIndex(max(0,self.separator.findData(items.get("separator"," · "))))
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
        self.preview.setMinimumHeight(72)
        self.preview.setWordWrap(True)
        self.color_area = button("框选颜色检查区", lambda: self.select("color_box"))
        self.text_area = button("", self.pick_returns)
        self.icon_area = button("截取图标样本", lambda: self.select("icon_box"))
        layout = QVBoxLayout(self)
        body = QHBoxLayout()
        layout.addLayout(body, 1)
        left = QVBoxLayout()
        body.addLayout(left, 5)
        left.addLayout(line(button("从游戏窗口抓图", lambda: self.load(True)),
                            button("打开样图", lambda: self.load(False))))
        self.pick_list = button("框选列表范围", self.select_list)
        self.pick_list.setEnabled(False)
        left.addWidget(self.pick_list)
        self.sample_label = QLabel()
        self.sample_label.setTextFormat(Qt.PlainText)
        self.sample_label.setWordWrap(True)
        left.addWidget(self.sample_label)
        self.zoom = QCheckBox("放大识别区")
        self.zoom.toggled.connect(self.update_zoom)
        self.zoom.setEnabled(False)
        left.addWidget(self.zoom)
        left.addWidget(self.grid, 1)
        left.addWidget(self.status)
        self.trial = button("试读当前样图", self.start_preview)
        self.trial.setEnabled(False)
        left.addWidget(self.trial)
        self.result_view = QPlainTextEdit()
        self.result_view.setReadOnly(True)
        self.result_view.setMaximumHeight(112)
        self.result_view.hide()
        left.addWidget(self.result_view)
        self.preview_done.connect(self.finish_preview)
        self.finished.connect(lambda *_: self.cancel_preview())
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        editor = QWidget()
        form = QFormLayout(editor)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        scroll.setWidget(editor)
        body.addWidget(scroll, 6)
        rules = field.detail_rules()
        if rules:
            notes = []
            for rule in rules:
                parts = []
                if rule.get("skip_locked"):
                    parts.append("跳过带锁条目")
                for color in rule.get("quality_hsv", []):
                    if (isinstance(color, list) and len(color) == 4
                            and all(isinstance(v, (int, float)) for v in color)
                            and 0 <= color[0] <= color[1] <= 360):
                        hue = round((color[0] + color[1]) / 2) % 360
                        swatch = QColor.fromHsv(hue, 190, 240).name()
                        parts.append(f'<span style="color:{swatch}">■</span> {color[0]}–{color[1]}°')
                if rule.get("dedup_names"):
                    parts.append("同名只保存一张")
                notes.append("、".join(parts) or "逐项保存详情")
            summary = QLabel("详情图来自「遍历集合并执行流程」。" + " / ".join(dict.fromkeys(notes)))
            summary.setTextFormat(Qt.RichText)
            summary.setWordWrap(True)
            form.addRow("截图时的筛选", summary)
        form.addRow("列表布局", line(self.rows, QLabel("行"), self.columns, QLabel("列")))
        form.addRow("当前样本格", self.preview)
        form.addRow(self.use_text, button("添加文字条件", self.new_condition))
        form.addRow(self.text_panel)
        form.addRow("命中后读取", self.text_area)
        form.addRow("多区域连接符", self.separator)
        form.addRow(self.use_color, button("从格内取色", self.pick_color))
        form.addRow("目标颜色", self.colors)
        form.addRow("颜色检查范围", self.color_area)
        form.addRow("颜色容差", self.tolerance)
        form.addRow("最低颜色占比", self.coverage)
        form.addRow(self.use_icon, self.icon_area)
        form.addRow("平均色差上限", self.icon_tol)
        def show_conditions():
            form.setRowVisible(self.text_panel, self.use_text.isChecked())
            for widget in (self.colors, self.color_area, self.tolerance, self.coverage):
                form.setRowVisible(widget, self.use_color.isChecked())
            form.setRowVisible(self.icon_tol, self.use_icon.isChecked())
        self.use_text.toggled.connect(show_conditions)
        self.use_color.toggled.connect(show_conditions)
        self.use_icon.toggled.connect(show_conditions)
        show_conditions()
        form.addRow("条件组合", self.combine)
        form.addRow("返回方式", self.mode)
        self.rows.valueChanged.connect(self.clear_sample)
        self.columns.valueChanged.connect(self.clear_sample)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.addButton(button("移除逐格设置", self.remove_settings), QDialogButtonBox.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        bounds = self.screen().availableGeometry()
        self.resize(min(960, bounds.width()-30), min(630, bounds.height()-60))
        for widget in (self.tolerance, self.coverage, self.icon_tol):
            widget.valueChanged.connect(self.queue_test)
        for widget in (self.use_color, self.use_icon, self.use_text):
            widget.toggled.connect(self.queue_test)
        self.colors.textChanged.connect(self.queue_test)
        self.combine.currentIndexChanged.connect(self.queue_test)
        self.mode.currentIndexChanged.connect(self.queue_test)
        self.separator.currentIndexChanged.connect(self.queue_test)
        self.refresh()
        try:
            sample = field.saved_sample()
            if sample is not None:
                self.set_sample(sample)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.status.setText(f"样图暂时无法恢复，可重新打开。{exc}")

    def update_zoom(self):
        self.grid.full_image = self.source if self.grid.roi and not self.zoom.isChecked() else None
        self.grid.update()

    def add_condition(self, rule):
        editor = TextCondition(self, rule)
        self.text_conditions.append(editor)
        self.text_layout.addWidget(editor)
        editor.changed.connect(self.queue_test)
        def remove():
            self.text_conditions.remove(editor)
            self.text_layout.removeWidget(editor)
            editor.deleteLater()
            if not self.text_conditions:
                self.use_text.setChecked(False)
            self.queue_test()
        editor.removed.connect(remove)

    def new_condition(self):
        if self.use_text.isChecked() or not self.text_conditions:
            self.add_condition({})
        self.use_text.setChecked(True)
        self.text_conditions[-1].terms.setFocus()
        self.queue_test()

    def pick_returns(self):
        if self.require_cell():
            dlg = ReturnRegions(self.cell, self.text_boxes, self)
            if dlg.exec():
                self.text_boxes = dlg.canvas.boxes
                self.refresh()

    def cancel_preview(self):
        if self.preview_task is not None:
            self.preview_task.set()
            self.preview_task = None

    def start_preview(self):
        if self.pixels is None or self.cell is None or (self.sample and self.sample.reference_only):
            return
        self.test_rules()
        try:
            items = self.settings()
        except ValueError as exc:
            QMessageBox.warning(self, "试读", str(exc))
            return
        self.cancel_preview()
        task = threading.Event()
        self.preview_task = task
        self.trial.setEnabled(False)
        self.result_view.hide()
        self.status.setText("正在用本地 OCR 试读样图…")
        source,kind,visual = self.pixels,self.field.kind.currentData(),self.visual_hits
        def worker():
            try:
                result,error = preview(source,items,kind,visual,task),""
            except Exception as exc:
                result,error = None,str(exc)
            if not task.is_set():
                self.preview_done.emit(task,result,error)
        threading.Thread(target=worker,daemon=True,name="sample-ocr").start()

    def finish_preview(self, task, result, error):
        if task is not self.preview_task:
            return
        self.preview_task = None
        self.trial.setEnabled(True)
        if error or result is None:
            self.status.setText("样图试读失败：" + error)
            return
        hits,value,details = result
        self.grid.hits = hits
        self.grid.update()
        self.status.setText(f"命中 {len(hits)} / {self.rows.value()*self.columns.value()} 格")
        self.result_view.setPlainText("返回值　" + (value or "（空）") + "\n" + "\n".join(details))
        self.result_view.show()

    def remove_settings(self):
        self.value = {}
        super().accept()

    def clear_sample(self):
        self.grid.cells = self.rows.value(), self.columns.value()
        self.select_cell(0, 0)
        self.queue_test()

    def queue_test(self):
        if self.grid.image is not None:
            self.cancel_preview()
            self.trial.setEnabled(self.cell is not None and not (self.sample and self.sample.reference_only))
            self.result_view.hide()
            self.grid.hits = None
            self.grid.update()
            self.timer.start(150)

    def test_rules(self):
        self.timer.stop()
        grid = self.grid
        if self.pixels is None:
            return
        rows, cols = grid.cells
        w,h = self.pixels.size
        grid.hits = None
        self.visual_hits = None
        enabled_color, enabled_icon = self.use_color.isChecked(), self.use_icon.isChecked()
        colors = self.palette()
        if rows > h or cols > w:
            message = "列表区域太小，请重选范围或减少行列。"
        elif enabled_color and (not colors or any(not re.fullmatch("#[0-9a-f]{6}", c) for c in colors)):
            message = "请先在样本格取色，或填写有效的颜色。"
        elif enabled_icon and not self.icon_data:
            message = "请先在样本格截取图标。"
        elif not (enabled_color or enabled_icon):
            message = f"未启用筛选，将读取全部 {rows*cols} 格。"
        else:
            grid.hits = set()
            # Construct one colour mask per image, then count matching pixels in each cell ROI.
            mask = filter_mask(self.pixels, colors, self.tolerance.value()) if enabled_color else None
            expected = bytes.fromhex(self.icon_data) if enabled_icon else b""
            for y in range(rows):
                for x in range(cols):
                    rect = (x*w//cols,y*h//rows,(x+1)*w//cols,(y+1)*h//rows)
                    checks = []
                    if enabled_color:
                        area = cell_crop(mask.crop(rect), self.color_box)
                        checks.append(area.histogram()[255]*100 >= self.coverage.value()*area.width*area.height)
                    if enabled_icon:
                        area = cell_crop(self.pixels.crop(rect), self.icon_box)
                        values = (v for iy in range(8) for ix in range(8)
                                  for v in area.getpixel(((2*ix+1)*area.width//16,(2*iy+1)*area.height//16)))
                        checks.append(sum(abs(a-b) for a,b in zip(values, expected)) <= self.icon_tol.value()*192)
                    if (all if self.combine.currentData() == "all" else any)(checks):
                        grid.hits.add((y,x))
            message = f"命中 {len(grid.hits)} / {rows*cols} 格。绿色为命中，暗色为跳过。"
        self.visual_hits = grid.hits
        if self.use_text.isChecked() and rows <= h and cols <= w:
            grid.hits = None
            message = "点「试读当前样图」查看文字判断、命中格和返回值。"
        row,col = grid.current
        if self.sample and self.sample.reference_only:
            message = "此列表图仅供定位。打开实际产出的详情图后，即可试读返回值。"
        self.status.setText(message + f"  当前样本为第 {row+1} 行、第 {col+1} 列。")
        grid.update()

    def refresh(self):
        self.text_area.setText(f"编辑 {len(self.text_boxes)} 个读取区" if self.text_boxes else "框选一个或多个读取区（当前整格）")
        self.color_area.setText("重选颜色区域" if self.color_box else "框选颜色区域（当前整格）")
        self.color_area.setToolTip(", ".join(map(str,self.color_box)) or "整格")
        self.icon_area.setText("重选图标样本" if self.icon_data else "截取图标样本")
        self.queue_test()

    def load(self, live):
        if live:
            result = self.field.window_image()
            if not result:
                return
            image = result[0]
            label = "游戏窗口抓图"
        else:
            name, _ = QFileDialog.getOpenFileName(self, "打开流程截图", "", "PNG (*.png)")
            if not name:
                return
            image = QImage(name)
            label = Path(name).name
        if image.isNull():
            QMessageBox.warning(self, "样图", "无法读取图片。")
            return
        try:
            self.set_sample(self.field.make_sample(image, label))
        except ValueError as exc:
            QMessageBox.warning(self, "识别区域", str(exc))
            return
    def set_sample(self, sample):
        if self.region is None:
            self.region = self.field.region_value()
        self.sample = sample
        self.source = sample.image
        self.sample_label.setText(("定位参考图　" if sample.reference_only else "当前样图　") + sample.label)
        self.pick_list.setEnabled(True)
        self.show_list()
        row, col = sample.cell
        self.select_cell(min(max(0, row), self.rows.value()-1), min(max(0, col), self.columns.value()-1))

    def select_list(self):
        box = pick_pixels(self, self.source, "框住列表中全部完整格子")
        if box:
            self.region = self.field.game.ocr_result_region(box, [self.source.width(), self.source.height()])
            self.show_list()

    def show_list(self):
        from PIL.ImageQt import fromqimage
        image = self.source
        self.grid.roi = None
        if self.region:
            l,t,r,b = self.region
            rw,rh = self.field.reference
            w,h = image.width(), image.height()
            x,y = l*w//rw,t*h//rh
            right, bottom = (r*w+rw-1)//rw, (b*h+rh-1)//rh
            self.grid.roi = (x,y,right,bottom)
            image = image.copy(x,y,right-x,bottom-y)
        self.zoom.setEnabled(bool(self.grid.roi))
        self.grid.image = image
        self.update_zoom()
        self.pixels = fromqimage(image).convert("RGB")
        self.clear_sample()

    def select_cell(self, row, col):
        image = self.grid.image
        if image is None:
            return
        self.grid.current = (row, col)
        rows,cols = self.grid.cells
        w,h = image.width(),image.height()
        if cols > w or rows > h:
            self.cell = None
            self.trial.setEnabled(False)
            self.preview.setText("请调整列表范围或行列数")
            return
        l,t = col*w//cols,row*h//rows
        self.cell = image.copy(l,t,(col+1)*w//cols-l,(row+1)*h//rows-t)
        self.preview.setPixmap(QPixmap.fromImage(self.cell).scaled(160,70,Qt.KeepAspectRatio,Qt.FastTransformation))
        self.queue_test()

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
            normalized = local_box(box, self.cell.width(), self.cell.height())
            if attr == "text_box":
                self.text_boxes = [normalized]
            else:
                setattr(self, attr, normalized)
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

    def settings(self):
        filters = []
        if self.use_color.isChecked():
            colors = self.palette()
            if not colors or not all(re.fullmatch("#[0-9a-f]{6}", c) for c in colors):
                raise ValueError("请取色或填写 #RRGGBB，多个颜色用逗号分隔。")
            filters.append(dict(type="color", colors=colors, box=self.color_box,
                                tolerance=self.tolerance.value(), coverage=self.coverage.value()))
        if self.use_icon.isChecked():
            if not self.icon_data:
                raise ValueError("请先从格内截取标记图标。")
            filters.append(dict(type="icon", signature=self.icon_data, box=self.icon_box,
                                tolerance=self.icon_tol.value()))
        if self.use_text.isChecked():
            if not self.text_conditions:
                raise ValueError("请添加文字条件。")
            filters.extend(f.value() for f in self.text_conditions)
        items = dict(rows=self.rows.value(), columns=self.columns.value(), filters=filters,
                     combine=self.combine.currentData(), aggregate=self.mode.currentData())
        if len(self.text_boxes) > 1:
            items.update(textBoxes=self.text_boxes, separator=self.separator.currentData())
        else:
            items["textBox"] = self.text_boxes[0] if self.text_boxes else []
        return items

    def accept(self):
        try:
            value = self.settings()
            if self.source is not None and self.cell is None:
                raise ValueError("行列数超过列表像素尺寸，请调整。")
        except ValueError as exc:
            QMessageBox.warning(self, "检查逐格设置", str(exc))
            return
        if self.source is not None:
            self.field.region.setText(",".join(map(str, self.region or [])))
        if self.sample is not None:
            self.field.pending_samples[self.field.sample_key()] = replace(self.sample, cell=self.grid.current)
        self.value = value
        super().accept()
