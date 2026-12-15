import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt, QPoint
from PySide6.QtGui import QImage, QColor
from PySide6.QtWidgets import QApplication, QDialogButtonBox
from PySide6.QtTest import QTest
from studio.model import Game, Flow
from studio.presets import install_presets
from studio.dialogs import FlowItemDialog
from studio.publish import game_to_flow_json, game_from_flow_json
from studio.redaction_editor import RedactionDialog


def test_region_menu_targets_clicked_row_and_pastes_across_images():
    from PySide6.QtWidgets import QMenu
    from studio.redaction_editor import BatchRedactionDialog, shot_targets
    app = QApplication.instance() or QApplication([])
    game = Game(key="fixture", name="Game", width=1280, height=720)
    install_presets(game, keys=["shot_one"])
    game.flows = [Flow(key="full", items=[
        dict(id=str(i), kind="block", block="shot_one", overrides={"file": f"pic{i}.png"})
        for i in range(2)])]
    d = BatchRedactionDialog(game, shot_targets(game))
    d.show()
    app.processEvents()
    d.add([127, 11, 188, 47])
    d.strength.setValue(24)
    d.add([220, 300, 330, 350])
    assert d.rows.currentRow() == 1
    d.rows.customContextMenuRequested.emit(d.rows.visualItemRect(d.rows.item(0)).center())
    app.processEvents()
    menu = QApplication.activePopupWidget()
    assert isinstance(menu, QMenu) and d.rows.currentRow() == 0
    assert not d.region_actions["up"].isEnabled()
    assert not d.region_actions["paste"].isEnabled()
    QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(d.region_actions["copy"]).center())
    app.processEvents()
    assert d.copied_region["strength"] == 24
    d.region_actions["focus"].trigger()
    assert d.preview.scale() > 1
    d.shots.setCurrentRow(1)
    d.rows.customContextMenuRequested.emit(QPoint(10, 10))
    app.processEvents()
    menu = QApplication.activePopupWidget()
    assert d.region_actions["delete"] not in menu.actions()
    QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(d.region_actions["paste"]).center())
    app.processEvents()
    assert d.regions == [d.copied_region]
    assert d.regions[0]["region"] == [127, 11, 188, 47]
    d.rows.setFocus()
    QTest.keyClick(d.rows, Qt.Key_D, Qt.ControlModifier)
    assert d.regions[1]["region"] == [143, 27, 204, 63]
    d.region_actions["up"].trigger()
    assert d.rows.currentRow() == 0 and d.regions[0]["region"][0] == 143
    QTest.keyClick(d.rows, Qt.Key_Delete)
    assert len(d.regions) == 1
    d.coords[0].setValue(112)
    assert d.copied_region["region"][0] == 127
    d.shots.setCurrentRow(0)
    assert d.regions[0]["region"][0] == 127 and len(d.regions) == 2
    d.reject()
    d.deleteLater()


