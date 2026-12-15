"""打包脚本：把 studio 打成 Windows exe。

用法::

    python packaging/build.py              # 目录版（默认，推荐）
    python packaging/build.py --onefile    # 单文件 exe
    python packaging/build.py --both       # 两种都打
    python packaging/build.py --no-clean   # 复用上次的 build 缓存，快很多

产物在 ``dist/``：

* 目录版 ``dist/vmharvest-studio/vmharvest-studio.exe``
* 单文件 ``dist/vmharvest-studio-<版本>-onefile.exe``
* 压缩包 ``dist/vmharvest-studio-<版本>-win64.zip``（目录版的 zip，给用户直接拷）

为什么默认 **目录版**：单文件（``--onefile``）每次启动都要把自身解压到
``%TEMP%\\_MEIxxxx``。一旦当前用户建不了临时目录、或策略禁止从 ``%TEMP%``
执行程序，就会直接弹「Could not create temporary directory!」并在任何
Python 代码运行之前退出。目录版没有这一步，双击就能开。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
BUILD = ROOT / "build"
PACKAGING = ROOT / "packaging"
ICON = PACKAGING / "studio.ico"
EXAMPLE = PACKAGING / "example-workspace.json"
APP_NAME = "vmharvest-studio"

ENTRY = """# -*- mode: python ; coding: utf-8 -*-
import traceback as _tb
try:
    from studio.__main__ import main
    main()
except BaseException:
    try:
        import pathlib, sys
        _p = pathlib.Path(sys.executable).resolve().parent / "entry-crash.log"
        _p.write_text(_tb.format_exc(), encoding="utf-8")
    except BaseException:
        pass
    raise
"""

HIDDEN = [
    "studio", "studio.__main__", "studio.main_window", "studio.model",
    "studio.publish", "studio.flowcanvas", "studio.dialogs", "studio.themes",
    "studio.widgets", "studio.toast", "studio.diagrams", "studio.server",
    "studio.page_overview", "studio.page_games", "studio.page_keys",
    "studio.page_flows", "studio.page_publish", "studio.page_settings",
    "studio.page_help", "studio.launchpage",
]

# 用不到的模块，去掉能省不少体积
EXCLUDES = [
    "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
    "PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.QtQuick", "PySide6.QtQuick3D",
    "PySide6.QtQml", "PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
    "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtPositioning",
    "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtTest", "PySide6.QtSql",
    "tkinter", "matplotlib", "scipy", "pandas", "pytest", "IPython", "torch", "tensorflow", "paddle", "paddleocr", "paddlex",
]

VERSION_INFO = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={vers},
    prodvers={vers},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        u'080404B0',
        [StringStruct(u'CompanyName', u'vmharvest'),
         StringStruct(u'FileDescription', u'vmharvest 脚本配置工具'),
         StringStruct(u'FileVersion', u'{version}'),
         StringStruct(u'InternalName', u'{name}'),
         StringStruct(u'LegalCopyright', u'vmharvest'),
         StringStruct(u'OriginalFilename', u'{name}.exe'),
         StringStruct(u'ProductName', u'vmharvest-studio'),
         StringStruct(u'ProductVersion', u'{version}')])
    ]),
    VarFileInfo([VarStruct(u'Translation', [2052, 1200])])
  ]
)
"""


def read_version() -> str:
    """从 ``studio/__init__.py`` 读 ``__version__``，不打两处版本号。"""
    for line in (ROOT / "studio" / "__init__.py").read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip('"\'')
    return "0.0.0"


def ensure_assets() -> None:
    """图标和示例工作区是打包输入，缺了就现补。"""
    if not ICON.exists():
        print("图标不存在，先生成 …")
        subprocess.run([sys.executable, str(PACKAGING / "make_icon.py")], cwd=str(ROOT), check=True)
    if not EXAMPLE.exists():
        print("示例工作区不存在，先生成 …")
        subprocess.run([sys.executable, str(PACKAGING / "dump_example.py")], cwd=str(ROOT), check=True)


def write_version_file(version: str) -> Path:
    parts = [int(p) for p in version.split(".") if p.isdigit()][:4]
    while len(parts) < 4:
        parts.append(0)
    path = BUILD / "version_info.txt"
    path.write_text(
        VERSION_INFO.format(vers=tuple(parts), version=version, name=APP_NAME),
        encoding="utf-8",
    )
    return path


def _qt_translations_dir() -> Path | None:
    """PySide6 自带的翻译目录。打包时必须带上 ``qtbase_zh_CN.qm``。"""
    try:
        import PySide6
    except ImportError:
        return None
    folder = Path(PySide6.__file__).resolve().parent / "translations"
    return folder if folder.is_dir() else None


