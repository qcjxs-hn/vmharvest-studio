"""入口：``python -m studio [工作区.json]``，也可被 PyInstaller 打包。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _setup_qt() -> None:
    """在创建 QApplication 之前设定高分屏策略。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")


def _install_excepthook(log_path: Path) -> None:
    """任何未捕获异常都写日志（带完整 traceback），不再静默消失。"""
    import traceback

    def hook(exc_type, exc_value, exc_tb):
        try:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write("\n===== 未捕获异常 =====\n")
                traceback.print_exception(exc_type, exc_value, exc_tb, file=handle)
        except OSError:
            pass
        # 窗口模式下也弹一次，让用户知道出了问题
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is not None:
                QMessageBox.critical(
                    None, "出现异常",
                    f"{exc_type.__name__}: {exc_value}\n\n详细堆栈已写入：\n{log_path}")
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = hook


def app_dir() -> Path:
    """程序所在目录：打包后是 exe 所在目录，源码运行时是项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def bundle_root() -> Path | None:
    """打包后随 exe 一起分发的只读资源目录（``_internal`` 或临时解包目录）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else None


def user_data_dir() -> Path:
    """可写目录：便携版用 exe 同级 ``data/``，否则用 ``%LOCALAPPDATA%``。

    便携版判定：exe 同级存在 ``portable.flag``、``data\\`` 目录，或者整个
    目录本身不可写（例如放在只读共享盘上）。
    """
    base = app_dir()
    marker = base / "portable.flag"
    data_dir = base / "data"
    if marker.exists() or data_dir.is_dir():
        return data_dir
    try:
        probe = base / f".write-probe-{os.getpid()}"
        probe.write_bytes(b"")
        probe.unlink()
        return data_dir
    except OSError:
        pass
    local = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(local) / "vmharvest-studio"


def bundled_example() -> Path | None:
    """打包时随程序分发的示例工作区（首次启动直接载入，用户不用先建文件）。"""
    root = bundle_root()
    if root is None:
        return None
    candidate = root / "example-workspace.json"
    return candidate if candidate.is_file() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="启动 VMHarvest Studio")
    parser.add_argument("workspace", nargs="?", type=Path, help="工作区 JSON")
    parser.add_argument("--resume-publish-target", metavar="ID",
                        help="最小化启动，并恢复该目标已有版本的静态发布服务")
    args = parser.parse_args(argv)
    # 打包成 --windowed exe 时没有控制台，任何启动期异常都会静默消失。
    # 这里兜底写一份日志到 exe 同级目录，方便排查。
    try:
        return _run(args)
    except BaseException:  # noqa: BLE001
        import traceback
        try:
            folder = Path(sys.executable).resolve().parent
            with open(folder / "studio-crash.log", "w", encoding="utf-8") as handle:
                handle.write(traceback.format_exc())
        except OSError:
            pass
        raise


