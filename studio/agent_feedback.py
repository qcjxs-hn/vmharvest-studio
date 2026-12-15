"""Read local, data-only feedback from the desktop agent."""
from collections import Counter
from contextlib import closing
from datetime import datetime
import json
import re
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from .block_stats import default_inbox

_HINTS = {
    "focus": "检查输入框的定位点和焦点，确认点中输入框后再写入。",
    "target": "复核 OCR 限定区、窗口尺寸和等待条件，检查弹窗是否遮挡目标。",
    "timeout": "检查前一步切换页面的耗时，给目标加就绪条件。",
    "window": "检查启动器切换、窗口归属和客户区尺寸。",
    "popup": "到游戏配置的弹窗收件箱核对新弹窗并补规则。",
    "other": "检查积木的前置条件和上一步的执行结果。",
}


def suggestions(game, flow):
    positions = {str(item.get("id")): i for i, item in enumerate(flow.run_order(), 1) if item.get("id")}
    inbox = default_inbox()
    lines = []
    for i, rule in enumerate(game.dismiss, 1):
        match = rule.get("match", rule)
        if isinstance(match, dict) and len(match.get("text") or "") >= 18:
            lines.append(f"弹窗第 {i} 条的识别文字较长。检查是否把标题、正文和按钮拼在一起，建议只保留一段特征文字。")
    path = inbox.parent / "learning.sqlite3"
    seen = set()
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.25)) as db:
            rows = db.execute("""SELECT instance,part,action,reason,COUNT(*) FROM
                (SELECT * FROM visits WHERE game=? AND flow=? ORDER BY id DESC LIMIT 1000)
                WHERE failed=1 GROUP BY instance,part,action,reason ORDER BY COUNT(*) DESC""",
                (game.key, flow.key))
            for instance, part, action, reason, count in rows:
                if instance in positions:
                    seen.add(instance)
                    lines.append(f"第 {positions[instance]} 块 · 子步骤 {part+1}（{action}）失败 {count} 次。"
                                 + _HINTS.get(reason, _HINTS["other"]))
    # Older agents only reported aggregate outcomes. Don't infer a cause from those.
    failures = Counter()
    if inbox.is_dir():
        paths = sorted(inbox.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for file in paths[:300]:
            try:
                if file.stat().st_size > 2_000_000:
                    continue
                doc = json.loads(file.read_bytes())
                if doc.get("game") != game.key or doc.get("schema") != "vmharvest.block-stats.v1":
                    continue
                for item in doc["blocks"]:
                    instance = item["instance"]
                    if item["flow"] == flow.key and instance in positions and instance not in seen:
                        failures[instance] += int(item["failed"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
    for instance, count in failures.most_common(8):
        if count:
            lines.append(f"第 {positions[instance]} 块 · 历史报告记录 {count} 次失败，建议单步复测并检查前置画面。")
    return lines


def show_suggestions(parent, game, flow):
    if game is None or flow is None:
        return
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"采集建议 · {game.name} / {flow.label or flow.key}")
    dialog.resize(620, 400)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("按当前流程的执行顺序定位，历史记录可能来自旧脚本。"))
    body = QPlainTextEdit()
    body.setReadOnly(True)
    try:
        lines = suggestions(game, flow)
        body.setPlainText("\n\n".join(lines) or "暂未发现可关联到当前流程的异常。")
    except (OSError, sqlite3.Error):
        body.setPlainText("暂时无法读取本机采集记录，请稍后再试。")
    layout.addWidget(body)
    close = QDialogButtonBox(QDialogButtonBox.Close)
    close.rejected.connect(dialog.reject)
    layout.addWidget(close)
    dialog.exec()


def inbox_entries(game_key):
    result = []
    for path in (default_inbox().parent / "popup-inbox").glob("*.json"):
        try:
            if not re.fullmatch("[a-f0-9]{64}", path.stem) or path.stat().st_size > 128000:
                continue
            doc = json.loads(path.read_bytes())
            if doc["game"] != game_key or not (0 < doc["width"] <= 32768 and 0 < doc["height"] <= 32768):
                continue
            doc["when"] = datetime.fromtimestamp(doc["stamp"]).strftime("%m-%d %H:%M")
            doc["blocks"] = [[str(t), x, y, r, b] for t, x, y, r, b in doc["blocks"]
                             if 0 <= x < r <= doc["width"] and 0 <= y < b <= doc["height"]]
            result.append((path, doc))
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            continue
    return sorted(result, key=lambda pair: pair[1]["stamp"], reverse=True)


def draft(doc, game, trigger, target):
    def rect(b):
        return [round(x * scale) for x, scale in zip(b[1:], (game.width/doc["width"], game.height/doc["height"])*2)]
    block = doc["blocks"][trigger]
    return {"match": {"by": "ocr", "text": block[0], "region": rect(block)},
            "tap_region": rect(doc["blocks"][target]) if target >= 0 else None}


def open_inbox(page):
    game = page.current
    if game is None:
        return
    entries = inbox_entries(game.key)
    if not entries:
        QMessageBox.information(page, "弹窗收件箱", "本机还没有这个游戏上报的新弹窗。")
        return
    dialog = QDialog(page)
    dialog.setWindowTitle(f"弹窗收件箱 · {game.name}")
    dialog.resize(640, 470)
    layout = QVBoxLayout(dialog)
    choices, trigger, target = QComboBox(), QComboBox(), QComboBox()
    for _, doc in entries:
        choices.addItem(f"{doc['when']}  ·  {doc.get('flow', '')}  ·  " + ("已自动关闭" if doc.get("closed") else "待处理"))
    layout.addWidget(choices)
    hint = QLabel()
    hint.setTextFormat(Qt.PlainText)
    hint.setWordWrap(True)
    layout.addWidget(hint)
    preview = QPlainTextEdit()
    preview.setReadOnly(True)
    layout.addWidget(preview)
    form = QFormLayout()
    form.addRow("识别文字", trigger)
    form.addRow("点击目标", target)
    layout.addLayout(form)
    create = QPushButton("转为弹窗规则…")
    archive = QPushButton("标为已处理")
    layout.addWidget(create)
    layout.addWidget(archive)

    def refresh(index):
        if index < 0:
            return
        doc = entries[index][1]
        hint.setText(f"{doc.get('hint', '')}。下方为本机 OCR 记录，区域将按当前游戏尺寸换算。")
        trigger.clear()
        target.clear()
        target.addItem("在编辑器中拾取或改用按键")
        lines = []
        for text, x, y, r, b in doc["blocks"]:
            label = f"{text}  ({x}, {y})"
            trigger.addItem(label)
            target.addItem(label)
            lines.append(f"{text}   [{x}, {y}, {r}, {b}]")
        preview.setPlainText("\n".join(lines))
        create.setEnabled(bool(lines))
        if lines:
            trigger.setCurrentIndex(max(range(len(lines)), key=lambda i: len(doc["blocks"][i][0])))

    def edit():
        _, doc = entries[choices.currentIndex()]
        page._edit_dismiss(None, new_entry=draft(doc, game, trigger.currentIndex(), target.currentIndex()-1))

    def mark():
        index = choices.currentIndex()
        path, _ = entries[index]
        try:
            path.replace(path.with_suffix(".reviewed"))
        except OSError:
            QMessageBox.warning(dialog, "弹窗收件箱", "记录已变更，请重新打开收件箱。")
            return
        entries.pop(index)
        choices.removeItem(index)
        if not entries:
            dialog.accept()
        else:
            refresh(choices.currentIndex())

    create.clicked.connect(edit)
    archive.clicked.connect(mark)
    choices.currentIndexChanged.connect(refresh)
    refresh(0)
    dialog.exec()
