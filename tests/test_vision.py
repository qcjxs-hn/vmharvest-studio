"""视觉检测：studio 的 `vision` 开关 + `detect` / `detect_tap` 积木。

用户："exe引擎会将 gee_project 将图像集成到exe引擎，studio增加像ocr一样的开关，
让exe引擎和app可改为远程或自带"

契约来源（**以代码为准**，不是文档）：
* ``vmharvest-agent-pc/vmharvest_agent_pc/vision.py::VisionSettings.from_flow``
  —— 读 ``flow.json`` 顶层 ``vision`` 段的 mode / remote_url / timeout_ms /
  score_min / models_dir
* ``vmharvest/rules.py::Step.parse`` —— ``detect`` / ``detect_tap`` 从
  **顶层 ``label`` / ``region``** 读，不是 ``match``
* ``vmharvest/runner.py::_run_detect`` —— 没配引擎时如实报
  ``vision_not_configured``，不静默成功
"""

from __future__ import annotations

import pytest

from studio.model import Block, Flow, Game, ModelSetting, Step
from studio.presets import PRESET_GROUPS, install_presets, preset_by_key
from studio.publish import game_from_flow_json, game_to_flow_json


def _game(**kw):
    """造一个**除视觉检测外没有别的错误**的游戏。

    空流程本身就会报「流程里没有启用的项目」，不塞一项进去，
    下面任何"不该报错"的断言都会被这条噪音打乱。
    """
    game = Game(key="ldjhj", name="鹿鼎记", width=1280, height=720, **kw)
    game.coord_keys["main_back_arrow"] = [64, 1203]
    flow = Flow(key="main")
    game.flows.append(flow)
    game.blocks.append(Block(key="nav_back", label="返回", steps=[
        Step(name="按返回", action="key", key="back")]))
    flow.items.append({"id": "i1", "block": "nav_back"})
    return game


# --- 1. 开关：和 OCR 同构 ---------------------------------------------
def test_default_is_off_and_writes_nothing():
    """默认关闭，而且**不写 vision 段**——老脚本一个字节都不变。"""
    game = _game()
    assert game.cv is None or game.cv.mode == "off"
    assert "vision" not in game_to_flow_json(game)


@pytest.mark.parametrize("mode", ["auto", "builtin", "remote"])
def test_enabled_modes_are_written(mode):
    game = _game()
    game.cv = ModelSetting(mode=mode, remote_url="http://10.0.2.2:8000",
                           models_dir="data/models", score_min=0.4)
    section = game_to_flow_json(game)["vision"]
    assert section["mode"] == mode
    assert section["remote_url"] == "http://10.0.2.2:8000"
    assert section["score_min"] == 0.4
    assert section["models_dir"] == "data/models"


def test_roundtrip_through_flow_json():
    game = _game()
    game.cv = ModelSetting(mode="auto", models_dir="data/models", score_min=0.35)
    back = game_from_flow_json(game_to_flow_json(game))
    assert back.cv.mode == "auto"
    assert back.cv.models_dir == "data/models"
    assert back.cv.score_min == 0.35


def test_bad_data_falls_back_to_off():
    for junk in ("junk", 1, {"mode": "nope"}, [1, 2]):
        assert ModelSetting.from_dict(junk).mode == "off"


def test_enabled_mode_shortcut():
    """兼容 {"enabled": true} 这种简写，和引擎一致。"""
    assert ModelSetting.from_dict({"enabled": True}).mode == "builtin"
    assert ModelSetting.from_dict({"enabled": False}).mode == "off"


def test_remote_mode_requires_a_url():
    game = _game()
    game.cv = ModelSetting(mode="remote", remote_url="")
    issues = [i for i in game.validate() if "远程服务地址" in i.message]
    assert issues, "远程模式没地址必须报错"


def test_off_mode_alone_is_not_a_problem():
    """光"视觉检测关着"是默认状态，不该给每个游戏加一条黄条。"""
    game = _game()
    game.cv = ModelSetting(mode="off")
    assert not [i for i in game.validate() if "视觉检测" in i.where]


def test_detect_block_with_vision_off_warns():
    """流程真用到了 detect 积木、却还关着 → 提醒一句（warn，不是 error）。"""
    game = _game()
    install_presets(game, keys=["detect"])
    game.flows[0].items.append({"id": "i2", "block": "detect"})
    hits = [i for i in game.validate() if i.where == "视觉检测"]
    assert hits, "用了图像匹配却没开，应当提醒"
    assert hits[0].level == "warn", "装个积木就不许推送，比问题本身更糟"
    assert "图像模型" in (hits[0].hint or ""), "hint 要说清去哪个页面开"


