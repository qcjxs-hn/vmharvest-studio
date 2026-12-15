"""Edit full-client screenshot regions without changing the live game or storing sample images."""
from collections import Counter
from copy import deepcopy
from math import ceil, floor
from pathlib import Path

from PIL import Image, ImageQt
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPen, QImage
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QListWidget, QMessageBox, QPushButton,
                               QVBoxLayout, QWidget, QListWidgetItem, QInputDialog, QMenu)

from .redaction import processor
from .widgets import SafeComboBox, SafeSpinBox


class Preview(QWidget):
    selected = Signal(list)
    zoom_changed = Signal(float)

    def __init__(self, size, parent):
        super().__init__(parent)
        self.reference = size
        self.image = QImage()
        self.outlines = []
        self.start = self.end = None
        self._scale = None  # None keeps fitting the full frame as the dialog resizes.
        self._offset = QPointF()
        self._pan_from = None
        self.setMinimumSize(360, 250)
        self.setCursor(Qt.CrossCursor)
        self.setToolTip("滚轮缩放到指针位置，按住右键或中键拖动画面，左键框选打码区域")

    def fit_scale(self):
        w, h = self.reference
        return min(self.width()/w, self.height()/h)

    def scale(self):
        return self.fit_scale() if self._scale is None else self._scale

    def _move_view(self, offset):
        w, h = self.reference
        # Center axes that fit and never pan past an image edge.
        dx = max(0, (w*self.scale()-self.width())/2)
        dy = max(0, (h*self.scale()-self.height())/2)
        self._offset = QPointF(max(-dx, min(dx, offset.x())), max(-dy, min(dy, offset.y())))
        self.update()

    def fit(self):
        self._scale = None
        self.start = self.end = self._pan_from = None
        self.setCursor(Qt.CrossCursor)
        self._move_view(QPointF())
        self.zoom_changed.emit(self.scale())

    def set_scale(self, value, anchor=None):
        if self.start is not None or self._pan_from is not None:
            return
        center = QRectF(self.rect()).center()
        if anchor is None or not self.bounds().contains(anchor):
            anchor = center
        previous = self.scale()
        self._scale = max(min(0.1, self.fit_scale()), min(max(8., self.fit_scale()), value))
        offset = anchor - center
        self._move_view(offset - (offset - self._offset)*(self._scale/previous))
        self.zoom_changed.emit(self.scale())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._move_view(self._offset)
        self.zoom_changed.emit(self.scale())

    def focus_region(self, rect):
        x, y, right, bottom = rect
        if right <= x or bottom <= y:
            return
        self.set_scale(.75 * min(self.width()/(right-x), self.height()/(bottom-y)))
        w, h = self.reference
        self._move_view(QPointF(w-x-right, h-y-bottom)*(self.scale()/2))

    def wheelEvent(self, event):
        steps = event.angleDelta().y()/120 or event.pixelDelta().y()/100
        if steps:
            self.set_scale(self.scale()*1.25**max(-12, min(12, steps)), event.position())
        event.accept()

    def bounds(self):
        w, h = self.reference
        scale = self.scale()
        return QRectF((self.width()-w*scale)/2, (self.height()-h*scale)/2,
                      w*scale, h*scale).translated(self._offset)

    def paintEvent(self, event):
        p = QPainter(self)
        box = self.bounds()
        p.fillRect(self.rect(), QColor("#090d15"))
        p.fillRect(box, QColor("#293547"))
        if self.image.isNull():
            p.setPen(QColor("#d1deef"))
            p.drawText(box, Qt.AlignCenter, "从游戏窗口取图，或打开本地样图\n也可直接拖动框选")
        else:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(box, self.image)
        w, h = self.reference
        for region, color, number in self.outlines:
            x, y, r, b = region
            outline = QRectF(box.x()+x*box.width()/w, box.y()+y*box.height()/h,
                             (r-x)*box.width()/w, (b-y)*box.height()/h)
            p.setPen(QPen(QColor(color), 2))
            p.drawRect(outline)
            p.drawText(outline.topLeft()+QPointF(3, 14), number)
        if self.start is not None:
            p.setPen(QPen(QColor("#ffffff"), 2, Qt.DashLine))
            p.drawRect(QRectF(self.start, self.end).normalized().intersected(box))
        p.end()

    def mousePressEvent(self, event):
        if self.start is not None or self._pan_from is not None:
            return
        if event.button() in (Qt.RightButton, Qt.MiddleButton):
            self._pan_from = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() == Qt.LeftButton and self.bounds().contains(event.position()):
            self.start = self.end = event.position()

    def mouseMoveEvent(self, event):
        if self._pan_from is not None:
            self._move_view(self._offset + event.position() - self._pan_from)
            self._pan_from = event.position()
        elif self.start is not None:
            self.end = event.position()
            self.update()

    def mouseReleaseEvent(self, event):
        if self._pan_from is not None and event.button() in (Qt.RightButton, Qt.MiddleButton):
            self._move_view(self._offset + event.position() - self._pan_from)
            self._pan_from = None
            self.setCursor(Qt.CrossCursor)
            return
        if self.start is None or event.button() != Qt.LeftButton:
            return
        box = self.bounds()
        area = QRectF(self.start, event.position()).normalized().intersected(box).intersected(QRectF(self.rect()))
        self.start = self.end = None
        self.update()
        if min(area.width(), area.height()) < 2:
            return
        w, h = self.reference
        self.selected.emit([max(0, floor((area.left()-box.x())*w/box.width())),
                            max(0, floor((area.top()-box.y())*h/box.height())),
                            min(w, ceil((area.right()-box.x())*w/box.width())),
                            min(h, ceil((area.bottom()-box.y())*h/box.height()))])


