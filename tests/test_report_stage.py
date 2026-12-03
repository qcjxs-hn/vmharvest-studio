"""上报阶段（report_stage）：把流程内部才知道的阶段告诉调度器。

调度器靠 heartbeat 里的 stage 判断"登录过了没有"，据此触发登录成功回调
（Capture-Dispatcher ``_login_success_reached``）。exe 自己只报
launching / waiting_ready / capturing，**"登录成功"发生在脚本内部**，
只有流程知道——所以要有这个积木。

设计上阶段名是**通用**的：引擎只校验格式，不限定值。阶段名是脚本作者
和调度器的约定，不同游戏不一样，以后还会加。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from studio import presets  # noqa: E402
from studio.model import ACTIONS, Game, Step as StudioStep  # noqa: E402
from vmharvest.rules import STEP_ACTIONS, Step, RuleError  # noqa: E402
from vmharvest.runner import _run_report_stage  # noqa: E402


# --- 注册 -------------------------------------------------------------
def test_action_registered_on_both_sides():
    assert "report_stage" in STEP_ACTIONS
    assert "report_stage" in ACTIONS


# --- 解析：通用阶段名 --------------------------------------------------
@pytest.mark.parametrize("stage", [
    "success", "login_success", "capturing", "logging_in", "done2", "a",
])
def test_accepts_any_valid_stage_name(stage):
    """**不限定值**——只校验格式。"""
    st = Step.parse({"name": "报", "action": "report_stage", "stage": stage}, "t")
    assert st.stage == stage


@pytest.mark.parametrize("bad", ["", "Success", "有空格 x", "带-横杠", "1开头", "a" * 40])
def test_rejects_bad_stage_name(bad):
    """空了或格式不对要在加载期报错，别等调度器"收到了但认不出"。"""
    with pytest.raises(RuleError, match="stage"):
        Step.parse({"name": "报", "action": "report_stage", "stage": bad}, "t")


# --- 执行 -------------------------------------------------------------
class _Channel:
    def __init__(self, fn):
        if fn is not None:
            self.report_stage = fn


class _Session:
    def __init__(self, fn):
        self.channel = _Channel(fn)


def _step(stage: str = "success") -> Step:
    return Step.parse({"name": "报", "action": "report_stage", "stage": stage}, "t")


def test_reports_stage():
    got: list[str] = []
    out = _run_report_stage(_step("success"), _Session(got.append), lambda _m: None)
    assert out.ok
    assert got == ["success"]


def test_no_reporter_is_not_a_failure():
    """采集端没接上报通道：只少一个通知，采集照跑。"""
    out = _run_report_stage(_step(), _Session(None), lambda _m: None)
    assert out.ok


def test_reporter_error_is_not_a_failure():
    """上报抛异常也不能让整份采集挂掉。"""
    def boom(_s):
        raise RuntimeError("网络断了")
    out = _run_report_stage(_step(), _Session(boom), lambda _m: None)
    assert out.ok


# --- studio -----------------------------------------------------------
def _game() -> Game:
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    presets.install_presets(game)
    return game


def test_preset_installs_with_stage():
    game = _game()
    block = game.block_by_key("report_stage")
    assert block is not None
    assert [st.action for st in block.steps] == ["report_stage"]
    assert block.steps[0].stage == "success"
    own = [i.message for i in game.errors() if "上报阶段" in i.where]
    assert not own, own


def test_stage_roundtrips_through_dict():
    """stage 必须能导出再读回——漏了它，跑起来会报"stage 当前 ''"。"""
    game = _game()
    block = game.block_by_key("report_stage")
    raw = block.steps[0].as_dict()
    assert raw.get("stage") == "success"
    back = StudioStep.from_dict(raw)
    assert back.stage == "success"


def test_stage_is_overridable():
    game = _game()
    assert "stage" in presets.describe_overridable(game, "report_stage")


def test_override_tables_agree():
    from studio.presets import OVERRIDABLE_BY_ACTION
    from vmharvest.blocks import OVERRIDABLE

    for action, studio_params in OVERRIDABLE_BY_ACTION.items():
        extra = set(studio_params) - set(OVERRIDABLE.get(action, set()))
        assert not extra, f"{action}: studio 提供但引擎不认 {extra}"
    for action, engine_params in OVERRIDABLE.items():
        missing = set(engine_params) - set(OVERRIDABLE_BY_ACTION.get(action, set()))
        assert not missing, f"{action}: 引擎认但 studio 没提供 {missing}"
