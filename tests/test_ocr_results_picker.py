from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog

from studio import picker
from studio.model import Block, Flow, Game, Step
from studio.page_ocr_results import FieldDialog, OcrResultsPage
from studio.publish import game_from_flow_json, game_to_flow_json


def test_field_edits_and_reorders_independent_source_regions():
    app = QApplication.instance() or QApplication([])
    game = Game(width=400, height=200)
    editor = FieldDialog(game, dict(fieldKey="level", fieldName="等级", source="start.png",
                                    reference=[200, 100], region=[1, 2, 30, 40]), set(), None)
    editor.add_area()
    editor.source.setCurrentText("role.png")
    editor.region.setText("90,100,120,140")
    editor.move_area(-1)
    editor.accept()
    assert editor.value["source"] == "role.png"
    assert editor.value["fallbackSources"] == [dict(source="start.png", region=[2, 4, 60, 80])]
    game.result_ocr = [editor.value]
    game.rescale(200, 100)
    row = game_from_flow_json(game_to_flow_json(game)).as_dict()["result_ocr"][0]
    assert row["region"] == [45, 50, 60, 70] and row["fallbackSources"][0]["region"] == [1, 2, 30, 40]
    reopened = FieldDialog(game, row, set(), None)
    reopened.area_selector.setCurrentIndex(1)
    assert reopened.source.currentText() == "start.png" and reopened.region.text() == "1,2,30,40"
    reopened.remove_area()
    reopened.accept()
    assert "fallbackSources" not in reopened.value and reopened.value["source"] == "role.png"


def test_empty_return_switch_persists_per_field_and_defaults_off():
    app = QApplication.instance() or QApplication([])
    game = Game()
    editor = FieldDialog(game, dict(fieldKey="pet", fieldName="宠物", source="pet.png"), set(), None)
    assert not editor.return_empty.isChecked()
    editor.return_empty.setChecked(True)
    editor.accept()
    game.result_ocr = [editor.value]
    imported = game_from_flow_json(game_to_flow_json(game))
    again = FieldDialog(imported, imported.result_ocr[0], set(), None)
    assert again.return_empty.isChecked()
    again.return_empty.setChecked(False)
    again.accept()
    assert "returnEmpty" not in again.value


def test_field_reopens_with_local_image_regions_and_selected_cell(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QWidget
    from studio.ocr_item_options import ItemOptions
    from studio import ocr_samples

    app = QApplication.instance() or QApplication([])
    owner = QWidget()
    owner.ws = SimpleNamespace(path=tmp_path / "my-studio.json")
    game = Game(key="example", width=200, height=100)
    row = dict(fieldKey="loot", fieldName="物品", source="bag_{n}.png", kind="text",
               region=[30, 10, 170, 90], reference=[200, 100])
    sample = QImage(200, 100, QImage.Format_RGB32)
    sample.fill(QColor("#2e77a1"))
    filename = tmp_path / "bag_2.png"
    assert sample.save(str(filename))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(filename), ""))
    editor = FieldDialog(game, row, set(), owner)
    options = ItemOptions(editor, {})
    options.load(False)
    options.rows.setValue(2)
    options.columns.setValue(3)
    options.select_cell(1, 2)
    options.text_boxes = [[5, 20, 640, 300]]
    options.accept()
    editor.items = options.value
    assert not editor.sample_db.exists()
    editor.accept()
    filename.unlink()

    reopened = FieldDialog(game, editor.value, set(), owner)
    view = ItemOptions(reopened, reopened.items)
    assert view.grid.current == (1, 2)
    assert view.region == row["region"]
    assert view.grid.image.size().toTuple() == (140, 80)
    assert view.grid.full_image.size().toTuple() == (200, 100)
    assert view.cell.pixelColor(4, 4) == QColor("#2e77a1")
    assert view.text_boxes == options.text_boxes and view.trial.isEnabled()
    view.zoom.setChecked(True)
    assert view.grid.full_image is None
    assert "bag_2.png" in view.sample_label.text()
    assert editor.value.keys() == row.keys() | {"items"}
    assert ocr_samples.load_sample(editor.sample_db, "different", row["source"], "loot") is None
    assert ocr_samples.load_sample(editor.sample_db, game.key, "other.png", "loot") is None

    # Rejecting a replacement in the field editor keeps the saved sample intact.
    options = ItemOptions(reopened, reopened.items)
    options.set_sample(ocr_samples.Sample(sample, "参考列表", reference_only=True))
    assert not options.trial.isEnabled()
    options.accept()
    reopened.reject()
    assert FieldDialog(game, editor.value, set(), owner).saved_sample().label == "bag_2.png"


