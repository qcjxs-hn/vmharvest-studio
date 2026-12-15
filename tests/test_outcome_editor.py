import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from studio.model import Flow, Game
from studio.outcome_editor import OutcomeEditor, model
from studio.presets import install_presets
from studio.publish import game_to_flow_json


def test_automatic_training_and_release_excludes_holdout():
    app = QApplication.instance() or QApplication([])
    widget = OutcomeEditor({})
    feat = lambda v: model.feature(Image.new("RGB", (40, 40), (v,)*3))
    for label, color in (("failure", 10), ("success", 200)):
        for group, delta in (("train", 0), ("test", 2)):
            widget.rows.append(dict(name=label, before=feat(10), after=feat(color+delta), label=label, set=group))
            widget.changed()
    assert "2/2" in widget.status.text()
    game = Game(key="demo")
    install_presets(game, keys=["assess_action"])
    options = game.block_by_key("assess_action").steps[0].options
    options["learning"] = widget.values()
    game.flows = [Flow(key="full", items=[dict(id="i",block="assess_action",overrides={"options":options})])]
    exported = game_to_flow_json(game)
    for data in [exported["blocks"]["assess_action"]["steps"][0]["options"],
                 exported["flows"]["full"]["blocks"][0]["overrides"]["options"]]:
        assert set(data["learning"]) == {"active"}
        assert len(data["learning"]["active"]["examples"]) == 2
    assert len(options["learning"]["rows"]) == 4
