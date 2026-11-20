"""Smoke: dismiss + failure-strategy card renders, saves, and round-trips."""

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

# 别让 QMessageBox 在无头环境里卡住等人点确定
_informed: list[str] = []
QMessageBox.information = staticmethod(  # type: ignore[assignment]
    lambda _p, title, text, *a, **k: _informed.append(text))
QMessageBox.warning = QMessageBox.information  # type: ignore[assignment]

from studio.model import Game  # noqa: E402
from studio.page_games import FAILURE_PRESETS, GamePage, _dismiss_action_label  # noqa: E402
from studio.publish import (LAUNCH_SCHEMA, failure_to_json, game_from_flow_json,  # noqa: E402
                            game_to_flow_json, has_failure_config, has_launch_config,
                            launch_to_json)

app = QApplication.instance() or QApplication([])

game = Game(key="mhxzx", name="MH", dispatcher_game_id=9004)
page = GamePage()
page.bind([game])

# 1. presets
page._preset_dismiss("关闭", "tap")
page._preset_dismiss("公 告", "esc")
print("dismiss =", json.dumps(game.dismiss, ensure_ascii=False))
assert game.dismiss == [
    {"by": "ocr", "text": "关闭"},
    {"match": {"by": "ocr", "text": "公 告"}, "press": "esc"},
], game.dismiss

# "point this text" must be a BARE match — wrapping it in {"match": ...} with no
# action makes the engine parse the whole dict as a match and fail on a missing by.
assert "match" not in game.dismiss[0]
assert game.dismiss[0]["by"] == "ocr"

# 2. manual add + reorder + remove
page.dis_text.setText("重试")
page.dis_act.setCurrentIndex(2)          # by back key
page._add_dismiss()
assert game.dismiss[-1] == {"match": {"by": "ocr", "text": "重试"}, "key": "back"}, game.dismiss[-1]
page._move_dismiss(2, -1)
assert page.current.dismiss[1]["key"] == "back", page.current.dismiss[1]
page._remove_dismiss(1)
assert [d.get("text") or d["match"]["text"] for d in game.dismiss] == ["关闭", "公 告"]

# 3. burst-failure strategy
# 3. burst-failure rules: a plain list, any trigger + any action
from studio.model import FAILURE_ACTIONS, FAILURE_TRIGGERS, FailureRule  # noqa: E402

for when in FAILURE_TRIGGERS:
    page.rule_when.setCurrentIndex(page.rule_when.findData(when))
    page.rule_arg.setText("错误文字" if when == "text" else "")
    page.rule_action.setCurrentIndex(page.rule_action.findData("stop"))
    page._add_rule()
print("rules =", len(game.failure.rules))
assert len(game.failure.rules) == len(FAILURE_TRIGGERS), game.failure.as_dict()

# presets add more, but must not duplicate
before = len(game.failure.rules)
for caption, rule in FAILURE_PRESETS:
    page._preset_rule(rule)
print("after presets =", len(game.failure.rules))
assert len(game.failure.rules) > before

# reorder + remove work on the real list
count_before = len(game.failure.rules)
page._move_rule(0, 1)
page._remove_rule(0)
assert len(game.failure.rules) == count_before - 1, len(game.failure.rules)
print("failure =", json.dumps(game.failure.as_dict(), ensure_ascii=False)[:160])

# 4. publish: flow.json keeps both + separate failure.json
flow = game_to_flow_json(game)
assert flow["dismiss"] == game.dismiss
assert flow["failure"]["rules"], flow["failure"]
assert [k for k in flow if k in ("dismiss", "failure")] == ["dismiss", "failure"], list(flow)
failure = failure_to_json(game)
assert failure["schema"] == 1 and failure["game"]["key"] == "mhxzx"
assert failure["game"]["dispatcher_game_id"] == 9004
print("failure.json =", json.dumps(failure, ensure_ascii=False)[:200])
assert has_failure_config(game)

# 5. reverse import must not drop it
back = game_from_flow_json(json.loads(json.dumps(flow)))
assert back.dismiss == game.dismiss
assert back.failure.as_dict() == game.failure.as_dict()

# 6. nothing configured -> no empty section/file
empty = Game(key="empty")
assert not has_failure_config(empty)
assert "failure" not in game_to_flow_json(empty)
assert failure_to_json(empty) == {"schema": 1, "game": {"key": "empty", "name": "新游戏"}}

# 7. action labels
assert _dismiss_action_label({"match": {"by": "ocr", "text": "x"}}) == "点这个字"
assert _dismiss_action_label({"press": "esc"}) == "按 ESC"
assert _dismiss_action_label({"key": "back"}) == "按返回"
assert _dismiss_action_label({"tap": [10, 20]}) == "点 (10,20)"

# 8. unchecking abort drops the whole abort group
game.failure.abort_after = 0
game.failure.relaunch = False
assert "abort_after" not in game.failure.as_dict()

# 9. launch config: full-width separators must split, not become one button
page.f_buttons.setText("开始游戏；进入江湖，登 录")
page.f_client.setText("2号")
page.spin_timeout.setValue(180)
page.chk_click_launcher.setChecked(False)
page.chk_prefer_launcher.setChecked(True)
page._apply_launch()
print("launch =", json.dumps(game.launch.as_dict(), ensure_ascii=False))
# no fixed vocabulary: any wording the launcher uses must survive verbatim
assert game.launch.launch_buttons == ["开始游戏", "进入江湖", "登 录"], \
    game.launch.launch_buttons
assert game.launch.as_dict() == {
    "launch_buttons": ["开始游戏", "进入江湖", "登 录"],
    "client_slot": "2号", "click_launcher": False, "launch_timeout_s": 180.0,
}
assert "launch.json" in page.launch_hint.text()

# 10. launch.json must NOT leak into flow.json — it is not part of that protocol
assert "launch" not in game_to_flow_json(game)
launch_payload = launch_to_json(game)
assert launch_payload["schema"] == LAUNCH_SCHEMA
assert launch_payload["game"]["key"] == "mhxzx"
assert launch_payload["launch"]["client_slot"] == "2号"
assert has_launch_config(game)

# 11. blank launch = nothing to push
fresh = Game(key="fresh")
assert not has_launch_config(fresh)
assert launch_to_json(fresh) == {"schema": 1, "game": {"key": "fresh", "name": "新游戏"}}

print("SMOKE OK")
