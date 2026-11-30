"""键名校验：同一件事只报一次，并且每条都告诉用户怎么修。

用户报过：发布页显示「3 个错误」，其中两条其实是同一个问题
（`main_back_arrow` 不在坐标表 / keymap 里没有这个键位）。
重复报错让用户以为有两个毛病，实际只有一个。
"""

from __future__ import annotations

from studio.model import (Block, Game, KeyBinding, Match, Step,
                          is_placeholder_key)


def _game(**kw):
    game = Game(key="t", name="测试", width=1280, height=720, **kw)
    from studio.model import Flow

    game.flows.append(Flow(key="main"))
    return game


def _key_block(game, key, by="key", block_key="bk", label="按坐标键"):
    game.blocks.append(Block(key=block_key, label=label, steps=[
        Step(name="按", action="tap", match=Match(by=by, key=key))]))
    return game.block_by_key(block_key)


def _errors_for(game, needle):
    return [i for i in game.validate()
            if i.level == "error" and needle in i.message]


def test_missing_coord_key_is_reported_once():
    """同一个缺失键只报一条——以前 _validate_known_keys 和逐步骤检查各报一条。"""
    game = _game()
    game.coord_keys["shop"] = [10, 20]
    _key_block(game, "nope")
    hits = _errors_for(game, "nope")
    assert len(hits) == 1, [i.message for i in hits]


def test_missing_coord_key_lists_available_names():
    game = _game()
    game.coord_keys["shop"] = [10, 20]
    game.coord_keys["bag"] = [30, 40]
    _key_block(game, "nope")
    hits = _errors_for(game, "nope")
    assert hits and "shop" in hits[0].message and "bag" in hits[0].message


def test_placeholder_key_gets_its_own_actionable_message():
    """占位符不是"填错了名字"，要说"这里还没配"。"""
    assert is_placeholder_key("<改成坐标表里的键名>")
    assert not is_placeholder_key("main_back_arrow")

    game = _game()
    game.coord_keys["shop"] = [10, 20]
    _key_block(game, "<改成坐标表里的键名>")
    issues = [i for i in game.validate() if i.level == "error"
              and "按坐标键" in i.where]
    assert len(issues) == 1, [i.message for i in issues]
    assert "占位符" in issues[0].message
    assert "按键映射" in (issues[0].hint or ""), "要告诉用户去哪配"


def test_press_key_not_in_table_reports_this_game_keys_only():
    """可用列表只列这个游戏的键盘键，不把内置键刷屏。"""
    game = _game()
    game.keys.append(KeyBinding(action="bag", kind="key", key="b"))
    _key_block(game, "nothere", by="press")
    warns = [i for i in game.validate() if i.level == "warn" and "nothere" in i.message]
    assert len(warns) == 1
    assert "bag" in warns[0].message
    # 内置键不该挤进"可用"列表
    assert "pgup" not in warns[0].message.split("这个游戏配好的键盘键")[1]


def test_builtin_press_key_does_not_warn():
    """esc / back 这些引擎内置键不用配，填了不该报警。"""
    game = _game()
    game.keys.append(KeyBinding(action="bag", kind="key", key="b"))
    _key_block(game, "esc", by="press")
    assert not [i for i in game.validate() if "esc" in i.message]


def test_reported_once_per_block():
    """同一块积木里两处引用同一个坏键名，也只报一条。"""
    game = _game()
    game.coord_keys["shop"] = [10, 20]
    game.blocks.append(Block(key="two", label="两块", steps=[
        Step(name="a", action="tap", match=Match(by="key", key="nope")),
        Step(name="b", action="tap", match=Match(by="key", key="nope")),
    ]))
    hits = _errors_for(game, "nope")
    assert len(hits) == 1


def test_valid_keymap_passes_clean():
    game = _game()
    game.coord_keys["shop"] = [10, 20]
    _key_block(game, "shop")
    assert not [i for i in game.validate() if "shop" in i.message]
