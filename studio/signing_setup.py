"""Windows 发布机首次设置或复核签名：python -m studio.signing_setup --help。"""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import publish


def _ordinary(path, directory=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(info.st_mode):
        raise ValueError(f"路径含重解析点：{path}")
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"路径不是目录：{path}")
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"需要普通、无硬链接的文件：{path}")
    return info


def _directory(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"目录必须为规范的绝对路径：{path}")
    for parent in [*reversed(path.parents), path]:
        _ordinary(parent, directory=True)


def _read(path, limit):
    if _ordinary(path).st_size > limit:
        raise ValueError(f"超过大小限制：{path}")
    if os.name == "nt":
        import win32file as files

        handle = files.CreateFile(str(path), files.GENERIC_READ, files.FILE_SHARE_READ, None,
                                  files.OPEN_EXISTING, files.FILE_FLAG_OPEN_REPARSE_POINT, None)
        try:
            info = files.GetFileInformationByHandle(handle)
            final_path = files.GetFinalPathNameByHandle(handle, 0)
            expected = "\\\\?\\" + str(path)
            if path.anchor.startswith("\\\\"):
                expected = "\\\\?\\UNC\\" + str(path).lstrip("\\")
            if (final_path != expected or info[0] & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    or info[7] != 1):
                raise ValueError(f"打开的发布文件位置或类型不一致：{path}")
            size = files.GetFileSize(handle)
            if size > limit:
                raise ValueError(f"超过大小限制：{path}")
            return files.ReadFile(handle, size)[1] if size else b""
        finally:
            handle.Close()
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"超过大小限制：{path}")
    return data


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("发布 JSON 含重复键")
    return result


def _parse(raw):
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object)
    if not isinstance(value, dict):
        raise ValueError("发布 JSON 必须是对象")
    return value


def _parts(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._/-]+", value):
        raise ValueError("清单引用了非规范相对路径")
    parts = value.split("/")
    for part in parts:
        if not part or part.startswith(".") or part.endswith(".") or PureWindowsPath(part).is_reserved():
            raise ValueError("清单路径包含非法分量")
    return parts