def test_zoom_pan_selection_and_reset():
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QWheelEvent
    from studio.redaction_editor import Preview
    app = QApplication.instance() or QApplication([])
    preview = Preview((1280, 720), None)
    preview.resize(640, 360)
    preview.show()
    app.processEvents()
    events = []
    preview.selected.connect(events.append)
    assert preview.scale() == .5
    anchor = QPointF(240, 120)
    def scroll(delta):
        event = QWheelEvent(anchor, anchor, QPoint(), QPoint(0, delta), Qt.NoButton,
                            Qt.NoModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(preview, event)
    scroll(120)
    assert preview.scale() == .625
    assert (anchor - preview.bounds().topLeft()) / preview.scale() == QPointF(480, 240)
    scroll(-120)
    assert preview.bounds().topLeft() == QPointF(0, 0)
    preview.set_scale(2.0)
    QTest.mousePress(preview, Qt.RightButton, pos=QPoint(240, 120))
    QTest.mouseMove(preview, QPoint(320, 180))
    QTest.mouseRelease(preview, Qt.RightButton, pos=QPoint(320, 180))
    assert preview.bounds().topLeft() == QPointF(-880, -480)
    assert not events
    QTest.mousePress(preview, Qt.LeftButton, pos=QPoint(200, 160))
    scroll(120)
    QTest.mouseRelease(preview, Qt.LeftButton, pos=QPoint(100, 80))
    assert events == [[490, 280, 540, 320]]
    preview.set_scale(100)
    assert preview.scale() == 8
    preview.set_scale(.01)
    assert preview.scale() == .1 and preview.bounds().center() == QPointF(320, 180)
    preview.fit()
    preview.resize(800, 450)
    app.processEvents()
    assert preview.scale() == .625
    preview.close()


def test_multishot_zoom_buttons_do_not_change_regions():
    from PySide6.QtWidgets import QPushButton
    from studio.redaction_editor import BatchRedactionDialog, shot_targets
    app = QApplication.instance() or QApplication([])
    game = Game(key="fixture", name="Game", width=1280, height=720)
    install_presets(game, keys=["shot_one"])
    game.flows = [Flow(key="full", items=[
        dict(id=str(i), kind="block", block="shot_one", overrides={"file": f"pic{i}.png"})
        for i in range(2)])]
    d = BatchRedactionDialog(game, shot_targets(game))
    d.show()
    app.processEvents()
    image = QImage(2560, 1440, QImage.Format_RGB32)
    image.fill(QColor("red"))
    d.set_sample(image)
    buttons = {b.text(): b for b in d.findChildren(QPushButton)}
    buttons["1:1"].click()
    assert d.zoom_label.text() == "100%"
    buttons["+"].click()
    assert d.zoom_label.text() == "125%"
    buttons["−"].click()
    assert d.preview.scale() == 1
    d.add([500, 300, 520, 320])
    d.style_box.setCurrentIndex(d.style_box.findData("black"))
    assert d.preview.image.pixelColor(1020, 620) == QColor("black")
    assert d.preview.image.pixelColor(1060, 620) == QColor("red")
    before = d.policy()
    buttons["适应"].click()
    assert d.preview.scale() == d.preview.fit_scale()
    assert d.policy() == before
    d.preview.set_scale(4)
    d.shots.setCurrentRow(1)
    assert d.preview.scale() == d.preview.fit_scale()
    assert not d.regions
    d.shots.setCurrentRow(0)
    assert d.policy() == before
    d.reject()
    d.deleteLater()


def test_cross_flow_reference_switch_and_move(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QInputDialog
    from studio.redaction_editor import BatchRedactionDialog, shot_targets
    app = QApplication.instance() or QApplication([])
    game = Game(key="fixture", name="Game", width=800, height=600)
    install_presets(game, keys=["shot_one"])
    game.redaction = {"regions": [{"style": "black", "region": [10, 10, 30, 30]}]}
    names = ["000_xuanzhejuese.png", "02_role_01.png", "02_role_03.png"]
    items = [dict(id=str(i), kind="block", block="shot_one", overrides={"file": n})
             for i, n in enumerate(names)]
    game.flows = [Flow(key="full", items=items[:1]), Flow(key="info", items=items[1:]),
                  Flow(key="test", items=[dict(items[0])])]
    paths = []
    for n in names:
        image = QImage(400, 300, QImage.Format_RGB32)
        image.fill(QColor("red"))
        paths.append(str(tmp_path / n))
        assert image.save(paths[-1])
    d = BatchRedactionDialog(game, shot_targets(game))
    d.scope.setCurrentIndex(2)
    d.shots.setCurrentRow(2)
    d.import_samples(paths)
    assert d.active == 2 and d.preview.image.pixelColor(15, 15) == QColor("black")
    d.files.setCurrentIndex(d.files.findData(paths[1]))
    assert d.active == 1 and d.samples[2] == paths[2]
    d.add([200, 40, 250, 80])
    d.style_box.setCurrentIndex(d.style_box.findData("white"))
    assert d.preview.image.pixelColor(15, 15) == QColor("red")
    assert d.preview.image.pixelColor(230, 50) == QColor("white")
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: ("", False))
    d.files.setCurrentIndex(d.files.findData(paths[0]))
    assert d.active == 1 and d.files.currentData() == paths[1]
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (args[3][0], True))
    d.files.setCurrentIndex(d.files.findData(paths[0]))
    assert d.active == 0 and not d.shots.currentItem().isHidden()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    d.transfer_common()
    assert game.redaction and not d.common and "redaction" not in items[0]
    d.shots.setCurrentRow(2)
    assert not d.preview.outlines and d.preview.image.pixelColor(15, 15) == QColor("red")
    d.accept()
    d.apply_changes()
    result = game_to_flow_json(game)
    assert "redaction" not in result["game"]
    assert result["flows"]["full"]["blocks"][0]["redaction"]["regions"][0]["style"] == "black"
    assert result["flows"]["info"]["blocks"][0]["redaction"]["replace"]
    assert "redaction" not in result["flows"]["info"]["blocks"][1]
    assert "redaction" not in result["flows"]["test"]["blocks"][0]
    d.deleteLater()


