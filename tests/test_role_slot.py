import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialogButtonBox, QLineEdit, QSpinBox

from studio.dialogs import FlowItemDialog
from studio.model import Flow, Game
from studio.presets import install_presets
from studio.publish import game_to_flow_json


def test_role_slot_picker_and_instance_export(monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game(key="example", width=800, height=600)
    install_presets(game, keys=["select_slot"])
    item = {"id": "select", "kind": "block", "block": "select_slot"}
    flow = Flow(key="flow", items=[item])
    game.flows = [flow]
    monkeypatch.setattr("studio.dialogs._pick_with_move", lambda *_: [40, 60, 640, 300])
    editor = FlowItemDialog(game, item)
    def configure():
        dlg = app.activeModalWidget()
        from PySide6.QtWidgets import QPushButton
        next(b for b in dlg.findChildren(QPushButton) if b.text() == "拾取").click()
        combo = dlg.findChild(QComboBox)
        combo.setCurrentIndex(combo.findData("vertical"))
        dlg.findChild(QSpinBox).setValue(4)
        dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
    QTimer.singleShot(0, configure)
    editor.recipe_options.click()
    item.update(editor.result_patch())
    expected = {"region": [40, 60, 640, 300], "reference": [800, 600],
                "direction": "vertical", "count": 4, "field": "role_slot"}
    assert game_to_flow_json(game)["flows"]["flow"]["blocks"][0]["overrides"]["options"] == expected
    game.rescale(1600, 900)
    reopened = FlowItemDialog(game, item)
    readings = []
    def inspect():
        dlg = app.activeModalWidget()
        readings.extend(w.text() for w in dlg.findChildren(QLineEdit))
        dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
    QTimer.singleShot(0, inspect)
    reopened.recipe_options.click()
    assert "80,90,1280,450" in readings
    options = reopened.result_patch()["overrides"]["options"]
    assert options == {**expected, "region": [80, 90, 1280, 450], "reference": [1600, 900]}
    editor.close()
    reopened.close()


def test_slot_confirmation_settings_and_scaling():
    import pytest
    from PySide6.QtWidgets import QDialog
    from studio.slot_editor import SlotGuardEditor

    app = QApplication.instance() or QApplication([])
    owner = QDialog()
    game = Game(key="example", width=800, height=600)
    editor = SlotGuardEditor(owner, game, {})
    assert editor.values() == {}
    editor.mode.setCurrentIndex(editor.mode.findData("change"))
    editor.retries.setValue(1)
    with pytest.raises(ValueError, match="就绪文字"):
        editor.values()
    editor.ready.setText("进入")
    editor.ready_area.setText("10,10,30,30")
    editor.confirm_area.setText("100,100,180,200")
    opts = editor.values()
    assert opts["mode"] == "change" and opts["retries"] == 1
    game.rescale(1600, 900)
    reopened = SlotGuardEditor(owner, game, {"guard": opts, "reference": [800, 600]})
    assert reopened.values() == dict(opts, ready_region=[20, 15, 60, 45],
                                     confirm_region=[200, 150, 360, 300])
    owner.close()
