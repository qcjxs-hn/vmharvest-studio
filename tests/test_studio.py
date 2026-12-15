"""核心逻辑回归测试：``python -m pytest -q tests``。

覆盖：数据模型往返、校验规则、flow.json 协议格式、与 vmharvest 真实解析器的
一致性、发布包（latest.json）规则、拖拽排序。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from studio import publish as pub  # noqa: E402
from studio.model import (FAILURE_ACTIONS, FAILURE_TRIGGERS, Block, FailureRule,  # noqa: E402
                          FailureSetting, Flow, Game, InputSetting, KeyBinding,
                          LaunchSetting, Match, Step, Workspace, demo_workspace,
                          slugify, unique_key)

#: 真实推送过的脚本（优先用本仓库 exports 里的，其次 app 实机那份）
REAL_FLOW = next(
    (p for p in [
        Path(r"E:\deepseek\vmharvest-studio\exports\script-releases\releases\2026.11.17.2\flow.json"),
        Path(r"E:\deepseek\script-releases\releases\2026.11.16.2\flow.json"),
    ] if p.is_file()),
    Path(r"E:\deepseek\vmharvest-studio\exports\script-releases\releases\__none__\flow.json"),
)

def _game_release_root(tmp_path, game_key: str):
    """``releases/<game_key>/`` —— 按游戏分目录后的发布根。"""
    return pub.releases_dir(tmp_path) / game_key


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------
def test_workspace_roundtrip(tmp_path: Path) -> None:
    ws = demo_workspace()
    target = tmp_path / "ws.json"
    ws.save(target)
    loaded = Workspace().load(target)
    assert len(loaded.games) == len(ws.games)
    original = ws.games[0]
    restored = loaded.games[0]
    assert [b.key for b in restored.blocks] == [b.key for b in original.blocks]
    assert [f.key for f in restored.flows] == [f.key for f in original.flows]
    assert [s.as_dict() for s in restored.expanded_steps()] == \
           [s.as_dict() for s in original.expanded_steps()]
    assert restored.fragments == original.fragments
    assert restored.keymap_coords() == original.keymap_coords()


def test_demo_workspace_is_valid() -> None:
    assert demo_workspace().games[0].validate() == []


def test_slugify_and_unique() -> None:
    assert slugify("背包 Bag!") == "bag"
    assert slugify("123abc", "item") == "item_123abc"
    assert unique_key("bag", ["bag", "bag_2"]) == "bag_3"


def test_keymap_is_coordinates() -> None:
    """协议规定 keymap 是「名字 → 坐标」。"""
    game = demo_workspace().games[0]
    keymap = game.keymap_coords()
    assert keymap["bag_entry"] == [672, 474]
    assert all(isinstance(v, list) and len(v) == 2 for v in keymap.values())


def test_match_roundtrip_per_kind() -> None:
    for raw in ({"by": "press", "key": "bag_entry"},
                {"by": "ocr", "text": "整理", "region": [0, 0, 100, 50]},
                {"by": "coords", "x": 12, "y": 34},
                {"by": "key", "key": "main_back_arrow"},
                {"by": "id", "resource_id": "com.x:id/btn"}):
        match = Match.from_dict(raw)
        exported = match.as_dict()
        for key, value in raw.items():
            assert exported[key] == value


def test_advance_comment_preserved() -> None:
    match = Match.wrapped({"//": "登录按钮", "match": {"by": "ocr", "text": "登录"}})
    assert match.text == "登录"
    assert match.comment == "登录按钮"


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def test_unknown_key_binding_is_an_error() -> None:
    game = demo_workspace().games[0]
    game.blocks[1].steps[0].match.key = "not_in_keymap"
    # 同一件事只报一条（按积木粒度），消息里带"可用的名字"
    errors = [e for e in game.errors() if "not_in_keymap" in e.message]
    assert len(errors) == 1, [e.message for e in game.errors()]
    assert "可用" in errors[0].message


def test_coordinate_out_of_screen_is_an_error() -> None:
    game = demo_workspace().games[0]
    game.keys[0].x = 9999
    assert any("超出" in e.message for e in game.errors())


def test_duplicate_flow_key_is_an_error() -> None:
    game = demo_workspace().games[0]
    game.flows[1].key = game.flows[0].key
    assert any("重复" in e.message for e in game.errors())


def test_block_use_cycle_is_an_error() -> None:
    game = demo_workspace().games[0]
    game.block_by_key("open_bag").use = "open_pets"
    game.block_by_key("open_pets").use = "open_bag"
    assert any("循环引用" in e.message for e in game.errors())


def test_missing_fragment_is_an_error() -> None:
    game = demo_workspace().games[0]
    game.flows[0].items.insert(0, {"kind": "fragment", "block": "@ghost", "id": "x"})
    assert any("不存在的片段" in e.message for e in game.errors())


def test_bad_package_is_an_error() -> None:
    game = demo_workspace().games[0]
    game.package = "not a package!"
    assert any("包名" in e.message for e in game.errors())


# ---------------------------------------------------------------------------
# flow.json 协议格式（协议 §5）
# ---------------------------------------------------------------------------
def test_flow_json_only_uses_protocol_sections() -> None:
    """flow.json 只写协议 §5 的段，外加双方约定的 ``ocr``。

    ``ocr`` 不在协议 §5 的列表里，但：
    * agent-pc 的 ``ocr.py::OcrSettings.from_flow`` 就按这个段读；
    * 手机 app 只校验 ``latest.json``，对 flow.json 的多余字段不做限制（optJSONObject）
    所以它属于「向后兼容的附加段」，允许存在，但**不允许出现别的野字段**。
    """
    protocol = {"schema", "game", "keymap", "advance", "dismiss",
                "account", "login", "blocks", "flows", "flow", "fragments"}
    agreed_extra = {"ocr"}
    data = pub.game_to_flow_json(demo_workspace().games[0])
    assert set(data) <= protocol | agreed_extra, set(data) - protocol - agreed_extra
    assert data["schema"] == 2
    assert data["game"]["key"] == "mhxzx"


def test_ocr_section_matches_client_contract() -> None:
    """ocr 段必须匹配 OcrSettings.from_flow 的读法（mode/remote_url/timeout_ms/min_score）。"""
    from studio.model import OcrSetting

    ws = demo_workspace()
    game = ws.games[0]
    for mode in OcrSetting.MODES:
        game.ocr = OcrSetting(mode=mode, remote_url="http://10.0.0.5:8000")
        section = pub.game_to_flow_json(game)["ocr"]
        assert section["mode"] == mode
        assert section["timeout_ms"] >= 1000
        assert 0.0 <= section["min_score"] <= 1.0
        if mode == "remote":
            assert section["remote_url"] == "http://10.0.0.5:8000"


def test_ocr_roundtrip_through_workspace(tmp_path: Path) -> None:
    """OCR 设置要能存进工作区再读回来（不能只活在内存里）。"""
    ws = demo_workspace()
    ws.games[0].ocr.remote_url = "http://192.168.1.9:8000"
    ws.games[0].ocr.mode = "builtin"
    path = tmp_path / "ws.json"
    ws.save(path)
    loaded = Workspace().load(path)
    assert loaded.games[0].ocr.mode == "builtin"
    assert loaded.games[0].ocr.remote_url == "http://192.168.1.9:8000"


def test_ocr_remote_without_url_is_error() -> None:
    from studio.model import OcrSetting

    game = demo_workspace().games[0]
    for mode in ("remote", "auto"):
        game.ocr = OcrSetting(mode=mode, remote_url="")
        assert any("必须填远程服务地址" in e.message for e in game.errors()), mode


def test_ocr_modes_match_agent_contract() -> None:
    """配置端的模式集合必须覆盖 agent-pc 的 ocr.MODES（含 auto）。"""
    from studio.model import OcrSetting

    assert set(OcrSetting.MODES) == {"auto", "builtin", "remote", "off"}
    for mode in OcrSetting.MODES:
        assert mode in OcrSetting.LABELS


def test_ocr_off_is_warned() -> None:
    from studio.model import OcrSetting

    game = demo_workspace().games[0]
    game.ocr = OcrSetting(mode="off")
    assert any(i.level == "warn" and "OCR" in i.message for i in game.validate())


def test_extends_semantics_match_vmharvest() -> None:
    """extends + disabled 只标记同名项，不删除（否则面板关不掉）。"""
    game = demo_workspace().games[0]
    lite = game.flow_by_key("lite")
    flow = Flow(key="only_appearance", label="只要外观", extends="lite",
                items=[{"kind": "block", "block": "open_bag", "disabled": True, "id": "a"}])
    game.flows.append(flow)
    names = [i.get("block") for i in game.resolved_items(flow)]
    # open_bag 被禁用但仍在；back_to_main 也还在
    assert "open_bag" in names
    assert names.count("back_to_main") == 2
    disabled = [i for i in game.resolved_items(flow) if i.get("block") == "open_bag"]
    assert disabled and disabled[0]["disabled"] is True
    assert lite is not None


# ---------------------------------------------------------------------------
# 与真实 vmharvest 解析器一致（找不到 vmharvest 就跳过）
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def vmharvest():
    try:
        sys.path.insert(0, r"E:\deepseek\vmharvest")
        from vmharvest.flows import FlowBook  # noqa: F401
    except Exception:  # pragma: no cover
        pytest.skip("vmharvest 不在本机")
    return True


def test_every_flow_parses_with_real_vmharvest(vmharvest) -> None:
    from vmharvest.flows import FlowBook

    ws = demo_workspace()
    game = ws.games[0]
    book = FlowBook.parse(pub.game_to_flow_json(game))
    for flow in game.flows:
        assert book.flows[flow.key].expand(book.library)


def test_expansion_identical_to_vmharvest(vmharvest) -> None:
    from vmharvest.flows import FlowBook

    ws = demo_workspace()
    game = ws.games[0]
    for flow in game.flows:
        game.active_flow = flow.key
        # 每条流程单独解析：片段 @core 是"引用"，编辑后结果应即时生效
        book = FlowBook.parse(pub.game_to_flow_json(game))
        vm = [(s.action, s.name, s.shot_name)
              for s in book.flows[flow.key].expand(book.library)]
        mine = [(s.action, s.name, s.file if s.action == "shot" else "")
                for s in game.expanded_steps()]
        assert vm == mine, flow.key


def test_shots_match_vmharvest(vmharvest) -> None:
    from vmharvest.flows import FlowBook

    ws = demo_workspace()
    game = ws.games[0]
    for flow in game.flows:
        game.active_flow = flow.key
        book = FlowBook.parse(pub.game_to_flow_json(game))
        vm = [s.shot_name for s in book.flows[flow.key].expand(book.library)
              if s.action == "shot"]
        assert vm == game.shots_of_flow(game.active()), flow.key


@pytest.mark.skipif(not REAL_FLOW.exists(), reason="没有实机验证过的那份 flow.json")
def test_import_real_flow_json_keeps_structure(vmharvest) -> None:
    """把 app 实际吃过的脚本导进来再导出，关键结构不能丢。"""
    real = json.loads(REAL_FLOW.read_text(encoding="utf-8"))
    game = pub.game_from_flow_json(real)
    assert game.key == real["game"]["key"]
    assert len(game.blocks) == len(real["blocks"])
    assert {f.key for f in game.flows} == set(real["flows"])
    assert game.fragments == real["fragments"]
    assert game.keymap_coords() == {k: list(v) for k, v in real["keymap"].items()}
    # use（积木依赖）必须保住
    for key, block in real["blocks"].items():
        if "use" in block:
            assert game.block_by_key(key).use == block["use"]
    # 重新导出后仍能被 vmharvest 解析，且展开结果一致
    from vmharvest.flows import FlowBook
    out = pub.game_to_flow_json(game)
    book = FlowBook.parse(out)
    assert set(book.flows) == set(real["flows"])


# ---------------------------------------------------------------------------
# 发布包（协议 §1、§2）
# ---------------------------------------------------------------------------
def test_next_version_increments_same_day() -> None:
    from datetime import datetime
    day = datetime(2026, 11, 16)
    assert pub.next_version("", day) == "2026.11.16.1"
    assert pub.next_version("2026.11.16.1", day) == "2026.11.16.2"
    assert pub.next_version("2026.11.15.9", day) == "2026.11.16.1"


def test_publish_release_writes_protocol_layout(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    result = pub.publish_release(game, tmp_path, notes="测试发布")
    assert result.ok
    version = result.version
    root = _game_release_root(tmp_path, game.key)
    flow_path = root / version / "flow.json"
    assert flow_path.is_file()
    latest = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    assert latest["schema"] == 1
    assert latest["game_key"] == game.key
    data = flow_path.read_bytes()
    item = latest["files"][0]
    assert item["path"] == "flow.json"
    assert item["size"] == len(data)
    assert item["sha256"] == hashlib.sha256(data).hexdigest()
    # sha256 必须是小写十六进制（app 用严格正则校验）
    assert item["sha256"] == item["sha256"].lower()
    assert len(item["sha256"]) == 64


def test_failure_json_ships_beside_flow_json(tmp_path: Path) -> None:
    """弹窗/失败策略单独一份 failure.json：改兜底不用重发整个流程。"""
    game = demo_workspace().games[0]
    game.dismiss = [{"match": {"by": "ocr", "text": "关闭"}},
                    {"match": {"by": "ocr", "text": "公 告"}, "press": "esc"}]
    game.failure = FailureSetting(rules=[
        FailureRule(when="fail_streak", count=2, action="relaunch", rounds=1),
        FailureRule(when="blank", action="stop"),
        FailureRule(when="frozen", frames=4, action="wait", seconds=30),
    ])
    result = pub.publish_release(game, tmp_path)
    assert result.ok, result.message
    root = _game_release_root(tmp_path, game.key)
    failure_path = root / result.version / "failure.json"
    assert failure_path.is_file()
    assert result.failure_path == failure_path

    payload = json.loads(failure_path.read_text(encoding="utf-8"))
    assert payload["schema"] == pub.FAILURE_SCHEMA
    assert payload["game"]["key"] == game.key
    assert payload["dismiss"] == game.dismiss
    assert payload["failure"] == {"rules": [
        {"when": "fail_streak", "count": 2, "action": "relaunch", "rounds": 1},
        {"when": "blank", "action": "stop"},
        {"when": "frozen", "frames": 4, "action": "wait", "seconds": 30.0},
    ]}

    # latest.json 要把这份列进去，但 required=false —— 老采集端不认它
    latest = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    entries = {f["path"]: f for f in latest["files"]}
    # 演示数据带键盘键，所以还会有 keymap.<game>.json
    assert set(entries) == {"flow.json", "failure.json", f"keymap.{game.key}.json"}
    assert entries["failure.json"]["required"] is False
    assert entries["failure.json"]["required"] is not True
    data = failure_path.read_bytes()
    assert entries["failure.json"]["size"] == len(data)
    assert entries["failure.json"]["sha256"] == hashlib.sha256(data).hexdigest()

    # 回读校验也得认这份文件
    ok, message = pub.verify_release(tmp_path, game_key=game.key)
    assert ok, message

    # flow.json 里照样带这两段，老采集端不认单独文件也能兜底
    flow = json.loads((root / result.version / "flow.json").read_text(encoding="utf-8"))
    assert flow["dismiss"] == game.dismiss
    assert flow["failure"]["rules"][0]["action"] == "relaunch"


def test_failure_json_skipped_when_nothing_configured(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    game.dismiss = []
    game.failure = FailureSetting()
    result = pub.publish_release(game, tmp_path)
    assert result.ok, result.message
    assert result.failure_path is None
    root = _game_release_root(tmp_path, game.key)
    assert not (root / result.version / "failure.json").exists()
    latest = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    names = [f["path"] for f in latest["files"]]
    assert "failure.json" not in names
    # 演示数据本身带键盘键，所以会有 keymap，但它不是因为 failure 才出现的
    assert names[0] == "flow.json"


def test_failure_setting_roundtrips_through_flow_json() -> None:
    game = demo_workspace().games[0]
    game.dismiss = [{"match": {"by": "ocr", "text": "公告"}, "key": "back"}]
    game.failure = FailureSetting(rules=[
        FailureRule(when="text", text="连接失败", action="relaunch", rounds=2),
        FailureRule(when="empty_ocr", action="stop"),
    ])
    flow = pub.game_to_flow_json(game)
    assert flow["dismiss"] == game.dismiss
    assert flow["failure"] == {"rules": [
        {"when": "text", "text": "连接失败", "action": "relaunch", "rounds": 2},
        {"when": "empty_ocr", "action": "stop"},
    ]}
    back = pub.game_from_flow_json(json.loads(json.dumps(flow)))
    assert back.dismiss == game.dismiss
    assert back.failure.as_dict() == game.failure.as_dict()


def test_failure_setting_reads_legacy_fixed_fields() -> None:
    """第一版是固定几个字段，老配置要能读成规则，不能丢。"""
    legacy = {"abort_after": 2, "relaunch": True, "relaunch_rounds": 3,
              "guard": {"blank": True, "frozen": True}, "frozen_frames": 5}
    setting = FailureSetting.from_dict(legacy)
    assert [r.summary() for r in setting.rules] == [
        "连挂 2 步 → 重进游戏（最多 3 轮）",
        "全黑或全白（游戏挂了） → 停下来报警",
        "连拍 5 张一样 → 停下来报警",
    ]


def test_failure_rules_are_a_real_list() -> None:
    """规则是列表：想加多少条加多少条，按顺序试，不是几个固定开关。"""
    rules = [FailureRule(when="text", text=f"错误{i}", action="stop") for i in range(12)]
    setting = FailureSetting(rules=rules)
    assert len(setting.as_dict()["rules"]) == 12
    # 每种情况、每种动作都必须能配出来
    for when in FAILURE_TRIGGERS:
        for action in FAILURE_ACTIONS:
            leak = FailureSetting(rules=[FailureRule(when=when, action=action, text="x")])
            issues: list = []
            leak.validate(issues)
            assert not [i for i in issues if i.level == "error"], (when, action, issues)
    setting.validate(issues)


def test_failure_rule_validation() -> None:
    issues: list = []
    FailureSetting(rules=[FailureRule(when="text", text="", action="stop")]).validate(issues)
    assert any("文字没填" in i.message for i in issues)


def test_launch_json_ships_and_stays_out_of_flow_json(tmp_path: Path) -> None:
    """启动方式：按游戏存一份、单独推 launch.json，**不进 flow.json**。"""
    game = demo_workspace().games[0]
    game.launch = LaunchSetting(slots=["1号客户端", "2号客户端"],
                               click_launcher=False,
                               launch_timeout_s=180.0)
    result = pub.publish_release(game, tmp_path)
    assert result.ok, result.message
    root = _game_release_root(tmp_path, game.key)
    launch_path = root / result.version / "launch.json"
    assert launch_path.is_file()
    assert result.launch_path == launch_path

    payload = json.loads(launch_path.read_text(encoding="utf-8"))
    assert payload["schema"] == pub.LAUNCH_SCHEMA
    assert payload["game"]["key"] == game.key
    assert payload["launch"] == {"slots": ["1号客户端", "2号客户端"],
                                "click_launcher": False,
                                "launch_timeout_s": 180.0}

    # flow.json 是对外定死的协议，不能因为加启动配置就多出一段
    flow = json.loads((root / result.version / "flow.json").read_text(encoding="utf-8"))
    assert "launch" not in flow

    latest = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    entries = {f["path"]: f for f in latest["files"]}
    assert entries["launch.json"]["required"] is False
    data = launch_path.read_bytes()
    assert entries["launch.json"]["size"] == len(data)
    assert entries["launch.json"]["sha256"] == hashlib.sha256(data).hexdigest()
    ok, message = pub.verify_release(tmp_path, game_key=game.key)
    assert ok, message


def test_launch_json_skipped_at_defaults(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    game.launch = LaunchSetting()
    result = pub.publish_release(game, tmp_path)
    assert result.ok, result.message
    assert result.launch_path is None
    root = _game_release_root(tmp_path, game.key)
    assert not (root / result.version / "launch.json").exists()


def test_launch_setting_survives_studio_json() -> None:
    """launch 要跟着 studio.json 存下来，否则关一次 studio 就丢了。"""
    game = Game(key="g", name="G")
    game.launch = LaunchSetting(slots=["1号客户端", "2号客户端", "开始游戏"],
                               click_launcher=False, launch_timeout_s=90.0,
                               prefer_launcher=False, check_after_click=False)
    back = Game.from_dict(json.loads(json.dumps(game.as_dict())))
    assert back.launch.as_dict() == game.launch.as_dict()


def test_launch_split_buttons_handles_fullwidth() -> None:
    assert LaunchSetting.split_buttons("1号客户端；2号客户端") == ["1号客户端", "2号客户端"]
    assert LaunchSetting.split_buttons("a，b、c,d;e") == ["a", "b", "c", "d", "e"]
    assert LaunchSetting.split_buttons("  ") == []
    assert LaunchSetting.split_buttons("开始游戏") == ["开始游戏"]


def test_dismiss_validation_rejects_engine_incompatible_rules() -> None:
    """弹窗规则写错不是"不生效"，而是整份 flow.json 解析失败——必须提前拦住。"""
    game = demo_workspace().games[0]

    def errors_for(dismiss):
        game.dismiss = dismiss
        return [i for i in game.validate() if "弹窗" in i.where and i.level == "error"]

    # key 只能是 back/home；ESC 必须写 press
    assert errors_for([{"match": {"by": "ocr", "text": "公告"}, "key": "esc"}])
    # tap 只收整数像素，比例坐标会被截断成 0 点左上角
    assert errors_for([{"match": {"by": "ocr", "text": "断线"}, "tap": [0.5, 0.83]}])
    # 字没有 vs 空文字
    assert errors_for([{"by": "ocr", "text": ""}])
    # 不是对象
    assert errors_for(["garbage"])
    # 负坐标
    assert errors_for([{"match": {"by": "ocr", "text": "x"}, "tap": [-1, 5]}])
    # 有 match 没动作 —— 引擎会把它当裸 match 解析，直接报错
    assert errors_for([{"match": {"by": "ocr", "text": "公告"}}])
    # 多余键（注释）会让 Match.parse 失败
    assert errors_for([{"match": {"by": "ocr", "text": "x"}, "press": "esc", "//": "说明"}])

    # 合法写法一律放行
    assert not errors_for([
        {"match": {"by": "ocr", "text": "公告"}, "press": "esc"},
        {"match": {"by": "ocr", "text": "返回"}, "key": "back"},
        {"match": {"by": "ocr", "text": "首页"}, "key": "home"},
        {"by": "ocr", "text": "断线重连"},
        {"match": {"by": "ocr", "text": "位置"}, "tap": [100, 200]},
    ])
    game.dismiss = []


def test_workspace_dismiss_rules_publish_and_parse_in_engine(tmp_path: Path, vmharvest) -> None:
    """保存和发布工作区后，真实引擎应保留每条弹窗规则的识别文字和动作。"""
    from vmharvest.flows import parse_game_flow

    ws = demo_workspace()
    ws.games[0].dismiss = [
        {"match": {"by": "ocr", "text": "公告"}, "press": "esc"},
        {"match": {"by": "ocr", "text": "返回首页"}, "key": "home"},
    ]
    workspace_file = tmp_path / "studio.json"
    ws.save(workspace_file)
    game = Workspace().load(workspace_file).games[0]
    result = pub.publish_release(game, tmp_path / "published")
    assert result.ok, result.message
    parsed = parse_game_flow(json.loads(result.flow_path.read_bytes()))
    assert parsed.dismiss, f"{game.key}: 弹窗配置被引擎丢了"
    assert [(match.text, action) for match, action in parsed.dismiss] == [
        ("公告", {"press": "esc"}), ("返回首页", "home"),
    ]


def test_launch_setting_reads_legacy_fields() -> None:
    """老数据（launch_buttons + client_slot / client_index）要能读，不能丢。"""
    back = LaunchSetting.from_dict({"client_index": 3, "launch_buttons": ["a"]})
    assert "3号" in back.slots and "a" in back.slots, back.slots

    only_slot = LaunchSetting.from_dict({"client_slot": "二号"})
    assert only_slot.slots == ["二号"]

    only_buttons = LaunchSetting.from_dict({"launch_buttons": ["开始游戏"]})
    assert only_buttons.slots == ["开始游戏"]

    # 空 -> 空
    assert LaunchSetting.from_dict({}).slots == []


def test_launch_slots_is_open_ended() -> None:
    """要开几个由用户说了算：启动器上有 5 个也可以只开 2 个，也可以开 5 个。"""
    two = LaunchSetting(slots=["3号客户端", "5号客户端"])
    assert two.as_dict()["slots"] == ["3号客户端", "5号客户端"]

    five = LaunchSetting(slots=[f"{i}号客户端" for i in range(1, 6)])
    assert len(five.as_dict()["slots"]) == 5

    # 不等于启动器上摆着几个，也没有上限
    assert len(LaunchSetting(slots=[f"入口{i}" for i in range(30)]).as_dict()["slots"]) == 30


def test_release_verify_roundtrip(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    pub.publish_release(game, tmp_path)
    ok, message = pub.verify_release(tmp_path)
    assert ok, message


def test_release_verify_catches_tampering(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    result = pub.publish_release(game, tmp_path)
    (_game_release_root(tmp_path, game.key) / result.version / "flow.json").write_text("{}", encoding="utf-8")
    ok, message = pub.verify_release(tmp_path)
    assert not ok
    assert "不符" in message


def test_old_version_directories_are_kept(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    first = pub.publish_release(game, tmp_path, version="2026.11.16.1")
    second = pub.publish_release(game, tmp_path, version="2026.11.16.2")
    assert first.ok and second.ok
    root = _game_release_root(tmp_path, game.key)
    assert (root / "2026.11.16.1" / "flow.json").is_file()
    assert (root / "2026.11.16.2" / "flow.json").is_file()


def test_invalid_version_rejected(tmp_path: Path) -> None:
    game = demo_workspace().games[0]
    result = pub.publish_release(game, tmp_path, version="../escape")
    assert not result.ok


def test_push_blocked_on_error(tmp_path: Path) -> None:
    ws = demo_workspace()
    game = ws.games[0]
    game.key = "BAD KEY"
    result = pub.push(ws, game, ws.targets[0], output_root=tmp_path, dry_run=True)
    assert not result.ok
    assert not any(tmp_path.glob("**/*.flow.json"))


def test_push_desktop_writes_only_own_directory(tmp_path: Path) -> None:
    """桌面 exe 推送 = 热更包 + 本地导出包，两者都只写自己的目录。"""
    ws = demo_workspace()
    game = ws.games[0]
    target = next(t for t in ws.targets if t.kind == "desktop")
    out = tmp_path / "packages"
    release_dir = tmp_path / "releases"
    target.release_dir = str(release_dir)

    result = pub.push(ws, game, target, output_root=out)
    assert result.ok, [s for s in result.steps]
    assert result.version, "桌面 exe 也应该产出热更版本号"

    # 热更包：latest.json + releases/<version>/flow.json
    latest = json.loads((_game_release_root(release_dir, game.key) / "latest.json").read_text(encoding="utf-8"))
    assert latest["game_key"] == game.key
    assert (_game_release_root(release_dir, game.key) / latest["version"] / "flow.json").is_file()

    # 本地导出包：只放一份脚本本体，用 vmharvest 认的 `<游戏>.flow.json` 名字
    files = sorted(p.name for p in (out / game.key).iterdir())
    assert f"{game.key}.flow.json" in files
    assert "flow.json" not in files
    assert "config.local.json" in files


# ---------------------------------------------------------------------------
# 删除 / 重命名（用户反馈的 bug）
# ---------------------------------------------------------------------------
def test_delete_block_cleans_all_references() -> None:
    """删积木要把流程项、前置引用、片段成员一起清掉，否则导出就是坏配置。"""
    game = demo_workspace().games[0]
    target = "open_menu"
    assert any(b.use == target for b in game.blocks)
    game.blocks = [b for b in game.blocks if b.key != target]
    for flow in game.flows:
        flow.items = [i for i in flow.items if i.get("block") != target]
    for other in game.blocks:
        if other.use == target:
            other.use = ""
    for name, body in list(game.fragments.items()):
        game.fragments[name] = [b for b in body if b != target]
    assert game.block_by_key(target) is None
    for flow in game.flows:
        assert not any(i.get("block") == target for i in flow.items)
    for other in game.blocks:
        assert other.use != target
    # 清理干净后不应再有引用类报错
    assert [e for e in game.errors() if "积木" in e.message] == []


def test_fragment_item_is_not_a_block_lookup() -> None:
    """片段项用 @core 表示，不能当成积木 key 去查（否则报"找不到积木"）。"""
    game = demo_workspace().games[0]
    flow = game.flow_by_key("full")
    fragment_items = [i for i in flow.items if str(i.get("block", "")).startswith("@")]
    assert fragment_items, "示例里应有片段引用"
    name = str(fragment_items[0]["block"]).lstrip("@")
    assert game.block_by_key("@" + name) is None      # 积木表里没有 @core
    assert name in game.fragments                     # 但在片段表里


def test_icons_render_without_font_glyphs() -> None:
    """图标是矢量的，缺字形也不会变成方块。"""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:  # pragma: no cover
        pytest.skip("没有 PySide6")
    app = QApplication.instance() or QApplication([])
    from studio.themes import icon

    for name in ("plus", "copy", "refresh", "trash", "layers", "pen",
                 "grip_h", "fragment", "settings", "monitor", "phone"):
        assert not icon(name, "#FFFFFF", 16).pixmap(16, 16).isNull(), name
    del app


def test_esc_key_closes_panel(vmharvest) -> None:
    """vmharvest 2026-11-16：关面板改用 ESC（press: esc），要能贯穿导出。"""
    from vmharvest.flows import FlowBook

    ws = demo_workspace()
    game = ws.games[0]
    assert "esc" in game.press_keys(), "键位表里应有 esc"
    back = game.block_by_key("back_to_main")
    assert back.steps[0].match.by == "press"
    assert back.steps[0].match.key == "esc"
    book = FlowBook.parse(pub.game_to_flow_json(game))
    esc_hits = 0
    for spec in book.flows.values():
        for step in spec.expand(book.library):
            if step.match is not None and step.match.by == "press" and step.match.key == "esc":
                esc_hits += 1
    assert esc_hits > 0


def test_emulator_target_uses_key_post(vmharvest) -> None:
    """模拟器目标要出 key-post（定向投递，多开可并发），且能被 vmharvest 解析。"""
    from vmharvest.main import Settings

    ws = demo_workspace()
    game = ws.games[0]
    emu = next(t for t in ws.targets if t.kind == "emulator")
    config = pub.game_to_config(ws, game, emu)
    assert config["vmharvest"]["mode"] == "key-post"
    settings = Settings.from_dict(config["vmharvest"])
    assert settings.mode == "key-post"


# ---------------------------------------------------------------------------
# 流程管理（用户反馈：没法删除流程 / 新建流程抢了默认）
# ---------------------------------------------------------------------------
def _delete_flow(game: Game, key: str) -> str:
    """FlowPage.delete_flow 去掉确认框后的等价逻辑。"""
    if len(game.flows) <= 1:
        return "blocked"
    game.flows = [f for f in game.flows if f.key != key]
    if game.active_flow == key:
        game.active_flow = game.flows[0].key
    return "deleted"


def test_new_flow_does_not_steal_default() -> None:
    """新建的空流程不能抢走默认流程，否则一推送就把能用的流程换成空的。"""
    game = demo_workspace().games[0]
    default = game.active_flow
    game.flows.append(Flow(key="flow", label="新流程", items=[]))
    assert game.active_flow == default


def test_delete_flow_switches_default() -> None:
    game = demo_workspace().games[0]
    old = game.active_flow
    assert _delete_flow(game, old) == "deleted"
    assert old not in [f.key for f in game.flows]
    assert game.active_flow in [f.key for f in game.flows]
    assert not game.errors()


def test_cannot_delete_last_flow() -> None:
    game = demo_workspace().games[0]
    while len(game.flows) > 1:
        _delete_flow(game, game.flows[-1].key)
    assert _delete_flow(game, game.flows[0].key) == "blocked"
    assert len(game.flows) == 1


def test_help_diagrams_render() -> None:
    """帮助页的示意图必须是矢量现画的（缺字形也不会空白）。"""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PySide6.QtWidgets import QApplication
    except Exception:  # pragma: no cover
        pytest.skip("没有 PySide6")
    app = QApplication.instance() or QApplication([])
    from studio import diagrams

    for func in (diagrams.workflow_diagram, diagrams.drag_diagram,
                 diagrams.release_diagram, diagrams.sendmethod_diagram):
        pix = func(760)
        assert not pix.isNull() and pix.width() > 0 and pix.height() > 0
    del app


def test_help_topics_cover_main_features() -> None:
    """功能说明要覆盖：上手、流程、键位、发布、发键方式、FAQ。"""
    from studio.page_help import TOPICS

    keys = {key for key, _label, _sub in TOPICS}
    assert {"start", "flow", "keymap", "publish", "modes", "faq"} <= keys


def test_pushworker_kwargs_match_push_signature() -> None:
    """GUI 传给 push() 的每个关键字，publish.push() 都必须真的接受。

    2026-11-17 的真实故障：重写 publish.py 时弄丢了 sync_vm，
    但 PushWorker 还在传，点推送就 TypeError。这类参数漂移必须被测试拦住。
    """
    import inspect
    import re

    from studio import publish as pub_mod
    from studio.page_publish import PushWorker

    source = inspect.getsource(PushWorker.run)
    start = source.find("pub.push(")
    assert start >= 0, "PushWorker 里找不到 pub.push("
    call = source[start:]
    depth = 0
    end = 0
    for index, char in enumerate(call):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                end = index + 1
                break
    kwargs = set(re.findall(r"(\w+)\s*=", call[:end]))
    kwargs.discard("pub")

    params = inspect.signature(pub_mod.push).parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    accepts = {n for n, p in params.items()
               if p.kind in (inspect.Parameter.KEYWORD_ONLY,
                             inspect.Parameter.POSITIONAL_OR_KEYWORD)}
    assert kwargs, "没抓到任何关键字，检查解析逻辑"
    if not has_var_kw:
        assert kwargs <= accepts, f"push() 不认识这些参数：{sorted(kwargs - accepts)}"


def test_push_accepts_gui_kwargs_end_to_end() -> None:
    """按 GUI 的调用方式真跑一次预演推送，不能再 TypeError。"""
    from studio.model import Target

    ws = demo_workspace()
    target = Target(name="脚本热更", kind="app")
    result = pub.push(ws, ws.games[0], target, token="", dry_run=True,
                      log=lambda _m: None, deploy_keys=False, sync_vm=False,
                      notes="", version="")
    assert result.ok, result.steps


def test_release_rejects_game_key_mismatch(tmp_path: Path) -> None:
    """handoff：game_key 必须等于 flow.json 的 game.key，否则 app 报 game_mismatch。

    这里构造一个"内存里 key 和生成的 flow.json 不一致"的场景（例如导入别人脚本
    后改了 key），发布必须被拒绝，而不是发出一份 app 会拒绝的包。
    """
    from studio import publish as pub_mod

    game = demo_workspace().games[0]
    original = game.key
    game.key = "changed_key"                 # 内存里改了
    # 让生成的 flow.json 仍旧写原来的 key（模拟对象状态不一致）
    real_builder = pub_mod.game_to_flow_json

    def mismatched(g):
        data = real_builder(g)
        data["game"]["key"] = original
        return data

    pub_mod.game_to_flow_json = mismatched
    try:
        result = pub_mod.publish_release(game, tmp_path)
    finally:
        pub_mod.game_to_flow_json = real_builder
    assert not result.ok
    assert "不一致" in result.message or "game_key" in result.message
    # 不应留下 latest.json
    assert not (pub_mod.releases_dir(tmp_path) / "latest.json").exists()


def test_latest_json_uses_lowercase_sha256(tmp_path: Path) -> None:
    """handoff：sha256 必须小写（app 用严格正则校验）。"""
    import re as _re

    game = demo_workspace().games[0]
    result = pub.publish_release(game, tmp_path)
    assert result.ok
    root = _game_release_root(tmp_path, game.key)
    latest = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    sha = latest["files"][0]["sha256"]
    assert _re.fullmatch(r"[0-9a-f]{64}", sha), sha
    # 且与 flow.json 真实内容一致
    data = (root / result.version / "flow.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == sha


def test_old_versions_are_kept(tmp_path: Path) -> None:
    """handoff：旧版本目录别删（app 回滚、排查要用）。"""
    game = demo_workspace().games[0]
    first = pub.publish_release(game, tmp_path)
    second = pub.publish_release(game, tmp_path)
    assert first.ok and second.ok
    root = _game_release_root(tmp_path, game.key)
    assert (root / first.version / "flow.json").is_file()
    assert (root / second.version / "flow.json").is_file()


def test_server_rejects_occupied_port(tmp_path: Path) -> None:
    """端口被占用必须失败，不能"看起来启动成功"却让旧服务继续应答。

    2026-11-17 的真实故障：上一个 studio 实例占着 19010、返回旧版本，
    新实例以为自己的服务起来了，手机/agent 一直报「已是最新」。
    """
    from studio.server import ReleaseServer

    game = demo_workspace().games[0]
    first = pub.publish_release(game, tmp_path)
    assert first.ok
    port = 19330
    a = ReleaseServer(tmp_path, host="127.0.0.1", port=port)
    assert a.start(), a.error
    try:
        b = ReleaseServer(tmp_path, host="127.0.0.1", port=port)
        ok = b.start()
        try:
            assert not ok, "端口被占用却绑定成功（allow_reuse_address 没关）"
            assert b.error
        finally:
            b.stop()
    finally:
        a.stop()


def test_server_local_check_detects_stale_version(tmp_path: Path) -> None:
    """按期望版本校验：端口上是旧版本时必须报错。"""
    from studio.server import ReleaseServer

    game = demo_workspace().games[0]
    old = pub.publish_release(game, tmp_path, version="2026.11.16.2")
    assert old.ok
    port = 19331
    server = ReleaseServer(tmp_path, host="127.0.0.1", port=port)
    assert server.start(), server.error
    try:
        ok, message = server.local_check(expect_version="2026.11.17.1")
        assert not ok
        assert "旧版本" in message
        ok2, _ = server.local_check(expect_version="2026.11.16.2")
        assert ok2
    finally:
        server.stop()


def test_probe_rejects_bad_arguments() -> None:
    assert not pub.probe_dispatcher("ftp://x", "dev", "t" * 20).ok
    assert not pub.probe_dispatcher("http://x", "", "t" * 20).ok
    assert not pub.probe_dispatcher("http://x", "dev", "short").ok


# ---------------------------------------------------------------------------
# 流程操作
# ---------------------------------------------------------------------------
def test_shots_follow_flow_order() -> None:
    game = demo_workspace().games[0]
    game.active_flow = "lite"
    assert game.shots_of_flow(game.active()) == ["02_inventory.png", "07_appearance.png"]


def test_disabled_item_is_skipped() -> None:
    game = demo_workspace().games[0]
    game.active_flow = "lite"
    before = len(game.expanded_steps())
    game.active().items[0]["disabled"] = True
    assert len(game.expanded_steps()) < before


def test_block_level_file_alone_counts_as_output() -> None:
    game = demo_workspace().games[0]
    game.blocks = [Block(key="open_bag", label="背包", file="01_bag.png",
                         steps=[Step(name="点", action="tap",
                                     match=Match(by="coords", x=1, y=2))])]
    game.flows = [Flow(key="f", label="f",
                       items=[{"kind": "block", "block": "open_bag", "id": "a"}])]
    game.active_flow = "f"
    game.keys = [KeyBinding(action="k", label="k", kind="coords", x=1, y=1)]
    assert game.shots_of_flow(game.active()) == ["01_bag.png"]
    assert [s.action for s in game.expanded_steps()] == ["tap", "shot"]


# ---------------------------------------------------------------------------
# 通用积木（presets）
# ---------------------------------------------------------------------------
def test_presets_only_use_actions_the_engine_supports() -> None:
    """每一块预设里出现的动作，都必须是 vmharvest Step.parse 认得的。

    动作集合**从引擎本体读**，不在这里手抄一份——手抄的那份总会落后：
    引擎 2026-12-01 加了 ``detect`` / ``detect_tap``（视觉检测），
    手抄列表不知道，就会把"引擎明明支持"误报成失败。
    """
    from studio import presets as pre

    root = Path(r"E:\deepseek\vmharvest")
    if not (root / "vmharvest" / "rules.py").is_file():
        pytest.skip("桌面引擎仓库不在本机")
    import sys

    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from vmharvest.rules import STEP_ACTIONS as ENGINE_ACTIONS
    except ImportError:
        pytest.skip("桌面引擎不可导入")

    game = demo_workspace().games[0]
    for preset in pre.PRESETS:
        for step in preset.build(game):
            assert step.action in ENGINE_ACTIONS, (preset.key, step.action)

    # 不再有"不自动装"的特殊积木：一键全装必须一块不落
    before = {b.key for b in game.blocks}
    result = pre.install_presets(game)
    installed = {b.key for b in game.blocks} - before
    assert installed == {p.key for p in pre.PRESETS}
    assert not result["skipped"]


def test_library_button_shows_when_anything_is_missing() -> None:
    """有没装的积木时，「装通用积木」按钮必须露出来。

    回归：我把分母改成只数普通积木后，``total_have < total_all`` 恒为假，
    按钮永久消失——用户说的「之前新增积木重启后会有安装按钮，现在没了」。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio import presets as pre
    from studio.flowcanvas import BlockLibrary

    game = demo_workspace().games[0]
    game.blocks = []
    pre.install_presets(game)
    # 手动删掉一块，制造"还有没装的"
    dropped = pre.PRESETS[0].key
    game.blocks = [b for b in game.blocks if b.key != dropped]

    lib = BlockLibrary()
    lib.bind(game)
    lib.show()          # isVisible() 要先真的显示过才有意义
    assert lib.btn_presets.isVisible(), "还有积木没装，按钮却藏起来了"
    assert f"{len(pre.PRESETS) - 1}/{len(pre.PRESETS)}" in lib.lbl_presets.text()

    # 补齐 → 这时才该隐藏
    pre.install_presets(game)
    lib.bind(game)
    assert not lib.btn_presets.isVisible(), "全装齐了按钮还在"
    lib.deleteLater()


