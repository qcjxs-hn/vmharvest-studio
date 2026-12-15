import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFormLayout

from studio.model import Game, Step
from studio.presets import install_presets
from studio.recipe_editor import RecipeButton


def test_window_capture_form_round_trips_old_step_and_instance_override():
    app = QApplication.instance() or QApplication([])
    game = Game(key="window")
    install_presets(game, keys=["window_control"])
    step = game.block_by_key("window_control").steps[0]
    step.options = {"operation": "capture", "source": "background", "input": "auto", "variable": "win"}
    button = RecipeButton(step, game)
    values = []
    button.changed.connect(values.append)
    errors = []

    def drive(callback):
        def interact():
            dlg = app.activeModalWidget()
            try:
                form = dlg.findChild(QFormLayout)
                fields = {form.itemAt(i, QFormLayout.LabelRole).widget().text():
                          form.itemAt(i, QFormLayout.FieldRole).widget() for i in range(form.rowCount())}
                callback(form, fields)
                dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
            except BaseException as exc:
                errors.append(exc)
                dlg.reject()
        QTimer.singleShot(0, interact)
        button.configure()
        if errors:
            raise errors[0]

    def select_dxgi(form, fields):
        def pick(name, code):
            row = fields[name]
            row.setCurrentIndex(row.findData(code))
        pick("后台首选方式", "printwindow")
        pick("首选方式失败时", "stop")
        assert not form.isRowVisible(fields["等帧超时"])
        pick("截图方式", "dxgi")
        assert form.isRowVisible(fields["等帧超时"])
        assert not form.isRowVisible(fields["WGC 捕获鼠标指针"])
        assert fields["首帧全黑时继续取图"].isChecked()
        fields["全黑时最多补取"].setValue(3)
        fields["首帧全黑时继续取图"].setChecked(False)
        assert not form.isRowVisible(fields["全黑时最多补取"])
        fields["DXGI 显示器序号"].setValue(2)
        fields["等帧超时"].setValue(730)
    drive(select_dxgi)
    assert values[-1]["source"] == "dxgi" and values[-1]["retry_black"] is False
    assert values[-1]["black_retry_frames"] == 3
    step.options = values[-1]
    saved = Step.from_dict(step.as_dict())
    button = RecipeButton(saved, game, {"source": "wgc", "cursor_capture": True})
    button.is_instance = True
    button.changed.connect(values.append)

    def check_override(form, fields):
        assert fields["等帧超时"].value() == 730
        assert fields["WGC 捕获鼠标指针"].isChecked()
        assert not form.isRowVisible(fields["DXGI 显示器序号"])
        fields["等帧超时"].setValue(980)
    drive(check_override)
    assert values[-1]["source"] == "wgc" and values[-1]["timeout_ms"] == 980
    assert saved.options["monitor_index"] == 2 and saved.options["timeout_ms"] == 730