def _install_translators(app) -> None:
    """加载 Qt 自带控件的中文翻译。

    不加载的后果（用户实测）：QInputDialog / QMessageBox / QFileDialog
    这些**不是我们写文案**的对话框，按钮全显示英文——确认是 ``Yes``、
    取消是 ``No``、保存是 ``Save``。这些字来自 Qt 的 ``qtbase_zh_CN.qm``，
    不在控件代码里，所以只改自己的 setText 永远改不到。

    翻译文件随 PySide6 一起装（``PySide6/translations``）；打包后由
    PyInstaller 的 ``--add-data`` 一并带进 ``_internal``。找不到就静默
    跳过——缺翻译只是按钮显示英文，不该让程序起不来。
    """
    from PySide6.QtCore import QLibraryInfo, QTranslator

    keep: list = []

    def load(name: str, *folders: str) -> bool:
        translator = QTranslator(app)
        for folder in folders:
            if folder and translator.load(name, folder):
                app.installTranslator(translator)
                keep.append(translator)
                return True
        return False

    candidates: list[str] = []
    # 打包后：中文翻译在 PyInstaller 解包目录 / exe 同级 translations
    root = bundle_root()
    if root is not None:
        candidates.append(str(root / "translations"))
        candidates.append(str(root / "PySide6" / "translations"))
    candidates.append(str(Path(sys.executable).resolve().parent / "translations"))
    # 源码运行：PySide6 自带的翻译目录
    candidates.append(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    try:
        import PySide6

        candidates.append(str(Path(PySide6.__file__).resolve().parent / "translations"))
    except Exception:  # noqa: BLE001
        pass

    # qtbase 是控件文案（按钮/标题），qt 是壳层，两个都要
    load("qtbase_zh_CN", *candidates)
    load("qt_zh_CN", *candidates)
    global _TRANSLATORS
    _TRANSLATORS = keep


#: 翻译器必须一直被引用：被 GC 回收后 Qt 那边就失效了
_TRANSLATORS: list = []


def _run(args: argparse.Namespace) -> int:
    _setup_qt()
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from .main_window import MainWindow
    from .themes import StudioStyle, app_icon

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("vmharvest-studio")
    app.setApplicationDisplayName("vmharvest-studio")
    app.setOrganizationName("vmharvest")
    app.setStyle(StudioStyle("Fusion"))
    # 必须先装翻译再建窗口：Qt 在控件创建时就把按钮文案翻好存进去，
    # 装晚了已创建的那批还是英文。
    _install_translators(app)
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(13)
    app.setFont(font)
    app.setWindowIcon(app_icon(256))

    # 未捕获异常写到运行目录，方便定位（窗口模式下也能找到）
    log_path = Path(__file__).resolve().parents[1] / "studio-error.log"
    if getattr(sys, "frozen", False):
        log_path = Path(sys.executable).resolve().parent / "studio-error.log"
    _install_excepthook(log_path)
    _install_faulthandler(log_path)
    _install_native_dumper(log_path)

    workspace = args.workspace or _default_workspace()
    if args.resume_publish_target:
        from .model import Workspace
        # 后台恢复必须使用已有工作区，提前报错以免错误路径触发示例工作区或弹窗。
        if not workspace or not workspace.is_file():
            raise ValueError("恢复发布服务需要已有工作区")
        saved = Workspace().load(workspace)
        if not any(t.id == args.resume_publish_target and t.enabled and t.kind in ("app", "desktop")
                   for t in saved.targets):
            raise ValueError("工作区中没有启用的对应发布目标")
    window = MainWindow(workspace)
    if args.resume_publish_target:
        from PySide6.QtCore import Qt
        page = window.publish_page
        page.select_target(args.resume_publish_target)
        ok, detail = page._ensure_server()
        if not ok:
            page.shutdown_servers()
            raise RuntimeError(f"无法恢复发布服务：{detail}")
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        window.showMinimized()
        if os.name == "nt":
            # Qt 首次无激活显示可覆盖其最小化请求。两项状态都交给 Win32。
            import ctypes
            from ctypes import wintypes

            show = ctypes.WinDLL("user32").ShowWindow
            show.argtypes = [wintypes.HWND, ctypes.c_int]
            show.restype = wintypes.BOOL
            show(int(window.winId()), 7)  # SW_SHOWMINNOACTIVE
    else:
        window.show()
        _bring_to_front(window)
    return app.exec()


def _install_faulthandler(log_path: Path) -> None:
    """让原生崩溃（0xc0000005 访问冲突这类）也能留下 Python 栈。

    ``sys.excepthook`` 只管 Python 异常。Qt 平台插件里的访问冲突会直接
    带走整个进程，什么都没留下——之前排查崩溃时日志一直是空的，就是
    因为这个。``faulthandler`` 会在崩溃瞬间把当前栈写出来。
    """
    import faulthandler

    try:
        handle = open(log_path, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=handle, all_threads=True)
        _HEARTBEAT_LOG = handle
        _start_heartbeat_watchdog(handle)
    except (OSError, RuntimeError):
        pass


def _start_heartbeat_watchdog(handle) -> None:
    """主线程心跳监控：一旦界面不再响应，立刻把所有线程的栈写进日志。

    为什么需要：崩溃是"界面先卡死，几十秒后才崩"，而且崩溃点在
    ``app.exec()`` 里，Python 层拿不到任何帧。等它崩了才知道就晚了。
    这里用一个后台守护线程盯着主线程的"心跳"——主线程每次事件循环转一圈
    都 +1，后台 3 秒没见到变化就判定卡住并 dump 全部线程栈。
    这样日志里能留下**卡住当时**的调用栈，而不是崩溃后的空壳。
    """
    import sys
    import threading
    import time
    import traceback

    state = {"beat": 0, "reported": False}

    def pump() -> None:
        # 由主线程定时器驱动：能跑到这里说明事件循环是通的
        state["beat"] += 1
        state["reported"] = False
        from PySide6.QtCore import QTimer
        QTimer.singleShot(1000, pump)

    def watchdog() -> None:
        last = -1
        stalled_since = None
        while True:
            time.sleep(1.0)
            beat = state["beat"]
            if beat == last:
                if stalled_since is None:
                    stalled_since = time.time()
                elif time.time() - stalled_since > 3 and not state["reported"]:
                    state["reported"] = True
                    try:
                        main_id = threading.main_thread().ident
                        handle.write(
                            f"\n===== 界面卡住（主线程 {int(time.time()-stalled_since)} 秒无心跳）"
                            f"  {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
                        frames = sys._current_frames()
                        # 主线程放最前面：卡住的现场在这里
                        order = [main_id] + [t for t in frames if t != main_id]
                        for tid in order:
                            frame = frames.get(tid)
                            if frame is None:
                                continue
                            tag = "  <<< 主线程（界面线程）" if tid == main_id else ""
                            handle.write(f"\n--- 线程 {tid}{tag} ---\n")
                            handle.write("".join(traceback.format_stack(frame)))
                        handle.flush()
                    except Exception:  # noqa: BLE001
                        pass
            else:
                last = beat
                stalled_since = None

    from PySide6.QtCore import QTimer
    QTimer.singleShot(1000, pump)
    threading.Thread(target=watchdog, daemon=True, name="studio-watchdog").start()


def _install_native_dumper(log_path: Path) -> None:
    """装原生崩溃现场记录器：把崩溃时的调用栈（模块+偏移）写进日志。

    faulthandler 只能给出 Python 帧，而这次崩溃发生在 ``app.exec()`` 里、
    栈上一个 Python 帧都没有。真正的现场在 ``qwindows.dll`` 内，只有
    走一遍原生栈才能看到是谁调到那里的。
    """
    try:
        from . import crashdump

        crashdump.install(str(log_path))
        # 默认不装轨迹：setprofile 会让每次函数调用都回调一次，界面会明显变卡。
        # 排查崩溃时设环境变量 STUDIO_TRACE=1 打开。
        import os

        if os.environ.get("STUDIO_TRACE") == "1":
            crashdump.install_trace(str(log_path))
    except Exception:  # noqa: BLE001 —— 记录器装不上也不能影响启动
        pass


def _bring_to_front(window) -> None:
    """把主窗口提到最前，别让启动它的控制台窗口压在上面。

    从终端跑 ``python run.py`` 时，控制台窗口会抢焦点并盖住 studio，
    用户看到的是一个黑框加 studio 在后面，很容易以为"卡住了"。
    这里主动把自己激活并置顶一拍再恢复，确保用户看到的是界面。
    """
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        window.raise_()
        window.activateWindow()
        app = QApplication.instance()
        if app is not None and hasattr(app, "setActiveWindow"):
            app.setActiveWindow(window)

        def reassert() -> None:
            # 一次性再顶一下：有些系统在窗口刚创建时会把焦点还给启动者
            try:
                window.raise_()
                window.activateWindow()
            except RuntimeError:
                pass

        QTimer.singleShot(120, reassert)
    except Exception:  # noqa: BLE001 —— 提不到前台也不能影响启动
        pass


def _default_workspace() -> Path | None:
    """没带参数时打开哪份工作区。

    优先级：可写目录里已有的 ``studio.json``（用户上次保存的）→ 随程序分发
    的示例工作区 → 空（完全用内置 demo_workspace）。
    """
    saved = user_data_dir() / "studio.json"
    if saved.is_file():
        return saved
    return bundled_example()


if __name__ == "__main__":
    raise SystemExit(main())
