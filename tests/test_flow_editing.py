from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QDropEvent, QImage
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog

from studio import ocr_item_options, picker
from studio.dialogs import FlowItemDialog
from studio.flowgraph import FlowGraphView, MIME_BLOCK
from studio.model import Flow, Game
from studio.presets import preset_by_key
from studio.publish import game_to_flow_json
from studio.recipe_editor import ReadFieldsEditor, RecipeButton


def test_shot_autofills_without_clobbering_manual_file():
    app = QApplication.instance() or QApplication([])
    game = Game()
    block = preset_by_key("shot_one").to_block(game)
    game.blocks = [block]
    existing = {"id":"old", "block":block.key, "overrides":{"file":"00_xinshoulibao.png"}}
    item = {"id":"new", "block":block.key}
    flow = Flow(key="full", items=[existing, item])
    game.flows = [flow]
    dialog = FlowItemDialog(game, item, None, flow)
    dialog.edit_ovr_text.setText("新手礼包")
    assert dialog.edit_file.text() == "00_xinshoulibao_2.png"
    item.update(dialog.result_patch())
    reopened = FlowItemDialog(game, item, None, flow)
    reopened.edit_ovr_text.setText("月卡")
    assert reopened.edit_file.text() == "00_yueka.png"
    from PySide6.QtTest import QTest
    reopened.edit_file.selectAll()
    QTest.keyClicks(reopened.edit_file, "10_giftbag_01.png")
    reopened.edit_ovr_text.setText("礼包")
    assert reopened.result_patch()["overrides"]["file"] == "10_giftbag_01.png"
    assert "_auto_shot_file" not in reopened.result_patch()
    reopened.fill_shot_name.click()
    assert reopened.edit_file.text() == "00_libao.png"
    reopened.edit_ovr_text.setText("{{server}}")
    assert not reopened.edit_file.text()
    assert game.shots_of_flow(flow) == ["00_xinshoulibao.png", "00_xinshoulibao_2.png"]


def test_footer_drop_appends_in_execution_order_and_preserves_loose_position():
    import json
    app = QApplication.instance() or QApplication([])
    game = Game()
    game.blocks = [preset_by_key("shot_one").to_block(game)]
    flow = Flow(key="full", items=[{"id":str(i), "block":"shot_one"} for i in range(40)])
    flow.ensure_edges()
    view = FlowGraphView()
    view.bind(game, flow)
    def drop(pos):
        mime = QMimeData()
        mime.setData(MIME_BLOCK,json.dumps({"kind":"block","block":"shot_one"}).encode())
        event = QDropEvent(QPointF(pos),Qt.CopyAction,mime,Qt.LeftButton,Qt.NoModifier)
        view.dropEvent(event)
        assert event.isAccepted()
        return view.selection[0]
    old_end = flow.run_order()[-1]["id"]
    slot = view._tail_box()
    new_id = drop(slot.center())
    assert [i["id"] for i in flow.run_order()][-2:] == [old_end, new_id]
    assert view._rect_of(new_id).topLeft() == slot.topLeft()
    loose_id = drop(QPoint(460,4000))
    assert view.is_floating(loose_id)
    pos = view._pos_of(loose_id)
    restored = Flow.from_dict(flow.as_dict())
    view.bind(game, restored)
    assert view._pos_of(loose_id) == pos
    assert view._attach_floating(loose_id)
    assert restored.run_order()[-1]["id"] == loose_id
    view.undo()
    assert view.is_floating(loose_id) and view._pos_of(loose_id) == pos
    view.redo()
    assert restored.run_order()[-1]["id"] == loose_id


def test_fields_table_roundtrip_and_sample_picker(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    game = Game(width=800,height=400)
    step = preset_by_key("read_fields").build(game)[0]
    step.options["fields"] = [{"name":"old","region":[0,0,80,40],"extra":"preserve"}]
    b = RecipeButton(step, game)
    sample = QImage(1600,800,QImage.Format_RGB32)
    sample.fill(QColor("white"))
    file = tmp_path/"scene.png"
    assert sample.save(str(file))
    monkeypatch.setattr(QFileDialog,"getOpenFileName",lambda *a:(str(file),""))
    monkeypatch.setattr(ocr_item_options,"pick_pixels",lambda *a:[200,20,400,60])
    monkeypatch.setattr(picker,"game_window_image",lambda *a:(sample,"game"))
    seen = []
    def edit():
        d = QApplication.activeModalWidget()
        try:
            editor = d.findChild(ReadFieldsEditor)
            editor.pick_area(True)
            editor.add_row({"name":"level","type":"number","optional":True})
            editor.table.setCurrentCell(1,2)
            editor.pick_area(False)
            seen.extend(editor.values())
            d.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        finally:
            if d.isVisible():
                d.reject()
    QTimer.singleShot(0,edit)
    b.configure()
    assert b.override["fields"] == seen == [
        {"name":"old","region":[100,10,200,30],"extra":"preserve"},
        {"name":"level","type":"number","optional":True,"region":[100,10,200,30]}]
    block = preset_by_key("read_fields").to_block(game)
    game.blocks = [block]
    game.flows = [Flow(key="full", items=[{"id":"i","block":block.key,"overrides":{"options":b.override}}])]
    assert game.expanded_steps(game.flows[0])[0].options["fields"] == seen
    assert game_to_flow_json(game)["flows"]["full"]["blocks"][0]["overrides"]["options"]["fields"] == seen
