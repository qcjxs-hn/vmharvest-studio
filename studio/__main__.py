"""入口：``python -m studio [工作区.json]``，也可被 PyInstaller 打包。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_workspace_home = None
_dll_handles = []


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
    if _workspace_home is not None:
        return _workspace_home
    if os.name == "nt" and getattr(sys, "frozen", False):
        if (app_dir() / "portable.flag").is_file() or (app_dir() / "data").is_dir():
            home = app_dir() / "data"
            home.mkdir(exist_ok=True)
            return home
        from .update_runtime import data_dir, state_root
        return data_dir(state_root())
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
    return Path(local) / "VMHarvest-Studio-Business" / "workspace"


def bundled_example() -> Path | None:
    """打包时随程序分发的示例工作区（首次启动直接载入，用户不用先建文件）。"""
    root = bundle_root()
    if root is None:
        return None
    candidate = root / "example-workspace.json"
    return candidate if candidate.is_file() else None


def main(argv: list[str] | None = None) -> int:
    global _workspace_home
    args = list(sys.argv[1:] if argv is None else argv)
    # 打包成 --windowed exe 时没有控制台，任何启动期异常都会静默消失。
    # 这里兜底写一份日志到 exe 同级目录，方便排查。
    try:
        if os.name == "nt" and getattr(sys, "frozen", False):
            import ctypes
            if not ctypes.windll.kernel32.SetDefaultDllDirectories(0x1000):
                raise OSError("无法设置 Studio DLL 搜索路径")
            for directory in (bundle_root(), bundle_root() / "PySide6"):
                if directory.is_dir():
                    _dll_handles.append(os.add_dll_directory(str(directory)))
        from . import __version__, component_update, update_runtime
        if args == ["--check-bundle"]:
            import tempfile
            import shutil
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
            with tempfile.TemporaryDirectory(prefix="studio-business-check-") as tmp:
                _workspace_home = Path(tmp)
                example = bundled_example()
                if example is None:
                    raise RuntimeError("发行包缺少示例工作区")
                workspace = _workspace_home / "studio.json"
                shutil.copyfile(example, workspace)
                return _run([str(workspace)], check_bundle=True)
        ticket = None
        if args[:1] == ["--business-update-start"]:
            if len(args) != 2:
                raise ValueError("新版本启动参数无效")
            ticket, workspace, _workspace_home = update_runtime.receive(update_runtime.state_root(), args[1])
            args = [str(workspace)] if workspace else []
        elif getattr(sys, "frozen", False) and os.name == "nt":
            # 原来的 exe/快捷方式仍然有效。新版启动失败时直接打开原来的程序。
            try:
                root = update_runtime.state_root()
                active = component_update.active_release(root)
                if active and component_update.version_tuple(active.version) > component_update.version_tuple(__version__):
                    workspace = Path(args[0]).absolute() if args else _default_workspace()
                    update_runtime.switch(root, active, workspace, user_data_dir())
                    return 0
            except Exception:
                pass
        if getattr(sys, "frozen", False) and os.name == "nt":
            if args:
                args[0] = str(Path(args[0]).absolute())
            home = user_data_dir()
            home.mkdir(parents=True, exist_ok=True)
            os.chdir(home)
        return _run(args, ticket)
    except BaseException:  # noqa: BLE001
        import traceback
        try:
            folder = Path(sys.executable).resolve().parent
            with open(folder / "studio-crash.log", "w", encoding="utf-8") as handle:
                handle.write(traceback.format_exc())
        except OSError:
            pass
        raise


def _run(args: list[str], ticket=None, check_bundle=False) -> int:
    _setup_qt()
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from .main_window import MainWindow
    from .themes import app_icon

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("vmharvest-studio-business")
    app.setApplicationDisplayName("VMHarvest Studio 普通采集版")
    app.setOrganizationName("vmharvest")
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(13)
    app.setFont(font)
    app.setWindowIcon(app_icon(256))

    # 未捕获异常写到运行目录，方便定位（窗口模式下也能找到）
    log_path = Path(__file__).resolve().parents[1] / "studio-error.log"
    if getattr(sys, "frozen", False):
        log_path = Path(sys.executable).resolve().parent / "studio-error.log"
    if not check_bundle:
        _install_excepthook(log_path)
        _install_faulthandler(log_path)
        _install_native_dumper(log_path)

    workspace = Path(args[0]) if args else _default_workspace()
    if ticket is not None and workspace is not None:
        from .model import Workspace
        Workspace().load(workspace)
    window = MainWindow(workspace, probe_environment=ticket is None and not check_bundle)
    app.aboutToQuit.connect(window.overview.shutdown)
    app.aboutToQuit.connect(window.publish_page.shutdown)
    if check_bundle:
        from PySide6.QtCore import QTimer
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from . import component_update, update_ui
        import base64
        Ed25519PublicKey.from_public_bytes(base64.b64decode(component_update.PUBLIC_KEY))
        if not window.winId() or not window.btn_update or not update_ui.UpdateController:
            raise RuntimeError("普通采集版窗口初始化失败")
        QTimer.singleShot(0, app.quit)
        return app.exec()
    def show():
        if ticket is not None:
            window.overview.probes_enabled = True
            window.overview.probe_env()
        if os.name == "nt":
            from .update_ui import UpdateController
            window.software_updates = UpdateController(window)
        window.show()
        _bring_to_front(window)
        _install_modal_guard(window)
    if ticket is None:
        show()
    else:
        from .update_runtime import wait_for_commit
        # 创建原生窗口和布局，确认真正的 Qt 平台插件可用。
        window.winId()
        wait_for_commit(window, ticket, show)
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


def _install_modal_guard(window) -> None:
    """兜住嵌套模态留下的"主窗口被禁用"状态。

    Qt 用 ``EnableWindow(parent, FALSE)`` 实现模态。正常关闭时它会还原，
    但嵌套模态（主窗口 → 积木编辑 → 流程项参数 → 区域拾取器）里，中间层
    被 ``hide()`` 过再 ``show()`` 回来时，Qt 可能把"该不该还原"算错，
    主窗口就永远停在 disabled：进程活着、界面在、**点哪都没反应，
    连关闭按钮都点不动**。

    这里装一个**后台线程**守护：主窗口一被发现是 disabled、同时进程里
    已经没有可见的模态子窗口，就说明那个对话框早就关了，直接解锁。

    为什么不用 Qt 定时器：主线程卡在模态 ``exec()`` 里时，主线程上的
    QTimer 根本得不到执行机会（实测失效）。用后台线程 + 纯 Win32 调用，
    即使界面完全卡住也能操作窗口状态。
    """
    def check() -> None:
        # 注意：这个函数跑在**后台线程**里，不能用 Qt 定时器驱动。
        # 主线程一旦卡在模态 exec() 里，主线程上的 QTimer 完全没有机会
        # 触发——之前就是这么失效的。窗口状态用纯 Win32 查，解锁也用
        # Win32 做，全程不碰 Qt 对象，跨线程是安全的。
        try:
            if not main_hwnd:
                return
            if not user32.IsWindowVisible(main_hwnd):
                return
            if user32.IsWindowEnabled(main_hwnd):
                return
            # 主窗口被禁用时，检查进程里还有没有别的可见模态窗口
            if _has_visible_modal(window, main_hwnd):
                return
            user32.EnableWindow(main_hwnd, True)
            user32.SetForegroundWindow(main_hwnd)
            try:
                with open(guard_log, "a", encoding="utf-8") as handle:
                    handle.write("[守护] 检测到主窗口被禁用且无对话框，已自动解锁\n")
            except (OSError, TypeError):
                pass
        except Exception:  # noqa: BLE001
            pass

    import ctypes
    import threading
    import time
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # 主线程上先取好窗口句柄：winId() 会碰 Qt 内部，放到后台线程调不安全
    try:
        main_hwnd = int(window.winId())
    except Exception:  # noqa: BLE001
        return
    import pathlib as _pathlib

    guard_log = str(_pathlib.Path(__file__).resolve().parents[1] / "studio-error.log")

    def _has_visible_modal(main_window, main_hwnd: int) -> bool:
        """主窗口之外，还有没有可见且被启用的顶层窗口（=真的对话框开着）。"""
        result = {"found": False}

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _l):
            if hwnd == main_hwnd or result["found"]:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            my_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(main_hwnd, ctypes.byref(my_pid))
            if pid.value != my_pid.value:
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            # 输入法/输入法关联的窗口不算对话框
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            name = cls.value
            if any(tag in name for tag in ("SoPY", "IME", "MSCTF", "Sogou",
                                           "PopupDropShad", "_q_titlebar",
                                           "Observer")):
                return True
            result["found"] = True
            return True

        user32.EnumWindows(cb, 0)
        return result["found"]

    def loop() -> None:
        while True:
            time.sleep(1.5)
            check()

    threading.Thread(target=loop, daemon=True, name="studio-modal-guard").start()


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
    example = bundled_example()
    if not example:
        return None
    # 先复制示例到用户数据目录，后续保存不修改签名安装文件。
    import tempfile
    import shutil
    saved.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(dir=saved.parent)
    try:
        with os.fdopen(fd, "wb") as dest, example.open("rb") as src:
            shutil.copyfileobj(src, dest)
        if not saved.exists():
            try:
                os.rename(raw, saved)
            except FileExistsError:
                pass
    finally:
        Path(raw).unlink(missing_ok=True)
    return saved


if __name__ == "__main__":
    raise SystemExit(main())
