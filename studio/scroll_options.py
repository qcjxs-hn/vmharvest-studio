"""积木定义和流程项共用的滚动连拍参数编辑器。"""
import math
import re

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget)

from .model import SCROLL_ATTRS
from .widgets import SafeSpinBox


class ScrollOptionsButton(QPushButton):
    changed = Signal(dict)

    def __init__(self, parent, game, step, overrides=None):
        super().__init__("设置滚动距离、取色与判重区域", parent)
        self.game = game
        self.defaults = {key: getattr(step, attr) for key, attr in SCROLL_ATTRS.items()}
        self.overrides = dict(overrides or {})
        self.clicked.connect(self.edit)

    def edit(self):
        from .dialogs import _moved_for_pick, _region_row
        from .picker import pick_point_with_capture, pick_region_with_image

        dialog = QDialog(self)
        dialog.setWindowTitle("滚动连拍")
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        layout.addLayout(form)
        current = {**self.defaults, **self.overrides}
        marker = list(current["end_marker"] or [])
        fields = {}
        for key, label in (("file", "截图名（含 {n}）"), ("from", "滑动起点／滚轮位置"),
                           ("to", "滑动终点"), ("wheel", "滚轮格数（负数向下，0 用拖动）"),
                           ("duration_ms", "拖动时长（毫秒）"), ("max", "最多采样帧数"),
                           ("same", "相同帧数停止"), ("list_region", "列表判重区域"),
                           ("item_region", "物品检测区域"), ("continue_colors", "继续滚动的颜色（任一）"),
                           ("first_item_region", "首项区域（出现结束标记时不保存）")):
            value = current[key]
            if key in {"max", "same", "wheel", "duration_ms"}:
                box = SafeSpinBox()
                limits = {"max": (1, 20), "same": (1, 20), "wheel": (-30, 30), "duration_ms": (0, 5000)}
                box.setRange(*limits[key])
                box.setValue(int(value))
                row = box
            else:
                text = ",".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value or "")
                box = QLineEdit(text)
                row = box
                if key.endswith("_region"):
                    row = _region_row(dialog, box, self.game, label)
                elif key in {"from", "to", "continue_colors"}:
                    row = QWidget()
                    line = QHBoxLayout(row)
                    line.setContentsMargins(0, 0, 0, 0)
                    line.addWidget(box)
                    pick = QPushButton("拾取颜色" if key == "continue_colors" else "拾取坐标")
                    line.addWidget(pick)

                    def choose(_checked=False, target=box, color=key == "continue_colors"):
                        with _moved_for_pick(dialog, self.game):
                            picked = pick_point_with_capture(self.game.width, self.game.height,
                                                             window_title=self.game.window_hint())
                        if picked:
                            (x, y), capture = picked
                            if color:
                                rgb = capture.image.pixelColor(x, y).name().upper()
                                existing = [v.strip().upper() for v in target.text().split(",") if v.strip()]
                                target.setText(",".join(dict.fromkeys([*existing, rgb])))
                            else:
                                x, y = self.game.picked_point((x, y), (capture.shot_width, capture.shot_height))
                                target.setText(f"{x},{y}")
                    pick.clicked.connect(choose)
            fields[key] = box
            form.addRow(label, row)
            if key == "to":
                distance = SafeSpinBox()
                distance.setRange(0, 20000)
                distance.setSuffix(" 像素")
                form.addRow("每次拖动距离", distance)

                def endpoints():
                    try:
                        x, y = map(int, fields["from"].text().split(","))
                        tx, ty = map(int, fields["to"].text().split(","))
                        return x, y, tx - x, ty - y
                    except ValueError:
                        return None

                def measure():
                    points = endpoints()
                    if points:
                        distance.blockSignals(True)
                        distance.setValue(round(math.hypot(points[2], points[3])))
                        distance.blockSignals(False)

                def set_distance(length):
                    points = endpoints()
                    if points:
                        x, y, dx, dy = points
                        if not dx and not dy:
                            dy = -1
                        scale = length / math.hypot(dx, dy)
                        fields["to"].setText(f"{round(x + dx*scale)},{round(y + dy*scale)}")
                measure()
                fields["from"].textChanged.connect(measure)
                fields["to"].textChanged.connect(measure)
                distance.valueChanged.connect(set_distance)
        marker_row = QWidget()
        marker_line = QHBoxLayout(marker_row)
        marker_line.setContentsMargins(0, 0, 0, 0)
        marker_button = QPushButton("重新拾取" if marker else "框选结束标记")
        clear_marker = QPushButton("清除")
        marker_line.addWidget(marker_button)
        marker_line.addWidget(clear_marker)
        form.addRow("结束标记（如锁图标）", marker_row)

        def pick_marker():
            with _moved_for_pick(dialog, self.game):
                snap = pick_region_with_image(self.game.width, self.game.height, window_title=self.game.window_hint())
            if snap is None:
                return
            l, t, r, b = snap.shot_region
            if not (4 <= r-l <= 64 and 4 <= b-t <= 64):
                QMessageBox.warning(dialog, "结束标记", "请紧贴图标内部框选 4～64 像素的区域")
                return
            marker[:] = [[x, y, snap.image.pixelColor(l+x, t+y).name().upper()]
                         for y in sorted({i*(b-t-1)//3 for i in range(4)})
                         for x in sorted({i*(r-l-1)//3 for i in range(4)})]
            marker_button.setText("重新拾取")
        marker_button.clicked.connect(pick_marker)

        def remove_marker():
            marker.clear()
            marker_button.setText("框选结束标记")
        clear_marker.clicked.connect(remove_marker)
        layout.addWidget(QLabel("PC 可用滚轮格数，触屏使用拖动距离。颜色留空时忽略颜色条件。"))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        while dialog.exec():
            result = {"end_marker": marker}
            try:
                for key, box in fields.items():
                    if isinstance(box, SafeSpinBox):
                        result[key] = box.value()
                    elif key == "file":
                        name = box.text().strip()
                        if "{n}" not in name or not re.fullmatch(r"[a-zA-Z0-9_.-]+\.png", name.replace("{n}", "1")):
                            raise ValueError("截图名需要 {n} 和 .png 后缀")
                        result[key] = name
                    elif key == "continue_colors":
                        colors = [s.strip().upper() for s in box.text().split(",") if s.strip()]
                        if any(not re.fullmatch(r"#[0-9A-F]{6}", c) for c in colors):
                            raise ValueError("颜色请用逗号分隔，格式为 #RRGGBB")
                        result[key] = colors
                    else:
                        values = [int(v.strip()) for v in box.text().split(",") if v.strip()]
                        if key.endswith("_region"):
                            if values and (len(values) != 4 or min(values) < 0 or values[0] >= values[2] or values[1] >= values[3]):
                                raise ValueError("区域需要左、上、右、下四个坐标")
                            result[key] = values or None
                        elif len(values) == 2 and min(values) >= 0:
                            result[key] = values
                        else:
                            raise ValueError("起点和终点都需要 X,Y")
                if result["same"] > result["max"]:
                    raise ValueError("相同帧数不能超过采样上限")
            except ValueError as error:
                QMessageBox.warning(dialog, "滚动参数", str(error))
                continue
            self.overrides = {k: v for k, v in result.items() if v != self.defaults[k]}
            self.changed.emit(result)
            break
