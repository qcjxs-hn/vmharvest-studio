"""Label paired screenshots and validate a local visual outcome model."""
from copy import deepcopy
import json
from pathlib import Path

from PIL import Image, ImageQt
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QLabel, QListWidget, QMessageBox,
                               QPushButton, QSpinBox, QVBoxLayout, QWidget)

try:
    from vmharvest import outcome_model as model
except ModuleNotFoundError as exc:
    if exc.name != "vmharvest":
        raise
    import importlib.util
    path = Path(__file__).resolve().parents[2] / "vmharvest/vmharvest/outcome_model.py"
    spec = importlib.util.spec_from_file_location("vmharvest_outcome_model", path)
    model = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(model)


LABELS = {"success": "成功", "failure": "未成功", "loading": "加载中"}


class OutcomeEditor(QWidget):
    def __init__(self, value, parent=None):
        super().__init__(parent)
        self.data = deepcopy(value)
        self.rows = self.data.setdefault("rows", [])
        layout = QVBoxLayout(self)
        self.list = QListWidget()
        self.list.setMaximumHeight(108)
        layout.addWidget(self.list)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        for name, slot in [("批量导入采集目录", self.add_folder),
                           ("导入单个文件夹", self.add),
                           ("改标签", self.edit),
                           ("移除", self.remove)]:
            button = QPushButton(name)
            button.setAutoDefault(False)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        form = QFormLayout()
        layout.addLayout(form)
        self.fields = {}
        for key, label, low, default in (("distance", "允许的最大画面差异", 0, 12),
                                          ("margin", "与其他类别的最小差距", 1, 2),
                                          ("minimum", "最低验证正确率", 1, 90)):
            spin = QSpinBox()
            spin.setRange(low, 100)
            spin.setSuffix(" %")
            spin.setValue(self.data.get(key, default))
            self.fields[key] = spin
            form.addRow(label, spin)
        self.auto = QCheckBox("标注或阈值改变后自动训练并验证")
        self.auto.setChecked(self.data.get("auto", True))
        layout.addWidget(self.auto)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        train = QPushButton("训练并验证候选模型")
        train.setAutoDefault(False)
        train.clicked.connect(self.train)
        layout.addWidget(train)
        for field in self.fields.values():
            field.valueChanged.connect(self.changed)
        self.auto.toggled.connect(self.changed)
        self.refresh()
        self.status.setText(self.data.get("report") or "尚无已验证的模型。导入含 before.png 和 after.png 的文件夹开始标注。")

    def refresh(self):
        self.list.clear()
        for row in self.rows:
            group = "训练" if row["set"] == "train" else "验证"
            self.list.addItem(f"{group} · {LABELS[row['label']]} · {row['name']}")

    def changed(self):
        if self.auto.isChecked():
            self.train()
        else:
            self.status.setText("样本或设置已更改，点击训练后验证候选模型。")

    def train(self):
        settings = {k: w.value() for k, w in self.fields.items()}
        try:
            active, report = model.train(self.rows, **settings, previous=self.data.get("active"))
        except (ValueError, KeyError) as exc:
            msg = f"{exc}。当前使用已启用的模型。" if self.data.get("active") else f"{exc}。尚无可用模型。"
        else:
            self.data["active"] = active
            msg = report + "。保存后生效，发布后供采集端使用。"
        self.status.setText(msg)
        self.data["report"] = msg

    def values(self):
        self.data["schema"] = "outcome_pairs_v1"
        self.data.update({k: w.value() for k, w in self.fields.items()}, auto=self.auto.isChecked())
        return deepcopy(self.data)

    def add(self):
        folder = QFileDialog.getExistingDirectory(self, "选择含 before.png 和 after.png 的文件夹")
        if not folder:
            return
        if len(self.rows) >= 256:
            QMessageBox.warning(self, "样本已满", "每个积木最多保存 256 对标注")
            return
        try:
            images = []
            for name in ("before.png", "after.png"):
                with Image.open(Path(folder) / name) as src:
                    if src.width * src.height > 48_000_000:
                        raise ValueError("样图过大")
                    images.append(src.convert("RGB"))
            if images[0].size != images[1].size:
                raise ValueError("操作前后样图的尺寸须一致")
            row = dict(name=Path(folder).name, before=model.feature(images[0]), after=model.feature(images[1]),
                       label="success", set="train")
            meta = Path(folder) / "region.json"
            if meta.is_file():
                row["context"] = json.loads(meta.read_text(encoding="utf-8"))
            if any(r["before"] == row["before"] and r["after"] == row["after"] for r in self.rows):
                raise ValueError("已有相同的画面对，请选择现有条目改标签")
            if not self.label_pair(row, images):
                return
            self.rows.append(row)
            self.refresh()
            self.changed()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    # ---------------------------------------------------------------- 批量
    def add_folder(self):
        """一次导入一整个采集目录下所有 ``outcome_*`` 样本。

        为什么需要：引擎每跑一次 ``assess_action`` 就落一个
        ``diagnostics/outcome_<纳秒>/{before.png,after.png,region.json}``。
        一次采集能产生几十个，逐个 ``add()`` 点文件夹不现实——
        用户会直接放弃标注，模型就永远训不出来。

        这里扫整棵目录，把**已有的跳过**（同一对画面不重复导入），
        剩下的进待标注队列，一条条过。中途取消就保留已标好的部分。
        """
        root = QFileDialog.getExistingDirectory(
            self, "选择采集目录（会扫描下面所有 outcome_* 子目录）")
        if not root:
            return
        folder = Path(root)
        # 找到所有含 before/after 的目录
        candidates = []
        for path in sorted(folder.rglob("outcome_*")):
            if not path.is_dir():
                continue
            if (path / "before.png").is_file() and (path / "after.png").is_file():
                candidates.append(path)
        if not candidates:
            QMessageBox.information(self, "没有样本",
                                    "这个目录下没找到 outcome_* 样本。\n"
                                    "需要流程里用了「学习判断操作结果」积木，"
                                    "且 mode 是 collect。")
            return

        seen = {(r["before"], r["after"]) for r in self.rows}
        added = skipped = failed = 0
        for index, path in enumerate(candidates, 1):
            if len(self.rows) >= 256:
                QMessageBox.information(
                    self, "样本已满",
                    f"每个积木最多 256 对，已处理到第 {index}/{len(candidates)} 个。")
                break
            try:
                images = []
                for name in ("before.png", "after.png"):
                    with Image.open(path / name) as src:
                        if src.width * src.height > 48_000_000:
                            raise ValueError("样图过大")
                        images.append(src.convert("RGB"))
                if images[0].size != images[1].size:
                    raise ValueError("尺寸不一致")
                row = dict(name=path.name, before=model.feature(images[0]),
                           after=model.feature(images[1]),
                           label="success", set="train")
                meta = path / "region.json"
                if meta.is_file():
                    row["context"] = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                failed += 1
                continue
            if (row["before"], row["after"]) in seen:
                skipped += 1
                continue
            if not self.label_pair(row, images, progress=f"{index}/{len(candidates)}"):
                # 用户取消：保留已标的，不再继续
                break
            seen.add((row["before"], row["after"]))
            self.rows.append(row)
            added += 1
            self.refresh()

        self.changed()
        self.status.setText(f"批量导入 +{added}，重复跳过 {skipped}，读不了 {failed}"
                            f"（共扫描 {len(candidates)} 个）")

    def label_pair(self, row, images, progress=""):
        dlg = QDialog(self)
        dlg.setWindowTitle("标注操作结果" + (f"  ({progress})" if progress else ""))
        layout = QVBoxLayout(dlg)
        pair = QHBoxLayout()
        layout.addLayout(pair)
        for title, image in zip(("操作前", "操作后"), images):
            col = QVBoxLayout()
            pair.addLayout(col)
            col.addWidget(QLabel(title))
            view = QLabel()
            pix = QPixmap.fromImage(ImageQt.toqimage(image))
            view.setPixmap(pix.scaled(360, 240, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            col.addWidget(view)
        label, split = QComboBox(), QComboBox()
        for code, title in LABELS.items():
            label.addItem(title, code)
        for code, title in (("train", "用于训练"), ("test", "留作独立验证")):
            split.addItem(title, code)
        label.setCurrentIndex(label.findData(row["label"]))
        split.setCurrentIndex(split.findData(row["set"]))
        layout.addWidget(label)
        layout.addWidget(split)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        if not dlg.exec():
            return False
        row.update(label=label.currentData(), set=split.currentData())
        return True

    def edit(self):
        i = self.list.currentRow()
        if i >= 0:
            row = self.rows[i]
            images = [Image.frombytes("RGB", model.SIZE, model.vector(row[k]).tobytes()) for k in ("before","after")]
            if self.label_pair(row, images):
                self.refresh()
                self.changed()

    def remove(self):
        i = self.list.currentRow()
        if i >= 0:
            self.rows.pop(i)
            self.refresh()
            self.changed()
