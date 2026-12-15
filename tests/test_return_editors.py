import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from studio.advanced_presets import RECIPES
from studio.model import Flow, Game
from studio.presets import install_presets
from studio.publish import game_to_flow_json
from studio.return_editors import IconPropertyDialog, QrCaptureDialog


def test_qr_and_icon_are_independent_flow_items():
    app = QApplication.instance() or QApplication([])
    game = Game(key="example", width=800, height=600)
    keys = ["qr_capture", "icon_property"]
    install_presets(game, keys=keys)
    assert not set(keys).intersection(game_to_flow_json(game)["blocks"])
    assert all(game.block_by_key(key) for key in keys)
    game.flows = [Flow(key="flow", items=[dict(kind="block", block="qr_capture")])]
    assert any("框选区域" in str(issue) for issue in game.errors())
    qr = QrCaptureDialog(game, RECIPES["qr_capture"].defaults)
    qr.image = QImage(800, 600, QImage.Format_RGB32)
    qr.image.fill(0)
    qr.region.setText("32, 58, 300, 326")
    qr.save()
    assert qr.result_options == dict(reference=[800, 600], region=[32, 58, 300, 326], timeout=120)
    icon = IconPropertyDialog(game, RECIPES["icon_property"].defaults)
    icon.image = qr.image.copy()
    icon.image.fill(0xFF0000)
    icon.key.setText("custom_key")
    icon.label.setText("自定义属性")
    icon.region.setText("20, 30, 50, 55")
    icon.put_icon(Image.new("RGB", (9, 10), "blue"), "其他")
    icon.put_icon(Image.new("RGB", (9, 10), "red"), "目标值")
    icon.test_match()
    assert "目标值" in icon.result.text()
    icon.save()
    game.flows = [Flow(key="flow", items=[
        dict(id=k, kind="block", block=k, overrides={"options": editor.result_options})
        for k, editor in zip(keys, [qr, icon])])]
    items = game_to_flow_json(game)["flows"]["flow"]["blocks"]
    assert not any("框选区域" in str(issue) for issue in game.errors())
    assert items[0]["overrides"]["options"] == qr.result_options
    reopened = IconPropertyDialog(game, items[1]["overrides"]["options"])
    assert reopened.values() == icon.result_options
    reopened.table.item(1, 1).setText("")
    with pytest.raises(ValueError):
        reopened.values()
    reopened.close()


def test_icon_picker_live_preview_and_manual_key(monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QLineEdit, QPushButton
    from studio import dialogs, screen_query_editor

    app = QApplication.instance() or QApplication([])
    game = Game(key="example", width=800, height=600)
    image = QImage(800, 600, QImage.Format_RGB32)
    image.fill(0xFF0000)
    calls = []
    def read_window(*args):
        calls.append(True)
        return image, "测试画面"
    monkeypatch.setattr(screen_query_editor, "game_window_image", read_window)
    d = IconPropertyDialog(game, RECIPES["icon_property"].defaults)
    monkeypatch.setattr(d, "pick", lambda *_: [10, 10, 40, 40])
    d.crop_live()
    d.put_icon(Image.new("RGB", (12, 10), "green"), "")
    d.test_live()
    assert len(calls) == 2 and "第 1 行" in d.result.text() and "100.0%" in d.result.text()
    d.region.setText("790,590,800,600")
    d.test_match()
    assert "第 1 行图标" in d.result.text()
    assert d.region.text() == "790,590,800,600"
    d.fit_region()
    assert d.values(preview=True)["region"] == [770, 570, 800, 600]
    assert not d.target.pixmap().isNull()
    with pytest.raises(ValueError):
        d.values()
    d.label.setText("职业")
    assert d.key.text() == "zhiye"
    d.key.setText("job")
    d.label.setText("职业名称")
    assert d.key.text() == "job"
    d.use_pinyin()
    assert d.key.text() == "zhiyemingcheng"
    d.show()
    app.processEvents()
    first = d.table.cellWidget(0, 1)
    ocr = SimpleNamespace(recognize=lambda *_: [
        SimpleNamespace(text="道士", top=2, bottom=18, left=1, right=40)])
    monkeypatch.setattr(dialogs, "_run_ocr", lambda owner, read: read(ocr))
    first.findChild(QPushButton).click()
    assert first.findChild(QLineEdit).text() == "道士"
    assert d.table.item(0, 1).text() == "道士"
    assert d.table.currentRow() == 0
    d.test_match()
    assert "道士" in d.result.text()
    with pytest.raises(ValueError, match="第 2 行"):
        d.values()
    d.remove()
    assert d.table.rowCount() == 1 and not d.table.item(0, 1).text()
    d.close()
