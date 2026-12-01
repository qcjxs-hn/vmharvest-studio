"""Windows 发布机私钥保管，仅供本地签名设置命令使用。"""

import os
import ctypes
from ctypes import wintypes
from pathlib import Path
import uuid
import winreg

import pywintypes
import win32api
import win32file
import win32security as security
from win32com.shell import shell, shellcon
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import publish
from .signing_setup import _directory, _ordinary


def _sid(value):
    return security.ConvertSidToStringSid(value)


def notify_environment_change():
    """通知 Explorer 为后续启动的程序刷新用户环境。"""
    send = ctypes.WinDLL("user32", use_last_error=True).SendMessageTimeoutW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    send.restype = wintypes.LPARAM
    result = ctypes.c_size_t()
    return bool(send(0xffff, 0x1a, 0, "Environment", 2, 1000, ctypes.byref(result)))


class UserKey:
    def __init__(self, root):
        token = security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
        self.owner = _sid(security.GetTokenInformation(token, 1)[0])
        integrity = _sid(security.GetTokenInformation(token, 25)[0])
        if int(integrity.split("-")[-1]) < 8192:
            raise ValueError("签名设置需要当前用户的中完整性进程")
        self.registry_setting = publish.user_signing_setting()
        inherited = os.environ.get(publish.SIGNING_KEY_ENV)
        if (inherited is not None and self.registry_setting is not None
                and Path(inherited) != Path(self.registry_setting)):
            raise ValueError("进程与当前用户已配置不同的签名私钥")
        self.configured = inherited if inherited is not None else self.registry_setting
        local = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0))
        self.private_dir = local / "VMHarvest-Studio-Signing"
        if self.configured is None:
            self.path = self.private_dir / "release-ed25519.pem"
        else:
            self.path = Path(self.configured)
        if (not self.path.is_absolute() or ".." in self.path.parts
                or self.path.resolve().is_relative_to(root.resolve())):
            raise ValueError("签名私钥必须在发布目录之外的本地绝对路径中")
        if self.path.drive.startswith("\\\\") or win32file.GetDriveType(self.path.anchor) != 3:
            raise ValueError("签名私钥目录必须位于本机固定磁盘")

    def _attributes(self, folder):
        flags = "OICI" if folder else ""
        sddl = f"O:{self.owner}D:P(A;{flags};FA;;;{self.owner})(A;{flags};FA;;;SY)"
        sa = pywintypes.SECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(sddl, 1)
        return sa

    def _set_medium(self, path, folder):
        flags = "OICI" if folder else ""
        sd = security.ConvertStringSecurityDescriptorToSecurityDescriptor(f"S:(ML;{flags};NWNR;;;ME)", 1)
        security.SetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT, security.LABEL_SECURITY_INFORMATION,
                                      None, None, None, sd.GetSecurityDescriptorSacl())

    def _verify_acl(self, path, sd, folder=False):
        dacl, sacl = sd.GetSecurityDescriptorDacl(), sd.GetSecurityDescriptorSacl()
        if (_sid(sd.GetSecurityDescriptorOwner()) != self.owner
                or not (sd.GetSecurityDescriptorControl()[0] & 0x1000)
                or dacl is None or dacl.GetAceCount() != 2):
            raise ValueError(f"私钥路径的所有者或受保护 ACL 不符合要求：{path}")
        allowed = set()
        for index in range(dacl.GetAceCount()):
            (kind, flags), mask, sid = dacl.GetAce(index)
            if kind != 0 or flags != (3 if folder else 0) or mask != 0x1f01ff:
                raise ValueError(f"私钥路径访问权限不符合要求：{path}")
            allowed.add(_sid(sid))
        if allowed != {self.owner, "S-1-5-18"}:
            raise ValueError(f"私钥路径仅允许当前用户和 SYSTEM 访问：{path}")
        if sacl is None or sacl.GetAceCount() != 1:
            raise ValueError(f"私钥路径缺少中完整性标签：{path}")
        (kind, flags), mask, sid = sacl.GetAce(0)
        if kind != 17 or flags != (3 if folder else 0) or mask & 3 != 3 or _sid(sid) != "S-1-16-8192":
            raise ValueError(f"私钥路径完整性标签不符合要求：{path}")

    @staticmethod
    def _security_info():
        return (security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION
                | security.LABEL_SECURITY_INFORMATION)

    def _verify_folder(self):
        folder = self.path.parent
        _directory(folder)
        sd = security.GetNamedSecurityInfo(str(folder), security.SE_FILE_OBJECT, self._security_info())
        self._verify_acl(folder, sd, folder=True)

    def load(self):
        if not os.path.lexists(self.path):
            if self.configured is not None:
                raise ValueError("已配置的签名密钥不存在，保留原配置")
            return None
        self._verify_folder()
        _ordinary(self.path)
        handle = win32file.CreateFile(str(self.path), win32file.GENERIC_READ, win32file.FILE_SHARE_READ,
                                      None, win32file.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
        try:
            sd = security.GetSecurityInfo(handle, security.SE_FILE_OBJECT, self._security_info())
            self._verify_acl(self.path, sd)
            info = win32file.GetFileInformationByHandle(handle)
            if info[0] & (0x400 | 0x10) or info[7] != 1 or not 0 < win32file.GetFileSize(handle) <= 16384:
                raise ValueError("签名私钥必须是独立的普通 PEM 文件")
            data = win32file.ReadFile(handle, win32file.GetFileSize(handle))[1]
        finally:
            handle.Close()
        key = serialization.load_pem_private_key(data, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("原签名私钥类型不是 Ed25519")
        return key

    def create(self):
        if self.configured is not None:
            raise ValueError("保留现有签名配置")
        _directory(self.private_dir.parent)
        if not os.path.lexists(self.private_dir):
            win32file.CreateDirectory(str(self.private_dir), self._attributes(folder=True))
            self._set_medium(self.private_dir, folder=True)
        self._verify_folder()
        key = Ed25519PrivateKey.generate()
        tmp = self.private_dir / (uuid.uuid4().hex + ".tmp")
        handle = win32file.CreateFile(str(tmp), win32file.GENERIC_WRITE, 0, self._attributes(folder=False),
                                      win32file.CREATE_NEW, win32file.FILE_ATTRIBUTE_NORMAL, None)
        try:
            try:
                # 文件创建时就带排他 DACL；写入敏感字节前单独设置并验证完整性标签。
                self._set_medium(tmp, folder=False)
                sd = security.GetNamedSecurityInfo(str(tmp), security.SE_FILE_OBJECT, self._security_info())
                self._verify_acl(tmp, sd)
                data = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption())
                win32file.WriteFile(handle, data)
                win32file.FlushFileBuffers(handle)
            finally:
                handle.Close()
            os.rename(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)
        return self.load()

    def persist(self):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as env:
            existing = publish.user_signing_setting()
            if existing is not None:
                if Path(existing) != self.path:
                    raise ValueError("当前用户已配置另一把密钥，保留原值")
            else:
                winreg.SetValueEx(env, publish.SIGNING_KEY_ENV, 0, winreg.REG_SZ, str(self.path))
                notify_environment_change()
