"""按游戏配置随采集截图回传的 OCR 字段。"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QListWidget, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from . import picker
from .ocr_item_options import ItemOptions, pick_pixels, items_summary
from .model import property_key
from . import ocr_samples


class FieldDialog(QDialog):
    def __init__(self, game, row, used_keys, parent):
        super().__init__(parent)
        self.setWindowTitle("OCR 返回字段")
        self.setMinimumWidth(500)
        self.game = game
        self.sample_db = None
        self.pending_samples = {}
        ancestor = parent
        while ancestor is not None:
            workspace = getattr(getattr(ancestor, "ws", None), "path", None)
            if workspace:
                self.sample_db = ocr_samples.database_path(Path(workspace).resolve())
                break
            ancestor = ancestor.parentWidget()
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
        self.detail_sources = {}
        for flow in game.flows:
            for name, crop in game.shot_sources_of_flow(flow, detail_sources=self.detail_sources):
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
        self.return_empty = QCheckBox("空值也返回此字段")
        self.return_empty.setChecked(row.get("returnEmpty") is True)
        self.return_empty.setToolTip('字段已采集、所有来源都没有值时，返回空字符串 ""。计数 0 始终返回。')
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
        form.addRow("返回内容", self.kind)
        form.addRow("空值处理", self.return_empty)
        self.areas = []
        for option in [row, *row.get("fallbackSources", [])]:
            rect = game.ocr_result_region(option.get("region"), row.get("reference"))
            self.areas.append([option.get("source", ""), ",".join(map(str, rect))])
        self.area_index = 0
        self.area_selector = QComboBox()
        self.area_selector.currentIndexChanged.connect(self.select_area)
        controls = QHBoxLayout()
        controls.addWidget(self.area_selector, 1)
        for caption, method in (("添加备用", self.add_area), ("上移", lambda: self.move_area(-1)),
                                ("下移", lambda: self.move_area(1)), ("移除", self.remove_area)):
            btn = QPushButton(caption)
            btn.setAutoDefault(False)
            btn.clicked.connect(method)
            controls.addWidget(btn)
        form.addRow("识别顺序", controls)
        form.addRow("", QLabel("首选截图缺失或读不到值时，依次尝试备用区域。"))
        form.addRow("来源截图", sources)
        self.refresh_areas(0)
        self.source.currentTextChanged.connect(self.area_edited)
        self.region.textChanged.connect(self.area_edited)
        form.addRow("识别区域", self.region)
        form.addRow("", pick_row)
        form.addRow("", self.hint)
        self.item_button = QPushButton(items_summary(self.items) if self.items else "设置文字判断、多区域读取及筛选…")
        self.item_button.clicked.connect(self.configure_items)
        form.addRow("物品筛选", self.item_button)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def area_title(self, index):
        name = self.areas[index][0] or "请选择截图"
        return ("首选" if index == 0 else f"备用 {index}") + " · " + name

    def area_edited(self):
        if self.area_index >= 0:
            self.areas[self.area_index] = [self.source.currentText(), self.region.text()]
            self.area_selector.setItemText(self.area_index, self.area_title(self.area_index))

    def select_area(self, index):
        if index < 0:
            return
        self.area_index = -1
        source, region = self.areas[index]
        self.source.setCurrentText(source)
        self.region.setText(region)
        self.area_index = index

    def refresh_areas(self, index):
        self.area_selector.blockSignals(True)
        self.area_selector.clear()
        self.area_selector.addItems([self.area_title(i) for i in range(len(self.areas))])
        self.area_selector.setCurrentIndex(index)
        self.area_selector.blockSignals(False)
        self.select_area(index)

    def add_area(self):
        self.areas.append(["", ""])
        self.refresh_areas(len(self.areas) - 1)
        self.source.setFocus()

    def remove_area(self):
        if len(self.areas) > 1:
            i = self.area_index
            del self.areas[i]
            self.refresh_areas(min(i, len(self.areas) - 1))

    def move_area(self, offset):
        i = self.area_index
        other = i + offset
        if 0 <= other < len(self.areas):
            self.areas[i], self.areas[other] = self.areas[other], self.areas[i]
            self.refresh_areas(other)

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
            self.item_button.setText(items_summary(self.items) if self.items else "设置文字判断、多区域读取及筛选…")

    def sample_key(self):
        return ocr_samples.source_key(self.source.currentText())

    def saved_sample(self):
        source = self.sample_key()
        if source in self.pending_samples:
            return self.pending_samples[source]
        return ocr_samples.load_sample(self.sample_db, self.game.key, source, self.key.text().strip())

    def detail_rules(self):
        rules = []
        for pattern, options in self.detail_sources.items():
            matcher = re.compile(re.escape(pattern).replace(r"\{n\}", r"[0-9]+"))
            if any(p == pattern or matcher.fullmatch(p) for p in self.sample_key().split(";")):
                rules.extend(options)
        return rules

    def make_sample(self, image, label):
        is_overview = any(re.fullmatch(re.escape(o["overview_file"]).replace(r"\{n\}", r"[0-9]+"), label)
                          for o in self.detail_rules() if o.get("overview_file"))
        return ocr_samples.Sample(image, label, is_overview)

    def update_pinyin_key(self, label):
        self.suggested_key = property_key(label, self.used_keys)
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
        if result and self.select_region(*result):
            self.pending_samples[self.sample_key()] = self.make_sample(result[0], "游戏窗口抓图")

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
        result = picker.game_window_image(self, self.game)
        if not result:
            return
        image, hint = result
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
        if self.select_region(image, Path(filename).name):
            if not self.source.currentText().strip():
                self.source.setCurrentText(Path(filename).name)
            self.pending_samples[self.sample_key()] = self.make_sample(image, Path(filename).name)

    def select_region(self, image, title):
        region = pick_pixels(self, image, f"{title}　游戏基准 {self.reference[0]} × {self.reference[1]}")
        if not region:
            return False
        self.region.setText(",".join(map(str, self.game.ocr_result_region(region, [image.width(), image.height()]))))
        self.update_hint()
        return True

    def region_value(self, text=None):
        raw = (self.region.text() if text is None else text).strip()
        region = [int(v) for v in re.split(r"[,，\\s]+", raw)] if raw else []
        if region and not (len(region) == 4 and 0 <= region[0] < region[2] <= self.reference[0]
                           and 0 <= region[1] < region[3] <= self.reference[1]):
            raise ValueError("识别区域需要位于基准图内，且有宽度和高度。")
        return region

    def accept(self):
        key, label = self.key.text().strip(), self.label.text().strip()
        options = []
        try:
            if not key or key in self.used_keys or not label:
                raise ValueError("请填写唯一的字段键和显示名称。")
            for i, (src, rect) in enumerate(self.areas):
                sources = [p.strip() for p in src.replace("\\", "/").replace("；", ";").split(";")]
                for name in sources:
                    if (not name.lower().endswith(".png") or ":" in name or name.count("{n}") > 1
                            or re.search(r"[{}*?]", name.replace("{n}", ""))
                            or any(p in ("", ".", "..") for p in name.split("/"))):
                        raise ValueError(f"第 {i+1} 个来源需要 PNG 相对路径。编号写 {{n}}，多项用分号分隔。")
                options.append(dict(source="; ".join(dict.fromkeys(sources)), region=self.region_value(rect)))
        except ValueError as exc:
            QMessageBox.warning(self, "请检查字段", str(exc))
            return
        self.value = dict(fieldKey=key, fieldName=label, kind=self.kind.currentData(),
                          reference=self.reference, **options[0])
        if len(options) > 1:
            self.value["fallbackSources"] = options[1:]
        if self.return_empty.isChecked():
            self.value["returnEmpty"] = True
        if self.items:
            self.value["items"] = self.items
        if self.sample_db:
            try:
                for src in {ocr_samples.source_key(option["source"]) for option in options}:
                    if src in self.pending_samples:
                        ocr_samples.save_sample(self.sample_db, self.game.key, src, key, self.pending_samples[src])
            except (OSError, sqlite3.Error) as exc:
                QMessageBox.warning(self, "保存样图失败", str(exc))
                return
        super().accept()


class OcrResultsPage(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.game = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("OCR 识别返回"))
        layout.addWidget(QLabel("选择流程中的截图和识别区域，可逐格判断文字、颜色或图标，再读取命中格中的一个或多个区域。结果写入 result.properties。"))
        bar = QHBoxLayout()
        for title, action in (("添加字段", lambda: self.edit(-1)),
                              ("编辑", lambda: self.edit(self.table.currentRow()) if self.table.currentRow() >= 0 else None),
                              ("移除", self.remove)):
            button = QPushButton(title)
            button.clicked.connect(action)
            bar.addWidget(button)
        bar.addStretch()
        layout.addLayout(bar)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName("OcrResultsTable")
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setHorizontalHeaderLabels(["字段键", "显示名称", "来源截图", "识别区域", "返回内容", "物品筛选", "空值处理"])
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
            values.append("返回空字符串" if row.get("returnEmpty") is True else "省略字段")
            if row.get("fallbackSources"):
                values[2] += f"  (+{len(row['fallbackSources'])} 备用)"
                values[3] = f"{1 + len(row['fallbackSources'])} 个独立区域"
            for j, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if j in (2, 3) and row.get("fallbackSources"):
                    cell.setToolTip("\n".join(f"{n}. {source['source']}  {source.get('region') or '整张图'}"
                                              for n, source in enumerate([row, *row["fallbackSources"]], 1)))
                self.table.setItem(i, j, cell)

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
