"""input.hid 段：studio 里开关 Windows HID 虚拟键鼠。

exe 通过自签名虚拟 HID 驱动（Virtual HID Framework）发键鼠事件，
绕开 SendInput/PostMessage：不抢焦点、不动物理光标，游戏看到的是真设备。

**studio 只推"用不用 HID"这个开关，不碰驱动安装**——装驱动要管理员身份、
要开测试签名、要重启，属于部署环节，不该塞进一次"推送配置"里。

协议见 HID/README.md §控制接口：
  设备接口类 {AD63F0AF-8B92-47BD-BDB2-64C9F6B812A0}
  IOCTL 0x0022A000
  键盘报告 03 modifiers 00 key1..key6（9 字节）
  鼠标报告 04 buttons dx dy wheel（5 字节）
字段形状只反映"开/关"，不把这些字节搬进脚本——它们是交付给驱动的运行时细节。
"""
from __future__ import annotations

import pytest

from studio.model import AndroidInputSetting, HidInputSetting, InputSetting


# --- 序列化 -----------------------------------------------------------
def test_off_by_default_writes_nothing():
    """老脚本一个字节不变：不开 HID 就没有 input.hid 段。"""
    assert InputSetting().as_dict() == {"mode": "auto"}
    assert InputSetting(hid=HidInputSetting(False)).as_dict() == {"mode": "auto"}


def test_enabled_writes_flag():
    assert InputSetting(hid=HidInputSetting(True)).as_dict() == {
        "mode": "auto", "hid": {"enabled": True}}


def test_roundtrip():
    setting = InputSetting.from_dict({"mode": "send", "hid": {"enabled": True}})
    assert setting.mode == "send"
    assert setting.hid is not None and setting.hid.enabled is True


def test_missing_hid_is_none():
    assert InputSetting.from_dict({"mode": "send"}).hid is None


def test_hid_does_not_disturb_other_segments():
    """三套输入方式是独立的，改一个不影响另两个。"""
    setting = InputSetting(
        mode="post",
        android=AndroidInputSetting("sendevent"),
        hid=HidInputSetting(True),
    )
    out = setting.as_dict()
    assert out["mode"] == "post"
    assert out["android"] == {"mode": "sendevent"}
    assert out["hid"] == {"enabled": True}


def test_unknown_shape_falls_back_to_off():
    """写错形状不该让流程起不来，按"不开"处理。"""
    assert HidInputSetting.from_dict({"enabled": "yes"}).enabled is True
    assert HidInputSetting.from_dict({}).enabled is False
    assert HidInputSetting.from_dict(None).enabled is False


def test_label_mentions_effect():
    assert "HID" in HidInputSetting(True).label()
    assert "不用" in HidInputSetting(False).label()


# --- 对话框 -----------------------------------------------------------
@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _page(app):
    from studio.model import Game
    from studio.page_publish import PublishPage
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    page = PublishPage()
    page.game = game
    return page, game


def test_checkbox_toggles_setting(app):
    page, game = _page(app)
    assert hasattr(page, "chk_hid")
    page.chk_hid.setChecked(True)
    assert game.input_mode.as_dict()["hid"] == {"enabled": True}
    page.chk_hid.setChecked(False)
    assert "hid" not in game.input_mode.as_dict()


def test_checkbox_starts_unchecked(app):
    page, _game = _page(app)
    assert page.chk_hid.isChecked() is False


def test_hint_warns_about_driver(app):
    """开了要提醒"目标机器得先装驱动"——studio 不替你装。"""
    page, _game = _page(app)
    page.chk_hid.setChecked(True)
    assert "驱动" in page.hid_hint.text()
