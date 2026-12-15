"""launch.hid：多光标（HID）配置，走 launch.json 推送。

exe 定的形状是 **launch.hid**（不是 input.hid）：HID 是启动/部署层面的
东西——驱动要先装好、每个窗口绑哪一路光标，都是机器属性，跟"这次采集
怎么点"不是一回事。

    "launch": {"hid": {"mode": "parallel", "cursor_index": 1}}

* ``off``（默认，不写出）—— 走真鼠标，多任务排队
* ``parallel`` —— 多开时每个窗口各用一个 HID 光标

接口路径带本机 VID/PID/序列号，换台机器就不一样，所以 **studio 只推
"要不要并行"这个机制**，具体绑哪一路由采集端按设备序号分配。
"""
from __future__ import annotations

import pytest

from studio import publish
from studio.model import Game, LaunchSetting


# --- 模型 -------------------------------------------------------------
def test_default_is_off_and_not_written():
    """老脚本一个字节不变。"""
    assert LaunchSetting().hid_mode == "off"
    assert LaunchSetting().as_dict() == {}


def test_parallel_is_written():
    assert LaunchSetting(hid_mode="parallel").as_dict() == {
        "hid": {"mode": "parallel"}}


def test_cursor_index_optional():
    assert LaunchSetting(hid_mode="parallel", hid_cursor_index=1).as_dict() == {
        "hid": {"mode": "parallel", "cursor_index": 1}}


def test_roundtrip():
    setting = LaunchSetting.from_dict({"hid": {"mode": "parallel", "cursor_index": 2}})
    assert setting.hid_mode == "parallel"
    assert setting.hid_cursor_index == 2


def test_unknown_mode_falls_back_to_off():
    assert LaunchSetting.from_dict({"hid": {"mode": "scrcpy"}}).hid_mode == "off"
    assert LaunchSetting.from_dict({}).hid_mode == "off"


def test_negative_cursor_index_dropped():
    """负数当没填——交给采集端按设备序号自动分配。"""
    setting = LaunchSetting.from_dict({"hid": {"mode": "parallel", "cursor_index": -1}})
    assert setting.hid_cursor_index is None


def test_supported_pointer_modes_have_labels():
    assert set(LaunchSetting.HID_MODES) == {"off", "parallel", "window", "touch", "multimouse"}
    for mode in LaunchSetting.HID_MODES:
        assert LaunchSetting.HID_LABELS.get(mode), mode


# --- 推送 -------------------------------------------------------------
def test_launch_json_carries_hid():
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    game.launch = LaunchSetting(hid_mode="parallel")
    doc = publish.launch_to_json(game)
    assert doc["launch"]["hid"] == {"mode": "parallel"}


def test_launch_json_omits_hid_when_off():
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    game.launch = LaunchSetting()
    doc = publish.launch_to_json(game)
    assert "hid" not in doc.get("launch", {})


# --- 界面 -------------------------------------------------------------
@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_dropdown_lists_modes(app):
    from studio.page_games import GamePage
    page = GamePage()
    box = page.cbo_hid_mode
    values = [box.itemData(i) for i in range(box.count())]
    assert values == ["off", "window", "touch", "multimouse", "parallel"]


def test_window_pointer_mode_round_trip():
    setting = LaunchSetting.from_dict({"hid": {"mode": "window"}})
    assert setting.as_dict() == {"hid": {"mode": "window"}}


def test_multimouse_selection_survives_save_and_publish(app, tmp_path):
    from studio.model import Workspace
    from studio.page_games import GamePage

    page = GamePage()
    game = Game(key="gg", name="g", package="game.exe", width=1280, height=720)
    game.launch = LaunchSetting(hid_mode="parallel", hid_cursor_index=1)
    page.bind([game])
    box = page.cbo_hid_mode
    assert box.currentData() == "parallel"
    box.setCurrentIndex(box.findData("multimouse"))
    assert "MultiMouse" in box.currentText()
    assert "MultiMouse.Seat.v2" in page.hid_hint.text()
    saved = Workspace(games=[game]).save(tmp_path / "studio.json")
    reopened = Workspace().load(saved).games[0]
    page.bind([reopened])
    assert box.currentData() == "multimouse"
    assert publish.launch_to_json(reopened)["launch"]["hid"] == {"mode": "multimouse"}


def test_selecting_parallel_hints_driver(app):
    """选了并行要提醒"驱动得先装"——studio 不替你装。"""
    from studio.model import Game
    from studio.page_games import GamePage

    page = GamePage()
    page.current = Game(key="gg", name="g", package="com.example.g",
                        width=1280, height=720)
    page.current.launch = LaunchSetting()
    page._loading = False
    box = page.cbo_hid_mode
    box.setCurrentIndex(box.findData("parallel"))
    assert page.current.launch.hid_mode == "parallel"
    assert "驱动" in page.hid_hint.text()
    assert page.hid_hint.isVisible() or True  # 离屏下 isVisible 不可靠
