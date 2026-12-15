"""区域内逐个点，点到目标为止（scan_tap）。

用户："这该用什么积木，增加通用积木在一个区域内，按个点（区域内多处框选
点击区域），区域内有所需内容（如手输入或者调度器传递字段）就停下"

"通用我怕别的游戏不一样" —— 所以**不能假设网格**（那个截图恰好是 3×2，
别的游戏可能是竖排、两列、带滚动）。

做法：OCR 认出区域里所有文字 → 按阅读顺序（上→下、左→右）逐个点 →
每点完再扫一次，目标出现就停，流程继续下一步。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from studio import presets  # noqa: E402
from studio.model import ACTIONS, Game  # noqa: E402
from vmharvest.rules import STEP_ACTIONS, RuleError, Step, TextBlock  # noqa: E402
from vmharvest.runner import Observation, _run_scan_tap  # noqa: E402


# --- 假设备 -----------------------------------------------------------
class _FakeSession:
    """模拟"服务器选择面板"。

    ``servers`` 是列表里的候选；点中某个之后，会在**扫描区之外**
    显示一条「当前 XX区」——这就是"选中生效"的信号。

    信号行默认画在 ``marker_y``（扫描区下方），和真实游戏一样：
    选中提示出现在列表区外，而不是列表里。
    """

    def __init__(self, servers, marker: bool = True, marker_y: int = 420):
        self.servers = list(servers)
        self.clicked: list[str] = []
        self.current = ""
        self.marker = marker
        self.marker_y = marker_y
        self.should_stop = lambda: False

    def observe(self, with_nodes: bool = True, region=None):
        blocks = [TextBlock(text=name, left=left, top=top,
                            right=left + 150, bottom=top + 30, score=0.95)
                  for name, left, top in self.servers]
        if self.current and self.marker:
            blocks.append(TextBlock(text=f"当前 {self.current}", left=400,
                                    top=self.marker_y,
                                    right=700, bottom=self.marker_y + 40,
                                    score=0.95))
        return Observation(png=b"", blocks=blocks, nodes=[], at=time.time())

    def find(self, match, observation=None):
        return None

    def tap_point(self, point, long_press: bool = False, hold_ms: int = 800) -> None:
        for block in self.observe().blocks:
            if (block.left <= point[0] <= block.right
                    and block.top <= point[1] <= block.bottom):
                self.clicked.append(block.text)
                if "区" in block.text:
                    self.current = block.text
                return


def _step(target: str, timeout: float = 5.0) -> Step:
    return Step.parse({"name": "选服", "action": "scan_tap",
                       "match": {"by": "ocr", "text": target,
                                 "region": [200, 50, 1091, 200]},
                       "timeout": timeout, "after_wait": 0.01}, "t")


SERVERS = [("烽烟1区", 470, 90), ("烽烟2区", 830, 90),
           ("烽烟3区", 250, 150), ("烽烟4区", 690, 150)]


# --- 注册 -------------------------------------------------------------
def test_action_registered_both_sides():
    assert "scan_tap" in STEP_ACTIONS
    assert "scan_tap" in ACTIONS


# --- 逐个点 -----------------------------------------------------------
def test_clicks_until_target():
    session = _FakeSession(SERVERS)
    out = _run_scan_tap(_step("烽烟3区"), session, None, lambda _m: None)
    assert out.ok
    assert session.clicked == ["烽烟1区", "烽烟2区", "烽烟3区"]


def test_stops_at_first_hit():
    """点中就要停，不能继续往后点。"""
    session = _FakeSession(SERVERS)
    _run_scan_tap(_step("烽烟1区"), session, None, lambda _m: None)
    assert session.clicked == ["烽烟1区"]


def test_order_is_reading_order():
    """上→下、左→右：同一行按 x 排，换行按 y。"""
    # 注意 top 别压在 region 的下沿（200）上：Rect.intersects 是半开区间，
    # 压在边界上的块算"不在区域内"，会被当成"区域外出现"而误判命中。
    session = _FakeSession([("B", 800, 100), ("A", 300, 100), ("C", 300, 160)])
    _run_scan_tap(_step("C"), session, None, lambda _m: None)
    assert session.clicked == ["A", "B", "C"]


def test_does_not_assume_grid():
    """竖排列表也要能走——不靠"3 行 2 列"这种假设。"""
    # 间距 30、从 80 起，全部落在 region(50~200) 内且不压边界
    column = [(f"区{i}", 300, 80 + i * 25) for i in range(1, 6)]
    session = _FakeSession(column)
    out = _run_scan_tap(_step("区4"), session, None, lambda _m: None)
    assert out.ok
    assert session.clicked == ["区1", "区2", "区3", "区4"]


# --- 误判防护 ---------------------------------------------------------
def test_does_not_count_target_in_list_as_hit():
    """列表里本来就有「烽烟3区」——点「烽烟1区」不能因此误判成功。

    这是实测踩到的：第一次点完就报"出现目标烽烟3区"，
    因为整屏 OCR 一找就找到了列表里那个按钮。
    """
    session = _FakeSession(SERVERS)
    out = _run_scan_tap(_step("烽烟3区"), session, None, lambda _m: None)
    assert session.clicked[:1] == ["烽烟1区"]
    assert not out.reason or "误判" not in (out.reason or "")


# --- 失败路径 ---------------------------------------------------------
def test_all_candidates_tried_and_none_matched():
    session = _FakeSession(SERVERS)
    out = _run_scan_tap(_step("不存在的区", timeout=2), session, None, lambda _m: None)
    assert not out.ok
    assert len(session.clicked) == len(SERVERS)
    assert "没找到" in out.reason


def test_empty_region_reports_clearly():
    session = _FakeSession([])
    out = _run_scan_tap(_step("烽烟1区", timeout=1), session, None, lambda _m: None)
    assert not out.ok
    assert "没认出任何文字" in out.reason


# --- 参数校验 ---------------------------------------------------------
def test_requires_match():
    with pytest.raises(RuleError, match="需要 match"):
        Step.parse({"name": "x", "action": "scan_tap"}, "t")


def test_requires_region():
    with pytest.raises(RuleError, match="必须给 region"):
        Step.parse({"name": "x", "action": "scan_tap",
                    "match": {"by": "ocr", "text": "a"}}, "t")


# --- studio -----------------------------------------------------------
def test_preset_installs():
    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    block = game.block_by_key("scan_tap_list")
    assert block is not None
    assert [st.action for st in block.steps] == ["scan_tap"]
    assert "{{server}}" in (block.steps[0].match.text or "")
    own = [i.message for i in game.errors() if "逐个点" in i.where]
    assert not own, own


def test_overridable_params():
    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    caps = presets.describe_overridable(game, "scan_tap_list")
    for name in ("text", "region", "timeout"):
        assert name in caps, caps



# --- 跳过区块（skip）---------------------------------------------------
def _dialog_with_skip(app, overrides: dict):
    """打开带 skip 覆盖的流程项对话框。

    这个用例是补的：之前的测试只建对话框、不带 overrides，
    于是漏掉了"回填代码写在控件创建之前"的 AttributeError
    （实测一打开流程项就崩）。
    """
    from studio.dialogs import FlowItemDialog
    from studio.model import Flow

    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    flow = Flow(key="f", items=[{"kind": "block", "block": "scan_tap_list",
                                 "id": "x", "overrides": overrides}])
    return FlowItemDialog(game, flow.items[0], None, flow)


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_dialog_opens_with_skip_override(app):
    """带 skip 的流程项必须能打开（以前会 AttributeError）。"""
    dialog = _dialog_with_skip(app, {"skip": [[330, 245, 560, 285]]})
    assert dialog.edit_ovr_skip.text().strip() == "330,245,560,285"


def test_long_scan_timeouts_survive_save_reopen_and_export(app):
    from copy import deepcopy

    from studio.dialogs import FlowItemDialog
    from studio.model import Flow
    from studio.publish import game_to_flow_json
    from vmharvest.flows import FlowBook

    game = Game(key="test", name="test")
    presets.install_presets(game)
    block = game.block_by_key("scan_tap_list")
    game.blocks = [block]
    block.steps[0].timeout = 300
    block.steps.append(deepcopy(block.steps[0]))
    item = {"kind": "block", "block": block.key, "id": "i"}
    game.flows = [Flow(key="select_server", items=[item])]
    assert not game.errors()

    def exported_timeouts():
        book = FlowBook.parse(game_to_flow_json(game))
        return [s.timeout for s in book.flows["select_server"].expand(book.library)]

    assert exported_timeouts() == [300, 300]
    dialog = FlowItemDialog(game, item)
    dialog.edit_ovr_timeout.setText("600.5")
    dialog._step_widgets[2]["timeout"].setText("900")
    assert dialog.invalid_fields() == []
    dialog.accept()
    assert dialog.result() == dialog.DialogCode.Accepted
    item.update(dialog.result_patch())
    assert exported_timeouts() == [600.5, 900]

    reopened = FlowItemDialog(game, item)
    assert float(reopened.edit_ovr_timeout.text()) == 600.5
    assert float(reopened._step_widgets[2]["timeout"].text()) == 900
    reopened.edit_ovr_timeout.clear()
    item.update(reopened.result_patch())
    assert exported_timeouts() == [300, 900]


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "abc", "0.0001"])
def test_invalid_scan_timeout_cannot_be_saved(app, raw):
    dialog = _dialog_with_skip(app, {})
    dialog.edit_ovr_timeout.setText(raw)
    assert "本次超时" in dialog.invalid_fields()


def test_skip_roundtrips(app):
    dialog = _dialog_with_skip(app, {"skip": [[330, 245, 560, 285]]})
    patch = dialog.overrides_patch()
    assert patch["skip"] == [[330, 245, 560, 285]]


def test_multiple_skip_regions(app):
    """多个跳过区块用分号隔开。"""
    dialog = _dialog_with_skip(app, {})
    dialog.edit_ovr_skip.setText("330,245,560,285; 700,245,900,285")
    assert dialog.overrides_patch()["skip"] == [
        [330, 245, 560, 285], [700, 245, 900, 285]]


def test_engine_skips_masked_blocks():
    """落在跳过区块里的字不点。"""
    session = _FakeSession([("已有角色", 370, 250), ("烽烟1区", 565, 250),
                            ("烽烟2区", 760, 250)])
    step = Step.parse({"name": "选服", "action": "scan_tap",
                       "match": {"by": "ocr", "text": "烽烟2区",
                                 "region": [350, 240, 940, 340]},
                       "skip": [[330, 245, 560, 285]],
                       "timeout": 5, "after_wait": 0.01}, "t")
    out = _run_scan_tap(step, session, None, lambda _m: None)
    assert out.ok
    assert "已有角色" not in session.clicked, session.clicked
    assert session.clicked == ["烽烟1区", "烽烟2区"]


# --- 收尾再点一项（after_text）----------------------------------------
#
# 用户："区域内逐个点击，填加一步根据调度器或者填入点击"
# 选的是"逐个点完之后再点指定项"。
#
# 实测动机：「天下无双」是每个区服下面都会出现的服务器名，
# 逐个点时只要沾到它就算命中，真正想点的那个反而没点着。

def _step_after(target: str, after: str, timeout: float = 5.0) -> Step:
    return Step.parse({"name": "选服", "action": "scan_tap",
                       "match": {"by": "ocr", "text": target,
                                 "region": [200, 50, 1091, 200]},
                       "after_text": after,
                       "timeout": timeout, "after_wait": 0.01}, "t")


def test_after_text_parsed():
    step = _step_after("烽烟3区", "{{server}}")
    assert step.after_text == "{{server}}"


def test_without_after_text_unchanged():
    """没配 after_text 时行为和以前完全一样，不能多点一下。"""
    session = _FakeSession(SERVERS)
    _run_scan_tap(_step("烽烟3区"), session, None, lambda _m: None)
    assert session.clicked == ["烽烟1区", "烽烟2区", "烽烟3区"]


def test_after_text_clicks_after_all_candidates():
    """轮完所有候选都没命中 → 收尾点指定项。

    真实用法：收尾那项要用「跳过区块」框住，否则它会被逐个点带走。
    这里把「烽烟4区」框掉，验证它留到了最后。
    """
    session = _FakeSession(SERVERS)
    logs: list[str] = []
    step = Step.parse({"name": "选服", "action": "scan_tap",
                       "match": {"by": "ocr", "text": "不存在的区",
                                 "region": [200, 50, 1091, 200]},
                       "after_text": "烽烟4区",
                       "skip": [[660, 140, 900, 200]],
                       "timeout": 2, "after_wait": 0.01}, "t")
    out = _run_scan_tap(step, session, None, logs.append)
    assert out.ok
    assert session.clicked == ["烽烟1区", "烽烟2区", "烽烟3区", "烽烟4区"]
    assert any("收尾点" in line for line in logs), logs


def test_after_text_not_double_clicked():
    """收尾项没被跳过 → 它已经被逐个点过了，不能再点第二次。

    候选列表里第二次点同一个通常等于**取消选中**，比不点更糟。
    """
    session = _FakeSession(SERVERS)
    out = _run_scan_tap(_step_after("不存在的区", "烽烟4区", timeout=2),
                        session, None, lambda _m: None)
    assert not out.ok
    assert session.clicked.count("烽烟4区") == 1, session.clicked


def test_after_text_skipped_when_target_hit_early():
    """逐个点已经命中了，就不该再补刀——否则会把选中项点掉。"""
    session = _FakeSession(SERVERS)
    out = _run_scan_tap(_step_after("烽烟2区", "烽烟4区"), session, None,
                        lambda _m: None)
    assert out.ok
    assert session.clicked == ["烽烟1区", "烽烟2区"]


def test_after_text_not_found_still_fails_with_original_reason():
    """收尾也点不到 → 不算成功，理由还是"逐个点没找到"。"""
    session = _FakeSession(SERVERS)
    out = _run_scan_tap(_step_after("不存在的区", "也不存在的项", timeout=2),
                        session, None, lambda _m: None)
    assert not out.ok
    assert "没找到" in out.reason


def test_after_text_ignores_skip():
    """收尾项**不受**跳过区块限制——这正是它的用法。

    skip 的语义是"逐个点时别碰这块"，收尾就是要趁它没被碰过时点它。
    所以把目标框进 skip，收尾照样点得到。
    """
    session = _FakeSession(SERVERS)
    step = Step.parse({"name": "选服", "action": "scan_tap",
                       "match": {"by": "ocr", "text": "不存在的区",
                                 "region": [200, 50, 1091, 200]},
                       "after_text": "烽烟1区",
                       "skip": [[400, 60, 700, 140]],
                       "timeout": 2, "after_wait": 0.01}, "t")
    out = _run_scan_tap(step, session, None, lambda _m: None)
    assert out.ok
    # 其余项照常逐个点，被 skip 的「烽烟1区」留到收尾才点
    assert session.clicked == ["烽烟2区", "烽烟3区", "烽烟4区", "烽烟1区"]
    assert session.clicked[-1] == "烽烟1区", session.clicked


def test_after_text_from_dynamic_field():
    """调度器字段：占位符在采集端就被替换成真文字，引擎照常点。"""
    session = _FakeSession(SERVERS)
    step = Step.parse({"name": "选服", "action": "scan_tap",
                       "match": {"by": "ocr", "text": "不存在的区",
                                 "region": [200, 50, 1091, 200]},
                       "after_text": "烽烟3区",          # 模拟 {{server}} 已替换
                       "skip": [[200, 140, 450, 200]],
                       "timeout": 2, "after_wait": 0.01}, "t")
    out = _run_scan_tap(step, session, None, lambda _m: None)
    assert out.ok
    assert session.clicked[-1] == "烽烟3区"


# --- after_text 的 studio 侧 ------------------------------------------
def test_after_text_overridable_both_sides():
    """两边表要都有——只加一边就是"界面上没输入框"那个老 bug。"""
    from vmharvest.blocks import OVERRIDABLE as ENGINE

    assert "after_text" in ENGINE["scan_tap"]
    assert "after_text" in presets.OVERRIDABLE_BY_ACTION["scan_tap"]


def test_dialog_after_text_roundtrip(app):
    dialog = _dialog_with_skip(app, {"after_text": "天下无双"})
    assert dialog.edit_ovr_after.text() == "天下无双"
    assert dialog.overrides_patch()["after_text"] == "天下无双"


def test_dialog_after_text_empty_not_written(app):
    """留空就不写这一键，保持和积木默认一致。"""
    dialog = _dialog_with_skip(app, {})
    assert "after_text" not in dialog.overrides_patch()


def test_override_reaches_engine_step():
    """流程项上的 after_text 要真的落到引擎的 Step 上。"""
    from vmharvest.blocks import BlockCall, BlockLibrary

    library = BlockLibrary.parse({"b": {"name": "选区", "steps": [
        {"name": "逐个点", "action": "scan_tap",
         "match": {"by": "ocr", "text": "{{server}}",
                   "region": [10, 10, 400, 400]}}]}}, "blocks")
    call = BlockCall.parse({"block": "b", "overrides": {"after_text": "天下无双"}},
                           "flow[0]")
    steps = library.expand([call])
    assert steps[0].after_text == "天下无双"
