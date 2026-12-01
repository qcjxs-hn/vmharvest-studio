"""Studio 的签名软件更新。所有 URL 都由固定组件协议生成。"""
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .publish import write_atomic


DEFAULT_SERVER = "http://127.0.0.1:19011"
PUBLIC_KEY = "NhfgCVpQR4pRAEAD702MkpQ5L++Wx0sUkkRImirWKFk="
APP = "vmharvest-studio-business"
COMPONENT = "business-studio"
ARCHIVE_LIMIT = 512 * 1024**2
EXTRACT_LIMIT = 1200 * 1024**2
CHUNK = 1024 * 1024


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}", value):
        raise ValueError("Studio 版本号无效")
    return tuple(int(part) for part in value.split("."))


def _part(name):
    if (not isinstance(name, str) or not name or len(name) > 200 or name.startswith(".")
            or name.endswith((" ", ".")) or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
            or PureWindowsPath(name).is_reserved()):
        raise ValueError("更新包内含无效文件名")
    return name


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("组件清单有重复字段")
    return result


@dataclass(frozen=True)
class Release:
    version: str
    artifact: str
    size: int
    digest: str
    body: bytes
    signature: bytes

    @property
    def folder(self):
        return f"{self.version}-{self.digest}"


def verified_manifest(body, signature, expected_version=None):
    if len(body) > 65536 or len(signature) != 64:
        raise ValueError("组件清单或签名长度无效")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC_KEY, validate=True)).verify(signature, body)
    record = json.loads(body, object_pairs_hook=_unique)
    if (not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != 1
            or record.get("component") != COMPONENT):
        raise ValueError("不是 Studio 软件发布清单")
    version = record.get("version")
    version_tuple(version)
    if expected_version is not None and version != expected_version:
        raise ValueError("固定版本与清单不一致")
    name = _part(record.get("artifact"))
    size = record.get("size")
    digest = record.get("sha256")
    if (name != f"{APP}-{version}-win64.zip" or type(size) is not int or not 0 < size <= ARCHIVE_LIMIT
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("Studio 包文件名、大小或摘要无效")
    return Release(version, name, size, digest, body, signature)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("组件服务不允许重定向")


def endpoint(base=None):
    base = DEFAULT_SERVER if base is None else base
    parts = urlsplit(base)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ValueError("版本服务地址无效")
    return base.rstrip("/") + "/components/" + COMPONENT + "/"


def _small(opener, url, limit):
    with opener.open(url, timeout=5) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("更新数据超过长度限制")
    return data


def check(current, base=None):
    prefix = endpoint(base)
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    latest = _small(opener, prefix + "latest.json", 65536)
    candidate = json.loads(latest, object_pairs_hook=_unique)
    version = candidate.get("version") if isinstance(candidate, dict) else None
    version_tuple(version)
    prefix += version + "/"
    body = _small(opener, prefix + "manifest.json", 65536)
    signature = _small(opener, prefix + "manifest.json.sig", 64)
    if body != latest:
        raise ValueError("版本索引与固定清单不一致")
    release = verified_manifest(body, signature, version)
    return release if version_tuple(release.version) > version_tuple(current) else None


def _zip_files(archive):
    records = archive.infolist()
    if not 2 <= len(records) <= 14000 or sum(r.file_size for r in records) > EXTRACT_LIMIT:
        raise ValueError("发行 ZIP 项数或解压大小超出限制")
    members = {}
    names = set()
    for record in records:
        if record.orig_filename != record.filename or record.flag_bits & 1:
            raise ValueError("无效的发行 ZIP 项")
        parts = record.filename.rstrip("/").split("/")
        if parts[0] != APP or len(parts) < 2 or any(_part(part) != part for part in parts):
            raise ValueError("发行 ZIP 路径不合法")
        rel = "/".join(parts[1:])
        if rel != APP + ".exe" and parts[1] != "_internal":
            raise ValueError("发行 ZIP 顶层布局无效")
        kind = stat.S_IFMT(record.external_attr >> 16)
        if kind not in (0, stat.S_IFDIR if record.is_dir() else stat.S_IFREG) or record.external_attr & 0x400:
            raise ValueError("发行 ZIP 不允许链接或特殊文件")
        folded = rel.casefold()
        if folded in names:
            raise ValueError("发行 ZIP 路径重复")
        names.add(folded)
        if not record.is_dir():
            members[rel] = record
    if APP + ".exe" not in members or not any(n.startswith("_internal/") for n in members):
        raise ValueError("发行 ZIP 缺少启动程序或随附依赖")
    return members


def _ordinary(path, directory=False):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
        raise ValueError("安装目录包含非普通文件或重解析点")


def _copy_verified(source, output, release):
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(min(CHUNK, release.size - size + 1)):
        size += len(chunk)
        if size > release.size:
            raise ValueError("发行包超过签名大小")
        digest.update(chunk)
        if output is not None:
            output.write(chunk)
    if size != release.size or digest.hexdigest() != release.digest:
        raise ValueError("发行包长度或 SHA-256 与签名不一致")


def _verify_install(folder, release):
    _ordinary(folder, directory=True)
    app = folder / APP
    _ordinary(app, directory=True)
    archive_path = folder / "package.zip"
    _ordinary(archive_path)
    with archive_path.open("rb") as raw:
        _copy_verified(raw, None, release)
        raw.seek(0)
        with zipfile.ZipFile(raw) as archive:
            members = _zip_files(archive)
            allowed_dirs = {str(p).replace(os.sep, "/") for name in members for p in Path(name).parents}
            found = set()
            for directory, dirs, files in os.walk(app):
                for name in dirs:
                    child = Path(directory) / name
                    _ordinary(child, directory=True)
                    if child.relative_to(app).as_posix() not in allowed_dirs:
                        raise ValueError("安装版本有未签名的子目录")
                for name in files:
                    path = Path(directory) / name
                    _ordinary(path)
                    rel = path.relative_to(app).as_posix()
                    if rel in ("studio-error.log", "studio-crash.log", "entry-crash.log", "_internal/studio-error.log"):
                        if rel not in members:
                            continue
                    if rel not in members or path.stat().st_size != members[rel].file_size:
                        raise ValueError("安装版本包含未验证的文件")
                    with path.open("rb") as installed, archive.open(members[rel]) as signed:
                        while chunk := signed.read(CHUNK):
                            if chunk != installed.read(len(chunk)):
                                raise ValueError("已安装文件与签名 ZIP 内容不同")
                    found.add(rel)
            if found != set(members):
                raise ValueError("已安装文件不完整")
    return app / (APP + ".exe")


@contextmanager
def _release_lock(root):
    with (root / ".activate.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def prepare(root, release, base=None):
    release = verified_manifest(release.body, release.signature, release.version)
    root = Path(root)
    final = root / release.folder
    if final.exists():
        return _verify_install(final, release)
    with tempfile.TemporaryDirectory(prefix=".download-", dir=root) as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        url = endpoint(base) + release.version + "/" + quote(release.artifact, safe="")
        package = stage / "package.zip"
        with opener.open(url, timeout=15) as source, package.open("xb") as output:
            _copy_verified(source, output, release)
        with zipfile.ZipFile(package) as archive:
            for name, record in _zip_files(archive).items():
                path = stage / APP / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(record) as source, path.open("xb") as output:
                    shutil.copyfileobj(source, output, length=CHUNK)
        (stage / "manifest.json").write_bytes(release.body)
        (stage / "manifest.json.sig").write_bytes(release.signature)
        with _release_lock(root):
            if not final.exists():
                stage.rename(final)
    return _verify_install(final, release)


def installed_release(root, folder):
    if not isinstance(folder, str) or not re.fullmatch(r"[0-9.]{1,35}-[0-9a-f]{64}", folder):
        raise ValueError("无效的安装版本记录")
    package = root / folder
    _ordinary(package, directory=True)
    def read(name, limit):
        path = package / name
        _ordinary(path)
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError("安装清单记录无效")
        return data
    release = verified_manifest(read("manifest.json", 65536), read("manifest.json.sig", 64))
    if release.folder != folder:
        raise ValueError("安装版本目录与签名不符")
    return release


def active_release(root):
    path = root / "current"
    if not path.exists():
        return None
    _ordinary(path)
    with path.open("rb") as handle:
        folder = handle.read(128).decode("ascii")
    return installed_release(root, folder)


def activate(root, release, on_commit=None):
    with _release_lock(root):
        previous = active_release(root)
        if previous and (version_tuple(previous.version) > version_tuple(release.version)
                         or previous.version == release.version and previous.digest != release.digest):
            raise ValueError("当前版本已改变，请重新检查更新")
        write_atomic(root / "current", release.folder.encode("ascii"))
        try:
            if on_commit is not None:
                on_commit()
        except BaseException:
            if previous is None:
                (root / "current").unlink(missing_ok=True)
            else:
                write_atomic(root / "current", previous.folder.encode("ascii"))
            raise