def test_scroll_pages_keep_independent_masks():
    from studio.model import Block, Step
    from studio.redaction_editor import BatchRedactionDialog, shot_targets
    app = QApplication.instance() or QApplication([])
    game = Game(key="fixture", name="Game", width=800, height=600)
    game.blocks = [Block(key="bag", steps=[Step(name="bag", action="scroll_shots",
                                               file="bag_{n}.png", scroll_max=3)])]
    item = dict(id="s", kind="block", block="bag")
    game.flows = [Flow(key="full", items=[item])]
    d = BatchRedactionDialog(game, shot_targets(game))
    assert d.shots.count() == 3
    d.add([10, 10, 30, 30])
    d.shots.setCurrentRow(1)
    assert not d.regions
    d.add([60, 20, 90, 40])
    d.accept()
    d.apply_changes()
    game = game_from_flow_json(game_to_flow_json(game))
    game.rescale(1600, 1200)
    d2 = BatchRedactionDialog(game, shot_targets(game))
    assert d2.regions[0]["region"] == [20, 20, 60, 60]
    d2.shots.setCurrentRow(1)
    assert d2.regions[0]["region"] == [120, 40, 180, 80]
    d2.shots.setCurrentRow(2)
    assert d2.regions == []
    d2.accept()
    d2.apply_changes()
    policy = game_to_flow_json(game)["flows"]["full"]["blocks"][0]["redaction"]
    assert set(policy["by_file"]) == {"bag_1.png", "bag_2.png"}
    d.deleteLater()
    d2.deleteLater()


