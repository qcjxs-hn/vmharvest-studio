"""框选识别找不到窗口：游戏名 ≠ 窗口标题。

用户实测：「鹿鼎记怀旧」窗口明明开着，点「框选识别」却弹
"没找到「鹿鼎记怀旧」的游戏窗口"，根本不给框。

根因：拾取按**游戏名**匹配窗口标题，而那个窗口叫
「鹿鼎记 · 自动上号截图」——匹配不上。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.model import Game, LaunchSetting  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# --- 1. 找窗口用的标题 ------------------------------------------------
def test_window_hint_defaults_to_game_name():
    game = Game(key="t", name="烽烟破晓")
    game.launch = LaunchSetting()
    assert game.window_hint() == "烽烟破晓"


def test_window_hint_uses_explicit_title_when_set():
    """用户填了窗口标题就按它找——游戏名和窗口标题经常不是一回事。"""
    game = Game(key="t", name="鹿鼎记怀旧")
    game.launch = LaunchSetting(window_title="鹿鼎记 · 自动上号截图")
    assert game.window_hint() == "鹿鼎记 · 自动上号截图"


def test_window_hint_falls_back_when_blank():
    game = Game(key="t", name="鹿鼎记怀旧")
    game.launch = LaunchSetting(window_title="   ")
    assert game.window_hint() == "鹿鼎记怀旧"


def test_window_hint_survives_missing_launch():
    game = Game(key="t", name="烽烟破晓")
    game.launch = None
    assert game.window_hint() == "烽烟破晓"


def test_window_hint_falls_back_to_key_when_no_name():
    game = Game(key="ldjhj", name="")
    game.launch = None
    assert game.window_hint() == "ldjhj"


# --- 2. 存盘往返 --------------------------------------------------
def test_window_title_roundtrips_through_studio_json():
    game = Game(key="t", name="鹿鼎记怀旧")
    game.launch = LaunchSetting(window_title="鹿鼎记 · 自动上号截图")
    again = Game.from_dict(game.as_dict())
    assert again.launch.window_title == "鹿鼎记 · 自动上号截图"
    assert again.window_hint() == "鹿鼎记 · 自动上号截图"


def test_window_title_is_not_written_into_launch_json():
    """这一项只给 studio 找窗口用，不能混进推给采集端的 launch.json。"""
    from studio.publish import launch_json_text

    game = Game(key="t", name="鹿鼎记怀旧")
    game.launch = LaunchSetting(window_title="鹿鼎记 · 自动上号截图",
                                slots=["开始游戏"], window_size=(1280, 720))
    text = launch_json_text(game)
    assert "自动上号截图" not in text
    assert "window_title" not in text


def test_launch_with_only_window_title_writes_nothing():
    """只填了窗口标题不该让 studio 开始推 launch.json。"""
    game = Game(key="t", name="鹿鼎记怀旧")
    game.launch = LaunchSetting(window_title="鹿鼎记 · 自动上号截图")
    assert game.launch.as_dict() == {}


# --- 3. 失败时要给可操作的信息 --------------------------------------
def test_missing_window_error_lists_visible_windows(app):
    """找不到窗口时不能只说"没找到"——要列出看得见的窗口让用户认。"""
    from studio.dialogs import _ocr_region_text

    game = Game(key="t", name="绝对不存在的游戏名zzz")
    game.width, game.height = 800, 600
    text, why = _ocr_region_text(game, None)
    assert text == ""
    if not why:
        pytest.skip("本机找不到任何可见窗口列表（非 Windows 或无窗口）")
    assert "绝对不存在的游戏名zzz" in why
    assert "窗口" in why
    # 要么列了窗口，要么说清了为什么列不出来
    assert ("·" in why) or ("只有 Windows" in why) or ("一个可见窗口都没有" in why)


def test_describe_visible_windows_shape():
    from studio.picker import describe_visible_windows

    text = describe_visible_windows(5)
    assert isinstance(text, str) and text
    if "·" in text:
        # 每行都带尺寸，用户才认得出哪个是游戏
        assert "×" in text
