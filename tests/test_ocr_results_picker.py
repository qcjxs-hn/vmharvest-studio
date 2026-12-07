from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog

from studio import picker
from studio.model import Block, Flow, Game, Step
from studio.page_ocr_results import FieldDialog, OcrResultsPage
from studio.publish import game_from_flow_json, game_to_flow_json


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
    coords = iter([(150,60), (20,60), [3,4,21,30], [4,10,80,60]])
    monkeypatch.setattr(opts,"pick_pixels",lambda *a, **kw: next(coords))
    cfg.load(False)
    assert cfg.cell.size().toTuple() == (90,120)
    cfg.pick_color()
    cfg.select("icon_box")
    cfg.select("text_box")
    cfg.combine.setCurrentIndex(1)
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
