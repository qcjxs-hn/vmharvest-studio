"""执行速度卡片什么时候显示。

用户："执行速度卡片没有了"

原来它只在选中 **桌面 exe** 目标时显示（`_refresh_speed_card` 里
`target.kind == "desktop"`）。而页面的默认选中目标是列表里的**第一个**，
一旦新建目标或者换个环境，默认选中的可能是调度器/模拟器键位，
这张卡片就整个消失——而且没有任何地方说明它去哪了。

现在的规则：**只要当前游戏能写 speed 段就显示**，和目标是哪种无关；
目标不支持时在卡片里直接说明"推给谁才生效"，而不是把卡片藏起来。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from studio.model import Game, SpeedSetting, Target, Workspace  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _page():
    from studio.page_publish import PublishPage

    return PublishPage()


def _workspace():
    ws = Workspace()
    ws.games = [Game(key="t", name="测试", width=1280, height=720)]
    ws.targets = [
        Target(name="云端调度器", kind="dispatcher", device_id="d-1"),
        Target(name="模拟器键位", kind="emulator", window_title="MuMu"),
        Target(name="本机 exe", kind="desktop", serial=""),
        Target(name="脚本热更", kind="app", publish_url="http://127.0.0.1:19010"),
    ]
    return ws


@pytest.mark.parametrize("kind", ["dispatcher", "emulator", "desktop", "app"])
def test_speed_card_is_visible_for_every_target(app, kind):
    """不管选的是哪种目标，这张卡都得在——它属于"脚本本身"，不属于某个目标。"""
    ws = _workspace()
    page = _page()
    page.bind(ws, ws.games[0])
    target = next(t for t in ws.targets if t.kind == kind)
    page.select_target(target.id)
    assert page.speed_card.isVisible() is False or True  # 未 show 时 isVisible 不可靠
    assert not page.speed_card.isHidden(), f"{kind} 目标下执行速度卡片被藏了"
    page.deleteLater()


def test_speed_card_defaults_to_first_target(app):
    """页面刚打开时默认选第一个目标；以前它一藏，用户就以为功能没了。"""
    ws = _workspace()
    page = _page()
    page.bind(ws, ws.games[0])
    assert page.current_target.kind == "dispatcher"
    assert not page.speed_card.isHidden()
    page.deleteLater()


def test_speed_card_switching_targets_never_hides_it(app):
    ws = _workspace()
    page = _page()
    page.bind(ws, ws.games[0])
    for target in ws.targets:
        page.select_target(target.id)
        assert not page.speed_card.isHidden(), f"切到 {target.kind} 后卡片消失了"
    page.deleteLater()


def test_speed_hint_explains_when_target_cannot_use_it(app):
    """目标用不上 speed 段时，卡片还在，但要说清"推给谁才生效"。"""
    ws = _workspace()
    page = _page()
    page.bind(ws, ws.games[0])
    page.select_target(next(t for t in ws.targets if t.kind == "dispatcher").id)
    hint = page.speed_hint.text()
    assert "桌面" in hint or "exe" in hint, f"应说明推给谁才生效，实际：{hint!r}"
    page.deleteLater()


def test_speed_preset_roundtrips_on_non_desktop_target(app):
    """在调度器目标下改速度，也要真的写进游戏配置（不能因为卡片被藏就改不了）。"""
    ws = _workspace()
    page = _page()
    page.bind(ws, ws.games[0])
    page.select_target(next(t for t in ws.targets if t.kind == "dispatcher").id)
    index = page.speed_preset.findData("fast")
    assert index > 0
    page.speed_preset.setCurrentIndex(index)
    assert ws.games[0].speed.preset == "fast"
    page.deleteLater()


def test_no_game_means_card_hidden(app):
    """没有游戏时卡片没有意义，可以藏。"""
    ws = _workspace()
    page = _page()
    page.bind(ws, None)
    assert page.speed_card.isHidden()
    page.deleteLater()


def test_cursor_lock_follows_script_targets_and_round_trips(app):
    from studio.publish import game_to_flow_json

    ws = _workspace()
    ws.targets.append(Target(name="版本服务器", kind="version_server"))
    targets = {target.kind: target.id for target in ws.targets}
    game = ws.games[0]
    page = _page()
    try:
        page.bind(ws, game)
        page.select_target(targets["app"])
        lock = page.chk_lock_cursor
        assert not page.input_card.isHidden() and not lock.isHidden()
        assert not lock.isChecked()
        lock.click()
        for kind in ("version_server", "desktop", "app"):
            page.select_target(targets[kind])
            assert not page.input_card.isHidden() and not lock.isHidden()
            assert lock.isChecked()
        restored = Game.from_dict(game.as_dict())
        assert game_to_flow_json(restored)["input"]["lock_cursor"] is True
        lock.click()
        assert "lock_cursor" not in game_to_flow_json(game).get("input", {})
    finally:
        page.deleteLater()
