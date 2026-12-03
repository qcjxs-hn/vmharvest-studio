"""等验证码到达（wait_code）：阻塞等调度器下发的码，等不到不往下走。

线上事故（2026-12-03）：填码时码要 14 秒后才到，结果把占位符 {{code}}
原样填进了输入框。根因是采集端的 code_provider 是**非阻塞**的，
而流程里等的是"画面某块区域出现 6 个字"——那块区域本来就有标签文字，
一进去就通过，等于没等。

修法：加一个真正等"码到达"的积木（引擎 action="wait_code"）。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from studio import presets  # noqa: E402
from studio.model import ACTIONS, Game  # noqa: E402
from vmharvest.rules import STEP_ACTIONS, Step  # noqa: E402
from vmharvest.runner import (  # noqa: E402
    CODE_WAIT_DEFAULT_TIMEOUT, _run_wait_code)


# --- 解析 -------------------------------------------------------------
def test_action_registered_on_both_sides():
    assert "wait_code" in STEP_ACTIONS
    assert "wait_code" in ACTIONS


def test_step_parses_with_timeout():
    st = Step.parse({"name": "等码", "action": "wait_code", "timeout": 45}, "t")
    assert st.action == "wait_code"
    assert st.timeout == 45.0


def test_default_timeout_is_generous():
    """Step 的通用默认 10 秒对"等短信"太短。"""
    assert CODE_WAIT_DEFAULT_TIMEOUT >= 60


# --- 执行 -------------------------------------------------------------
class _Channel:
    def __init__(self, provider):
        # 实例属性：和真实 EngineChannel 一致（类属性会被当成方法绑定）
        self.code_provider = provider


class _Session:
    def __init__(self, provider):
        self.channel = _Channel(provider)

    def should_stop(self):
        return False


def _step(timeout: float) -> Step:
    return Step.parse({"name": "等码", "action": "wait_code",
                       "timeout": timeout}, "t")


def test_waits_until_code_arrives():
    """码晚到也能等到，并且把码存到 session 上给填码那步用。"""
    store: dict[str, str] = {}
    session = _Session(lambda: store.get("code", ""))
    threading.Timer(0.6, lambda: store.__setitem__("code", "483920")).start()
    t0 = time.monotonic()
    out = _run_wait_code(_step(10), session, lambda _m: None)
    elapsed = time.monotonic() - t0
    assert out.ok
    assert session._login_code == "483920"
    assert elapsed >= 0.5, f"没真的等（{elapsed:.2f}s）"


def test_times_out_without_code():
    """等不到就失败，绝不拿空值往下走（那正是填了占位符的原因）。"""
    session = _Session(lambda: "")
    t0 = time.monotonic()
    out = _run_wait_code(_step(1), session, lambda _m: None)
    elapsed = time.monotonic() - t0
    assert not out.ok
    assert "没收到验证码" in out.reason
    assert elapsed < 3, f"超时没生效（{elapsed:.2f}s）"


def test_no_provider_fails_clearly():
    session = _Session(None)
    out = _run_wait_code(_step(1), session, lambda _m: None)
    assert not out.ok
    assert "code_provider" in out.reason


def test_provider_error_is_reported():
    def boom():
        raise RuntimeError("调度器断了")
    out = _run_wait_code(_step(1), _Session(boom), lambda _m: None)
    assert not out.ok
    assert "调度器断了" in out.reason


# --- studio 预设 ------------------------------------------------------
def test_preset_installs_and_validates():
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    presets.install_presets(game)
    block = game.block_by_key("wait_login_code")
    assert block is not None
    actions = [st.action for st in block.steps]
    assert actions == ["wait_code"]
    # 只看这块积木自己的问题——整局校验还会报"没有流程""键名是占位符"
    # 这类和本积木无关的东西（那是别的预设的占位态）。
    own = [i.message for i in game.errors() if "等验证码到达" in i.where]
    assert not own, own


def test_timeout_is_overridable():
    """流程项里必须能改"最多等多久"，否则界面根本不显示那一格。

    事故点：动作加进 ACTIONS 但没加进 OVERRIDABLE_BY_ACTION，
    积木能装、能跑，唯独对话框里**没有填时间的地方**。
    """
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    presets.install_presets(game)
    caps = presets.describe_overridable(game, "wait_login_code")
    assert "timeout" in caps, f"没有 timeout 可覆盖：{caps}"


def test_override_tables_agree_between_sides():
    """studio 和引擎的覆盖白名单必须一致。

    studio 多给一个 → 用户填了引擎拒绝（RuleError）；
    引擎多认一个 → 界面上没地方填。
    """
    from studio.presets import OVERRIDABLE_BY_ACTION
    from vmharvest.blocks import OVERRIDABLE

    for action, studio_params in OVERRIDABLE_BY_ACTION.items():
        engine_params = OVERRIDABLE.get(action, set())
        extra = set(studio_params) - set(engine_params)
        assert not extra, f"{action}: studio 提供但引擎不认 {extra}"
    for action, engine_params in OVERRIDABLE.items():
        studio_params = OVERRIDABLE_BY_ACTION.get(action, set())
        missing = set(engine_params) - set(studio_params)
        assert not missing, f"{action}: 引擎认但 studio 没提供 {missing}"


def test_preset_stops_when_code_never_arrives():
    """等不到码要停下，不能继续——继续就是在空框上点登录。"""
    game = Game(key="gg", name="g", package="com.example.g",
                width=1280, height=720)
    presets.install_presets(game)
    block = game.block_by_key("wait_login_code")
    assert block.steps[0].on_missing == "stop"
