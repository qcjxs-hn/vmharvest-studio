"""从独立工作区离屏验证普通采集版。可指定解压后的 exe。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    app = "vmharvest-studio-business"
    exe = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else ROOT / "dist" / app / (app + ".exe")
    if not exe.exists():
        print(f"没有找到 {exe}，先运行 python packaging/build.py")
        return 1
    try:
        status = subprocess.run([str(exe), "--check-bundle"], cwd=exe.parent, timeout=60).returncode
    except subprocess.TimeoutExpired:
        print("普通采集版离屏启动超时")
        return 2
    print(f"普通采集版离屏启动自检退出码 {status}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
