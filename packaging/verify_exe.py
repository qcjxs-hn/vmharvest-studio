"""打包单文件 exe 并验证能启动。

``python packaging/build.py`` 的产物验证放在这里，方便在没有 PyInstaller 的
环境里单独跑。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    exe = ROOT / "dist" / "vmharvest-studio.exe"
    if not exe.exists():
        print(f"没有找到 {exe}，先运行 python packaging/build.py")
        return 1
    print(f"启动 {exe} ...")
    proc = subprocess.Popen([str(exe)])
    time.sleep(12)
    alive = proc.poll() is None
    print("进程存活:", alive)
    if alive:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return 0 if alive else 2


if __name__ == "__main__":
    raise SystemExit(main())