def test_branch_preset_counts_toward_total() -> None:
    """条件分支现在能自动装，也要计入 20/20。"""
    from studio import presets as pre

    game = demo_workspace().games[0]
    game.blocks = []
    pre.install_presets(game)
    counts = pre.preset_counts(game)
    total = sum(counts[f"{g.key}_total"] for g in pre.PRESET_GROUPS)
    # 分母必须等于预设总数——加新积木时这里自动跟上，不用改测试
    assert total == len(pre.PRESETS)
    branch = [p for p in pre.PRESETS if p.group == "branch"]
    # 按组内实际数量算，别写死 1——加积木时这里不该再改
    assert counts["branch"] == len(branch) and counts["branch_total"] == len(branch)


def test_preset_counters_cover_every_preset() -> None:
    """进度分母 = 全部预设，装完就是 20/20。

    历史：条件分支曾经引擎跑不了、不进分母，于是装完显示 19/20，
    按钮一直可点，用户以为还有一块没装上去反复点。
    引擎支持 branch 之后就没有这种"例外积木"了。
    """
    from studio import presets as pre

    game = demo_workspace().games[0]
    game.blocks = []
    pre.install_presets(game)          # 一键全装

    have = {b.key for b in game.blocks}
    assert have == {p.key for p in pre.PRESETS}

    counts = pre.preset_counts(game)
    total = sum(counts[f"{g.key}_total"] for g in pre.PRESET_GROUPS)
    assert total == len(pre.PRESETS), "分母应该是全部预设"
    assert counts["branch_total"] == len([p for p in pre.PRESETS if p.group == "branch"])
    assert any(p.group == "branch" for p in pre.PRESETS)


def test_install_by_group_still_works() -> None:
    """按分组补装（「＋ 补装」按钮）必须照装。

    回归：曾把保护条件写成 ``want_keys is None``，而按分组补装传的是
    ``groups=[...]``（want_keys 仍是 None），于是**所有按分组补装都被跳过**，
    「＋ 补装」按钮点了完全没反应。
    """
    from studio import presets as pre

    game = demo_workspace().games[0]
    # 先清空，确保是真空
    game.blocks = []
    result = pre.install_presets(game, groups=["branch"])
    assert "branch_if_text" in result["added"], result
    # 按组内实际数量算，别写死 1——加积木时这里不该再改
    assert pre.preset_counts(game).get("branch") == len(
        [p for p in pre.PRESETS if p.group == "branch"])

    # 普通分组也要能补装
    result = pre.install_presets(game, groups=["base"])
    assert "wait_seconds" in result["added"], result

    # 一键全装同样一块不落
    game.blocks = []
    result = pre.install_presets(game)
    assert not result["skipped"]
    assert {p.key for p in pre.PRESETS} <= {b.key for b in game.blocks}


def test_branch_preset_is_installed_normally() -> None:
    """分支积木跟其他 19 块一样：在库里、一键能装、能被引擎加载。"""
    from studio import presets as pre

    branch = [p for p in pre.PRESETS if p.group == "branch"]
    assert branch, "积木库里没有「条件分支」分组"
    preset = next(p for p in branch if p.key == "branch_if_text")
    assert not hasattr(preset, "needs_engine"), \
        "needs_engine 已经不需要了，引擎支持 branch"
    assert "条件分支" in [g.label for g in pre.PRESET_GROUPS]

    steps = preset.build(demo_workspace().games[0])
    assert steps[0].action == "branch"
    assert steps[0].then_steps and steps[0].else_steps

    game = demo_workspace().games[0]
    result = pre.install_presets(game)
    assert "branch_if_text" in result["added"]


def test_presets_pass_studio_validation() -> None:
    """装进游戏后整体校验不新增 error（否则推送会被拦下）。"""
    from studio import presets as pre

    game = demo_workspace().games[0]
    before = len(game.errors())
    result = pre.install_presets(game)
    assert len(result["added"]) == len(pre.PRESETS)
    assert not result["skipped"]
    assert len(game.errors()) == before, [i.message for i in game.errors()]


def test_install_presets_is_idempotent() -> None:
    """再装一次不覆盖、不重复；overwrite=True 才替换。"""
    from studio import presets as pre

    game = demo_workspace().games[0]
    pre.install_presets(game)
    count = len(game.blocks)
    again = pre.install_presets(game)
    assert not again["added"] and len(again["skipped"]) == len(pre.PRESETS)
    assert len(game.blocks) == count

    # 用户改过的积木不能被默认覆盖
    block = game.block_by_key("wait_seconds")
    block.steps[0].seconds = 99.0
    pre.install_presets(game)
    assert game.block_by_key("wait_seconds").steps[0].seconds == 99.0
    pre.install_presets(game, overwrite=True)
    assert game.block_by_key("wait_seconds").steps[0].seconds == 3.0
    assert len(game.blocks) == count


def test_install_presets_single_group() -> None:
    from studio import presets as pre

    game = demo_workspace().games[0]
    result = pre.install_presets(game, groups=["robust"])
    expected = [p.key for p in pre.PRESETS if p.group == "robust"]
    assert result["added"] == expected
    assert all(game.block_by_key(k) is not None for k in expected)


def test_presets_survive_flow_json_roundtrip() -> None:
    """预设经 flow.json 推出去再读回来，动作序列一个不差。"""
    from studio import presets as pre

    game = demo_workspace().games[0]
    pre.install_presets(game)
    keys = [p.key for p in pre.PRESETS]
    game.flows[0].items = list(game.flows[0].items) + [
        {"kind": "block", "block": k, "disabled": False, "id": f"i{j}"}
        for j, k in enumerate(keys)
    ]
    game.active_flow = game.flows[0].key
    text = pub.flow_json_text(game)
    assert "wait_seconds" in text

    back = pub.game_from_flow_json(json.loads(text))
    for key in keys:
        original = game.block_by_key(key)
        restored = back.block_by_key(key)
        assert restored is not None, key
        assert [s.action for s in restored.steps] == [s.action for s in original.steps]
        assert [s.name for s in restored.steps] == [s.name for s in original.steps]


def test_presets_expand_into_the_flow() -> None:
    """装进流程后 expanded_steps 能真的把它们的步骤展开出来。"""
    from studio import presets as pre

    game = demo_workspace().games[0]
    pre.install_presets(game)
    game.flows[0].items = [{"kind": "block", "block": "wait_seconds", "id": "x"},
                           {"kind": "block", "block": "ocr_click", "id": "y"}]
    game.active_flow = game.flows[0].key
    actions = [s.action for s in game.expanded_steps()]
    assert actions == ["wait", "tap"]
    assert game.expanded_steps()[1].match.by == "ocr"


def test_preset_keys_are_valid_block_keys() -> None:
    from studio import presets as pre
    from studio.model import KEY_NAME_RE

    for preset in pre.PRESETS:
        assert KEY_NAME_RE.fullmatch(preset.key), preset.key
        assert pre.preset_by_key(preset.key) is preset
        assert pre.group_of(preset.key) == preset.group


# ---------------------------------------------------------------------------
# 流程项参数覆盖（改行为，不改积木定义 / 不改动作类型）
# ---------------------------------------------------------------------------
def _override_game():
    game = demo_workspace().games[0]
    game.blocks.append(Block(key="b1", label="积木一", steps=[
        Step(name="点", action="tap", match=Match(by="ocr", text="确定"))]))
    game.flows[0].items = [{
        "kind": "block", "block": "b1", "id": "i1", "label": "登录",
        "file": "03_login.png", "after_wait": 1.5, "on_missing": "skip",
        "crop": [100, 200, 600, 900], "masks": [[0, 0, 720, 80]],
        "when": {"by": "ocr", "text": "主界面"},
    }]
    game.active_flow = game.flows[0].key
    return game


def test_flow_item_overrides_reach_flow_json() -> None:
    """参数写进 flow.json 的流程项对象，而不是被简化成裸名字。"""
    game = _override_game()
    data = pub.game_to_flow_json(game)
    entry = data["flows"][game.active_flow]["blocks"][0]
    assert isinstance(entry, dict)
    assert entry["block"] == "b1"
    assert entry["label"] == "登录"
    assert entry["file"] == "03_login.png"
    assert entry["after_wait"] == 1.5
    assert entry["on_missing"] == "skip"
    assert entry["crop"] == [100, 200, 600, 900]
    assert entry["masks"] == [[0, 0, 720, 80]]
    assert entry["when"] == {"by": "ocr", "text": "主界面"}


def test_overrides_do_not_touch_block_definition() -> None:
    """改流程项参数后，积木本身的 label / 动作 / 识别文字都不能变。"""
    game = _override_game()
    data = pub.game_to_flow_json(game)
    assert data["blocks"]["b1"]["label"] == "积木一"
    assert data["blocks"]["b1"]["steps"][0]["action"] == "tap"
    assert data["blocks"]["b1"]["steps"][0]["match"]["text"] == "确定"


def test_flow_item_overrides_survive_roundtrip() -> None:
    """导出再导入，七个覆盖参数一个不丢。"""
    game = _override_game()
    back = pub.game_from_flow_json(pub.game_to_flow_json(game))
    item = back.flows[0].items[0]
    assert item["label"] == "登录"
    assert item["file"] == "03_login.png"
    assert item["after_wait"] == 1.5
    assert item["on_missing"] == "skip"
    assert item["crop"] == [100, 200, 600, 900]
    assert item["masks"] == [[0, 0, 720, 80]]
    assert item["when"] == {"by": "ocr", "text": "主界面"}
    assert back.block_by_key("b1").label == "积木一"


def test_plain_item_stays_a_bare_name() -> None:
    """没有任何覆盖时仍写裸名字，保持和手写规则一致的输出。"""
    game = demo_workspace().games[0]
    game.flows[0].items = [{"kind": "block", "block": "open_bag", "id": "x"}]
    game.active_flow = game.flows[0].key
    entry = pub.game_to_flow_json(game)["flows"][game.active_flow]["blocks"][0]
    assert entry == "open_bag"


def test_disabled_only_item_keeps_disabled_flag() -> None:
    game = demo_workspace().games[0]
    game.flows[0].items = [{"kind": "block", "block": "open_bag", "id": "x", "disabled": True}]
    game.active_flow = game.flows[0].key
    entry = pub.game_to_flow_json(game)["flows"][game.active_flow]["blocks"][0]
    assert entry == {"block": "open_bag", "disabled": True}


def test_engine_parses_overridden_item() -> None:
    """真实引擎能解析带覆盖参数的流程项（参数不合法会被它拒掉）。"""
    vmharvest = pytest.importorskip("vmharvest.flows")
    game = _override_game()
    book = vmharvest.FlowBook.parse(pub.game_to_flow_json(game))
    spec = book.flows[game.active_flow]
    steps = spec.expand(book.library)
    assert steps, "展开后不应为空"
    assert book.library.blocks["b1"].label == "积木一"


def test_flow_item_dialog_refills_after_save() -> None:
    """保存后再打开，七个参数必须原样回填（用户 2026-11-18 报的 bug）。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.dialogs import FlowItemDialog

    game = _override_game()
    entry = game.flows[0].items[0]
    dialog = FlowItemDialog(game, entry)

    assert dialog.edit_name.text() == "登录"
    assert dialog.edit_file.text() == "03_login.png"
    assert dialog.spin_wait.value() == 1.5
    assert dialog.box_missing.currentIndex() == 2          # skip
    assert dialog.edit_crop.text() == "100,200,600,900"
    assert dialog.edit_masks.text() == "0,0,720,80"
    assert dialog.edit_when.text() == "OCR:主界面"
    dialog.deleteLater()
    app.processEvents()


def test_flow_item_dialog_survives_save_reopen_cycle() -> None:
    """模拟「填 → 保存 → 再打开 → 再保存」，参数一次都不能丢。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.dialogs import FlowItemDialog

    game = _override_game()
    entry = game.flows[0].items[0]

    def save(item: dict, **values) -> dict:
        dialog = FlowItemDialog(game, item)
        for field_name, value in values.items():
            if field_name in ("crop", "masks", "when"):
                continue            # 这三项用文本控件，下面单独处理
            getattr(dialog, field_name).setText(str(value))
        patch = dialog.result_patch()
        for key in ("label", "file", "after_wait", "on_missing", "crop", "masks", "when"):
            if key in patch:
                item[key] = patch[key]
            else:
                item.pop(key, None)
        item["disabled"] = patch["disabled"]
        dialog.deleteLater()
        app.processEvents()
        return item

    # 第一次：只改名字
    save(entry, edit_name="登录一")
    assert entry["label"] == "登录一"
    assert entry["crop"] == [100, 200, 600, 900], "改名字不该清掉其他参数"

    # 第二次：什么都不改直接再保存一次，参数必须一个不丢
    entry = save(entry)
    assert entry["label"] == "登录一"
    assert entry["file"] == "03_login.png", "只保存一次不该丢 file"
    assert entry["masks"] == [[0, 0, 720, 80]]
    assert entry["when"] == {"by": "ocr", "text": "主界面"}