def test_multi_reference_matching_and_publish(tmp_path):
    import json
    from studio.redaction_editor import BatchRedactionDialog, shot_targets
    app = QApplication.instance() or QApplication([])
    game = Game(key="fixture", name="Game", width=800, height=600)
    install_presets(game, keys=["shot_one"])
    items = [dict(id=str(i), kind="block", block="shot_one",
                  overrides={"file": f"tab_{i}.png"}) for i in range(3)]
    game.flows = [Flow(key="full", items=items), Flow(key="other", items=[dict(items[0])])]
    paths = []
    for i, color in enumerate(("red", "green", "blue")):
        image = QImage(400, 300, QImage.Format_RGB32)
        image.fill(QColor(color))
        path = str(tmp_path / f"tab_{i}.png")
        assert image.save(path)
        paths.append(path)
    d = BatchRedactionDialog(game, shot_targets(game))
    d.show()
    app.processEvents()
    d.scope.setCurrentIndex(1)
    d.import_samples(paths[::-1])
    assert d.samples == dict(enumerate(paths))
    assert d.preview.image.pixelColor(100, 100) == QColor("red")
    d.add([10, 20, 100, 200])
    d.style_box.setCurrentIndex(d.style_box.findData("black"))
    d.check_all(Qt.Checked)
    assert d.shots.item(3).checkState() == Qt.Unchecked
    d.copy_checked(False)
    d.shots.setCurrentRow(1)
    assert d.preview.image.pixelColor(50, 50) == QColor("black")
    assert d.preview.image.pixelColor(220, 50) == QColor("green")
    d.add([200, 20, 300, 200])
    d.style_box.setCurrentIndex(d.style_box.findData("white"))
    d.shots.setCurrentRow(2)
    assert d.preview.image.pixelColor(220, 50) == QColor("blue")
    d.shots.setCurrentRow(1)
    assert d.preview.image.pixelColor(220, 50) == QColor("white")
    assert all("redaction" not in item for item in items)
    d.accept()
    d.apply_changes()
    payload = game_to_flow_json(Game.from_dict(game.as_dict()))
    policies = [x["redaction"] for x in payload["flows"]["full"]["blocks"]]
    assert [len(x["regions"]) for x in policies] == [1, 2, 1]
    assert "redaction" not in payload["flows"]["other"]["blocks"][0]
    assert str(tmp_path) not in json.dumps(payload).replace(chr(92)*2, chr(92))
    d.deleteLater()


def test_editor_and_export():
    app = QApplication.instance() or QApplication([])
    game = Game(key="fixture", name="Game", width=800, height=600)
    install_presets(game, keys=["shot_one"])
    item = {"id": "picture", "block": "shot_one", "kind": "block"}
    game.flows = [Flow(key="flow", items=[item])]
    d = RedactionDialog(game, {}, shared=True)
    d.show()
    app.processEvents()
    img = QImage(400, 300, QImage.Format_RGB32)
    img.fill(QColor("red"))
    d.set_sample(img)
    center = d.preview.bounds().center().toPoint()
    QTest.mousePress(d.preview, Qt.LeftButton, pos=center-QPoint(50, 30))
    QTest.mouseRelease(d.preview, Qt.LeftButton, pos=center+QPoint(50, 30))
    assert len(d.regions) == 1
    d.style_box.setCurrentIndex(d.style_box.findData("black"))
    assert d.preview.image.pixelColor(400, 300) == QColor("black")
    game.redaction = d.policy()
    d.close()
    editor = FlowItemDialog(game, item)
    assert "共用 1 处" in editor.redaction_button.text()
    single = RedactionDialog(game, {}, editor)
    single.set_sample(img)
    single.add([10, 20, 130, 70])
    single.style_box.setCurrentIndex(single.style_box.findData("white"))
    assert single.preview.image.pixelColor(400, 300) == QColor("black")
    assert single.preview.image.pixelColor(15, 25) == QColor("white")
    single.replace.setChecked(True)
    assert single.preview.image.pixelColor(400, 300) == QColor("red")
    editor.redaction = single.policy()
    editor.edit_crop.setText("5,10,400,400")
    item.update(editor.result_patch())
    game = Game.from_dict(game.as_dict())
    data = game_to_flow_json(game)
    assert data["game"]["redaction"] == game.redaction
    assert data["flows"]["flow"]["blocks"][0]["overrides"]["crop"] == [5, 10, 400, 400]
    assert data["flows"]["flow"]["blocks"][0]["redaction"] == single.policy()
    game2 = game_from_flow_json(data)
    restored = FlowItemDialog(game2, game2.flows[0].items[0])
    assert restored.edit_crop.text() == "5,10,400,400"
    restored.close()
    assert game2.flows[0].items[0]["redaction"] == single.policy()
    game2.rescale(1600, 1200)
    assert game2.flows[0].items[0]["redaction"]["regions"][0]["region"] == [20, 40, 260, 140]
    assert game2.redaction["regions"][0]["region"] == [v*2 for v in game.redaction["regions"][0]["region"]]
    single.remove()
    assert not single.buttons.button(QDialogButtonBox.Save).isEnabled()
    single.close()
    editor.close()