def test_unused_detect_block_does_not_warn():
    """装进积木库但流程没引用 = 不会跑，不用提醒。"""
    game = _game()
    install_presets(game, keys=["detect"])
    assert not [i for i in game.validate() if i.where == "视觉检测"]


def test_turning_vision_on_silences_the_warning():
    game = _game()
    install_presets(game, keys=["detect"])
    game.flows[0].items.append({"id": "i2", "block": "detect"})
    game.cv = ModelSetting(mode="builtin")
    assert not [i for i in game.validate() if i.where == "视觉检测"]


# --- 2. 积木 ---------------------------------------------------------
def test_vision_group_exists():
    keys = [g.key for g in PRESET_GROUPS]
    assert "vision" in keys
    assert preset_by_key("detect_tap") is not None
    assert preset_by_key("detect") is not None


def test_presets_use_contract_actions():
    game = _game()
    install_presets(game, groups=["vision"])
    tap = game.block_by_key("detect_tap").steps[0]
    check = game.block_by_key("detect").steps[0]
    assert tap.action == "detect_tap"
    assert check.action == "detect"
    assert check.on_missing == "skip", "只判断的积木默认不该让整条流程失败"
    # 视觉检测不用 match（contract：label/region 是顶层字段）
    assert tap.match is None
    assert check.match is None


def test_detect_step_exports_label_and_region_at_top_level():
    """契约：label / region 是**步骤顶层**字段，不是 match。"""
    game = _game()
    install_presets(game, keys=["detect_tap"])
    step = game.block_by_key("detect_tap").steps[0]
    step.vision_label = "bag_icon"
    step.vision_region = [1180, 60, 1280, 140]
    exported = game_to_flow_json(game)["blocks"]["detect_tap"]["steps"][0]
    assert exported["label"] == "bag_icon"
    assert exported["region"] == [1180, 60, 1280, 140]
    assert "match" not in exported


def test_detect_step_roundtrips():
    game = _game()
    install_presets(game, keys=["detect_tap"])
    step = game.block_by_key("detect_tap").steps[0]
    step.vision_label = "shop"
    back = game_from_flow_json(game_to_flow_json(game))
    again = back.block_by_key("detect_tap").steps[0]
    assert again.vision_label == "shop"


def test_empty_label_means_any_class():
    """label 留空 = 任何类别都算命中（契约如此），所以空不能当错误。"""
    game = _game()
    install_presets(game, keys=["detect"])
    assert game.block_by_key("detect").steps[0].vision_label == ""
    # 装了没用 → 那条 warn 也不该出现，剩下的错误只来自别的检查
    assert not [i for i in game.validate() if i.where == "视觉检测" and i.level == "error"]


# --- 3. 跨仓库：引擎真的能读 ------------------------------------------
def test_engine_reads_the_section():
    """把 studio 导出的 flow.json 直接喂给采集端的 VisionSettings.from_flow。"""
    import sys
    from pathlib import Path

    root = Path(r"E:\deepseek\vmharvest-agent-pc")
    if not (root / "vmharvest_agent_pc" / "vision.py").is_file():
        pytest.skip("采集端仓库不在本机")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from vmharvest_agent_pc.vision import VisionSettings
    except ImportError:
        pytest.skip("采集端 vision 模块不可导入")

    for mode in ("off", "auto", "builtin", "remote"):
        game = _game()
        game.cv = ModelSetting(mode=mode, remote_url="http://10.0.2.2:8000",
                               models_dir="data/models", score_min=0.4)
        settings = VisionSettings.from_flow(game_to_flow_json(game))
        assert settings.mode == mode, f"studio 写 {mode}，引擎读成 {settings.mode}"
        if mode != "off":
            assert settings.remote_url == "http://10.0.2.2:8000"
            assert settings.models_dir == "data/models"
            assert settings.score_min == 0.4