class RedactionDialog(QDialog):
    def __init__(self, game, policy, parent=None, *, shared=False):
        super().__init__(parent)
        self.game = game
        self.ref = game.width, game.height
        self.common = {} if shared else game.redaction
        self.regions = deepcopy(policy.get("regions", []))
        self.sample = None
        self.loading = False
        self.engine = processor()
        self.setWindowTitle(("游戏共用打码" if shared else "本项截图打码") + " · " + game.name)
        self.resize(1030, 640)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.toolbar = bar
        for title, handler in (("从游戏窗口取图", self.grab_game), ("打开样图…", self.open_file)):
            button = QPushButton(title)
            button.setAutoDefault(False)
            button.clicked.connect(handler)
            bar.addWidget(button)
        self.caption = QLabel(f"完整画面 {game.width} × {game.height}　拖动新增区域")
        self.caption.setTextFormat(Qt.PlainText)
        self.caption.setMinimumWidth(100)
        bar.addWidget(self.caption, 1)
        self.show_boxes = QCheckBox("显示框线")
        self.show_boxes.setChecked(True)
        bar.addWidget(self.show_boxes)
        layout.addLayout(bar)
        body = QHBoxLayout()
        self.body = body
        layout.addLayout(body, 1)
        self.preview = Preview(self.ref, self)
        canvas = QVBoxLayout()
        body.addLayout(canvas, 1)
        canvas.addWidget(self.preview, 1)
        zoom = QHBoxLayout()
        canvas.addLayout(zoom)
        guide = QLabel("滚轮缩放  ·  右键拖动  ·  左键框选")
        guide.setWordWrap(True)
        zoom.addWidget(guide, 1)
        self.zoom_label = QLabel()
        self.zoom_label.setAlignment(Qt.AlignCenter)
        self.zoom_label.setFixedWidth(54)
        self.preview.zoom_changed.connect(lambda scale: self.zoom_label.setText(f"{scale:.0%}"))
        for title, tip, action in (
                ("−", "缩小", lambda: self.preview.set_scale(self.preview.scale()/1.25)),
                ("+", "放大", lambda: self.preview.set_scale(self.preview.scale()*1.25)),
                ("1:1", "按游戏参考分辨率显示", lambda: self.preview.set_scale(1.0)),
                ("适应", "还原到完整画面", self.preview.fit)):
            button = QPushButton(title)
            button.setAutoDefault(False)
            button.setToolTip(tip)
            button.setFixedWidth(38 if title in ("−", "+") else 58)
            button.clicked.connect(action)
            zoom.addWidget(button)
            if title == "−":
                zoom.addWidget(self.zoom_label)
        self.preview.fit()
        side = QVBoxLayout()
        self.side = side
        body.addLayout(side)
        self.replace = QCheckBox("仅用本项区域，替换共用设置")
        self.replace.setChecked(not shared and bool(policy.get("replace")))
        if not shared:
            self.common_label = QLabel(f"游戏共用 {len(self.common.get('regions', []))} 处，蓝框标记")
            side.addWidget(self.common_label)
            side.addWidget(self.replace)
        else:
            self.replace.hide()
        self.rows = QListWidget()
        self.rows.setFixedWidth(295)
        self.copied_region = None
        self.rows.setToolTip("右键管理区域。复制后可切换到另一张图，在列表空白处右键粘贴。")
        self.rows.setContextMenuPolicy(Qt.CustomContextMenu)
        self.rows.customContextMenuRequested.connect(self.open_region_menu)
        self.region_actions = {}
        for key, text, shortcut, action in (
                ("focus", "放大查看区域", "F", self.focus_selected),
                ("copy", "复制区域", "Ctrl+C", self.copy_region),
                ("paste", "粘贴到本图", "Ctrl+V", self.paste_region),
                ("duplicate", "复制一份并偏移", "Ctrl+D", self.duplicate_region),
                ("up", "上移", "Alt+Up", lambda: self.move_region(-1)),
                ("down", "下移", "Alt+Down", lambda: self.move_region(1)),
                ("add", "新增区域", "Insert", self.add_default),
                ("delete", "删除区域", "Delete", self.remove)):
            command = QAction(text, self.rows)
            command.setShortcut(shortcut)
            command.setShortcutContext(Qt.WidgetShortcut)
            command.triggered.connect(action)
            self.rows.addAction(command)
            self.region_actions[key] = command
        side.addWidget(self.rows, 1)
        controls = QHBoxLayout()
        for title, handler in (("新增区域", self.add_default), ("删除选中", self.remove)):
            button = QPushButton(title)
            button.setAutoDefault(False)
            button.clicked.connect(handler)
            controls.addWidget(button)
        side.addLayout(controls)
        self.fields = QWidget()
        form = QFormLayout(self.fields)
        form.setContentsMargins(0, 6, 0, 0)
        self.style_box = SafeComboBox()
        for key, name in self.engine.STYLES.items():
            self.style_box.addItem(name, key)
        form.addRow("码型", self.style_box)
        self.strength = SafeSpinBox()
        self.strength.setRange(1, 128)
        self.strength.setSuffix(" px")
        form.addRow("半径 / 色块", self.strength)
        self.coords = []
        for label, limit in zip(("左", "上", "右", "下"), self.ref*2):
            spin = SafeSpinBox()
            spin.setRange(0, limit)
            form.addRow(label, spin)
            self.coords.append(spin)
        side.addWidget(self.fields)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        note = QLabel("业务截图先打码再裁切。敏感信息建议用纯色遮挡。请先升级 PC 采集器至 0.1.78 或更高版本。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Save).setText("保存")
        self.buttons.button(QDialogButtonBox.Cancel).setText("取消")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.rows.currentRowChanged.connect(self.select)
        self.style_box.currentIndexChanged.connect(self.change)
        for spin in [self.strength, *self.coords]:
            spin.valueChanged.connect(self.change)
        self.replace.toggled.connect(self.refresh)
        self.show_boxes.toggled.connect(self.refresh)
        self.preview.selected.connect(self.add)
        self.reload(0)

    def policy(self):
        if not self.regions and not self.replace.isChecked():
            return {}
        return {"regions": deepcopy(self.regions), **({"replace": True} if self.replace.isChecked() else {})}

    def grab_game(self):
        from .picker import game_window_image
        result = game_window_image(self, self.game)
        if result:
            self.set_sample(result[0])

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开完整游戏画面", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if path:
            self.set_sample(QImage(path))

    def set_sample(self, image):
        if image.isNull():
            QMessageBox.warning(self, "无法预览", "请选择有效的游戏截图。")
            return
        self.preview.fit()
        self.sample = ImageQt.fromqimage(image).convert("RGB")
        if self.sample.width < self.ref[0] or self.sample.height < self.ref[1]:
            self.sample = self.sample.resize(self.ref, Image.Resampling.BILINEAR)
        self.refresh()

    def add_default(self):
        w, h = self.ref
        self.add([w//4, h//4, max(1, 3*w//4), max(1, h//2)])

    def open_region_menu(self, pos):
        item = self.rows.itemAt(pos)
        if item is not None:
            self.rows.setCurrentItem(item)
        self.rows.setFocus()
        menu = QMenu(self.rows)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        if item is not None:
            menu.addAction(self.region_actions["focus"])
            menu.addSeparator()
            menu.addAction(self.region_actions["copy"])
            menu.addAction(self.region_actions["duplicate"])
        menu.addAction(self.region_actions["paste"])
        menu.addAction(self.region_actions["add"])
        if item is not None:
            menu.addSeparator()
            menu.addAction(self.region_actions["up"])
            menu.addAction(self.region_actions["down"])
            menu.addSeparator()
            menu.addAction(self.region_actions["delete"])
        menu.popup(self.rows.viewport().mapToGlobal(pos))

    def update_region_actions(self):
        i = self.rows.currentRow()
        valid = 0 <= i < len(self.regions)
        room = len(self.regions) < 64
        for key in ("copy", "focus", "delete"):
            self.region_actions[key].setEnabled(valid)
        self.region_actions["add"].setEnabled(room)
        self.region_actions["paste"].setEnabled(room and self.copied_region is not None)
        self.region_actions["duplicate"].setEnabled(room and valid)
        self.region_actions["up"].setEnabled(i > 0)
        self.region_actions["down"].setEnabled(valid and i < len(self.regions)-1)

    def focus_selected(self):
        self.preview.focus_region(self.regions[self.rows.currentRow()]["region"])

    def copy_region(self):
        # Keep the copy local to this editing session, across screenshot changes.
        self.copied_region = deepcopy(self.regions[self.rows.currentRow()])
        self.update_region_actions()
        self.hint.setText("已复制区域、码型和强度。可切换到另一张截图，在右侧列表中右键粘贴。")

    def paste_region(self):
        if self.copied_region is None:
            return
        self.insert_region(deepcopy(self.copied_region))

    def duplicate_region(self):
        entry = deepcopy(self.regions[self.rows.currentRow()])
        rect = entry["region"]
        for axis, limit in enumerate(self.ref):
            space = limit - rect[axis+2]
            shift = min(16, space) if space >= 16 or space >= rect[axis] else -min(16, rect[axis])
            rect[axis] += shift
            rect[axis+2] += shift
        self.insert_region(entry)

    def move_region(self, delta):
        i = self.rows.currentRow()
        if i >= 0 and 0 <= i+delta < len(self.regions):
            self.regions.insert(i+delta, self.regions.pop(i))
            self.reload(i+delta)

    def add(self, region):
        self.insert_region({"region": region, "style": "gaussian", "strength": 16})

    def insert_region(self, entry):
        if len(self.regions) >= 64:
            QMessageBox.information(self, "打码区域", "每套配置最多 64 个区域。")
            return
        self.regions.append(entry)
        self.reload(len(self.regions)-1)

    def remove(self):
        index = self.rows.currentRow()
        if index >= 0:
            self.regions.pop(index)
            self.reload(min(index, len(self.regions)-1))

    def reload(self, index):
        self.rows.blockSignals(True)
        self.rows.clear()
        for i in range(len(self.regions)):
            self.rows.addItem(self.title(i))
        self.rows.setCurrentRow(index if self.regions else -1)
        self.rows.blockSignals(False)
        self.select(self.rows.currentRow())

    def title(self, index):
        item = self.regions[index]
        return f"{index+1}  {self.engine.STYLES[item['style']]}  " + ", ".join(map(str, item["region"]))

    def select(self, index):
        self.update_region_actions()
        self.fields.setEnabled(index >= 0)
        self.loading = True
        if index >= 0:
            item = self.regions[index]
            self.style_box.setCurrentIndex(self.style_box.findData(item["style"]))
            self.strength.setValue(item.get("strength", 16))
            for spin, value in zip(self.coords, item["region"]):
                spin.setValue(value)
        self.loading = False
        self.refresh()

    def change(self):
        i = self.rows.currentRow()
        if self.loading or i < 0:
            return
        self.regions[i] = dict(region=[spin.value() for spin in self.coords],
                               style=self.style_box.currentData(), strength=self.strength.value())
        self.rows.item(i).setText(self.title(i))
        self.refresh()

    def refresh(self):
        self.strength.setEnabled(self.style_box.currentData() not in ("black", "white"))
        save = self.buttons.button(QDialogButtonBox.Save)
        self.preview.outlines = []
        try:
            zones = self.engine.combined(self.common, self.policy(), self.ref)
        except ValueError as exc:
            self.preview.image = QImage()
            self.preview.update()
            self.hint.setText(str(exc))
            save.setEnabled(False)
            return
        save.setEnabled(True)
        self.hint.setText(f"共 {len(zones)} 处打码。选择右侧区域可改位置、码型和强度，取消显示框线可查看效果。")
        if self.sample is not None:
            result = self.engine.render(self.sample, zones, self.ref)
            self.preview.image = ImageQt.ImageQt(result).copy()
        if self.show_boxes.isChecked():
            inherited = len(zones)-len(self.regions)
            for i, entry in enumerate(zones):
                idx = i-inherited
                color = "#6aaeff" if idx < 0 else "#ffc66b" if idx == self.rows.currentRow() else "#4ee6bf"
                self.preview.outlines.append((entry["region"], color, "" if idx < 0 else str(idx+1)))
        self.preview.update()


def shot_targets(game):
    """Separate each output, including numbered pages from a single block."""
    from .model import Flow
    groups = [(f.label or f.key, f.items) for f in game.flows if f.python_source is None]
    groups.extend(("片段 " + key, items) for key, items in game.fragments.items())
    targets = []
    for title, items in groups:
        for i, item in enumerate(items):
            if (not isinstance(item, dict) or item.get("disabled") or
                    item.get("kind", "block") != "block" or not item.get("block")
                    or item["block"].startswith("@")):
                continue
            sources = game.shot_sources_of_flow(Flow(items=[item]))
            for name in dict.fromkeys(s[0] for s in sources):
                targets.append((f"{title} · 第 {i+1} 项", item, [name]))
    return targets


class BatchRedactionDialog(RedactionDialog):
    """Draft edits are kept separately from the project until Save."""
    def __init__(self, game, targets, parent=None):
        super().__init__(game, {}, parent)
        self.setWindowTitle("多图打码 · " + game.name)
        self.resize(1210, 720)
        self.targets = targets
        self.common = deepcopy(game.redaction)
        self.counts = Counter(id(item) for _, item, _ in targets)
        self.drafts = []
        for _, item, names in targets:
            base = deepcopy(item.get("redaction", {}))
            specific = base.pop("by_file", {})
            self.drafts.append(specific.get(Path(names[0]).name, base if base.get("regions") else {}))
        self.samples = {}
        self.active = -1
        self.toolbar.itemAt(1).widget().setText("导入多张参考图…")
        self.replace.setText("独立打码，画框后只用本图区域")
        self.move_common = QPushButton("将游戏共用区域移至本图…")
        self.move_common.setAutoDefault(False)
        self.move_common.clicked.connect(self.transfer_common)
        self.side.insertWidget(2, self.move_common)
        column = QVBoxLayout()
        self.body.insertLayout(0, column)
        column.addWidget(QLabel("逐张编辑 · 勾选仅用于批量复制"))
        self.scope = SafeComboBox()
        self.scope.setFixedWidth(260)
        self.scope.addItem("全部流程和片段", "")
        for group in dict.fromkeys(t[0].rsplit(" · ", 1)[0] for t in targets):
            self.scope.addItem(group, group)
        column.addWidget(self.scope)
        self.shots = QListWidget()
        self.shots.setFixedWidth(260)
        self.shots.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        column.addWidget(self.shots, 1)
        for i in range(len(targets)):
            row = QListWidgetItem(self.shots)
            row.setCheckState(Qt.Unchecked)
            self.label_row(i)
        checks = QHBoxLayout()
        column.addLayout(checks)
        for label, state in (("全选", Qt.Checked), ("取消勾选", Qt.Unchecked)):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, s=state: self.check_all(s))
            checks.addWidget(button)
        for label, replace in (("追加当前区域到勾选项", False), ("替换勾选项的打码设置", True)):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, r=replace: self.copy_checked(r))
            column.addWidget(button)
        column.addWidget(QLabel("参考图 · 同名时跳转到对应截图"))
        self.files = SafeComboBox()
        self.files.setFixedWidth(260)
        self.files.addItem("未关联 · 导入后可手动选择", "")
        column.addWidget(self.files)
        self.files.currentIndexChanged.connect(self.assign_file)
        self.scope.currentIndexChanged.connect(self.filter_rows)
        self.feedback = QLabel("每张截图单独保存区域。参考图仅供本次预览。")
        self.feedback.setFixedWidth(260)
        self.feedback.setWordWrap(True)
        column.addWidget(self.feedback)
        self.shots.currentRowChanged.connect(self.switch)
        self.shots.setCurrentRow(0)

    def filter_rows(self):
        group = self.scope.currentData()
        for i, (title, _, _) in enumerate(self.targets):
            hidden = bool(group and group != title.rsplit(" · ", 1)[0])
            self.shots.item(i).setHidden(hidden)
            if hidden:
                self.shots.item(i).setCheckState(Qt.Unchecked)
        if self.shots.currentItem().isHidden():
            self.shots.setCurrentRow(next(i for i in range(len(self.targets))
                                          if not self.shots.item(i).isHidden()))

    def label_row(self, i):
        title, _, names = self.targets[i]
        draft = self.drafts[i]
        count = len(draft.get("regions", []))
        common = 0 if draft.get("replace") else len(self.common.get("regions", []))
        status = f"本图 {count} 处" if count else ""
        if common:
            status += (" + " if count else "") + f"共用 {common} 处"
        mark = "有图" if i in self.samples else "无图"
        row = self.shots.item(i)
        row.setText(f"{names[0]}  ·  {mark}\n{status or '未打码'}  ·  {title}")
        row.setToolTip(title + "\n" + names[0] + "\n" + (status or "未打码"))

    def policy(self):
        # An untouched row must retain the existing game-wide protection.
        return super().policy() if self.regions else {}

    def refresh(self):
        super().refresh()
        if getattr(self, "active", -1) < 0:
            return
        self.remember()
        common = len(self.common.get("regions", []))
        self.move_common.setVisible(bool(common))
        self.replace.setVisible(bool(common))
        if common and not self.regions:
            msg = f"未画框，当前沿用共用 {common} 处（蓝框）"
        elif common and not self.replace.isChecked():
            msg = f"本图 {len(self.regions)} 处 + 共用 {common} 处（蓝框）"
        else:
            msg = f"本图独立区域 {len(self.regions)} 处"
        self.common_label.setText(msg)
        title, item, names = self.targets[self.active]
        self.caption.setText(f"正在编辑   {names[0]}   ·   {title}")
        self.caption.setToolTip(self.caption.text())
        if self.counts[id(item)] > 1 or item.get("redaction", {}).get("by_file"):
            self.hint.setText("同一积木输出多张图，逐张打码需使用 PC 采集器 0.1.84 或更高版本。")

    def transfer_common(self):
        shared = self.common.get("regions", [])
        if not shared:
            return
        title, _, names = self.targets[self.active]
        merged = deepcopy(self.regions)
        for zone in shared:
            if zone not in merged:
                merged.append(deepcopy(zone))
        if len(merged) > 64:
            self.feedback.setText("合并后超过 64 处，未移动。")
            return
        if QMessageBox.question(
                self, "将共用区域移至本图",
                f"将共用的 {len(shared)} 处打码移到「{title}」的 {names[0]}？\n\n"
                "保存后将清空游戏共用区域。所有其他截图（含其他流程的同名图）只保留各自的区域，"
                "未单独设置的图片将不再打码。请在发布前逐张检查。", QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No) != QMessageBox.Yes:
            return
        self.common = {}
        self.regions = merged
        self.replace.setChecked(True)
        self.reload(0)
        for i in range(len(self.targets)):
            self.label_row(i)
        self.feedback.setText("已移至本图。其他图片需单独画框，取消可撤销本次编辑。")

    def check_all(self, state):
        for i in range(self.shots.count()):
            if not self.shots.item(i).isHidden():
                self.shots.item(i).setCheckState(state)

    def remember(self):
        if self.active >= 0:
            self.drafts[self.active] = self.policy()
            self.label_row(self.active)

    def switch(self, index):
        if index < 0 or index == self.active:
            return
        self.remember()
        self.active = index
        draft = self.drafts[index]
        self.regions = deepcopy(draft.get("regions", []))
        self.replace.blockSignals(True)
        self.replace.setChecked(not self.regions or bool(draft.get("replace")))
        self.replace.blockSignals(False)
        self.sample = None
        self.preview.fit()
        self.preview.image = QImage()
        self.reload(0)
        self.load_sample()

    def open_file(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入多张完整游戏参考图", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)")
        if paths:
            self.import_samples(paths)

    def import_samples(self, paths):
        from PySide6.QtGui import QImageReader
        from collections import defaultdict
        outputs, incoming = defaultdict(set), defaultdict(list)
        for i, (_, _, names) in enumerate(self.targets):
            if self.shots.item(i).isHidden():
                continue
            for name in names:
                outputs[Path(name).stem.casefold()].add(i)
        valid = []
        for path in dict.fromkeys(map(str, paths)):
            if not QImageReader(path).canRead():
                continue
            valid.append(path)
            incoming[Path(path).stem.casefold()].append(path)
            if self.files.findData(path) < 0:
                self.files.addItem(Path(path).name, path)
                self.files.setItemData(self.files.count()-1, path, Qt.ToolTipRole)
        linked = 0
        for stem, files in incoming.items():
            if len(files) != 1:
                continue
            for i in outputs[stem]:
                if i not in self.samples and len(self.targets[i][2]) == 1:
                    self.samples[i] = files[0]
                    self.label_row(i)
                    linked += 1
        self.load_sample()
        self.feedback.setText(f"导入 {len(valid)} 张，当前范围匹配 {linked} 项。"
                              "选择参考图可跨流程定位。无同名截图时可手动关联。")

    def assign_file(self, index):
        if self.active < 0:
            return
        path = self.files.itemData(index)
        if path:
            stem = Path(path).stem.casefold()
            matches = [i for i, (_, _, names) in enumerate(self.targets)
                       if Path(names[0]).stem.casefold() == stem]
            if matches and self.active not in matches:
                visible = [i for i in matches if not self.shots.item(i).isHidden()]
                options = visible or matches
                if len(options) > 1:
                    labels = [f"{i+1}. {self.targets[i][0]} · {self.targets[i][2][0]}" for i in options]
                    choice, ok = QInputDialog.getItem(self, "选择同名截图所属流程", Path(path).name,
                                                      labels, 0, False)
                    if not ok:
                        self.load_sample()
                        return
                    dest = options[labels.index(choice)]
                else:
                    dest = options[0]
                if self.shots.item(dest).isHidden():
                    self.scope.setCurrentIndex(0)
                self.shots.setCurrentRow(dest)
                self.shots.scrollToItem(self.shots.item(dest))
                self.feedback.setText("已切到同名截图，原图的区域保留在原位置。")
            elif not matches and self.samples.get(self.active) != path:
                name = self.targets[self.active][2][0]
                if QMessageBox.question(
                        self, "关联不同名参考图",
                        f"没有与 {Path(path).name} 同名的截图。用它作为 {name} 的参考图？\n"
                        "当前区域将保留，打码设置只保存到所选业务截图。",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    self.load_sample()
                    return
            self.samples[self.active] = path
        else:
            self.samples.pop(self.active, None)
        self.label_row(self.active)
        self.load_sample()

    def load_sample(self):
        path = self.samples.get(self.active, "")
        self.files.blockSignals(True)
        self.files.setCurrentIndex(self.files.findData(path))
        self.files.blockSignals(False)
        self.files.setToolTip(path)
        self.sample = None
        self.preview.image = QImage()
        if path:
            self.set_sample(QImage(path))
        else:
            self.refresh()

    def copy_checked(self, overwrite):
        self.remember()
        chosen = [i for i in range(self.shots.count()) if i != self.active
                  and self.shots.item(i).checkState() == Qt.Checked]
        if not chosen or not self.regions:
            self.feedback.setText("请先框选区域，再勾选其他要应用的业务截图。")
            return
        if overwrite and QMessageBox.question(
                self, "替换打码设置", f"将当前项的区域和共用设置选项复制到其他 {len(chosen)} 项，覆盖原设置？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        updates = {}
        for i in chosen:
            draft = self.policy() if overwrite else deepcopy(self.drafts[i])
            if not overwrite:
                if not draft.get("regions"):
                    draft["replace"] = True
                regions = draft.setdefault("regions", [])
                for region in self.regions:
                    if region not in regions:
                        regions.append(deepcopy(region))
            try:
                self.engine.validate(draft, self.ref)
            except ValueError as error:
                self.feedback.setText(f"未应用。{error}")
                return
            updates[i] = draft
        for i, draft in updates.items():
            self.drafts[i] = draft
            self.label_row(i)
        self.feedback.setText(f"已应用到 {len(chosen)} 项，可继续逐张调整。点保存后生效。")

    def accept(self):
        self.remember()
        for i, draft in enumerate(self.drafts):
            try:
                self.engine.validate(draft, self.ref)
            except ValueError as error:
                if self.shots.item(i).isHidden():
                    self.scope.setCurrentIndex(0)
                self.shots.setCurrentRow(i)
                self.feedback.setText(str(error))
                return
        super().accept()

    def apply_changes(self):
        self.game.redaction = deepcopy(self.common)
        for (_, item, names), policy in zip(self.targets, self.drafts):
            if self.counts[id(item)] > 1 or item.get("redaction", {}).get("by_file"):
                original = item.get("redaction", {})
                base = {k: v for k, v in original.items() if k != "by_file"}
                if not base.get("regions"):
                    base = {}
                overrides = dict(original.get("by_file", {}))
                name = Path(names[0]).name
                if policy == base:
                    overrides.pop(name, None)
                else:
                    overrides[name] = deepcopy(policy)
                policy = base
                if overrides:
                    policy.setdefault("regions", [])
                    policy["by_file"] = overrides
            if policy:
                item["redaction"] = deepcopy(policy)
            else:
                item.pop("redaction", None)