def test_name_fills_pinyin_and_respects_explicit_key():
    app = QApplication.instance() or QApplication([])
    editor = FieldDialog(Game(), {"source": "role.png"}, {"dengji"}, None)
    editor.label.setText("等级")
    assert editor.key.text() == "dengji_2"
    editor.label.setText("角色等级")
    assert editor.key.text() == "juesedengji"
    editor.key.selectAll()
    QTest.keyClicks(editor.key, "level")
    editor.label.setText("角色等级２")
    assert editor.key.text() == "level"
    editor.pinyin_button.click()
    assert editor.key.text() == "juesedengji2"
    editor.label.setText("重庆银行")
    assert editor.key.text() == "chongqingyinhang"
    editor.label.clear()
    assert editor.key.text() == "" and not editor.pinyin_button.isEnabled()
    editor.label.setText("等级")
    editor.accept()
    assert editor.value["fieldKey"] == "dengji_2"
    saved = FieldDialog(Game(), {**editor.value, "fieldKey": "level"}, set(), None)
    saved.label.setText("人物等级")
    assert saved.key.text() == "level"


def test_game_resolution_drives_existing_field_display_save_and_publish():
    app = QApplication.instance() or QApplication([])
    roi = [160, 100, 800, 420]
    game = Game(width=1280, height=720, result_ocr=[
        dict(fieldKey="level", fieldName="等级", source="role.png", kind="integer",
             reference=[2560, 1440], region=roi)])
    page = OcrResultsPage()
    page.bind(game)
    assert page.table.item(0, 3).text() == "80, 50, 400, 210"
    row = game.as_dict()["result_ocr"][0]
    assert row["reference"] == [1280, 720] and row["region"] == [80, 50, 400, 210]
    assert game.result_ocr[0]["region"] == roi
    game.rescale(1920, 1080)
    page.bind(game)
    assert page.table.item(0, 3).text() == "120, 75, 600, 315"
    payload = game_to_flow_json(game)
    assert payload["result_ocr"][0]["reference"] == [1920, 1080]
    assert payload["result_ocr"][0]["region"] == [120, 75, 600, 315]
    assert game_from_flow_json(payload).as_dict()["result_ocr"] == payload["result_ocr"]
    assert game.ocr_result_region([], [2560, 1440]) == []
    assert game.ocr_result_region([2559, 1439, 2560, 1440], [2560, 1440]) == [1919, 1079, 1920, 1080]


