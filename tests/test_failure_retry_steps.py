import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QSpinBox

from studio.model import FailureRule, FailureSetting, Game
from studio.page_games import GamePage
from studio.publish import failure_to_json


def test_model_exports_step_count_and_budget():
    rule = FailureRule(when="fail_streak", count=2, action="retry_steps", retry_steps=4, max_hits=2)
    assert FailureRule.from_dict(rule.as_dict()) == rule
    assert rule.as_dict() == {"when": "fail_streak", "count": 2, "action": "retry_steps",
                              "steps": 4, "max_hits": 2}
    game = Game(key="generic", name="Generic", failure=FailureSetting(rules=[rule]))
    assert failure_to_json(game)["failure"]["rules"][0] == rule.as_dict()


def test_editor_changes_current_retry_to_rewind_without_recreating_rule(monkeypatch):
    app = QApplication.instance() or QApplication([])
    current = FailureRule(when="fail_streak", count=2, action="retry")
    game = Game(key="generic", name="Generic", failure=FailureSetting(rules=[current]))
    page = GamePage()
    page.current = game

    def edit(dialog):
        combo = next(c for c in dialog.findChildren(QComboBox) if c.findData("retry_steps") >= 0)
        combo.setCurrentIndex(combo.findData("retry_steps"))
        steps = dialog.findChild(QSpinBox, "FailureRetrySteps")
        budget = dialog.findChild(QSpinBox, "FailureMaxHits")
        assert not steps.isHidden() and not budget.isHidden()
        assert steps.value() == 2 and budget.value() == 3
        steps.setValue(4)
        budget.setValue(2)
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", edit)
    try:
        page._edit_rule(0)
        assert game.failure.rules[0] is current
        assert (current.action, current.retry_steps, current.max_hits) == ("retry_steps", 4, 2)
        assert "4 步" in current.summary() and "2 次" in current.summary()
    finally:
        page.deleteLater()
        app.processEvents()
