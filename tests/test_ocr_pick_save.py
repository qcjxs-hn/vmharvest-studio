"""OCR 点选后的对话框生命周期、写盘和慢请求回归。"""
import threading
from types import SimpleNamespace

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QTimer, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QInputDialog,
                               QMessageBox, QProgressDialog, QPushButton)

from studio import dialogs, ocr_probe, picker, presets
from studio.model import Block, Flow, Game, Match, Step, Workspace
from studio.page_flows import FlowPage


def test_pick_save_and_reopen(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game(key="test", name="test", width=320, height=200)
    presets.install_presets(game)
    game.blocks.append(Block(key="point", label="点", steps=[
        Step(name="点", action="tap", match=Match(by="ocr", text="目标"))]))
    flow = Flow(key="f", label="f", items=[
        {"id": "a", "kind": "block", "block": "point"},
        {"id": "b", "kind": "block", "block": "scan_tap_list"}])
    game.flows = [flow]
    game.active_flow = flow.key
    ws = Workspace()
    ws.games = [game]
    page = FlowPage()
    ws.settings.ocr_url = "http://workspace.test"
    page.ws = ws
    page.bind(game)
    changes = []
    page.flowChanged.connect(lambda: changes.append(True))

    frames = []

    def grab(hwnd):
        frames.append(hwnd)
        return bytes(game.width * game.height * 4), game.width, game.height

    monkeypatch.setattr(picker, "find_game_window", lambda *a, **kw: 17)
    monkeypatch.setattr(picker, "window_client_rect", lambda h: (0, 0, 320, 200))
    monkeypatch.setattr(picker, "grab_client_bytes", grab)

    beats = []
    waiting = threading.Event()
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: beats.append(1) if waiting.is_set() else None)
    heartbeat.start(10)

    class SlowOcr:
        def recognize(self, png, width, height):
            import time
            assert threading.current_thread() is not threading.main_thread()
            assert not QImage.fromData(png).isNull()
            waiting.set()
            time.sleep(0.12)
            waiting.clear()
            return [SimpleNamespace(text="目标", left=10, top=10, right=30, bottom=30)]

    def service(url):
        assert url == ws.settings.ocr_url
        return SlowOcr()

    monkeypatch.setattr(ocr_probe, "_service_ocr", service)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: QMessageBox.Ok)
    monkeypatch.setattr(QInputDialog, "getItem", lambda parent, title, label, rows, *a: (rows[0], True))

    def overlay_exec(overlay):
        def select():
            if overlay.point_mode:
                QTest.mouseClick(overlay, Qt.LeftButton, pos=QPoint(110, 80))
            else:
                QTest.mousePress(overlay, Qt.LeftButton, pos=QPoint(10, 60))
                QTest.mouseRelease(overlay, Qt.LeftButton, pos=QPoint(80, 110))
        QTimer.singleShot(0, select)
        return QDialog.exec(overlay)
    monkeypatch.setattr(picker.RegionPicker, "exec", overlay_exec)

    def editor_exec(editor):
        def edit():
            try:
                if editor.block.key == "point":
                    button = next(b for b in editor.findChildren(QPushButton)
                                  if b.text() == "拾取点" and b.isVisible())
                    button.click()
                else:
                    editor._pick_after_text()
                # 模拟用户在拾取回调结束后单独点击保存。
                save = editor.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
                QTimer.singleShot(0, save.click)
            except Exception:
                editor.reject()
                raise
        QTimer.singleShot(0, edit)
        return QDialog.exec(editor)
    monkeypatch.setattr(dialogs.FlowItemDialog, "exec", editor_exec)

    try:
        page._edit_graph_node("a")
        page._edit_graph_node("b")
    finally:
        heartbeat.stop()
    assert frames == [17, 17]
    assert len(beats) >= 2
    assert len(changes) == 2
    path = ws.save(tmp_path / "picked.json")
    items = Workspace().load(path).games[0].flows[0].items
    assert items[0]["overrides"]["offset"] == [90, 60]
    assert items[1]["overrides"]["after_text"] == "目标"

    monkeypatch.setattr(dialogs.FlowItemDialog, "exec", lambda editor: QDialog.Rejected)
    page._edit_graph_node("a")
    assert len(changes) == 2
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not page.findChildren(dialogs.FlowItemDialog)


def test_cancel_slow_ocr_discards_late_reply():
    app = QApplication.instance() or QApplication([])
    parent = QDialog()
    release = threading.Event()
    finished = threading.Event()

    def recognize(_ocr):
        release.wait(2)
        finished.set()
        return "迟到的文字"

    def cancel():
        progress = app.activeModalWidget()
        if isinstance(progress, QProgressDialog):
            progress.findChild(QPushButton).click()

    QTimer.singleShot(30, cancel)
    try:
        assert dialogs._run_ocr(parent, recognize) is None
    finally:
        release.set()
    assert finished.wait(1)


def test_cancel_skip_picker_keeps_existing_rect(monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game(name="test", key="test")
    presets.install_presets(game)
    item = {"id": "b", "block": "scan_tap_list", "overrides": {"skip": [[1, 2, 5, 9]]}}
    editor = dialogs.FlowItemDialog(game, item)
    monkeypatch.setattr(picker, "pick_region", lambda *a, **kw: None)
    editor._pick_skip_region()
    assert editor.overrides_patch()["skip"] == [[1, 2, 5, 9]]


def test_slow_capture_keeps_gui_timer_running(monkeypatch):
    import time

    app = QApplication.instance() or QApplication([])
    running = threading.Event()
    beats = []
    timer = QTimer()
    timer.timeout.connect(lambda: beats.append(True) if running.is_set() else None)

    def slow_grab(hwnd):
        running.set()
        time.sleep(0.15)
        running.clear()
        return bytes(16 * 16 * 4), 16, 16

    monkeypatch.setattr(picker, "find_game_window", lambda *a, **kw: 1)
    monkeypatch.setattr(picker, "grab_client_bytes", slow_grab)
    monkeypatch.setattr(picker, "window_client_rect", lambda hwnd: (0, 0, 16, 16))
    timer.start(10)
    try:
        assert picker._capture_blocking(16, 16, "test", 0) is not None
    finally:
        timer.stop()
    assert beats


def test_failed_save_as_retains_original_workspace(tmp_path, monkeypatch):
    import os
    ws = Workspace()
    original = ws.save(tmp_path / "original.json")
    previous = original.read_bytes()

    def refuse_replace(source, target):
        raise PermissionError("read only")

    monkeypatch.setattr(os, "replace", refuse_replace)
    import pytest
    with pytest.raises(PermissionError):
        ws.save(tmp_path / "new.json")
    assert ws.path == original
    assert original.read_bytes() == previous


def test_close_after_cancelled_save_as_keeps_editor_open(monkeypatch):
    from PySide6.QtGui import QCloseEvent
    from PySide6.QtWidgets import QFileDialog
    from studio.main_window import MainWindow

    window = SimpleNamespace(ws=Workspace(), dirty=True)
    window.save_workspace = lambda **kw: MainWindow.save_workspace(window, **kw)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Save)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: ("", ""))
    close = QCloseEvent()
    MainWindow.closeEvent(window, close)
    assert not close.isAccepted()
