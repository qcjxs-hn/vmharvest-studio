"""校验结果必须跟着「推送哪个游戏」走。

用户："检测结果应该是每个游戏对应的"

根因：主窗口在「流程改了 / 积木改了 / 键位改了」这些时机**直接**调
publish_page.refresh_validation()，不会先更新 page.game。于是面板里
显示的还是上一个游戏的校验结果——改 A、看 B。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from studio.model import Block, Flow, Game, Match, Step, Target, Workspace  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _game(key, name, broken=False, width=1280):
    """造一个游戏；``broken=False`` 时**必须是零错误的**——
    否则「好游戏也报错」会让这条测试变成废测试（验证不了"切游戏结果变了"）。"""
    game = Game(key=key, name=name, width=width, height=720)
    game.coord_keys["ok_key"] = [100, 200]
    flow = Flow(key="main", label=name)
    game.flows.append(flow)
    if broken:
        # 引用一个坐标表里没有的键名 → 必定报 error
        game.blocks.append(Block(key="bad", label="坏积木", steps=[
            Step(name="按", action="tap", match=Match(by="key", key="nothere"))]))
    else:
        game.blocks.append(Block(key="fine", label="正常积木", steps=[
            Step(name="按", action="tap", match=Match(by="key", key="ok_key"))]))
    flow.items.append({"id": "i1", "block": game.blocks[-1].key})
    return game


def _setup():
    from studio.page_publish import PublishPage

    ws = Workspace()
    good = _game("good", "好游戏")
    bad = _game("bad", "坏游戏", broken=True)
    ws.games = [good, bad]
    page = PublishPage()
    page.bind(ws, good)
    return page, good, bad


def _shown_errors(page) -> int:
    """面板上那个「N 错误」胶囊里的数字。

    注意胶囊挂在 ``issues_layout.addWidget(holder)`` 那个临时 QWidget 下面，
    不一定是 issues_host 的直接子控件——所以这里按**文本**在全页找。
    """
    from studio.widgets import Pill

    for pill in page.findChildren(Pill):
        text = pill.text()
        if text.endswith("错误") and text.split()[0].isdigit():
            return int(text.split()[0])
    return -1


def test_validation_follows_the_push_game_dropdown(app):
    """切到哪个游戏，就校验哪个游戏。"""
    page, good, bad = _setup()
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(bad.id))
    page.refresh_validation()
    assert _shown_errors(page) >= 1, "坏游戏有问题，应当显示出来"

    page.f_push_game.setCurrentIndex(page.f_push_game.findData(good.id))
    page.refresh_validation()
    assert _shown_errors(page) == 0
    page.deleteLater()


def test_validation_does_not_use_a_stale_game_reference(app):
    """主窗口改完 A 游戏直接调 refresh_validation，不能显示 B 的结果。"""
    page, good, bad = _setup()
    # 模拟"页面已切到 good，但 self.game 还停在 bad"
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(good.id))
    page.game = bad
    page.refresh_validation()
    assert _shown_errors(page) == 0, "结果显示的是旧游戏的错误"
    page.deleteLater()


def test_switching_game_changes_the_result(app):
    page, good, bad = _setup()
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(bad.id))
    page._on_push_game_changed()
    assert _shown_errors(page) >= 1
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(good.id))
    page._on_push_game_changed()
    assert _shown_errors(page) == 0
    page.deleteLater()


def test_finished_push_respects_the_current_game_and_pending_notes(app):
    from studio.page_publish import PushWorker
    from studio.publish import PushResult

    page, good, bad = _setup()
    target = Target(kind="dispatcher")
    page.ws.targets = [target]
    page.bind(page.ws, good)
    assert page.btn_push.isEnabled()
    page.worker = PushWorker(page.ws, good, target, "", True, False, notes="第一版")
    page.refresh_validation()
    assert not page.btn_push.isEnabled()
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(bad.id))
    page.f_notes.setText("第二个游戏的备注")
    result = PushResult(ok=True, version="1.2.3")
    page._on_finished(True, result)
    assert not page.btn_push.isEnabled()
    assert page.f_notes.text() == "第二个游戏的备注"
    page.shutdown()


def test_panel_names_which_game_is_being_checked(app):
    """面板上要写清是哪个游戏——多个游戏时才知道这批问题是谁的。"""
    page, good, bad = _setup()
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(bad.id))
    page.refresh_validation()
    texts = [w.text() for w in page.issues_host.findChildren(QLabel)]
    assert "坏游戏" in texts, texts[:6]
    page.deleteLater()


def test_issues_from_other_game_are_not_shown(app):
    """坏游戏的错误里那个键名，不该出现在好游戏的校验面板里。"""
    page, good, bad = _setup()
    page.f_push_game.setCurrentIndex(page.f_push_game.findData(good.id))
    page.refresh_validation()
    texts = " ".join(w.text() for w in page.issues_host.findChildren(QLabel))
    assert "nothere" not in texts
    page.deleteLater()
