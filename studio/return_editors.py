"""Editors for two independent task outputs. Full reference frames stay in memory."""
import base64
import io
from pathlib import Path

from PIL import Image, ImageQt
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QTableWidget,
                               QStyledItemDelegate, QTableWidgetItem, QVBoxLayout)

from .advanced_presets import RECIPES
from .model import property_key
from .screen_query_editor import SampleDialog, button, coordinates, line, query_engine, spin, strip


class RegionDialog(SampleDialog):
    def __init__(self, game, options, parent=None):
        super().__init__(parent)
        recipe = RECIPES[self.action]
        self.setWindowTitle(recipe.label)
        self.setMinimumWidth(575)
        self.game = game
        self.image = QImage()
        self.reference = tuple(options.get("reference") or (game.width, game.height))
        self.result_options = None
        self.reset_requested = False
        self.body = QVBoxLayout(self)
        help_text = QLabel(recipe.purpose + "\n" + recipe.example)
        help_text.setWordWrap(True)
        self.body.addWidget(help_text)
        self.sample_label = QLabel(f"基准 {self.reference[0]} × {self.reference[1]}")
        self.sample_label.setTextFormat(Qt.PlainText)
        self.sample_label.setMaximumWidth(280)
        self.body.addWidget(strip(button("从游戏窗口取图", lambda: self.load(True)),
                                  button("打开样图", lambda: self.load(False)), self.sample_label))
        self.form = QFormLayout()
        self.body.addLayout(self.form)
        self.region = QLineEdit(line(options["region"]))
        self.region.setPlaceholderText("左，上，右，下")
        self.form.addRow("框选区域", strip(self.region, button("框选", self.choose)))

    def choose(self):
        box = self.pick(RECIPES[self.action].label + " · 框选区域")
        if box:
            self.region.setText(line(box))

    def values(self):
        box = coordinates(self.region.text(), 4)
        l, t, r, b = box
        if not (0 <= l < r <= self.reference[0] and 0 <= t < b <= self.reference[1]):
            raise ValueError("请框选画面内的有效区域")
        return {"region": box, "reference": list(self.reference)}

    def add_buttons(self):
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel |
                                   QDialogButtonBox.RestoreDefaults)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self.reset)
        self.body.addWidget(buttons)

    def reset(self):
        self.reset_requested = True
        self.accept()

    def save(self):
        try:
            self.result_options = self.values()
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "请检查配置", str(exc))
            return
        self.accept()


class QrCaptureDialog(RegionDialog):
    action = "qr_capture"

    def __init__(self, game, options, parent=None):
        super().__init__(game, options, parent)
        self.timeout = spin(options["timeout"], 1, 600)
        self.timeout.setSuffix(" 秒")
        self.form.addRow("扫码图保留时长", self.timeout)
        self.preview = QLabel("取图后可预览选区。只保存坐标和时长。")
        self.preview.setAlignment(Qt.AlignCenter)
        self.body.addWidget(self.preview)
        self.region.textChanged.connect(self.show_crop)
        self.add_buttons()

    def load(self, live):
        ok = super().load(live)
        if ok:
            self.show_crop()
        return ok

    def show_crop(self):
        if self.image.isNull():
            return
        try:
            l, t, r, b = self.values()["region"]
        except ValueError:
            self.preview.setText("请框选完整二维码，保留四周白边")
            return
        crop = self.image.copy(l, t, r-l, b-t)
        self.preview.setPixmap(QPixmap.fromImage(crop).scaled(240, 240, Qt.KeepAspectRatio))

    def values(self):
        data = super().values()
        l, t, r, b = data["region"]
        if min(r-l, b-t) < 8:
            raise ValueError("二维码区域过小")
        return dict(data, timeout=self.timeout.value())


class _ValueDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        # The permanent editor already draws the text, including while focused.
        option.text = ""


