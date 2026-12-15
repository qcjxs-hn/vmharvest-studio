"""Readiness and confirmation for a single task-selected slot."""
from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QWidget

from .screen_query_editor import choices, line, spin


class SlotGuardEditor(QWidget):
    def __init__(self, dialog, game, options):
        from .dialogs import _region_row

        super().__init__(dialog)
        self.game = game
        guard = options.get("guard", {})
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)

        def area(name, title):
            box = game.ocr_result_region(guard.get(name), options.get("reference"))
            edit = QLineEdit(line(box))
            row = _region_row(dialog, edit, game, title)
            form.addRow(title, row)
            return edit, row

        def duration(key, title, default, low, high):
            w = spin(guard.get(key, default), low, high)
            w.setSuffix(" 毫秒")
            form.addRow(title, w)
            return w

        self.stable = duration("stable_ms", "点击前画面稳定", 500, 100, 5000)
        self.ready = QLineEdit(guard.get("ready_text", ""))
        self.ready.setPlaceholderText("可选，选位页特有的文字。开启重试时必填")
        form.addRow("页面就绪文字", self.ready)
        self.ready_area, ready_row = area("ready_region", "就绪文字区域")
        self.ready_area.setPlaceholderText("留空在整张图中查找")
        self.after = duration("after_ms", "点击后至少等待", -1, -1, 60000)
        self.after.setSpecialValueText("沿用步骤等待")
        self.mode = choices([("none", "仅点击并等待（兼容旧流程）"),
                             ("change", "目标区域持续变化（转身、走动、高亮）"),
                             ("text", "出现指定文字")], guard.get("mode", "none"))
        form.addRow("选中确认", self.mode)
        self.confirm = QLineEdit(guard.get("confirm_text", ""))
        form.addRow("选中后出现的文字", self.confirm)
        self.confirm_area, confirm_row = area("confirm_region", "确认区域")
        self.timeout = duration("confirm_ms", "确认超时", 2500, 300, 30000)
        self.retries = spin(guard.get("retries", 0), 0, 2)
        self.retries.setSpecialValueText("不重试")
        form.addRow("未确认时重试次数", self.retries)
        hint = QLabel("只在同一页面重试。未确认将停止流程。画面变化仅作辅助判断，"
                      "请避开循环动画。角色已选中且画面不变时，建议使用文字确认或仅点击。")
        hint.setWordWrap(True)
        form.addRow(hint)

        def refresh():
            mode = self.mode.currentData()
            form.setRowVisible(ready_row, bool(self.ready.text().strip()))
            form.setRowVisible(self.confirm, mode == "text")
            self.confirm_area.setPlaceholderText("留空观察本次选中的格子" if mode == "change"
                                                 else "留空在整张图中查找")
            for widget in (confirm_row, self.timeout, self.retries, hint):
                form.setRowVisible(widget, mode != "none")

        self.mode.currentIndexChanged.connect(refresh)
        self.ready.textChanged.connect(refresh)
        refresh()

    def values(self):
        from .dialogs import _parse_rect

        result = {}

        def region(edit, key):
            if edit.text().strip():
                box = _parse_rect(edit.text())
                if not box or not (0 <= box[0] < box[2] <= self.game.width
                                   and 0 <= box[1] < box[3] <= self.game.height):
                    raise ValueError("检测区域须位于游戏画面内")
                result[key] = box

        if self.stable.value() != 500:
            result["stable_ms"] = self.stable.value()
        if self.after.value() >= 0:
            result["after_ms"] = self.after.value()
        ready = self.ready.text().strip()
        if ready:
            result["ready_text"] = ready
            region(self.ready_area, "ready_region")
        mode = self.mode.currentData()
        if mode != "none":
            if self.retries.value() and not ready:
                raise ValueError("开启重试前，请填写选位页特有的就绪文字，防止切换页面后误点")
            result.update(mode=mode, retries=self.retries.value(), confirm_ms=self.timeout.value())
            region(self.confirm_area, "confirm_region")
        if mode == "text":
            text = self.confirm.text().strip()
            if not text:
                raise ValueError("请填写选中后出现的文字")
            if ready == text and (not result.get("confirm_region") or
                                  result.get("confirm_region") == result.get("ready_region")):
                raise ValueError("请使用不同的就绪文字和确认文字，或分别限定识别区域")
            result["confirm_text"] = text
        return result