def test_live_region_is_relative_to_the_selected_output(monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game(name="测试游戏", width=640, height=360)
    game.blocks = [Block(key="panel", steps=[Step(action="shot", file="panel.png")])]
    game.flows = [Flow(key="full", items=[{"kind": "block", "block": "panel",
                                           "overrides": {"crop": [100, 50, 300, 150]}}])]
    page = OcrResultsPage()
    page.bind(game)
    assert page.table.verticalHeader().isHidden()
    editor = FieldDialog(game, {"source": "panel.png", "fieldKey": "level", "fieldName": "等级"}, set(), page)
    monkeypatch.setattr(picker, "find_game_window", lambda title: 42 if title == game.window_hint() else 0)

    def capture(w, h, title, delay, window_handle):
        assert window_handle == 42
        image = QImage(1280, 720, QImage.Format_RGB32)
        image.fill(QColor("white"))
        image.setPixelColor(200, 100, QColor("blue"))
        return picker.Capture(image, QPoint(), 1280, 720, w, h, title)

    monkeypatch.setattr(picker, "_capture_blocking", capture)

    def drag(overlay):
        assert overlay.capture.image.size().toTuple() == (400, 200)
        assert overlay.capture.image.pixelColor(0, 0) == QColor("blue")
        overlay.resize(200, 100)
        QTest.mousePress(overlay, Qt.LeftButton, pos=QPoint(20, 30))
        QTest.mouseRelease(overlay, Qt.LeftButton, pos=QPoint(59, 59))
        return overlay.result()

    monkeypatch.setattr(picker.RegionPicker, "exec", drag)

    def choose():
        try:
            editor.pick_window()
            editor.accept()
        finally:
            if editor.isVisible():
                editor.reject()

    QTimer.singleShot(0, choose)
    assert editor.exec() == QDialog.Accepted
    assert editor.value["region"] == [64, 108, 192, 216]
    assert editor.value["reference"] == [640, 360]
    assert editor.value["source"] == "panel.png"


def test_large_sample_fits_screen_and_cancel_preserves_field(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    page = OcrResultsPage()
    editor = FieldDialog(Game(width=640, height=360), {"source": "role.png", "reference": [320, 180], "region": [2, 3, 8, 9]}, set(), page)
    image = QImage(3210, 1820, QImage.Format_RGB32)
    image.fill(QColor("blue"))
    sample = tmp_path / "saved-screen.png"
    assert image.save(str(sample))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(sample), ""))
    def cancel(overlay):
        assert editor.screen().availableGeometry().contains(overlay.geometry())
        return QDialog.Rejected
    monkeypatch.setattr(picker.RegionPicker, "exec", cancel)
    editor.pick_sample()
    assert editor.region.text() == "4,6,16,18"
    assert editor.reference == [640, 360]
    assert editor.source.currentText() == "role.png"


def test_unmatched_title_can_pick_an_exact_window_handle(monkeypatch):
    app = QApplication.instance() or QApplication([])
    editor = FieldDialog(Game(), {"source": "role.png"}, set(), None)
    monkeypatch.setattr(picker, "find_game_window", lambda title: 0)
    monkeypatch.setattr(picker, "visible_client_windows", lambda: [(101, "客户端", 400, 200), (102, "客户端", 400, 200)])
    monkeypatch.setattr(QInputDialog, "getItem", lambda parent, title, label, choices, *args: (choices[1], True))
    targets = []
    def capture(w, h, title, delay, window_handle):
        targets.append(window_handle)
        return picker.Capture(QImage(400, 200, QImage.Format_RGB32), QPoint(), 400, 200, w, h, title)
    monkeypatch.setattr(picker, "_capture_blocking", capture)
    monkeypatch.setattr(picker.RegionPicker, "exec", lambda self: QDialog.Rejected)
    editor.pick_window()
    assert targets == [102] and editor.region.text() == ""


