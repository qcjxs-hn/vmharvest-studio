"""从 studio.themes.app_icon() 生成 exe 用的 ``studio.ico``（多尺寸）。

PyInstaller 的 ``--icon`` 只认 .ico（Windows）。应用内的窗口图标一直是
themes.py 现画的矢量图标，这里把同一份画出来的图落成 ico，保证
「资源管理器里的 exe 图标」和「窗口左上角图标」是同一个。

ICO 容器手写：Pillow 的 ``save(format='ICO')`` 在部分版本上只保留第一个尺寸，
这里把每个尺寸先编成 PNG，再按 ICO 规范拼一张多尺寸图标（Vista+ 支持 PNG 载荷）。

用法::

    python packaging/make_icon.py
"""
from __future__ import annotations

import io
import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "packaging" / "studio.ico"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def build_ico(pngs: list[tuple[int, bytes]]) -> bytes:
    """按 ICO 规范拼多尺寸图标：6 字节头 + 每项 16 字节目录 + PNG 载荷。"""
    header = struct.pack("<HHH", 0, 1, len(pngs))
    directory = bytearray()
    payload = bytearray()
    offset = 6 + 16 * len(pngs)
    for size, data in pngs:
        directory += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,   # 256 在 ICO 里写 0
            size if size < 256 else 0,
            0,                            # 调色板数量
            0,                            # reserved
            1,                            # color planes
            32,                           # bits per pixel
            len(data),
            offset,
        )
        payload += data
        offset += len(data)
    return header + bytes(directory) + bytes(payload)


def main() -> int:
    # 生成 QPixmap 不需要真实窗口，offscreen 才能在没有桌面的构建机上跑通
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])  # noqa: F841

    from studio.themes import app_icon

    icon = app_icon(256)
    pngs: list[tuple[int, bytes]] = []
    for size in SIZES:
        pixmap = icon.pixmap(size, size)
        if pixmap.isNull():
            raise SystemExit(f"取不到 {size}x{size} 的图标")
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        pixmap.save(buffer, "PNG")
        pngs.append((size, bytes(buffer.data())))
        buffer.close()

    data = build_ico(pngs)
    OUT.write_bytes(data)
    print(f"已生成 {OUT}  ({len(data)} 字节, 尺寸={list(SIZES)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
