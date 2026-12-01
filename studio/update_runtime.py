"""Windows 普通用户的并行版本目录和新旧进程启动交接。"""
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time

from . import __version__
from . import component_update as update


def state_root():
    import pywintypes
    import win32api
    import win32file
    import win32security as sec
    from win32com.shell import shell, shellcon

    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    sid = sec.ConvertSidToStringSid(sec.GetTokenInformation(token, 1)[0])
    integrity = int(sec.ConvertSidToStringSid(sec.GetTokenInformation(token, 25)[0]).split("-")[-1])
    if not 4096 <= integrity < 12288 or sec.GetTokenInformation(token, 20):
        raise ValueError("请用普通用户权限启动普通采集版 Studio 以应用个人软件更新")
    low = integrity < 8192
    local = Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_LocalAppDataLow if low else shellcon.FOLDERID_LocalAppData))
    for folder in [*reversed(local.parents), local]:
        update._ordinary(folder, directory=True)
    root = local / "VMHarvest-Studio-Business"
    if not os.path.lexists(root):
        descriptor = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"O:{sid}D:P(A;OICI;FA;;;{sid})(A;OICI;FA;;;SY)", 1)
        attrs = pywintypes.SECURITY_ATTRIBUTES()
        attrs.SECURITY_DESCRIPTOR = descriptor
        try:
            win32file.CreateDirectory(str(root), attrs)
        except pywintypes.error as exc:
            if exc.winerror != 183:
                raise
        else:
            label = "LW" if low else "ME"
            descriptor = sec.ConvertStringSecurityDescriptorToSecurityDescriptor(f"S:(ML;OICI;NW;;;{label})", 1)
            sec.SetNamedSecurityInfo(str(root), sec.SE_FILE_OBJECT, sec.LABEL_SECURITY_INFORMATION,
                                     None, None, None, descriptor.GetSecurityDescriptorSacl())
    update._ordinary(root, directory=True)
    descriptor = sec.GetNamedSecurityInfo(str(root), sec.SE_FILE_OBJECT,
        sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION | sec.LABEL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    sacl = descriptor.GetSecurityDescriptorSacl()
    if (sec.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner()) != sid
            or not descriptor.GetSecurityDescriptorControl()[0] & 0x1000 or acl is None or acl.GetAceCount() != 2
            or sacl is None or sacl.GetAceCount() != 1):
        raise ValueError("普通采集版数据目录的所有者或权限无效")
    allowed = set()
    for i in range(acl.GetAceCount()):
        (kind, flags), mask, who = acl.GetAce(i)
        if kind != 0 or flags != 3 or mask != 0x1f01ff:
            raise ValueError("普通采集版数据目录权限无效")
        allowed.add(sec.ConvertSidToStringSid(who))
    (kind, flags), mask, level = sacl.GetAce(0)
    if (allowed != {sid, "S-1-5-18"} or kind != 17 or flags != 3 or not mask & 1
            or sec.ConvertSidToStringSid(level) != ("S-1-16-4096" if low else "S-1-16-8192")):
        raise ValueError("普通采集版数据目录的安全级别无效")
    return root


def data_dir(root):
    path = root / "workspace"
    path.mkdir(exist_ok=True)
    update._ordinary(path, directory=True)
    return path


def _child_environment():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "PYTHON", "QT_", "QML"))
           and k.upper() not in {"__COMPAT_LAYER", "_MEIPASS2"}}
    import win32api
    env["PATH"] = os.pathsep.join([win32api.GetSystemDirectory(), win32api.GetWindowsDirectory()])
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _wait(proc, ticket, flag, timeout):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if proc.poll() is not None:
            raise ValueError("新版未能启动，已保留当前 Studio")
        if (ticket / flag).is_file():
            return
        time.sleep(0.1)
    raise TimeoutError("新版启动超时，已保留当前 Studio")


def switch(root, release, workspace, home=None):
    if update.installed_release(root, release.folder) != release:
        raise ValueError("安装清单与待启动版本不一致")
    exe = update._verify_install(root / release.folder, release)
    token = secrets.token_hex(20)
    ticket = root / ("start-" + token)
    ticket.mkdir()
    proc = None
    completed = False
    try:
        (ticket / "request").write_text(json.dumps([release.folder, str(workspace) if workspace else None,
                                                   str(home) if home else None]),
                                        encoding="utf-8")
        proc = subprocess.Popen([str(exe), "--business-update-start", token], cwd=exe.parent, env=_child_environment())
        _wait(proc, ticket, "ready", 60)
        (ticket / "proceed").touch(exist_ok=False)
        _wait(proc, ticket, "alive", 15)
        if proc.poll() is not None:
            raise ValueError("新版已退出")
        update.activate(root, release, lambda: (ticket / "commit").touch(exist_ok=False))
        completed = True
    finally:
        if not completed:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            shutil.rmtree(ticket, ignore_errors=True)


def receive(root, token):
    if not re.fullmatch(r"[0-9a-f]{40}", token):
        raise ValueError("无效的新版本启动请求")
    ticket = root / ("start-" + token)
    update._ordinary(ticket, directory=True)
    request = ticket / "request"
    update._ordinary(request)
    with request.open("rb") as source:
        folder, workspace, home = json.loads(source.read(16384))
    release = update.installed_release(root, folder)
    exe = root / folder / update.APP / (update.APP + ".exe")
    if not getattr(sys, "frozen", False) or exe != Path(sys.executable).resolve() or release.version != __version__:
        raise ValueError("新进程的软件身份或版本不匹配")
    return ticket, Path(workspace) if workspace else None, Path(home) if home else None


def wait_for_commit(window, ticket, show):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    (ticket / "ready").touch(exist_ok=False)
    until = time.monotonic() + 90
    timer = QTimer(window)

    def poll():
        if (ticket / "commit").is_file():
            timer.stop()
            show()
            shutil.rmtree(ticket, ignore_errors=True)
        elif (ticket / "proceed").is_file() and not (ticket / "alive").exists():
            (ticket / "alive").touch(exist_ok=False)
        elif not ticket.exists() or time.monotonic() >= until:
            timer.stop()
            QApplication.instance().quit()
    timer.timeout.connect(poll)
    timer.start(100)