def test_desktop_engine_parses_detect_steps():
    """把导出的 detect 步骤喂给桌面引擎的 Step.parse，验证 label/region 落点。"""
    import sys
    from pathlib import Path

    root = Path(r"E:\deepseek\vmharvest")
    if not (root / "vmharvest" / "rules.py").is_file():
        pytest.skip("桌面引擎仓库不在本机")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from vmharvest.rules import Step as EngineStep
    except ImportError:
        pytest.skip("桌面引擎不可导入")

    game = _game()
    install_presets(game, keys=["detect_tap"])
    step = game.block_by_key("detect_tap").steps[0]
    step.vision_label = "bag_icon"
    step.vision_region = [1180, 60, 1280, 140]
    raw = game_to_flow_json(game)["blocks"]["detect_tap"]["steps"][0]
    parsed = EngineStep.parse(raw, "detect_tap.steps[0]")
    assert parsed.action == "detect_tap"
    assert parsed.detect_label == "bag_icon"
    assert parsed.detect_region is not None
    assert (parsed.detect_region.left, parsed.detect_region.top) == (1180, 60)


def test_vision_sequence_preset_exports_what_the_engine_reads():
    """有序多点积木：导出形状要跟引擎 Step.parse 对得上。

    ``vision_sequence`` **不写 label/region**——引擎不读它们，
    要点的位置和候选区都在模型清单（question_rect / background_rect）里。
    """
    game = _game()
    install_presets(game, keys=["vision_sequence"])
    exported = game_to_flow_json(game)["blocks"]["vision_sequence"]["steps"][0]
    assert exported["action"] == "vision_sequence"
    assert exported["task"] == "ordered_match"
    assert "label" not in exported and "region" not in exported


def test_desktop_engine_parses_vision_sequence():
    """把 studio 导出的步骤喂给桌面引擎，验证 task / per_point_wait 落点。"""
    import sys
    from pathlib import Path

    root = Path(r"E:\deepseek\vmharvest")
    if not (root / "vmharvest" / "rules.py").is_file():
        pytest.skip("桌面引擎仓库不在本机")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from vmharvest.rules import STEP_ACTIONS, Step as EngineStep
    except ImportError:
        pytest.skip("桌面引擎不可导入")

    assert "vision_sequence" in STEP_ACTIONS
    game = _game()
    install_presets(game, keys=["vision_sequence"])
    raw = game_to_flow_json(game)["blocks"]["vision_sequence"]["steps"][0]
    parsed = EngineStep.parse(raw, "vision_sequence.steps[0]")
    assert parsed.action == "vision_sequence"
    assert parsed.vision_task == "ordered_match"
    assert parsed.per_point_wait == pytest.approx(0.35)


def test_engine_vision_module_has_select():
    """采集端 Vision 要有 select()，runner 的 vision_sequence 才跑得起来。"""
    import sys
    from pathlib import Path

    root = Path(r"E:\deepseek\vmharvest-agent-pc")
    if not (root / "vmharvest_agent_pc" / "vision.py").is_file():
        pytest.skip("采集端仓库不在本机")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from vmharvest_agent_pc import vision as V
    except ImportError:
        pytest.skip("采集端 vision 不可导入")

    assert hasattr(V, "SequenceHit")
    assert hasattr(V.Vision, "select")
    assert hasattr(V.RemoteVision, "select")
    # vision 段能带 selector 键
    settings = V.VisionSettings.from_flow({"vision": {"mode": "remote",
                                                      "selector": "gee_pair"}})
    assert settings.selector == "gee_pair"
    """把导出的步骤喂给桌面引擎的 Step.parse，验证 label/region 落点。"""
    import sys
    from pathlib import Path

    root = Path(r"E:\deepseek\vmharvest")
    if not (root / "vmharvest" / "rules.py").is_file():
        pytest.skip("桌面引擎仓库不在本机")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from vmharvest.rules import Step as EngineStep
    except ImportError:
        pytest.skip("桌面引擎不可导入")

    game = _game()
    install_presets(game, keys=["detect_tap"])
    step = game.block_by_key("detect_tap").steps[0]
    step.vision_label = "bag_icon"
    step.vision_region = [1180, 60, 1280, 140]
    raw = game_to_flow_json(game)["blocks"]["detect_tap"]["steps"][0]
    parsed = EngineStep.parse(raw, "detect_tap.steps[0]")
    assert parsed.action == "detect_tap"
    assert parsed.detect_label == "bag_icon"
    assert parsed.detect_region is not None
    assert (parsed.detect_region.left, parsed.detect_region.top) == (1180, 60)
