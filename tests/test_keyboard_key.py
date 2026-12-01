"""「按键盘键」：engine ``action="key"``，真的发 keyevent，不点屏幕。

用户报「按键映射也是少了按键盘」。

原有三块按键积木 ``action`` 全是 ``tap``——它们的共同点是
"在画面上按坐标点一下"，只是定位方式不同（press 走模拟器键位映射、
key 走坐标表）。**没有一块真的发键盘按键**：

* 模拟器没映射的键，发不出去
* 返回/主页/回车/退格这类系统键，点屏幕点不出来
* 它们都依赖"当前画面在哪"，而按键本不该依赖画面

engine 早就有 ``action="key"``（``runner._run_step`` 里直接
``session.channel.key(step.key)`` → ``adb input keyevent``），
只是一直没有积木用它。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Block, Game  # noqa: E402


def _preset(key: str):
    found = [p for p in presets.PRESETS if p.key == key]
    assert found, f"没有 {key} 这块积木"
    return found[0]


def _game() -> Game:
    return Game(key="t", name="t", width=1280, height=720)


def test_block_exists_in_keys_group():
    assert _preset("keyboard_key").group == "keys"


def test_action_is_key_not_tap():
    """核心断言：必须是真的按键，不是点屏幕。"""
    step = _preset("keyboard_key").build(_game())[0]
    assert step.action == "key"
    assert step.key == "back"


def test_existing_key_presets_are_all_tap():
    """对照：老三块都是 tap。这条固定住现状，免得以后误以为它们能发按键。"""
    for key in ("press_key", "coord_key", "press_with_fallback"):
        step = _preset(key).build(_game())[0]
        assert step.action == "tap", f"{key} 本来就该是 tap"
        assert step.match is not None


def test_engine_accepts_key_action():
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    step = _preset("keyboard_key").build(_game())[0]
    parsed = rules.Step.parse(step.as_dict(), "t")
    assert parsed.action == "key"
    assert parsed.key == "back"


def test_aliases_and_any_keycode_are_supported():
    """别名 + 任意 Android keycode 都要能过（白名单已放开）。

    ``channels.key`` 底层是 ``alias.get(code, code)`` → ``adb input keyevent``，
    本来就支持全部 keycode；以前 ``rules.py`` 那个写死的 4 项白名单
    让"按菜单键(82)""按最近任务(187)"根本配不出来。
    """
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    preset = _preset("keyboard_key")
    base = preset.build(_game())[0].as_dict()

    for good in ("back", "home", "enter", "del", 3, 4, 66, 67, 82, 187, 24, 26):
        assert rules.Step.parse({**base, "key": good}, "t").key == good

    # 越界或写错的仍然要拒绝——放开不等于不校验
    for bad in (-1, 301, "menu", True, None):
        with pytest.raises(rules.RuleError):
            rules.Step.parse({**base, "key": bad}, "t")


def test_key_is_overridable_per_flow_item():
    """按哪个键必须能在流程项里改，否则每换一个键都得复制积木。"""
    preset = _preset("keyboard_key")
    block = Block(key="keyboard_key", label=preset.label,
                  steps=preset.build(_game()))
    assert "key" in presets.overridable_params(block)


def test_installing_does_not_add_errors():
    """装进游戏后不能新增 error（否则推送会被拦）。"""
    preset = _preset("keyboard_key")
    game = _game()
    game.blocks = [Block(key="keyboard_key", label=preset.label,
                         steps=preset.build(game))]
    assert [i for i in game.errors() if "按键盘键" in i.where] == []