def test_item_rule_from_image_roundtrips_with_series_and_game_resolution(monkeypatch, tmp_path):
    from studio import ocr_item_options as opts
    from studio.presets import preset_by_key

    app = QApplication.instance() or QApplication([])
    game = Game(width=180, height=120)
    editor = FieldDialog(game, {"source":"bag_{n}.png; details.png", "fieldKey":"quality", "fieldName":"品质"}, set(), None)
    editor.region.setText("0,0,180,120")
    cfg = opts.ItemOptions(editor, {})
    cfg.columns.setValue(2)
    sample = QImage(180, 120, QImage.Format_RGB32)
    sample.fill(QColor("#2196ab"))
    path = tmp_path/"sample.png"
    assert sample.save(str(path))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a:(str(path),""))
    coords = iter([(20,60), [3,4,21,30], [4,10,80,60]])
    monkeypatch.setattr(opts,"pick_pixels",lambda *a, **kw: next(coords))
    cfg.load(False)
    cfg.select_cell(0, 1)
    assert cfg.cell.size().toTuple() == (90,120)
    cfg.pick_color()
    cfg.select("icon_box")
    cfg.select("text_box")
    cfg.combine.setCurrentIndex(1)
    cfg.test_rules()
    assert cfg.grid.hits == {(0,0), (0,1)}
    cfg.accept()
    editor.items = cfg.value
    editor.accept()
    game.result_ocr.append(editor.value)
    game.rescale(360,240)
    rule = game_to_flow_json(game)["result_ocr"][0]
    assert rule["region"] == [0,0,360,240] and rule["source"] == "bag_{n}.png; details.png"
    assert rule["items"]["filters"][0]["colors"] == ["#2196ab"]
    assert rule["items"]["filters"][1]["signature"] == "2196ab"*64
    assert rule["items"]["textBox"] == opts.local_box([4,10,80,60],90,120)
    assert game_from_flow_json(game_to_flow_json(game)).result_ocr == [rule]
    assert preset_by_key("conditional_ocr").build(game)[0].action == "shot"

def test_multiple_ocr_conditions_and_dragged_return_regions_roundtrip(monkeypatch):
    from PySide6.QtCore import Qt, QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    from studio import ocr_item_options as opts
    from studio.ocr_regions import ReturnRegions

    app = QApplication.instance() or QApplication([])
    game = Game(width=240,height=120)
    field = FieldDialog(game, {"fieldKey":"status","fieldName":"状态","source":"screen.png"},set(),None)
    cfg = opts.ItemOptions(field,{})
    cfg.source = QImage(240,120,QImage.Format_RGB32)
    cfg.source.fill(QColor("#102030"))
    cfg.show_list()
    cfg.use_text.setChecked(True)
    rule = cfg.text_conditions[0]
    rule.terms.setText("续费 | 续购")
    monkeypatch.setattr(opts,"pick_pixels",lambda *a,**k:[7,8,55,32])
    rule.pick()
    cfg.new_condition()
    second = cfg.text_conditions[1]
    second.terms.setText("已锁定")
    second.match.setCurrentIndex(second.match.findData("none"))
    cfg.new_condition()
    delete = next(b for b in cfg.text_conditions[-1].findChildren(QPushButton) if b.text()=="删除")
    delete.click()
    assert len(cfg.text_conditions)==2

    def select_regions(dlg):
        dlg.resize(660,400)
        dlg.show()
        app.processEvents()
        canvas = dlg.canvas
        rect = canvas.target()
        for x in (10,55):
            a = rect.topLeft()+QPoint(x,10)
            QTest.mousePress(canvas,Qt.LeftButton,pos=a)
            QTest.mouseRelease(canvas,Qt.LeftButton,pos=a+QPoint(35,22))
        assert len(canvas.boxes)==2
        dlg.edit("up")
        assert canvas.selected==0 and canvas.boxes[0][0]>canvas.boxes[1][0]
        dlg.accept()
        return QDialog.Accepted
    monkeypatch.setattr(ReturnRegions,"exec",select_regions)
    cfg.pick_returns()
    cfg.accept()
    field.items=cfg.value
    field.accept()
    game.result_ocr.append(field.value)
    exported = game_to_flow_json(game)["result_ocr"][0]["items"]
    assert len(exported["textBoxes"])==2 and exported["filters"][1]["match"]=="none"
    assert exported["filters"][0]["terms"]==["续费","续购"] and exported["filters"][0]["box"]
    reopened=opts.ItemOptions(field,exported)
    assert reopened.settings()==exported
