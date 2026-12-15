"""Sample-driven configuration for Windows screen queries."""

import base64
import io
import re
import threading
from copy import deepcopy
from pathlib import Path

from PIL import Image, ImageQt
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHBoxLayout,
)

from .ocr_item_options import pick_pixels
from .picker import game_window_image
from .glyph_import import GlyphImportDialog, LAYOUTS, decode_bank, recorded_text


def query_engine():
    try:
        from vmharvest import screen_query
    except ModuleNotFoundError as exc:
        if exc.name != "vmharvest":
            raise
        # In a source checkout the shared engine lives in the adjacent project.
        import importlib.util

        path = Path(__file__).resolve().parents[2] / "vmharvest" / "vmharvest" / "screen_query.py"
        spec = importlib.util.spec_from_file_location("vmharvest_screen_query", path)
        screen_query = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(screen_query)
    return screen_query


def line(coords):
    return ", ".join(map(str, coords or []))


def coordinates(raw, amount):
    values = [int(n) for n in re.split(r"[,，\s]+", raw.strip()) if n]
    if len(values) != amount:
        raise ValueError(f"需要 {amount} 个坐标数值")
    return values


def button(text, callback):
    w = QPushButton(text)
    w.setAutoDefault(False)
    w.clicked.connect(lambda: callback())
    return w


def strip(*widgets):
    host = QWidget()
    layout = QHBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    for widget in widgets:
        layout.addWidget(widget)
    return host


def choices(items, value):
    combo = QComboBox()
    for code, label in items:
        combo.addItem(label, code)
    combo.setCurrentIndex(max(0, combo.findData(value)))
    return combo


def spin(value, low, high):
    w = QSpinBox()
    w.setRange(low, high)
    w.setValue(value)
    return w


class SampleDialog(QDialog):
    def load(self, live):
        if live:
            result = game_window_image(self, self.game)
            if not result:
                return False
            image, title = result
        else:
            path, _ = QFileDialog.getOpenFileName(self, "打开样图", "", "图片 (*.png *.bmp *.jpg *.jpeg)")
            if not path:
                return False
            image, title = QImage(path), Path(path).name
        if image.isNull():
            QMessageBox.warning(self, "取图失败", "无法读取画面")
            return False
        native = ImageQt.fromqimage(image).convert("RGB")
        if native.size != self.reference:
            native = native.resize(self.reference, Image.Resampling.BILINEAR)
        self.image = ImageQt.toqimage(native).copy()
        self.sample_label.setText(f"{title} · {self.reference[0]} × {self.reference[1]}")
        return True

    def pick(self, title, point=False):
        if self.image.isNull() and not self.load(False):
            return None
        return pick_pixels(self, self.image, title, point=point)


