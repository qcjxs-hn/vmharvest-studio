"""普通采集版的更新提示；检查和安装工作均在后台执行。"""
import os
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from . import __version__, component_update, update_runtime


class UpdateController(QObject):
    finished = Signal(str, object, str)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.button = window.btn_update
        self.candidate = None
        self.busy = False
        self.modal = None
        self.manual_check = False
        self.base = os.environ.get("VMHARVEST_COMPONENT_BASE_URL", component_update.DEFAULT_SERVER)
        self.button.show()
        self.button.clicked.connect(self.clicked)
        self.finished.connect(self._finished)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(30 * 60 * 1000)
        QTimer.singleShot(800, self.check)

    def _work(self, tag, action):
        self.busy = True
        self.button.setEnabled(False)

        def run():
            try:
                result, error = action(), ""
            except Exception as exc:
                result, error = None, str(exc) or type(exc).__name__
            try:
                self.finished.emit(tag, result, error)
            except RuntimeError:  # 窗口在检查期间已关闭
                pass
        threading.Thread(target=run, name="studio-software-update", daemon=True).start()

    def check(self):
        if not self.busy:
            self._work("check", lambda: component_update.check(__version__, self.base))

    def clicked(self):
        if self.busy:
            return
        if not self.candidate:
            self.manual_check = True
            self.check()
            return
        candidate = self.candidate
        self.button.setText("正在下载…")
        def prepare():
            component_update.prepare(update_runtime.state_root(), candidate, self.base)
            return candidate
        self._work("prepare", prepare)

    def _finished(self, tag, result, error):
        self.busy = False
        self.button.setEnabled(True)
        if tag == "check":
            self.candidate = result
        self.button.setText("更新" if self.candidate else "检查更新")
        self.button.setToolTip(f"普通采集版 {__version__}" + (f" → {self.candidate.version}" if self.candidate else ""))
        if error:
            if self.modal:
                self.modal.close()
                self.modal = None
            if tag != "check" or self.manual_check:
                self.window.notify("软件更新失败：" + error, "error")
            self.button.setToolTip(error)
        elif tag == "check":
            if result:
                self.window.notify(f"普通采集版 {result.version} 已可用，点击「更新」安装。", "info")
            elif self.manual_check:
                self.window.notify(f"当前普通采集版 {__version__} 已是最新版本。", "ok")
        elif tag == "prepare":
            self._restart(result)
        elif tag == "switch":
            self.modal.close()
            self.modal = None
            self.window.close()
        self.manual_check = False

    def _restart(self, candidate):
        window = self.window
        worker = getattr(window.publish_page, "worker", None)
        if worker is not None and worker.isRunning():
            window.notify("新版已下载，当前推送完成后可再次点击更新。", "info")
            return
        if window.dirty:
            if QMessageBox.question(window, "保存后更新", "现在保存当前工作区并打开新版？",
                                    QMessageBox.Save | QMessageBox.Cancel, QMessageBox.Save) != QMessageBox.Save:
                return
            window.save_workspace(quiet=True)
            if window.dirty or window.ws.path is None:
                return
        workspace = Path(window.ws.path).absolute() if window.ws.path else None
        self.modal = QProgressDialog("新版正在启动，当前工作区已保留。", "", 0, 0, window)
        self.modal.setCancelButton(None)
        self.modal.setWindowModality(Qt.WindowModal)
        self.modal.setWindowTitle("应用软件更新")
        self.modal.show()
        from .__main__ import user_data_dir
        home = user_data_dir().absolute()
        self._work("switch", lambda: update_runtime.switch(update_runtime.state_root(), candidate, workspace, home))