def _validate_game(root, game, manifest):
    version = manifest.get("version")
    if (manifest.get("game_key") != game or not isinstance(version, str)
            or not publish.VERSION_RE.fullmatch(version) or type(manifest.get("schema")) is not int
            or manifest["schema"] != publish.SYNC_SCHEMA):
        raise ValueError(f"游戏标识、协议或版本不匹配：{game}")
    base = root / game / _parts(version)[0]
    _ordinary(base, directory=True)
    rows = manifest.get("files")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
        raise ValueError(f"文件清单不合法：{game}")
    entries = {}
    flow = {}
    for row in rows:
        if (not isinstance(row, dict) or type(row.get("required")) is not bool
                or type(row.get("size")) is not int or not 0 <= row["size"] <= 8 * 1024**2
                or not isinstance(row.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
            raise ValueError(f"文件属性不合法：{game}")
        parts = _parts(row.get("path"))
        filename = row["path"]
        if filename.casefold() in entries:
            raise ValueError(f"文件路径重复：{filename}")
        entries[filename.casefold()] = row
        path = base
        for folder in parts[:-1]:
            path = path / folder
            _ordinary(path, directory=True)
        path = path / parts[-1]
        data = _read(path, row["size"])
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ValueError(f"发布文件长度或 SHA256 不匹配：{path}")
        if filename == "flow.json":
            flow = _parse(data)
    if (not entries.get("flow.json", {}).get("required")
            or not isinstance(flow.get("game"), dict) or flow["game"].get("key") != game):
        raise ValueError(f"必需 flow.json 的游戏标识不匹配：{game}")
    sources = flow.get("python_flows", {})
    if not isinstance(sources, dict):
        raise ValueError(f"Python 流程描述不合法：{game}")
    for name, source in sources.items():
        expected = f"python_flows/{name}.py"
        entry = entries.get(expected.casefold(), {})
        if (not isinstance(source, dict) or source.get("path") != expected
                or entry.get("path") != expected or not entry.get("required")):
            raise ValueError(f"Python 流程源码缺少必需的清单条目：{game}/{name}")


def active_manifests(root, games):
    result = {}
    seen = set()
    for game in games:
        if not isinstance(game, str) or not publish.GAME_KEY_RE.fullmatch(game) or game in seen:
            raise ValueError("工作区含无效或重复的游戏标识")
        seen.add(game)
        _parts(game)
        directory = root / game
        path = directory / "latest.json"
        try:
            _ordinary(directory, directory=True)
            raw = _read(path, 2 * 1024**2)
        except FileNotFoundError:
            if os.path.lexists(path.with_suffix(".json.sig")):
                raise ValueError(f"签名缺少对应游戏清单：{game}")
            continue
        manifest = _parse(raw)
        _validate_game(root, game, manifest)
        result[game] = (path, raw, manifest["version"])
    alias = root / "latest.json"
    raw = _read(alias, 2 * 1024**2)
    game = _parse(raw).get("game_key")
    if not isinstance(game, str) or game not in result or result[game][1] != raw:
        raise ValueError("根入口与活动游戏清单的原始字节不一致")
    result[""] = (alias, raw, result[game][2])
    return result


def _existing_signature(path, raw, key):
    try:
        signature = _read(path, 64)
    except FileNotFoundError:
        return None
    if key is None:
        raise ValueError(f"已存在签名，缺少原发布密钥：{path}")
    try:
        key.public_key().verify(signature, raw)
    except InvalidSignature as exc:
        raise ValueError(f"已有签名与密钥或清单不匹配：{path}") from exc
    return signature


def _install_signature(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".sign-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "nt":
            os.rename(tmp, path)  # Windows 不覆盖已有目标
        else:
            os.link(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def backfill(root, games, load_key, create_key, persist_setting):
    """持有 Studio 正式发布锁，先校验整批，再安装缺失的 detached 签名。"""
    _directory(root)
    lock = root / ".publish.lock"
    if os.path.lexists(lock):
        _ordinary(lock)
    with publish._release_lock(root):
        manifests = active_manifests(root, games)
        key = load_key()
        pending = {}
        for game, (path, raw, _) in manifests.items():
            if _existing_signature(path.with_suffix(".json.sig"), raw, key) is None:
                pending[game] = path.with_suffix(".json.sig")
        if key is None:
            key = create_key()
        persist_setting()
        public = key.public_key()
        raw_public = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        report = {"public_key_base64": base64.b64encode(raw_public).decode("ascii"),
                  "public_key_raw_sha256": hashlib.sha256(raw_public).hexdigest(), "manifests": []}
        if active_manifests(root, games) != manifests:
            raise ValueError("签名前活动清单发生变化")
        for game, path in pending.items():
            _install_signature(path, key.sign(manifests[game][1]))
        if active_manifests(root, games) != manifests:
            raise ValueError("签名后活动清单发生变化")
        for game, (path, raw, version) in manifests.items():
            sig = _existing_signature(path.with_suffix(".json.sig"), raw, key)
            if sig is None:
                raise ValueError(f"未找到刚生成的签名：{path}")
            report["manifests"].append({"path": path.relative_to(root).as_posix(), "version": version,
                                        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                                        "signature_sha256": hashlib.sha256(sig).hexdigest(),
                                        "created": game in pending})
        return report


def main():
    parser = argparse.ArgumentParser(description="验证并补签现有工作区各游戏的活动发布清单，配置当前用户后续发布签名。")
    parser.add_argument("--workspace", required=True, type=Path, help="真实 Studio 工作区 JSON")
    parser.add_argument("--releases", required=True, type=Path, help="已存在的 releases 目录（直接包含 latest.json）")
    args = parser.parse_args()
    from .windows_signing import UserKey

    root = args.releases.absolute()
    games = [game["key"] for game in _parse(args.workspace.read_bytes())["games"]]
    if root.name.casefold() != "releases" or len(games) != len(set(games)):
        parser.error("请核实工作区和 releases 目录")
    settings = UserKey(root)
    report = backfill(root, games, settings.load, settings.create, settings.persist)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
