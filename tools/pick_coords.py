"""独立取坐标工具：截一张游戏画面存成图片，自己去图片上量坐标。

为什么单独做一个
----------------
studio 里的交互式拾取器反复触发 qwindows.dll 的崩溃，排查很久仍未根治。
这个工具**完全不碰 studio 的窗口**，只做一件事：

    找游戏窗口 → 截客户区 → 存成 PNG → 打开它

你在图片上看到目标按钮的位置，就是 flow.json 里要填的坐标
（图片左上角是 0,0，单位是游戏客户区像素）。

用法
----
    python tools/pick_coords.py 烽烟破晓
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def find_window(title_hint: str) -> tuple[int, str]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hint = (title_hint or "").strip().lower()
    best: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _l):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value.strip()
        low = title.lower()
        if any(w in low for w in ("launcher", "启动器", "setup", "install")):
            return True
        if hint and (low == hint or hint in low):
            r = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(r))
            if r.right > 0 and r.bottom > 0:
                best.append((hwnd, title))
        return True

    user32.EnumWindows(cb, 0)
    return best[0] if best else (0, "")


def grab_client(hwnd: int) -> tuple[bytes, int, int] | None:
    """Win32 BitBlt 抓客户区，返回 BGRA 字节。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class BIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w = max(1, rect.right - rect.left)
    h = max(1, rect.bottom - rect.top)
    hdc_win = user32.GetDC(hwnd)
    if not hdc_win:
        return None
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
    bmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
    try:
        gdi32.SelectObject(hdc_mem, bmp)
        gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_win, 0, 0, 0x00CC0020)
        bih = BIH()
        bih.biSize = ctypes.sizeof(bih)
        bih.biWidth = w
        bih.biHeight = -h
        bih.biPlanes = 1
        bih.biBitCount = 32
        bih.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        if not gdi32.GetDIBits(hdc_mem, bmp, 0, h, buf, ctypes.byref(bih), 0):
            return None
        return (buf.raw, w, h)
    finally:
        if bmp:
            gdi32.DeleteObject(bmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)


def save_png(data: bytes, w: int, h: int, out: Path) -> bool:
    """不依赖 Qt：用 Windows 的 WIC 编码成 PNG。"""
    try:
        from PIL import Image
    except ImportError:
        return False
    img = Image.frombuffer("RGBA", (w, h), data, "raw", "BGRA", 0, 1)
    img.convert("RGB").save(out, "PNG")
    return True


def main() -> int:
    hint = sys.argv[1] if len(sys.argv) > 1 else ""
    if not hint:
        print("用法: python tools/pick_coords.py <游戏窗口标题关键字>")
        print("例如: python tools/pick_coords.py 烽烟破晓")
        return 1

    hwnd, title = find_window(hint)
    if not hwnd:
        print(f"没找到标题含「{hint}」的可见窗口。")
        print("请把游戏窗口打开（不要最小化）后重试。")
        return 1
    print(f"找到窗口: {title!r}  hwnd={hwnd}")

    grabbed = grab_client(hwnd)
    if grabbed is None:
        print("截图失败（窗口可能最小化或被独占全屏占用）。")
        return 1
    data, w, h = grabbed
    print(f"客户区尺寸: {w} x {h}")

    out = ROOT / "exports" / "pick-shot.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not save_png(data, w, h, out):
        print("保存图片需要 Pillow（pip install pillow）。")
        return 1

    print(f"\n已保存: {out}")
    print(f"图片尺寸 {w}x{h}，左上角是 (0,0)，单位就是 flow.json 要填的像素。")
    print("在图片上量出目标区域，按 [左, 上, 右, 下] 填写，例如 300,200,1070,570")
    try:
        subprocess.Popen(["explorer", str(out)])
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
