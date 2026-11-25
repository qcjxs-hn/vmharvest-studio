"""坐标标定对话框：给几个锚点，看 studio 算出什么、误差多少。

这个框是给**改分辨率**那一步用的。默认不打开——绝大多数情况比例换算
就是准的（实测 0.5~2.6px）。只有当用户发现"有个按钮就是点不中"、
怀疑游戏重新排版了，才点进来标一次。

界面只做三件事：
1. 一屏截下来，**挨个点**锚点（点完自动问按钮上那行字）
2. 实时显示 studio 的诊断：比例够准 / 整体平移 / 成梯度 / 个别按钮自己动了
3. 报出每个候选算法的**最大误差**，和最终选谁
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout,
                               QHeaderView, QLabel, QPlainTextEdit, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .calibration import (MODEL_LABELS, Anchor, choose_model, diagnose, report)
from .themes import icon
from .widgets import SafeSpinBox, Separator
from .picker import _alive


class CalibrationDialog(QDialog):
    """锚点标定。``on_pick(text) -> (x, y) | None`` 由调用方提供"去画面上点一下"。"""

    def __init__(self, game, old_size: tuple[int, int], new_size: tuple[int, int],
                 anchors: list[Anchor], on_pick, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.game = game
        self.old_size = (int(old_size[0]), int(old_size[1]))
        self.new_size = (int(new_size[0]), int(new_size[1]))
        self.anchors = list(anchors) or list(getattr(game, "calibration", []) or [])
        self._on_pick = on_pick
        self.chosen = None                     # 对话框"应用"时写入

        self.setWindowTitle("标定坐标换算")
        self.setMinimumWidth(720)
        box = QVBoxLayout(self)
        box.setSpacing(10)

        head = QLabel(
            f"旧画面 {self.old_size[0]}×{self.old_size[1]} → "
            f"新画面 {self.new_size[0]}×{self.new_size[1]}")
        head.setObjectName("Dim")
        head.setWordWrap(True)
        box.addWidget(head)

        hint = QLabel(
            "做法：在游戏里点一下某个按钮（记下它**原来的位置**），"
            "再截新画面点同一个按钮，studio 就能算出真实发生了什么。\n"
            "点 3 个以上**分散**的位置最准（别都挤在一列）；"
            "多点的会被留出来当验证集，用来报「误差多少像素」。")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        box.addWidget(hint)

        if self.anchors:
            replay = QLabel(
                f"下面这 {len(self.anchors)} 个锚点是上次标定存下来的，"
                "已经直接算过了——尺寸没变就不用重新点。\n"
                "尺寸变了的话，删掉重加（旧坐标要按新画面重新点）。")
            replay.setObjectName("Dim")
            replay.setWordWrap(True)
            box.addWidget(replay)

        self.table = QTableWidget(0, 4, self)
        self.table.setHorizontalHeaderLabels(["按钮上的字", "旧位置", "新位置", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setMinimumHeight(180)
        box.addWidget(self.table, 1)

        actions = QHBoxLayout()
        add = QPushButton("添加锚点（去画面上点）")
        add.setObjectName("Ghost")
        add.setCursor(Qt.PointingHandCursor)
        add.clicked.connect(self.add_anchor)
        remove = QPushButton("删除选中")
        remove.setObjectName("Ghost")
        remove.setCursor(Qt.PointingHandCursor)
        remove.clicked.connect(self.remove_selected)
        actions.addWidget(add)
        actions.addWidget(remove)
        actions.addStretch(1)
        self.btn_calc = QPushButton("算出换算并看误差")
        self.btn_calc.setObjectName("Primary")
        self.btn_calc.setCursor(Qt.PointingHandCursor)
        self.btn_calc.clicked.connect(self.recompute)
        actions.addWidget(self.btn_calc)
        box.addLayout(actions)
        box.addWidget(Separator())

        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setMinimumHeight(150)
        self.result.setPlaceholderText("点「算出换算并看误差」后，这里会说清：\n"
                                       "画面属于哪种变化、各算法误差多少、最后选了谁。")
        box.addWidget(self.result, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.btn_ok = buttons.button(QDialogButtonBox.Ok)
        self.btn_ok.setText("用这套换算改分辨率")
        self.btn_ok.setObjectName("Primary")
        self.btn_ok.setEnabled(False)
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)

        self._refresh_table()
        self.recompute()

    # --- 锚点的增删 ---------------------------------------------------
    def _refresh_table(self) -> None:
        self.table.setRowCount(len(self.anchors))
        for row, anchor in enumerate(self.anchors):
            self.table.setItem(row, 0, QTableWidgetItem(anchor.text or "（没填字）"))
            self.table.setItem(row, 1, QTableWidgetItem(
                f"({anchor.old_x}, {anchor.old_y})" if anchor.has_old else "—"))
            self.table.setItem(row, 2, QTableWidgetItem(f"({anchor.new_x}, {anchor.new_y})"))
            if anchor.has_old:
                old_text = QTableWidgetItem()
                self.table.setItem(row, 3, old_text)
        # 旧位置允许直接改（用户记得原来点在哪，不想再点一次）
        for row, anchor in enumerate(self.anchors):
            item = self.table.item(row, 3)
            if item is not None:
                item.setText("改了重算")

    def add_anchor(self) -> None:
        """去画面上点：**一次记下旧位置和新位置**。

        怎么同时拿到两个位置：先让用户点"旧画面里这个按钮在哪"
        （锚点必须对应**同一套坐标系**，所以旧位置由用户手点），
        再点新画面上的同一个按钮。两次都点在同一张截图上也可以——
        很多情况下旧坐标是从老脚本里已经有的。
        """
        from PySide6.QtWidgets import QInputDialog
        from .dialogs import _pick_position

        text, ok = QInputDialog.getText(
            self, "锚点文字", "这个按钮上写的是什么字？（要画面里独一份的）\n"
            "比如「设置」「邮件」「背包」——别用「确定」这种到处都是的。")
        if not ok:
            return
        text = str(text or "").strip()
        if not text:
            return
        top = self.window()
        original = None
        try:
            if top is not None and _alive(top):
                original = top.pos()
                target = _pick_position(top, self.game.name)
                if target is not None:
                    top.move(target)
                from PySide6.QtWidgets import QApplication
                QApplication.processEvents()
            picked = self._on_pick(text) if self._on_pick else None
        finally:
            if top is not None and _alive(top) and original is not None:
                try:
                    top.move(original)
                except RuntimeError:
                    pass
        if picked is None:
            return
        new_x, new_y = int(picked[0]), int(picked[1])
        old = self._guess_old(new_x, new_y)
        from PySide6.QtWidgets import QMessageBox
        answer = QMessageBox.question(
            self, "这个按钮以前在哪",
            f"新画面里「{text}」在 ({new_x}, {new_y})。\n\n"
            f"按比例推算，它以前应该在 ({old[0]}, {old[1]})。\n\n"
            "如果这就是旧脚本里记的坐标 → 点「是」；\n"
            "如果旧坐标是别的值 → 点「否」自己填。",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
        if answer == QMessageBox.Cancel:
            return
        if answer == QMessageBox.Yes:
            old_x, old_y = old
        else:
            old_x, ok_x = QInputDialog.getInt(self, "旧 X", "以前点在哪（X）", old[0], 0, 99999)
            if not ok_x:
                return
            old_y, ok_y = QInputDialog.getInt(self, "旧 Y", "以前点在哪（Y）", old[1], 0, 99999)
            if not ok_y:
                return
        self.anchors.append(Anchor(text, new_x, new_y, int(old_x), int(old_y)))
        self._refresh_table()
        self.recompute()

    def _guess_old(self, new_x: int, new_y: int) -> tuple[int, int]:
        """按比例把新坐标反推回旧坐标，只作为默认值。"""
        sx = self.old_size[0] / max(1, self.new_size[0])
        sy = self.old_size[1] / max(1, self.new_size[1])
        return int(round(new_x * sx)), int(round(new_y * sy))

    def remove_selected(self) -> None:
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            if 0 <= row < len(self.anchors):
                del self.anchors[row]
        self._refresh_table()
        self.recompute()

    # --- 算 -----------------------------------------------------------
    def recompute(self) -> None:
        if len(self.anchors) < 2:
            self.result.setPlainText(
                "先加至少 2 个锚点。\n\n"
                "2 个只能判断「是不是整体平移」；\n"
                "3 个以上且不共线，才能判断「缩放/间距是不是也变了」。")
            self.btn_ok.setEnabled(False)
            self.chosen = None
            return
        name, model, ranked, diag = choose_model(
            self.anchors, self.old_size, self.new_size)
        self.chosen = (name, model)
        self.btn_ok.setEnabled(diag.kind != "outlier" or name == "proportional")
        lines = [report(self.anchors, self.old_size, self.new_size)]
        if diag.kind == "outlier":
            lines.append("")
            lines.append("⚠ 有按钮自己动了：整体换算会把它们一起带偏。"
                         "那几个按钮建议单独用「点击坐标」或「按文字找」来配，"
                         "别指望一张公式。")
        lines.append("")
        for text, dx, dy in diag.offsets:
            lines.append(f"  {text}：比例公式下偏 ({dx:+.1f}, {dy:+.1f})px")
        self.result.setPlainText("\n".join(lines))

    def accepted_model(self):
        return self.chosen[1] if self.chosen else None

    def save_anchors(self) -> int:
        """把锚点写回游戏配置，下次改分辨率直接复用。返回存了几个。"""
        if self.game is None:
            return 0
        self.game.calibration = list(self.anchors)
        return len(self.anchors)


def open_calibration(parent: QWidget, game, old_size: tuple[int, int],
                     new_size: tuple[int, int]):
    """入口：截一屏 → 让用户点锚点 → 返回算好的换算函数（取消返回 ``None``）。

    截图失败（找不到游戏窗口）时返回 ``None``，调用方退回纯比例即可。
    """
    from .page_games import _grab_for_anchors, _pick_anchor_on_png

    grabbed = _grab_for_anchors(parent, game.name)
    if grabbed is None:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.information(
            parent, "没截到游戏画面",
            "找不到游戏窗口，标定不了。\n\n"
            "确认游戏在跑、窗口标题和游戏名对得上，或者先手动把游戏窗口切到前台。\n"
            "标定不是必须的——直接按比例换算也行（没有锚点时用的就是它）。")
        return None
    png, width, height = grabbed

    def _on_pick(text: str):
        return _pick_anchor_on_png(png, width, height,
                                   f"点一下「{text}」在哪（Esc 取消）", parent)

    dialog = CalibrationDialog(game, old_size, (width, height), [],
                               _on_pick, parent)
    if dialog.exec() != QDialog.Accepted:
        return None
    dialog.save_anchors()
    return dialog.accepted_model()
