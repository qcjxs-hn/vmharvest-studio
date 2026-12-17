"""input.android 段：让写脚本的人在 studio 里选手机端的注入方式。

背景：exe 和 app 的"操作模式"是**两套东西**——

* exe：`input.mode` = send / post / auto（SendInput 还是 PostMessage）
* app：用 input 命令 / sendevent / uinput

`auto` 两边都有但含义完全不同，所以分两段写：`input` 给 exe，
`input.android` 给 app。塞进同一个 mode 会打架。

只列**实测能用**的四种。别的路子（UiAutomation.injectInputEvent、
无障碍手势、scrcpy --input、ADB 端口转发）要么没测、要么不适用、
要么已放弃（软件渲染下 canTakeScreenshot 失败），列出来只会让人选了跑不通。
"""
from __future__ import annotations

import pytest

from studio.model import AndroidInputSetting, InputSetting


# --- exe / app 两段互不干扰 -------------------------------------------
def test_default_writes_nothing_extra():
    """老脚本一个字节都不变。"""
    assert InputSetting().as_dict() == {"mode": "auto"}


def test_android_default_auto_is_not_written():
    """app 默认就是 auto，写出来等于给老脚本塞新东西。"""
    assert AndroidInputSetting("auto").as_dict() == {}
    assert InputSetting(android=AndroidInputSetting("auto")).as_dict() == {"mode": "auto"}


def test_exe_mode_untouched_by_android():
    setting = InputSetting(mode="send", android=AndroidInputSetting("sendevent"))
    assert setting.as_dict() == {"mode": "send", "android": {"mode": "sendevent"}}


def test_android_mode_untouched_by_exe():
    setting = InputSetting(mode="post", android=AndroidInputSetting("shell"))
    assert setting.as_dict()["mode"] == "post"
    assert setting.as_dict()["android"] == {"mode": "shell"}


def test_both_auto_is_indistinguishable_from_old():
    assert InputSetting(android=AndroidInputSetting("auto")).as_dict() == {"mode": "auto"}


# --- 只列真正能用的 ---------------------------------------------------
def test_only_usable_modes():
    assert set(AndroidInputSetting.MODES) == {"auto", "shell", "sendevent", "uinput"}


@pytest.mark.parametrize("mode", ["shell", "sendevent", "uinput", "auto"])
def test_each_mode_roundtrips(mode):
    setting = AndroidInputSetting(mode)
    assert AndroidInputSetting.from_dict(setting.as_dict()).mode == mode


def test_every_mode_has_label_and_hint():
    for mode in AndroidInputSetting.MODES:
        assert AndroidInputSetting.LABELS.get(mode), mode
        assert AndroidInputSetting.HINTS.get(mode), mode


def test_unknown_mode_falls_back_to_auto():
    """脚本里多一个不认识的值不该让流程起不来。"""
    assert AndroidInputSetting.from_dict({"mode": "scrcpy"}).mode == "auto"


def test_unimplemented_modes_are_rejected():
    """没测过/不适用的写法不能被当成有效值。"""
    for bad in ("uiautomation", "accessibility", "scrcpy", "adb", "keyboard"):
        assert AndroidInputSetting.from_dict({"mode": bad}).mode == "auto"


# --- 整段读回 ---------------------------------------------------------
def test_input_from_dict_reads_android():
    setting = InputSetting.from_dict({"mode": "send", "android": {"mode": "uinput"}})
    assert setting.mode == "send"
    assert setting.android is not None and setting.android.mode == "uinput"


def test_input_from_dict_without_android():
    setting = InputSetting.from_dict({"mode": "post"})
    assert setting.android is None


def test_label_is_human_readable():
    assert "sendevent" in AndroidInputSetting("sendevent").label().lower() or \
           "触摸设备" in AndroidInputSetting("sendevent").label()


def test_click_timing_roundtrip_independent_of_natural_click():
    setting = InputSetting(mode="send", hover_ms=200, contact_ms=250)
    data = setting.as_dict()
    assert data["hover_ms"] == 200 and data["contact_ms"] == 250
    back = InputSetting.from_dict(data)
    assert (back.hover_ms, back.contact_ms) == (200, 250)
    assert InputSetting().as_dict() == {"mode": "auto"}