def test_bad_format_is_reported_not_silently_dropped() -> None:
    """填了但格式不对，要能被识别出来（否则保存后静默丢失）。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.dialogs import FlowItemDialog, _parse_match, _parse_rect

    game = _override_game()
    dialog = FlowItemDialog(game, game.flows[0].items[0])
    assert dialog.invalid_fields() == []

    dialog.edit_crop.setText("乱写")
    dialog.edit_when.setText("乱写")
    assert set(dialog.invalid_fields()) == {"裁切区域", "前置条件"}
    dialog.deleteLater()
    app.processEvents()

    # 全角标点也要认
    assert _parse_rect("100，200，600，900") == [100, 200, 600, 900]
    assert _parse_match("OCR：主界面") == {"by": "ocr", "text": "主界面"}
    assert _parse_match("coords：360，640") == {"by": "coords", "x": 360, "y": 640}


# ---------------------------------------------------------------------------
# overrides：本次改「点什么/在哪找」，动作类型和积木定义都不变
# ---------------------------------------------------------------------------
def _override_call_game():
    game = demo_workspace().games[0]
    game.flows[0].items = [{
        "kind": "block", "block": "ocr_click_region", "id": "i1",
        "overrides": {"text": "短信登录", "region": [150, 700, 570, 900]},
    }]
    game.active_flow = game.flows[0].key
    return game


def test_overrides_reach_flow_json() -> None:
    from studio import presets

    game = demo_workspace().games[0]
    presets.install_presets(game)
    game.flows[0].items = [{
        "kind": "block", "block": "ocr_click_region", "id": "i1",
        "overrides": {"text": "短信登录", "region": [150, 700, 570, 900]},
    }]
    game.active_flow = game.flows[0].key
    data = pub.game_to_flow_json(game)
    entry = data["flows"][game.active_flow]["blocks"][0]
    assert entry["overrides"] == {"text": "短信登录", "region": [150, 700, 570, 900]}
    # 积木定义里的识别文字必须还是默认的「确定」
    assert data["blocks"]["ocr_click_region"]["steps"][0]["match"]["text"] == "确定"


def test_overrides_survive_roundtrip() -> None:
    from studio import presets

    game = demo_workspace().games[0]
    presets.install_presets(game)
    game.flows[0].items = [{
        "kind": "block", "block": "ocr_click_region", "id": "i1",
        "overrides": {"text": "短信登录", "region": [150, 700, 570, 900], "score_min": 0.8},
    }]
    game.active_flow = game.flows[0].key
    back = pub.game_from_flow_json(pub.game_to_flow_json(game))
    item = back.flows[0].items[0]
    assert item["overrides"]["text"] == "短信登录"
    assert item["overrides"]["region"] == [150, 700, 570, 900]
    assert item["overrides"]["score_min"] == 0.8
    assert back.block_by_key("ocr_click_region").steps[0].match.text == "确定"


def test_engine_applies_overrides_to_expanded_copy_only() -> None:
    """真实引擎：展开成「短信登录」，但积木库那份仍是「确定」。"""
    from studio import presets
    vmharvest = pytest.importorskip("vmharvest.flows")

    game = demo_workspace().games[0]
    presets.install_presets(game)
    game.flows[0].items = [{
        "kind": "block", "block": "ocr_click_region", "id": "i1",
        "overrides": {"text": "短信登录", "region": [150, 700, 570, 900]},
    }]
    game.active_flow = game.flows[0].key
    data = pub.game_to_flow_json(game)

    book = vmharvest.FlowBook.parse(data)
    steps = book.flows[game.active_flow].expand(book.library)
    hit = [s for s in steps if s.match is not None and s.match.by == "ocr"]
    assert hit, "应该展开出一个 OCR 步骤"
    assert hit[0].match.text == "短信登录"
    assert book.library.blocks["ocr_click_region"].steps[0].match.text == "确定"


def test_engine_rejects_action_override() -> None:
    """动作类型不允许覆盖——引擎会直接拒绝，这正是我们要的边界。"""
    from studio import presets
    pytest.importorskip("vmharvest.blocks")
    from vmharvest.flows import FlowBook

    game = demo_workspace().games[0]
    presets.install_presets(game)
    data = pub.game_to_flow_json(game)
    data["flows"][game.active_flow]["blocks"] = [
        {"block": "ocr_click_region", "overrides": {"action": "swipe"}}]
    with pytest.raises(Exception) as error:
        FlowBook.parse(data)
    assert "action" in str(error.value)


# ---------------------------------------------------------------------------
# 截图重名必须被 studio 拦住（引擎加载期会直接拒绝）
# ---------------------------------------------------------------------------
def test_duplicate_shot_names_are_reported() -> None:
    """同一积木产出的图重名 -> 必须报 error（引擎加载期会直接拒绝）。"""
    game = demo_workspace().games[0]
    game.blocks = [Block(key="shooter", label="截图块", file="01_a.png",
                         steps=[Step(name="截", action="shot", file="01_a.png",
                                     match=Match(by="coords", x=1, y=1))])]
    game.flows[1:0] = []
    for flow in game.flows:
        flow.items = [{"kind": "block", "block": "shooter", "id": "s1"}]
    game.fragments = {}
    issues = [i for i in game.validate() if i.level == "error"]
    assert any("截图文件名重复" in i.message for i in issues), \
        [i.message for i in issues]


def test_unique_shot_names_pass() -> None:
    """文件名不重复时不应误报。"""
    game = demo_workspace().games[0]
    game.blocks = [Block(key="shooter", label="截图块",
                         steps=[Step(name="截", action="shot", file="01_a.png"),
                                Step(name="截2", action="shot", file="01_b.png")])]
    issues = [i for i in game.validate() if "截图文件名重复" in i.message]
    assert not issues


def test_press_esc_is_not_an_error() -> None:
    """press esc 走模拟器 PC 键盘，不需要在键位表里 —— 引擎也不校验它。"""
    game = demo_workspace().games[0]
    game.keys = [KeyBinding(action="bag", label="背包", kind="coords", x=1, y=1)]
    game.blocks = [Block(key="open_menu", label="开菜单",
                         steps=[Step(name="按 Esc", action="tap",
                                     match=Match(by="press", key="esc"))])]
    issues = [i for i in game.validate() if i.level == "error"]
    assert not any("esc" in i.message.lower() for i in issues), \
        [i.message for i in issues]


def test_key_action_outside_keymap_is_an_error() -> None:
    """by=key 走 keymap 坐标，键位不存在就是错误（引擎也会拒绝）。"""
    game = demo_workspace().games[0]
    game.keys = []
    game.blocks = [Block(key="b", label="块",
                         steps=[Step(name="点", action="tap",
                                     match=Match(by="key", key="nowhere"))])]
    issues = [i for i in game.validate() if i.level == "error"]
    assert any("nowhere" in i.message for i in issues), [i.message for i in issues]
    # 同一件事只报一条：以前逐步骤检查 + 积木检查各报一条
    assert len([i for i in issues if "nowhere" in i.message]) == 1


# ---------------------------------------------------------------------------
# 一个端口服务多个游戏：按 game_key 分目录
# ---------------------------------------------------------------------------
def test_multiple_games_do_not_overwrite_each_other(tmp_path: Path) -> None:
    """推 A 再推 B，A 的 latest.json 必须还在 —— 一个端口服务任意多个游戏。"""
    ws = demo_workspace()
    first = ws.games[0]
    second = Game.from_dict({**first.as_dict(), "key": "secondgame", "name": "第二个游戏"})
    second.id = "g2"
    second.blocks = [Block(key="b", label="块",
                           steps=[Step(name="点", action="tap",
                                       match=Match(by="coords", x=1, y=1))])]
    second.flows = [Flow(key="f", label="f",
                         items=[{"kind": "block", "block": "b", "id": "i"}])]
    second.active_flow = "f"

    r1 = pub.publish_release(first, tmp_path)
    r2 = pub.publish_release(second, tmp_path)
    assert r1.ok and r2.ok

    root = pub.releases_dir(tmp_path)
    a = json.loads((root / first.key / "latest.json").read_text(encoding="utf-8"))
    b = json.loads((root / second.key / "latest.json").read_text(encoding="utf-8"))
    assert a["game_key"] == first.key
    assert b["game_key"] == "secondgame"
    # 两份都还在，互不覆盖
    assert (root / first.key / r1.version / "flow.json").is_file()
    assert (root / "secondgame" / r2.version / "flow.json").is_file()

    # 兼容入口指向最近发布的那个游戏
    compat = json.loads((root / "latest.json").read_text(encoding="utf-8"))
    assert compat["game_key"] == "secondgame"


def test_verify_release_is_per_game(tmp_path: Path) -> None:
    ws = demo_workspace()
    first = ws.games[0]
    pub.publish_release(first, tmp_path)
    ok, message = pub.verify_release(tmp_path, game_key=first.key)
    assert ok, message
    ok, message = pub.verify_release(tmp_path, game_key="notpublished")
    assert not ok


def test_version_counter_is_per_game(tmp_path: Path) -> None:
    """两个游戏各自独立自增版本号，不互相影响。"""
    ws = demo_workspace()
    first = ws.games[0]
    second = Game.from_dict({**first.as_dict(), "key": "other", "name": "另一个"})
    second.id = "g3"
    second.blocks = [Block(key="b", label="块",
                           steps=[Step(name="点", action="tap",
                                       match=Match(by="coords", x=1, y=1))])]
    second.flows = [Flow(key="f", label="f",
                         items=[{"kind": "block", "block": "b", "id": "i"}])]
    second.active_flow = "f"

    a1 = pub.publish_release(first, tmp_path)
    pub.publish_release(second, tmp_path)
    a2 = pub.publish_release(first, tmp_path)
    # first 连续两次应自增；中间推 other 不该影响它
    assert a2.version != a1.version
    assert int(a2.version.rsplit(".", 1)[1]) == int(a1.version.rsplit(".", 1)[1]) + 1


# ---------------------------------------------------------------------------
# 流程项对话框只显示「这块积木真能调」的参数
# ---------------------------------------------------------------------------
def test_overridable_params_match_block_actions() -> None:
    from studio import presets

    game = demo_workspace().games[0]
    presets.install_presets(game)

    wait_caps = presets.describe_overridable(game, "wait_seconds")
    assert set(wait_caps) == {"seconds"}, wait_caps

    click_caps = presets.describe_overridable(game, "ocr_click")
    assert "text" in click_caps and "region" in click_caps
    assert "seconds" not in click_caps

    shot_caps = presets.describe_overridable(game, "shot_one")
    assert "file" in shot_caps and "crop" in shot_caps

    swipe_caps = presets.describe_overridable(game, "swipe_to_bottom")
    assert "text" not in swipe_caps
    assert "after_wait" in swipe_caps


def test_capabilities_follow_use_chain() -> None:
    """积木 use 前置里的动作，参数也算这次能调的。"""
    from studio import presets

    game = demo_workspace().games[0]
    game.blocks = [
        Block(key="outer", label="外层", use="inner", steps=[]),
        Block(key="inner", label="内层", steps=[
            Step(name="等", action="wait", seconds=1.0),
            Step(name="点", action="tap", match=Match(by="ocr", text="a")),
        ]),
    ]
    caps = presets.describe_overridable(game, "outer")
    assert "seconds" in caps and "text" in caps


def test_offset_reaches_flow_json() -> None:
    """Step.offset 必须写进 flow.json，否则引擎收不到。"""
    game = demo_workspace().games[0]
    game.blocks = [Block(key="cb", label="勾选", steps=[
        Step(name="勾选", action="tap", match=Match(by="ocr", text="已阅读并同意"),
             offset=[-118, 0])])]
    game.flows[0].items = [{"kind": "block", "block": "cb", "id": "i"}]
    game.active_flow = game.flows[0].key
    data = pub.game_to_flow_json(game)
    step = data["blocks"]["cb"]["steps"][0]
    assert step["offset"] == [-118, 0]


def test_offset_roundtrip() -> None:
    game = demo_workspace().games[0]
    game.blocks = [Block(key="cb", label="勾选", steps=[
        Step(name="勾选", action="tap", match=Match(by="ocr", text="同意"),
             offset=[-118, 0])])]
    game.flows[0].items = [{"kind": "block", "block": "cb", "id": "i"}]
    game.active_flow = game.flows[0].key
    back = pub.game_from_flow_json(pub.game_to_flow_json(game))
    assert back.block_by_key("cb").steps[0].offset == [-118, 0]


def test_engine_reads_offset() -> None:
    """真实引擎：offset 被解析成 Step.offset，且不影响 match。"""
    pytest.importorskip("vmharvest.blocks")
    from vmharvest.blocks import BlockLibrary

    game = demo_workspace().games[0]
    game.blocks = [Block(key="cb", label="勾选", steps=[
        Step(name="勾选", action="tap", match=Match(by="ocr", text="同意"),
             offset=[-118, 0])])]
    game.flows[0].items = [{"kind": "block", "block": "cb", "id": "i"}]
    game.active_flow = game.flows[0].key
    raw = {k: v for k, v in pub.game_to_flow_json(game)["blocks"].items()}
    lib = BlockLibrary.parse(json.loads(json.dumps(raw)))
    step = lib.blocks["cb"].steps[0]
    assert tuple(step.offset) == (-118, 0)
    assert step.match.text == "同意"


def test_offset_validation() -> None:
    issues: list = []
    Step(name="x", action="tap", match=Match(by="ocr", text="a"),
         offset=[1, 2, 3]).validate("t", issues)
    assert any("相对位移" in i.message for i in issues)
    issues = []
    Step(name="x", action="tap", match=Match(by="ocr", text="a"),
         offset=[0, 0]).validate("t", issues)
    assert any(i.level == "warn" for i in issues)


def test_outdated_presets_detects_old_definition() -> None:
    """预设升级后，已装的旧积木必须能被识别出来（否则用户永远不知道）。"""
    from studio import presets

    game = demo_workspace().games[0]
    presets.install_presets(game)
    assert presets.outdated_presets(game) == []

    # 人为把它改回旧定义
    block = game.block_by_key("checkbox")
    block.label = "勾选复选框（按坐标）"
    block.steps[0].match = Match(by="coords", x=540, y=447)
    block.steps[0].offset = None
    assert "checkbox" in presets.outdated_presets(game)


def test_install_presets_refreshes_stale_only() -> None:
    """更新只覆盖过时的，用户自己新建的积木不动。"""
    from studio import presets

    game = demo_workspace().games[0]
    presets.install_presets(game)
    mine = Block(key="my_own", label="我自己的", steps=[
        Step(name="点", action="tap", match=Match(by="coords", x=1, y=1))])
    game.blocks.append(mine)

    block = game.block_by_key("checkbox")
    block.label = "旧名字"
    block.steps[0].offset = None

    patch = presets.install_presets(game, keys=["checkbox"], overwrite=True)
    assert "checkbox" in patch["added"]
    assert game.block_by_key("checkbox").label == "勾选协议复选框"
    assert game.block_by_key("checkbox").steps[0].offset == [-120, 0]
    # 自己的积木还在
    assert game.block_by_key("my_own") is not None


def test_presets_use_neutral_placeholder_coords() -> None:
    """通用积木的默认坐标必须是中性占位值，不能是某个游戏的实测值。

    历史问题：先按烽烟破晓（1370×771）设了一套，又按梦幻新诛仙（720×1280）
    设了一套，导航网格混着用；换游戏就点空。
    """
    from studio import presets

    game = demo_workspace().games[0]          # 720x1280
    coords: list[tuple[str, int, int]] = []
    for preset in presets.PRESETS:
        for step in preset.build(game):
            if step.match is not None and step.match.by == "coords":
                coords.append((preset.key, step.match.x, step.match.y))

    assert coords, "应该能找到按坐标点的预设"
    for key, x, y in coords:
        # 中性占位值：落在屏幕内、且是明显的"中心"类位置
        assert 0 <= x <= game.width, (key, x)
        assert 0 <= y <= game.height, (key, y)
        assert (x, y) in {(360, 640), (360, 180)}, \
            f"{key} 的坐标 ({x},{y}) 不像中性占位值，可能是某个游戏的实测坐标"


def test_presets_warn_about_placeholder_values() -> None:
    """凡是有坐标/区域的预设，描述里必须写清楚要改。"""
    from studio import presets

    game = demo_workspace().games[0]
    for preset in presets.PRESETS:
        block = preset.to_block(game)
        has_geo = any(
            (s.match is not None and (s.match.by == "coords" or s.match.region))
            for s in block.steps
        )
        if has_geo:
            assert "⚠" in block.description, \
                f"{preset.key} 有坐标/区域，但描述里没提醒要改"


# ---------------------------------------------------------------------------
# 粘贴位置：选中项的上方 / 下方，而不是永远粘到末尾
# ---------------------------------------------------------------------------
def _abc_canvas():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.flowcanvas import FlowCanvas

    game = demo_workspace().games[0]
    for k in ("A", "B", "C"):
        game.blocks.append(Block(key=k, label=k, steps=[
            Step(name="点", action="tap", match=Match(by="coords", x=1, y=1))]))
    flow = Flow(key="f", label="f", items=[
        {"kind": "block", "block": k, "id": f"i{n}"} for n, k in enumerate("ABC")])
    game.flows = [flow]
    game.active_flow = "f"
    canvas = FlowCanvas()
    canvas.game = game
    canvas.flow = flow
    canvas.rebuild()
    return app, canvas, game, flow


def test_paste_below_selected_item() -> None:
    app, canvas, game, flow = _abc_canvas()
    canvas._on_card_pressed("i0", "single")
    canvas.copy_selection()
    canvas._clipboard[-1]["block"] = "A"
    canvas._on_card_pressed("i1", "single")     # 选中 B
    canvas.paste_clipboard(where="below")
    assert [i.get("block") for i in canvas._items()] == ["A", "B", "A", "C"]
    app.processEvents()


def test_paste_above_selected_item() -> None:
    app, canvas, game, flow = _abc_canvas()
    canvas._clipboard = [{"kind": "block", "block": "A"}]
    canvas._on_card_pressed("i1", "single")     # 选中 B
    canvas.paste_clipboard(where="above")
    assert [i.get("block") for i in canvas._items()] == ["A", "A", "B", "C"]
    app.processEvents()


def test_paste_without_selection_goes_to_end() -> None:
    app, canvas, game, flow = _abc_canvas()
    canvas._clipboard = [{"kind": "block", "block": "A"}]
    canvas.selection = []
    canvas.selected_id = ""
    canvas.paste_clipboard()
    assert [i.get("block") for i in canvas._items()] == ["A", "B", "C", "A"]
    app.processEvents()


def test_multiselect_ctrl_and_shift() -> None:
    app, canvas, game, flow = _abc_canvas()
    canvas._on_card_pressed("i0", "single")
    assert canvas.selection == ["i0"]
    canvas._on_card_pressed("i2", "toggle")
    assert canvas.selection == ["i0", "i2"]
    canvas._on_card_pressed("i2", "toggle")      # 再点取消
    assert canvas.selection == ["i0"]
    canvas._on_card_pressed("i2", "range")       # 从 i0 连选到 i2
    assert canvas.selection == ["i0", "i1", "i2"]
    app.processEvents()


def test_auto_scroll_scrolls_in_both_directions() -> None:
    """拖到可视区上/下边缘外，滚动条要跟着动。

    不创建 MainWindow（关窗后事件循环不退会让整轮测试挂住），
    只搭一个最小的 QScrollArea 包住画布。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QScrollArea

    app = QApplication.instance() or QApplication([])
    from studio import model
    from studio.flowcanvas import FlowCanvas

    game = model.demo_workspace().games[0]
    game.blocks = [model.Block(key="b", label="块", steps=[
        model.Step(name="点", action="tap", match=model.Match(by="coords", x=1, y=1))])]
    game.flows = [model.Flow(key="f", label="f", items=[
        {"kind": "block", "block": "b", "id": f"i{n}"} for n in range(30)])]
    game.active_flow = "f"

    area = QScrollArea()
    area.setWidgetResizable(True)
    area.resize(400, 300)
    canvas = FlowCanvas()
    area.setWidget(canvas)
    canvas.game = game
    canvas.flow = game.flows[0]
    canvas.rebuild()
    area.show()
    for _ in range(3):
        app.processEvents()

    viewport = canvas._viewport()
    assert viewport is not None
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0, "流程要够长才有滚动空间"

    # 往下拖出底边
    bar.setValue(0)
    canvas._auto_scroll(QPoint(200, viewport.height() + 40))
    for _ in range(8):
        canvas._auto_scroll_tick()
    canvas._stop_auto_scroll()
    assert bar.value() > 0, "拖到底部外应该往下滚"

    # 往上拖出顶边
    bar.setValue(bar.maximum())
    canvas._auto_scroll(QPoint(200, -40))
    for _ in range(8):
        canvas._auto_scroll_tick()
    canvas._stop_auto_scroll()
    assert bar.value() < bar.maximum(), "拖到顶部外应该往上滚"

    # 停在中部不该滚动（先把上一步的滚动静干净）
    canvas._stop_auto_scroll()
    for _ in range(3):
        app.processEvents()
    bar.setValue(10)
    assert bar.value() == 10, "前提：能停在 10"
    canvas._auto_scroll(QPoint(200, viewport.height() // 2))
    assert canvas._auto_timer is None, "中部不应启动自动滚动"
    canvas._stop_auto_scroll()
    assert bar.value() == 10

    area.deleteLater()
    app.processEvents()


# ---------------------------------------------------------------------------
# 操作模式（flow.json 的 input 段）
# ---------------------------------------------------------------------------
def test_input_mode_default_auto_writes_no_segment() -> None:
    """默认 auto 时**不写** input 段，保持老脚本"没有这个段"的语义。"""
    game = demo_workspace().games[0]
    assert game.input_mode.as_dict() == {"mode": "auto"}
    assert "input" not in pub.game_to_flow_json(game)


def test_input_mode_send_is_published() -> None:
    game = demo_workspace().games[0]
    game.input_mode = InputSetting(mode="send")
    data = pub.game_to_flow_json(game)
    assert data["input"] == {"mode": "send"}


def test_lock_cursor_is_published_only_when_true() -> None:
    game = demo_workspace().games[0]
    game.input_mode = InputSetting(mode="post", lock_cursor=False)
    assert pub.game_to_flow_json(game)["input"] == {"mode": "post"}
    game.input_mode = InputSetting(mode="post", lock_cursor=True)
    assert pub.game_to_flow_json(game)["input"] == {"mode": "post", "lock_cursor": True}


def test_input_mode_roundtrip() -> None:
    game = demo_workspace().games[0]
    game.input_mode = InputSetting(mode="send", lock_cursor=True)
    back = pub.game_from_flow_json(pub.game_to_flow_json(game))
    assert back.input_mode.mode == "send"
    assert back.input_mode.lock_cursor is True


def test_input_mode_unknown_value_falls_back_to_auto() -> None:
    assert InputSetting.from_dict({"mode": "nonsense"}).mode == "auto"
    assert InputSetting.from_dict({}).mode == "auto"
    assert InputSetting.from_dict(None).mode == "auto"


def test_engine_accepts_input_segment() -> None:
    """引擎 FlowBook 只读认识的段，多余的 input 不能让它报错。"""
    pytest.importorskip("vmharvest.flows")
    from vmharvest.flows import FlowBook

    game = demo_workspace().games[0]
    game.input_mode = InputSetting(mode="send", lock_cursor=True)
    data = pub.game_to_flow_json(game)
    assert "input" in data
    book = FlowBook.parse(json.loads(json.dumps(data)))
    assert book.flows, "解析后应该还有流程"


# ---------------------------------------------------------------------------
# 可滚动页面里的下拉框 / 数字框不能被滚轮误触
# ---------------------------------------------------------------------------
def test_safe_combo_ignores_wheel_without_dwell() -> None:
    """鼠标只是划过，滚轮不应改选项（用户滚页面时最容易踩到）。"""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.widgets import SafeComboBox

    combo = SafeComboBox()
    combo.addItems(["A", "B", "C"])
    combo.setCurrentIndex(1)
    combo.show()
    app.processEvents()

    event = QWheelEvent(QPointF(5, 5), combo.mapToGlobal(QPoint(5, 5)),
                        QPoint(0, 0), QPoint(0, -120),
                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    app.sendEvent(combo, event)
    app.processEvents()
    assert combo.currentText() == "B", "划过时滚轮不该改值"
    combo.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("editable", [False, True])
def test_closed_combo_scrolls_its_page_even_after_editing(editable) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget
    from studio.widgets import SafeComboBox

    app = QApplication.instance() or QApplication([])
    area = QScrollArea()
    area.resize(320, 180)
    area.setWidgetResizable(True)
    content = QWidget()
    content.setMinimumHeight(600)
    area.setWidget(content)
    layout = QVBoxLayout(content)
    combo = SafeComboBox()
    combo.setEditable(editable)
    combo.addItems(["A", "B", "C"])
    layout.addWidget(combo)
    layout.addStretch()
    area.show()
    app.processEvents()
    combo.setFocus()
    QTest.keyClick(combo, Qt.Key_Down)
    assert combo.currentText() == "B"
    position = combo.mapTo(area, combo.rect().center())
    QTest.wheelEvent(area.windowHandle(), position, QPoint(0, -120))
    app.processEvents()
    assert combo.currentText() == "B"
    assert area.verticalScrollBar().value() > 0
    area.close()
    area.deleteLater()


def test_qt_item_dialog_combo_does_not_change_on_wheel() -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QInputDialog
    from studio.themes import StudioStyle

    app = QApplication.instance() or QApplication([])
    dialog = QInputDialog()
    dialog.setComboBoxItems(["A", "B", "C"])
    dialog.setTextValue("B")
    style = StudioStyle("Fusion")
    combo = dialog.findChild(QComboBox)
    combo.setStyle(style)
    dialog.show()
    app.processEvents()
    position = combo.mapTo(dialog, combo.rect().center())
    QTest.wheelEvent(dialog.windowHandle(), position, QPoint(0, -120))
    assert dialog.textValue() == "B"
    dialog.close()
    dialog.deleteLater()


def test_safe_spinbox_shares_the_guard() -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.widgets import SafeDoubleSpinBox, SafeSpinBox

    for cls in (SafeSpinBox, SafeDoubleSpinBox):
        box = cls()
        assert box._wheel_armed is False
        assert box._hover_timer.interval() == cls.ARM_DELAY_MS
        box.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("theme_name", ["midnight", "graphite", "daylight"])
@pytest.mark.parametrize("fractional", [False, True])
def test_spinbox_arrows_click_separately_at_different_heights(theme_name, fractional):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionSpinBox
    from studio.themes import stylesheet
    from studio.widgets import SafeDoubleSpinBox, SafeSpinBox

    app = QApplication.instance() or QApplication([])
    box = SafeDoubleSpinBox() if fractional else SafeSpinBox()
    step = 0.25 if fractional else 1
    box.setRange(-2, 2)
    box.setSingleStep(step)
    box.setStyleSheet(stylesheet(theme_name))
    box.show()
    for height in (28, 35, 54):
        box.resize(160, height)
        app.processEvents()
        box.setValue(0)
        option = QStyleOptionSpinBox()
        box.initStyleOption(option)
        style = box.style()
        upper = style.subControlRect(QStyle.CC_SpinBox, option, QStyle.SC_SpinBoxUp, box)
        lower = style.subControlRect(QStyle.CC_SpinBox, option, QStyle.SC_SpinBoxDown, box)
        assert box.rect().contains(upper) and box.rect().contains(lower)
        assert not upper.intersects(lower)
        up = QPoint(box.width() - 10, box.height() // 4)
        down = QPoint(up.x(), box.height() * 3 // 4)
        QTest.mouseClick(box, Qt.LeftButton, pos=up)
        assert box.value() == step
        QTest.mouseClick(box, Qt.LeftButton, pos=down)
        assert box.value() == 0
        QTest.mouseClick(box, Qt.LeftButton, pos=down)
        assert box.value() == -step
        box.setValue(box.minimum())
        QTest.mouseClick(box, Qt.LeftButton, pos=down)
        assert box.value() == box.minimum()
        box.setValue(box.maximum())
        QTest.mouseClick(box, Qt.LeftButton, pos=up)
        assert box.value() == box.maximum()
    box.close()
    box.deleteLater()


def test_launch_click_mode_is_separate_from_flow_input() -> None:
    """启动按钮的点法跟 flow 里的操作模式是**两回事**，不能互相串。

    ``launch.click_mode`` 只管启动器上那一下，写在 launch.json；
    ``game.input_mode`` 管整个采集过程，写进 flow.json 的 input 段。
    启动器常和游戏本体不是同一个程序，能接受的点法也不一样。
    """
    from studio.model import InputSetting

    game = demo_workspace().games[0]
    game.launch = LaunchSetting(slots=["1号客户端"], click_mode="send")
    game.input_mode = InputSetting(mode="post")

    launch_payload = pub.launch_to_json(game)
    assert launch_payload["launch"]["click_mode"] == "send"

    flow = pub.game_to_flow_json(game)
    # flow 的 input 段仍是采集过程那个，没被启动方式污染
    assert flow["input"]["mode"] == "post"
    # launch 不进 flow.json
    assert "launch" not in flow
    assert "click_mode" not in flow

    # auto 是默认值，不写出去（保持老脚本"没有这个键"的语义）
    game.launch.click_mode = "auto"
    assert "click_mode" not in pub.launch_to_json(game)["launch"]


def test_launch_click_mode_roundtrip_and_validation() -> None:
    assert LaunchSetting.from_dict({"click_mode": "post"}).click_mode == "post"
    assert LaunchSetting.from_dict({"click_mode": "send"}).click_mode == "send"
    # 不认识的值退回 auto，不能让整份配置坏掉
    for bad in ("SENDX", "", None, 123):
        assert LaunchSetting.from_dict({"click_mode": bad}).click_mode == "auto"
    assert set(LaunchSetting.CLICK_MODES) == {"auto", "send", "post"}


def test_graph_subtitles_match_real_steps() -> None:
    """图节点副标题要反映**实际会执行的步骤**，且步数加总要对得上。

    两个坑：
    1. 副标题显示积木模板里的原始文字（「点背包」），而这一步实际是
       「点击短信登录」——用户会以为推错了；
    2. 自己推"这一项几步"时漏掉展开规则（use 前置 / when 插 check /
       带 file 补截图），出现「按 Esc 开菜单 → 按 Esc 开菜单 等 10 步」
       这种把整条流程都算进来的结果。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio import presets as pre
    from studio.flowgraph import FlowGraphView

    game = demo_workspace().games[0]
    pre.install_presets(game)
    block = game.block_by_key("ocr_click")
    # 让这块积木真实点一个别的东西，再放进流程
    block.steps[0].match.text = "真正的目标"
    block.steps[0].name = "点「真正的目标」"
    flow = game.flows[0]

    view = FlowGraphView()
    view.bind(game, flow)

    # 逐项展开的步数加起来，必须等于整条流程展开的总步数
    total = len(game.expanded_steps(flow))
    per_item = sum(len(view._expand_one(i)) for i in view._items())
    assert per_item == total, f"逐项 {per_item} ≠ 整条 {total}"

    # 副标题不能是积木库的 key
    for item in view._items():
        if item.get("kind") == "fragment":
            continue
        _title, detail = view._label_of(item)
        assert str(item.get("block") or "") not in detail, (item.get("block"), detail)


def test_graph_node_labels_are_human_readable() -> None:
    """图视图的节点标题/副标题都要是给人看的名字，不能露内部 key。

    用户看到 ``ocr_click · 1 步`` 完全不知道那是什么——``ocr_click``
    只是积木库里查定义用的标识。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio import presets as pre
    from studio.flowgraph import FlowGraphView

    game = demo_workspace().games[0]
    pre.install_presets(game)
    flow = game.flows[0]
    view = FlowGraphView()
    view.bind(game, flow)

    for item in view._items():
        if item.get("kind") == "fragment":
            continue
        title, detail = view._label_of(item)
        key = str(item.get("block") or "")
        assert key not in title, (key, title)
        assert key not in detail, (key, detail)

    # 流程项自己的 label 最优先（同一积木可以有两个叫法）
    block_key = "ocr_click"
    block = game.block_by_key(block_key)
    assert block is not None
    _, plain = view._label_of({"block": block_key})
    custom_title, _ = view._label_of({"block": block_key, "label": "我改的名字"})
    assert custom_title == "我改的名字", custom_title
    plain_title, plain_detail = view._label_of({"block": block_key})
    assert plain_title == block.label, plain_title
    # 副标题应该是"这一步做什么"，而不是步数或 key
    assert plain_detail and plain_detail != "1 步", plain_detail


def test_flow_graph_view_nodes_and_positions() -> None:
    """图视图：一块积木一个节点，拖动位置要能存住，但不进 flow.json。"""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    ws = demo_workspace()
    game = ws.games[0]
    flow = game.flows[0]
    view = FlowGraphView()
    view.bind(game, flow)
    items = view._items()
    assert items, "流程里应该有积木"

    # 默认竖排：从 MARGIN_X / MARGIN_Y 开始，逐个往下
    from studio import flowgraph as fg

    item_id = str(items[0].get("id"))
    first = view._rect_of(item_id)
    assert first.x() == fg.MARGIN_X and first.y() == fg.MARGIN_Y, first

    # 拖动后写回流程项
    view._positions[item_id] = QPoint(320, 200)
    items[0]["_x"], items[0]["_y"] = 320, 200
    assert items[0].get("_x") == 320 and items[0].get("_y") == 200

    # 重新绑定能读回来（相当于关掉再打开）
    again = FlowGraphView()
    again.bind(game, flow)
    assert again._rect_of(str(again._items()[0].get("id"))).topLeft().toPoint() == QPoint(320, 200)

    # 但 _x/_y 是 studio 本地排版，绝不能进 flow.json
    from studio import publish as pub
    text = json.dumps(pub.game_to_flow_json(game), ensure_ascii=False)
    assert "_x" not in text and "_y" not in text, "节点坐标泄漏到 flow.json 了"

    # 重置布局清掉手工位置
    again.reset_layout()
    assert "_x" not in again._items()[0]
    assert again._rect_of(str(again._items()[0].get("id"))).topLeft().toPoint() == QPoint(
        fg.MARGIN_X, fg.MARGIN_Y)


def test_graph_edits_change_list_order() -> None:
    """图里改连线/拖节点，必须落到 Flow.items 的顺序上——列表跟着变。

    这是设计的关键：连线不是独立的图结构，它就是列表顺序的画法。
    否则会有两个真相，没人说得清引擎按哪个执行。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowcanvas import FlowCanvas
    from studio.flowgraph import FlowGraphView

    ws = demo_workspace()
    game = ws.games[0]
    flow = game.flows[0]

    def order():
        return [i.get("block") for i in flow.items
                if i.get("kind", "block") in ("block", "fragment")]

    before = order()
    assert len(before) >= 2

    view = FlowGraphView()
    view.bind(game, flow)
    ids = [str(i.get("id")) for i in view._items()]

    # 拖一条"末 → 首"的连线 = 把末移到首前面
    view.move_before(ids[-1], ids[0])
    assert order()[0] == before[-1], order()
    assert order()[1] == before[0], order()

    # 撤销回到原样
    view.undo()
    assert order() == before, order()

    # 列表换序 → 图上的连线就是新顺序的相邻关系
    canvas = FlowCanvas()
    canvas.bind(game, flow)
    canvas.move_block(str(canvas._items()[-1].get("id")), 0)
    ids_now = [str(i.get("id")) for i in flow.items
               if i.get("kind", "block") in ("block", "fragment")]
    assert view._edges() == list(zip(ids_now, ids_now[1:])), view._edges()


def _graph_fixture():
    """图视图测试的公共准备：4 个节点竖排好。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    ws = demo_workspace()
    game = ws.games[0]
    flow = game.flows[0]
    view = FlowGraphView()
    view.resize(900, 800)
    view.bind(game, flow)
    view.tidy_layout()
    return game, flow, view


def _order(flow) -> list:
    return [str(i.get("id")) for i in flow.items
            if i.get("kind", "block") in ("block", "fragment")]


def test_graph_brush_select_starts_on_blank() -> None:
    """左键在空白处按下要开始框选。

    以前这个分支写成 ``if self._brush_start is not None``——属性初始就是
    None，永远进不去，所以框选根本起不来（矩形也画不出来）。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    _game, _flow, view = _graph_fixture()
    ids = _order(_flow)
    assert len(ids) >= 3

    r0, r2 = view._rect_of(ids[0]), view._rect_of(ids[2])
    start = QPoint(int(r0.left()) - 30, int(r0.top()) - 20)
    assert view._node_at(start) == ""
    end = QPoint(int(r2.right()) + 30, int(r2.bottom()) + 20)

    def send(kind, pos):
        ev = QMouseEvent(
            {"press": QMouseEvent.MouseButtonPress,
             "move": QMouseEvent.MouseMove,
             "release": QMouseEvent.MouseButtonRelease}[kind],
            QPointF(pos), QPointF(view.mapToGlobal(pos)), Qt.LeftButton,
            Qt.LeftButton if kind != "move" else Qt.NoButton, Qt.NoModifier)
        getattr(view, {"press": "mousePressEvent", "move": "mouseMoveEvent",
                       "release": "mouseReleaseEvent"}[kind])(ev)

    send("press", start)
    assert view._brush_start is not None, "空白处按下没开始框选"
    send("move", end)
    send("release", end)
    assert sorted(view.selection) == sorted(ids[:3]), view.selection


def test_graph_edge_hit_and_delete() -> None:
    """点连线能选中，Delete 能删掉它（= 让两端不再相邻）。

    以前 ``_edge_at`` 按直线插值算命中，实际画的却是竖直贝塞尔，
    点在线中间也选不中；选中后 Delete 也没有处理分支。
    """
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    src, dst = ids[0], ids[1]
    mid = view._link_path(view._port_out(src), view._port_in(dst)).pointAtPercent(0.5).toPoint()
    assert view._edge_at(mid) == (src, dst), view._edge_at(mid)

    view._selected_edge = (src, dst)
    view.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
    assert (src, dst) not in view._edges(), "Delete 没删掉选中的连线"
    assert _order(flow) == ids, "删线不该动流程项"
    assert view._selected_edge is None


def test_graph_hover_mini_buttons_clickable() -> None:
    """悬停小按钮画在节点外面，鼠标移上去不能"当场消失"。"""
    _game, _flow, view = _graph_fixture()
    node = _order(_flow)[1]
    box = view._mini_rects(view._rect_of(node))["edit"]
    center = box.center().toPoint()

    assert not view._rect_of(node).contains(box.center()), "小按钮应该在节点外"
    assert view._mini_at(center) == (node, "edit"), view._mini_at(center)
    assert view._hover_target_at(center) == node, "鼠标在按钮上时 hover 断了"

    # 铅笔按钮 = **流程项参数**弹窗（nodeDoubleClicked 发 item id），
    # 不是"编辑积木"。流程里的和游离积木都走这个。
    got = []
    view.nodeDoubleClicked.connect(got.append)
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    for kind in (QMouseEvent.MouseButtonPress, QMouseEvent.MouseButtonRelease):
        ev = QMouseEvent(kind, QPointF(center), QPointF(view.mapToGlobal(center)),
                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        if kind == QMouseEvent.MouseButtonPress:
            view.mousePressEvent(ev)
        else:
            view.mouseReleaseEvent(ev)
    assert got == [node], f"铅笔按钮应该发出 item id，实际 {got}"


def test_graph_drop_from_library_uses_shared_mime() -> None:
    """积木库拖进图里要真的能落。

    ``flowcanvas`` 发的 MIME 是 ``application/x-studio-block``、载荷是 JSON；
    图视图曾经按 ``application/x-vmharvest-block`` 找，永远收不到。

    落下来的积木是**游离节点**（进 floating，不进 items）：拖到空白处
    不等于"我要它在这一步执行"，得再拖到流程节点上才接进流程。
    """
    import json as _json

    from PySide6.QtCore import QMimeData, QPointF, Qt
    from PySide6.QtGui import QDropEvent

    from studio.flowcanvas import MIME_BLOCK

    game, flow, view = _graph_fixture()
    target = next((b.key for b in game.blocks
                   if not any(i.get("block") == b.key for i in flow.items)), None)
    assert target, "演示数据里得有一块还没进流程的积木"

    before_items = len(_order(flow))
    before_floating = len(flow.floating)
    mime = QMimeData()
    mime.setData(MIME_BLOCK, _json.dumps({"kind": "new", "block": target}).encode())
    view.dropEvent(QDropEvent(QPointF(300, 500), Qt.CopyAction, mime,
                              Qt.LeftButton, Qt.NoModifier))

    assert len(flow.floating) == before_floating + 1, "拖放没落下"
    assert len(_order(flow)) == before_items, "拖到空白处不该直接接进流程"
    assert flow.floating[-1]["block"] == target


def test_graph_floating_does_not_reach_flow_json() -> None:
    """游离积木只存 studio.json，**绝不能进 flow.json**——引擎会执行它。"""
    from PySide6.QtCore import QPoint

    from studio import publish as pub

    game, flow, view = _graph_fixture()
    target = next((b.key for b in game.blocks
                   if not any(i.get("block") == b.key for i in flow.items)), None)
    assert target
    new_id = view.add_block(target, QPoint(300, 400))
    assert view.is_floating(new_id), "新建的应该是游离积木"

    text = json.dumps(pub.game_to_flow_json(game), ensure_ascii=False)
    assert "_floating" not in text, "游离积木泄漏到 flow.json 了"

    # 但 studio.json 里要存住，不然关掉就没了
    ws_text = json.dumps(game.as_dict(), ensure_ascii=False)
    assert "_floating" in ws_text, "游离积木没存进工作区"
    assert new_id in ws_text


def test_graph_drag_never_changes_order_or_membership() -> None:
    """拖动节点**只挪位置**：不改顺序、不改流程成员、不产生连线。

    用户反复报过"拖一个积木放下就自动连线了一个积木"、"没连改什么顺序
    加什么流程"。根子是我给拖动加了一堆"聪明"的副作用（按位置重排、
    拖到谁身上就插到谁旁边）。拖动就是拖动。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    game, flow, view = _graph_fixture()
    spare = [b.key for b in game.blocks
             if not any(i.get("block") == b.key for i in flow.items)][:2]
    for n, key in enumerate(spare):
        flow.items.append({"kind": "block", "block": key, "disabled": False,
                           "id": f"tail{n}"})
    view.tidy_layout()
    ids = _order(flow)
    before_order = list(ids)
    before_edges = list(view._edges())
    before_floating = len(flow.floating)

    def drag(src_id: str, to: QPoint) -> None:
        start = view._rect_of(src_id).center().toPoint()
        for kind, pos in (("press", start), ("move", to), ("release", to)):
            ev = QMouseEvent(
                {"press": QMouseEvent.MouseButtonPress,
                 "move": QMouseEvent.MouseMove,
                 "release": QMouseEvent.MouseButtonRelease}[kind],
                QPointF(pos), QPointF(view.mapToGlobal(pos)), Qt.LeftButton,
                Qt.LeftButton if kind != "move" else Qt.NoButton, Qt.NoModifier)
            getattr(view, {"press": "mousePressEvent", "move": "mouseMoveEvent",
                           "release": "mouseReleaseEvent"}[kind])(ev)

    # A) 拖到空白处
    drag(ids[1], QPoint(800, 700))
    assert _order(flow) == before_order, "拖到空白处改了顺序"
    assert view._edges() == before_edges, "拖到空白处改了连线"

    # B) 拖到另一个节点**正中间**（叠上去也不该改顺序）
    center = view._rect_of(ids[-1]).center().toPoint()
    drag(ids[0], center)
    assert _order(flow) == before_order, "叠到别的节点上就改顺序了"
    assert view._edges() == before_edges, "叠到别的节点上就改了连线"
    assert len(flow.floating) == before_floating, "拖动把节点变成游离积木了"

    # 位置确实变了（说明拖动本身生效）
    assert view._positions.get(ids[0]) is not None


def test_graph_floating_attaches_via_menu_not_by_drag() -> None:
    """游离积木靠**明确的动作**接进流程，不靠"拖到谁身上"这种隐式手势。"""
    from PySide6.QtCore import QPoint

    game, flow, view = _graph_fixture()
    target = next((b.key for b in game.blocks
                   if not any(i.get("block") == b.key for i in flow.items)), None)
    assert target
    ids = _order(flow)
    new_id = view.add_block(target, QPoint(700, 700))
    assert view.is_floating(new_id)

    # 明确动作：接到流程末尾
    assert view._attach_floating(new_id) is True
    assert not view.is_floating(new_id)
    assert _order(flow)[-1] == new_id, _order(flow)   # 接到末尾

    # 明确动作：接到某个已有节点前面
    item = view._by_id(new_id)
    flow.items.remove(item)
    flow.floating.append(item)
    assert view.is_floating(new_id)
    anchor = _order(flow)[1]
    assert view._attach_floating(new_id, anchor) is True
    order = _order(flow)
    assert order.index(new_id) == order.index(anchor) - 1, order


def test_graph_insert_at_position_creates_floating() -> None:
    """右键「在此插入积木」把积木放在点的地方，但**先不接进流程**。

    以前是插进去就自动排进流程、自己长出两根线；用户说得很清楚：
    点空白处只是"我要在这儿放一块积木"，不是"我要它在这一步执行"。
    """
    from PySide6.QtCore import QPoint

    game, flow, view = _graph_fixture()
    ids = _order(flow)
    target = next((b.key for b in game.blocks
                   if not any(i.get("block") == b.key for i in flow.items)), None)
    assert target

    before = len(_order(flow))
    rect = view._rect_of(ids[1])
    new_id = view.add_block(target, QPoint(int(rect.center().x()) + 260,
                                          int(rect.top())))
    assert view.is_floating(new_id), "应该是游离积木"
    assert len(_order(flow)) == before, "不该进流程"
    # 落点坐标要用上，不能跑到默认位置
    assert view._pos_of(new_id).x() > rect.right(), view._pos_of(new_id)


def test_graph_drag_to_blank_keeps_order() -> None:
    """拖到空白处只挪位置，不改执行顺序。

    这条是老行为，保留断言防止回退（拖动现在**任何情况**都不改顺序，
    更强的断言见 test_graph_drag_never_changes_order_or_membership）。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    before = list(ids)

    def drag(src_id: str, to: QPoint) -> None:
        start = view._rect_of(src_id).center().toPoint()
        for kind, pos in (("press", start), ("move", to), ("release", to)):
            ev = QMouseEvent(
                {"press": QMouseEvent.MouseButtonPress,
                 "move": QMouseEvent.MouseMove,
                 "release": QMouseEvent.MouseButtonRelease}[kind],
                QPointF(pos), QPointF(view.mapToGlobal(pos)), Qt.LeftButton,
                Qt.LeftButton if kind != "move" else Qt.NoButton, Qt.NoModifier)
            getattr(view, {"press": "mousePressEvent", "move": "mouseMoveEvent",
                           "release": "mouseReleaseEvent"}[kind])(ev)

    drag(ids[-1], QPoint(5000, 5000))
    assert _order(flow) == before, "拖到空白处不该改顺序"
    drag(ids[-1], view._rect_of(ids[0]).topLeft().toPoint())
    assert _order(flow) == before, "拖到别的节点上也不该改顺序"


def test_graph_edit_keeps_selection_and_positions() -> None:
    """在图里操作之后，选中状态和摆好的位置不能被清掉。

    以前 ``graph.changed`` 直接接 ``_on_changed → _refresh_canvas``，
    每次动作都 ``bind()`` 两个视图，选中丢了、平移归零、刚拖的节点
    跳回原位——表现就是"一操作就跳"。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.page_flows import FlowPage

    ws = demo_workspace()
    page = FlowPage()
    page.bind(ws.games[0])
    view = page.graph
    assert view._items(), "流程里应该有积木"

    ids = [str(i.get("id")) for i in view._items()]
    view.selection = [ids[0], ids[1]] if len(ids) > 1 else [ids[0]]
    picked = list(view.selection)
    view._pan = QPoint(-40, -20)
    view._positions[ids[-1]] = QPoint(400, 300)

    view.toggle_disabled()          # 触发 changed

    assert view.selection == picked, "选中被清掉了"
    assert view._pan == QPoint(-40, -20), "平移被重置了"
    assert view._pos_of(ids[-1]) == QPoint(400, 300), "节点位置被重置了"


def test_graph_branch_node_has_two_ports() -> None:
    """分支节点画两个出口（命中/未命中），两根线汇到**同一下游**。

    引擎语义（runner._run_branch）：then/else 各跑各的，跑完都继续主流程
    下一步，谁也不会跳过谁。所以不能把两个出口连到流程里两个不同节点——
    那跟引擎的真实执行路径不符。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView
    from studio.model import Block, Match, Step

    ws = demo_workspace()
    game = ws.games[0]
    flow = game.flows[0]

    branch = Step(name="看有没有横幅", action="branch",
                  match=Match.from_dict({"by": "ocr", "text": "活动"}))
    branch.then_steps = [Step(name="点活动", action="tap",
                             match=Match.from_dict({"by": "ocr", "text": "活动"}))]
    branch.else_steps = [Step(name="关掉", action="press"),
                         Step(name="等一会", action="wait")]
    game.blocks.append(Block(key="branch_demo", label="有活动就领",
                             steps=[branch]))
    flow.items.insert(1, {"kind": "block", "block": "branch_demo",
                          "disabled": False, "id": "branchnode"})

    view = FlowGraphView()
    view.resize(900, 700)
    view.bind(game, flow)
    view.tidy_layout()

    info = view._branch_of("branchnode")
    assert info is not None, "应该认出这是分支节点"
    assert info["then"] == 1 and info["else"] == 2, info

    ports = view._branch_ports("branchnode")
    assert set(ports) == {"then", "else"}
    # 两个点都在积木**底部**，左=命中、右=未命中
    rect = view._rect_of("branchnode")
    assert ports["then"].y() == ports["else"].y() == rect.bottom(), "两个点都该在底边"
    assert ports["then"].x() < ports["else"].x(), "命中在左、未命中在右"

    # 普通节点不该被当成分支
    plain = next(i for i in view._items() if i.get("id") != "branchnode")
    assert view._branch_of(str(plain.get("id"))) is None


def test_graph_notes_are_painted() -> None:
    """备注便签必须真的画出来。

    以前 ``_paint`` 只遍历 ``_node_rects()``（只含 ``_items()``），
    便签不在里面，所以"添加备注便签"加了也看不见——用户直接说功能坏了。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    ws = demo_workspace()
    game = ws.games[0]
    flow = game.flows[0]
    view = FlowGraphView()
    view.resize(700, 600)
    view.bind(game, flow)
    view.tidy_layout()

    note_id = view.add_note("这是一条备注", QPoint(500, 40))
    notes = view._notes()
    assert len(notes) == 1 and str(notes[0].get("id")) == note_id

    # 渲染出来，便签那块区域得有内容（不是纯背景色）
    pm = QPixmap(view.size())
    view.render(pm)
    image = pm.toImage()
    rect = view._rect_of(note_id)
    colors = set()
    for dy in range(6, int(rect.height()) - 6, 6):
        for dx in range(6, int(rect.width()) - 6, 6):
            colors.add(image.pixelColor(int(rect.left()) + dx,
                                        int(rect.top()) + dy).rgb())
    assert len(colors) > 1, f"便签区域是纯色，没画出来：{colors}"


def test_graph_floating_has_output_port() -> None:
    """游离积木也要有出点——没有点就没法从它拖线。

    用户原话："拖得积木和插入的积木都没有点"。虚线上画个空心圆表示
    "这个点还没接上任何东西"。
    """
    from PySide6.QtCore import QPoint

    _game, _flow, view = _graph_fixture()
    free = view.add_block("ocr_click", QPoint(500, 60))
    port = view._port_out(free)
    hit = view._port_hit(QPoint(int(port.x()), int(port.y())))
    assert hit == (free, "out"), f"游离积木的出点命中不了：{hit}"


def test_graph_selected_edge_shows_delete_button() -> None:
    """选中连线后中点出现 ✕ 按钮，点它就剪断。

    用户问"为什么流程上的连线不能删除"——除了 Delete 键，还得有能点的东西。
    """
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    src, dst = ids[0], ids[1]

    # 点在线上 → 选中
    mid = view._edge_mid_point(src, dst).toPoint()
    assert view._edge_at(mid) == (src, dst), view._edge_at(mid)

    view._selected_edge = (src, dst)
    button = view._edge_mini_rect(src, dst)
    assert view._edge_mini_at(button.center().toPoint()) == (src, dst)

    # 点 ✕ → 只删线，两块积木都留在流程里
    assert view.delete_selected_edge() is True
    assert (src, dst) not in view._edges(), f"线没删掉：{view._edges()}"
    assert _order(flow) == ids, "删线不该动流程项"
    assert view._selected_edge is None


def test_graph_port_hit_does_not_steal_edge_clicks() -> None:
    """接点的命中范围不能太大，否则点线中间会变成"拖新线"。

    以前是 PORT_HIT*2 = 22px，节点上下各 22px 都算接点。
    """
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    src, dst = ids[0], ids[1]
    # 线中点离接点很远，不该被判成接点
    mid = view._edge_mid_point(src, dst).toPoint()
    assert view._port_hit(QPoint(int(mid.x()), int(mid.y()))) == ("", ""), \
        "线中点被误判成接点"
    assert view._edge_at(mid) == (src, dst)


def test_graph_relink_by_dragging_input_port() -> None:
    """拖节点**入点** = 重连：把这个节点改接到别的地方。

    用户问"重连"——之前只能从出点拖出新线，改不了已有的连接。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    assert len(ids) >= 3, ids
    moving = ids[1]          # 要重连的节点
    new_after = ids[2]       # 接到它后面

    def send(kind, pos, btn=Qt.LeftButton):
        ev = QMouseEvent(
            {"press": QMouseEvent.MouseButtonPress,
             "move": QMouseEvent.MouseMove,
             "release": QMouseEvent.MouseButtonRelease}[kind],
            QPointF(pos), QPointF(view.mapToGlobal(pos)), btn,
            btn if kind != "move" else Qt.NoButton, Qt.NoModifier)
        getattr(view, {"press": "mousePressEvent", "move": "mouseMoveEvent",
                       "release": "mouseReleaseEvent"}[kind])(ev)

    # 按住 moving 的入点
    in_port = view._port_in(moving).toPoint()
    send("press", in_port)
    assert view._relink_to == moving, "拖入点应该进入重连模式"

    # 拖到 new_after 上松手
    target = view._rect_of(new_after).center().toPoint()
    send("move", target)
    send("release", target)

    order = _order(flow)
    assert order.index(moving) == order.index(new_after) + 1, \
        f"没重连到 {new_after} 后面：{order}"
    assert view._relink_to == "", "重连状态没清掉"


def test_graph_right_click_on_edge_is_recognized() -> None:
    """右键该弹哪种菜单要判对：节点 → 节点菜单，连线 → 连线菜单。

    用户报"右键连线还是无法删除"：contextMenuEvent 以前**只看节点**，
    右键点在线上走的是空白菜单，里面根本没有删线的项。

    这里只测 ``_menu_kind_at`` 判定，不调 ``contextMenuEvent``——
    它末尾会 ``menu.exec()``，离屏下会永久阻塞。
    """
    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    src, dst = ids[0], ids[1]

    mid = view._edge_mid_point(src, dst).toPoint()
    assert view._menu_kind_at(mid) == "edge", "右键连线应弹连线菜单"

    node_center = view._rect_of(ids[1]).center().toPoint()
    assert view._menu_kind_at(node_center) == "node", "右键节点应弹节点菜单"

    from PySide6.QtCore import QPoint
    assert view._menu_kind_at(QPoint(5000, 5000)) == "blank"


def test_graph_edge_menu_has_cut_action() -> None:
    """连线菜单里必须有能真正断开线的项。"""
    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    src, dst = ids[0], ids[1]

    menu = view._build_edge_menu((src, dst))
    names = [a.objectName() for a in menu.actions()]
    assert "edge_cut" in names, f"连线菜单里没有断开项：{names}"
    assert "edge_move_next" in names
    assert "edge_move_end" in names

    # 点"删除"：只删线
    cut = next(a for a in menu.actions() if a.objectName() == "edge_cut")
    cut.trigger()
    assert (src, dst) not in view._edges(), f"删除项没生效：{view._edges()}"
    assert len(_order(flow)) == len(ids), "积木不该被删掉"


def test_graph_move_after_next_only_breaks_one_link() -> None:
    """把节点挪到"下一个之后"：只拆开一条线，尽量不动别人的连接。

    比挪到末尾副作用小——末尾方案会把该节点的邻居关系全打乱。
    """
    _game, flow, view = _graph_fixture()
    # 演示流程只有 3 项，先补一块，否则"挪到下一个之后"没有下一个
    spare = next((b.key for b in _game.blocks
                  if not any(i.get("block") == b.key for i in flow.items)), None)
    assert spare
    flow.items.append({"kind": "block", "block": spare, "disabled": False,
                       "id": "extra_node"})
    ids = _order(flow)
    assert len(ids) >= 4, ids
    moving = ids[1]

    before = _order(flow)
    view._move_after_next(moving)
    after = _order(flow)

    # 它不再紧跟在 ids[0] 后面（那条线断了）
    idx = after.index(moving)
    assert after[idx - 1] != ids[0], f"还是相邻：{before} -> {after}"
    # 但依然排在 ids[2] 之后，没有被甩到末尾
    assert idx == after.index(ids[2]) + 1, after
    assert idx != len(after) - 1, f"不该挪到末尾：{after}"


def test_graph_move_to_end_breaks_link() -> None:
    """挪到末尾也能断线（右键菜单的另一个选项）。"""
    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    assert len(ids) >= 3
    src, dst = ids[0], ids[1]

    view._move_to_end(dst)
    assert _order(flow)[-1] == dst, _order(flow)
    assert _order(flow)[:2] != [src, dst], _order(flow)


def _branch_flow_fixture():
    """一个带 then_to / else_to 的流程：A → BRANCH → B → C → D。

    分支配了 then_to="到B"、else_to="到D"（跳过 B、C）。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView
    from studio.model import Block, Flow, Game, Match, Step

    br = Step(name="有活动吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "活动"}))
    br.then_steps = [Step(name="点活动", action="tap")]
    br.then_to = "到B"
    br.else_to = "到D"

    blocks = [
        Block(key="a_block", label="到A", steps=[Step(name="到A", action="press")]),
        Block(key="branch_block", label="有活动吗", steps=[br]),
        Block(key="b_block", label="到B", steps=[Step(name="到B", action="press")]),
        Block(key="c_block", label="到C", steps=[Step(name="到C", action="press")]),
        Block(key="d_block", label="到D", steps=[Step(name="到D", action="press")]),
    ]
    flow = Flow(key="main", label="主流程", items=[
        {"kind": "block", "block": "a_block", "disabled": False, "id": "iA"},
        {"kind": "block", "block": "branch_block", "disabled": False, "id": "iBR"},
        {"kind": "block", "block": "b_block", "disabled": False, "id": "iB"},
        {"kind": "block", "block": "c_block", "disabled": False, "id": "iC"},
        {"kind": "block", "block": "d_block", "disabled": False, "id": "iD"},
    ])
    game = Game(key="g", name="g", blocks=blocks, flows=[flow])
    view = FlowGraphView()
    view.resize(820, 720)
    view.bind(game, flow)
    view.tidy_layout()
    return game, flow, view


def test_branch_jump_edges_go_to_different_nodes() -> None:
    """配了 then_to / else_to，图上的两根线要各连各的，不能汇到一处。"""
    _game, _flow, view = _branch_flow_fixture()

    jumps = view._jump_edges_of("iBR")
    assert jumps == [("iBR", "iB", "then"), ("iBR", "iD", "else")], jumps
    assert view._side_of_edge("iBR", "iB") == "then"
    assert view._side_of_edge("iBR", "iD") == "else"
    # 普通顺序线不该被当成跳转线
    assert view._side_of_edge("iB", "iC") == ""


def test_branch_with_jump_does_not_draw_fallback_edge() -> None:
    """分支配了跳转后，不该再画"连到下一项"的顺序线。

    否则同一个出口同时有"顺序往下"和"跳到别处"两种意思，自相矛盾。
    """
    _game, _flow, view = _branch_flow_fixture()
    edges = view._edges()
    # 分支只在跳转线里出现，不该出现 iBR -> iB 的"顺序"语义重复项
    from_branch = [e for e in edges if e[0] == "iBR"]
    assert len(from_branch) == 2, f"分支只该有两条跳转线：{from_branch}"
    # 前缀后的正常顺序线还在
    assert ("iA", "iBR") in edges
    assert ("iB", "iC") in edges
    assert ("iC", "iD") in edges


def test_branch_jump_roundtrips_through_flow_json() -> None:
    """then_to / else_to 要原样写进 flow.json，读回来也得在。"""
    import json as _json

    from studio import publish as pub
    from studio.model import Step

    game, _flow, _view = _branch_flow_fixture()
    text = _json.dumps(pub.game_to_flow_json(game), ensure_ascii=False)
    data = _json.loads(text)

    found = None
    for block in data.get("blocks", {}).values():
        for step in block.get("steps", []):
            if step.get("action") == "branch":
                found = step
                break
    assert found is not None, "flow.json 里找不到分支步骤"
    assert found.get("then_to") == "到B", found
    assert found.get("else_to") == "到D", found

    # 读回来
    back = Step.from_dict(found)
    assert back.then_to == "到B"
    assert back.else_to == "到D"


def test_branch_without_jump_keeps_old_shape() -> None:
    """没配跳转的老分支，flow.json 里一个字节都不该多。"""
    from studio.model import Match, Step

    step = Step(name="b", action="branch",
                match=Match.from_dict({"by": "ocr", "text": "x"}))
    step.then_steps = [Step(name="点", action="tap")]
    data = step.as_dict()
    assert "then_to" not in data
    assert "else_to" not in data


def test_jump_target_resolution_matches_engine() -> None:
    """studio 解析跳转目标，必须和引擎一样支持"名字 · "前缀。

    引擎见 vmharvest/docs/branch-steps.md §2。studio 说找不到而引擎找得到，
    用户会被两头的提示弄糊涂。
    """
    from studio.model import resolve_jump_target

    names = ["到A", "选服面板 · 点「S1」", "选服面板 · 点「确定」", "到D"]
    # 精确匹配
    assert resolve_jump_target("到A", names) == 0
    # 前缀匹配：指向多步积木，落到第一步
    assert resolve_jump_target("选服面板", names) == 1
    # 找不到
    assert resolve_jump_target("不存在", names) is None
    # 裸前缀不该误中（必须带 " · "）
    assert resolve_jump_target("选服", names) is None
    assert resolve_jump_target("", names) is None


def test_flow_item_names_match_engine_rule() -> None:
    """studio 算出来的"流程项名字"要和引擎 ``_origin_label`` 一致。

    引擎（blocks.py:416）：call.label or block.label or block.name
    """
    from studio.model import flow_item_names

    items = [
        {"kind": "block", "block": "k1"},                    # 没配 label → 用积木 label
        {"kind": "block", "block": "k2", "label": "我改的"},  # 配了 → 用配的
        {"kind": "block", "block": "k3"},                    # 积木没 label → 用 key
        {"kind": "note", "text": "备注"},                     # 备注不算
    ]
    labels = {"k1": "积木一", "k3": ""}
    names = flow_item_names(items, lambda k: labels.get(k, ""))
    assert names == ["积木一", "我改的", "k3"], names


def test_graph_cut_sequence_edge_keeps_both_blocks() -> None:
    """删顺序线 = **只删线**：两块积木都留在流程里，下面那段不跑。

    用户原话："删线只删线，从上到下运行，没接上的流程不运行了"。

    历史（全都不对）：把下游摘成游离积木（节点被藏起来了）、挪到末尾
    （打乱邻居）、干脆不让删。现在：只打一个 _cut_before 标记——
    线不画了、下面不推出去，别的什么都不动。
    """
    from studio import publish as pub

    _game, flow, view = _graph_fixture()
    extra = next((b.key for b in _game.blocks
                  if not any(i.get("block") == b.key for i in flow.items)), None)
    assert extra
    flow.items.append({"kind": "block", "block": extra, "disabled": False,
                       "id": "extra_end"})
    view.tidy_layout()
    ids = _order(flow)
    assert len(ids) >= 4
    src, dst = ids[0], ids[1]

    view._selected_edge = (src, dst)
    assert view.delete_selected_edge() is True

    # 流程项一个不少、顺序不变、没变成游离积木
    assert _order(flow) == ids, f"删线把节点动了：{_order(flow)} != {ids}"
    assert view.is_floating(dst) is False, "不能变成游离积木"
    # 那条线没了，别的线还在
    edges = view._edges()
    assert (src, dst) not in edges, "线没删掉"
    assert (ids[1], ids[2]) in edges, "不该影响别的线"
    # 下面那段不跑：导出只保留断点之前的
    exported = pub.game_to_flow_json(_game)["flows"][flow.key]["blocks"]
    assert len(exported) == 1, f"应该只导出第一个：{exported}"

    # 恢复
    assert view.restore_link(dst) is True
    assert (src, dst) in view._edges()
    assert len(pub.game_to_flow_json(_game)["flows"][flow.key]["blocks"]) == len(ids)

    # 撤销也能回去
    view._selected_edge = (src, dst)
    view.delete_selected_edge()
    view.undo()
    assert (src, dst) in view._edges()


def test_graph_cut_jump_edge_clears_field_only() -> None:
    """删跳转线 = 清掉 then_to / else_to 字段，流程顺序一项都不动。"""
    _game, flow, view = _branch_flow_fixture()
    before = _order(flow)
    branch = flow.items[1]
    block = _game.block_by_key("branch_block")
    step = block.steps[0]
    assert step.then_to == "到B"

    view._selected_edge = ("iBR", "iB")   # 命中那条跳转线
    assert view.delete_selected_edge() is True

    assert step.then_to == "", f"字段没清掉：{step.then_to!r}"
    assert _order(flow) == before, "删跳转线不该动流程顺序"
    # 另一条跳转线还在
    assert step.else_to == "到D"


def test_graph_detach_and_attach_roundtrip() -> None:
    """右键"移出流程" / "接到流程末尾" 能来回切换，不丢数据。"""
    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    target = ids[1]

    view.selection = [target]
    assert view._detach_selection() == 1
    assert view.is_floating(target)
    assert target not in _order(flow)

    view.selection = []
    assert view._attach_floating(target) is True
    assert not view.is_floating(target)
    assert _order(flow)[-1] == target, "接到末尾应排在最后"


def test_graph_floating_has_both_ports() -> None:
    """游离积木上下都要有点：入点能接进来，出点能拖出去。

    用户连着报了两次"积木没有点"——先是出点没画，补了出点之后
    入点仍然没画。
    """
    from PySide6.QtCore import QPoint

    _game, _flow, view = _graph_fixture()
    free = view.add_block("ocr_click", QPoint(500, 60))

    out_hit = view._port_hit(
        QPoint(int(view._port_out(free).x()), int(view._port_out(free).y())))
    assert out_hit == (free, "out"), f"出点命中不了：{out_hit}"

    in_hit = view._port_hit(
        QPoint(int(view._port_in(free).x()), int(view._port_in(free).y())))
    assert in_hit == (free, "in"), f"入点命中不了：{in_hit}"

    rect = view._rect_of(free)
    assert view._port_in(free).y() == rect.top(), "入点该在顶边"
    assert view._port_out(free).y() == rect.bottom(), "出点该在底边"


def test_graph_floating_ports_are_painted() -> None:
    """两个点要真的画出来，不能只有命中的代码。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPixmap

    _game, _flow, view = _graph_fixture()
    view.resize(760, 620)
    free = view.add_block("ocr_click", QPoint(460, 60))
    view.refresh_size()

    pm = QPixmap(view.size())
    view.render(pm)
    image = pm.toImage()

    for label, port in (("入点", view._port_in(free)),
                        ("出点", view._port_out(free))):
        cx, cy = int(port.x()), int(port.y())
        # 圆点区域内应当出现描边色，而不是纯背景。
        # 采样范围要覆盖整个圆（端口半径会变），取 ±10px。
        colors = {image.pixelColor(cx + dx, cy + dy).rgb()
                  for dx in range(-10, 11) for dy in range(-10, 11)}
        assert len(colors) > 1, f"{label}没画出来：{colors}"


def test_graph_paste_at_click_position() -> None:
    """右键粘贴要贴在鼠标点的地方，不是流程末尾。

    用户报"粘在流程末尾，而不是粘贴在点击右键的地方"。
    """
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    # 补几项，保证有"中间"可插
    spare = [b.key for b in _game.blocks
             if not any(i.get("block") == b.key for i in flow.items)][:3]
    assert len(spare) >= 2
    for n, key in enumerate(spare):
        flow.items.append({"kind": "block", "block": key, "disabled": False,
                           "id": f"zz{n}"})
    view.tidy_layout()
    ids = _order(flow)
    assert len(ids) >= 4

    view.selection = [ids[0]]
    assert view.copy_selection() == 1

    # 点在第三个节点上半部 → 应该插在它前面
    target = view._rect_of(ids[2])
    at = QPoint(int(target.center().x()), int(target.top()) + 8)
    assert view.paste(at) == 1

    order = _order(flow)
    new_id = view.selection[0]
    assert order.index(new_id) == order.index(ids[2]) - 1, \
        f"没插在点击位置：{order}"
    assert order.index(new_id) != len(order) - 1, "不该追加到末尾"

    # 落点坐标也要用上
    assert abs(view._rect_of(new_id).top() - target.top()) < 10


def test_graph_paste_without_position_appends() -> None:
    """Ctrl+V（不带落点）仍然追加到末尾，行为不变。"""
    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    view.selection = [ids[0]]
    assert view.copy_selection() == 1
    assert view.paste() == 1
    assert _order(flow)[-1] == view.selection[0], _order(flow)


def test_graph_node_never_both_flow_and_floating() -> None:
    """同一个节点不能既算流程项、又画成虚线"未接入"。

    用户看到流程中间几个积木变成了虚线框还带着序号——那是同一个节点
    同时躺在 items 和 floating 里，一边拿执行序号、一边按浮动画。
    """
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    assert ids

    # 人为制造脏数据：把流程项也塞进 floating
    dup = dict(flow.items[1])
    flow.floating.append(dup)
    assert len(flow.floating) == 1

    # _items() 照旧，_floating() 不能再把它当成游离的
    assert str(dup.get("id")) in _order(flow)
    floating_ids = [str(i.get("id")) for i in view._floating()]
    assert str(dup.get("id")) not in floating_ids, \
        f"流程项被当成了游离积木：{floating_ids}"


def test_graph_attach_removes_all_duplicate_floating_copies() -> None:
    """接进流程时要把 floating 里同 id 的**所有**副本清干净。

    list.remove 是按值删的，同 id 有多份就删不干净，剩下的那份会让
    节点继续保持"虚线框"的样子。
    """
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    free = view.add_block("ocr_click", QPoint(500, 60))
    template = next(i for i in flow.floating if str(i.get("id")) == free)
    # 塞两份同 id 的副本
    flow.floating.append(dict(template))
    flow.floating.append(dict(template))
    assert len(flow.floating) == 3

    assert view._attach_floating(free) is True
    remaining = [str(i.get("id")) for i in flow.floating]
    assert free not in remaining, f"还有残留副本：{remaining}"
    assert view.is_floating(free) is False


def test_flow_load_drops_duplicate_floating_entries() -> None:
    """读盘时要清掉"既在 items 又在 floating"的脏数据。

    这类数据会画出"带执行序号的虚线框"，看起来像流程上的积木莫名
    变成了未接入状态。
    """
    from studio.model import Flow

    raw = {
        "key": "f", "label": "f",
        "items": [
            {"kind": "block", "block": "a", "id": "same"},
            {"kind": "block", "block": "b", "id": "other"},
        ],
        # 前一条与 items 里的 "same" 重复；后两条彼此重复
        "_floating": [
            {"kind": "block", "block": "a", "id": "same"},
            {"kind": "block", "block": "c", "id": "free1"},
            {"kind": "block", "block": "c", "id": "free1"},
        ],
    }
    flow = Flow.from_dict(raw)
    ids = [str(i.get("id")) for i in flow.floating]
    assert "same" not in ids, f"与流程项重复的游离项没被清掉：{ids}"
    assert ids == ["free1"], f"重复的游离项没去重：{ids}"


def test_floating_nodes_keep_their_saved_coordinates_until_tidy() -> None:
    """刷新或重开不能挪走用户暂存的积木。显式重排仍能整理它们。"""
    from studio.model import Block, Flow, Game, Step

    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    names = ["甲", "乙", "丙", "丁"]
    blocks = [Block(key=f"k{i}", label=n, steps=[Step(name=n, action="press")])
              for i, n in enumerate(names)]
    # 甲、丁在流程里；乙、丙是游离的，而且坐标被摆在流程中间
    flow = Flow(key="m", items=[
        {"kind": "block", "block": "k0", "id": "i0", "_x": 110, "_y": 30},
        {"kind": "block", "block": "k3", "id": "i3", "_x": 110, "_y": 380},
    ], floating=[
        {"kind": "block", "block": "k1", "id": "i1", "_x": 110, "_y": 144},
        {"kind": "block", "block": "k2", "id": "i2", "_x": 110, "_y": 258},
    ])
    game = Game(key="gg", name="gg", blocks=blocks, flows=[flow])
    view = FlowGraphView()
    view.bind(game, flow)

    for item in flow.floating:
        rect = view._rect_of(item["id"])
        assert (rect.left(), rect.top()) == (item["_x"], item["_y"])
    assert [view._pos_of(i["id"]).x() for i in flow.floating] == [110, 110]
    view.tidy_layout()
    flow_rects = [view._rect_of(str(i.get("id"))) for i in view._items()]
    right_edge = max(r.right() for r in flow_rects)
    for item in view._floating():
        rect = view._rect_of(str(item.get("id")))
        # 关键：横向完全在流程那一列的右边，不重叠
        assert rect.left() > right_edge, \
            f"游离积木还在流程那一列：{rect.left()} <= {right_edge}"


def test_floating_nodes_have_no_flow_number() -> None:
    """游离积木不该拿到执行序号（序号只属于流程项）。"""
    from studio.model import Block, Flow, Game, Step

    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    blocks = [Block(key=f"k{i}", label=f"积木{i}", steps=[Step(name="s", action="press")])
              for i in range(3)]
    flow = Flow(key="m", items=[
        {"kind": "block", "block": "k0", "id": "i0"},
    ], floating=[
        {"kind": "block", "block": "k1", "id": "i1"},
        {"kind": "block", "block": "k2", "id": "i2"},
    ])
    game = Game(key="gg", name="gg", blocks=blocks, flows=[flow])
    view = FlowGraphView()
    view.bind(game, flow)

    assert [str(i.get("id")) for i in view._items()] == ["i0"]
    assert sorted(str(i.get("id")) for i in view._floating()) == ["i1", "i2"]


def test_graph_wheel_scrolls_outer_area() -> None:
    """滚轮要真的滚动，而且有边界（滚到底不会无限滚）。

    用户报"图视图怎么滚不动了"。根因：``wheelEvent`` 只写了
    ``event.ignore()``——那只是把事件标成未处理，Qt 不会替你转给
    滚动区（本控件的父级是 viewport，不是 QScrollArea）。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication, QScrollArea

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView
    from studio.model import Block, Flow, Game, Step

    # 20 个节点，一定超出视口
    blocks = [Block(key=f"k{i}", label=f"步骤{i}",
                    steps=[Step(name="s", action="press")]) for i in range(20)]
    flow = Flow(key="m", items=[{"kind": "block", "block": f"k{i}", "id": f"i{i}"}
                                for i in range(20)])
    game = Game(key="gg", name="gg", blocks=blocks, flows=[flow])

    area = QScrollArea()
    area.setWidgetResizable(True)
    view = FlowGraphView()
    area.setWidget(view)
    area.resize(900, 500)
    view.bind(game, flow)
    view.tidy_layout()
    view.refresh_size()
    # 必须 show：QScrollArea 只有在真正布局时才会按 widget 高度算滚动范围
    area.show()
    QApplication.processEvents()

    bar = area.verticalScrollBar()
    assert bar.maximum() > 0, "内容超出视口却没产生滚动范围"

    def wheel(dy: int) -> int:
        ev = QWheelEvent(QPointF(100, 100), QPointF(100, 100), QPoint(0, 0),
                         QPoint(0, dy), Qt.NoButton, Qt.NoModifier,
                         Qt.NoScrollPhase, False)
        view.wheelEvent(ev)
        assert ev.isAccepted(), "滚轮事件没被接受"
        return bar.value()

    assert wheel(-120) > 0, "向下滚没动"
    for _ in range(40):
        wheel(-120)
    assert bar.value() == bar.maximum(), "到底后应停在最大值"

    for _ in range(60):
        wheel(120)
    assert bar.value() == bar.minimum(), "到顶后应停在最小值"


def test_graph_content_height_grows_with_nodes() -> None:
    """节点越多，画布越高——滚动区靠这个值算滚动范围。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView
    from studio.model import Block, Flow, Game, Step

    blocks = [Block(key=f"k{i}", label=f"步骤{i}",
                    steps=[Step(name="s", action="press")]) for i in range(10)]
    flow = Flow(key="m", items=[])
    game = Game(key="gg", name="gg", blocks=blocks, flows=[flow])
    view = FlowGraphView()
    view.bind(game, flow)

    empty = view._content_height()
    for n in range(10):
        flow.items.append({"kind": "block", "block": f"k{n}", "id": f"i{n}"})
    view.tidy_layout()
    full = view._content_height()
    assert full > empty, f"加了 10 个节点高度没变：{empty} -> {full}"


def test_flow_edges_are_independent_data() -> None:
    """连线是**独立数据**（照 AntV G6 的模型）：删线只删线，能连回去。

    用户："又回到积木与积木连不回去了"、"看看 antvG6 这么设计的"。

    G6 里连线是 {source, target} 独立对象，addEdgeData / removeEdgeData
    增删它，节点位置和顺序完全不受影响。studio 原来把连线当成"列表相邻"
    推导出来，所以怎么删线都会牵动节点。
    """
    from studio.model import Block, Flow, Game, Step

    blocks = [Block(key=f"k{i}", label=f"积木{i}",
                    steps=[Step(name="s", action="press")]) for i in range(4)]
    flow = Flow(key="main", items=[{"kind": "block", "block": f"k{i}",
                                    "id": f"i{i}"} for i in range(4)])
    game = Game(key="gg", name="gg", blocks=blocks, flows=[flow])

    # 老数据没有 edges → 自动按顺序生成
    flow.ensure_edges()
    assert flow.link_edges() == [["i0", "i1"], ["i1", "i2"], ["i2", "i3"]]
    assert [str(i.get("id")) for i in flow.run_order()] == ["i0", "i1", "i2", "i3"]

    # 删一条：节点一个不动，只是走不到后面了
    assert flow.remove_edge("i1", "i2") is True
    assert len(flow.items) == 4, "删线不能动节点"
    assert [str(i.get("id")) for i in flow.run_order()] == ["i0", "i1"], \
        "没接上的下面不该跑"

    # 连回去
    assert flow.add_edge("i1", "i2") is True
    assert [str(i.get("id")) for i in flow.run_order()] == ["i0", "i1", "i2", "i3"]

    # 重复加同一条不该重复
    assert flow.add_edge("i1", "i2") is False
    assert flow.link_edges().count(["i1", "i2"]) == 1


def test_flow_edges_roundtrip() -> None:
    """连线要存进 studio.json 并读回来。"""
    from studio.model import Flow

    flow = Flow(key="f", items=[
        {"kind": "block", "block": "a", "id": "i0"},
        {"kind": "block", "block": "b", "id": "i1"},
        {"kind": "block", "block": "c", "id": "i2"},
    ])
    flow.edges = [["i0", "i2"]]        # 故意跳过 i1
    raw = flow.as_dict()
    assert raw["_edges"] == [["i0", "i2"]]

    back = Flow.from_dict(raw)
    assert back.edges == [["i0", "i2"]]
    # i1 没接上，不参与运行
    assert [str(i.get("id")) for i in back.run_order()] == ["i0", "i2"]


def test_graph_delete_edge_keeps_nodes_and_can_relink() -> None:
    """图里删线 → 节点不动 → 能连回去。"""
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    spare = [b.key for b in _game.blocks
             if not any(i.get("block") == b.key for i in flow.items)][:3]
    for n, key in enumerate(spare):
        flow.items.append({"kind": "block", "block": key, "disabled": False,
                           "id": f"ln{n}"})
    view.tidy_layout()
    ids = _order(flow)
    assert len(ids) >= 4
    view.restore_all_links()
    before_nodes = list(ids)

    src, dst = ids[1], ids[2]
    view._selected_edge = (src, dst)
    assert view.delete_selected_edge() is True

    # 节点一个不动
    assert _order(flow) == before_nodes, "删线动了节点"
    assert (src, dst) not in view._edges(), "线还在"

    # 能连回去
    assert view.restore_link(dst) is True
    assert (src, dst) in view._edges(), "连不回去"


def test_floating_blocks_can_be_connected() -> None:
    """游离积木也能连线：流程↔游离、游离↔游离都行。

    用户："有顺序的积木可以连了，但是游离的积木还是不可以连"。

    原因：《Flow.link_edges() 的"存活节点"只算 flow.items，游离积木不在
    里面，于是它的连线被当成"端点不存在"过滤掉了。修法是把 floating
    也算进存活集合；拖线松手也统一成"加一条连线"，不再对游离积木特殊处理。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    _game, flow, view = _graph_fixture()
    spare = [b.key for b in _game.blocks
             if not any(i.get("block") == b.key for i in flow.items)][:2]
    assert spare
    free1 = view.add_block(spare[0], QPoint(450, 60))
    free2 = view.add_block(spare[1], QPoint(450, 260))
    assert view.is_floating(free1) and view.is_floating(free2)
    ids = _order(flow)

    def drag(src: str, dst: str) -> None:
        start = view._port_out(src).toPoint()
        end = view._port_in(dst).toPoint()
        for kind, pos in (("press", start),
                          ("move", QPoint((start.x() + end.x()) // 2,
                                          (start.y() + end.y()) // 2)),
                          ("release", end)):
            ev = QMouseEvent(
                {"press": QMouseEvent.MouseButtonPress,
                 "move": QMouseEvent.MouseMove,
                 "release": QMouseEvent.MouseButtonRelease}[kind],
                QPointF(pos), QPointF(view.mapToGlobal(pos)), Qt.LeftButton,
                Qt.LeftButton if kind != "move" else Qt.NoButton, Qt.NoModifier)
            getattr(view, {"press": "mousePressEvent", "move": "mouseMoveEvent",
                           "release": "mouseReleaseEvent"}[kind])(ev)

    # 游离积木：**两个口都连上才接进流程**
    # 只连出点（free1 → ids[0]）：线加上了，但还留在游离区
    drag(free1, ids[0])
    assert (free1, ids[0]) in view._edges(), f"游离→流程没连上：{view._edges()}"
    assert view.is_floating(free1), "只连了一个口，不该接入流程"

    # 再连入点（ids[-1] → free1）：两个口齐了 → 自动接入
    drag(ids[-1], free1)
    assert (ids[-1], free1) in view._edges(), f"流程→游离没连上：{view._edges()}"
    assert not view.is_floating(free1), "两个口都连上了，应接入流程"
    assert free1 in _order(flow), "接入后应出现在流程项里"


def test_floating_links_survive_attach() -> None:
    """游离积木接进流程后，它原有的连线要保留。"""
    from PySide6.QtCore import QPoint

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    spare = next((b.key for b in _game.blocks
                  if not any(i.get("block") == b.key for i in flow.items)), None)
    assert spare
    free = view.add_block(spare, QPoint(450, 60))
    assert view.is_floating(free)
    assert flow.add_edge(free, ids[0]) is True

    view.selection = [free]
    assert view._attach_floating(free) is True
    assert view.is_floating(free) is False
    assert (free, ids[0]) in view._edges(), "接进流程后线丢了"


def test_floating_branch_has_two_output_ports() -> None:
    """游离的分支积木也要有两个出口（底部左右）。

    用户截图里游离的「如果画面有某段字」底部只有一个点——_paint_floating
    只画了一个出点，没走分支判断。
    """
    from PySide6.QtCore import QPoint

    from studio.model import Block, Match, Step

    _game, flow, view = _graph_fixture()
    br = Step(name="分支", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "x"}))
    br.then_steps = [Step(name="点", action="tap",
                          match=Match.from_dict({"by": "ocr", "text": "x"}))]
    br.else_steps = []
    _game.blocks.append(Block(key="brx", label="如果画面有某段字", steps=[br]))

    free = view.add_block("brx", QPoint(450, 100))
    assert view.is_floating(free)
    assert view._branch_of(free) is not None, "游离的分支应被识别为分支"

    ports = view._branch_ports(free)
    rect = view._rect_of(free)
    assert set(ports) == {"then", "else"}
    for name, port in ports.items():
        assert port.y() == rect.bottom(), f"{name} 该在底边"
        hit = view._port_hit(QPoint(int(port.x()), int(port.y())))
        assert hit == (free, "out"), f"{name} 命中不了：{hit}"


def test_input_port_hit_range_is_generous() -> None:
    """入点判定范围要够大——用户报"有些时候对不准连不上"。"""
    from PySide6.QtCore import QPoint

    from studio.flowgraph import IN_HIT, PORT_HIT
    from studio.flowgraph import FlowGraphView

    _game, flow, _view = _graph_fixture()
    view = FlowGraphView()
    view.resize(800, 600)
    view.bind(_game, flow)
    view.tidy_layout()
    ids = _order(flow)

    assert IN_HIT > PORT_HIT, "入点判定应比出点更宽"
    port = view._port_in(ids[0]).toPoint()
    # 偏 20px 仍应命中
    for dx, dy in ((0, 0), (12, 0), (-12, 0), (0, 12), (0, -12), (14, 14)):
        hit = view._port_hit(QPoint(port.x() + dx, port.y() + dy))
        assert hit == (ids[0], "in"), f"偏移 ({dx},{dy}) 没命中：{hit}"
    # 太远不该命中
    assert view._port_hit(QPoint(port.x() + 45, port.y())) == ("", "")


def test_graph_drag_release_does_not_crash() -> None:
    """拖线松手不能抛异常。

    用户报的是 AttributeError: 'FlowGraphView' object has no attribute
    '_node_near'——松手目标判定要调它，但那个方法在某次回退里丢了。
    崩在 mouseReleaseEvent 里，整条拖线链就断了，用户看到的是"拖不动"。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    _game, flow, view = _graph_fixture()
    ids = _order(flow)
    assert len(ids) >= 2

    # 这些辅助方法必须都在
    for name in ("_node_at", "_node_near", "_port_hit", "_edge_at",
                 "_hover_target_at", "_port_tooltip"):
        assert hasattr(view, name), f"缺方法 {name}"

    def send(kind: str, pos: QPoint) -> None:
        ev = QMouseEvent(
            {"press": QMouseEvent.MouseButtonPress,
             "move": QMouseEvent.MouseMove,
             "release": QMouseEvent.MouseButtonRelease}[kind],
            QPointF(pos), QPointF(view.mapToGlobal(pos)), Qt.LeftButton,
            Qt.LeftButton if kind != "move" else Qt.NoButton, Qt.NoModifier)
        getattr(view, {"press": "mousePressEvent", "move": "mouseMoveEvent",
                       "release": "mouseReleaseEvent"}[kind])(ev)

    # 从出点拖到节点外一点点松手（以前会炸在 _node_near）
    start = view._port_out(ids[0]).toPoint()
    near = view._rect_of(ids[1]).topLeft().toPoint() + QPoint(-6, -6)
    send("press", start)
    send("move", near)
    send("release", near)   # 不抛异常即通过

    # 拖到完全空白处也不该炸
    send("press", view._port_out(ids[0]).toPoint())
    send("move", QPoint(2000, 2000))
    send("release", QPoint(2000, 2000))


def test_branch_edges_start_from_两个分支点() -> None:
    """分支的普通连线要从**两个出点**出发，不是从积木正中间。

    用户："拖线是从积木正中间出来的不是从两个点出来的"。
    """
    from studio.model import Block, Flow, Game, Match, Step

    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    br = Step(name="分支", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "x"}))
    br.then_steps = [Step(name="点", action="tap",
                          match=Match.from_dict({"by": "ocr", "text": "x"}))]
    br.else_steps = []
    blocks = [Block(key="brk", label="分支积木", steps=[br]),
              Block(key="n1", label="下一块", steps=[Step(name="s", action="press")])]
    flow = Flow(key="m", items=[{"kind": "block", "block": "brk", "id": "b0"},
                                {"kind": "block", "block": "n1", "id": "n1"}])
    game = Game(key="gg", name="gg", blocks=blocks, flows=[flow])
    view = FlowGraphView()
    view.resize(800, 600)
    view.bind(game, flow)
    view.tidy_layout()

    center = view._port_out("b0").toPoint()
    ports = view._branch_ports("b0")
    assert center not in [p.toPoint() for p in ports.values()], \
        "分支的 _port_out 是中心点，连线不该用它"
    # 两个点都在底边、左右分开
    rect = view._rect_of("b0")
    for name, p in ports.items():
        assert p.y() == rect.bottom(), f"{name} 不在底边"
    assert ports["then"].x() < ports["else"].x()


def test_branch_port_tooltips() -> None:
    """分支出点要有悬停提示，告诉用户哪个是命中、哪个是未命中。"""
    from PySide6.QtCore import QPoint

    from studio.model import Block, Match, Step

    _game, flow, view = _graph_fixture()
    br = Step(name="有亮亮吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "亮亮"}))
    br.then_steps = [Step(name="点", action="tap",
                          match=Match.from_dict({"by": "ocr", "text": "亮亮"}))]
    br.else_steps = []
    _game.blocks.append(Block(key="bry", label="有亮亮吗", steps=[br]))
    free = view.add_block("bry", QPoint(450, 100))

    ports = view._branch_ports(free)
    view._mouse_pos = ports["then"].toPoint()
    tip_then = view._port_tooltip(free, "out")
    assert "命中" in tip_then, tip_then

    view._mouse_pos = ports["else"].toPoint()
    tip_else = view._port_tooltip(free, "out")
    assert "未命中" in tip_else, tip_else

    assert "入点" in view._port_tooltip(free, "in")


def test_link_path_handles_target_above() -> None:
    """目标在**上方**时，曲线要从出点绕出去，不能斜穿。

    `_link_path` 里原来是 `dx > dy * 1.6`——目标在上方时 dy 是负数，
    这个判断永远为假，于是走"控制点取中点"那条路，线直接斜穿过节点，
    看着就像"从积木正中间出来的"。

    用户截图里分支积木出发的线就是这个现象。
    """
    from PySide6.QtCore import QPointF

    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import FlowGraphView

    view = FlowGraphView()
    start = QPointF(500.0, 400.0)     # 出点（下方）
    end = QPointF(200.0, 100.0)       # 入点（左上方）

    path = view._link_path(start, end)
    assert path.pointAtPercent(0.0) == start
    assert path.pointAtPercent(1.0) == end

    # 起点附近必须**先往下走**（y 增大），而不是直接斜上去
    near_start = path.pointAtPercent(0.15)
    assert near_start.y() > start.y(), \
        f"线从出点直接斜穿过去了：{start} -> {near_start}"

    # 曲线整体不应该是一条直线（直线时中间点正好在两端连线中点上）
    mid = path.pointAtPercent(0.5)
    straight_x = (start.x() + end.x()) / 2
    straight_y = (start.y() + end.y()) / 2
    assert abs(mid.x() - straight_x) > 20 or abs(mid.y() - straight_y) > 20, \
        "曲线退化成直线了"


def test_branch_out_starts_are_two_ports() -> None:
    """分支积木的成品线从底部两个出点出发，不是底部中点。

    以前成品线两根都从 `rect.center()` 出去，两个出点等于白画；
    看着就像"线从积木正中间出来的"。
    """
    from PySide6.QtCore import QPoint, QPointF

    from studio.model import Block, Match, Step

    game, flow, view = _graph_fixture()
    br = Step(name="有亮亮吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "亮亮"}))
    br.then_steps = []
    br.else_steps = []
    game.blocks.append(Block(key="bry2", label="有亮亮吗", steps=[br]))
    node = view.add_block("bry2", QPoint(500, 120))

    starts = view._out_starts(node)
    ports = list(view._branch_ports(node).values())
    assert len(starts) == 2, starts
    assert [p.toPoint() for p in starts] == [p.toPoint() for p in ports]
    # 不能退回到底部中点
    assert view._port_out(node).toPoint() not in [p.toPoint() for p in starts]

    # 普通积木仍然只有一个出点
    plain = _order(flow)[0]
    assert view._out_starts(plain) == [view._port_out(plain)]
    assert isinstance(view._out_starts(plain)[0], QPointF)


def test_drag_preview_follows_only_the_port_pressed() -> None:
    """从哪个出点按下拖线，就只有那一个点的线跟着鼠标。

    分支有两个出点，但拖的时候手只在一个口上。早先预览线一次画两根，
    用户从左边拉，右边那根也出来，看着像"两条线从积木中间一起冒出来"。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from studio.model import Block, Match, Step

    game, flow, view = _graph_fixture()
    br = Step(name="有亮亮吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "亮亮"}))
    br.then_steps = []
    br.else_steps = []
    game.blocks.append(Block(key="bry3", label="有亮亮吗", steps=[br]))
    node = view.add_block("bry3", QPoint(500, 120))
    ports = view._branch_ports(node)

    def send(kind, pt):
        events = {"press": QMouseEvent.MouseButtonPress,
                  "move": QMouseEvent.MouseMove,
                  "release": QMouseEvent.MouseButtonRelease}
        buttons = Qt.NoButton if kind == "release" else Qt.LeftButton
        ev = QMouseEvent(events[kind], QPointF(pt), buttons, Qt.LeftButton, Qt.NoModifier)
        {"press": view.mousePressEvent,
         "move": view.mouseMoveEvent,
         "release": view.mouseReleaseEvent}[kind](ev)

    def preview_points() -> list:
        """复刻 _paint_edge 里拖拽预览的取点逻辑。"""
        if not (view._link_from and view._link_to is not None):
            return []
        if view._link_side:
            return [view._branch_ports(view._link_from)[view._link_side]]
        return view._out_starts(view._link_from)

    for side in ("then", "else"):
        start = ports[side]
        send("press", start)
        assert view._link_from == node, side
        assert view._link_side == side, f"按下 {side} 却记成 {view._link_side!r}"

        send("move", QPointF(start.x() + 100, start.y() + 180))
        points = preview_points()
        assert len(points) == 1, f"从 {side} 拖出了 {len(points)} 根线"
        assert points[0].toPoint() == start.toPoint(), \
            f"从 {side} 拖，线却从 {points[0]} 出发"

        send("release", QPointF(start.x() + 100, start.y() + 180))
        assert view._link_side == "", "松手后要清掉拖拽的出口"


def test_connected_edge_keeps_only_the_port_it_was_dragged_from() -> None:
    """从左边出口拖出来的线，**连上后也只画一根**，不能变两根。

    用户原话："拖出来是对的连上就变两根线了"。原因是连线只存了
    `[src, dst]`，画的时候不知道当初从哪个口拉的，只好两个口都画。
    现在连线多存一位出口名（`then` / `else`），画的时候只画那一根。
    """
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent, QPainter, QPixmap

    from studio.model import Block, Match, Step

    game, flow, view = _graph_fixture()
    br = Step(name="有亮亮吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "亮亮"}))
    br.then_steps = []
    br.else_steps = []
    game.blocks.append(Block(key="bry4", label="有亮亮吗", steps=[br]))
    node = view.add_block("bry4", QPoint(500, 120))
    ports = view._branch_ports(node)
    target = _order(flow)[0]

    def send(kind, pt):
        events = {"press": QMouseEvent.MouseButtonPress,
                  "move": QMouseEvent.MouseMove,
                  "release": QMouseEvent.MouseButtonRelease}
        buttons = Qt.NoButton if kind == "release" else Qt.LeftButton
        ev = QMouseEvent(events[kind], QPointF(pt), buttons, Qt.LeftButton, Qt.NoModifier)
        {"press": view.mousePressEvent,
         "move": view.mouseMoveEvent,
         "release": view.mouseReleaseEvent}[kind](ev)

    start = ports["then"]
    send("press", start)
    send("move", QPointF(start.x() - 80, start.y() + 100))
    send("release", view._port_in(target))

    assert flow.edge_side(node, target) == "then", \
        f"连线没记住出口: {flow.edges}"

    # 数成品线画了几根
    drawn = []
    original = view._link_path

    def counting(start_pt, end_pt):
        drawn.append(start_pt.toPoint())
        return original(start_pt, end_pt)

    view._link_path = counting
    try:
        pm = QPixmap(200, 200)
        painter = QPainter(pm)
        view._paint_edge(painter, node, target)
        painter.end()
    finally:
        view._link_path = original

    assert len(drawn) == 1, f"连上后画了 {len(drawn)} 根线，应该只有 1 根"
    assert drawn[0] == start.toPoint(), f"线不是从 {start} 出发的，而是 {drawn[0]}"


def test_tidy_layout_follows_edges_not_list_order() -> None:
    """自动整理要**按连线分层**：一条链竖直排，分支两个下游左右并排。

    以前只按 `flow.items` 顺序往下排一串。连线独立之后，分支同时连两个
    下游时一列排不开，节点会互相压住、线绕回上面去。
    """
    from PySide6.QtCore import QPoint

    from studio.model import Block, Match, Step

    game, flow, view = _graph_fixture()
    br = Step(name="有亮亮吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "亮亮"}))
    br.then_steps = []
    br.else_steps = []
    game.blocks.append(Block(key="tl-br", label="有亮亮吗", steps=[br]))

    ids = _order(flow)[:3]
    # 分支积木接在主链末尾，它的两个出口各连一块积木
    br_id = "tl-branch"
    left = "tl-left"
    right = "tl-right"
    for item_id in (br_id, left, right):
        flow.items.append({"id": item_id, "kind": "block", "block": "tl-br"})
    flow.edges = [[ids[0], ids[1]], [ids[1], ids[2]], [ids[2], br_id],
                  [br_id, left, "then"], [br_id, right, "else"]]
    view.tidy_layout()

    places = {i: view._rect_of(i) for i in [*ids, br_id, left, right]}
    # 主链竖直对齐
    assert len({places[i].left() for i in ids}) == 1, \
        {i: places[i].left() for i in ids}
    # 主链从上往下
    tops = [places[i].top() for i in ids]
    assert tops == sorted(tops)

    # 分支的两个下游同层、左右分开，且命中口在左边
    assert places[left].top() == places[right].top(), "分支下游应在同一层"
    assert places[left].left() < places[right].left(), "命中口的下游应在左边"

    # 不能有节点掉到负坐标
    assert all(places[i].left() >= 0 for i in places)


def test_tidy_layout_never_overlaps() -> None:
    """断链、成环、无连线，整理后都不能有节点叠在一起、也不能跑到负坐标。"""
    from studio.flowgraph import FlowGraphView
    from studio.model import Block, Flow, Game, Match, Step

    def tap(name, text):
        return Step(name=name, action="tap",
                    match=Match.from_dict({"by": "ocr", "text": text}))

    def build(edge_list, count):
        blocks = [Block(key=f"ov{i}", label=f"块{i}", steps=[tap(f"点{i}", f"字{i}")])
                  for i in range(count)]
        flow = Flow(key="f", label="t")
        flow.items = [{"id": chr(ord("a") + n), "kind": "block", "block": f"ov{n}"}
                      for n in range(count)]
        flow.edges = edge_list
        game = Game(name="t")
        game.blocks = blocks
        game.flows = [flow]
        view = FlowGraphView()
        view.resize(900, 800)
        view.bind(game, flow)
        view.tidy_layout()
        return view, [str(i["id"]) for i in flow.items]

    cases = {
        "断链": ([["a", "b"], ["b", "c"], ["d", "e"]], 5),
        "成环": ([["a", "b"], ["b", "c"], ["c", "a"]], 3),
        "无连线": ([], 3),
        "菱形": ([["a", "b", "then"], ["a", "c", "else"], ["b", "d"], ["c", "d"]], 4),
    }
    for label, (edge_list, count) in cases.items():
        view, ids = build(edge_list, count)
        boxes = {i: view._rect_of(i) for i in ids}
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = boxes[ids[i]], boxes[ids[j]]
                assert not a.intersects(b), f"{label}: {ids[i]} 和 {ids[j]} 重叠"
        assert all(box.left() >= 0 for box in boxes.values()), f"{label}: 跑到负坐标"
        # 环不能一圈圈撑下去：3 个节点的环最多排 3 层
        rows = len({int(box.top()) for box in boxes.values()})
        assert rows <= count, f"{label}: 排了 {rows} 层，节点才 {count} 个"


def test_block_editor_opens_with_branch_step() -> None:
    """「编辑积木」打开带条件分支的积木不能崩。

    分支那段调 `row(caption, picker, side_hint, "长说明")`，但 `row()` 只
    收 `(caption, widget, tip="")`，多出来的那个参数直接 TypeError，
    整个编辑对话框弹崩（用户点编辑积木就报错）。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.dialogs import BlockEditor
    from studio.model import Block, Flow, Game, Match, Step

    def tap(name, text):
        return Step(name=name, action="tap",
                    match=Match.from_dict({"by": "ocr", "text": text}))

    br = Step(name="画面有某段字", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "某某"}))
    br.then_steps = [tap("点苹果", "苹果")]
    br.else_steps = [tap("点返回", "返回")]
    blk = Block(key="ed-br", label="有某段字吗", steps=[tap("先点", "先"), br])
    other = Block(key="ed-other", label="其它积木", steps=[tap("点别处", "别处")])
    flow = Flow(key="f", label="t")
    flow.items = [{"id": "a", "kind": "block", "block": "ed-br"},
                  {"id": "b", "kind": "block", "block": "ed-other"}]
    game = Game(name="t")
    game.blocks = [blk, other]
    game.flows = [flow]

    editor = BlockEditor(game, blk, None, flow=flow)   # 构造时就渲染第一步
    try:
        editor._select_step(1)          # 切到分支那一步，正是崩溃的路径
        br.then_to = "其它积木"
        editor._select_step(0)
        editor._select_step(1)          # 配了跳转目标后再渲染一次
    finally:
        editor.close()


def test_branch_edges_survive_save_and_reload() -> None:
    """分支出口的连线必须能保存、能读回来。

    连线存成 `[src, dst, "then"|"else"]`，但 `Flow.from_dict` 里写死了
    `len(pair) == 2`，带出口名的线**读盘时被直接丢掉**——表现就是
    "明明保存了，重启软件分支积木的线没了"。
    """
    import json

    from studio.model import Block, Flow, Game, Match, Step

    def tap(name, text):
        return Step(name=name, action="tap",
                    match=Match.from_dict({"by": "ocr", "text": text}))

    br = Step(name="有某段字吗", action="branch",
              match=Match.from_dict({"by": "ocr", "text": "某某"}))
    br.then_steps = []
    br.else_steps = []
    blocks = [
        Block(key="rb-br", label="有某段字吗", steps=[br]),
        Block(key="rb-1", label="块一", steps=[tap("点1", "一")]),
        Block(key="rb-2", label="块二", steps=[tap("点2", "二")]),
    ]
    flow = Flow(key="rb", label="t")
    flow.items = [{"id": "a", "kind": "block", "block": "rb-1"},
                  {"id": "b", "kind": "block", "block": "rb-br"},
                  {"id": "c", "kind": "block", "block": "rb-2"}]
    flow.edges = [["a", "b"], ["b", "c", "then"]]
    game = Game(name="t")
    game.blocks = blocks
    game.flows = [flow]

    saved = game.as_dict()
    assert ["b", "c", "then"] in saved["flows"][0]["_edges"]

    # 过一遍 JSON，模拟重启
    raw = json.loads(json.dumps(saved))
    reloaded = Game.from_dict(raw["games"][0] if "games" in raw else raw)
    rt = reloaded.flows[0]
    assert ["b", "c", "then"] in rt.link_edges(), f"读盘后线没了: {rt.link_edges()}"
    assert rt.edge_side("b", "c") == "then"
    assert rt.edge_side("a", "b") == ""


def test_keymap_exports_in_engine_format() -> None:
    """键盘键导出成 ``keymap.<game>.json``，格式**要和引擎解析器对得上**。

    引擎 `vmharvest/keymap.py::Keymap.parse` 认的是
    ``{"game":…, "name":…, "keys":{动作: 键}, "labels":{…}}``。
    这里按同样规则导出，能过引擎的解析才算数。
    """
    from studio.model import Game, KeyBinding
    from studio.publish import has_press_keys, keymap_file_name, keymap_json_text

    game = Game(name="梦幻新诛仙", key="mhxzx")
    game.keys = [
        KeyBinding(action="bag", label="背包", key="b", kind="key"),
        KeyBinding(action="pet", label="宠物", key="p", kind="key"),
        # 坐标型不该进 keys
        KeyBinding(action="back", label="返回", kind="coords", x=64, y=1203),
    ]

    assert keymap_file_name(game) == "keymap.mhxzx.json"
    assert has_press_keys(game)
    data = json.loads(keymap_json_text(game))
    assert data["keys"] == {"bag": "b", "pet": "p"}
    assert data["labels"]["bag"] == "背包"
    assert data["game"] == "mhxzx"

    # 引擎的解析规则：keys 只能是非空 dict、值必须是单字符或功能键名
    assert all(len(v) == 1 or v.lower() in ("back", "home", "enter", "del", "esc")
               for v in data["keys"].values())

    # 没配键盘键 → 不生成文件（否则引擎会报「keys 不能为空」）
    bare = Game(name="空", key="empty")
    assert not has_press_keys(bare)
    assert bare.keymap_payload() == {}


def test_publish_writes_keymap_file() -> None:
    """推送发布包时要写出 keymap.<game>.json 并登记进 latest.json。"""
    import tempfile
    from pathlib import Path

    from studio.model import Block, Flow, Game, KeyBinding, Match, Step
    from studio.publish import publish_release

    game = Game(name="梦幻新诛仙", key="mhxzx")
    game.keys = [KeyBinding(action="bag", label="背包", key="b", kind="key")]
    game.blocks = [Block(key="pb", label="背包",
                         steps=[Step(name="按B", action="tap",
                                     match=Match.from_dict({"by": "press", "key": "bag"}))])]
    flow = Flow(key="full", label="全量")
    flow.items = [{"id": "a", "kind": "block", "block": "pb"}]
    flow.edges = []
    game.flows = [flow]
    game.active_flow = "full"

    with tempfile.TemporaryDirectory() as tmp:
        result = publish_release(game, Path(tmp))
        assert result.ok, result.message
        found = list(Path(tmp).rglob("keymap.mhxzx.json"))
        assert found, f"没生成键位表，目录里只有：{list(Path(tmp).rglob('*'))}"
        data = json.loads(found[0].read_text(encoding="utf-8"))
        assert data["keys"] == {"bag": "b"}

        latest = json.loads((found[0].parent.parent / "latest.json").read_text(encoding="utf-8"))
        names = [f["path"] for f in latest["files"]]
        assert "keymap.mhxzx.json" in names
        entry = next(f for f in latest["files"] if f["path"] == "keymap.mhxzx.json")
        assert entry["required"] is False, "键位表缺了不该拦下载"


def test_key_binding_keeps_coords_as_fallback() -> None:
    """键盘键也填了坐标时，坐标照样进 flow.json 当兜底。

    「按 B 键」和「点 (672,474)」是两种手段，不是同一件事的两种写法：
    按键依赖 MuMu 里配好的映射，点坐标不需要配任何东西。一行同时留着
    两者时，MuMu 没配好还能退回点坐标，不会整步失败。
    """
    from studio.model import Game, KeyBinding

    game = Game(name="梦幻新诛仙", key="mhxzx")
    game.keys = [
        # 键盘键，带坐标 → 两种都导出
        KeyBinding(action="bag_entry", label="背包", key="b", kind="key", x=672, y=474),
        # 纯键盘键，没坐标 → 只导出键，不导出假坐标
        KeyBinding(action="esc", label="关闭", key="esc", kind="key"),
        # 坐标型 → 只导出坐标
        KeyBinding(action="back", label="返回", kind="coords", x=60, y=1230),
    ]

    assert game.press_keys() == {"bag_entry": "b", "esc": "esc"}
    coords = game.keymap_coords()
    assert coords["bag_entry"] == [672, 474], "键盘键的坐标要留作兜底"
    assert coords["back"] == [60, 1230]
    assert "esc" not in coords, "没坐标的键盘键不该导出 (0,0) 这种假坐标"


def test_new_key_binding_cancelled_adds_nothing() -> None:
    """点「＋ 键盘键」后弹窗，点取消不能留下一条空键位。

    以前是先 `game.keys.append()` 再弹对话框，用户取消那条空键位照样留着，
    看着就是「点开没点保存也添加了」。
    """
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QDialog

    QApplication.instance() or QApplication([])
    from studio.model import Game
    from studio.page_keys import KeysPage

    game = Game(name="测试", key="t")
    page = KeysPage()
    page.bind(game)

    def reject() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            dialog.reject()

    for action in (page.add_key_binding, page.add_binding):
        before = len(game.keys)
        QTimer.singleShot(0, reject)
        action()
        assert len(game.keys) == before, \
            f"{action.__name__} 取消后仍加了键位：{len(game.keys)} 个"


def test_workspace_remembers_active_game() -> None:
    """上次选的是哪个游戏要记住，重开软件直接回到它。

    以前只看下拉框当前项，重启时下拉框刚重建、索引是 0，于是每次都
    回到第一个游戏。
    """
    from studio.model import Game, Workspace

    ws = Workspace()
    first = Game(name="游戏一", key="g1")
    second = Game(name="游戏二", key="g2")
    ws.games = [first, second]
    ws.active_game = second.id

    raw = json.loads(json.dumps(ws.as_dict()))
    assert raw["active_game"] == second.id

    loaded = Workspace.from_dict(raw)
    assert loaded.active_game == second.id
    found = loaded.game(loaded.active_game)
    assert found is not None and found.key == "g2"
    # 存 id 不存索引：游戏删掉/重排后 id 仍然指得对
    assert loaded.game("") is None


def test_icon_buttons_actually_draw_something() -> None:
    """图标按钮必须是**画出来的**，不能靠字体字符。

    以前按钮上写 `×`(U+00D7)，字体里缺这个字形就显示成空白方块——
    用户看到的是"删除按钮没有图标"。改成自绘后，每个图标都必须画到
    实际像素上；这条测试数线条像素，画不出来就是 0。
    """
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QPixmap, QRegion
    from PySide6.QtWidgets import QApplication, QWidget

    QApplication.instance() or QApplication([])
    from studio.widgets import IconButton

    size = 30

    def line_pixels(button) -> int:
        button.resize(size, size)
        target = QPixmap(size, size)
        target.fill(QColor(0, 0, 0, 0))
        # 必须关掉窗口背景，否则整张图都是浅灰、永远数满
        button.render(target, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        image = target.toImage()
        return sum(1 for y in range(size) for x in range(size)
                   if image.pixelColor(x, y).alpha() > 200
                   and image.pixelColor(x, y).red() >= 170)

    for icon in ("close", "check", "up", "down", "trash"):
        button = IconButton(icon, f"测试{icon}", size=size)
        count = line_pixels(button)
        assert count > 10, f"{icon} 图标一个像素都没画出来（{count}）"

    # 悬停时颜色要变（用户能看出点在哪个按钮上）
    button = IconButton("close", "关闭", size=size)
    button._hover = True
    hovered = line_pixels(button)
    assert hovered > 10, "悬停时图标也不能消失"


def test_floating_chain_at_tail_joins_and_edit_opens() -> None:
    """末端挂着游离积木链（后面没有流程节点），再拉一下要能接进去。

    用户报："出点和入点都连了没有识别进流程"。真实数据是
    ``流程最后一步 → 游离A → 游离B``——两头都连着，只是**后面没有流程
    节点**，于是旧逻辑认为"下游不确定"拒绝接入；更糟的是线早就在了，
    `add_edge` 返回 False，代码直接报"已经连着"就返回，连判断都没跑。

    这里一次覆盖三件事：
    1. 入点摸到流程 + 出点有连线 → 整串接进流程
    2. 游离积木右键「编辑积木…」要发出积木 key（不是 item id）
    3. 右上角小按钮要够大、外侧也能点中
    """
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowgraph import MINI
    from studio.model import Block, Flow, Game, Match, Step

    def tap(name, text):
        return Step(name=name, action="tap",
                    match=Match.from_dict({"by": "ocr", "text": text}))

    blocks = [Block(key=f"fl{i}", label=f"第{i}步", steps=[tap(f"点{i}", f"{i}")])
              for i in range(1, 6)]
    flow = Flow(key="f", label="t")
    flow.items = [{"id": "a", "kind": "block", "block": "fl1"},
                  {"id": "b", "kind": "block", "block": "fl2"}]
    flow.floating = [{"id": "fa", "kind": "block", "block": "fl3"},
                     {"id": "fb", "kind": "block", "block": "fl4"}]
    # 线早就画好了：a→b→fa→fb，但 fa/fb 还没进流程
    flow.edges = [["a", "b"], ["b", "fa"], ["fa", "fb"]]
    game = Game(name="t", key="t")
    game.blocks = blocks
    game.flows = [flow]
    game.active_flow = "f"

    from studio.flowgraph import FlowGraphView

    view = FlowGraphView()
    view.resize(900, 800)
    view.bind(game, flow)
    view.tidy_layout()

    up, _down = view._floating_ready_to_join("fa")
    assert up == "b", f"游离A 的上游应该摸到 b，实际 {up!r}"

    # 已经连着的线再拉一次 → 也要触发接入
    view._link_from = "b"
    event = QMouseEvent(QMouseEvent.MouseButtonRelease, QPointF(view._port_in("fa")),
                        Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    view.mouseReleaseEvent(event)

    ids = [str(i.get("id")) for i in flow.items]
    assert "fa" in ids and "fb" in ids, f"游离链没接进流程：{ids}"
    assert not flow.floating, f"还剩游离积木：{flow.floating}"

    # 图里的"编辑"都是**流程项参数**（item id），不打开积木编辑器。
    # 改积木本身只能在左边积木库里做。
    captured: list[str] = []
    view.nodeDoubleClicked.connect(captured.append)
    flow.floating = [{"id": "fc", "kind": "block", "block": "fl5"}]
    view.bind(game, flow)
    # 放远一点：fa/fb 已经接进流程，别让新积木和它们坐标重叠
    view._positions["fc"] = view._positions["fc"].__class__(700, 600)
    flow.floating[0]["_x"], flow.floating[0]["_y"] = 700, 600
    # 右键菜单里"编辑流程项…"发的是 item id
    from PySide6.QtCore import QPoint
    spot = QPoint(760, 640)
    view.selection = ["fc"]
    menu = view._build_node_menu(spot)
    labels = [a.text() for a in menu.actions()]
    assert "编辑流程项…" in labels, f"右键菜单应该有「编辑流程项…」，实际 {labels}"
    action = next(a for a in menu.actions() if a.text() == "编辑流程项…")
    action.trigger()
    assert captured == ["fc"], f"应该发 item id fc，实际 {captured}"

    # 小按钮：够大，且外侧也能点中
    rect = view._rect_of("fc")
    boxes = view._mini_rects(rect)
    for name, box in boxes.items():
        assert box.width() >= MINI and box.width() >= 24, f"{name} 按钮太小"
    center = boxes["delete"].center().toPoint()
    assert view._mini_at(center) == ("fc", "delete")
    outside = center.__class__(int(boxes["delete"].right()) + 4, center.y())
    assert view._mini_at(outside) == ("fc", "delete"), "按钮外侧点不中"


def test_delete_edge_keeps_nodes_in_flow() -> None:
    """删线只删线：节点留在流程列表里，不因为少了一根线就变游离积木。

    规则（用户明确）：**入点和出点都没连**才是游离积木。删一条线之后
    另一端通常还连着，它就不是游离，仍然属于流程——只是从起点走不到、
    导出时会被 run_order 跳过而已。
    """
    from studio.model import Block, Flow, Game, Match, Step

    def tap(name, text):
        return Step(name=name, action="tap",
                    match=Match.from_dict({"by": "ocr", "text": text}))

    blocks = [Block(key=f"de{i}", label=f"第{i}步", steps=[tap(f"点{i}", f"{i}")])
              for i in range(1, 5)]
    flow = Flow(key="f", label="t")
    flow.items = [{"id": "a", "kind": "block", "block": "de1"},
                  {"id": "b", "kind": "block", "block": "de2"},
                  {"id": "c", "kind": "block", "block": "de3"},
                  {"id": "d", "kind": "block", "block": "de4"}]
    flow.edges = [["a", "b"], ["b", "c"], ["c", "d"]]
    game = Game(name="t", key="t")
    game.blocks = blocks
    game.flows = [flow]
    game.active_flow = "f"

    from studio.flowgraph import FlowGraphView

    view = FlowGraphView()
    view.resize(900, 800)
    view.bind(game, flow)
    view.tidy_layout()
    before = {i: (view._positions[i].x(), view._positions[i].y()) for i in "abcd"}

    view._selected_edge = ("a", "b")
    assert view.delete_selected_edge()

    # 成员一个都不能少
    assert [str(i.get("id")) for i in flow.items] == ["a", "b", "c", "d"], \
        f"删线后节点不该离开流程：{[i.get('id') for i in flow.items]}"
    assert not flow.floating, f"删线不该产生游离积木：{flow.floating}"
    # 位置也不能动
    after = {i: (view._positions[i].x(), view._positions[i].y()) for i in "abcd"}
    assert before == after, f"删线把节点挪走了：{before} -> {after}"
    # 线确实只少了那一根
    assert ["a", "b"] not in flow.edges
    assert ["b", "c"] in flow.edges and ["c", "d"] in flow.edges

    # b 还有出边、有入边 → 不是"两口都没连"，所以不算游离
    assert not view._is_isolated("b")
    assert view.is_floating("b") is False

    # 完全不连的才叫孤立
    flow.items.append({"id": "solo", "kind": "block", "block": "de4"})
    assert view._is_isolated("solo")


def test_pencil_button_opens_flow_item_dialog() -> None:
    """节点右上角的铅笔 = **流程项参数**弹窗，流程里的和游离积木都弹同一个。

    这不是"编辑积木"（改积木本身）；那个走右键菜单。游离积木本来不在
    `_items()` 里，`_on_edit_request` 只查 `_items()` 时弹窗不出现，
    用户看到的就是"点不动"。
    """
    from PySide6.QtCore import QPointF, Qt, QTimer
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QDialog

    QApplication.instance() or QApplication([])
    from studio.model import Block, Flow, Game, Match, Step

    def tap(name, text):
        return Step(name=name, action="tap",
                    match=Match.from_dict({"by": "ocr", "text": text}))

    game = Game(name="t", key="t")
    game.blocks = [Block(key="pd1", label="第一步", steps=[tap("点1", "一")]),
                   Block(key="pd2", label="游离的那块", steps=[tap("点2", "二")])]
    flow = Flow(key="f", label="t")
    flow.items = [{"id": "a", "kind": "block", "block": "pd1"}]
    flow.floating = [{"id": "fc", "kind": "block", "block": "pd2"}]
    flow.edges = []
    game.flows = [flow]
    game.active_flow = "f"

    from studio.page_flows import FlowPage

    page = FlowPage()
    page.bind(game)
    app = QApplication.instance()
    view = page.graph
    view.bind(game, flow)
    view.tidy_layout()

    opened: list[str] = []

    def close_dialog() -> None:
        dialog = app.activeModalWidget()
        if isinstance(dialog, QDialog):
            opened.append(type(dialog).__name__)
            dialog.reject()

    for node_id in ("a", "fc"):
        opened.clear()
        box = view._mini_rects(view._rect_of(node_id))["edit"]
        QTimer.singleShot(0, close_dialog)
        ev = QMouseEvent(QMouseEvent.MouseButtonPress, QPointF(box.center()),
                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        view.mousePressEvent(ev)
        app.processEvents()
        assert opened, f"节点 {node_id} 的铅笔按钮没弹出窗口"
        assert opened[0] == "FlowItemDialog", \
            f"节点 {node_id} 应该弹流程项参数，实际 {opened[0]}"


def test_dynamic_field_roundtrips_to_flow_json() -> None:
    """流程项可以绑「调度器下发的 key」，要能进 flow.json 并读回来。

    典型场景：不同区服的登录界面上文字不同，脚本写死就对不上。填了
    ``dynamic`` 之后由引擎运行时按下发的值替换。
    """
    from studio.model import Block, Flow, Game, Match, Step, _parse_dynamic
    from studio.publish import flow_json_text, game_from_flow_json

    # 解析：空/非法一律 None（流程项上就不写这个键）
    assert _parse_dynamic({"field": "server", "target": "text"}) == \
        {"field": "server", "target": "text"}
    assert _parse_dynamic({"field": "server"}) == {"field": "server", "target": "text"}
    assert _parse_dynamic({"field": "  server  ", "target": "乱写"}) == \
        {"field": "server", "target": "text"}
    assert _parse_dynamic({"field": ""}) is None
    assert _parse_dynamic({}) is None
    assert _parse_dynamic(None) is None

    block = Block(key="dyn-bk", label="登录选区",
                  steps=[Step(name="点区服", action="tap",
                              match=Match.from_dict({"by": "ocr", "text": "某某区"}))])
    game = Game(name="t", key="t")
    game.blocks = [block]
    flow = Flow(key="f", label="t")
    flow.items = [{"id": "a", "kind": "block", "block": "dyn-bk",
                   "dynamic": {"field": "server", "target": "text"}}]
    flow.edges = []
    game.flows = [flow]
    game.active_flow = "f"

    data = json.loads(flow_json_text(game))
    entry = data["flows"]["f"]["blocks"][0]
    assert entry["dynamic"] == {"field": "server", "target": "text"}, entry

    back = game_from_flow_json(data)
    assert back.flows[0].items[0].get("dynamic") == \
        {"field": "server", "target": "text"}

    # 不填就不写这个键（老脚本行为不变）
    flow.items[0].pop("dynamic")
    plain = json.loads(flow_json_text(game))["flows"]["f"]["blocks"][0]
    assert "dynamic" not in plain


def test_dynamic_field_shows_on_branch_and_input_blocks() -> None:
    """「调度器字段」出现在**分支**和**输入类**积木上，其他积木没有。

    分支：判据文字常按区服换；输入：要填的内容本来就来自调度器
    （手机号、验证码…），写死在脚本里没意义。
    """
    from PySide6.QtWidgets import QApplication, QLabel

    QApplication.instance() or QApplication([])
    from studio.dialogs import FlowItemDialog
    from studio.model import Flow, Game
    from studio.presets import PRESETS

    game = Game(name="t", key="t", width=720, height=1280)
    for preset in PRESETS:
        game.blocks.append(preset.to_block(game))

    def build(block_key: str):
        flow = Flow(key="f", label="t")
        flow.items = [{"id": "a", "kind": "block", "block": block_key}]
        flow.edges = []
        game.flows = [flow]
        game.active_flow = "f"
        return FlowItemDialog(game, flow.items[0], None, flow=flow)

    # 输入类：有这一行，默认 target=value（填的是"内容"）
    for key in ("input_by_ocr", "input_text"):
        d = build(key)
        try:
            assert d.edit_dyn_field is not None, f"{key} 应该有调度器字段"
            assert d.box_dyn_target.currentData() == "value", \
                f"{key} 默认应该是 value（要输入的内容）"
            assert "调度器字段" in [w.text() for w in d.findChildren(QLabel)]
        finally:
            d.close()

    # 分支：有这一行，默认 target=text（换的是"判据文字"）
    d = build("branch_if_text")
    try:
        assert d.edit_dyn_field is not None
        assert d.box_dyn_target.currentData() == "text"
        d.edit_dyn_field.setText("server")
        assert d.result_patch()["dynamic"] == {"field": "server", "target": "text"}
    finally:
        d.close()

    # 其他积木：整行都不出现，也绝不写 dynamic
    for key in ("ocr_click", "coord_click", "wait_seconds"):
        d = build(key)
        try:
            assert d.edit_dyn_field is None, f"{key} 不该有调度器字段"
            assert d.box_dyn_target is None
            assert "dynamic" not in d.result_patch()
        finally:
            d.close()


def test_coord_and_region_click_presets() -> None:
    """通用积木要有「坐标点击」和「框选区域随机点」。

    - 坐标点击：`by=coords`，钉死一个点
    - 框选区域随机点：`by=coords` + `region`，引擎每次在框里随机挑位置
    """
    from studio import presets as pre
    from studio.model import Game, Match

    game = Game(name="t", key="t", width=720, height=1280)
    keys = {p.key for p in pre.PRESETS}
    assert "coord_click" in keys, f"没有「坐标点击」积木：{sorted(keys)}"
    assert "region_random_click" in keys, f"没有「框选区域随机点」积木：{sorted(keys)}"

    # 坐标点击：固定点，不带 region
    steps = next(p for p in pre.PRESETS if p.key == "coord_click").build(game)
    assert len(steps) == 1
    match = steps[0].match
    assert match.by == "coords"
    data = match.as_dict()
    assert "x" in data and "y" in data
    assert "region" not in data, "固定坐标点击不该带 region"

    # 框选区域随机点：region 是合法矩形，覆盖在屏幕内
    steps = next(p for p in pre.PRESETS if p.key == "region_random_click").build(game)
    assert len(steps) == 1
    match = steps[0].match
    data = match.as_dict()
    assert data["by"] == "coords"
    region = data["region"]
    assert len(region) == 4
    left, top, right, bottom = region
    assert left < right and top < bottom, f"矩形不合规：{region}"
    assert 0 <= left and 0 <= top and right <= game.width and bottom <= game.height
    # x/y 落在框里（没 region 支持的旧采集端兜底点中心）
    assert left <= data["x"] <= right and top <= data["y"] <= bottom

    # coords 带 region 能往返，不带时序列化不冒出 region
    back = Match.from_dict(data)
    assert back.region == region
    plain = Match(by="coords", x=10, y=20)
    assert "region" not in plain.as_dict()
    # press/key 的序列化没被 coords 分支吃掉
    assert Match(by="press", key="bag").as_dict() == {"by": "press", "key": "bag"}


def test_overridable_params_respect_locator_kind() -> None:
    """弹窗只列这块积木**真能覆盖**的项，还要看定位方式。

    `OVERRIDABLE_BY_ACTION` 是按动作列的（tap 可能有 text），但
    「坐标点击」是 tap + `by=coords`，没有"识别文字"这回事。
    以前 `overridable_params` 只看动作，于是坐标点击弹窗里也摆着
    「本次识别文字」「本次置信度」「匹配方式」——填了引擎也不认。
    """
    from studio.model import Game
    from studio.presets import PRESETS, describe_overridable

    game = Game(name="t", key="t", width=720, height=1280)
    for preset in PRESETS:
        game.blocks.append(preset.to_block(game))

    # 坐标类：不该有 OCR 专属参数
    for key in ("coord_click", "region_random_click"):
        params = set(describe_overridable(game, key))
        assert "text" not in params, f"{key} 不该能覆盖 text：{sorted(params)}"
        assert "score_min" not in params, f"{key} 不该能覆盖 score_min"
        assert "contains" not in params, f"{key} 不该能覆盖 contains"

    # 「相对位移」对**纯坐标点击**没意义：它已经明确点了哪里（有「本次点击
    # 坐标」那个框），再叠一个"相对位移"就是同一个数写两遍。
    # 用户原话："点图形按钮（按坐标）要什么偏移啊?"
    for key in ("coord_click", "shape_click"):
        assert "offset" not in set(describe_overridable(game, key)), \
            f"{key} 是纯坐标点击，不该有 offset"
    # OCR 积木保留 offset —— 那是它的正经用途（识别到文字后往旁边挪）
    assert "offset" in set(describe_overridable(game, "ocr_click"))
    # 框选随机点也保留：它有区域，offset 是在区域基础上再微调
    assert "offset" in set(describe_overridable(game, "region_random_click"))

    # 「限定区域」：纯坐标点击不该有（有确定 x/y 了），
    # 但「框选区域随机点」必须留着——那块的整个意义就是那个框
    assert "region" not in set(describe_overridable(game, "coord_click")), \
        "坐标点击不该能覆盖 region"
    assert "region" in set(describe_overridable(game, "region_random_click")), \
        "框选区域随机点必须能覆盖 region"

    # OCR 积木：该有的都在
    ocr = set(describe_overridable(game, "ocr_click"))
    for name in ("text", "region", "score_min", "contains", "timeout"):
        assert name in ocr, f"OCR 积木应该能覆盖 {name}：{sorted(ocr)}"

    # 等待积木：只有秒数，没有任何 match 参数
    wait = set(describe_overridable(game, "wait_seconds"))
    assert wait == {"seconds"}, f"等待积木只该有 seconds：{sorted(wait)}"


def test_click_coords_field_editable_and_pickable() -> None:
    """坐标点击要能在流程项里改「点在哪」，而且能拾取。

    以前只能去积木库改积木定义（会波及所有用这块积木的流程），
    流程项弹窗里根本没有改坐标的地方。

    引擎没开放 x/y 覆盖，但 `offset` 对 coords 是绝对的 `point + offset`，
    所以这里填的坐标存成"相对积木原点的差值"，不用改引擎就能生效。
    """
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.dialogs import FlowItemDialog
    from studio.model import Flow, Game
    from studio.presets import PRESETS

    game = Game(name="t", key="t", width=720, height=1280)
    for preset in PRESETS:
        game.blocks.append(preset.to_block(game))

    def build(block_key: str, overrides: dict | None = None):
        flow = Flow(key="f", label="t")
        item = {"id": "a", "kind": "block", "block": block_key}
        if overrides:
            item["overrides"] = overrides
        flow.items = [item]
        flow.edges = []
        game.flows = [flow]
        game.active_flow = "f"
        return FlowItemDialog(game, flow.items[0], None, flow=flow)

    # 坐标点击：有两个输入框，默认显示积木原点
    d = build("coord_click")
    try:
        assert d.spin_ovr_x is not None and d.spin_ovr_y is not None
        assert (d.spin_ovr_x.value(), d.spin_ovr_y.value()) == d._base_xy

        # 填新坐标 → 换算成 offset
        base_x, base_y = d._base_xy
        d.spin_ovr_x.setValue(100)
        d.spin_ovr_y.setValue(200)
        patch = d.overrides_patch()
        assert patch["offset"] == [100 - base_x, 200 - base_y], patch

        # 坐标类积木只有这一个框（相对位移已按积木类型隐藏），
        # 所以不存在"两个框改哪个"的困惑。
        assert d.spin_ovr_x is not None

        # 有拾取方法
        assert hasattr(d, "_pick_click_point")
    finally:
        d.close()

    # 打开已有 offset 的项：坐标框显示的是**最终落点**
    d2 = build("coord_click", {"offset": [-20, 15]})
    try:
        base_x, base_y = d2._base_xy
        assert d2.spin_ovr_x.value() == base_x - 20
        assert d2.spin_ovr_y.value() == base_y + 15
    finally:
        d2.close()

    # 框选区域随机点也有坐标框（区域是独立的一行）
    d3 = build("region_random_click")
    try:
        assert d3.spin_ovr_x is not None
    finally:
        d3.close()

    # OCR 积木不该有
    d4 = build("ocr_click")
    try:
        assert d4.spin_ovr_x is None, "OCR 积木不该有点击坐标框"
    finally:
        d4.close()


def test_speed_and_ocr_detect_export() -> None:
    """`speed` 段和 `ocr.detect` 要能配、能导出、默认不写。

    引擎侧已交付（vmharvest-agent-pc 的 speed.py / ocr.py）：
    * speed 四档 slow/normal/fast/turbo，normal 等于引擎默认
    * ocr.detect {"limit":"max","side":960} 把内置 OCR 从 3.1s 降到 1.4s
    """
    from studio.model import Game, OcrSetting, SpeedSetting
    from studio.publish import flow_json_text, game_from_flow_json

    game = Game(name="t", key="t")

    # 默认：两个段都不写，老脚本行为完全不变
    data = json.loads(flow_json_text(game))
    assert "speed" not in data
    assert "detect" not in (data.get("ocr") or {})

    # speed 档位
    game.speed = SpeedSetting(preset="fast")
    data = json.loads(flow_json_text(game))
    assert data["speed"] == {"preset": "fast"}, data.get("speed")

    # 逐项覆盖
    game.speed = SpeedSetting(preset="fast", after_wait=0.1, retries=1, missing_wait=0.3)
    data = json.loads(flow_json_text(game))
    assert data["speed"] == {"preset": "fast", "after_wait": 0.1,
                             "retries": 1, "missing_wait": 0.3}

    # 档位表必须和引擎一致（写错档位值就是两端跑不同节奏）
    assert SpeedSetting.TABLE["normal"] == (0.5, 3, 1.0), "normal 必须等于引擎默认"
    assert SpeedSetting.TABLE["turbo"] == (0.05, 2, 0.2)
    assert SpeedSetting(preset="turbo").resolved()[1] == 2

    # 非法档位要报错，不能静默变 normal（引擎也是直接报错）
    bad = SpeedSetting.from_dict({"preset": "nonsense"})
    issues: list = []
    bad.validate(issues)
    assert issues, "不认识的档位应该报错"
    for name, value in (("after_wait", 99), ("retries", 99)):
        spec = SpeedSetting.from_dict({"preset": "fast", name: value})
        found: list = []
        spec.validate(found)
        assert found, f"{name}={value} 超范围应该报错"

    # ocr.detect
    game.ocr = OcrSetting(mode="builtin", detect=("max", 960))
    data = json.loads(flow_json_text(game))
    assert data["ocr"]["detect"] == {"limit": "max", "side": 960}
    assert OcrSetting.from_dict(data["ocr"]).detect == ("max", 960)
    # 简写也要认
    assert OcrSetting.from_dict({"limit_side": 960}).detect == ("max", 960)

    # 导回来不能丢
    back = game_from_flow_json({"game": {"key": "x"}, "flows": {},
                                "speed": {"preset": "turbo", "retries": 5}})
    assert back.speed.preset == "turbo" and back.speed.retries == 5


def test_launch_window_size() -> None:
    """launch.json 支持固定窗口大小 `window_size`。

    为什么跟脚本走不跟机器走：窗口尺寸和脚本里 `region` 的坐标是配套的，
    1280×720 下框的那块，窗口变成 1920×1080 就不是那块了——所有带区域的
    步骤会稳定失败。

    格式和范围照抄引擎 `scriptextras._as_window_size`：
    认 `[宽,高]` 或 `{"width","height"}`，宽 320~3840、高 240~2160。
    """
    from studio.model import Game, LaunchSetting
    from studio.publish import launch_to_json

    # 两种写法都认
    assert LaunchSetting.parse_size([1280, 720]) == (1280, 720)
    assert LaunchSetting.parse_size({"width": 1920, "height": 1080}) == (1920, 1080)
    # 范围外 / 形状不对 → None（引擎那边也是忽略 + 打日志）
    for bad in ([100, 100], [5000, 720], [1280], "1280x720", None, {}):
        assert LaunchSetting.parse_size(bad) is None, f"{bad} 应该被判非法"

    # 不固定 = 不写这个键（老行为不变）
    assert "window_size" not in LaunchSetting().as_dict()
    # 固定了就写
    launch = LaunchSetting(window_size=(1280, 720))
    assert launch.as_dict()["window_size"] == [1280, 720]

    game = Game(name="t", key="t")
    game.launch = LaunchSetting(slots=["开始游戏"], window_size=(1280, 720))
    data = launch_to_json(game)
    assert data["launch"]["window_size"] == [1280, 720]

    # 读回（两种写法）
    assert LaunchSetting.from_dict({"window_size": [1600, 900]}).window_size == (1600, 900)
    assert LaunchSetting.from_dict(
        {"window_size": {"width": 1920, "height": 1080}}).window_size == (1920, 1080)


def test_dismiss_rule_can_have_region() -> None:
    """弹窗规则要能加限定区域。

    引擎那边说过：光让引擎不被常驻文字骗到还不够，规则本身也该框住
    弹窗真正出现的区域。像「公告」这种字，游戏主界面上常常也有一个
    常驻的公告按钮——全屏搜会被它骗到，明明没弹窗却每步都按一次 ESC，
    把正常界面关掉。

    写法必须是 region 挂在 match 里（引擎 `Match.parse` 才认），
    不能挂外层。
    """
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.model import Game
    from studio.page_games import GamePage

    game = Game(name="t", key="t", width=1280, height=720)
    page = GamePage()
    page.games = [game]
    page.current = game

    # esc + region：region 在 match 里
    entry = page._dismiss_entry("公告", "esc", region=[400, 200, 880, 520])
    assert entry == {"match": {"by": "ocr", "text": "公告",
                               "region": [400, 200, 880, 520]},
                     "press": "esc"}, entry

    # tap（裸 match）+ region
    entry = page._dismiss_entry("公告", "tap", region=[400, 200, 880, 520])
    assert entry == {"by": "ocr", "text": "公告", "region": [400, 200, 880, 520]}

    # key + region
    entry = page._dismiss_entry("公告", "home", region=[1, 2, 3, 4])
    assert entry["match"]["region"] == [1, 2, 3, 4]

    # 不给 region 就一个键都不该多出来（老规则形状不变）
    plain = page._dismiss_entry("公告", "esc")
    assert plain == {"match": {"by": "ocr", "text": "公告"}, "press": "esc"}


def test_dismiss_click_region_editor_and_export(tmp_path, monkeypatch, vmharvest):
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit
    from studio.page_games import GamePage
    from vmharvest.rules import _parse_dismiss

    app = QApplication.instance() or QApplication([])
    ws = demo_workspace()
    game = ws.games[0]
    game.width, game.height = 800, 600
    game.dismiss = [{"by": "ocr", "text": "版本过低", "contains": True}]
    page = GamePage()
    page.current = game

    def choose_button(dialog):
        form = dialog.layout()
        action = dialog.findChild(QComboBox)
        assert action.currentData() == "tap"
        action.setCurrentIndex(action.findData("tap_region"))
        identify, click = [field for field in dialog.findChildren(QLineEdit)
                           if "左,上,右,下" in field.placeholderText()]
        assert form.isRowVisible(click.parentWidget())
        identify.setText("200,200,600,320")
        click.setText("460,380,560,420")
        return QDialog.Accepted

    monkeypatch.setattr(QDialog, "exec", choose_button)
    page._edit_dismiss(0)
    path = tmp_path / "studio.json"
    ws.save(path)
    saved = Workspace().load(path).games[0]
    assert saved.dismiss[0]["tap_region"] == [460, 380, 560, 420]
    assert not [i for i in saved.validate() if i.level == "error" and "弹窗" in i.where]
    for export in (pub.game_to_flow_json, pub.failure_to_json):
        rules = export(saved)["dismiss"]
        assert "tap_region" not in rules[0]
        [(trigger, point)] = _parse_dismiss(rules, "dismiss")
        assert trigger.text == "版本过低" and trigger.region.left == 200
        assert point == (510, 400)
    saved.rescale(400, 300)
    assert saved.dismiss[0]["match"]["region"] == [100, 100, 300, 160]
    assert saved.exported_dismiss()[0]["tap"] == [255, 200]
    for invalid in (None, [1, 2, 1, 3], [-1, 0, 80, 40], [0, 0, 401, 299]):
        saved.dismiss[0]["tap_region"] = invalid
        assert any(i.level == "error" and "点击限定区" in i.message for i in saved.validate())


def test_popup_click_region_in_close_action_dropdown(monkeypatch):
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QPushButton
    from studio import dialogs
    from studio.page_games import GamePage

    app = QApplication.instance() or QApplication([])
    page = GamePage()
    game = Game(name="测试", key="test", width=1280, height=720)
    match = {"by": "ocr", "text": "版本过低", "region": [300, 300, 970, 395]}
    original = {"match": match, "press": "esc"}
    game.dismiss = [{"by": "ocr", "text": "其它"}, original]
    page.current = game
    page._rebuild_dismiss()
    row = page.dis_layout.itemAt(1).widget()
    buttons = {b.text(): b for b in row.findChildren(QPushButton)}
    assert "点击限定区" not in buttons
    rect = [660, 420, 820, 460]
    monkeypatch.setattr(dialogs, "_pick_with_move", lambda *_: rect)

    def choose(dialog):
        form = dialog.layout()
        action = dialog.findChild(QComboBox)
        assert form.labelForField(action).text() == "怎么关掉"
        assert action.currentData() == "esc"
        click = next(field for field in dialog.findChildren(QLineEdit)
                     if "拾取要点击的按钮" in field.placeholderText())
        holder = click.parentWidget()
        assert not form.isRowVisible(holder)
        action.setCurrentText("点击限定区")
        assert form.isRowVisible(holder)
        holder.findChild(QPushButton).click()
        assert click.text() == "660,420,820,460"
        action.setCurrentText("按 ESC 键")
        assert not form.isRowVisible(holder)
        action.setCurrentText("点击限定区")
        return result

    monkeypatch.setattr(QDialog, "exec", choose)
    result = QDialog.Rejected
    buttons["编辑"].click()
    assert game.dismiss[1] is original
    result = QDialog.Accepted
    buttons["编辑"].click()
    assert game.dismiss[0] == {"by": "ocr", "text": "其它"}
    assert game.dismiss[1] == {"match": match, "tap_region": rect}
    assert game.exported_dismiss()[1] == {"match": match, "tap": [740, 440]}


def test_failure_rule_editable() -> None:
    """失败规则要能编辑（和弹窗处理那几行一样）。

    以前这行只有上移/下移/移除——阈值写错（「连续 2 步」想改成 4 步）
    就得整条删掉重加。要能从界面改：when / action / 文字 / 步数 / 张数 /
    秒数 / 轮数。
    """
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.model import FailureRule, FailureSetting, Game
    from studio.page_games import GamePage

    game = Game(name="t", key="t")
    game.failure = FailureSetting(rules=[
        FailureRule(when="text", text="重新连接", action="relaunch", rounds=1),
        FailureRule(when="fail_streak", count=2, action="relaunch", rounds=1),
    ])
    page = GamePage()
    page.games = [game]
    page.current = game
    assert hasattr(page, "_edit_rule"), "失败规则缺编辑入口"

    # 直接改数据再重建，确认行能渲染（真正的编辑走对话框，见手工实测）
    page._rebuild_rules()
    assert len(game.failure.rules) == 2

    # 每条规则的字段各归各位
    rule = game.failure.rules[1]
    rule.count = 4
    data = rule.as_dict()
    assert data["when"] == "fail_streak"
    assert data["count"] == 4
    assert data["action"] == "relaunch"
    assert data["rounds"] == 1
    # 和 when 无关的字段不该被写出去
    assert "text" not in data
    assert "frames" not in data


def test_flow_page_has_both_views() -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.page_flows import FlowPage

    ws = demo_workspace()
    page = FlowPage()
    page.bind(ws.games[0])
    labels = [page.view_tabs.itemText(i) for i in range(page.view_tabs.count())]
    assert labels == ["列表视图", "图视图"], labels

    logger = []
    page.notify.connect(lambda text, kind="": logger.append(text))
    count_before = len(page.current_flow().items)
    page.view_tabs.setCurrentIndex(1)
    page.view_tabs.setCurrentIndex(0)
    # 来回切换不能改动流程数据
    assert len(page.current_flow().items) == count_before


def test_branch_step_roundtrip() -> None:
    """条件分支：拿文字去画面上找，命中/没命中各走一段，两段可嵌套。

    文字来源不写死——可以写 `{{server}}` 这类占位符，由采集端换成
    调度器下发的值。
    """
    step = Step(
        name="区服对不对", action="branch",
        match=Match(by="ocr", text="{{server}}"),
        then_steps=[Step(name="已经在目标区服", action="wait", seconds=1)],
        else_steps=[Step(name="去换区服", action="tap",
                         match=Match(by="ocr", text="换区服"))],
        jump_to="登录", max_loops=2,
    )
    data = step.as_dict()
    assert data["action"] == "branch"
    assert data["match"]["text"] == "{{server}}"
    assert len(data["then"]) == 1 and len(data["else"]) == 1
    assert data["jump_to"] == "登录"
    assert data["max_loops"] == 2

    back = Step.from_dict(data)
    assert back.as_dict() == data, "分支步骤读写不一致"


def test_branch_step_nests() -> None:
    """两段子步骤里还能再套分支（类似流程图）。"""
    inner = Step(name="内层", action="branch", match=Match(by="ocr", text="二级"),
                 then_steps=[Step(name="二级命中", action="wait", seconds=1)])
    outer = Step(name="外层", action="branch", match=Match(by="ocr", text="一级"),
                 else_steps=[inner])
    back = Step.from_dict(outer.as_dict())
    assert back.else_steps[0].action == "branch"
    assert back.else_steps[0].then_steps[0].name == "二级命中"


def test_branch_step_validation() -> None:
    """校验要递归进子步骤，别只查第一层。"""
    issues: list = []
    # 两段都空
    Step(name="空分支", action="branch",
         match=Match(by="ocr", text="x")).validate("x", issues)
    assert any("两段都是空的" in i.message for i in issues), issues

    # 没填要认的文字
    issues = []
    Step(name="没文字", action="branch", match=Match(by="ocr", text=""),
         then_steps=[Step(name="a", action="wait")]).validate("x", issues)
    assert any("要认的文字" in i.message for i in issues), issues

    # 嵌套层里的错误也要报出来
    issues = []
    bad_inner = Step(name="内层", action="branch", match=Match(by="ocr", text=""),
                     then_steps=[Step(name="b", action="wait")])
    Step(name="外层", action="branch", match=Match(by="ocr", text="ok"),
         then_steps=[bad_inner]).validate("外层", issues)
    assert any("命中第 1 步" in i.where for i in issues), \
        [(i.where, i.message) for i in issues]

    # 正常的不报错
    issues = []
    Step(name="好的", action="branch", match=Match(by="ocr", text="{{server}}"),
         then_steps=[Step(name="a", action="wait")],
         else_steps=[Step(name="b", action="wait")]).validate("x", issues)
    assert not [i for i in issues if i.level == "error"], issues


def test_branch_action_is_known() -> None:
    from studio.model import ACTION_LABELS, ACTIONS
    assert "branch" in ACTIONS
    assert "branch" in ACTION_LABELS


def test_publish_page_has_game_picker() -> None:
    """发布页要能指定推哪个游戏，而不是只能推顶部当前那个。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.model import Workspace, demo_workspace
    from studio.page_publish import PublishPage

    ws = demo_workspace()
    page = PublishPage()
    page.bind(ws, ws.games[0])
    assert page.f_push_game.count() == len(ws.games), \
        "发布页的下拉框没把所有游戏列出来"
    # 默认选中传进来的那个
    assert page.game is ws.games[0]
    assert page.f_push_game.currentData() == ws.games[0].id

    # 换一个游戏：只影响这次推送
    if len(ws.games) > 1:
        page.f_push_game.setCurrentIndex(1)
        assert page.game is ws.games[1], "换了下拉但推的还不是这个游戏"


def test_games_page_has_no_advance_editor() -> None:
    """进游戏推进序列的编辑入口去掉了——进游戏由 flow 流程做。

    数据字段仍然保留（老脚本不丢），只是这页不再给入口，
    否则两份配置都想点按钮，先后顺序说不清。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel

    QApplication.instance() or QApplication([])
    from studio.model import Game
    from studio.page_games import GamePage

    game = Game(key="t", name="T")
    page = GamePage()
    page.bind([game])
    texts = [label.text() for label in page.findChildren(QLabel)]
    assert not any("进游戏推进序列" in t for t in texts), \
        "「进游戏推进序列」卡片还在"

    # 但数据字段不能删，导入老脚本时还要能读
    from studio import publish as pub
    game.advance = [Match(by="ocr", text="踏入仙途")]
    assert pub.game_to_flow_json(game)["advance"], "advance 数据被弄丢了"


def test_publish_page_uses_safe_widgets() -> None:
    """发布页那几个关键开关必须是安全控件，否则滚动就会改掉推送配置。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from studio.main_window import MainWindow
    from studio.widgets import SafeComboBox

    w = MainWindow()
    w.show()
    w.goto("publish")
    for _ in range(3):
        app.processEvents()
    pp = w.publish_page
    assert isinstance(pp.ocr_mode, SafeComboBox), "OCR 模式必须防误触"
    assert isinstance(pp.input_mode, SafeComboBox), "操作模式必须防误触"

    # 新建目标对话框里的「目标类型」也不能被滚轮改掉
    from studio.page_publish import TargetDialog
    from studio.model import Target

    dialog = TargetDialog(Target(name="x", kind="desktop"))
    assert isinstance(dialog.f_kind, SafeComboBox), "目标类型必须防误触"
    dialog.deleteLater()
    w.close()
    app.processEvents()


def test_game_cards_show_text_and_flow_counts_with_or_without_scrollbar() -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLabel, QScrollArea
    from studio.page_games import GameCard, GamePage

    app = QApplication.instance() or QApplication([])
    games = [Game(key="short", name="短名称", package="Game.exe"),
             Game(key="long", name="长游戏名" * 8, package="com.example." + "x" * 120)]
    games[-1].flows = [Flow(key=f"flow_{i}", label=str(i)) for i in range(12)]
    page = GamePage()
    page.resize(1190, 800)
    page.bind(games)
    page.show()
    scroll = next(s for s in page.findChildren(QScrollArea) if s.widget() is page.list_host)
    extra = [Game(key=f"extra_{i}", name=f"游戏 {i}") for i in range(12)]
    for items, needs_scroll in ((games, False), (extra + games, True), (games, False)):
        page.bind(items)
        app.processEvents()
        assert scroll.verticalScrollBar().isVisible() == needs_scroll
        assert scroll.horizontalScrollBar().maximum() == 0
        last = page.list_layout.itemAt(len(items) - 1).widget()
        assert isinstance(last, GameCard)
        scroll.ensureWidgetVisible(last)
        app.processEvents()
        viewport = scroll.viewport()
        assert viewport.rect().contains(QRect(last.mapTo(viewport, QPoint()), last.size()))
        labels = {label.text(): label for label in last.findChildren(QLabel)}
        count = labels["12 流程"]
        assert count.width() >= count.fontMetrics().horizontalAdvance(count.text())
        for text in (last.game.name, f"{last.game.package} · {last.game.width}×{last.game.height}"):
            label = labels[text]
            required = label.fontMetrics().boundingRect(
                QRect(0, 0, label.width(), 0), Qt.TextWordWrap | Qt.TextWrapAnywhere, text)
            assert label.height() >= required.height()
        QTest.mouseClick(last, Qt.LeftButton, pos=last.rect().center())
        assert page.current is games[-1]
    page.close()
    page.deleteLater()


def test_target_rows_fill_their_container_on_first_show_and_resize() -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from studio.model import Target, Workspace
    from studio.page_publish import PublishPage

    app = QApplication.instance() or QApplication([])
    ws = Workspace()
    ws.targets = [Target(kind="emulator", name=f"目标 {i}", window_title="很长的窗口名" * 30)
                  for i in range(8)]
    page = PublishPage()
    page.bind(ws, None)
    page.resize(1220, 750)
    page.show()
    for width in (1220, 1000, 1280):
        page.resize(width, 750)
        app.processEvents()
        cards = page._target_cards
        assert all(c.width() == page.target_host.width() for c in cards)
        assert all(a.geometry().bottom() < b.y() for a, b in zip(cards, cards[1:]))
        assert cards[-1].geometry().bottom() < page.target_host.height()
    page.close()
    page.deleteLater()


def test_overview_environment_card_keeps_its_height_with_many_flows(monkeypatch) -> None:
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from studio.page_overview import OverviewPage

    app = QApplication.instance() or QApplication([])
    ws = demo_workspace()
    game = ws.games[0]
    game.flows = [Flow(key=f"flow_{i}", label=f"流程 {i}") for i in range(11)]
    page = OverviewPage()
    monkeypatch.setattr(page, "probe_env", lambda: None)
    page.bind(ws, game)
    page.resize(1200, 750)
    page.show()
    app.processEvents()
    env = page.env_rows["adb"].parentWidget()
    flows = page.flows_host.parentWidget()
    assert env.y() == flows.y()
    assert env.height() == env.sizeHint().height() < flows.height()
    page.close()
    page.deleteLater()


def test_preview_names_match_engine_for_every_flow() -> None:
    """studio 的展开预览必须和引擎逐条一致——名字也要一致。

    名字对不上曾导致：界面显示「点「背包」」，实际跑的是「点击短信登录」，
    看起来像推错了流程。三条规则容易漏：
    1. overrides.text 会把步骤名整个重写成「点「X」」；
    2. 流程项 label 在那之后再覆盖（单步换名、多步加前缀）；
    3. use 前置传的 label 是「<label>-前置」。
    """
    pytest.importorskip("vmharvest.flows")
    from vmharvest.flows import FlowBook

    for ws_game in (demo_workspace().games[0],):
        game = ws_game
        for flow in game.flows:
            game.active_flow = flow.key
            book = FlowBook.parse(pub.game_to_flow_json(game))
            engine = [s.name for s in book.flows[flow.key].expand(book.library)]
            mine = [s.name for s in game.expanded_steps()]
            assert engine == mine, f"{flow.key}：引擎 {engine[:3]} vs studio {mine[:3]}"


def test_logout_flow_is_independently_runnable() -> None:
    """下线要能单独跑（agent 失败时单独调用），同时 full 末尾也要带上它。"""
    pytest.importorskip("vmharvest.flows")
    from vmharvest.flows import FlowBook

    game = demo_workspace().games[0]
    game.blocks.append(Block(key="do_logout", label="退出", steps=[
        Step(name="点退出", action="tap", match=Match(by="ocr", text="退出登录"))]))
    game.fragments["logout"] = ["do_logout"]
    game.flows.append(Flow(key="logout", label="下线", items=[
        {"kind": "fragment", "block": "@logout", "id": "lo1"}]))
    game.flows[0].items.append({"kind": "fragment", "block": "@logout", "id": "lo2"})

    for key in ("logout", game.flows[0].key):
        game.active_flow = key
        book = FlowBook.parse(pub.game_to_flow_json(game))
        steps = book.flows[key].expand(book.library)
        if key == "logout":
            assert [s.name for s in steps] == ["点退出"]
        else:
            # full 末尾必须是下线
            assert steps[-1].name == "点退出"


# ---------------------------------------------------------------------------
# 区域拾取器：坐标必须是「游戏客户区相对坐标」，不是屏幕坐标
# ---------------------------------------------------------------------------
def _capture(shot_w, shot_h, game_w, game_h):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.picker import Capture

    return Capture(image=None, origin=QPoint(0, 0),
                   shot_width=shot_w, shot_height=shot_h,
                   game_width=game_w, game_height=game_h)


def test_picker_maps_one_to_one_when_sizes_match() -> None:
    """截图尺寸 == 游戏分辨率时，拖框范围原样输出。"""
    from PySide6.QtCore import QRect

    cap = _capture(1370, 771, 1370, 771)
    assert cap.to_game(QRect(100, 200, 300, 150)) == [100, 200, 400, 350]
    assert cap.to_game(QRect(0, 0, 1370, 771)) == [0, 0, 1370, 771]


def test_picker_scales_when_screenshot_is_double() -> None:
    """高分屏 2x 缩放时，截图是 2740 宽，要折半回游戏坐标。"""
    from PySide6.QtCore import QRect

    cap = _capture(2740, 1542, 1370, 771)
    assert cap.to_game(QRect(200, 400, 600, 300)) == [100, 200, 400, 350]


def test_picker_clamps_inside_game_area() -> None:
    """拖出画面外的部分要被夹住，并且保证 left<right、top<bottom。"""
    from PySide6.QtCore import QRect

    cap = _capture(1370, 771, 1370, 771)
    left, top, right, bottom = cap.to_game(QRect(1300, 700, 300, 300))
    assert 0 <= left < right <= 1370
    assert 0 <= top < bottom <= 771


def test_picker_region_is_valid_for_engine() -> None:
    """拾取出来的区域必须能通过 studio 的校验（引擎会因非法区域报错）。"""
    from PySide6.QtCore import QRect

    cap = _capture(1370, 771, 1370, 771)
    region = cap.to_game(QRect(500, 300, 200, 120))
    issues: list = []
    Match(by="ocr", text="x", region=region).validate("t", issues)
    assert not [i for i in issues if i.level == "error"], issues


def test_find_game_window_returns_zero_for_unknown_title() -> None:
    """找不到窗口时返回 0，调用方据此退回截全屏。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.picker import find_game_window

    assert find_game_window("绝对不存在的窗口标题zzz") == 0


def test_picker_mismatch_is_reported_not_hidden() -> None:
    """客户区尺寸不固定：和脚本声明不一致时必须明说，不能默默换算。

    换算本身是**按实际截到的尺寸**做的（窗口被缩放过也能算对），
    但要提醒用户「窗口和脚本声明的分辨率不一样」。
    """
    same = _capture(1370, 771, 1370, 771)
    assert same.matches_declared_resolution
    assert "⚠" not in same.describe_mismatch()
    assert "1370×771" in same.describe_mismatch()

    # 窗口被拖成 1600×900，脚本仍按 1370×771 写
    resized = _capture(1600, 900, 1370, 771)
    assert not resized.matches_declared_resolution
    hint = resized.describe_mismatch()
    assert "⚠" in hint
    assert "1600×900" in hint and "1370×771" in hint

    # 反过来：脚本写的分辨率大于窗口
    smaller = _capture(1024, 576, 1370, 771)
    assert not smaller.matches_declared_resolution
    assert "1024×576" in smaller.describe_mismatch()


def test_picker_scales_by_actual_window_size() -> None:
    """窗口被缩放后拖框，换算按实际客户区尺寸走，结果仍落在声明分辨率内。"""
    from PySide6.QtCore import QRect

    # 客户区 1600×900，脚本声明 1370×771：拖左半屏
    cap = _capture(1600, 900, 1370, 771)
    region = cap.to_game(QRect(0, 0, 800, 450))
    assert region == [0, 0, 685, 386], region
    assert region[2] <= 1370 and region[3] <= 771

    # 整屏拖满 = 整幅游戏画面
    assert cap.to_game(QRect(0, 0, 1600, 900)) == [0, 0, 1370, 771]

    # 缩得很小的窗口也一样：1024×576 → 1370×771
    tiny = _capture(1024, 576, 1370, 771)
    assert tiny.to_game(QRect(0, 0, 1024, 576)) == [0, 0, 1370, 771]


def test_region_picker_hint_shows_window_size() -> None:
    """拾取器顶部的提示条要写出这次的实际窗口尺寸和是否一致。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.picker import RegionPicker

    picker = RegionPicker(_capture(1600, 900, 1370, 771))
    text = picker.hint.text()
    assert "1600×900" in text and "1370×771" in text
    assert "⚠" in text
    picker.deleteLater()


def test_game_rescale_scales_every_coordinate_site() -> None:
    """改分辨率时，``flow.json`` 里出现的**每一处**坐标都要跟着按比例变。

    游戏画面是等比拉伸铺满窗口的，所以 x' = x × 新宽/旧宽 就是精确值。
    漏掉任何一处（比如弹窗规则的限定区域、流程项的位移）都会让引擎报
    「坐标超出 WxH」把整份脚本拒掉，所以这里逐个位置盯住。
    """
    from studio.model import Block, Flow, Game, KeyBinding, Match, Step

    game = Game(key="g", width=1000, height=500)
    game.coord_keys["bag"] = [500, 250]
    game.keys.append(KeyBinding(action="bag", kind="coords", x=900, y=400))
    game.keys.append(KeyBinding(action="kb", kind="key", x=111, y=222))

    step = Step(action="tap", match=Match(by="coords", x=100, y=50,
                                          region=[100, 50, 300, 150]))
    block = Block(key="pick", steps=[step])
    game.blocks.append(block)
    game.dismiss.append({"text": "广告", "match": {"by": "ocr", "text": "广告",
                                                   "region": [0, 0, 500, 250]}})
    flow = Flow(key="main")
    game.flows.append(flow)
    flow.items.append({"block": block.key,
                       "overrides": {"region": [10, 10, 110, 110],
                                     "offset": [-100, -50]}})
    game.launch.window_size = (1000, 500)

    changed = game.rescale(2000, 1000)   # 整两倍
    assert changed > 0
    assert (game.width, game.height) == (2000, 1000)

    assert game.coord_keys["bag"] == [1000, 500]
    coords = {k.action: (k.x, k.y) for k in game.keys}
    assert coords["bag"] == (1800, 800)
    assert coords["kb"] == (111, 222), "键盘键的兜底坐标不是坐标型，不该动"
    assert (step.match.x, step.match.y) == (200, 100)
    assert step.match.region == [200, 100, 600, 300]
    assert game.dismiss[0]["match"]["region"] == [0, 0, 1000, 500]
    ovr = flow.items[-1]["overrides"]
    assert ovr["region"] == [20, 20, 220, 220]
    assert ovr["offset"] == [-200, -100], "位移量只缩放，不能夹到画面边界"
    assert game.launch.window_size == (2000, 1000)

    # 再调一次同分辨率：什么也不做
    assert game.rescale(2000, 1000) == 0
    assert game.coord_keys["bag"] == [1000, 500]


def test_game_rescale_clamps_out_of_screen() -> None:
    """缩放到更小的分辨率时，超出画面的坐标夹到边上，区域不许翻转。"""
    from studio.model import Block, Game, Match, Step

    game = Game(key="g", width=1000, height=500)
    game.coord_keys["far"] = [999, 499]
    step = Step(action="tap", match=Match(by="coords", x=999, y=499,
                                          region=[990, 490, 1000, 500]))
    game.blocks.append(Block(key="b", steps=[step]))
    game.dismiss.append({"text": "x", "match": {"by": "ocr", "text": "x",
                                                "region": [900, 400, 1000, 500]}})

    game.rescale(100, 50)
    assert game.coord_keys["far"] == [99, 49]
    assert (step.match.x, step.match.y) == (99, 49)
    left, top, right, bottom = step.match.region
    assert left < right and top < bottom, "区域不能因缩放翻转"
    assert right <= 100 and bottom <= 50
    d = game.dismiss[0]["match"]["region"]
    assert d[0] < d[2] and d[1] < d[3]
    assert d[2] <= 100 and d[3] <= 50


def test_region_picker_paints_without_touching_children() -> None:
    """``paintEvent`` 里绝不能动子控件，也不能拿 None 的图去画。

    原来 ``hint.move()`` 写在 ``paintEvent`` 里：重绘 → SetWindowPos →
    再重绘，在 Windows 上会以 ``qwindows.dll / 0xc000041d`` 崩掉。
    这里守住两条：paintEvent 不改几何；没有截图时也能安全重绘。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.picker import Capture, RegionPicker

    # 拖出图外的框曾经会读到图外内存
    image = QImage(1600, 900, QImage.Format_RGB32)
    image.fill(QColor("#203040"))
    picker = RegionPicker(Capture(image=image, origin=QPoint(0, 0),
                                  shot_width=1600, shot_height=900,
                                  game_width=1370, game_height=771))
    picker.resize(1600, 900)
    before = picker.hint.geometry()
    for start, end in [((10, 10), (200, 200)),
                       ((-300, -300), (1900, 1200)),   # 拖出画面
                       ((0, 0), (0, 0))]:
        picker._start = QPoint(*start)
        picker._current = QPoint(*end)
        picker.repaint()
    assert picker.hint.geometry() == before, "paintEvent 不应移动提示条"
    picker.deleteLater()

    # 没有截图（抓图失败）时也不能崩
    bare = RegionPicker(Capture(image=None, origin=QPoint(0, 0),
                                shot_width=800, shot_height=600,
                                game_width=1370, game_height=771))
    bare.resize(800, 600)
    bare._start = QPoint(10, 10)
    bare._current = QPoint(200, 200)
    bare.repaint()
    bare.deleteLater()


def test_pick_region_restores_parent_and_survives_parent_death() -> None:
    """拾取期间主窗口被销毁时，pick_region 必须正常返回而不是崩溃。

    这是实测崩溃路径：``hide()`` 掉的主窗口如果被关掉，旧代码里
    picker 还挂着它当 parent，Qt 一销毁父对象就会连带删掉对话框，
    随后在事件回调里访问已释放的对象 → ``qwindows.dll / 0xc000041d``。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, QTimer
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication, QWidget

    QApplication.instance() or QApplication([])
    import studio.picker as picker_mod

    def fake_grab(width, height, title=""):
        image = QImage(1600, 900, QImage.Format_RGB32)
        image.fill(QColor("#203040"))
        return picker_mod.Capture(image=image, origin=QPoint(0, 0),
                                  shot_width=1600, shot_height=900,
                                  game_width=width, game_height=height)

    original_grab = picker_mod.grab_screen
    original_exec = picker_mod.RegionPicker.exec
    picker_mod.grab_screen = fake_grab
    try:
        # 场景 A：用户按 Esc 取消，主窗口要回来
        host = QWidget()
        host.show()
        QApplication.processEvents()
        picker_mod.RegionPicker.exec = lambda self: (self.reject(), 0)[1]
        assert picker_mod.pick_region(1370, 771, hide_widget=host,
                                      delay_ms=1) is None
        assert host.isVisible(), "取消后主窗口必须恢复可见"

        # 场景 B：主窗口在拾取过程中被销毁
        doomed = QWidget()
        doomed.show()
        QApplication.processEvents()

        def exec_with_dead_parent(self):
            QTimer.singleShot(10, doomed.deleteLater)
            QTimer.singleShot(60, self.reject)
            return original_exec(self)

        picker_mod.RegionPicker.exec = exec_with_dead_parent
        assert picker_mod.pick_region(1370, 771, hide_widget=doomed,
                                      delay_ms=1) is None
        QApplication.processEvents()
    finally:
        picker_mod.grab_screen = original_grab
        picker_mod.RegionPicker.exec = original_exec


def test_region_picker_has_no_parent_so_it_outlives_main_window() -> None:
    """pick_region 创建的对话框不能挂到主窗口名下（会陪葬）。"""
    import inspect

    pytest.importorskip("PySide6")
    from studio import picker as picker_mod

    source = inspect.getsource(picker_mod.pick_region)
    # 只关心 parent 参数是不是 None；后面可能还有 point_mode 之类的关键字参数
    assert re.search(r"RegionPicker\(\s*capture\s*,\s*None\b", source), \
        "picker 必须以 parent=None 创建，否则主窗口销毁时会连带崩"


def test_region_picker_covers_game_client_area_not_whole_screen() -> None:
    """拾取器只盖游戏客户区，不能 showFullScreen 铺满整屏。

    铺满整屏时用户分不清"正在框选"还是"软件卡死了"（实际就这么被误报过），
    而且平白多占一个屏幕的后缓冲。
    """
    import inspect

    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio import picker as picker_mod

    # 只检查真正被调用的语句，注释里解释「不要这么做」不算
    import re

    source = inspect.getsource(picker_mod.pick_region)
    code_only = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
    assert not re.search(r"\.showFullScreen\s*\(", code_only), \
        "pick_region 不能 showFullScreen()，会铺满整屏"

    image = QImage(1370, 771, QImage.Format_RGB32)
    image.fill(QColor("#203040"))
    capture = picker_mod.Capture(image=image, origin=QPoint(2658, 388),
                                 shot_width=1370, shot_height=771,
                                 game_width=1370, game_height=771)
    dialog = picker_mod.RegionPicker(capture)
    dialog.show()
    QApplication.processEvents()
    assert not dialog.isFullScreen()
    assert dialog.geometry().width() == 1370
    assert dialog.geometry().height() == 771
    # 必须有可点的取消出口，不能只靠 Esc
    assert dialog.btn_cancel.isVisible()
    assert dialog.btn_cancel.rect().right() <= dialog.width()
    dialog.deleteLater()


def test_region_picker_close_counts_as_cancel() -> None:
    """点 × 关掉拾取器要等价于取消，否则调用方会一直等下去。"""
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.picker import Capture, RegionPicker

    image = QImage(800, 600, QImage.Format_RGB32)
    image.fill(QColor("#203040"))
    dialog = RegionPicker(Capture(image=image, origin=QPoint(0, 0),
                                  shot_width=800, shot_height=600,
                                  game_width=800, game_height=600))
    dialog.show()
    QApplication.processEvents()
    dialog.close()
    assert dialog.result() == 0, "关闭应当被当成取消（Rejected）"
    dialog.deleteLater()


def test_capture_does_not_freeze_main_thread() -> None:
    """截图卡住时主线程必须能脱身（独占全屏游戏会让 grabWindow 长时间不返回）。

    曾经抓图在主线程同步执行：主线程一被堵住，Qt 定时器也没机会跑，
    兜底超时形同虚设——界面就此冻死。现在改成工作线程 + 超时。
    """
    import time

    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    import studio.picker as picker_mod

    original = picker_mod.grab_screen
    original_bytes = picker_mod.grab_client_bytes
    original_rect = picker_mod.window_client_rect
    original_find = picker_mod.find_game_window
    try:
        # 模拟 grabWindow 卡死 30 秒
        def hang(hwnd):
            time.sleep(30)
            return None

        picker_mod.grab_client_bytes = hang
        picker_mod.find_game_window = lambda *_a, **_k: 12345   # 假装找到了窗口
        started = time.monotonic()
        capture = picker_mod._capture_blocking(
            1370, 771, "x", delay_ms=0, timeout_ms=800)
        elapsed = time.monotonic() - started
        assert capture is None
        assert elapsed < 8, f"截图卡住时主线程被冻结了 {elapsed:.1f}s"

        # 正常路径仍要拿到图
        def fast(hwnd):
            return (b"\x20\x30\x40\xff" * (64 * 32), 64, 32)

        picker_mod.grab_client_bytes = fast
        picker_mod.window_client_rect = lambda hwnd: (0, 0, 64, 32)
        capture = picker_mod._capture_blocking(
            1370, 771, "x", delay_ms=0, timeout_ms=3000)
        assert capture is not None
        assert (capture.shot_width, capture.shot_height) == (64, 32)
        assert capture.image.width() == 64
    finally:
        picker_mod.grab_screen = original
        picker_mod.grab_client_bytes = original_bytes
        picker_mod.window_client_rect = original_rect
        picker_mod.find_game_window = original_find


def test_pick_region_restores_enabled_state() -> None:
    """拾取结束后主窗口必须回到可用状态。

    真实故障：拾取完回来，界面看着正常但点哪都没反应——Windows 上主窗口的
    ``enabled`` 停在 0（被模态链路留在 disabled），进程本身活得好好的。
    这里模拟"拾取期间主窗口被 disable 了"，验证 finally 会把它修回来。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QPoint, QTimer
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QApplication, QWidget

    QApplication.instance() or QApplication([])
    import studio.picker as picker_mod

    def fake_grab(hwnd):
        return (b"\x20\x30\x40\xff" * (64 * 32), 64, 32)

    original_bytes = picker_mod.grab_client_bytes
    original_find = picker_mod.find_game_window
    original_rect = picker_mod.window_client_rect
    original_exec = picker_mod.RegionPicker.exec
    try:
        picker_mod.grab_client_bytes = fake_grab
        picker_mod.find_game_window = (
            lambda title="", allow_launcher=False, expected_size=None: 12345)
        picker_mod.window_client_rect = lambda hwnd: (0, 0, 64, 32)

        host = QWidget()
        host.show()
        QApplication.processEvents()
        assert host.isEnabled()

        def exec_and_disable(self):
            # 模拟真实现象：拾取期间主窗口被弄成 disabled
            host.setEnabled(False)
            QTimer.singleShot(30, self.reject)
            return original_exec(self)

        picker_mod.RegionPicker.exec = exec_and_disable
        picker_mod.pick_region(64, 32, hide_widget=host, window_title="x", delay_ms=0)
        QApplication.processEvents()
        assert host.isEnabled(), "拾取结束后主窗口必须恢复可用，否则界面点不动"
    finally:
        picker_mod.grab_client_bytes = original_bytes
        picker_mod.find_game_window = original_find
        picker_mod.window_client_rect = original_rect
        picker_mod.RegionPicker.exec = original_exec


def test_alive_detects_destroyed_widget() -> None:
    """``_alive`` 必须能识别已销毁的 Qt 对象。

    崩溃教训：曾经在拾取结束后遍历**拾取前抓到的父链快照**去调
    ``setEnabled()``。那些窗口若已被销毁，Qt 底层拿到的是 NULL 的 this，
    在 qwindows.dll+0x5c135 访问冲突，整个进程消失。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QWidget

    QApplication.instance() or QApplication([])
    from studio.picker import _alive

    widget = QWidget()
    assert _alive(widget) is True

    import shiboken6

    shiboken6.delete(widget)
    assert _alive(widget) is False, "已销毁的对象必须被判为不存活"
    assert _alive(None) is False


# ---------------------------------------------------------------------------
# 界面重复重建不能泄漏（实测泄漏 5MB/次，编辑几十次后界面卡死）
# ---------------------------------------------------------------------------
def test_rebuild_does_not_leak_widgets() -> None:
    """反复重建流程画布，控件总数必须稳定。

    曾经的写法是 ``card.setParent(None); card.deleteLater()``：摘父之后卡片
    变成顶层窗口，Qt 回收不掉，每重建一次泄漏 38 张卡片（约 5MB），编辑
    几十次就吃满 1GB，界面随之卡死。这里守住「控件总数不随重建次数增长」。

    注意：必须在**真实事件循环**里跑。``processEvents()`` 默认不处理
    DeferredDelete，直接用它会让本测试误报。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio.flowcanvas import FlowCanvas
    from studio.model import demo_workspace

    game = demo_workspace().games[0]
    canvas = FlowCanvas()
    canvas.bind(game, game.flows[0])

    def spin(ms: int = 30) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    spin()
    baseline = len(QApplication.allWidgets())
    tops_baseline = len(QApplication.topLevelWidgets())

    for _ in range(8):
        canvas.bind(game, game.flows[0])
        spin()

    after = len(QApplication.allWidgets())
    tops_after = len(QApplication.topLevelWidgets())
    assert after <= baseline, f"重建后控件数从 {baseline} 涨到 {after}，说明没回收"
    assert tops_after <= tops_baseline, \
        f"重建产生了游离顶层窗口：{tops_baseline} → {tops_after}"
    canvas.deleteLater()


def test_read_png_region_text_crops_and_ocrs() -> None:
    """框选识别传的是 PNG，必须用 read_png_region_text。

    真实故障：把 PNG 塞进 read_region_text（它要 BGRA 原始像素）时，
    ``crop_image_bytes`` 发现长度不够直接返回 b""，于是不管框哪都"没读到字"，
    看起来像 OCR 坏了——其实 OCR 一点问题没有。
    """
    pytest.importorskip("PIL")
    from PIL import Image, ImageDraw

    from studio.ocr_probe import read_png_region_text, read_region_text

    # 造一张图，右上角画点东西当"文字区"
    image = Image.new("RGB", (200, 100), (20, 20, 24))
    ImageDraw.Draw(image).rectangle([120, 20, 180, 60], fill=(240, 240, 240))
    buffer = __import__("io").BytesIO()
    image.save(buffer, "PNG")
    png = buffer.getvalue()

    class _Block:
        text = "1号客户端"
        left, top, right, bottom = 0, 0, 10, 10
        score = 0.99

    class FakeOcr:
        def __init__(self):
            self.got = []

        def recognize(self, data, width=0, height=0):
            self.got.append((len(data), width, height))
            return [_Block()]

    ocr = FakeOcr()
    got = read_png_region_text(png, [100, 10, 190, 70], ocr=ocr)
    assert got, "PNG 路径裁完应该交给 OCR"
    # 交给 OCR 的必须是**裁过**的图，不是原图
    assert ocr.got and ocr.got[0][0] < len(png), ocr.got

    # 空 PNG -> 空串，不抛
    assert read_png_region_text(b"", [0, 0, 10, 10], ocr=ocr) == ""
    # 把 PNG 当原始像素喂给 read_region_text 会拿不到图（这正是当初的 bug）
    assert read_region_text(png, 200, 100, [100, 10, 190, 70], ocr=ocr) == ""


def test_ocr_pick_uses_snapshot_image() -> None:
    """框选识别必须用拾取器带回来的那张图，不能事后再截一次。"""
    import inspect

    from studio import dialogs, picker

    assert hasattr(picker, "pick_region_with_image"), \
        "少了 pick_region_with_image，框选识别只能事后重截（会截到没刷新的画面）"
    snapshot = inspect.signature(picker.pick_region_with_image)
    assert "allow_launcher" in snapshot.parameters

    source = inspect.getsource(dialogs._ocr_region_text)
    assert "pick_region_with_image" in source, "没用快照，又回去重截图了"
    assert "read_png_region_text" in source, \
        "PNG 必须走 read_png_region_text，塞给 read_region_text 会永远读不到"


def test_region_shot_is_capture_coordinates() -> None:
    """拾取器要能给出「框在截图上」的坐标，不能只有换算后的游戏坐标。

    脚本写 1370×771、窗口实际 1920×1080 时，游戏坐标拿去裁截图会裁到别处。
    """
    from studio import picker

    region_picker_cls = picker.RegionPicker
    assert hasattr(region_picker_cls, "region_shot"), \
        "RegionPicker 少了 region_shot()"


def test_region_to_shot_undoes_resolution_scaling() -> None:
    """框选返回的是**游戏坐标**，拿去裁**原始截图**之前必须反换算。

    真实故障：脚本写 1370×771，启动器窗口实际 1920×1080。用户在截图上框住
    「1号客户端」（约 y=861），拾取器按比例换算出游戏坐标 y≈615，再拿 615
    去 1080 高的截图里裁 —— 裁到的是画面中间那块空白，一个字都读不出来。
    """
    from studio.dialogs import _region_to_shot
    from studio.model import Game

    game = Game(key="g", name="G", width=1370, height=771)
    shot_w, shot_h = 1920, 1080

    # 游戏坐标 -> 截图坐标，要能还原成原来的框
    shot_box = [1385, 855, 1545, 905]
    sx, sy = game.width / shot_w, game.height / shot_h
    game_box = [round(shot_box[0] * sx), round(shot_box[1] * sy),
                round(shot_box[2] * sx), round(shot_box[3] * sy)]
    assert game_box == [988, 610, 1102, 646], game_box

    back = _region_to_shot(game_box, game, shot_w, shot_h)
    assert back == [1385, 854, 1544, 905], back
    # 还原后的框必须落在用户框的那块附近（±2px）
    for got, want in zip(back, shot_box):
        assert abs(got - want) <= 2, (back, shot_box)

    # 尺寸一致时不换算，原样返回
    same = [10, 20, 30, 40]
    assert _region_to_shot(same, game, 1370, 771) == same

    # 结果必须夹在画面内且非空
    wild = _region_to_shot([9999, 9999, 9999, 9999], game, shot_w, shot_h)
    assert 0 <= wild[0] < wild[2] <= shot_w
    assert 0 <= wild[1] < wild[3] <= shot_h


def test_find_game_window_can_include_launcher() -> None:
    """框选识别必须能截到启动器窗口。

    ``find_game_window`` 默认把标题带「启动器 / launcher」的窗口排除掉，
    这对采集游戏画面是对的。但用户点「框选识别」时游戏通常还没启动，
    他要框的正是启动器上的「开始游戏」——这时必须放宽。

    这里不依赖真实窗口：直接检查函数签名和"排除词"这段逻辑的两种取值。
    """
    import inspect

    from studio import picker

    signature = inspect.signature(picker.find_game_window)
    assert "allow_launcher" in signature.parameters, \
        "find_game_window 少了 allow_launcher，框选识别会截不到启动器"
    assert signature.parameters["allow_launcher"].default is False, \
        "默认必须仍是排除启动器，否则采集时会截错窗口"

    # 截屏路径也要把这个开关透传下去
    assert "allow_launcher" in inspect.signature(picker._capture_blocking).parameters
    assert "allow_launcher" in inspect.signature(picker.pick_region).parameters


def test_ocr_pick_reports_missing_window() -> None:
    """游戏和启动器都没开时，要明确说"窗口没找到"，不能糊成"框歪了"。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from studio import dialogs
    from studio.model import Game

    game = Game(key="nope", name="肯定是找不到的游戏名XYZ")

    called = []
    import studio.picker as picker_mod
    original = picker_mod.find_game_window
    try:
        picker_mod.find_game_window = lambda *a, **k: called.append(k) or 0
        text, why = dialogs._ocr_region_text(game)
    finally:
        picker_mod.find_game_window = original     # 一定恢复，否则会污染后面的测试

    assert text == ""
    assert "没找到" in why and "启动器" in why, why
    # 一定要用 allow_launcher=True 去找
    assert called and called[0].get("allow_launcher") is True, called


def test_ocr_pick_handler_imports_resolve() -> None:
    """「框选识别」按钮的回调必须真的能跑起来。

    这些 import 写在回调**函数内部**（延迟导入），模块级 import 检查和
    "能建出界面"都查不到——只有真点一下按钮才会炸。这里直接调用回调，
    把它点一遍，确保里面的名字都解析得到。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLineEdit

    QApplication.instance() or QApplication([])
    from studio import page_games
    from studio.model import Game

    game = Game(key="t", name="T")
    line = QLineEdit()

    class _Page:
        # _ocr_text_cell 只用这两样
        def __init__(self):
            self.current = game

        def window(self):
            return self

    holder = None
    row = page_games._ocr_text_cell(_Page(), line)
    for index in range(row.count()):
        widget = row.itemAt(index).widget()
        if widget is not None and getattr(widget, "text", lambda: "")() == "框选识别":
            holder = widget
    assert holder is not None, "没找到框选识别按钮"

    # 别真的去截图：把拾取函数换掉，但**保留回调内部的所有 import**，
    # 那样导入错名字依然会炸。
    calls = []
    import studio.dialogs as dialogs_mod
    original = dialogs_mod._ocr_region_text
    dialogs_mod._ocr_region_text = lambda *a, **k: calls.append(1) or ("读出来的字", "")
    try:
        holder.click()
    finally:
        dialogs_mod._ocr_region_text = original
    assert calls, "点击没走到拾取逻辑"
    assert line.text() == "读出来的字", line.text()


def test_read_region_text_joins_without_separators() -> None:
    """框选识别读出来的字要能直接当 match.text 用。

    引擎的 text 是**包含匹配**，所以拼行时不能插空格/换行——
    否则「今天不再提示」变成「今天 不再 提示」就永远匹配不上。
    """

    class Block:
        def __init__(self, text, left, top, right, bottom):
            self.text, self.left, self.top = text, left, top
            self.right, self.bottom = right, bottom

    class FakeOcr:
        def __init__(self, blocks):
            self.blocks = blocks

        def recognize(self, png, width=0, height=0):
            return list(self.blocks)

    from studio.ocr_probe import read_region_text

    frame = b"\x00" * (100 * 100 * 4)
    one_line = FakeOcr([Block("今天", 10, 100, 60, 130),
                        Block("不再", 65, 101, 115, 131),
                        Block("提示", 120, 99, 170, 129)])
    got = read_region_text(frame, 100, 100, None, ocr=one_line)
    assert got == "今天不再提示", got

    two_lines = FakeOcr([Block("连接失败", 10, 50, 200, 80),
                         Block("请重新登录", 10, 120, 220, 150)])
    got = read_region_text(frame, 100, 100, None, ocr=two_lines)
    assert got == "连接失败请重新登录", got
    assert "\n" not in got and " " not in got

    # OCR 挂了 / 没结果 -> 空串，不能抛
    class Boom:
        def recognize(self, *a, **k):
            raise RuntimeError("down")

    assert read_region_text(frame, 100, 100, None, ocr=Boom()) == ""
    assert read_region_text(frame, 100, 100, None, ocr=FakeOcr([])) == ""


def test_crop_rejects_truncated_frame() -> None:
    """截屏偶尔拿回半帧（窗口刚变大小），不能让 PIL 抛异常打崩界面。"""
    from studio.ocr_probe import crop_image_bytes

    png, dx, dy = crop_image_bytes(b"\x00" * 10, 100, 100, None)
    assert png == b"" and (dx, dy) == (0, 0)


def test_mini_buttons_fit_their_glyph() -> None:
    """↑/↓ 这种小的方按钮，文字必须塞得进去。

    真实故障：排序按钮用了 ↑/↓ 符号 + setFixedSize(26,26)，结果
    ① 这两个字形在某些字体下渲染成空框，看不出是什么按钮；
    ② 按钮又窄又贴着「＋ 添加」，用户点哪个都在增加。
    现在改成文字「上移」「下移」并给足宽度。
    """
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QPushButton

    QApplication.instance() or QApplication([])

    from studio.model import Game, LaunchSetting
    from studio.page_games import GamePage

    game = Game(key="t", name="T")
    game.launch = LaunchSetting(slots=["A", "B", "C"])
    page = GamePage()
    page.bind([game])

    texts = [b.text() for b in page.findChildren(QPushButton)]
    # 不能再有裸符号按钮
    assert "↑" not in texts and "↓" not in texts, texts
    # 排序按钮必须是看得懂的文字，而且给足宽度
    moves = [b for b in page.findChildren(QPushButton) if b.text() in ("上移", "下移")]
    assert moves, "没找到上移/下移按钮"
    for button in moves:
        assert button.width() >= 40, f"{button.text()} 只有 {button.width()}px，会被挤成空框"

    # 点了要真的换位置，不能变成"增加"
    before = list(game.launch.slots)
    downs = [b for b in moves if b.text() == "下移"]
    page._move_slot(0, 1)
    assert game.launch.slots == ["B", "A", "C"], game.launch.slots
    assert len(game.launch.slots) == len(before), "上移/下移不能改变条数"


def test_clear_layout_keeps_widgets_parented() -> None:
    """clear_layout 不能把控件摘成游离顶层窗口。"""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

    QApplication.instance() or QApplication([])
    from studio.widgets import clear_layout

    host = QWidget()
    layout = QVBoxLayout(host)
    kids = [QWidget(host) for _ in range(3)]
    for kid in kids:
        layout.addWidget(kid)

    tops_before = len(QApplication.topLevelWidgets())
    clear_layout(layout)
    assert layout.count() == 0
    assert len(QApplication.topLevelWidgets()) == tops_before, \
        "clear_layout 把子控件变成了顶层窗口"
    host.deleteLater()
