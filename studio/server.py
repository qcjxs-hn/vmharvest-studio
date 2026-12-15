"""内置脚本发布服务：让 app 真的能拉到最新脚本。

之前的问题
----------
配置端只把 ``releases/`` 写到硬盘，手机访问 ``http://<host>:19010/releases/
latest.json`` 时没人应答 → 手机日志 ``Failed to connect``。
手动 ``python -m http.server`` 能用，但要额外开窗口、忘了就推不上去。

做法
----
在应用里起一个**极小的静态 HTTP 服务**，只对外提供 ``releases/`` 下的文件：

* 只处理 GET/HEAD，只允许读 ``releases/`` 里的普通文件（防目录穿越）
* ``latest.json`` 带 ``Cache-Control: no-store``，避免手机拿到旧清单
* 端口被占用时如实报错，不假装成功
* 关窗口时随应用一起停掉

协议（script-sync-protocol v1）要求的就是「任意静态服务器」，所以这个服务和
nginx / http.server 等价，只是内置了、不用另开窗口。
"""

from __future__ import annotations

import json
import mimetypes
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

LogFn = Callable[[str], None]


class _Handler(BaseHTTPRequestHandler):
    """只读静态文件；根目录是 ``<release_dir>/releases``。"""

    server_version = "vmharvest-studio"
    releases_root: Path = Path(".")

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        # 默认会往 stderr 打日志，窗口模式下没意义；有需要交给上层回调
        return

    def _resolve(self) -> Path | None:
        path = unquote(urlsplit(self.path).path)
        # 允许 /releases/... 与 /... 两种写法（手机端会自动补 /releases）
        if path.startswith("/releases/"):
            path = path[len("/releases"):]
        relative = path.lstrip("/")
        if not relative or relative.endswith("/"):
            relative = relative + "latest.json"
        candidate = (self.releases_root / relative).resolve()
        try:
            candidate.relative_to(self.releases_root.resolve())
        except ValueError:
            return None      # 目录穿越，拒绝
        if any(part.startswith(".") for part in Path(relative).parts):
            return None
        from .publish import signing_key_setting
        try:
            signing_key = signing_key_setting()
        except (OSError, ValueError):
            return None
        if signing_key and candidate == Path(signing_key).expanduser().resolve():
            return None
        # 兼容 /releases/latest.json 对应的 /releases/<version>/... 下载地址。
        parts = Path(relative).parts
        if len(parts) >= 2 and (self.releases_root / parts[0] / "latest.json") != candidate:
            try:
                latest = json.loads((self.releases_root / "latest.json").read_bytes())
                filename = "/".join(parts[1:])
                if latest["version"] == parts[0] and any(item.get("path") == filename for item in latest["files"]):
                    alias = (self.releases_root / latest["game_key"] / relative).resolve()
                    if alias.is_relative_to(self.releases_root.resolve()) and alias.is_file():
                        return alias
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        return candidate if candidate.is_file() else None

    def do_HEAD(self) -> None:  # noqa: N802
        self._send(include_body=False)

    def do_GET(self) -> None:  # noqa: N802
        self._send(include_body=True)

    def _send(self, include_body: bool) -> None:
        target = self._resolve()
        if target is None:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if include_body:
                self.wfile.write(b"not found")
            return
        try:
            data = target.read_bytes()
        except OSError:
            self.send_response(500)
            self.end_headers()
            return
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".json":
            ctype = "application/json; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # app 会比对版本，绝不能被缓存住
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if include_body:
            self.wfile.write(data)


class _StrictHTTPServer(ThreadingHTTPServer):
    """不允许端口被共用。

    ``HTTPServer`` 默认 ``allow_reuse_address = 1``，在 Windows 上会让两个进程
    同时绑同一个端口（先绑的那个继续收流量），于是「新服务显示启动成功」但
    手机仍拿到旧内容。这里关掉它，端口被占就直接失败、如实报错。
    """

    allow_reuse_address = False
    daemon_threads = True


def _port_owner(port: int) -> str:
    """查是谁占着这个端口：``python.exe (PID 1234)`` 或空串。

    只用来把报错说清楚——「端口被占用」这种话用户没法照着做，
    给出进程名和 PID 他才知道该关哪个。

    中文 Windows 的 netstat/tasklist 输出是 GBK，直接 ``text=True`` 会抛
    UnicodeDecodeError，所以按字节取再容错解码。查不到就返回空串，
    绝不能因为「报错时查占用者」失败而把整个 start() 搞崩。
    """

    def run(args: list[str]) -> str:
        try:
            done = subprocess.run(
                args, capture_output=True, timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        raw = done.stdout or b""
        for encoding in ("utf-8", "gbk", "latin-1"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")

    if os.name != "nt":
        return ""
    needle = f":{port}"
    pid = ""
    for line in run(["netstat", "-ano"]).splitlines():
        parts = line.split()
        if len(parts) < 5 or "LISTENING" not in line:
            continue
        if parts[1].endswith(needle):
            pid = parts[-1]
            break
    if not pid:
        return ""
    name = ""
    task = run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]).strip()
    if task.startswith('"'):
        name = task.split('","')[0].strip('"')
    return f"{name or '未知程序'} (PID {pid})"


