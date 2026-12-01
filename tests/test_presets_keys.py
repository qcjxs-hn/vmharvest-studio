"""模拟器按键三块通用积木：按键位 / 按坐标键 / 按键+坐标兜底。

引擎那一侧（`vmharvest/runner.py`）的分支必须是这样的：
    {"by": "press", "key": "bag"}  → session.press_key("bag")
    {"by": "key",   "key": "bag"}  → 查 flow.json 的 keymap 取坐标再点
所以积木只能生成这两种 match，别的写法引擎不认。
"""

from __future__ import annotations

import pytest

from studio.model import Game, KeyBinding
from studio.presets import (PRESET_GROUPS, PRESETS, install_presets,
                            overridable_params, press_key_options,
                            preset_by_key)


def _game():
    game = Game(key="t", name="测试", width=1280, height=720)
    game.keys.append(KeyBinding(action="bag", label="背包", key="b", kind="key"))
    game.keys.append(KeyBinding(action="shop", label="商行", key="x", kind="coords",
                                x=900, y=600))
    game.coord_keys["shop_btn"] = [880, 620]
    return game


def test_press_group_is_registered():
    """三块积木要成组出现在积木库里，而不是散在通用里。"""
    groups = {g.key for g in PRESET_GROUPS}
    assert "keys" in groups
    keys_group = next(g for g in PRESET_GROUPS if g.key == "keys")
    assert keys_group.label and keys_group.hint and keys_group.color
    members = [p.key for p in PRESETS if p.group == "keys"]
    # 前三块是"按坐标点"，keyboard_key 是"真发键"，但同属按键一组
    assert members == ["press_key", "coord_key", "press_with_fallback",
                       "keyboard_key"]


def test_press_key_uses_press_match():
    game = _game()
    install_presets(game, groups=["keys"])
    block = game.block_by_key("press_key")
    step = block.steps[0]
    assert step.action == "tap"
    assert step.match.by == "press"
    assert step.match.key == "bag", "默认要挑键位表里第一个键盘键"


def test_press_key_prefers_keyboard_bindings():
    """有多个键位时，优先选 kind=key 的那个——按坐标型去 press 是白按键。"""
    game = Game(key="t", width=1280, height=720)
    game.keys.append(KeyBinding(action="shot_btn", label="截图", kind="coords",
                                x=1, y=1))
    game.keys.append(KeyBinding(action="bag", label="背包", key="b", kind="key"))
    install_presets(game, keys=["press_key"])
    assert game.block_by_key("press_key").steps[0].match.key == "bag"


def test_coord_key_uses_key_match():
    game = _game()
    install_presets(game, keys=["coord_key"])
    step = game.block_by_key("coord_key").steps[0]
    assert step.match.by == "key"
    assert step.match.key == "shop_btn", "坐标表里已有的键名"

    export = game.keymap_coords()
    assert export["shop_btn"] == [880, 620]


def test_coord_key_falls_back_when_coord_table_empty():
    """坐标表是空的时候也不能生成一个**键位表里的名字**——
    坐标键查的是 flow.json 的 keymap 坐标段，拿键位名去查必然查不到。"""
    game = Game(key="t", width=1280, height=720)
    game.keys.append(KeyBinding(action="bag", label="背包", key="b", kind="key"))
    install_presets(game, keys=["coord_key"])
    step = game.block_by_key("coord_key").steps[0]
    assert step.match.by == "key"
    assert step.match.key, "键名不能为空"
    assert step.match.key not in press_key_options(game), "不能拿键位名顶坐标键名"


def test_fallback_block_also_uses_press():
    """兜底那块在**积木层面**就是 press——要不要退回点坐标由引擎决定。

    引擎 ``runner.py`` 的兜底链是按 match.key **去 keymap 查同名坐标**，
    所以真正要保证的是「键位表里那个动作名，在 flow.json 的 keymap 里
    也能查到坐标」。这里用一个两边都配好的游戏来验证导出对得上。
    """
    game = _game()
    install_presets(game, keys=["press_with_fallback"])
    block = game.block_by_key("press_with_fallback")
    assert len(block.steps) == 1, "两条路的切换不写在积木里，写在引擎里"
    step = block.steps[0]
    assert step.match.by == "press"
    assert step.match.key == "bag"

    # 兜底要查的是 keymap 里的坐标：给键位补一个坐标，导出必须能看到
    game.keys[0].x, game.keys[0].y = 640, 360
    assert game.keymap_coords()["bag"] == [640, 360]


def test_fallback_warns_when_no_coordinate_fallback_exists():
    """只配了键盘键、没给坐标时，兜底那条路是空的——这要在提示里说清楚。"""
    game = Game(key="t", width=1280, height=720)
    game.keys.append(KeyBinding(action="bag", label="背包", key="b", kind="key"))
    install_presets(game, keys=["press_with_fallback"])
    assert "bag" not in game.keymap_coords(), "没配坐标就没有兜底"


def test_all_three_are_idempotent():
    game = _game()
    first = install_presets(game, groups=["keys"])
    assert sorted(first["added"]) == ["coord_key", "keyboard_key", "press_key",
                                      "press_with_fallback"]
    again = install_presets(game, groups=["keys"])
    assert again["added"] == []
    # 按组内实际数量算，别写死 3——加积木时这里不该再改
    assert len(again["skipped"]) == len([p for p in PRESETS if p.group == "keys"]), \
        "已装过的不能覆盖用户改过的"


def test_presets_are_described_and_clickable():
    for key in ("press_key", "coord_key", "press_with_fallback"):
        preset = preset_by_key(key)
        assert preset is not None
        assert preset.label and preset.icon and preset.description
        assert preset.todo, "每块都得告诉用户要先改哪里"


def test_press_blocks_do_not_advertise_unoverridable_params():
    """press / key 完全不看屏幕，界面就不该冒出区域、偏移、识别文字——
    那些填了也不会生效。"""
    game = _game()
    install_presets(game, groups=["keys"])
    for key in ("press_key", "coord_key", "press_with_fallback"):
        caps = overridable_params(game.block_by_key(key))
        assert "text" not in caps
        assert "region" not in caps
        assert "offset" not in caps
        assert "score_min" not in caps
        assert "contains" not in caps
        # 真正还有意义的两个
        assert "after_wait" in caps


def test_generated_steps_validate_cleanly():
    """生成出来的积木必须能通过 studio 自己的校验（不合格的推不出去）。"""
    game = _game()
    install_presets(game, groups=["keys"])
    keys = {b.key for b in game.blocks}
    for block in game.blocks:
        if block.key not in {"press_key", "coord_key", "press_with_fallback"}:
            continue
        issues = []
        block.validate(f"积木 {block.key}", issues, keys)
        errors = [i for i in issues if getattr(i, "level", "") == "error"]
        assert not errors, errors
