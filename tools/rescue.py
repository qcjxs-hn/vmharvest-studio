"""救急：把卡住（点不动/关不掉）的 studio 窗口救回来，不用重启。

做三件事：
1. ``EnableWindow(hwnd, TRUE)``——解锁被模态对话框留在 disabled 的窗口；
2. 去掉 ``WS_EX_TOPMOST``——它可能被某个不可见的置顶窗口挡住；
3. ``SetForegroundWindow`` —— 提到最前。

另外会把现场状态打印出来（哪些窗口、是否 enabled），方便判断。
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004


def _exe_of(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return buf.value
    finally:
        kernel32.CloseHandle(h)


def find_studio_windows() -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _l):
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if "vmharvest-studio" not in title.lower():
            return True
        if "文件资源管理器" in title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if "python" not in _exe_of(pid.value).lower():
            return True
        found.append((hwnd, pid.value, title))
        return True

    user32.EnumWindows(cb, 0)
    return found


def main() -> int:
    wins = find_studio_windows()
    if not wins:
        print("没有找到 studio 窗口——它可能已经关闭了。")
        return 1

    print(f"找到 {len(wins)} 个 studio 窗口：")
    for hwnd, pid, title in wins:
        enabled = bool(user32.IsWindowEnabled(hwnd))
        visible = bool(user32.IsWindowVisible(hwnd))
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
        topmost = bool(exstyle & WS_EX_TOPMOST)
        print(f"  pid={pid} hwnd={hwnd} enabled={enabled} visible={visible} "
              f"置顶={topmost}")
        print(f"      {title[:60]}")

    print("\n开始救援...")
    fixed = 0
    for hwnd, pid, title in wins:
        if not user32.IsWindowEnabled(hwnd):
            if user32.EnableWindow(hwnd, True):
                print(f"  [已解锁] {title[:40]}")
                fixed += 1
            else:
                print(f"  [解锁失败] {title[:40]}")
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
        if exstyle & WS_EX_TOPMOST:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, exstyle & ~WS_EX_TOPMOST)
            print(f"  [已取消置顶] {title[:40]}")
            fixed += 1
        user32.ShowWindow(hwnd, 9)          # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        fixed += 1

    print(f"\n完成，共处理 {fixed} 项。")
    print("现在回到 studio 试试能不能点得动。")
    print("如果还是不行，说明卡在别处（比如某个模态循环），需要重启 studio。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