class ScreenQueryDialog(SampleDialog):
    preview_ready = Signal(object, str, int)

    def __init__(self, game, options, parent=None):
        super().__init__(parent)
        self.setWindowTitle("图色与文字定位（PC）")
        self.game = game
        self.engine = query_engine()
        self.image = QImage()
        self.reference = tuple(options.get("reference") or (game.width, game.height))
        self.result_options = deepcopy(options)
        self.reset_requested = False
        self.rows = []
        self.resize(720, min(740, self.screen().availableGeometry().height() - 60))
        layout = QVBoxLayout(self)
        self.sample_label = QLabel(f"基准 {self.reference[0]} × {self.reference[1]}")
        layout.addWidget(
            strip(
                button("从游戏窗口取图", lambda: self.load(True)),
                button("打开样图", lambda: self.load(False)),
                self.sample_label,
            )
        )
        area = QScrollArea()
        area.setWidgetResizable(True)
        body = QWidget()
        self.form = QFormLayout(body)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        area.setWidget(body)
        layout.addWidget(area)
        self.mode = choices(
            [
                ("color", "找颜色"),
                ("points", "多点找色"),
                ("templates", "找图片"),
                ("text", "找文字 / 读整段文字"),
                ("glyphs", "点阵词库找字 / 找词"),
                ("pixel", "读取一点颜色"),
                ("compare", "比较指定点的颜色"),
                ("mean", "读取区域均色"),
            ],
            options["mode"],
        )
        self.row("操作", self.mode)
        self.region = QLineEdit(line(options.get("region")))
        self.region.setPlaceholderText("留空搜索整张画面")
        self.row("搜索区域", strip(self.region, button("框选", self.pick_region)))
        self.anchor = QLineEdit(line(options.get("point", [0, 0])))
        self.row(
            "取样基准点", strip(self.anchor, button("点选", self.pick_anchor)), "pixel points color compare"
        )
        self.space = choices([("RGB", "RGB"), ("HSV", "HSV")], "RGB")
        self.colors = QLineEdit(options.get("colors", "FFFFFF"))
        self.colors.setPlaceholderText("多色用 | 分隔，可填写每通道偏差")
        self.row(
            "基准点候选色",
            strip(self.colors, button("追加画面颜色", lambda: self.pick_color(self.colors))),
            "color points compare",
        )
        self.row("拾取颜色格式", self.space, "color points compare text glyphs")
        self.offsets = QTableWidget(0, 3)
        self.offsets.setHorizontalHeaderLabels(["相对 X", "相对 Y", "候选颜色"])
        self.offsets.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.offsets.setMaximumHeight(160)
        for entry in options.get("points", []):
            self.add_offset(entry["dx"], entry["dy"], entry["colors"])
        self.row("同时满足的偏移点", self.offsets, "points")
        self.row(
            "",
            strip(
                button("从图点选偏移点", self.pick_offset),
                button("添加一行", lambda: self.add_offset(0, 0, "")),
                button("移除选中行", self.remove_offset),
            ),
            "points",
        )
        self.templates = QListWidget()
        self.templates.setMaximumHeight(130)
        for entry in options.get("templates", []):
            self.add_template(entry)
        self.row("模板", self.templates, "templates")
        self.row(
            "",
            strip(
                button("从样图截模板", self.crop_template),
                button("添加 PNG", self.open_template),
                button("移除选中模板", lambda: self.templates.takeItem(self.templates.currentRow())),
            ),
            "templates",
        )
        self.banks = QListWidget()
        self.banks.setMaximumHeight(108)
        for bank in options.get("banks", []):
            self.add_bank(bank)
        self.row("参与识别的词库", self.banks, "glyphs")
        self.row(
            "",
            strip(
                button("导入词库", self.import_bank),
                button("框选学习词条", self.learn_word),
                button("导出选中词库", self.export_bank),
                button("移除", lambda: self.banks.takeItem(self.banks.currentRow())),
            ),
            "glyphs",
        )
        self.text = QLineEdit(options.get("text", ""))
        self.text.setPlaceholderText("多个候选词用 | 分隔，留空返回所有识别到的文字框")
        self.row("查找文字", self.text, "text glyphs")
        self.exact = QCheckBox("整段文字完全相同才命中")
        self.exact.setChecked(options.get("exact", False))
        self.row("", self.exact, "text")
        self.ocr_colors = QLineEdit(options.get("ocr_colors", ""))
        self.ocr_colors.setPlaceholderText("可选，留空使用原图识字")
        self.row(
            "OCR 颜色筛选",
            strip(self.ocr_colors, button("从图追加", lambda: self.pick_color(self.ocr_colors))),
            "text glyphs",
        )
        self.background = QCheckBox("上述颜色为背景色")
        self.background.setChecked(options.get("background", False))
        self.row("", self.background, "text glyphs")
        self.similarity = spin(options.get("similarity", 100), 0, 100)
        self.similarity.setSuffix("%")
        self.row("图色相似度", self.similarity, "color points compare templates text glyphs")
        self.direction = choices(
            [
                ("tl", "左上开始，逐行向右"),
                ("tr", "右上开始，逐行向左"),
                ("bl", "左下开始，逐行向右"),
                ("br", "右下开始，逐行向左"),
            ],
            options.get("direction", "tl"),
        )
        self.row("查找顺序", self.direction, "color points templates text glyphs")
        self.limit = spin(options.get("limit", 1), 1, 10000)
        self.row("最多返回几个位置", self.limit, "color points templates text glyphs")
        self.var = QLineEdit(options.get("variable", "hit"))
        self.row("结果变量", self.var)
        self.click = QCheckBox("点击第一个命中位置")
        self.click.setChecked(options.get("click", False))
        self.required = QCheckBox("找不到时报错")
        self.required.setChecked(options.get("required", False))
        self.row("命中处理", strip(self.click, self.required))
        self.status = QLabel("打开样图或从窗口取图后，可试查本组设置。")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.RestoreDefaults
        )
        self.preview_button = button("试查样图", self.preview)
        layout.addWidget(strip(self.preview_button, buttons))
        self.preview_ready.connect(self.show_preview)
        self.pending = False
        self.cancel_query = threading.Event()
        self.finished.connect(lambda _: self.cancel_query.set())
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self.reset)
        self.mode.currentIndexChanged.connect(self.update_mode)
        self.update_mode()

    def row(self, title, widget, modes=""):
        label = QLabel(title)
        self.form.addRow(label, widget)
        self.rows.append((label, widget, modes.split()))

    def update_mode(self):
        for label, widget, modes in self.rows:
            visible = not modes or self.mode.currentData() in modes
            label.setVisible(visible)
            widget.setVisible(visible)

    def pick_region(self):
        box = self.pick("框选查询区域")
        if box:
            self.region.setText(line(box))

    def color_at(self, point):
        rgb = self.image.pixelColor(*point).getRgb()[:3]
        sample = self.engine.scalar(rgb)
        return sample["rgb"][1:] if self.space.currentData() == "RGB" else ".".join(map(str, sample["hsv"]))

    def pick_anchor(self):
        pt = self.pick("点选基准点", True)
        if pt is not None:
            self.anchor.setText(line(pt))
            if self.mode.currentData() in ("points", "color", "compare"):
                self.colors.setText(self.color_at(pt))

    def pick_color(self, target):
        pt = self.pick("点选要追加的候选颜色", True)
        if pt is not None:
            target.setText("|".join(filter(None, [target.text().strip(), self.color_at(pt)])))

    def add_offset(self, dx, dy, colors):
        row = self.offsets.rowCount()
        self.offsets.insertRow(row)
        for col, val in enumerate([dx, dy, colors]):
            self.offsets.setItem(row, col, QTableWidgetItem(str(val)))
        self.offsets.setCurrentCell(row, 0)

    def remove_offset(self):
        if self.offsets.currentRow() >= 0:
            self.offsets.removeRow(self.offsets.currentRow())

    def pick_offset(self):
        try:
            x, y = coordinates(self.anchor.text(), 2)
        except ValueError as exc:
            QMessageBox.information(self, "请先选基准点", str(exc))
            return
        pt = self.pick("点选同一图形上的另一个颜色", True)
        if pt is not None:
            self.add_offset(pt[0] - x, pt[1] - y, self.color_at(pt))

    def add_template(self, entry):
        item = QListWidgetItem(entry["name"])
        item.setData(Qt.UserRole, entry)
        item.setFlags(item.flags() | Qt.ItemIsEditable)
        self.templates.addItem(item)
        self.templates.setCurrentItem(item)

    def put_image(self, image, name):
        if image.width * image.height > 4_194_304:
            raise ValueError("模板应小于 420 万像素")
        raw = io.BytesIO()
        image.save(raw, "PNG")
        entry = {"name": name, "png": base64.b64encode(raw.getvalue()).decode("ascii")}
        self.engine.template_image(entry)
        self.add_template(entry)

    def crop_template(self):
        region = self.pick("框选要查找的图标")
        if region:
            try:
                self.put_image(
                    ImageQt.fromqimage(self.image).crop(region), f"模板{self.templates.count() + 1}"
                )
            except ValueError as exc:
                QMessageBox.warning(self, "模板无效", str(exc))

    def open_template(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "选择模板（透明像素忽略）", "", "PNG (*.png)")
        try:
            for path in paths:
                with Image.open(path) as image:
                    self.put_image(image, Path(path).stem)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "模板无效", str(exc))

    def add_bank(self, bank):
        layout = bank.get("layout", "recorded")
        size = len(self.engine.glyphs(bank["data"], layout))
        item = QListWidgetItem(f"{bank['name']} · {size} 个词条 · {LAYOUTS[layout]}")
        item.setData(Qt.UserRole, bank)
        self.banks.addItem(item)
        self.banks.setCurrentItem(item)

    def import_bank(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "导入点阵词库", "", "点阵词库 (*.txt *.vhdict)")
        try:
            if self.banks.count() + len(paths) > 10:
                raise ValueError("每块最多十个词库")
            banks = []
            for path in paths:
                p = Path(path)
                if p.stat().st_size > 2_000_000:
                    raise ValueError("词库文件过大")
                raw = p.read_bytes()
                from . import glyph_archive

                if raw.startswith(glyph_archive.HEADER):
                    password, ok = QInputDialog.getText(
                        self, "解锁词库", f"{p.name} 的口令", QLineEdit.Password
                    )
                    if not ok:
                        return
                    data = glyph_archive.decrypt(raw, password)
                    encoding = "口令加密词库"
                else:
                    data, encoding = decode_bank(raw)
                dialog = GlyphImportDialog(self.engine, p.stem, data, encoding, self)
                if not dialog.exec():
                    return
                banks.append(dialog.bank())
            for bank in banks:
                self.add_bank(bank)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "导入词库失败", str(exc))

    def learn_word(self):
        if not self.ocr_colors.text().strip():
            QMessageBox.information(
                self, "请先从图取色", "在「OCR 颜色筛选」选取文字颜色，或选背景色并勾选背景色。"
            )
            return
        box = self.pick("框选一个字或一整个词，尽量贴近字形")
        if not box:
            return
        word, ok = QInputDialog.getText(self, "学习词条", "框内显示的文字")
        if not ok:
            return
        try:
            entry = self.engine.glyph_line(
                ImageQt.fromqimage(self.image).crop(box),
                word,
                self.ocr_colors.text(),
                self.background.isChecked(),
            )
            item = self.banks.currentItem()
            bank = dict(item.data(Qt.UserRole)) if item else {"name": "自建词库", "data": ""}
            bank["data"] = (recorded_text(bank).rstrip() + "\n" + entry).strip()
            bank.pop("layout", None)
            self.engine.glyphs(bank["data"])
            if item:
                self.banks.takeItem(self.banks.row(item))
            self.add_bank(bank)
        except ValueError as exc:
            QMessageBox.warning(self, "无法学习词条", str(exc))

    def export_bank(self):
        item = self.banks.currentItem()
        if not item:
            return
        bank = item.data(Qt.UserRole)
        path, kind = QFileDialog.getSaveFileName(
            self, "导出词库", bank["name"], "点阵文本 (*.txt);;口令加密词库 (*.vhdict)"
        )
        if path:
            try:
                if "*.vhdict" in kind:
                    from . import glyph_archive

                    password, ok = QInputDialog.getText(
                        self,
                        "导出加密词库",
                        "设置交换文件的口令。发布的流程含可直接识别的词条。",
                        QLineEdit.Password,
                    )
                    if not ok:
                        return
                    Path(path).write_bytes(glyph_archive.encrypt(bank["data"], password))
                else:
                    Path(path).write_text(bank["data"], encoding="utf-8")
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "保存失败", str(exc))

    def values(self):
        mode = self.mode.currentData()
        o = {
            **self.result_options,
            "mode": mode,
            "reference": list(self.reference),
            "region": coordinates(self.region.text(), 4) if self.region.text().strip() else [],
            "variable": self.var.text().strip(),
            "limit": self.limit.value(),
            "similarity": self.similarity.value(),
            "click": self.click.isChecked(),
            "required": self.required.isChecked(),
            "direction": self.direction.currentData(),
        }
        box = self.engine.region_for(o["region"], self.reference)
        if not re.fullmatch(r"\w+", o["variable"]):
            raise ValueError("变量名请使用字母、汉字、数字或下划线")
        if mode in ("pixel", "color", "points", "compare"):
            o["point"] = coordinates(self.anchor.text(), 2)
            x, y = o["point"]
            if mode in ("pixel", "compare") and not (box[0] <= x < box[2] and box[1] <= y < box[3]):
                raise ValueError("取色点在查询区域外")
        if mode in ("color", "points", "compare"):
            o["colors"] = self.colors.text().strip()
            self.engine.palette(o["colors"])
        if mode == "points":
            o["points"] = []
            for row in range(self.offsets.rowCount()):
                dx, dy, colors = [self.offsets.item(row, c).text().strip() for c in range(3)]
                self.engine.palette(colors)
                o["points"].append(dict(dx=int(dx), dy=int(dy), colors=colors))
            if not o["points"]:
                raise ValueError("请至少添加一个偏移点")
        if mode == "templates":
            o["templates"] = []
            for i in range(self.templates.count()):
                item = self.templates.item(i)
                name = item.text().strip()
                if not name:
                    raise ValueError("模板名称不能为空")
                entry = {**item.data(Qt.UserRole), "name": name}
                if not self.engine.template_image(entry)[:, :, 3].any():
                    raise ValueError(f"{name} 完全透明")
                o["templates"].append(entry)
            if not o["templates"]:
                raise ValueError("请添加至少一个模板")
        if mode == "glyphs":
            o["banks"] = [self.banks.item(i).data(Qt.UserRole) for i in range(self.banks.count())]
            if not o["banks"] or not self.ocr_colors.text().strip():
                raise ValueError("请填写文字颜色或背景颜色，并至少添加一个词库")
        if mode in ("text", "glyphs"):
            o.update(
                text=self.text.text().strip(),
                exact=self.exact.isChecked(),
                ocr_colors=self.ocr_colors.text().strip(),
                background=self.background.isChecked(),
            )
            if o["ocr_colors"]:
                self.engine.palette(o["ocr_colors"])
        return o

    def preview(self):
        if self.pending or (self.image.isNull() and not self.load(False)):
            return
        try:
            options = self.values()
            sample = ImageQt.fromqimage(self.image).convert("RGB")
        except Exception as exc:
            QMessageBox.warning(self, "请检查试查参数", str(exc))
            return
        self.pending = True
        self.preview_image = self.image.copy()
        self.preview_button.setEnabled(False)
        self.status.setText("正在试查当前样图…")

        def work():
            try:
                blocks = []
                if options["mode"] == "text":
                    from .ocr_item_preview import recognized_lines

                    png, x, y = self.engine.ocr_source(sample, options)
                    with Image.open(io.BytesIO(png)) as image:
                        blocks = [
                            dict(
                                text=text,
                                left=int(l) + x,
                                right=int(r) + x,
                                top=int(t) + y,
                                bottom=int(b) + y,
                            )
                            for t, l, b, r, text in recognized_lines(image)
                        ]
                rows = self.engine.evaluate(sample, options, blocks, cancelled=self.cancel_query.is_set)
                error = ""
            except Exception as exc:
                rows, error = [], str(exc)
            if not self.cancel_query.is_set():
                self.preview_ready.emit(rows, error, options["limit"])

        threading.Thread(target=work, name="studio-screen-preview", daemon=True).start()

    def show_preview(self, rows, error, limit):
        self.pending = False
        self.preview_button.setEnabled(True)
        if error:
            self.status.setText(error)
            return
        summary = "、".join(
            f"({v['x']}, {v['y']}) {v.get('text') or v.get('name') or v.get('rgb', '')}" for v in rows[:5]
        )
        self.status.setText(f"返回 {len(rows)} 处（上限 {limit}）　{summary}")
        if not rows:
            return
        from PySide6.QtGui import QColor, QPainter, QPen

        overlay = self.preview_image
        painter = QPainter(overlay)
        painter.setPen(QPen(QColor("#00ffff"), 2))
        for hit in rows[:100]:
            x, y = hit["x"], hit["y"]
            painter.drawEllipse(x - 5, y - 5, 10, 10)
        painter.end()
        dlg = QDialog(self)
        dlg.setWindowTitle("试查结果 · 标出前 100 处")
        view = QLabel()
        bounds = self.screen().availableGeometry().size() * 0.75
        view.setPixmap(QPixmap.fromImage(overlay).scaled(bounds, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        layout = QVBoxLayout(dlg)
        layout.addWidget(view)
        layout.addWidget(QLabel(self.status.text(), textFormat=Qt.PlainText, wordWrap=True))
        layout.addWidget(button("关闭", dlg.accept))
        dlg.exec()

    def save(self):
        try:
            self.result_options = self.values()
        except (KeyError, ValueError, TypeError, OSError) as exc:
            QMessageBox.warning(self, "请检查参数", str(exc))
            return
        self.accept()

    def reset(self):
        self.reset_requested = True
        self.accept()