class IconPropertyDialog(RegionDialog):
    action = "icon_property"

    def __init__(self, game, options, parent=None):
        super().__init__(game, options, parent)
        self.resize(770, 620)
        self.sample_label.setMaximumWidth(420)
        self.engine = query_engine()
        self.label = QLineEdit(options["fieldName"])
        self.key = QLineEdit(options["fieldKey"])
        self.label.setPlaceholderText("自定义属性名")
        self.key.setPlaceholderText("按属性名生成拼音，可手动修改")
        self.form.addRow("属性名", strip(self.label, self.pick_button(self.label),
                                        QLabel("Key"), self.key, button("用拼音", self.use_pinyin)))
        self.used_keys = {row.get("fieldKey") for row in game.result_ocr}
        self.auto_key = self.key.text().strip() in ("", property_key(self.label.text(), self.used_keys))
        self.label.textChanged.connect(self.update_key)
        self.key.textChanged.connect(self.key_changed)
        self.update_key()
        self.threshold = spin(options["similarity"], 1, 100)
        self.threshold.setSuffix(" %")
        self.required = QCheckBox("未识别时报告步骤失败（取消勾选则跳过）")
        self.required.setChecked(options["required"])
        self.form.addRow("匹配阈值", strip(self.threshold, self.required))
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["图标样本", "返回值"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setItemDelegateForColumn(1, _ValueDelegate(self.table))
        self.table.itemChanged.connect(self.sync_editor)
        self.table.setCornerButtonEnabled(False)
        self.table.setStyleSheet("QTableCornerButton::section { background: transparent; }"
                                 " QHeaderView:vertical { background: transparent; }")
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(56)
        self.table.setMinimumHeight(165)
        self.body.addWidget(self.table)
        for sample in options["samples"]:
            self.add_sample(sample)
        self.body.addWidget(strip(button("从样图截取图标", self.crop),
                                  button("从游戏截取图标", self.crop_live),
                                  button("导入 PNG", self.open_icons),
                                  button("删除选中", self.remove)))
        self.body.addWidget(strip(button("试识别", self.test_match),
                                  button("从游戏取图试识别", self.test_live),
                                  button("按样本扩大选区", self.fit_region)))
        self.result = QLabel("请框选只包含一个目标图标的区域，再为各样本填写返回值。")
        self.result.setTextFormat(Qt.PlainText)
        self.result.setWordWrap(True)
        self.result.setMinimumHeight(40)
        self.target = QLabel("待取图")
        self.target.setFixedSize(64, 56)
        self.target.setAlignment(Qt.AlignCenter)
        self.target.setToolTip("当前画面中的识别区域")
        self.body.addWidget(strip(self.target, self.result))
        self.region.textChanged.connect(self.show_target)
        self.add_buttons()

    def load(self, live):
        if not super().load(live):
            return False
        self.show_target()
        return True

    def show_target(self):
        if self.image.isNull():
            return
        self.result.setText("点击「试识别」检查当前选区。")
        try:
            l, t, r, b = super().values()["region"]
        except ValueError:
            self.target.setText("待框选")
            return
        crop = self.image.copy(l, t, r-l, b-t)
        self.target.setPixmap(QPixmap.fromImage(crop).scaled(self.target.size(), Qt.KeepAspectRatio))

    def fit_region(self):
        try:
            l, t, r, b = super().values()["region"]
            width, height = r-l, b-t
            for i in range(self.table.rowCount()):
                png = self.table.item(i, 0).data(Qt.UserRole)
                h, w = self.engine.template_image({"png": png}).shape[:2]
                width, height = max(width, w), max(height, h)
            if width > self.reference[0] or height > self.reference[1]:
                raise ValueError("样本大于整个画面，请重新截取图标")
            if (width, height) == (r-l, b-t):
                self.result.setText("当前区域已能容纳全部样本。")
                return
            x = max(0, min((l+r-width)//2, self.reference[0]-width))
            y = max(0, min((t+b-height)//2, self.reference[1]-height))
            self.region.setText(line([x, y, x+width, y+height]))
            self.result.setText(f"已扩大至 {width}×{height}，请检查框内是否只有一个目标图标。")
        except (ValueError, OSError) as exc:
            self.result.setText(str(exc))

    def key_changed(self, text):
        self.auto_key = not text.strip()

    def update_key(self):
        if self.auto_key:
            self.use_pinyin()

    def use_pinyin(self):
        self.key.setText(property_key(self.label.text(), self.used_keys))
        self.auto_key = True

    def pick_button(self, edit):
        pick = button("拾取", lambda: self.pick_text(edit))
        pick.setToolTip("框选当前参考画面的文字，OCR 后填入。未加载图片时从游戏取图。")
        return pick

    def pick_text(self, edit):
        from .dialogs import _ocr_crop_png, _run_ocr
        from .ocr_probe import read_png_region_text

        if self.image.isNull() and not self.load(True):
            return
        box = self.pick("框选要填入的文字")
        if not box:
            return
        png = _ocr_crop_png(self.image, box)
        try:
            text = _run_ocr(self, lambda ocr: read_png_region_text(png, ocr=ocr))
        except Exception as exc:
            self.result.setText(f"拾取失败 · {exc}")
            return
        if text is None:
            return
        if not text.strip():
            self.result.setText("未读到文字，原值已保留。请重新框选或手动输入。")
            return
        edit.setText(text.strip())
        edit.setFocus()
        self.result.setText("已填入拾取的文字，请核对。")

    def sync_editor(self, item):
        if item.column() == 1:
            cell = self.table.cellWidget(item.row(), 1)
            if cell:
                edit = cell.findChild(QLineEdit)
                if edit.text() != item.text():
                    edit.setText(item.text())

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.FocusIn, QEvent.MouseButtonPress):
            index = self.table.indexAt(obj.parentWidget().geometry().center())
            if index.isValid() and self.table.currentRow() != index.row():
                self.table.setCurrentCell(index.row(), 1)
        return super().eventFilter(obj, event)

    def add_sample(self, sample):
        row = self.table.rowCount()
        self.table.insertRow(row)
        thumb = QPixmap()
        thumb.loadFromData(base64.b64decode(sample["png"]), "PNG")
        icon = QTableWidgetItem()
        icon.setFlags(icon.flags() & ~Qt.ItemIsEditable)
        icon.setData(Qt.UserRole, sample["png"])
        icon.setData(Qt.DecorationRole, thumb.scaled(60, 44, Qt.KeepAspectRatio))
        self.table.setItem(row, 0, icon)
        item = QTableWidgetItem(sample["value"])
        self.table.setItem(row, 1, item)
        edit = QLineEdit(sample["value"])
        edit.setPlaceholderText("输入此图标对应的值，或拾取文字")
        edit.textChanged.connect(item.setText)
        pick = self.pick_button(edit)
        cell = strip(edit, pick)
        edit.installEventFilter(self)
        pick.installEventFilter(self)
        cell.layout().setContentsMargins(6, 4, 6, 4)
        self.table.setCellWidget(row, 1, cell)
        self.table.setCurrentCell(row, 1)

    def put_icon(self, image, value):
        if image.width * image.height > 4194304:
            raise ValueError("图标过大，请紧贴图案框选")
        raw = io.BytesIO()
        icon = image.convert("RGBA")
        icon.info.clear()
        icon.save(raw, "PNG")
        self.add_sample({"png": base64.b64encode(raw.getvalue()).decode("ascii"), "value": value})

    def crop_live(self):
        if self.load(True):
            self.crop()

    def crop(self):
        box = self.pick("紧贴图标框选样本")
        if box:
            try:
                self.put_icon(ImageQt.fromqimage(self.image).crop(box), "")
                if not self.region.text().strip():
                    self.region.setText(line(box))
                self.table.cellWidget(self.table.currentRow(), 1).findChild(QLineEdit).setFocus()
            except ValueError as exc:
                QMessageBox.warning(self, "截取失败", str(exc))

    def open_icons(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择图标样本", "", "PNG (*.png)")
        for path in paths:
            try:
                with Image.open(path) as image:
                    self.put_icon(image, Path(path).stem)
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "导入失败", str(exc))

    def remove(self):
        for row in sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(row)

    def values(self, *, preview=False):
        data = super().values()
        key, label = self.key.text().strip(), self.label.text().strip()
        if not preview and (not key or not label):
            raise ValueError("请填写属性名和 Key")
        if not preview and key in self.used_keys:
            raise ValueError("该 Key 已用于 OCR 识别返回，请使用不同的 Key")
        samples = []
        l, t, r, b = data["region"]
        for i in range(self.table.rowCount()):
            png = self.table.item(i, 0).data(Qt.UserRole)
            value = self.table.item(i, 1).text().strip()
            if preview and not value:
                value = f"第 {i+1} 行（未填返回值）"
            rgba = self.engine.template_image({"png": png})
            h, w = rgba.shape[:2]
            if not value:
                raise ValueError(f"请填写第 {i+1} 行的返回值")
            if not rgba[:, :, 3].any():
                raise ValueError(f"第 {i+1} 行的图标完全透明")
            if w > r-l or h > b-t:
                raise ValueError(f"第 {i+1} 行图标 {w}×{h} 超过识别区域 {r-l}×{b-t}，请扩大区域或重新截取样本")
            samples.append({"png": png, "value": value})
        if not samples:
            raise ValueError("请添加图标样本")
        return dict(data, samples=samples, fieldKey=key, fieldName=label,
                    similarity=self.threshold.value(), required=self.required.isChecked())

    def test_live(self):
        if self.load(True):
            self.test_match()

    def test_match(self):
        if self.image.isNull() and not self.load(False):
            return
        self.show_target()
        try:
            options = self.values(preview=True)
            value, score, reason = self.engine.classify_icon(ImageQt.fromqimage(self.image), options)
            name = options["fieldName"] or "识别结果"
            if options["fieldKey"]:
                name += f"（{options['fieldKey']}）"
            text = reason or f"{name} = {value}"
            self.result.setText(f"{text}  ·  匹配度 {score:.1f}%  ·  阈值 {options['similarity']}%")
        except Exception as exc:
            self.result.setText(f"试识别失败 · {exc}")
