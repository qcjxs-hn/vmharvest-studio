"""端口上已经有服务在跑时，界面必须如实显示"运行中"，不能装作未启动。

用户报「启动服务点不动」。根因不是按钮坏了，而是：
- 进程带着 ``--resume-publish-target`` 启动，服务已经在跑；
- 但 ``_servers`` 只记本进程**新建**的 server，查不到它；
- 状态灯显示「未启动」→ 用户去点 → bind 撞上自己 → WinError 10048 → 失败；
- 于是状态灯还是「未启动」，看起来就是"点了没反应"。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.model import Game, Target, Workspace  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _Handler(BaseHTTPRequestHandler):
    body = b"{}"

    def do_GET(self):  # noqa: N802
        data = type(self).body
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


@pytest.fixture
def external_server():
    """在随机端口上起一个真实的静态服务，模拟"已有服务在跑"。"""
    handler = type("_H", (_Handler,), {
        "body": json.dumps({"version": "9.9.9", "game_key": "fengyan"}).encode()})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()


def _page(port: int):
    from studio.page_publish import PublishPage

    ws = Workspace()
    ws.games = [Game(key="t", name="t", width=1280, height=720)]
    ws.targets = [Target(name="hotupdate", kind="app",
                         publish_url=f"http://127.0.0.1:{port}")]
    page = PublishPage()
    page.bind(ws, ws.games[0])
    return page


def test_probe_finds_a_live_service(app, external_server):
    page = _page(external_server)
    found = page._existing_server(external_server)
    assert "9.9.9" in found
    assert "fengyan" in found


def test_probe_returns_empty_when_nothing_listens(app):
    page = _page(1)          # 1 号端口不会有服务
    assert page._existing_server(1) == ""


def test_card_shows_running_when_service_is_external(app, external_server):
    page = _page(external_server)
    page._refresh_server_card()
    assert page.serve_pill.text() == "运行中（已有服务）"
    assert page.btn_serve.text() == "已在运行"


def test_clicking_does_not_try_to_bind_a_live_port(app, external_server):
    """关键：不能在已有服务的端口上再 bind（那会撞上自己报 10048）。"""
    page = _page(external_server)
    page.toggle_server()
    last = page.log.document().lastBlock().text()
    assert last.startswith("✓"), f"应当是成功的说明而不是报错：{last}"
    assert "10048" not in last
    assert "已经有一个发布服务在跑" in last


def test_card_still_shows_not_started_when_port_is_free(app):
    page = _page(1)
    page._refresh_server_card()
    assert page.serve_pill.text() == "未启动"
    assert page.btn_serve.text() == "启动服务"
