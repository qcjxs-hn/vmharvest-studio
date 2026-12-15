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
``flow.json`` 里的坐标是**游戏客户区像素**（exe 用 ``ClientToScreen`` 换算成屏幕
坐标再点击），不是屏幕坐标、也不是截图上的坐标。客户区大小**不固定**：
玩家可能拖拽缩放窗口、改分辨率、切窗口/全屏，所以不能拿某个固定值当宿写。

于是换算一律按**这次实际截到的尺寸**走：

    game_x = shot_x * game_w / shot_w      （shot_* = 实际截到的客户区尺寸）

``shot_* == game_*`` 时上式就是恒等——这正是「窗口和脚本声明一致」的情况。
两者不等时必须让用户看见（``Capture.describe_mismatch()``）：可能是窗口被
缩放过（换算仍然正确，但建议调回声明分辨率），也可能是脚本里的分辨率写错了。

``Capture`` 负责记住换算参数；``RegionPicker.region()`` 返回已经换算好的值。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QWidget


class CaptureError(RuntimeError):
    """没有可用截图；与用户主动取消拾取区分。"""


@dataclass
class Capture:
    """一次游戏窗口客户区截图 + 换算所需的全部信息。

    **不假设窗口尺寸固定**：客户区可能被拖拽缩放、改分辨率、切窗口/全屏，
    所以这里记的是**这次实际截到的尺寸**，换算一律按实际值走。
    """

    image: QImage
    #: 截图左上角在屏幕上的逻辑坐标（多屏时可能不是 0,0）
    origin: QPoint
    #: 这次实际截到的客户区尺寸（= game_* 时说明「截图即游戏坐标系」）
    shot_width: int
    shot_height: int
    #: flow.json 里声明的游戏分辨率（换算目标）
    game_width: int
    game_height: int
    #: 实际截到的窗口标题，仅用于界面提示
    window_title: str = ""
    #: 截图像素 / Qt 逻辑像素 的比值（100% 缩放时为 1.0）。
    #:
    #: 为什么必须有：``grab_client_bytes`` 抓的是**物理像素**，
    #: 而 ``QDialog`` 里的鼠标事件是**逻辑像素**。系统缩放 125% 时，
    #: 一个 1280 物理像素宽的窗口在 Qt 眼里只有 1024 逻辑像素——
    #: 直接拿鼠标坐标去查像素，图上点左边，实际落到偏右的位置。
    shot_scale: float = 1.0

    @property
    def matches_declared_resolution(self) -> bool:
        """客户区尺寸是否正好等于 flow.json 里声明的分辨率。

        相等时截图坐标就是游戏坐标，不需要任何缩放；不等时要么窗口被缩放过，
        要么脚本里的分辨率写错了——两种情况都得让用户看见。
        """
        return (self.shot_width == self.game_width
                and self.shot_height == self.game_height)

    def describe_mismatch(self) -> str:
        if self.matches_declared_resolution:
            return (f"窗口 {self.shot_width}×{self.shot_height}"
                    f"（与脚本声明一致）")
        return (f"⚠ 窗口客户区是 {self.shot_width}×{self.shot_height}，"
                f"但脚本里写的是 {self.game_width}×{self.game_height}——"
                f"坐标已按比例换算；如果窗口被缩放过，建议把游戏调到脚本声明的分辨率再拾取")

    def _preview_ratios(self, viewport):
        if viewport is not None and min(viewport.width(), viewport.height()) > 0:
            return self.game_width / viewport.width(), self.game_height / viewport.height()
        scale = self.shot_scale if self.shot_scale > 0 else 1.0
        return scale * self.game_width / self.shot_width, scale * self.game_height / self.shot_height

    def to_game(self, region_logical: QRect, viewport=None) -> list[int]:
        """把截图上的矩形换算成游戏坐标 ``[左, 上, 右, 下]``。

        ``QRect.right()`` / ``bottom()`` 是**含在内的**（``left+width-1``），
        而 ``flow.json`` 的 ``region`` 是 ``[左, 上, 右, 下]`` 四点边界。
        这里统一按「边界」语义输出（右 = left+width），再按**本次实际截到的
        客户区尺寸**缩放，并夹到画面内、保证 ``左<右``、``上<下``——
        否则引擎加载期会报错。

        ⚠ 传入的矩形是 **Qt 逻辑坐标**，先乘 ``shot_scale`` 变回截图像素，
        再按「游戏分辨率 / 截图尺寸」换算。少了这一步，系统缩放不是 100%
        时整块区域会整体偏掉（而且偏多少跟位置成正比）。
        """
        if self.shot_width <= 0 or self.shot_height <= 0:
            return [0, 0, 1, 1]
        sx, sy = self._preview_ratios(viewport)
        left = round(region_logical.left() * sx)
        top = round(region_logical.top() * sy)
        right = round((region_logical.left() + region_logical.width()) * sx)
        bottom = round((region_logical.top() + region_logical.height()) * sy)
        left = max(0, min(left, self.game_width - 1))
        top = max(0, min(top, self.game_height - 1))
        right = max(left + 1, min(right, self.game_width))
        bottom = max(top + 1, min(bottom, self.game_height))
        return [left, top, right, bottom]

    def to_game_point(self, point_logical: QPoint, viewport=None) -> tuple[int, int]:
        """把截图上的一个点换算成游戏坐标 ``(x, y)``。

        取点模式用：用户直接在图上点复选框，拿到的就是这个点在游戏里的位置。
        和 :meth:`to_game` 一样，先乘 ``shot_scale`` 把逻辑坐标换回截图像素。
        """
        if self.shot_width <= 0 or self.shot_height <= 0:
            return (0, 0)
        sx, sy = self._preview_ratios(viewport)
        x = round(point_logical.x() * sx)
        y = round(point_logical.y() * sy)
        x = max(0, min(x, self.game_width - 1))
        y = max(0, min(y, self.game_height - 1))
        return (x, y)


