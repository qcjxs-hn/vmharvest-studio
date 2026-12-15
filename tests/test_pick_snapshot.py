"""框选识别：PickSnapshot 必须带回截图尺寸，且能判断"这张图是不是废的"。

用户报过：`AttributeError: 'PickSnapshot' object has no attribute 'shot_width'`

根因是调用方要判断"抓到的图能不能用"（0×0 / 1×1 黑图、窗口最小化），
而 PickSnapshot 只带了 image——尺寸得再量一次，容易漏。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QColor, QImage  # noqa: E402

from studio.picker import Capture, PickSnapshot  # noqa: E402


def _image(w, h):
    image = QImage(w, h, QImage.Format_RGB32)
    image.fill(QColor("#203040"))
    return image


def test_snapshot_carries_shot_size():
    snap = PickSnapshot(_image(1280, 720), [0, 0, 100, 100],
                        shot_width=1280, shot_height=720)
    assert snap.shot_width == 1280
    assert snap.shot_height == 720
    assert snap.is_usable


def test_snapshot_measures_size_when_not_given():
    """没显式给尺寸时自己量——不能让调用方拿到 0 之后莫名其妙地判成废图。"""
    snap = PickSnapshot(_image(640, 480), [1, 2, 3, 4])
    assert (snap.shot_width, snap.shot_height) == (640, 480)
    assert snap.is_usable


def test_tiny_snapshot_is_not_usable():
    """窗口最小化时 BitBlt 会抓回一张 1×1 的黑图，必须能被识别出来。"""
    snap = PickSnapshot(_image(1, 1), [0, 0, 1, 1],
                        shot_width=1, shot_height=1)
    assert not snap.is_usable


def test_null_image_is_not_usable():
    snap = PickSnapshot(QImage(), None, shot_width=0, shot_height=0)
    assert not snap.is_usable


def test_snapshot_keeps_region_and_title():
    snap = PickSnapshot(_image(100, 100), [10, 20, 30, 40],
                        game_key="鹿鼎记", shot_width=100, shot_height=100,
                        window_title="鹿鼎记 · 自动上号截图")
    assert snap.shot_region == [10, 20, 30, 40]
    assert snap.game_key == "鹿鼎记"
    assert snap.window_title == "鹿鼎记 · 自动上号截图"


def test_ocr_path_reports_empty_capture_instead_of_crashing(monkeypatch):
    """截图抓到 1×1 时，_ocr_region_text 要回一句人话，不能抛 AttributeError。"""
    import studio.dialogs as dialogs
    import studio.picker as picker_mod

    monkeypatch.setattr(picker_mod, "find_game_window",
                        lambda title="", allow_launcher=False, expected_size=None: 1)
    monkeypatch.setattr(
        picker_mod, "pick_region_with_image",
        lambda *a, **k: PickSnapshot(_image(1, 1), [0, 0, 1, 1],
                                     shot_width=1, shot_height=1))
    from studio.model import Game

    game = Game(key="t", name="t", width=1280, height=720)
    text, why = dialogs._ocr_region_text(game, None)
    assert text == ""
    assert "1×1" in why or "空的" in why


def test_popup_picker_keeps_ocr_blocks_separate(monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QInputDialog
    from studio import dialogs, picker
    from studio.model import Game

    game = Game(key="t", name="t", width=800, height=600)
    snap = PickSnapshot(_image(800, 600), [100, 100, 700, 500],
                        shot_width=800, shot_height=600)
    monkeypatch.setattr(picker, "find_game_window", lambda *a, **kw: 1)
    monkeypatch.setattr(picker, "pick_region_with_image", lambda *a, **kw: snap)
    words = ["提示", "客户端版本过低", "取消", "退出"]
    blocks = [SimpleNamespace(text=word, top=i * 40, left=0, bottom=i * 40 + 20)
              for i, word in enumerate(words)]
    ocr = SimpleNamespace(recognize=lambda *_: blocks)
    monkeypatch.setattr(dialogs, "_run_ocr", lambda parent, recognize: recognize(ocr))

    def choose(parent, title, label, options, index, editable):
        assert options == words
        return options[1], True

    monkeypatch.setattr(QInputDialog, "getItem", choose)
    assert dialogs._ocr_region_text(game, popup_trigger=True) == (words[1], "")
    assert dialogs._ocr_region_text(game) == ("".join(words), "")
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_: ("", False))
    assert dialogs._ocr_region_text(game, popup_trigger=True) == ("", "")
    blocks[:] = blocks[1:2]
    assert dialogs._ocr_region_text(game, popup_trigger=True) == (words[1], "")
