"""按游戏配置随采集截图回传的 OCR 字段。"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox,
    QListWidget, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import picker
from .ocr_item_options import ItemOptions, pick_pixels, items_summary
from .model import slugify, unique_key


class FieldDialog(QDialog):
    def __init__(self, game, row, used_keys, parent):
        super().__init__(parent)
        self.setWindowTitle("OCR 返回字段")
        self.setMinimumWidth(500)
        self.game = game
        self.used_keys = used_keys
        self.reference = [game.width, game.height]
        self.value = {}
        self.label = QLineEdit(row.get("fieldName", ""))
        self.label.setPlaceholderText("例如 等级")
        self.key = QLineEdit(row.get("fieldKey", ""))
        self.key.setPlaceholderText("按显示名称生成拼音，也可填写业务方约定的键")
        self.auto_key = not self.key.text().strip()
        self.pinyin_button = QPushButton("用拼音填入")
        self.pinyin_button.setAutoDefault(False)
        self.pinyin_button.clicked.connect(self.use_pinyin_key)
        self.label.textChanged.connect(self.update_pinyin_key)
        self.key.textChanged.connect(self.key_changed)
        self.update_pinyin_key(self.label.text())
        self.source = QComboBox()
        self.source.setEditable(True)
        self.source_crops = {}
        for flow in game.flows:
            for name, crop in game.shot_sources_of_flow(flow):
                self.source_crops.setdefault(name, set()).add(crop)
        groups = {re.sub(r"[0-9]+(?=\.png$)", "{n}", name) for name in self.source_crops}
        self.series = sorted(g for g in groups if "{n}" in g)
        self.source.addItems(self.series + sorted(self.source_crops))
        self.items = row.get("items", {})
        self.source.setCurrentText(row.get("source", ""))
        self.source.lineEdit().setPlaceholderText("选择或输入流程产出的 PNG 文件名")
        self.kind = QComboBox()
        self.kind.addItem("文字", "text")
        self.kind.addItem("整数（取第一个）", "integer")
        self.kind.setCurrentIndex(max(0, self.kind.findData(row.get("kind"))))
        region = game.ocr_result_region(row.get("region"), row.get("reference"))
        self.region = QLineEdit(",".join(map(str, region)))
        self.hint = QLabel()
        self.update_hint()
        live = QPushButton("从游戏窗口框选")
        live.setObjectName("Primary")
        live.clicked.connect(self.pick_window)
        sample = QPushButton("从样图框选")
        sample.clicked.connect(self.pick_sample)
        pick_row = QHBoxLayout()
        pick_row.addWidget(live)
        pick_row.addWidget(sample)
        pick_row.addStretch()
        form = QFormLayout(self)
        form.addRow("显示名称", self.label)
        key_row = QHBoxLayout()
        key_row.addWidget(self.key, 1)
        key_row.addWidget(self.pinyin_button)
        form.addRow("字段键", key_row)
        sources = QHBoxLayout()
        sources.addWidget(self.source, 1)
        choose = QPushButton("选择多张…")
        choose.clicked.connect(self.choose_sources)
        sources.addWidget(choose)
        form.addRow("来源截图", sources)
        form.addRow("返回内容", self.kind)
        form.addRow("识别区域", self.region)
        form.addRow("", pick_row)
        form.addRow("", self.hint)
        self.item_button = QPushButton(items_summary(self.items) if self.items else "设置逐格识别、颜色或图标…")
        self.item_button.clicked.connect(self.configure_items)
        form.addRow("物品筛选", self.item_button)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def choose_sources(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("选择截图或编号系列")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("可同时选择多项。{n} 匹配本次采集的所有编号页。"))
        options = QListWidget()
        options.setSelectionMode(QAbstractItemView.MultiSelection)
        selected = [p.strip() for p in self.source.currentText().split(";") if p.strip()]
        for name in dict.fromkeys(self.series + sorted(self.source_crops) + selected):
            options.addItem(name)
            options.item(options.count()-1).setSelected(name in selected)
        layout.addWidget(options)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() and options.selectedItems():
            self.source.setCurrentText("; ".join(item.text() for item in options.selectedItems()))

    def configure_items(self):
        dialog = ItemOptions(self, self.items)
        if dialog.exec():
            self.items = dialog.value
            self.item_button.setText(items_summary(self.items) if self.items else "设置逐格识别、颜色或图标…")

    def update_pinyin_key(self, label):
        from pypinyin import lazy_pinyin

        spelling = "".join(lazy_pinyin(unicodedata.normalize("NFKC", label)))
        self.suggested_key = (unique_key(slugify(spelling, "field"), self.used_keys)
                              if re.search("[A-Za-z0-9]", spelling) else "")
        self.pinyin_button.setEnabled(bool(self.suggested_key))
        if self.auto_key:
            self.use_pinyin_key()

    def use_pinyin_key(self):
        self.key.setText(self.suggested_key)
        self.auto_key = True

    def key_changed(self, key):
        self.auto_key = not key.strip()

    def update_hint(self):
        self.hint.setText(f"游戏基准 {self.reference[0]} × {self.reference[1]}，填写左、上、右、下。留空识别整图。")

    def pick_window(self):
        result = self.window_image()
        if result:
            self.select_region(*result)

    def window_image(self):
        source = self.source.currentText().strip().replace("\\", "/")
        if not source:
            self.source.setFocus()
            self.source.showPopup()
            return
        patterns = [re.compile(re.escape(p.strip()).replace(r"\{n\}", "[0-9]+")) for p in source.split(";")]
        crops = {crop for name, rects in self.source_crops.items() if any(p.fullmatch(name) for p in patterns)
                 for crop in rects}
        if len(crops) > 1:
            QMessageBox.information(self, "选择识别区域", "不同流程对这张图的裁剪范围不同，请从对应流程的样图框选。")
            return
        hint = self.game.window_hint()
        hwnd = picker.find_game_window(hint)
        if not hwnd:
            own = {int(w.winId()) for w in QApplication.topLevelWidgets() if w.isVisible()}
            try:
                windows = [w for w in picker.visible_client_windows() if w[0] not in own]
            except OSError:
                windows = []
            if not windows:
                QMessageBox.information(self, "未找到游戏窗口", f"请打开「{self.game.name}」后再框选。")
                return
            choices = [f"{i}. {title}　{w} × {h}" for i, (_, title, w, h) in enumerate(windows, 1)]
            choice, ok = QInputDialog.getItem(self, "选择游戏窗口", f"请选择当前显示「{self.game.name}」的窗口", choices, 0, False)
            if not ok:
                return
            hwnd, hint, _, _ = windows[choices.index(choice)]
        # 隐藏正在 exec() 的编辑器会结束编辑。仅在抓取期间让它和主窗口透明。
        windows = [self]
        ancestor = self.parentWidget()
        while ancestor:
            if ancestor.isWindow() and ancestor not in windows:
                windows.append(ancestor)
            ancestor = ancestor.parentWidget()
        modal = QApplication.activeModalWidget()
        if modal and modal not in windows:
            windows.append(modal)
        opacities = [w.windowOpacity() for w in windows]
        try:
            for w in windows:
                w.setWindowOpacity(0)
            capture = picker._capture_blocking(self.game.width, self.game.height, hint, 180, window_handle=hwnd)
        finally:
            for w, opacity in zip(windows, opacities):
                w.setWindowOpacity(opacity)
        if not capture or min(capture.shot_width, capture.shot_height) < 5:
            QMessageBox.information(self, "未取得游戏画面", "请让游戏显示要识别的页面，再点「从游戏窗口框选」。")
            return
        image = capture.image
        crop = next(iter(crops), ())
        if crop:
            l, t, r, b = crop
            w, h = self.game.width, self.game.height
            if not (0 <= l < r <= w and 0 <= t < b <= h):
                QMessageBox.warning(self, "截图裁剪范围无效", "请检查来源截图在流程中的裁剪范围。")
                return
            left, right = round(l * image.width() / w), round(r * image.width() / w)
            top, bottom = round(t * image.height() / h), round(b * image.height() / h)
            image = image.copy(left, top, max(1, right - left), max(1, bottom - top))
        return image, hint

    def pick_sample(self):
        filename, _ = QFileDialog.getOpenFileName(self, "打开采集样图", "", "PNG 图片 (*.png)")
        if not filename:
            return
        image = QImage(filename)
        if image.isNull():
            QMessageBox.warning(self, "打开失败", "无法读取这张 PNG 图片。")
            return
        if self.select_region(image, Path(filename).name) and not self.source.currentText().strip():
            self.source.setCurrentText(Path(filename).name)

    def select_region(self, image, title):
        region = pick_pixels(self, image, f"{title}　游戏基准 {self.reference[0]} × {self.reference[1]}")
        if not region:
            return False
        self.region.setText(",".join(map(str, self.game.ocr_result_region(region, [image.width(), image.height()]))))
        self.update_hint()
        return True

    def region_value(self):
        raw = self.region.text().strip()
        region = [int(v) for v in re.split(r"[,，\\s]+", raw)] if raw else []
        if region and not (len(region) == 4 and 0 <= region[0] < region[2] <= self.reference[0]
                           and 0 <= region[1] < region[3] <= self.reference[1]):
            raise ValueError("识别区域需要位于基准图内，且有宽度和高度。")
        return region

    def accept(self):
        key, label = self.key.text().strip(), self.label.text().strip()
        src = self.source.currentText().strip().replace("\\", "/")
        try:
            if not key or key in self.used_keys or not label:
                raise ValueError("请填写唯一的字段键和显示名称。")
            sources = [p.strip() for p in src.replace("；", ";").split(";")]
            for name in sources:
                if (not name.lower().endswith(".png") or ":" in name or name.count("{n}") > 1
                        or re.search(r"[{}*?]", name.replace("{n}", ""))
                        or any(p in ("", ".", "..") for p in name.split("/"))):
                    raise ValueError("请选择 PNG 相对路径。编号写 {n}，多项用分号分隔。")
            src = "; ".join(dict.fromkeys(sources))
            region = self.region_value()
        except ValueError as exc:
            QMessageBox.warning(self, "请检查字段", str(exc))
            return
        self.value = dict(fieldKey=key, fieldName=label, source=src, kind=self.kind.currentData(),
                          reference=self.reference, region=region)
        if self.items:
            self.value["items"] = self.items
        super().accept()


class OcrResultsPage(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.game = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("OCR 识别返回"))
        layout.addWidget(QLabel("选择流程中的截图和识别区域，可按页逐格筛选颜色或图标。结果写入 result.properties。"))
        bar = QHBoxLayout()
        for title, action in (("添加字段", lambda: self.edit(-1)),
                              ("编辑", lambda: self.edit(self.table.currentRow()) if self.table.currentRow() >= 0 else None),
                              ("移除", self.remove)):
            button = QPushButton(title)
            button.clicked.connect(action)
            bar.addWidget(button)
        bar.addStretch()
        layout.addLayout(bar)
        self.table = QTableWidget(0, 6)
        self.table.setObjectName("OcrResultsTable")
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setHorizontalHeaderLabels(["字段键", "显示名称", "来源截图", "识别区域", "返回内容", "物品筛选"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.cellDoubleClicked.connect(lambda r, c: self.edit(r))
        layout.addWidget(self.table)

    def bind(self, game):
        self.game = game
        self.setEnabled(game is not None)
        rows = game.ocr_fields_at_game_size() if game else []
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            values = [row.get(k, "") for k in ("fieldKey", "fieldName", "source")]
            values += [", ".join(map(str, row.get("region", []))) or "整张图",
                       "整数" if row.get("kind") == "integer" else "文字"]
            values.append(items_summary(row.get("items") or {}) or "—")
            for j, value in enumerate(values):
                self.table.setItem(i, j, QTableWidgetItem(value))

    def edit(self, index):
        rows = self.game.result_ocr
        dialog = FieldDialog(self.game, rows[index] if index >= 0 else {},
                             {r["fieldKey"] for i, r in enumerate(rows) if i != index}, self)
        if dialog.exec():
            if index >= 0:
                rows[index] = dialog.value
            else:
                rows.append(dialog.value)
            self.bind(self.game)
            self.changed.emit()

    def remove(self):
        i = self.table.currentRow()
        if i >= 0:
            del self.game.result_ocr[i]
            self.bind(self.game)
            self.changed.emit()
