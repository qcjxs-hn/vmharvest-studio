"""区域拾取器：截全屏 → 在图上拖方框 → 得出 ``[左, 上, 右, 下]``。

为什么需要
----------
区域/坐标只能手填数字时，全屏游戏下用户根本不知道该填什么：既看不到像素值，
也没有参照物。结果就是「填了个大概，跑起来点空」。

做法
----
1. 用户点「拾取」→ 本应用的窗口先隐藏（否则会挡住要截的画面）；
2. 等 300ms 让隐藏生效，再截**整个屏幕**；
3. 弹出一个全屏窗口显示这张截图，用户直接在上面**拖一个方框**；
4. 松手后把方框换算成游戏坐标，回填到输入框。

坐标系
------
截图是「设备像素」，而 ``flow.json`` 里的坐标要的是**游戏画面坐标**。
两者比例不一致时（高分屏缩放、游戏窗口比屏幕小）必须换算：

    game_x = (shot_x - origin_x) * game_w / shot_w

``Capture`` 负责记住换算参数；``RegionPicker.region()`` 返回已经换算好的值。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout, QWidget


@dataclass
class Capture:
    """一次全屏截图 + 换算到游戏坐标所需的信息。"""

    image: QImage
    #: 截图左上角在屏幕上的逻辑坐标（多屏时可能不是 0,0）
    origin: QPoint
    #: 截图覆盖的逻辑尺寸
    shot_width: int
    shot_height: int
    #: 目标游戏画面的分辨率（写进 flow.json 的坐标系）
    game_width: int
    game_height: int

    def to_game(self, region_logical: QRect) -> list[int]:
        """把截图上的矩形换算成游戏坐标 ``[左, 上, 右, 下]``。

        ``QRect.right()`` / ``bottom()`` 是**含在内的**（``left+width-1``），
        而 ``flow.json`` 的 ``region`` 是 ``[左, 上, 右, 下]`` 四点边界。
        这里统一按「边界」语义输出（右 = left+width），再按比例缩放，
        并夹到画面内、保证 ``左<右``、``上<下``——否则引擎加载期会报错。
        """
        if self.shot_width <= 0 or self.shot_height <= 0:
            return [0, 0, 1, 1]
        sx = self.game_width / self.shot_width
        sy = self.game_height / self.shot_height
        left = round(region_logical.left() * sx)
        top = round(region_logical.top() * sy)
        right = round((region_logical.left() + region_logical.width()) * sx)
        bottom = round((region_logical.top() + region_logical.height()) * sy)
        left = max(0, min(left, self.game_width - 1))
        top = max(0, min(top, self.game_height - 1))
        right = max(left + 1, min(right, self.game_width))
        bottom = max(top + 1, min(bottom, self.game_height))
        return [left, top, right, bottom]


def find_game_window(title_hint: str = "") -> int:
    """按标题关键字找游戏窗口，返回 HWND（找不到返回 0）。

    优先精确匹配 ``title_hint``，其次放宽到包含匹配。
    ``flow.json`` 里的坐标是**游戏客户区坐标**（exe 用 ClientToScreen 换算），
    所以拾取器必须知道是哪个窗口才能截对。
    """
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hint = (title_hint or "").strip().lower()
    exact: list[int] = []
    fuzzy: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        title = buffer.value.strip()
        low = title.lower()
        if not low:
            return True
        # 排除常见非游戏窗口
        if any(word in low for word in ("launcher", "启动器", "setup", "install")):
            return True
        if hint and low == hint:
            exact.append(hwnd)
        elif hint and hint in low:
            fuzzy.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    for pool in (exact, fuzzy):
        if pool:
            return pool[0]
    return 0


def window_client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """返回窗口客户区在屏幕上的位置与尺寸 ``(x, y, w, h)``。"""
    if sys.platform != "win32" or not hwnd:
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    top_left = wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(top_left)):
        return None
    return (top_left.x, top_left.y,
            max(1, rect.right - rect.left), max(1, rect.bottom - rect.top))


def grab_screen(game_width: int, game_height: int,
                window_title: str = "") -> Capture | None:
    """截取**游戏窗口的客户区**；找不到窗口时退回整个屏幕。

    为什么优先截窗口客户区：``flow.json`` 里的坐标是客户区相对坐标
    （exe 用 ``ClientToScreen`` 换算），截整个屏幕会多出窗口边框和
    桌面偏移，换算出来的区域在窗口模式下就是错的。
    """
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return None

    hwnd = find_game_window(window_title)
    rect = window_client_rect(hwnd) if hwnd else None
    if rect is not None:
        x, y, width, height = rect
        # grabWindow(hwnd) 抓的是窗口客户区，正好是我们要的坐标系
        pixmap = screen.grabWindow(hwnd)
        if not pixmap.isNull():
            geo = screen.geometry()
            # DPI 缩放时 grabWindow 返回的图可能比逻辑尺寸大，按逻辑尺寸铺满
            return Capture(
                image=pixmap.toImage(),
                origin=QPoint(x, y),
                shot_width=max(1, width),
                shot_height=max(1, height),
                game_width=max(1, game_width),
                game_height=max(1, game_height),
            )

    pixmap = screen.grabWindow(0)
    if pixmap.isNull():
        return None
    geo = screen.geometry()
    return Capture(
        image=pixmap.toImage(),
        origin=geo.topLeft(),
        shot_width=max(1, geo.width()),
        shot_height=max(1, geo.height()),
        game_width=max(1, game_width),
        game_height=max(1, game_height),
    )


class RegionPicker(QDialog):
    """全屏显示截图，让用户在图上拖一个方框。

    操作：
    * 拖拽 = 画框；松手即确认；
    * 框太小（< 8px）视为误触，不确认；
    * Esc / 右键 = 取消；
    * 全程实时显示换算后的游戏坐标，方便边拖边看。
    """

    #: 用户确认的区域（已换算成游戏坐标）
    picked = Signal(list)

    def __init__(self, capture: Capture, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.capture = capture
        self._start: QPoint | None = None
        self._current: QPoint | None = None
        self._result: list[int] | None = None

        self.setWindowTitle("拖一个方框选出区域（Esc 取消）")
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 提示条压在截图上方，不额外占空间
        self.hint = QLabel(self)
        self.hint.setObjectName("PickerHint")
        self.hint.setText(
            "在图上拖一个方框框住目标区域　·　Esc / 右键 取消")
        self.hint.setStyleSheet(
            "background: rgba(12,16,24,220); color: #E8EEF9;"
            "padding: 8px 14px; font-size: 13px;")
        self.hint.adjustSize()

        geo = capture.origin
        self.setGeometry(geo.x(), geo.y(), capture.shot_width, capture.shot_height)

    # --- 绘制 ---------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.drawImage(self.rect(), self.capture.image)
        # 整体压暗，突出选区
        painter.fillRect(self.rect(), QColor(0, 0, 0, 90))
        if self._start is not None and self._current is not None:
            rect = QRect(self._start, self._current).normalized()
            if rect.width() > 0 and rect.height() > 0:
                # 选区内还原亮度
                painter.drawImage(rect, self.capture.image, rect)
                painter.setPen(QPen(QColor("#22D3EE"), 2))
                painter.drawRect(rect.adjusted(0, 0, -1, -1))
                self._draw_size(painter, rect)
        painter.end()
        # 提示条跟着走（左上角）
        self.hint.move(16, 16)
        self.hint.raise_()

    def _draw_size(self, painter: QPainter, rect: QRect) -> None:
        game = self.capture.to_game(rect)
        text = f"{rect.width()}×{rect.height()}  →  {game[0]},{game[1]},{game[2]},{game[3]}"
        metrics = painter.fontMetrics()
        pad = 6
        width = metrics.horizontalAdvance(text) + pad * 2
        box = QRect(rect.left(), max(0, rect.top() - 24), width, 20)
        painter.fillRect(box, QColor(12, 16, 24, 220))
        painter.setPen(QColor("#22D3EE"))
        painter.drawText(box.adjusted(pad, 0, 0, 0), Qt.AlignVCenter, text)

    # --- 交互 ---------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.RightButton:
            self.reject()
            return
        if event.button() == Qt.LeftButton:
            self._start = event.position().toPoint()
            self._current = self._start
            self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._start is not None:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton or self._start is None:
            return
        rect = QRect(self._start, event.position().toPoint()).normalized()
        if rect.width() < 8 or rect.height() < 8:
            # 太小当成误点，让用户重来
            self._start = None
            self._current = None
            self.update()
            return
        self._result = self.capture.to_game(rect)
        self.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def region(self) -> list[int] | None:
        return self._result


def pick_region(game_width: int, game_height: int,
                hide_widget: QWidget | None = None,
                window_title: str = "",
                delay_ms: int = 320) -> list[int] | None:
    """隐藏本窗口 → 截游戏窗口客户区 → 弹拾取器 → 返回游戏坐标。

    ``window_title`` 用来定位游戏窗口；找不到就退回截整个屏幕。

    这是同步阻塞调用（内部用一个事件循环等截图完成），
    调用方直接拿返回值即可。用户取消时返回 None。
    """
    from PySide6.QtCore import QEventLoop

    app = QGuiApplication.instance()
    if app is None:
        return None

    was_visible = hide_widget.isVisible() if hide_widget is not None else False
    if hide_widget is not None:
        hide_widget.hide()

    result: dict[str, object] = {}

    def do_grab() -> None:
        capture = grab_screen(game_width, game_height, window_title)
        result["capture"] = capture
        loop = result.get("loop")
        if isinstance(loop, QEventLoop):
            loop.quit()

    # 等窗口真正隐藏再截图，否则会把自己的界面截进去
    loop = QEventLoop()
    result["loop"] = loop
    QTimer.singleShot(max(0, delay_ms), do_grab)
    loop.exec()

    capture = result.get("capture")
    if not isinstance(capture, Capture):
        if hide_widget is not None and was_visible:
            hide_widget.show()
        return None

    picker = RegionPicker(capture, hide_widget)
    picker.showFullScreen()
    picker.raise_()
    picker.activateWindow()
    accepted = picker.exec()
    region = picker.region() if accepted else None
    picker.deleteLater()

    if hide_widget is not None and was_visible:
        hide_widget.show()
    return region
