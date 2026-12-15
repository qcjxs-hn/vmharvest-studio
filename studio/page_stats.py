from contextlib import closing
import os
from pathlib import Path
import sqlite3
import threading
import time

from PySide6.QtCore import Qt, QSettings, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHeaderView,
                               QHBoxLayout, QLabel, QMessageBox, QPushButton, QTabWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import block_stats as stats


class StatsPage(QWidget):
    loaded = Signal(object, object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = QSettings("vmharvest", "studio-block-stats")
        self.directory = Path(self.settings.value("inbox") or stats.default_inbox())
        self.db_path = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "vmharvest-studio" / "block-stats.sqlite3"
        self.game = ""
        self.busy = False
        self.result = None
        self.display_key = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 18)
        title = QLabel("数据看板")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        bar = QHBoxLayout()
        self.period = QComboBox()
        for title, days in (("最近 7 天", 7), ("最近 30 天", 30), ("最近 24 小时", 1), ("全部时间", 0)):
            self.period.addItem(title, days)
        self.flows = QComboBox()
        self.flows.addItem("全部流程", "")
        self.flows.setMinimumWidth(150)
        bar.addWidget(self.period)
        bar.addWidget(self.flows)
        reload = QPushButton("刷新")
        reload.clicked.connect(self.refresh)
        bar.addWidget(reload)
        bar.addStretch()
        self.exports = []
        for kind, title in (("html", "导出看板 HTML"), ("csv", "导出积木 CSV"), ("json", "导出 JSON")):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, k=kind: self.export(k))
            self.exports.append(button)
            bar.addWidget(button)
        layout.addLayout(bar)
        self.summary = QLabel("等待采集端执行流程")
        self.summary.setObjectName("CardTitle")
        layout.addWidget(self.summary)
        tabs = QTabWidget()
        self.blocks = self.table(stats.HEADINGS)
        self.runs = self.table(stats.RUN_HEADERS)
        self.blocks.horizontalHeader().setSortIndicator(6, Qt.DescendingOrder)
        self.runs.horizontalHeader().setSortIndicator(0, Qt.DescendingOrder)
        tabs.addTab(self.blocks, "积木统计")
        tabs.addTab(self.runs, "运行记录")
        layout.addWidget(tabs, 1)
        layout.addWidget(QLabel("同一积木放在不同位置分别统计。跳回或重试另计一次访问。成功率仅计成功与失败。"))
        source = QHBoxLayout()
        self.path_label = QLabel()
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setWordWrap(True)
        source.addWidget(self.path_label, 1)
        choose = QPushButton("选择接收目录")
        choose.clicked.connect(self.choose)
        source.addWidget(choose)
        layout.addLayout(source)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.loaded.connect(self.finished)
        self.timer = QTimer(self, interval=15000)
        self.timer.timeout.connect(self.refresh)
        self.period.currentIndexChanged.connect(self.invalidate)
        self.flows.currentIndexChanged.connect(self.invalidate)
        self.set_exports(False)

    @staticmethod
    def table(headers):
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().hide()
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setStretchLastSection(True)
        return table

    def set_exports(self, enabled):
        for button in self.exports:
            button.setEnabled(enabled)

    def bind(self, game):
        key = game.key if game else ""
        if self.game != key:
            self.game = key
            self.flows.blockSignals(True)
            self.flows.setCurrentIndex(0)
            self.flows.blockSignals(False)
            self.invalidate()

    def query(self):
        return self.game, self.flows.currentData() or "", self.period.currentData(), self.directory

    def invalidate(self):
        self.display_key = self.result = None
        self.set_exports(False)
        self.blocks.setRowCount(0)
        self.runs.setRowCount(0)
        self.summary.setText("正在读取统计…")
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, "选择采集端写入的统计目录", str(self.directory))
        if folder:
            self.directory = Path(folder)
            self.settings.setValue("inbox", folder)
            self.invalidate()

    def refresh(self):
        self.path_label.setText(f"接收目录  {self.directory}")
        if self.busy:
            return
        self.busy = True
        key = self.query()
        game, flow, days, directory = key
        since = int(time.time()) - days * 86400 if days else 0
        db_path = self.db_path

        def read():
            result, message = None, ""
            try:
                with closing(stats.connect(db_path)) as db:
                    try:
                        invalid = stats.ingest(db, directory)
                        if invalid:
                            message = f"有 {invalid} 份报告无法读取，其他报告已汇总。"
                    except OSError:
                        message = "接收目录暂时无法访问，当前显示已接收的数据。"
                    result = (since, *stats.snapshot(db, game, flow, since))
            except (OSError, sqlite3.Error) as error:
                message = f"无法读取统计库：{error}"
            try:
                self.loaded.emit(key, result, message)
            except RuntimeError:
                pass  # The window closed during a network directory scan.
        threading.Thread(target=read, name="studio-block-stats", daemon=True).start()

    def finished(self, key, result, message):
        self.busy = False
        if key != self.query():
            if self.isVisible():
                self.refresh()
            return
        self.message.setText(message)
        if result is None:
            self.set_exports(False)
            self.summary.setText("统计读取失败")
            return
        since, flows, runs, blocks = result
        selected = key[1]
        self.flows.blockSignals(True)
        self.flows.clear()
        self.flows.addItem("全部流程", "")
        for f in dict.fromkeys([*flows, *([selected] if selected else [])]):
            self.flows.addItem(f, f)
        self.flows.setCurrentIndex(max(0, self.flows.findData(selected)))
        self.flows.blockSignals(False)
        if self.display_key != key or self.result is None or self.result[2:] != result[2:]:
            self.fill(self.blocks, blocks)
            self.fill(self.runs, [(stats.local_time(t), f, stats.STATUS[s], ms, a, i)
                                  for t,f,s,ms,a,i in runs])
        self.display_key, self.result = key, result
        self.set_exports(bool(runs))
        if runs:
            ok = sum(row[2] == "success" for row in runs)
            failed = sum(row[2] == "failed" for row in runs)
            visits = sum(row[4] for row in blocks)
            self.summary.setText(f"流程运行 {len(runs)} 次    成功 {ok}    失败 {failed}    "
                                 f"取消 {len(runs)-ok-failed}    积木访问 {visits} 次")
        else:
            self.summary.setText("当前筛选没有运行记录")
            if not message:
                self.message.setText("新版 PC 采集端跑完积木流程后自动入账。异机采集请在两端选择同一共享目录。")

    @staticmethod
    def fill(table, rows):
        table.setSortingEnabled(False)
        table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                item = QTableWidgetItem()
                item.setData(Qt.DisplayRole, value if value is not None else "—")
                item.setToolTip(str(value) if value is not None else "")
                table.setItem(r, c, item)
        table.resizeColumnsToContents()
        table.setSortingEnabled(True)

    def export(self, kind):
        if self.result is None or self.display_key != self.query():
            return
        since, _, runs, blocks = self.result
        game, flow, _, _ = self.display_key
        path, _ = QFileDialog.getSaveFileName(self, "导出当前筛选", f"积木统计.{kind}", f"{kind.upper()} (*.{kind})")
        if path:
            try:
                stats.write_export(path, kind, game, flow, since, runs, blocks)
                self.message.setText(f"已导出至 {path}")
            except OSError as error:
                QMessageBox.warning(self, "导出失败", str(error))