def find_game_window(title_hint: str = "", allow_launcher: bool = False,
                     expected_size: tuple[int, int] | None = None) -> int:
    """按标题关键字找游戏窗口，返回 HWND（找不到返回 0）。

    匹配顺序（前一个没命中才看下一个）：

    1. 标题**完全等于** ``title_hint``
    2. 标题**包含** ``title_hint``
    3. 启动器窗口（仅 ``allow_launcher=True`` 时）
    4. **客户区尺寸恰好等于** ``expected_size`` 的唯一窗口

    第 4 档是给"窗口标题和游戏名毫无关系"的情况兜底的：实测游戏叫
    「鹿鼎记怀旧」、窗口叫「鹿鼎记 · 自动上号截图」，按名字永远匹配不到，
    用户看到的就是"明明有窗口，就是不给框选"。尺寸对得上通常只有一个，
    有两个同尺寸的就放弃——猜错比找不到更糟。

    ``flow.json`` 里的坐标是**游戏客户区坐标**（exe 用 ClientToScreen 换算），
    所以拾取器必须知道是哪个窗口才能截对。

    ``allow_launcher``
    ------------------
    默认把启动器窗口（标题带「启动器 / launcher」）排除掉——截游戏画面时
    不想要启动器。但**手动框选识别**时要反过来：用户点「框选识别」很可能
    就是为了框启动器上的「开始游戏」，这时游戏本体压根还没启动。
    所以那个入口要传 ``allow_launcher=True``。
    """
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hint = (title_hint or "").strip().lower()
    exact: list[int] = []
    fuzzy: list[int] = []
    launcher_hits: list[int] = []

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
        is_launcher = any(word in low for word in ("launcher", "启动器"))
        # setup/install 这类永远跳过
        if any(word in low for word in ("setup", "install")):
            return True
        if is_launcher and not allow_launcher:
            return True
        if hint and low == hint:
            exact.append(hwnd)
        elif hint and hint in low:
            (launcher_hits if is_launcher else fuzzy).append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    # 1) 标题完全一致 → 2) 标题包含 → 3) 启动器窗口
    for pool in (exact, fuzzy, launcher_hits):
        if pool:
            return pool[0]

    # 4) 都匹配不上：退回"**恰好就是这个分辨率**的那个窗口"。
    #
    # 为什么需要这一档：游戏窗口的标题经常和游戏名毫无关系
    # （游戏叫「鹿鼎记怀旧」，窗口叫「鹿鼎记 · 自动上号截图」），
    # 按名字永远匹配不到。但脚本里写着分辨率，而用户拾取时多半就是
    # 在"脚本声明的那块画面"上点——尺寸对得上的窗口通常只有一个。
    #
    # 只认**唯一**的尺寸匹配；有两个同尺寸的窗口就放弃（猜错比找不到更糟）。
    if expected_size and expected_size[0] > 4 and expected_size[1] > 4:
        same: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def by_size(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            rect = wintypes.RECT()
            if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
                return True
            if (rect.right - rect.left, rect.bottom - rect.top) == expected_size:
                same.append(hwnd)
            return True

        try:
            user32.EnumWindows(by_size, 0)
        except OSError:
            return 0
        if len(same) == 1:
            return same[0]
    return 0


def visible_client_windows() -> list[tuple[int, str, int, int]]:
    """可选的顶层窗口，保留句柄以区分同名客户端。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    rows: list[tuple[int, str, int, int]] = []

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
        if not title:
            return True
        rect = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rect))
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if width < 64 or height < 64:
            return True          # 工具条/托盘图标之类，列出来只会干扰
        rows.append((hwnd, title, width, height))
        return True

    user32.EnumWindows(callback, 0)
    return sorted(rows, key=lambda r: -(r[2] * r[3]))


def describe_visible_windows(limit: int = 12) -> str:
    """返回适合在窗口选择提示中展示的标题和客户区尺寸。"""
    if sys.platform != "win32":
        return "（只有 Windows 支持自动列窗口）"
    try:
        rows = visible_client_windows()
    except OSError:
        return "（列举窗口失败）"
    if not rows:
        return "（一个可见窗口都没有？先把游戏窗口打开）"
    shown = rows[:max(1, limit)]
    lines = [f"   · {title}　{width}×{height}" for _, title, width, height in shown]
    if len(rows) > len(shown):
        lines.append(f"   …… 还有 {len(rows) - len(shown)} 个没列出来")
    return "\n".join(lines)


def window_client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """返回窗口客户区在屏幕上的位置与尺寸 ``(x, y, w, h)``。

    ⚠ **这里是物理像素**（BitBlt 抓的是物理像素），而 Qt 事件坐标是逻辑像素。
    两者只在 100% 缩放下相同；125%/150% 系统缩放下差 1.25/1.5 倍。
    拾取器构造时会把这段差距算进 ``Capture`` 的坐标换算里。
    """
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


def _looks_blank(bgra: bytes, stride: int = 400) -> bool:
    """这张 BGRA 图是不是"基本全黑"——失焦抓到的空帧就是这样。

    和 :func:`is_iconic` 互补：最小化时窗口尺寸会变成 0×0/1×1，一看就知道；
    但模拟器「失去焦点就最小化」是在失焦**瞬间**把画面收掉，
    ``GetClientRect`` 还报着正常尺寸，BitBlt 却抓到一帧黑的。
    纯尺寸检查放它过去，用户就拿到一张黑图去框。

    按**像素**抽样（``stride * 4`` 字节一取），不是按字节——
    按字节取会落到 G/B 通道上，判断就不准了。
    真画面里亮像素比例远高于 0.5%，纯黑帧几乎全是 0。
    """
    if not bgra or len(bgra) < 4:
        return True
    step = max(4, stride * 4)
    total = 0
    bright = 0
    for i in range(0, len(bgra) - 3, step):
        b, g, r = bgra[i], bgra[i + 1], bgra[i + 2]
        total += 1
        if b > 20 or g > 20 or r > 20:
            bright += 1
    if not total:
        return True
    return bright / total < 0.005


def is_iconic(hwnd: int) -> bool:
    """窗口是不是最小化了。

    最小化（或被藏到 -32000,-32000）时 ``GetClientRect`` 返回 0×0 或 1×1，
    BitBlt 抓出来是一张 **1×1 的黑图**。旧代码照单全收：用户看到一张黑屏、
    或者"图是歪的"，点下去自然全是错的。
    """
    if sys.platform != "win32" or not hwnd:
        return False
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    return bool(user32.IsIconic(hwnd))


def _hwnd_alive(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    import ctypes

    return bool(ctypes.WinDLL("user32", use_last_error=True).IsWindow(hwnd))


def _client_size(hwnd: int) -> tuple[int, int]:
    if sys.platform != "win32" or not hwnd:
        return (0, 0)
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    try:
        ctypes.WinDLL("user32", use_last_error=True).GetClientRect(hwnd, ctypes.byref(rect))
    except OSError:
        return (0, 0)
    return (max(0, rect.right - rect.left), max(0, rect.bottom - rect.top))


def _restored(hwnd: int, min_size: int = 16) -> bool:
    """窗口现在是不是**正常尺寸**（不是最小化的空壳）。"""
    if not _hwnd_alive(hwnd):
        return False
    width, height = _client_size(hwnd)
    return width >= min_size and height >= min_size


def _level_noactivate(hwnd: int) -> None:
    """第 1 级：显示但不激活。最温和，绝不抢焦点。"""
    import ctypes

    try:
        ctypes.WinDLL("user32", use_last_error=True).ShowWindow(hwnd, 4)   # SW_SHOWNOACTIVATE
    except OSError:
        pass


def _level_restore(hwnd: int) -> None:
    """第 2 级：SW_RESTORE。多数普通窗口认这条，也不强行抢焦点。"""
    import ctypes

    try:
        ctypes.WinDLL("user32", use_last_error=True).ShowWindow(hwnd, 9)   # SW_RESTORE
    except OSError:
        pass


def _level_sc_restore(hwnd: int) -> None:
    """第 3 级：把"还原"当菜单命令投递给窗口自己处理。

    为什么这条对游戏客户端有效（实测鹿鼎记）：它们有进程保护，
    ``ShowWindow`` 直接返回失败（``GetLastError`` = 5 拒绝访问）。
    ``PostMessage`` 是**投递消息**、由目标窗口自己处理，不受这个限制。
    代价是窗口可能被激活——所以放在第 3 级，前两级不行才用。
    """
    import ctypes

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW(hwnd, 0x0112, 0xF120, 0)      # WM_SYSCOMMAND, SC_RESTORE
    except OSError:
        pass


def _level_force_foreground(hwnd: int) -> None:
    """第 4 级：强行拉到前台再还原。

    最后一招，专门对付"不激活就不还原"的客户端（有些 DirectX 游戏
    在后台时拒绝恢复渲染，抓到的是黑帧）。**副作用明显**：会抢焦点，
    而"一失焦就最小化"的游戏会因此和拾取来回拉锯——所以只在前三级
    全失败时才用，且调用方要尽快把焦点还回去。
    """
    import ctypes

    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
    except OSError:
        pass


#: 还原窗口的分级策略：**从最温和往上试**，不预设哪个游戏吃哪套。
#:
#: 为什么不写死一种：不同客户端差别很大——
#: * 普通窗口（记事本、多数模拟器）第 1 级就够，也不需要焦点；
#: * 有进程保护的游戏（鹿鼎记）前两级返回"拒绝访问"，只认第 3 级的消息；
#: * 个别 DirectX 游戏在后台不渲染，必须真激活一次（第 4 级）。
#:
#: 每级都验证「客户区是不是真的恢复正常尺寸」再决定要不要继续，
#: 所以同一套代码能自动适配不同游戏，不用给每个游戏配开关。
RESTORE_LEVELS = (
    ("noactivate", _level_noactivate, 0.10),
    ("restore", _level_restore, 0.10),
    ("sc_restore", _level_sc_restore, 0.20),
    ("foreground", _level_force_foreground, 0.25),
)


def restore_window(hwnd: int, min_size: int = 16) -> str:
    """把最小化的窗口还原到**正常尺寸**，返回**实际用上的那一级**。

    按 :data:`RESTORE_LEVELS` 从温和到强硬逐级尝试，每级之后检查
    客户区是否真的恢复正常尺寸，恢复就立刻返回——**不会**为了保险
    把后面的招数也打一遍（那等于每次都抢一次焦点）。

    返回 ``"already_ok"`` / ``"noactivate"`` / ``"restore"`` /
    ``"sc_restore"`` / ``"foreground"`` / ``"failed"``，调用方可以据此
    判断这次是不是抢过焦点（抢过就要记得还回去）。
    """
    if sys.platform != "win32" or not hwnd or not _hwnd_alive(hwnd):
        return "failed"
    if _restored(hwnd, min_size):
        return "already_ok"
    for name, action, wait in RESTORE_LEVELS:
        try:
            action(hwnd)
        except OSError:
            continue
        time.sleep(wait)
        if _restored(hwnd, min_size):
            return name
    return "failed"


def grab_client_bytes(hwnd: int) -> tuple[bytes, int, int] | None:
    """用 Win32 BitBlt 把窗口客户区抓成原始 BGRA 字节。

    **为什么不用 QScreen.grabWindow**
    --------------------------------
    1. ``grabWindow`` 是 Qt GUI 调用，只能在主线程用；一旦它在某些独占全屏
       游戏上卡住，主线程连同界面一起冻死，连超时定时器都没机会触发。
    2. 纯 ctypes 的 BitBlt 可以在任意线程里跑，卡住了也只是那一个线程，
       主线程照样能超时回收界面。

    返回 ``(bgra_bytes, width, height)``；失败返回 None。
    **尺寸是物理像素**，和 Qt 的逻辑坐标不是一回事，调用方必须换算。
    """
    if sys.platform != "win32" or not hwnd:
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    width = max(1, rect.right - rect.left)
    height = max(1, rect.bottom - rect.top)
    if width * height <= 0:
        return None

    hdc_window = user32.GetDC(hwnd)
    if not hdc_window:
        return None
    hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
    bitmap = gdi32.CreateCompatibleBitmap(hdc_window, width, height)
    try:
        if not hdc_mem or not bitmap:
            return None
        gdi32.SelectObject(hdc_mem, bitmap)
        # SRCCOPY：直接位块传送，等同于屏幕上看到的内容
        gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_window, 0, 0, 0x00CC0020)
        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(header)
        header.biWidth = width
        header.biHeight = -height   # 负值 = 自上而下，和 QImage 行序一致
        header.biPlanes = 1
        header.biBitCount = 32
        header.biCompression = 0    # BI_RGB
        buffer = ctypes.create_string_buffer(width * height * 4)
        if not gdi32.GetDIBits(hdc_mem, bitmap, 0, height, buffer,
                               ctypes.byref(header), 0):
            return None
        return (buffer.raw, width, height)
    finally:
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_window)


def bytes_to_image(data: bytes, width: int, height: int) -> QImage:
    """把 :func:`grab_client_bytes` 的 BGRA 字节还原成 QImage。

    这一步**必须在主线程做**（QImage 构建本身不碰 GUI，但保持单线程习惯更稳）。
    必须 ``copy()``：QImage 只是包着 bytes 的视图，原 buffer 一释放就是野指针。
    """
    image = QImage(data, width, height, width * 4, QImage.Format_RGB32)
    return image.copy()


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

    hwnd = find_game_window(window_title,
                            expected_size=(int(game_width), int(game_height)))
    rect = window_client_rect(hwnd) if hwnd else None
    if rect is not None:
        x, y, width, height = rect
        # 最小化 / 被藏到屏幕外时 GetClientRect 是 0×0 或 1×1，
        # BitBlt 只会抓回一张 1×1 的黑图——用户以为在图上点，其实点了张黑图。
        # 先试着还原；还原不了就干脆不给图，让上层提示"把游戏窗口打开"。
        if width <= 4 or height <= 4 or is_iconic(hwnd):
            restore_window(hwnd)
            rect = window_client_rect(hwnd)
            if rect is None:
                return None
            x, y, width, height = rect
            if width <= 4 or height <= 4:
                return None
        # **尺寸以实际抓到的像素为准**：窗口可能刚被拖拽缩放，
        # GetClientRect 返回的值和实际像素可能差一帧。
        grabbed = grab_client_bytes(hwnd)
        if grabbed is not None and _looks_blank(grabbed[0]):
            # 抓到全黑：尺寸正常但内容是黑的。典型是"失焦就最小化"的游戏
            # 或后台不渲染的客户端——GetClientRect 还报正常尺寸，BitBlt
            # 却拿到一帧黑的，纯尺寸检查放它过去了。
            # 重置到**强一级**的还原方式（分级策略里 SC_RESTORE / 抢前台
            # 就是为这种窗口准备的），再抓一次；还是黑就返回 None，
            # 让上层提示用户把游戏窗口打开，而不是拿一张黑图让他框。
            level = restore_window(hwnd)
            if level == "failed":
                return None
            grabbed = grab_client_bytes(hwnd)
            if grabbed is None or _looks_blank(grabbed[0]):
                return None
        if grabbed is not None:
            data, shot_w, shot_h = grabbed
            return Capture(
                image=bytes_to_image(data, shot_w, shot_h),
                origin=QPoint(x, y),
                shot_width=shot_w,
                shot_height=shot_h,
                game_width=max(1, game_width),
                game_height=max(1, game_height),
                window_title=window_title,
                # 截图是物理像素，Qt 事件是逻辑像素：这里把比值记下来，
                # 换算时统一乘回去（100% 缩放下正好是 1.0，不影响老行为）。
                shot_scale=_shot_scale(screen, shot_w, width),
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
        window_title="",
    )


def _shot_scale(screen, shot_px: int, logical_px: int) -> float:
    """截图像素 / 逻辑像素 的比值。

    优先拿 Qt 给的设备像素比（``devicePixelRatio``）：它就是"一个逻辑点
    铺几个物理像素"。1.25/1.5/2.0 这类系统缩放直接体现在这里。

    再和实测比值比一下：``GetClientRect`` 给的宽度是**物理像素**，
    而 ``QDialog`` 收到的鼠标坐标是**逻辑像素**，两者之比就是真实倍率。
    实测更可靠（有些驱动/宿主的 DPR 报得不老实），所以只要实测值在
    合理范围内就用它，否则退回 DPR。
    """
    try:
        dpr = float(screen.devicePixelRatio()) if screen is not None else 1.0
    except (TypeError, ValueError):
        dpr = 1.0
    if dpr <= 0:
        dpr = 1.0
    if shot_px > 0 and logical_px > 0:
        ratio = shot_px / logical_px
        if 0.5 <= ratio <= 4.0:
            return ratio
    return dpr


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

    def __init__(self, capture: Capture, parent: QWidget | None = None,
                 point_mode: bool = False) -> None:
        super().__init__(parent)
        self.capture = capture
        #: 取点模式：单击一下就是结果（用于「相对位移」这种只需要一个坐标的场景）
        self.point_mode = point_mode
        self._start: QPoint | None = None
        self._current: QPoint | None = None
        self._result: list[int] | None = None
        #: 同一块框在**截图**上的坐标。框选识别拿它去裁原图，不能用换算后的。
        self._result_shot: list[int] | None = None
        #: 取点模式下单击得到的点（已换算成游戏坐标）
        self._point: tuple[int, int] | None = None
        #: _place_buttons 的重入保险，见该方法说明
        self._placing = False

        self.setWindowTitle("点一下目标位置（Esc 取消）" if point_mode
                            else "拖一个方框选出区域（Esc 取消）")
        # 置顶是必要的：拾取器要盖在游戏窗口上让你框选。
        # 但**只覆盖游戏客户区那一块**，不 showFullScreen()——铺满整屏
        # 会让用户分不清"我在框选"还是"软件卡了"，而且浪费一整个屏幕的后缓冲。
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        # 提示条不透明：半透明窗口在这种"全屏截图 + 实时拖框"的场景下
        # 会让 Windows 合成器每帧重做一次图层，实测容易在 qwindows.dll 里崩。
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WA_DeleteOnClose, False)

        self.hint = QLabel(self)
        self.hint.setObjectName("PickerHint")
        if point_mode:
            first = "点一下要点的位置（比如复选框），立刻确认"
        else:
            first = "拖一个方框框住目标区域，松手确认"
        self.hint.setText(
            f"{first}\n"
            f"Esc / 右键 取消　·　{self._cancel_text()}\n"
            f"{capture.describe_mismatch()}")
        # 用不透明背景色，而不是 rgba(...)：理由同上。
        self.hint.setStyleSheet(
            "background: #0C1018; color: #E8EEF9;"
            "padding: 8px 14px; font-size: 13px;")
        self.hint.adjustSize()
        # 宽度在这里一次定死：绝不能放到 resizeEvent 里去 setFixedWidth，
        # 那会 setFixedWidth → resizeEvent → setFixedWidth 递归崩掉。
        self.hint.setFixedWidth(min(self.hint.width(), max(240, capture.shot_width - 160)))

        # 醒目的「取消」按钮：光靠 Esc 不够，用户第一反应是找可点的东西。
        self.btn_cancel = QPushButton("取消 (Esc)", self)
        self.btn_cancel.setObjectName("Danger")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setFixedSize(112, 32)
        self.btn_cancel.setStyleSheet(
            "QPushButton{background:#EF4444;color:white;border:0;border-radius:6px;"
            "font-size:13px;font-weight:600;}"
            "QPushButton:hover{background:#F87171;}")
        self.btn_cancel.clicked.connect(self.reject)

        # 摆到游戏客户区的位置。pick_region 里也不能再 showFullScreen() 覆盖它。
        geo = capture.origin
        self.setGeometry(geo.x(), geo.y(), capture.shot_width, capture.shot_height)
        self._place_buttons()

    def _cancel_text(self) -> str:
        return "点右上角「取消」"

    def _place_buttons(self) -> None:
        """把提示条和取消按钮放到右上角，不压住要框的区域。

        **不能在 resizeEvent 里改控件尺寸**：``setFixedWidth`` 会反过来触发
        resize 事件，形成 setFixedWidth → resizeEvent → setFixedWidth 的递归。
        实测这条路会崩在 qwindows.dll 偏移 0x5c135（就是之前那处），
        所以这里只 ``move()``，尺寸在构造时一次定死。
        """
        if self._placing:          # 防重入保险
            return
        self._placing = True
        try:
            margin = 12
            btn = self.btn_cancel
            btn.move(max(margin, self.width() - btn.width() - margin), margin)
            self.hint.move(margin, margin)
        finally:
            self._placing = False

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_buttons()

    def closeEvent(self, event) -> None:  # noqa: N802
        """用户点 × 或 Alt+F4 关闭时当成取消，绝不能让调用方永远等下去。"""
        if self._result is None:
            self.reject()
        super().closeEvent(event)

    # --- 绘制 ---------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        """**只画，不动任何子控件**。

        把 ``hint.move()`` / ``raise_()`` 放进 paintEvent 会形成
        「重绘 → SetWindowPos → 触发重绘」的嵌套，Windows 平台上这种嵌套
        在 qwindows.dll 里表现为 0xc000041d（用户回调里抛异常）。提示条的
        位置是固定的左上角，构造时放好即可。
        """
        painter = QPainter(self)
        try:
            self._paint(painter)
        finally:
            # 无论如何都要 end()，否则 QPainter 析构时会在事件回调里
            # 冒出一个异常，同样会以崩溃的形式消失。
            painter.end()

    def _paint(self, painter: QPainter) -> None:
        target = QRectF(self.rect())
        image = self.capture.image
        if image is not None and not image.isNull():
            # 源矩形和目标矩形都用 QRectF：整数版 drawImage 在跨 DPI 缩放时
            # 走另一条快速路径，尺寸对不上时容易读到图外内存。
            painter.drawImage(target, image, QRectF(image.rect()))
        else:
            # 没有截图（测试/抓图失败）时画纯色，绝不能拿 None 去画
            painter.fillRect(target, QColor("#0C1018"))
        # 整体压暗，突出选区
        painter.fillRect(target, QColor(0, 0, 0, 90))
        if self.point_mode:
            self._paint_crosshair(painter)
            return
        if self._start is None or self._current is None:
            return
        rect = QRect(self._start, self._current).normalized()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        shown = self._to_image_rect(rect)
        if image is not None and not image.isNull():
            source = image.rect()
            if not source.contains(shown):
                # 拖到图外（窗口比屏幕大时可能发生）会读到图外内存 → 崩溃。
                # 这里只夹「显示」用的矩形；换算仍按用户实际拖的 rect。
                shown = shown.intersected(source)
                if shown.isEmpty():
                    return
            src = QRectF(shown)
            painter.drawImage(QRectF(rect), image, src)
        painter.setPen(QPen(QColor("#22D3EE"), 2))
        painter.drawRect(rect.adjusted(0, 0, -1, -1))
        self._draw_size(painter, rect)

    def _to_image_rect(self, rect: QRect) -> QRect:
        """Widget（逻辑/布局）坐标 → 截图像素坐标。

        放大预览时 widget 比截图大：``drawImage`` 把整张图铺满了整个 widget，
        所以"把框里的原图再亮着画一遍"用的源矩形必须按同一个比例映射回去。
        直接把 widget 坐标当图像坐标用，框里的高亮就会画到另一块上——
        用户看到的就是"选框周围发虚、不是我框的那块"。

        系统缩放（``DPR``）也吃在这一步里：widget 坐标本身就是设备无关的，
        而图像是物理像素。
        """
        image = self.capture.image
        if image is None or image.isNull():
            return rect
        kx = image.width() / max(1, self.width())
        ky = image.height() / max(1, self.height())
        left, top = round(rect.left() * kx), round(rect.top() * ky)
        right = round((rect.x() + rect.width()) * kx)
        bottom = round((rect.y() + rect.height()) * ky)
        return QRect(left, top, max(1, right - left), max(1, bottom - top))

    def _paint_crosshair(self, painter: QPainter) -> None:
        """取点模式：在鼠标位置画准星 + 实时坐标，让用户看清会点在哪。"""
        point = self._current
        if point is None:
            return
        x, y = point.x(), point.y()
        pen = QPen(QColor("#22D3EE"), 1)
        painter.setPen(pen)
        arm = 14
        painter.drawLine(max(0, x - arm), y, min(self.width(), x + arm), y)
        painter.drawLine(x, max(0, y - arm), x, min(self.height(), y + arm))
        painter.setPen(QPen(QColor("#22D3EE"), 2))
        painter.drawEllipse(QPoint(x, y), 4, 4)
        # 坐标读数
        gx, gy = self.capture.to_game_point(point, self.size())
        text = f"({gx}, {gy})"
        metrics = painter.fontMetrics()
        pad = 6
        box = QRect(x + 12, y + 12,
                    metrics.horizontalAdvance(text) + pad * 2, 20)
        # 别让读数跑出窗口
        if box.right() > self.width():
            box.moveLeft(x - box.width() - 12)
        if box.bottom() > self.height():
            box.moveTop(y - 32)
        painter.fillRect(box, QColor(12, 16, 24))
        painter.setPen(QColor("#22D3EE"))
        painter.drawText(box.adjusted(pad, 0, 0, 0), Qt.AlignVCenter, text)

    def point(self) -> tuple[int, int] | None:
        """取点模式下确认的点（游戏坐标）。"""
        return self._point

    def _draw_size(self, painter: QPainter, rect: QRect) -> None:
        game = self.capture.to_game(rect, self.size())
        text = f"{rect.width()}×{rect.height()}  →  {game[0]},{game[1]},{game[2]},{game[3]}"
        metrics = painter.fontMetrics()
        pad = 6
        width = metrics.horizontalAdvance(text) + pad * 2
        box = QRect(rect.left(), max(0, rect.top() - 24), width, 20)
        painter.fillRect(box, QColor(12, 16, 24))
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
        self._current = event.position().toPoint()
        self._dodge_cancel_button(self._current)
        self._dodge_hint(self._current)
        if self._start is not None:
            self.update()
        elif self.point_mode:
            # 取点模式下鼠标一动就要重画准星，否则看不到自己会点在哪
            self.update()

    def _dodge_cancel_button(self, cursor: QPoint) -> None:
        """「取消」按钮躲开鼠标，别挡住用户要拾取的东西。

        用户报过：游戏窗口右上角那个关闭叉被「取消 (Esc)」压住，点不到
        ——点下去命中的是取消按钮，不是游戏的叉。

        以前按钮固定在右上角，正好压在"窗口标题栏关闭按钮"那一带的
        游戏内容上。现在跟着鼠标走：鼠标靠近右上角就把它挪到左上或底部，
        鼠标离开再回右上角。

        **只 move() 不改尺寸**——setFixedWidth 在 resizeEvent 里会把
        Qt 递归崩掉，见 _place_buttons 的说明。
        """
        btn = getattr(self, "btn_cancel", None)
        if btn is None:
            return
        margin = 12
        right_x = max(margin, self.width() - btn.width() - margin)
        top = QRect(right_x, margin, btn.width(), btn.height())
        # 鼠标离按钮还远：放回右上角
        if not top.adjusted(-24, -24, 24, 24).contains(cursor):
            if btn.pos() != QPoint(right_x, margin):
                btn.move(right_x, margin)
            return
        # 鼠标进了右上角那一带：挪到**左下角**——对角最远，
        # 而不是右下角（右上和右下只差一条边，游戏右侧常是竖排菜单）。
        low_y = max(margin, self.height() - btn.height() - margin)
        btn.move(margin, low_y)

    def _dodge_hint(self, cursor: QPoint) -> None:
        """提示条也别挡着用户要点的东西——鼠标压上去就临时挪到底部。

        和取消按钮同一个道理：提示条固定在左上角，会盖住左上角的游戏内容
        （主菜单、返回按钮之类）。鼠标一进它那一带就挪开，离开再回去。
        """
        hint = getattr(self, "hint", None)
        if hint is None:
            return
        margin = 12
        home = QPoint(margin, margin)
        if not hint.geometry().adjusted(-8, -8, 8, 8).contains(cursor):
            if hint.pos() != home:
                hint.move(home)
            return
        low_y = max(margin, self.height() - hint.height() - margin)
        hint.move(margin, low_y)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton or self._start is None:
            return
        rect = QRect(self._start, event.position().toPoint()).normalized()
        if self.point_mode:
            # 取点模式：不管拖了多远，都按"单击的位置"算一个点。
            # 用松手位置（而不是按下位置）更符合直觉：用户会微调到最后才松手。
            point = self.capture.to_game_point(event.position().toPoint(), self.size())
            self._point = point
            self._start = None
            self._current = None
            self.accept()
            return
        if rect.width() < 8 or rect.height() < 8:
            # 太小当成误点，让用户重来
            self._start = None
            self._current = None
            self.update()
            return
        self._result = self.capture.to_game(rect, self.size())
        pixels = self._to_image_rect(rect.intersected(self.rect()))
        self._result_shot = [pixels.x(), pixels.y(),
                             pixels.x() + pixels.width(), pixels.y() + pixels.height()]
        self.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def region(self) -> list[int] | None:
        return self._result

    def region_shot(self) -> list[int] | None:
        """拖出来的框在**截图**上的坐标（不是换算后的游戏坐标）。

        框选识别要用这个：它拿同一张截图去裁剪，坐标必须是那张图的。
        用 ``to_game`` 的结果去裁原图，分辨率不一致时会裁到画面另一块。
        """
        return self._result_shot


def _alive(obj) -> bool:
    """这个 Qt 对象的 C++ 实例还在吗？

    崩溃教训：曾经在 finally 里遍历**拾取前抓到的父链快照**去调
    ``setEnabled()``，而拾取期间那些窗口可能已经被销毁。对已销毁的
    对象调 Qt 方法，底层拿到的是 NULL 的 ``this``，在
    ``qwindows.dll+0x5c135``（``mov rcx,[rbx+0x68]``）处访问冲突，
    整个进程当场消失——就是那个反复出现的崩溃。

    所以：动任何非当前作用域创建的 Qt 对象之前，先确认它是活的。
    """
    if obj is None:
        return False
    try:
        import shiboken6

        return shiboken6.isValid(obj)
    except Exception:  # noqa: BLE001 —— 没有 shiboken 时退回 RuntimeError 兜底
        try:
            obj.objectName()      # 已销毁会抛 RuntimeError
            return True
        except RuntimeError:
            return False


def game_window_image(parent, game):
    """Capture a chosen game window without closing the surrounding modal editors."""
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
    hint = game.window_hint()
    hwnd = find_game_window(hint)
    if not hwnd:
        own = {int(w.winId()) for w in QApplication.topLevelWidgets() if w.isVisible()}
        try:
            windows = [w for w in visible_client_windows() if w[0] not in own]
        except OSError:
            windows = []
        if not windows:
            QMessageBox.information(parent, "未找到游戏窗口", f"请打开「{game.name}」后再框选。")
            return
        choices = [f"{i}. {title}　{w} × {h}" for i, (_, title, w, h) in enumerate(windows, 1)]
        choice, ok = QInputDialog.getItem(parent, "选择游戏窗口", f"请选择当前显示「{game.name}」的窗口", choices, 0, False)
        if not ok:
            return
        hwnd, hint, _, _ = windows[choices.index(choice)]
    # 隐藏正在 exec() 的编辑器会结束编辑。仅在抓取期间让它和主窗口透明。
    windows = [parent]
    ancestor = parent.parentWidget()
    while ancestor:
        if ancestor.isWindow() and ancestor not in windows:
            windows.append(ancestor)
        ancestor = ancestor.parentWidget()
    modal = QApplication.activeModalWidget()
    if modal and modal not in windows:
        windows.append(modal)
    opacities = [w.windowOpacity() for w in windows]
    try:
        for w in windows:
            w.setWindowOpacity(0)
        capture = _capture_blocking(game.width, game.height, hint, 180, window_handle=hwnd)
    finally:
        for w, opacity in zip(windows, opacities):
            w.setWindowOpacity(opacity)
    if not capture or min(capture.shot_width, capture.shot_height) < 5:
        QMessageBox.information(parent, "未取得游戏画面", "请让游戏显示要识别的页面，再点「从游戏窗口框选」。")
        return
    image = capture.image
    return image, hint


def pick_region(game_width: int, game_height: int,
                hide_widget: QWidget | None = None,
                window_title: str = "",
                delay_ms: int = 320,
                point_mode: bool = False,
                allow_launcher: bool = False):
    """隐藏本窗口 → 截游戏窗口客户区 → 弹拾取器 → 返回游戏坐标。

    ``window_title`` 用来定位游戏窗口；找不到就退回截整个屏幕。

    这是同步阻塞调用（内部用事件循环等截图完成），调用方直接拿返回值即可。
    用户取消时返回 None。

    生命周期要点（曾经在这里崩过）：
    1. ``picker`` 的 parent 必须是 ``None``。挂到 ``hide_widget`` 名下的话，
       主窗口之后一销毁就会连带删掉一个已经退出模态的对话框；
    2. ``hide()`` 是异步的，必须等窗口真正不可见再截图，否则会把自己的
       界面截进去，或者截到一半窗口正在销毁；
    3. 无论如何都要把主窗口恢复可见，异常也不能吞掉这一步。
    """
    from PySide6.QtCore import QEventLoop

    app = QGuiApplication.instance()
    if app is None:
        return None

    # hide() 会让正在 exec() 的编辑器提前返回 Rejected。
    if isinstance(hide_widget, QDialog) and hide_widget.isModal():
        hide_widget = None
    was_visible = hide_widget.isVisible() if hide_widget is not None else False
    # 记下隐藏前的"启用"状态：模态对话框在 exec() 期间会把主窗口 disable 掉，
    # 如果拾取过程中发生异常/提前返回，主窗口会永远停在 disabled——
    # 表现就是"进程活着、界面点不动"。只记这个布尔值，**不要**在这里抓
    # 父链窗口的引用：拾取期间它们可能被销毁，之后再用就会在 qwindows.dll 里崩。
    was_enabled = hide_widget.isEnabled() if hide_widget is not None else True
    if hide_widget is not None:
        hide_widget.hide()
        # 把隐藏这一步真正处理掉，再等 buffered 重绘结束
        app.processEvents()

    picker: RegionPicker | None = None
    try:
        capture = _capture_blocking(game_width, game_height,
                                    window_title, max(0, delay_ms),
                                    allow_launcher=allow_launcher)
        if not isinstance(capture, Capture):
            return None

        # parent=None：见上面第 1 点
        picker = RegionPicker(capture, None, point_mode=point_mode)
        # 只做必要的窗口操作。原来在 exec() 之前还串了
        # show/raise_/activateWindow/setFocus 四个调用，而 exec() 自己
        # 就会把对话框显示出来——多余的窗口操作等于额外暴露在
        # "后端 QWindow 已失效" 的风险下（崩溃点 qwindows.dll+0x5c135
        # 就是拿到 NULL 的窗口对象）。几何在构造函数里已经设好。
        if not picker.exec():
            return None
        return picker.point() if point_mode else picker.region()
    finally:
        if picker is not None:
            picker.deleteLater()
        # 主窗口必须回来：否则用户看到的就是"点了一下软件没了"。
        # 带上 RuntimeError 保护——拾取期间主窗口可能已经被关掉
        # （C++ 对象已析构），这时再 show() 会抛 RuntimeError，
        # 若从 finally 里抛出去就会盖掉真正的返回值。
        if hide_widget is not None and was_visible:
            try:
                if _alive(hide_widget):
                    hide_widget.show()
                    if was_enabled and not hide_widget.isEnabled():
                        hide_widget.setEnabled(True)
            except RuntimeError:
                pass


class PickSnapshot:
    """框选结果：截图本体 + 框在截图上的坐标。

    框选识别必须拿**同一张图**去裁剪。事后再截一次游戏窗口不可靠——
    拾取器是置顶全屏窗口，它一关，studio 主窗口立刻恢复显示，
    这时 BitBlt 截到的可能是还没刷新或压着别的窗口的画面。

    ``shot_width`` / ``shot_height`` 是这张图**截到时的真实像素尺寸**。
    调用方拿它判断"这张图是不是废的"（0×0 / 1×1 的黑图、以及
    "窗口和脚本声明的分辨率不一样"），所以必须一起带回来——
    只有 image 的时候还得再量一次 ``image.width()``，容易漏。
    """

    __slots__ = ("image", "shot_region", "game_key", "shot_width", "shot_height",
                 "window_title")

    def __init__(self, image, shot_region, game_key="",
                 shot_width: int = 0, shot_height: int = 0,
                 window_title: str = "") -> None:
        self.image = image
        self.shot_region = shot_region
        self.game_key = game_key
        if shot_width <= 0 or shot_height <= 0:
            # 没给就自己量：宁可多算一次，也不能让调用方拿到 0
            shot_width = shot_width or (image.width() if image is not None else 0)
            shot_height = shot_height or (image.height() if image is not None else 0)
        self.shot_width = int(shot_width)
        self.shot_height = int(shot_height)
        self.window_title = window_title

    @property
    def is_usable(self) -> bool:
        """这张图能不能拿来框：没图、或者只剩 1×1（窗口最小化时的黑图）都不行。"""
        return (self.image is not None and not self.image.isNull()
                and self.shot_width > 4 and self.shot_height > 4)


def pick_region_at_window_size(game_width: int, game_height: int,
                               hide_widget: QWidget | None = None,
                               window_title: str = "",
                               delay_ms: int = 320,
                               point_mode: bool = False):
    """框选/取点，**按窗口真实尺寸**，返回 ``(结果, (真实宽, 真实高))``。

    用户的原则："拾取应该跟现有分辨率"。拾取是从真实窗口上取的，
    拿脚本里声明的分辨率去缩它，等于凭空改动用户框的位置。

    调用方拿真实尺寸去对齐 ``game.width/height``。
    """
    from PySide6.QtCore import QEventLoop

    app = QGuiApplication.instance()
    if app is None:
        return None, ()

    # hide() 会让正在 exec() 的编辑器提前返回 Rejected。
    if isinstance(hide_widget, QDialog) and hide_widget.isModal():
        hide_widget = None
    was_visible = hide_widget.isVisible() if hide_widget is not None else False
    was_enabled = hide_widget.isEnabled() if hide_widget is not None else True
    if hide_widget is not None:
        hide_widget.hide()
        app.processEvents()

    picker: RegionPicker | None = None
    try:
        capture = _capture_blocking(game_width, game_height, window_title,
                                    max(0, delay_ms))
        if not isinstance(capture, Capture):
            return None, ()
        size = (capture.shot_width, capture.shot_height)
        # 换算目标 = 截图实际尺寸 → 1:1，不做任何缩放
        capture.game_width = capture.shot_width
        capture.game_height = capture.shot_height
        picker = RegionPicker(capture, None, point_mode=point_mode)
        if not picker.exec():
            return None, size
        picked = picker.point() if point_mode else picker.region()
        return picked, size
    finally:
        if picker is not None:
            picker.deleteLater()
        if hide_widget is not None and was_visible:
            try:
                if _alive(hide_widget):
                    hide_widget.show()
                    if was_enabled and not hide_widget.isEnabled():
                        hide_widget.setEnabled(True)
            except RuntimeError:
                pass


def pick_region_with_image(game_width: int, game_height: int,
                           window_title: str = "",
                           delay_ms: int = 320,
                           allow_launcher: bool = False, *,
                           raise_on_error: bool = False) -> "PickSnapshot | None":
    """截图 → 框选 → 返回 ``(截图, 框在截图上的坐标)``，给 OCR 用。

    跟 :func:`pick_region` 走同一条流程，区别是保留截图本身，
    并把框换算成**截图坐标**（``region_shot``）而不是游戏坐标。
    用户取消返回 ``None``。
    """
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return None
    picker: RegionPicker | None = None
    try:
        options = {"allow_launcher": allow_launcher}
        if raise_on_error:
            options["raise_on_error"] = True
        capture = _capture_blocking(game_width, game_height, window_title,
                                    max(0, delay_ms),
                                    **options)
        if not isinstance(capture, Capture):
            if raise_on_error:
                raise CaptureError("没有获取到窗口画面，请还原目标窗口后重新拾取")
            return None
        picker = RegionPicker(capture, None)
        if not picker.exec():
            return None
        box = picker.region_shot()
        if box is None:
            return None
        return PickSnapshot(capture.image, box, window_title,
                            shot_width=capture.shot_width,
                            shot_height=capture.shot_height,
                            window_title=window_title)
    finally:
        if picker is not None:
            picker.deleteLater()


def pick_point(game_width: int, game_height: int,
               window_title: str = "",
               delay_ms: int = 320) -> tuple[int, int] | None:
    """截图 → 在图上**点一下** → 返回那一点的游戏坐标 ``(x, y)``。

    用于「相对位移」这种只需要一个点的场景：用户直接点复选框，
    再拿这个点和文字识别框中心做差，就是该填的 offset。
    """
    detail = pick_point_detail(game_width, game_height, window_title, delay_ms)
    return None if detail is None else detail[0]


def pick_point_detail(game_width: int, game_height: int,
                      window_title: str = "",
                      delay_ms: int = 320):
    """截图 → 在图上**点一下** → 返回 ``((x, y), (真实宽, 真实高))``。

    **按窗口真实尺寸取点，不做任何缩放**（用户："拾取应该跟现有分辨率"）。
    拾取是从真实窗口上取的，拿脚本里声明的分辨率去缩它，等于凭空改动了
    用户点的位置——看着拾取很准，跑起来却偏。

    返回的真实尺寸交给调用方，用来把 ``game.width/height`` 对齐到真实窗口。
    用户取消返回 ``None``。
    """
    picked = pick_point_with_capture(game_width, game_height, window_title, delay_ms)
    if picked is None:
        return None
    point, capture = picked
    return point, (capture.shot_width, capture.shot_height)


def pick_point_with_capture(game_width: int, game_height: int,
                            window_title: str = "", delay_ms: int = 320):
    """在同一帧上取点和识别文字，返回截图像素坐标。"""
    app = QGuiApplication.instance()
    if app is None:
        return None

    picker = None
    try:
        capture = _capture_blocking(game_width, game_height, window_title,
                                    max(0, delay_ms))
        if not isinstance(capture, Capture):
            return None
        # 关键：把换算目标设成**截图的实际尺寸**，等于 1:1 不缩放
        capture.game_width = capture.shot_width
        capture.game_height = capture.shot_height
        picker = RegionPicker(capture, None, point_mode=True)
        if not picker.exec():
            return None
        point = picker.point()
        if point is None:
            return None
        return point, capture
    finally:
        if picker is not None:
            picker.deleteLater()


def _capture_blocking(game_width: int, game_height: int,
                      window_title: str, delay_ms: int,
                      timeout_ms: int = 4000,
                      allow_launcher: bool = False, window_handle: int | None = None,
                      raise_on_error: bool = False) -> Capture | None:
    """在后台截取客户区，等待时让 Qt 继续处理定时器和绘制事件。"""
    import threading
    from PySide6.QtCore import QEventLoop

    state = {}

    def failed(message):
        if raise_on_error:
            raise CaptureError(message)
        return None

    if not isinstance(window_title, str):
        return failed("窗口标题参数无效，无法开始拾取")

    def worker() -> None:
        try:
            hwnd = window_handle
            if hwnd is None:
                hwnd = find_game_window(window_title, allow_launcher=allow_launcher,
                                        expected_size=(int(game_width), int(game_height)))
            elif is_iconic(hwnd) and restore_window(hwnd) == "failed":
                state["error"] = "目标窗口无法还原，请手动还原后再拾取"
                return
            if hwnd:
                state["data"] = grab_client_bytes(hwnd)
                if window_handle is not None and state["data"] and _looks_blank(state["data"][0]):
                    state["data"] = None
                state["origin"] = window_client_rect(hwnd)
            else:
                state["error"] = (f"没有找到「{window_title}」的可见窗口。"
                                  "请先打开目标启动器；标题不同时，在「游戏窗口标题」中选择对应窗口。")
        except Exception as exc:
            state["error"] = f"截取窗口失败：{exc}"

    loop = QEventLoop()
    deadline = QTimer()
    deadline.setSingleShot(True)
    deadline.timeout.connect(loop.quit)
    if delay_ms > 0:
        deadline.start(delay_ms)
        loop.exec(QEventLoop.ExcludeUserInputEvents)

    thread = threading.Thread(target=worker, daemon=True, name="studio-grab")
    thread.start()
    poll = QTimer()

    def finish_if_ready():
        if not thread.is_alive():
            loop.quit()

    poll.timeout.connect(finish_if_ready)
    if thread.is_alive():
        poll.start(16)
        deadline.start(max(1, timeout_ms))
        loop.exec(QEventLoop.ExcludeUserInputEvents)
        poll.stop()
    if thread.is_alive():
        return failed(f"等待窗口截图超过 {timeout_ms / 1000:g} 秒，请确认窗口没有卡住后重试")

    grabbed = state.get("data")
    if not isinstance(grabbed, tuple) or len(grabbed) != 3:
        return failed(state.get("error") or "无法读取窗口画面，请还原目标窗口后重新拾取")
    data, shot_w, shot_h = grabbed
    if min(shot_w, shot_h) <= 0 or len(data) < shot_w * shot_h * 4:
        return failed("截图尺寸无效，请还原目标窗口后重新拾取")
    # QImage 在主线程创建，且必须 copy() 脱离 bytes 缓冲
    origin = state.get("origin")
    return Capture(
        image=bytes_to_image(data, shot_w, shot_h),
        origin=QPoint(origin[0], origin[1]) if origin else QPoint(0, 0),
        shot_width=shot_w,
        shot_height=shot_h,
        game_width=max(1, game_width),
        game_height=max(1, game_height),
        window_title=window_title,
    )