class ReleaseServer:
    """后台线程里的静态发布服务。"""

    def __init__(self, release_dir: Path | str | None, host: str = "0.0.0.0",
                 port: int = 19010, log: LogFn | None = None) -> None:
        self.release_dir = Path(release_dir) if release_dir else None
        self.channel = ""
        self.host = host
        self.port = int(port)
        self.log = log or (lambda _m: None)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.error: str = ""

    # ------------------------------------------------------------------
    @property
    def releases_root(self) -> Path | None:
        if self.release_dir is None:
            return None
        return self.release_dir if self.release_dir.name.lower() == "releases" \
            else self.release_dir / "releases"

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def base_url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "", "::") else self.host
        return f"http://{host}:{self.port}"

    # ------------------------------------------------------------------
    def start(self) -> bool:
        if self.running:
            return True
        root = self.releases_root
        if root is None or not root.is_dir():
            self.error = f"发布目录不存在：{root}"
            return False
        from .publish import refresh_game_id_indexes
        try:
            refresh_game_id_indexes(root)
            for name in ("dev", "prod"):
                if (root / name).is_dir() and (root / name).resolve() == root.resolve() / name:
                    refresh_game_id_indexes(root / name)
        except (OSError, ValueError, TypeError) as exc:
            self.log(f"编号索引检查失败：{exc}")
        handler = type("_BoundHandler", (_Handler,), {"releases_root": root})
        try:
            httpd = _StrictHTTPServer((self.host, self.port), handler)
        except OSError as error:
            owner = _port_owner(self.port)
            self.error = (f"端口 {self.port} 起不来（{error}）。"
                          + (f"占用者：{owner}\n" if owner else "可能被别的程序占用，换个端口或先关掉占用者。\n")
                          + f"端口 {self.port} 上的旧服务会继续返回旧脚本，"
                            "采集端会一直报「已是最新」。")
            return False
        httpd.daemon_threads = True
        self.port = int(httpd.server_address[1])
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever,
                                        name="release-server", daemon=True)
        self._thread.start()
        self.error = ""
        self.log(f"发布服务已启动：{self.base_url} → {root}")
        return True

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        self._thread = None

    def probe_existing(self, timeout: float = 1.5) -> str:
        """端口上是否**已经有可用的发布服务**（不管是不是本对象起的）。

        为什么需要这个：``_servers`` 只记本进程新建的 server。用
        ``--resume-publish-target`` 恢复时，服务可能已经在跑了，但界面查不到
        这个对象 → 状态灯显示"未启动" → 用户去点"启动服务" → bind 撞上自己
        （WinError 10048）→ 失败 → 还是"未启动"。看起来就是"点了没反应"。

        返回：能连上就返回一个说明串（空串 = 没人应答）。
        只 GET 一次 ``latest.json``，200 且是 JSON 才算数；端口上挂着别的
        不相干的东西不算。
        """
        from urllib import error as urlerror
        from urllib import request as urlrequest

        for prefix in ("dev/", "prod/", ""):
            url = f"{self.base_url}/releases/{prefix}latest.json"
            try:
                with urlrequest.urlopen(url, timeout=timeout) as response:
                    body = response.read(64 * 1024).decode("utf-8", "replace")
                break
            except urlerror.HTTPError as exc:
                if exc.code != 404:
                    return ""
            except (urlerror.URLError, OSError, TimeoutError):
                return ""
        else:
            return ""
        try:
            served = json.loads(body)
        except ValueError:
            return ""
        if not isinstance(served, dict):
            return ""
        version = str(served.get("version") or "") or "（无版本号）"
        game = str(served.get("game_key") or "")
        owner = _port_owner(self.port)
        return (f"{version}" + (f"（{game}）" if game else "")
                + (f"，占用者 {owner}" if owner else ""))

    def local_check(self, expect_version: str = "") -> tuple[bool, str]:
        """自己 GET 一次 latest.json，确认**取到的是本次发布的那一版**。

        只看「能否取到」是不够的：端口上可能挂着别的进程（比如另一个旧实例、
        或者手动起的 http.server），它照样返回 200，但内容是旧版本 —— 手机和
        采集端就会一直报「已是最新」。
        """
        from urllib import error as urlerror
        from urllib import request as urlrequest

        if not self.running:
            return False, self.error or "发布服务没在运行"
        prefix = self.channel + "/" if self.channel else ""
        url = f"{self.base_url}/releases/{prefix}latest.json"
        try:
            with urlrequest.urlopen(url, timeout=3) as response:
                body = response.read(64 * 1024).decode("utf-8", "replace")
        except urlerror.HTTPError as error:
            if error.code == 404 and self.channel and not expect_version:
                return True, f"服务已启动，{self.channel} 尚未发布脚本"
            return False, f"服务返回状态码 {error.code}：{url}"
        except (urlerror.URLError, OSError, TimeoutError) as error:
            return False, f"连不上 {url}：{error}"
        if not expect_version:
            return True, f"本机可取到 latest.json（{len(body)} 字节）"
        try:
            served = json.loads(body)
        except ValueError:
            return False, f"{url} 返回的不是合法 JSON"
        version = str(served.get("version") or "")
        if version != expect_version:
            return False, (f"端口 {self.port} 上返回的是旧版本 {version or '（无）'}，"
                           f"不是刚发布的 {expect_version}。可能有别的进程占着这个端口。")
        return True, f"本机已确认可拉到最新版 {version}"
