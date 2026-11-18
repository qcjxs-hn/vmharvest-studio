"""把内置示例工作区导出成 ``packaging/example-workspace.json``。

打包时这份文件随 exe 一起分发，第一次启动直接载入（不然打包版打开就是空窗口，
用户还得自己先「另存为」一份工作区）。内容来自 ``studio.model.demo_workspace()``，
和源码运行时的默认内容完全一致，不会两边漂移。

用法::

    python packaging/dump_example.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "packaging" / "example-workspace.json"


def main() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from studio.model import demo_workspace

    workspace = demo_workspace()
    text = json.dumps(workspace.as_dict(), ensure_ascii=False, indent=2)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"已生成 {OUT}  ({len(text)} 字符)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
