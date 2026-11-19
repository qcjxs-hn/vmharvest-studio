"""在 studio 崩溃瞬间捕获完整原生调用栈（含 qwindows.dll 内的偏移）。

原理：用 AddVectoredExceptionHandler 拦 0xC0000005 / 0xC000041D，
在异常发生那一刻用 StackWalk 走一遍调用栈，把每个帧的模块+偏移写下来。
这样 0x5c135 到底是哪个函数、被谁调用，就全清楚了。
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

EXCEPTION_CONTINUE_SEARCH = 0
EXCEPTION_CONTINUE_EXECUTION = -1


class EXCEPTION_DEBUG_INFO(ctypes.Structure):
    _fields_ = [
        ("ExceptionRecord", ctypes.c_void_p),
        ("ExceptionAddress", ctypes.c_void_p),
    ]


class EXCEPTION_POINTERS(ctypes.Structure):
    _fields_ = [
        ("ExceptionRecord", ctypes.c_void_p),
        ("ContextRecord", ctypes.c_void_p),
    ]


# CONTEXT 结构（x64）
class CONTEXT(ctypes.Structure):
    _fields_ = [
        ("P1Home", ctypes.c_uint64), ("P2Home", ctypes.c_uint64),
        ("P3Home", ctypes.c_uint64), ("P4Home", ctypes.c_uint64),
        ("P5Home", ctypes.c_uint64), ("P6Home", ctypes.c_uint64),
        ("ContextFlags", wintypes.DWORD), ("MxCsr", wintypes.DWORD),
        ("SegCs", wintypes.WORD), ("SegDs", wintypes.WORD),
        ("SegEs", wintypes.WORD), ("SegFs", wintypes.WORD),
        ("SegGs", wintypes.WORD), ("SegSs", wintypes.WORD),
        ("EFlags", wintypes.DWORD),
        ("Dr0", ctypes.c_uint64), ("Dr1", ctypes.c_uint64),
        ("Dr2", ctypes.c_uint64), ("Dr3", ctypes.c_uint64),
        ("Dr6", ctypes.c_uint64), ("Dr7", ctypes.c_uint64),
        ("Rax", ctypes.c_uint64), ("Rcx", ctypes.c_uint64),
        ("Rdx", ctypes.c_uint64), ("Rbx", ctypes.c_uint64),
        ("Rsp", ctypes.c_uint64), ("Rbp", ctypes.c_uint64),
        ("Rsi", ctypes.c_uint64), ("Rdi", ctypes.c_uint64),
        ("R8", ctypes.c_uint64), ("R9", ctypes.c_uint64),
        ("R10", ctypes.c_uint64), ("R11", ctypes.c_uint64),
        ("R12", ctypes.c_uint64), ("R13", ctypes.c_uint64),
        ("R14", ctypes.c_uint64), ("R15", ctypes.c_uint64),
        ("Rip", ctypes.c_uint64),
        ("FltSave", ctypes.c_byte * 512),
        ("VectorRegister", ctypes.c_byte * 416),
        ("VectorControl", ctypes.c_uint64),
        ("DebugControl", ctypes.c_uint64),
        ("LastExceptionToRip", ctypes.c_uint64),
        ("LastExceptionFromRip", ctypes.c_uint64),
    ]


class STACKFRAME64(ctypes.Structure):
    _fields_ = [
        ("AddrPC_Offset", ctypes.c_uint64), ("AddrPC_Segment", wintypes.DWORD),
        ("AddrReturn_Offset", ctypes.c_uint64), ("AddrReturn_Segment", wintypes.DWORD),
        ("AddrFrame_Offset", ctypes.c_uint64), ("AddrFrame_Segment", wintypes.DWORD),
        ("AddrStack_Offset", ctypes.c_uint64), ("AddrStack_Segment", wintypes.DWORD),
        ("AddrBStore_Offset", ctypes.c_uint64), ("AddrBStore_Segment", wintypes.DWORD),
        ("FuncTableEntry", ctypes.c_void_p),
        ("Params", ctypes.c_uint64 * 4),
        ("Far", wintypes.BOOL),
        ("Virtual", wintypes.BOOL),
        ("Reserved", ctypes.c_uint64 * 3),
        ("KwFrameIndex", wintypes.DWORD),
    ]


class IMAGEHLP_MODULE64(ctypes.Structure):
    _fields_ = [
        ("SizeOfStruct", wintypes.DWORD),
        ("BaseOfImage", ctypes.c_uint64),
        ("ImageSize", wintypes.DWORD),
        ("TimeDateStamp", wintypes.DWORD),
        ("CheckSum", wintypes.DWORD),
        ("NumSyms", wintypes.DWORD),
        ("SymType", wintypes.DWORD),
        ("ModuleName", ctypes.c_char * 32),
        ("ImageName", ctypes.c_char * 256),
        ("LoadedImageName", ctypes.c_char * 256),
        ("LoadedPdbName", ctypes.c_char * 256),
        ("CVSig", wintypes.DWORD),
        ("CVData", ctypes.c_char * 780),
        ("PdbSig", wintypes.DWORD),
        ("PdbSig70", ctypes.c_byte * 16),
        ("PdbAge", wintypes.DWORD),
        ("PdbUnmatched", wintypes.BOOL),
        ("DbgUnmatched", wintypes.BOOL),
        ("LineUnmatched", wintypes.BOOL),
        ("WineUnmatched", wintypes.BOOL),
        ("LoadedUnmatched", wintypes.BOOL),
        ("Reserved", ctypes.c_uint64 * 2),
    ]


_MODULES: list[tuple[int, int, str]] = []

#: 最近执行的 Python 位置（环形缓冲）。崩溃时把这段写出来，
#: 就能知道"崩之前最后在跑什么"——比只看崩溃点更有用。
_TRAIL: list[str] = []
_TRAIL_MAX = 200


def install_trace(log_path: str, max_size: int = _TRAIL_MAX) -> None:
    """记录最近执行过的函数（按行号），供崩溃时回放。

    用 ``sys.setprofile``：开销比 settrace 低，且只在 call/return 时触发。
    记录内容控制得很短，避免把日志写爆。
    """
    import os

    def profiler(frame, event, arg):
        if event not in ("call", "return"):
            return
        trail = _TRAIL
        if len(trail) >= max_size:
            del trail[: max_size // 2]
        filename = frame.f_code.co_filename
        if "vmharvest-studio" not in filename:
            return
        trail.append(f"{'→' if event == 'call' else '←'} "
                     f"{os.path.basename(filename)}:{frame.f_lineno} "
                     f"{frame.f_code.co_name}")

    def flush_trail(write) -> None:
        if not _TRAIL:
            write("\n[没有轨迹记录]\n")
            return
        write("\n----- 崩溃前最后执行的 60 步 -----\n")
        for line in _TRAIL[-60:]:
            write(f"  {line}\n")
        write("----- 轨迹结束 -----\n")

    install.flush = flush_trail           # type: ignore[attr-defined]
    sys.setprofile(profiler)


def _collect_modules() -> None:
    """枚举进程内所有模块的基址和大小，用于把地址折算成 模块+偏移。"""
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    hproc = ctypes.c_void_p(kernel32.GetCurrentProcess())
    needed = wintypes.DWORD()
    # 先问大小；第一次调用通常返回失败并填好 needed
    psapi.EnumProcessModules(hproc, None, 0, ctypes.byref(needed))
    if not needed.value:
        # 备用：EnumProcessModulesEx 带 LIST_MODULES_ALL，64 位进程必须用它
        psapi.EnumProcessModulesEx.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
        psapi.EnumProcessModulesEx(hproc, None, 0, ctypes.byref(needed), 3)
    count = needed.value // ctypes.sizeof(ctypes.c_void_p)
    if count <= 0:
        return
    arr = (ctypes.c_void_p * count)()
    psapi.EnumProcessModulesEx.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    if not psapi.EnumProcessModulesEx(hproc, arr, needed.value,
                                      ctypes.byref(needed), 3):
        return

    class MODULEINFO(ctypes.Structure):
        _fields_ = [("lpBaseOfDll", ctypes.c_void_p),
                    ("SizeOfImage", wintypes.DWORD),
                    ("EntryPoint", ctypes.c_void_p)]

    for i in range(count):
        hmod = arr[i]
        if not hmod:
            continue
        info = MODULEINFO()
        if not psapi.GetModuleInformation(hproc, ctypes.c_void_p(hmod),
                                          ctypes.byref(info), ctypes.sizeof(info)):
            continue
        buf = ctypes.create_unicode_buffer(1024)
        kernel32.GetModuleFileNameW(ctypes.c_void_p(hmod), buf, 1024)
        _MODULES.append((info.lpBaseOfDll or 0, info.SizeOfImage, buf.value))


def _describe(addr: int) -> str:
    for base, size, path in _MODULES:
        if base <= addr < base + size:
            name = path.rsplit("\\", 1)[-1]
            return f"{name}+0x{addr - base:x}"
    return f"0x{addr:x}"


def install(log_path: str) -> None:
    """装上崩溃现场记录器。"""
    _collect_modules()
    handle = open(log_path, "a", encoding="utf-8", buffering=1)
    dbghelp = ctypes.WinDLL("dbghelp", use_last_error=True)
    dbghelp.StackWalk64.restype = wintypes.BOOL
    dbghelp.StackWalk64.argtypes = [
        wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(STACKFRAME64), ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    hproc = ctypes.c_void_p(kernel32.GetCurrentProcess())
    # StackWalk64 依赖符号处理器初始化，否则第一次调用就失败
    try:
        dbghelp.SymSetOptions(0x00000004 | 0x00000200)  # UNDNAME | LOAD_LINES
        dbghelp.SymInitialize.argtypes = [ctypes.c_void_p, ctypes.c_char_p, wintypes.BOOL]
        dbghelp.SymInitialize(hproc, None, False)
    except Exception:  # noqa: BLE001
        pass
    from threading import Lock
    lock = Lock()
    write = handle.write

    CODES = {0xC0000005: "ACCESS_VIOLATION", 0xC000041D: "FATAL_USER_CALLBACK_EXCEPTION",
             0xC0000409: "STACK_BUFFER_OVERRUN/FAIL_FAST",
             0x80000003: "BREAKPOINT"}

    #: 只关心这几类真会带走进程的异常。其余（0x40010006 = 调试打印，
    #: 0x4001000A = 控制台事件…）都是正常通知，记下来只会淹没真现场。
    FATAL_CODES = set(CODES)

    def walker(exception_pointers):
        try:
            base = int(exception_pointers)
            rec = ctypes.c_void_p.from_address(base).value
            code = ctypes.c_uint32.from_address(rec).value
            if code not in FATAL_CODES:
                return EXCEPTION_CONTINUE_SEARCH
            ctx = ctypes.c_void_p.from_address(base + ctypes.sizeof(ctypes.c_void_p)).value
            addr = ctypes.c_uint64.from_address(rec + 8).value
            context = CONTEXT.from_address(ctx)
            with lock:
                write(f"\n===== 原生崩溃 {CODES.get(code, hex(code))} "
                      f"@ {_describe(addr)} ({hex(addr)}) =====\n")
                # 地址是 0 时也留下线索：当前 Rip/Rsp/Rbp 在哪，
                # 以及出错指令的字节（能看出是读还是写、偏移多少）
                write(f"  Rip={_describe(context.Rip)}  Rsp={hex(context.Rsp)}  "
                      f"Rbp={hex(context.Rbp)}\n")
                # 崩溃指令是 mov rcx,[rbx+0x68]，所以 rbx / rcx / rdi 的值
                # 直接告诉我们"是哪个参数变成了 NULL"
                write(f"  Rbx={hex(context.Rbx)}  Rcx={hex(context.Rcx)}  "
                      f"Rdx={hex(context.Rdx)}  Rdi={hex(context.Rdi)}  "
                      f"Rsi={hex(context.Rsi)}\n")
                write(f"  R8={hex(context.R8)}  R9={hex(context.R9)}  "
                      f"Rax={hex(context.Rax)}  R12={hex(context.R12)}  "
                      f"R13={hex(context.R13)}  R14={hex(context.R14)}  "
                      f"R15={hex(context.R15)}\n")
                try:
                    if context.Rip:
                        code_bytes = ctypes.string_at(context.Rip, 16)
                        write(f"  指令字节: {code_bytes.hex()}\n")
                except Exception:  # noqa: BLE001
                    pass
                flush = getattr(install, "flush", None)
                if callable(flush):
                    flush(write)
                frame = STACKFRAME64()
                frame.AddrPC_Offset = context.Rip
                frame.AddrFrame_Offset = context.Rbp
                frame.AddrStack_Offset = context.Rsp
                frame.KwFrameIndex = 0
                # StackWalk64 需要可写的 context 指针
                ctx_ptr = ctypes.c_void_p(ctx)
                depth = 0
                stuck = 0
                last_pc = 0
                import time as _t
                deadline = _t.time() + 2.0        # 最多走 2 秒，绝不挂死
                while depth < 60:
                    if _t.time() > deadline:
                        write("  ... (栈回溯超时，已截断)\n")
                        break
                    if not frame.AddrStack_Offset:
                        break
                    ok = dbghelp.StackWalk64(
                        0x8664, hproc, None, ctypes.byref(frame), ctx_ptr,
                        None, None, None, None)
                    if not ok:
                        break
                    pc = frame.AddrPC_Offset
                    if pc == last_pc:
                        stuck += 1
                        if stuck > 2:       # 同一个地址反复出现 = 卡住了
                            write("  ... (栈回溯原地打转，已截断)\n")
                            break
                    else:
                        stuck = 0
                        last_pc = pc
                    write(f"  #{depth:02d} {_describe(pc)}\n")
                    if not pc:
                        break
                    depth += 1
                write("===== 栈结束 =====\n")
        except Exception as exc:  # noqa: BLE001
            try:
                with lock:
                    write(f"\n[crash handler 自身出错] {exc!r}\n")
            except Exception:
                pass
        return EXCEPTION_CONTINUE_SEARCH

    handler_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
    cb = handler_type(walker)
    kernel32.AddVectoredExceptionHandler(0, cb)
    install._cb = cb   # 保持引用，别被回收
    write(f"[崩溃现场记录器已安装，已登记 {len(_MODULES)} 个模块]\n")


if __name__ == "__main__":
    install("_t/native_crash.log")
    print("测试：故意制造访问冲突", flush=True)
    fn = ctypes.CFUNCTYPE(None)(0)
    fn()
