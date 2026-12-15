"""Decode text banks and preview a glyph at its native pixel geometry."""

import codecs

from PIL import Image, ImageQt
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QVBoxLayout


LAYOUTS = {"recorded": "按词条记录高度", "legacy11": "旧库固定 11 行"}


def decode_bank(raw):
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ["utf-16"]
    elif raw.startswith(codecs.BOM_UTF8):
        encodings = ["utf-8-sig"]
    elif b"\x00" in raw:
        # Text starts with ASCII hex and uses three ASCII separators on every row.
        even, odd = raw[::2], raw[1::2]
        if even.count(b"$") >= 3 and odd.count(b"\0") >= 3:
            encodings = ["utf-16-le"]
        elif odd.count(b"$") >= 3 and even.count(b"\0") >= 3:
            encodings = ["utf-16-be"]
        else:
            raise ValueError("文件含二进制数据，请选择点阵 TXT")
    else:
        encodings = ["utf-8", "gb18030"]
    for encoding in encodings:
        try:
            data = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" not in data:
            return data, encoding.upper()
    raise ValueError("无法读取文本编码，支持 UTF-8、UTF-16 或 GB18030")


def recorded_text(bank):
    """When adding a learned glyph, preserve the old decoded pixels in a mixed-height bank."""
    if bank.get("layout") != "legacy11":
        return bank["data"]
    return "\n".join(row.rsplit("$", 1)[0] + "$11" for row in bank["data"].splitlines() if row.strip())


class GlyphImportDialog(QDialog):
    def __init__(self, engine, name, data, encoding, parent=None):
        super().__init__(parent)
        self.name, self.data = name, data
        self.candidates = {}
        errors = []
        for key, label in LAYOUTS.items():
            try:
                self.candidates[key] = engine.glyphs(data, key)
            except ValueError as exc:
                errors.append(f"{label}：{exc}")
        if not self.candidates:
            raise ValueError(name + "\n" + "\n".join(errors))
        self.setWindowTitle("导入点阵词库")
        layout = QVBoxLayout(self)
        count = len(next(iter(self.candidates.values())))
        layout.addWidget(QLabel(f"{name} · {encoding} · {count} 个词条"))
        form = QFormLayout()
        layout.addLayout(form)
        self.format_box = QComboBox()
        for key in self.candidates:
            self.format_box.addItem(LAYOUTS[key], key)
        form.addRow("点阵格式", self.format_box)
        self.word_box = QComboBox()
        for index, (word, _) in enumerate(next(iter(self.candidates.values())), 1):
            self.word_box.addItem(f"{index} · {word}")
        form.addRow("预览词条", self.word_box)
        self.preview = QLabel()
        self.preview.setFixedSize(360, 140)
        self.preview.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.preview)
        self.size_label = QLabel()
        layout.addWidget(self.size_label)
        if len(self.candidates) > 1:
            layout.addWidget(QLabel("两种格式均可读取。切换格式，对照样图确认笔画方向和尺寸。"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("导入")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.format_box.currentIndexChanged.connect(self.show_glyph)
        self.word_box.currentIndexChanged.connect(self.show_glyph)
        self.show_glyph()

    def show_glyph(self):
        _, bitmap = self.candidates[self.format_box.currentData()][self.word_box.currentIndex()]
        h, w = bitmap.shape
        image = Image.fromarray(255 - bitmap * 255).convert("RGB")
        pixmap = QPixmap.fromImage(ImageQt.toqimage(image))
        self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.FastTransformation))
        self.size_label.setText(f"原始点阵　宽 {w} × 高 {h} 像素")

    def bank(self):
        result = {"name": self.name, "data": self.data}
        if self.format_box.currentData() != "recorded":
            result["layout"] = self.format_box.currentData()
        return result
