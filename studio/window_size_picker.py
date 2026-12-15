"""Pick a Windows client area by clicking the window on the desktop."""
import os
import sys

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

from .picker import CaptureError


def client_size_at(point):
    import win32con
    import win32gui
    import win32process

    hwnd = win32gui.WindowFromPoint(point)
    hwnd = win32gui.GetAncestor(hwnd, win32con.GA_ROOT) if hwnd else 0
    if (not hwnd or hwnd == win32gui.GetDesktopWindow()
            or win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd)
            or win32gui.GetClassName(hwnd) in {"WorkerW", "Progman", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
            or win32process.GetWindowThreadProcessId(hwnd)[1] == os.getpid()):
        raise CaptureError("请在游戏窗口内拾取。")
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    return right - left, bottom - top


class _WindowCover(QDialog):
    def __init__(self, screen):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.point = None
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setWindowOpacity(0.42)
        self.setCursor(Qt.CrossCursor)
        self.setStyleSheet("QDialog { background: #172338; }")
        hint = QLabel("点一下目标游戏窗口以拾取尺寸，Esc 取消")
        hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        hint.setStyleSheet("color: white; background: #152036; padding: 8px 16px;")
        QVBoxLayout(self).addWidget(hint, 0, Qt.AlignTop | Qt.AlignHCenter)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            import win32gui
            # Map the release event itself, using this monitor's native pixels.
            hwnd = int(self.winId())
            _, _, width, height = win32gui.GetClientRect(hwnd)
            pos = event.position()
            self.point = win32gui.ClientToScreen(hwnd, (
                round(pos.x() * width / self.width()), round(pos.y() * height / self.height())))
            self.accept()
        elif event.button() == Qt.RightButton:
            self.reject()
        else:
            super().mouseReleaseEvent(event)


def pick_client_size(parent):
    if sys.platform != "win32":
        raise CaptureError("窗口尺寸拾取需要 Windows。")
    import pywintypes

    top = parent.window()
    covers = [_WindowCover(screen) for screen in QGuiApplication.screens()]
    if not covers:
        raise CaptureError("没有检测到显示器。")
    loop = QEventLoop()
    try:
        top.hide()
        for cover in covers:
            cover.finished.connect(loop.quit)
            cover.show()
        covers[0].activateWindow()
        loop.exec()
        for cover in covers:
            cover.hide()
        point = next((cover.point for cover in covers if cover.point is not None), None)
        return client_size_at(point) if point is not None else None
    except pywintypes.error as exc:
        raise CaptureError("无法读取目标窗口，请确认窗口仍然打开后重新拾取。") from exc
    finally:
        for cover in covers:
            cover.hide()
            cover.deleteLater()
        top.show()
        top.raise_()
        top.activateWindow()
