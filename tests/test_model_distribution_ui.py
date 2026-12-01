"""图像模型卡片里的「随脚本分发」入口能写进 studio.json 并驱动发布。

需求见 ``docs/req-model-distribution.md``。这里测的是 **UI 和 model 的接线**，
发布产物本身在 ``test_model_distribution.py`` 里测。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.model import Game, ModelSetting, Target, Workspace  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _page(ws=None):
    from studio.page_publish import PublishPage

    ws = ws or _workspace()
    page = PublishPage()
    page.bind(ws, ws.games[0])
    return page


def _workspace():
    ws = Workspace()
    ws.games = [Game(key="t", name="测试", width=1280, height=720)]
    ws.targets = [Target(name="脚本热更", kind="app", publish_url="http://127.0.0.1:19010")]
    return ws


def test_publish_field_exists_and_starts_empty(app):
    page = _page()
    assert page.cv_publish.text() == ""


def test_typing_paths_writes_them_to_the_game(app):
    ws = _workspace()
    page = _page(ws)
    page.cv_publish.setText(r"E:\models\pair_net.onnx")
    page._on_cv_publish_edited()
    assert ws.games[0].cv.publish_files == [r"E:\models\pair_net.onnx"]


def test_multiple_paths_separated_by_semicolon(app):
    ws = _workspace()
    page = _page(ws)
    page.cv_publish.setText(r"E:\a.onnx; E:\b.onnx")
    page._on_cv_publish_edited()
    assert ws.games[0].cv.publish_files == [r"E:\a.onnx", r"E:\b.onnx"]


def test_fullwidth_semicolon_is_accepted(app):
    """中文输入法下打出来的「；」也要能用，不然用户会以为填不进去。"""
    ws = _workspace()
    page = _page(ws)
    page.cv_publish.setText("E:\\a.onnx；E:\\b.onnx")
    page._on_cv_publish_edited()
    assert ws.games[0].cv.publish_files == [r"E:\a.onnx", r"E:\b.onnx"]


def test_publish_files_survive_studio_json_roundtrip(app):
    ws = _workspace()
    page = _page(ws)
    page.cv_publish.setText(r"E:\models\pair_net.onnx")
    page._on_cv_publish_edited()
    game = Game.from_dict({**ws.games[0].as_dict(), "_id": "x"})
    assert game.cv.publish_files == [r"E:\models\pair_net.onnx"]


def test_hint_mentions_model_count_when_configured(app):
    ws = _workspace()
    page = _page(ws)
    page.cv_publish.setText(r"E:\a.onnx;E:\b.onnx")
    page._on_cv_publish_edited()
    assert "2" in page.cv_hint.text()
    assert "模型文件" in page.cv_hint.text()


def test_cv_mode_off_is_still_the_default(app):
    """发布模型不改默认模式——老游戏发布产物必须逐字节不变。"""
    ws = _workspace()
    assert ws.games[0].cv.mode == ModelSetting.MODES[3]  # "off"