def pyinstaller_command(onefile: bool, version_file: Path) -> list[str]:
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--onedir" if not onefile else "--onefile",
        "--windowed",
        "--name", APP_NAME,
        "--icon", str(ICON),
        "--version-file", str(version_file),
        "--distpath", str(DIST),
        "--workpath", str(BUILD / ("work-onefile" if onefile else "work-onedir")),
        "--specpath", str(BUILD),
        "--paths", str(ROOT),
        "--paths", str(ROOT.parent / "vmharvest"),
        "--hidden-import", "vmharvest.screen_query",
        "--collect-data", "pypinyin",
        "--collect-data", "rapidocr",
        "--collect-submodules", "rapidocr",
        "--collect-binaries", "onnxruntime",
        # 随程序分发的示例工作区（首次启动直接载入）
        "--add-data", f"{EXAMPLE}{os.pathsep}.",
        "--add-data", f"{ROOT / 'studio' / 'icons'}{os.pathsep}studio/icons",
    ]
    # Qt 控件的中文翻译（确定/取消/保存/是/否 都在 qtbase_zh_CN.qm 里）。
    # 不带的话打包后按钮又是英文——源码运行时能看到中文，exe 里反而没有，
    # 这种"只在发布版出现"的问题最容易被漏掉。
    translations = _qt_translations_dir()
    if translations is not None:
        args += ["--add-data", f"{translations}{os.pathsep}translations"]
    for module in HIDDEN:
        args += ["--hidden-import", module]
    for module in EXCLUDES:
        args += ["--exclude-module", module]
    args.append(str(BUILD / "entry.py"))
    return args


def build(onefile: bool, clean: bool) -> Path | None:
    version = read_version()
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "entry.py").write_text(ENTRY, encoding="utf-8")
    version_file = write_version_file(version)

    args = pyinstaller_command(onefile, version_file)
    if clean:
        # 必须插在 “-m PyInstaller” 之后，否则会被当成模块名
        args.insert(args.index("PyInstaller") + 1, "--clean")
    print("$", " ".join(args))
    started = time.time()
    done = subprocess.run(args, cwd=str(ROOT))
    elapsed = time.time() - started
    if done.returncode != 0:
        print(f"PyInstaller 失败，退出码 {done.returncode}")
        return None
    print(f"PyInstaller 完成，用时 {elapsed:.0f}s")

    if onefile:
        produced = DIST / f"{APP_NAME}.exe"
        target = DIST / f"{APP_NAME}-{version}-onefile.exe"
        if not produced.exists():
            return None
        if target.exists():
            target.unlink()
        produced.replace(target)
        print(f"\n单文件：{target}  ({target.stat().st_size / 1024 / 1024:.1f} MB)")
        return target

    folder = DIST / APP_NAME
    exe = folder / f"{APP_NAME}.exe"
    if not exe.exists():
        print("没找到产物 exe")
        return None
    size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    print(f"\n目录版：{exe}")
    print(f"        目录 {folder}，共 {size / 1024 / 1024:.1f} MB")
    return exe


def smoke_test(exe: Path, seconds: float = 12.0) -> bool:
    """启动一次，确认进程能活过启动期（Qt 窗口创建失败会立刻退出）。"""
    print(f"启动自检：{exe} …")
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent))
    deadline = time.time() + seconds
    while time.time() < deadline:
        if proc.poll() is not None:
            print(f"  ✗ 进程提前退出，退出码 {proc.returncode}")
            crash = exe.parent / "studio-crash.log"
            err = exe.parent / "studio-error.log"
            for path in (crash, err):
                if path.exists():
                    print(f"  --- {path.name} ---")
                    print(path.read_text(encoding="utf-8", errors="replace")[-4000:])
            return False
        time.sleep(0.5)
    print(f"  ✓ 进程存活 {seconds:.0f}s，窗口已创建")
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return True


def make_zip(version: str) -> Path:
    folder = DIST / APP_NAME
    target = DIST / f"{APP_NAME}-{version}-win64.zip"
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in [folder / f"{APP_NAME}.exe", *sorted((folder / "_internal").rglob("*"))]:
            if path.is_file():
                zf.write(path, Path(APP_NAME) / path.relative_to(folder))
    print(f"压缩包：{target}  ({target.stat().st_size / 1024 / 1024:.1f} MB)")
    return target


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("需要先安装 pyinstaller：python -m pip install pyinstaller")
        return 1

    wants_onefile = "--onefile" in sys.argv
    wants_both = "--both" in sys.argv
    clean = "--no-clean" not in sys.argv
    version = read_version()

    ensure_assets()

    made_dir = made_one = False
    if wants_onefile or wants_both:
        made_one = build(True, clean) is not None
    if not wants_onefile or wants_both:
        made_dir = build(False, clean) is not None

    ok = True
    if made_dir:
        exe = DIST / APP_NAME / f"{APP_NAME}.exe"
        ok = smoke_test(exe) and ok
        if ok:
            make_zip(version)
    if made_one:
        exe = DIST / f"{APP_NAME}-{version}-onefile.exe"
        ok = smoke_test(exe) and ok

    if not (made_dir or made_one):
        print("\n构建结束，但没有找到产物")
        return 1
    print("\n全部完成。" if ok else "\n产物已生成，但自检未通过，见上面的日志。")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
