from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from studio import dialogs
from studio import main_window
from studio.model import Block, Game, Match, Step
from studio.presets import preset_by_key


def _game_with_ocr_click():
    app = QApplication.instance() or QApplication([])
    game = Game()
    game.width, game.height = 1280, 720
    game.blocks = [preset_by_key("ocr_click").to_block(game)]
    return app, game


def test_fragment_member_can_edit_click_offset_and_keeps_after_wait(monkeypatch):
    app, game = _game_with_ocr_click()
    entry = {
        "block": "ocr_click",
        "label": "点退出游戏",
        "overrides": {"text": "退出游戏", "timeout": 8, "after_wait": 1.0},
        "on_missing": "stop",
    }
    members = [entry]

    real_dialog = main_window.FlowItemDialog

    class Wrapper(real_dialog):
        def exec(self):
            self.spin_ovr_off_y.setValue(-24)
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(main_window, "FlowItemDialog", Wrapper)
    assert main_window.edit_fragment_member(game, members, 0)
    edited = members[0]
    assert edited["overrides"]["offset"] == [0, -24]
    assert edited["overrides"]["after_wait"] == 1.0
    assert "after_wait" not in edited
    assert edited["label"] == "点退出游戏"
    assert edited["on_missing"] == "stop"


def test_logout_fragment_dialog_exposes_edit_buttons(monkeypatch):
    app = QApplication.instance() or QApplication([])
    from studio.main_window import MainWindow

    window = MainWindow()
    game = window._current_game()
    game.fragments["logout"] = [
        {"block": "ocr_click", "label": "点退出游戏",
         "overrides": {"text": "退出游戏", "timeout": 8, "after_wait": 1.0},
         "on_missing": "stop"},
    ]
    captured = {}

    def fake_exec(dialog):
        if dialog.windowTitle().startswith("编辑片段 @"):
            captured["buttons"] = [button.text() for button in dialog.findChildren(QPushButton)]
            return QDialog.DialogCode.Rejected
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    window.edit_fragment("logout")
    assert "编辑" in captured["buttons"]
    window.close()
    app.processEvents()


def test_shot_crop_area_has_a_pick_button(monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game()
    game.width, game.height = 1280, 720
    block = Block(
        key="shot_generic", label="截一张业务图（通用）",
        steps=[Step(name="截图", action="shot", match=Match(by="ocr", text="背包"),
                    file="00_bag.png")],
    )
    game.blocks = [block]
    dialog = dialogs.FlowItemDialog(game, {"id": "i", "block": "shot_generic"})
    row = dialog.edit_crop.parentWidget()
    pick = next(button for button in row.findChildren(QPushButton) if button.text() == "拾取")
    monkeypatch.setattr(dialogs, "_pick_with_move", lambda _dialog, _game: [10, 20, 300, 400])
    pick.click()
    assert dialog.edit_crop.text() == "10,20,300,400"
    dialog.deleteLater()
    app.processEvents()


def test_masks_pick_appends_and_converts_after_crop(monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game()
    game.width, game.height = 1280, 720
    block = Block(
        key="shot_generic", label="截一张业务图（通用）",
        steps=[Step(name="截图", action="shot", match=Match(by="ocr", text="背包"),
                    file="00_bag.png")],
    )
    game.blocks = [block]
    dialog = dialogs.FlowItemDialog(game, {"id": "i", "block": "shot_generic"})
    row = dialog.edit_masks.parentWidget()
    pick = next(button for button in row.findChildren(QPushButton) if button.text() == "拾取")
    dialog.edit_crop.setText("100,100,500,500")
    monkeypatch.setattr(dialogs, "_pick_with_move", lambda _dialog, _game: [120, 130, 200, 250])
    pick.click()
    assert dialog.edit_masks.text() == "20,30,100,150"
    monkeypatch.setattr(dialogs, "_pick_with_move", lambda _dialog, _game: [10, 20, 30, 40])
    dialog.edit_crop.clear()
    pick.click()
    assert dialog.edit_masks.text() == "20,30,100,150; 10,20,30,40"
    dialog.deleteLater()
    app.processEvents()


def test_block_match_region_also_has_a_pick_button(monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game()
    game.width, game.height = 1280, 720
    editor = dialogs.MatchEditor(game)
    editor.bind(Match(by="ocr", text="确定", region=[1, 2, 3, 4]))
    row = editor.region.parentWidget()
    pick = next(button for button in row.findChildren(QPushButton) if button.text() == "拾取")
    monkeypatch.setattr(dialogs, "_pick_with_move", lambda _dialog, _game: [11, 22, 33, 44])
    pick.click()
    assert editor.region.text() == "11,22,33,44"
    editor.deleteLater()
    app.processEvents()
