"""发布层：把配置校验后送到真正的执行端。

三条推送路线
------------

====================  ==================================================
目标                 做什么
====================  ==================================================
``app``               生成脚本热更发布包：``releases/<version>/flow.json``
                    + ``releases/latest.json``（协议 v1，原子替换）。
                     手机 app 定时拉 ``latest.json`` 自动更新，不用重装。
``desktop``           导出 vmharvest 的 ``*.flow.json`` + ``config.local.json``
                    + ``run.bat``，本机双击即跑。
``dispatcher``        导出同样的规则包 + 心跳，证明设备能带这份配置上线。
``emulator``          把「动作 → 键位」写进模拟器按键映射（MuMu/雷电/夜神）。
====================  ==================================================

不管推哪条路，**先校验**：有 error 一律不推。

与外部的约定
------------
``flow.json`` 的结构是对外协议定死的（见 vmharvest-android 的
``docs/script-sync-protocol.md`` §5）：

    schema / game / keymap / advance / dismiss / account / login /
    blocks / flows / flow / fragments

所以这里的导出**只写这些段**，键位只改 ``keymap``，排序只改 ``flows[x].blocks``。
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib import error as urlerror
from urllib import request as urlrequest

from .model import (GAME_KEY_RE, Block, FailureSetting, Flow, Game, InputSetting, Issue, KeyBinding,
                    Match, ModelSetting, OcrSetting, SpeedSetting, Step, Target, Workspace,
                    _int_or_zero, new_id,
                    now_iso, slugify)

LogFn = Callable[[str], None]

#: 协议版本（latest.json 的 schema）
SYNC_SCHEMA = 1
VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
#: 模型文件（``models/`` 前缀）单独的名额，不占脚本那 32 个。
#: 采集端按**前缀**分流，两边的额度也分开算。
MAX_MODEL_FILES = 16


# ---------------------------------------------------------------------------
# 1. flow.json（协议 §5，结构固定）
# ---------------------------------------------------------------------------
def block_to_json(block: Block) -> dict[str, Any]:
    """一块积木 → ``blocks.<key>``。

    vmharvest 的 Block 支持 ``use`` / ``file`` / ``masks`` / ``crop`` /
    ``requires`` / ``expect``；我们的 ``when``（页面前置条件）就是 ``requires``。
    """
    payload: dict[str, Any] = {
        "label": block.label or block.key,
        "steps": [step.as_dict() for step in block.steps],
    }
    if block.description:
        payload["description"] = block.description
    if block.use:
        payload["use"] = block.use
    if block.file:
        payload["file"] = block.file
    if block.when is not None:
        payload["requires"] = block.when.as_dict()
    if block.expect is not None:
        payload["expect"] = block.expect.as_dict()
    return payload


def flow_to_json(flow: Flow, game: "Game | None" = None) -> dict[str, Any]:
    """一条流程 → ``flows.<key>``。

    * 无参数的普通引用 → 直接写名字（``"open_bag"``），和手写规则一致；
    * 带参数覆盖（名字 / 产出图 / 等待 / 失败策略 / 裁切 / 遮罩 / 前置条件）
      → 写成对象，字段与 vmharvest ``BlockCall.parse`` 一一对应；
    * 禁用的积木写成 ``{block, disabled: true}``。
    """
    #: 流程项里可以写进 flow.json 的覆盖参数（动作类型不在其中——它属于积木定义）
    overrides = ("label", "file", "after_wait", "on_missing", "crop", "masks", "redaction", "image_group", "fallback_text", "attempts")
    if flow.python_source is not None:
        flow.validate_python()
        return {"label": flow.label or flow.key, "blocks": [],
                **({"description": flow.description} if flow.description else {})}
    items: list[Any] = []
    item_ids = []
    order = flow.run_order()

    # 分支跳转：引擎用 ``then_to`` / ``else_to`` **按名字**跳
    # （``runner._branch_jump`` → ``index_of[target]``），所以这里要把
    # 图上的连线（按 id）换成流程项的名字。
    #
    # 以前导出**完全没写这两个字段**，于是分支图上的两条出口只有一条
    # 能出现在执行顺序里，另一条连同它后面的整串积木被静默丢掉——
    # 实测「区服判断 --else--> 坐标点击」就是整个消失的。
    targets = flow.branch_targets()

    def _name_of(entry: dict) -> str:
        """一个流程项"叫什么"。

        必须和引擎 ``blocks._origin_label`` 一致：
        ``call.label or block.label or block.name``。
        studio 这边是 ``item["label"] or 积木 label or key``——
        两边不一致的话，这里写出去的跳转目标引擎认不出来，
        只会打一句"找不到目标，继续往下"。
        """
        own = str(entry.get("label") or "").strip()
        if own:
            return own
        key = str(entry.get("block") or "").lstrip("@")
        if not key:
            return ""
        # 顺序必须和引擎一模一样：call.label → block.label → block.name。
        # 用 key 当兜底是错的——引擎展开后步骤名是积木的 **label**
        # （比如 coord_click 展开叫「按坐标点击」），写 key 进去跳转会
        # 找不到目标，只打一句"找不到目标，继续往下"。
        if game is not None:
            found = game.block_by_key(key)
            if found is not None:
                return str(getattr(found, "label", "") or key)
        return key

    name_of: dict[str, str] = {}
    for entry in order:
        entry_id = str(entry.get("id") or "")
        if entry_id:
            name_of[entry_id] = _name_of(entry)

    # 沿着连线从上往下走：走不到的（没接上的）不推出去、也不跑。
    for item in order:
        kind = item.get("kind")
        if item.get("block") or (kind == "step" and item.get("step")):
            item_ids.append(str(item.get("id") or ""))
        if kind == "step" and item.get("step"):
            items.append(dict(item["step"]))
            continue
        name = str(item.get("block") or "").lstrip("@")
        if not name:
            continue
        if kind == "fragment" or str(item.get("block") or "").startswith("@"):
            items.append(f"@{name}")
            continue
        payload: dict[str, Any] = {"block": name}
        if item.get("disabled"):
            payload["disabled"] = True
        for key in overrides:
            value = item.get(key)
            if value not in (None, "", []):
                payload[key] = copy.deepcopy(value)
        for key in ("when", "skip_if", "unless"):
            value = item.get(key)
            if isinstance(value, dict) and value:
                payload[key] = copy.deepcopy(value)
        # 真正改「这次点什么/在哪找」的覆盖（engine 的 BlockCall.overrides）：
        # 只改本次展开的副本，动作类型不允许出现在里面
        ovr = item.get("overrides")
        if isinstance(ovr, dict) and ovr:
            payload["overrides"] = copy.deepcopy(ovr)
        # 调度器字段：这一步要取下发的哪个 key（引擎运行时按它取值）。
        # 形状 {"field": "server", "target": "text"|"value"}，见 model._parse_dynamic
        dyn = item.get("dynamic")
        if isinstance(dyn, dict) and dyn.get("field"):
            payload["dynamic"] = copy.deepcopy(dyn)
        # 分支的两条出口：换成目标流程项的名字（引擎按名字跳）
        sides = targets.get(str(item.get("id") or ""), {})
        for side, field in (("then", "then_to"), ("else", "else_to")):
            target_name = name_of.get(sides.get(side, ""), "") or item.get(field, "")
            if target_name:
                payload[field] = target_name
        # 一个参数都没有就退回最简写法 "名字"
        items.append(payload if len(payload) > 1 else name)
    payload_out: dict[str, Any] = {"label": flow.label or flow.key, "blocks": items}
    if any(item_ids):
        payload_out["item_ids"] = item_ids
    if flow.description:
        payload_out["description"] = flow.description
    if flow.extends:
        payload_out["extends"] = flow.extends
    return payload_out


def _unconfigured_coord_template(block: Block) -> bool:
    from .presets import PLACEHOLDER_COORD_KEY, PRESETS

    if (block.key != "coord_key" or len(block.steps) != 1 or block.steps[0].match is None
            or block.steps[0].match.key != PLACEHOLDER_COORD_KEY):
        return False
    preset = next(p for p in PRESETS if p.key == "coord_key").to_block(Game())
    saved, expected = block.as_dict(), preset.as_dict()
    saved.pop("_id")
    expected.pop("_id")
    return saved == expected


def game_for_release(game: Game) -> Game:
    """工作区保留通用模板，旧采集器无需解析未使用的新动作。"""
    from .advanced_presets import RECIPES

    def mentions(value, key):
        if isinstance(value, dict):
            return any(mentions(v, key) for v in value.values())
        if isinstance(value, list):
            return any(mentions(v, key) for v in value)
        return value == key

    omitted = set()
    for key in ("coord_key", "qr_capture", "icon_property"):
        block = game.block_by_key(key)
        if block is None or sum(b.key == key for b in game.blocks) != 1:
            continue
        if any(b.use == key for b in game.blocks) or mentions(game.fragments, key):
            continue
        if any(item.get("block") == key for flow in game.flows for item in flow.items):
            continue
        if key == "coord_key":
            if _unconfigured_coord_template(block):
                omitted.add(key)
        elif (len(block.steps) == 1 and block.steps[0].action == key
              and block.steps[0].options == RECIPES[key].defaults):
            omitted.add(key)
    if not omitted:
        return game
    view = copy.copy(game)
    view.blocks = [b for b in game.blocks if b.key not in omitted]
    return view


def _publish_outcome_models(node):
    if isinstance(node, list):
        for item in node:
            _publish_outcome_models(item)
    elif isinstance(node, dict):
        learning = node.get("learning")
        if isinstance(learning, dict) and learning.get("schema") == "outcome_pairs_v1":
            node["learning"] = {"active": learning["active"]} if "active" in learning else {}
        for item in node.values():
            _publish_outcome_models(item)


def game_to_flow_json(game: Game) -> dict[str, Any]:
    """整份 ``flow.json``：只含协议规定的段。"""
    game = game_for_release(game)
    from .redaction import validate_game
    validate_game(game)
    coord_key = game.block_by_key("coord_key")
    if coord_key is not None and _unconfigured_coord_template(coord_key):
        raise ValueError("按坐标键使用了占位符，请在键位页配置真实坐标键")
    active = game.active()
    flows = {flow.key: flow_to_json(flow) for flow in game.flows}
    payload: dict[str, Any] = {
        "schema": 2,
        "game": {
            "key": game.key,
            "name": game.name,
            "package": game.package,
            "activity": game.activity,
            "width": game.width,
            "height": game.height,
            "servers": list(game.servers),
            **({"redaction": copy.deepcopy(game.redaction)} if game.redaction else {}),
            # 采集端按这个数字认游戏（窗口设备/远程机靠它自动选脚本）。
            # 没配就不写，采集端会用调度器游戏表 + 内置表兜底。
            **({"dispatcher_game_id": int(game.dispatcher_game_id)}
               if game.dispatcher_game_id else {}),
        },
        # 键位：名字 → 坐标（协议 §5 / handoff）
        "keymap": game.keymap_coords(),
        "blocks": {block.key: block_to_json(block) for block in game.blocks},
        "flows": flows,
        "flow": active.key if active else (next(iter(flows), "")),
    }
    python_flows = {f.key: f.python_descriptor() for f in game.flows if f.python_source is not None}
    if python_flows:
        payload["python_flows"] = python_flows
    if game.fields:
        payload["game"]["fields"] = json.loads(json.dumps(game.fields, ensure_ascii=False))
    # 以下段只在用户确实配置过时才写，避免往协议里塞空壳
    if game.fragments:
        payload["fragments"] = json.loads(json.dumps(game.fragments, ensure_ascii=False))
    # A shot inside the block reads step overrides. Top-level crop/masks
    # apply only to the additional image requested via BlockCall.file.
    for entries in [*(f["blocks"] for f in flows.values()), *payload.get("fragments", {}).values()]:
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("file") or not (entry.get("crop") or entry.get("masks")):
                continue
            block = game.block_by_key(entry.get("block", ""))
            if not block or block.file or len(block.steps) != 1 or block.steps[0].action != "shot":
                continue
            for field in ("crop", "masks"):
                if entry.get(field):
                    entry.setdefault("overrides", {})[field] = entry.pop(field)
    if game.advance:
        rows: list[dict[str, Any]] = []
        for match in game.advance:
            entry: dict[str, Any] = {}
            if match.comment:
                entry["//"] = match.comment
            entry["match"] = match.as_dict()
            rows.append(entry)
        payload["advance"] = rows
    if game.dismiss:
        payload["dismiss"] = game.exported_dismiss()
    # 突发失败策略：单独一份 failure.json 才是主入口，但这里也带一份，
    # 老采集端不认那个文件时照样能按整套失败兜底跑。
    if game.failure is not None:
        failure = game.failure.as_dict()
        if failure:
            payload["failure"] = failure
    if game.account:
        payload["account"] = json.loads(json.dumps(game.account, ensure_ascii=False))
    if game.login:
        payload["login"] = json.loads(json.dumps(game.login, ensure_ascii=False))
    # OCR 设置：跟着脚本走，推一次就生效，exe/app 不用重装
    if game.ocr is not None:
        payload["ocr"] = game.ocr.as_dict()
    # 图像模型（GEES）：和 ocr 一个套路，exe/app 都认这个段。
    # **off 不写**：不写 = 引擎不做图像匹配（老脚本行为不变）。
    if game.cv is not None and game.cv.mode != "off":
        payload["vision"] = game.cv.as_dict()
    # 执行节奏：只在调过档位/参数时才写。不写 = 引擎按 normal 跑，
    # 和以前完全一样（老脚本一个字都不用改）。
    if game.speed is not None:
        speed = game.speed.as_dict()
        if speed:
            payload["speed"] = speed
        # ``fast`` 是**顶层**字段（引擎 ``main.py`` 读 ``data.get("fast")``），
        # 不是 speed 段里的。以前只推了 speed，于是选了「极速」也只是把几个
        # 等待时间调短，按键/截图前那次整屏 OCR 校验一次都没省——实测一次
        # 2.8 秒，一步 tap 光校验就吃掉 5~8 秒。
        #
        # 放在 ``if speed`` 外面：normal 档 is_default() 不写 speed 段，
        # 但用户可能单独勾了「跳过校验」，那时 speed 段是空的、fast 仍要写。
        if game.speed.resolved_fast():
            payload["fast"] = True
    # 操作模式：让脚本自己声明采集端该怎么操作（真实鼠标 / 后台点击 / 自动）。
    # auto 且不锁光标时**不写**——保持老脚本的"没有这个段"语义，不影响别的游戏。
    if game.input_mode is not None:
        segment = game.input_mode.as_dict()
        if segment != {"mode": "auto"}:
            payload["input"] = segment
    if game.result_ocr:
        payload["result_ocr"] = game.ocr_fields_at_game_size()
    for part in ("blocks", "flows", "fragments"):
        _publish_outcome_models(payload.get(part))
    # 协议里段的顺序不影响解析，但固定顺序 diff 更干净
    # ⚠ 这里是**白名单**：上面写了却没列进 order 的段会被静默丢掉。
    order = ["schema", "game", "account", "login", "dismiss", "failure", "advance",
             "keymap", "blocks", "flows", "python_flows", "flow", "fragments", "ocr", "input",
             "speed", "fast", "vision", "result_ocr"]
    return {key: payload[key] for key in order if key in payload}


def flow_json_text(game: Game) -> str:
    return json.dumps(game_to_flow_json(game), ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# keymap.<game>.json —— 模拟器键位表（动作名 → 键盘键）
# ---------------------------------------------------------------------------
def keymap_file_name(game: Game) -> str:
    """引擎用 ``find_keymap(directory, game)`` 找 ``keymap.<game>.json``。"""
    return f"keymap.{game.key}.json"


def has_press_keys(game: Game) -> bool:
    """配过"按模拟器键位"的键吗？没配就不写文件。"""
    return bool(game.press_keys())


def keymap_json_text(game: Game) -> str:
    """``keymap.<game>.json``：跟引擎 ``vmharvest/keymap.py`` 的格式一模一样。

    引擎那边的读法是 ``Keymap.load(path)`` → ``keys`` 必须是
    ``{动作名: 单字符键}``，所以这里**不加 schema 版本**之类引擎不认的字段，
    原样就是它能吃的格式。格式不对引擎会直接报错，宁可少写也不能写歪。
    """
    return json.dumps(game.keymap_payload(), ensure_ascii=False, indent=2) + "\n"


#: failure.json 的协议版本。跟 flow.json 分开升，互不影响。
FAILURE_SCHEMA = 1


def failure_to_json(game: Game) -> dict[str, Any]:
    """把「弹窗处理 + 突发失败策略」单独打一份 ``failure.json``。

    为什么单独一份：这两段是**采集时出岔子的兜底**，改的频率比流程高得多
    （新弹窗几乎每周都有），单独成文件就能只推失败策略、不重发整个流程，
    采集端也能先拉这一小份做自检。``flow.json`` 里**照样带**这两段，
    老版本采集端不认这个文件也能正常工作。
    """
    payload: dict[str, Any] = {
        "schema": FAILURE_SCHEMA,
        "game": {"key": game.key, "name": game.name},
    }
    if game.dispatcher_game_id:
        payload["game"]["dispatcher_game_id"] = int(game.dispatcher_game_id)
    if game.dismiss:
        payload["dismiss"] = game.exported_dismiss()
    if game.failure is not None:
        failure = game.failure.as_dict()
        if failure:
            payload["failure"] = failure
    return payload


def failure_json_text(game: Game) -> str:
    return json.dumps(failure_to_json(game), ensure_ascii=False, indent=2) + "\n"


def has_failure_config(game: Game) -> bool:
    """配过失败兜底吗？没配就别往发布包里塞空文件。"""
    if game.dismiss:
        return True
    return bool(game.failure is not None and game.failure.as_dict())


#: launch.json 的协议版本。
LAUNCH_SCHEMA = 1


def launch_to_json(game: Game) -> dict[str, Any]:
    """``launch.json``：这个游戏怎么启动（按钮文字、客户端序号、超时）。

    **故意不写进 flow.json**：``flow.json`` 是对外定死的协议，加段要连带升级
    引擎和采集端；而启动方式跨机器通用、改得也勤（换个客户端版本按钮就变），
    单独一份文件推送就够了。采集端的机器相关路径（``game_exe``/``launcher``）
    **不放这里**——那是这台机器的属性，跟着游戏发反而会把别的机器带坏。
    """
    payload: dict[str, Any] = {
        "schema": LAUNCH_SCHEMA,
        "game": {"key": game.key, "name": game.name},
    }
    if game.dispatcher_game_id:
        payload["game"]["dispatcher_game_id"] = int(game.dispatcher_game_id)
    launch = game.launch.as_dict() if game.launch is not None else {}
    if launch:
        payload["launch"] = launch
    return payload


def launch_json_text(game: Game) -> str:
    return json.dumps(launch_to_json(game), ensure_ascii=False, indent=2) + "\n"


def has_launch_config(game: Game) -> bool:
    return bool(game.launch is not None and game.launch.as_dict())


# --- 模型文件随脚本分发 ---------------------------------------------------
def model_files(game: Game) -> list[tuple[str, bytes]]:
    """读 ``vision.publish_files``，返回要发出去的 ``(相对路径, 内容)``。

    相对路径统一是 ``models/<文件名>``。用户如果自己也放了一份
    ``manifest.json``，原样发布；没放就按文件名生成一份最小清单
    （只登记 name/file/enabled，**不猜** input_size/labels/kind——
    猜错了会静默认错目标，比缺失更糟）。
    """
    setting = game.cv
    paths = [Path(p) for p in (getattr(setting, "publish_files", []) or [])] if setting else []
    if not paths:
        return []
    out: list[tuple[str, bytes]] = []
    names: list[str] = []
    for path in paths:
        name = path.name
        if not name or "/" in name or "\\" in name:
            raise ValueError(f"模型文件名不合法：{path}")
        out.append((f"models/{name}", path.read_bytes()))
        names.append(name)
    if "manifest.json" not in names:
        # 顺序稳定，方便 diff 两次发布的产物
        models = [{"name": Path(n).stem, "file": n, "enabled": True} for n in sorted(names)]
        body = json.dumps({"models": models}, ensure_ascii=False, indent=2) + "\n"
        out.insert(0, ("models/manifest.json", body.encode("utf-8")))
    return out


def has_model_files(game: Game) -> bool:
    setting = game.cv
    return bool(setting is not None and setting.publish_files)


# --- 从已有 flow.json 反向导入（接手别人发出去的脚本） ---------------------
def game_from_flow_json(raw: dict[str, Any], name: str = "",
                        source_dir: Path | None = None) -> Game:
    """把一份 ``flow.json`` 读成 Game（反过来也能用）。"""
    meta = raw.get("game") or {}
    game = Game(
        key=str(meta.get("key") or "game"),
        name=str(meta.get("name") or name or meta.get("key") or "未命名游戏"),
        package=str(meta.get("package") or ""),
        activity=str(meta.get("activity") or ""),
        width=int(meta.get("width") or 720),
        height=int(meta.get("height") or 1280),
        servers=[str(s) for s in meta.get("servers", [])],
        dispatcher_game_id=_int_or_zero(meta.get("dispatcher_game_id")),
        result_ocr=json.loads(json.dumps(raw.get("result_ocr") or [])),
        redaction=copy.deepcopy(meta.get("redaction", {})),
        fields=json.loads(json.dumps(meta.get("fields") or [], ensure_ascii=False)),
    )
    for name_, value in (raw.get("keymap") or {}).items():
        try:
            x, y = int(value[0]), int(value[1])
        except (IndexError, TypeError, ValueError):
            continue
        game.keys.append(KeyBinding(action=str(name_), label=str(name_), kind="coords", x=x, y=y))
    game.blocks = [Block.from_dict({**value, "key": key})
                   for key, value in (raw.get("blocks") or {}).items()]
    descriptors = raw.get("python_flows", {})
    flows = raw.get("flows") or {}
    if not isinstance(descriptors, dict) or set(descriptors) - set(flows):
        raise ValueError("Python 流程索引与 flows 不一致")
    for key, value in flows.items():
        if key in descriptors:
            flow = Flow(key=key, label=str(value.get("label") or key),
                        description=str(value.get("description") or ""))
            path = flow.python_path()
            descriptor = descriptors[key]
            if not isinstance(descriptor, dict) or descriptor.get("path") != path or source_dir is None:
                raise ValueError(f"导入 {key} 需要同目录的 {path}")
            root = Path(source_dir).resolve()
            source = (root / path).resolve()
            from .python_flow import MAX_SOURCE_BYTES
            if not source.is_relative_to(root) or source.stat().st_size > MAX_SOURCE_BYTES:
                raise ValueError(f"Python 流程路径或文件大小不合法：{path}")
            flow.python_source = source.read_bytes().decode("utf-8")
            if descriptor != flow.python_descriptor():
                raise ValueError(f"Python 流程 {key} 的运行方式与原文件不一致")
            flow.validate_python()
            if value.get("blocks", []) != [] or value.get("extends"):
                raise ValueError(f"Python 流程 {key} 与 flow.json 中的步骤不一致")
            game.flows.append(flow)
            continue
        items: list[dict[str, Any]] = []
        for entry in (value or {}).get("blocks") or []:
            if isinstance(entry, str):
                if entry.startswith("@"):
                    items.append({"kind": "fragment", "block": entry, "id": new_id()})
                else:
                    items.append({"kind": "block", "block": entry, "id": new_id()})
            elif isinstance(entry, dict):
                item: dict[str, Any] = {"kind": "block", "block": str(entry.get("block")),
                                        "disabled": bool(entry.get("disabled")), "id": new_id()}
                # 流程项参数覆盖：读不出来就丢，会导致重新推送时悄悄改行为
                for field_name in ("label", "file", "after_wait", "on_missing", "then_to", "else_to",
                                   "crop", "masks", "redaction", "when", "skip_if", "unless", "image_group", "fallback_text", "attempts",
                                   "overrides", "dynamic"):
                    if field_name in entry and entry[field_name] not in (None, "", {}):
                        item[field_name] = copy.deepcopy(entry[field_name])
                items.append(item)
        flow = Flow(key=str(key), label=str((value or {}).get("label") or key),
                    description=str((value or {}).get("description") or ""),
                    extends=str((value or {}).get("extends") or ""), items=items)
        if any(i.get("then_to") or i.get("else_to") for i in items):
            # Keep the exported fall-through order and restore named branch exits on the canvas.
            named = {}
            for entry in items:
                block = game.block_by_key(entry["block"])
                label = entry.get("label") or (block.label if block else entry["block"])
                named.setdefault(label, entry["id"])
            for entry in items:
                named.setdefault(entry["block"], entry["id"])
            flow.ensure_edges()
            for entry in items:
                for side in ("then", "else"):
                    field = side + "_to"
                    dst = named.get(entry.get(field))
                    if not dst or dst == entry["id"]:
                        continue
                    edge = [entry["id"], dst]
                    if edge in flow.edges:
                        flow.edges[flow.edges.index(edge)] = [*edge, side]
                    else:
                        flow.edges.append([*edge, side])
                    entry.pop(field)
        game.flows.append(flow)
    game.fragments = json.loads(json.dumps(raw.get("fragments") or {}, ensure_ascii=False))
    game.advance = []
    for item in raw.get("advance", []):
        if isinstance(item, dict) and "match" in item:
            match = Match.from_dict(item["match"])
        else:
            match = Match.from_dict(item)
        game.advance.append(match)
    game.dismiss = json.loads(json.dumps(raw.get("dismiss") or [], ensure_ascii=False))
    if "failure" in raw:
        game.failure = FailureSetting.from_dict(raw.get("failure"))
    game.account = json.loads(json.dumps(raw.get("account") or {}, ensure_ascii=False))
    game.login = json.loads(json.dumps(raw.get("login") or {}, ensure_ascii=False))
    # OCR 段：导出时会写（见 game_to_flow_json），导入也必须读回来，
    # 否则在 GUI 里「导入自己的脚本」会把 ocr.mode 静默重置成默认的 remote。
    if "ocr" in raw:
        game.ocr = OcrSetting.from_dict(raw.get("ocr"))
    # 同一理由：重新导入时不能把 input 段丢掉，否则下次推送会退回 auto
    if "input" in raw:
        game.input_mode = InputSetting.from_dict(raw.get("input"))
    # speed 段同理：导回来再推出去时不能把调好的节奏丢掉
    if "speed" in raw:
        game.speed = SpeedSetting.from_dict(raw.get("speed"))
    # cv 段同理：导入自己的脚本不能把图像模型开关重置成 off
    if "vision" in raw:
        game.cv = ModelSetting.from_dict(raw.get("vision"))
    game.active_flow = str(raw.get("flow") or (game.flows[0].key if game.flows else ""))
    return game


# ---------------------------------------------------------------------------
# 2. 脚本热更发布包（协议 §1、§2）# ---------------------------------------------------------------------------
@dataclass
class ReleaseResult:
    ok: bool
    version: str = ""
    latest_path: Path | None = None
    flow_path: Path | None = None
    failure_path: Path | None = None
    launch_path: Path | None = None
    #: 随包发布的模型文件相对路径（``models/...``）；空 = 这次没发模型
    model_paths: list[str] = field(default_factory=list)
    sha256: str = ""
    size: int = 0
    message: str = ""
    latest: dict[str, Any] = field(default_factory=dict)


def next_version(current: str = "", now: datetime | None = None) -> str:
    """``YYYY.MM.DD.N``：同一天连发就自增末位。"""
    now = now or datetime.now()
    head = f"{now.year}.{now.month:02d}.{now.day:02d}"
    serial = 1
    if current and current.startswith(head + "."):
        try:
            serial = int(current.rsplit(".", 1)[1]) + 1
        except ValueError:
            serial = 1
    return f"{head}.{serial}"


def read_latest_version(releases_root: Path) -> str:
    """读 ``latest.json`` 里的版本号。

    ``releases_root`` 可以是发布根目录（会自动补 ``/releases``），
    也可以是某个游戏的子目录 ``releases/<game_key>/``。
    """
    base = Path(releases_root)
    # 已经是 …/releases 或 …/releases/<game_key> 就不再往下补
    if base.name.lower() == "releases" or (base / "latest.json").is_file():
        target = base
    else:
        target = releases_dir(base)
    try:
        data = json.loads((target / "latest.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "")
    except (OSError, ValueError):
        return ""


def write_atomic(path: Path, data: bytes) -> None:
    """原子写：先写同目录临时文件再 os.replace（app 可能正好在读）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def releases_dir(root: Path | str) -> Path:
    """把用户填的发布根目录规范化成 ``…/releases/``（协议 §1）。

    用户可能填 ``E:\\foo``（根）也可能填 ``E:\\foo\\releases``；app 侧是
    「填到端口自动补 /releases」，这里做同样的宽容处理。
    """
    path = Path(root)
    if path.parent.name.lower() == "releases" and path.name in ("dev", "prod"):
        return path
    return path if path.name.lower() == "releases" else path / "releases"


def channel_dir(root: Path, channel: str) -> Path:
    if channel not in ("dev", "prod"):
        raise ValueError("请选择开发或生产脚本环境")
    base = releases_dir(root)
    if base.name in ("dev", "prod"):
        base = base.parent
    target = base / channel
    if target.resolve() != base.resolve() / channel:
        raise ValueError("脚本环境目录不能重定向")
    return target


@contextmanager
def _release_lock(root: Path):
    """不同窗口、不同 Studio 进程共用发布锁，保护根目录的兼容入口。"""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".publish.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield  # 文件关闭即释放系统锁，崩溃也不留占用。


SIGNING_KEY_ENV = "VMHARVEST_STUDIO_SIGNING_KEY"


def user_signing_setting() -> str | None:
    if os.name != "nt":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
            value, kind = winreg.QueryValueEx(env, SIGNING_KEY_ENV)
    except FileNotFoundError:
        return None
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not value:
        raise ValueError("当前用户的 Studio 签名私钥配置无效")
    return os.path.expandvars(value) if kind == winreg.REG_EXPAND_SZ else value


def signing_key_setting() -> str | None:
    if SIGNING_KEY_ENV in os.environ:
        return os.environ[SIGNING_KEY_ENV]
    return user_signing_setting()


def _signing_key(root: Path):
    configured = signing_key_setting()
    if configured is None:
        return None
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    path = Path(configured).expanduser().resolve()
    if path.is_relative_to(root.resolve()):
        raise ValueError("签名私钥不能放在静态发布服务目录中")
    if not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("无法读取配置的 PEM 签名私钥")
    key = load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("发布签名需要 Ed25519 私钥")
    return key


def _write_index(path: Path, body: bytes, signature: bytes | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    signature_path = path.with_suffix(".json.sig")
    previous = signature_path.read_bytes() if signature_path.exists() else None
    if signature is None:
        signature_path.unlink(missing_ok=True)
    else:
        write_atomic(signature_path, signature)
    try:
        write_atomic(path, body)
    except OSError:
        if previous is None:
            signature_path.unlink(missing_ok=True)
        else:
            write_atomic(signature_path, previous)
        raise


def refresh_game_id_indexes(releases_root: Path) -> int:
    """为所有既有发布补齐编号入口，不改变原清单字节或签名。"""
    root = releases_dir(releases_root)
    indexes = {}
    for path in sorted(root.glob("*/latest.json")):
        if not GAME_KEY_RE.fullmatch(path.parent.name):
            continue
        body = path.read_bytes()
        latest = json.loads(body)
        if latest.get("game_key") != path.parent.name:
            continue
        version = str(latest.get("version") or "")
        if not VERSION_RE.fullmatch(version):
            continue
        flow = path.parent / version / "flow.json"
        if not flow.resolve().is_relative_to(root.resolve()):
            continue
        data = flow.read_bytes()
        declared_file = next((f for f in latest.get("files", [])
                              if f.get("path") == "flow.json"), {})
        if hashlib.sha256(data).hexdigest() != declared_file.get("sha256"):
            raise ValueError(f"{path.parent.name} 的 flow.json 校验失败，不能建立编号入口")
        game_id = int((json.loads(data).get("game") or {}).get("dispatcher_game_id") or 0)
        if game_id <= 0:
            continue
        if game_id in indexes:
            raise ValueError(f"game_id={game_id} 对应多个发布脚本")
        signature = path.with_suffix(".json.sig")
        indexes[game_id] = body, signature.read_bytes() if signature.is_file() else None
    for game_id, (body, signature) in indexes.items():
        _write_index(root / "by-game-id" / str(game_id) / "latest.json", body, signature)
    return len(indexes)


def publish_release(game: Game, releases_root: Path, version: str = "",
                    notes: str = "", min_app_version: int = 1, *,
                    require_signature: bool = False) -> ReleaseResult:
    root = releases_dir(releases_root)
    if not GAME_KEY_RE.fullmatch(game.key):
        return ReleaseResult(False, message="发布游戏 key 不合法")
    try:
        with _release_lock(root):
            public_root = root.parent if root.name in ("dev", "prod") else root
            key = _signing_key(public_root.parent if require_signature else public_root)
            if require_signature and key is None:
                return ReleaseResult(False, message="独立版本服务器需要 Ed25519 发布签名，请先配置 Studio 签名私钥")
            return _publish_release(game, root, version, notes, min_app_version, key)
    except (OSError, ValueError, TypeError, ImportError) as exc:
        return ReleaseResult(False, message=f"发布失败：{exc}")


def _publish_release(game: Game, root: Path, version: str,
                     notes: str, min_app_version: int, key) -> ReleaseResult:
    """把游戏写成 ``<releases_root>/<game_key>/<version>/flow.json`` 并更新该游戏的 ``latest.json``。

    **按游戏分目录**：一个端口就能同时服务任意多个游戏——每个游戏一份
    ``latest.json``，采集端按 ``/<game_key>/latest.json`` 拉自己的那份，
    互不覆盖。同时保留一份 ``<releases_root>/latest.json`` 指向最近发布的
    游戏，兼容只认旧地址的客户端。

    规则（handoff「必须遵守」）：
    * ``latest.json`` 原子替换
    * ``sha256`` 小写十六进制
    * 版本号符合 ``[A-Za-z0-9][A-Za-z0-9._-]{0,63}``
    * ``game_key`` 必须等于 ``flow.json`` 的 ``game.key``
    * 旧版本目录不删
    """
    if game.dispatcher_game_id:
        existing_index = root / "by-game-id" / str(int(game.dispatcher_game_id)) / "latest.json"
        if existing_index.is_file():
            existing = json.loads(existing_index.read_bytes())
            if existing.get("game_key") != game.key:
                return ReleaseResult(False, message=f"game_id={game.dispatcher_game_id} 已用于脚本 "
                                     f"{existing.get('game_key')}，不能同时发布两个游戏")
    try:
        text = flow_json_text(game)
    except ValueError as exc:
        return ReleaseResult(False, message=f"流程校验失败：{exc}")
    data = text.encode("utf-8")

    # handoff：game_key 必须等于 flow.json 的 game.key，否则 app 拒绝（game_mismatch）。
    # 这里从**真正要发出去的字节**里读回来核对，而不是信任内存里的对象，
    # 这样导入别人的脚本后再导出也不会错位。
    try:
        written = json.loads(data.decode("utf-8"))["game"]
        written_key = written["key"]
    except (ValueError, KeyError, TypeError):
        return ReleaseResult(False, message="生成的 flow.json 里没有 app 能读的 game.key")
    if written_key != game.key:
        return ReleaseResult(
            False,
            message=f"game_key 不一致：latest.json 会写 {game.key!r}，"
                    f"但 flow.json 里是 {written_key!r}（app 会报 game_mismatch）")

    # 配了调度器编号就核一遍真写进去了——采集端靠它认游戏，
    # 写丢了这个字段就会退回"按名字猜"，名字对不上就选不出脚本。
    if game.dispatcher_game_id:
        got = written.get("dispatcher_game_id")
        if got != int(game.dispatcher_game_id):
            return ReleaseResult(
                False,
                message=f"dispatcher_game_id 没写进 flow.json："
                        f"要 {int(game.dispatcher_game_id)}，实际 {got!r}")

    # 每个游戏自己的子目录：releases/<game_key>/
    game_root = root / game.key
    if not version:
        version = next_version(read_latest_version(game_root))
    if not VERSION_RE.fullmatch(version):
        return ReleaseResult(False, message=f"版本号不合法：{version!r}（字母数字开头，可含 . _ -）")

    # 模型文件：先读出来。读不到（文件被删/没权限）要在**写版本目录之前**失败，
    # 否则会留下一个"版本目录建好了但没有模型"的半成品。
    try:
        models = model_files(game)
    except (OSError, ValueError) as exc:
        return ReleaseResult(False, message=f"模型文件读不出来：{exc}")

    count = (1 + sum(f.python_source is not None for f in game.flows) + bool(has_failure_config(game))
             + bool(has_launch_config(game)) + bool(has_press_keys(game)) + len(models))
    if count > 32 + MAX_MODEL_FILES:
        return ReleaseResult(False, message=f"发布文件共 {count} 个，超过采集端支持的上限")
    work = game_root / version
    work.mkdir(parents=True, exist_ok=True)
    flow_path = work / "flow.json"
    write_atomic(flow_path, data)

    digest = hashlib.sha256(data).hexdigest()
    files: list[dict[str, Any]] = [{
        "path": "flow.json",
        "size": len(data),
        "sha256": digest,
        "required": True,
    }]
    for flow in game.flows:
        if flow.python_source is None:
            continue
        path = flow.python_path()
        source = flow.python_source.encode("utf-8")
        write_atomic(work / path, source)
        files.append({"path": path, "size": len(source), "sha256": hashlib.sha256(source).hexdigest(),
                      "required": True})
    failure_path: Path | None = None
    # 失败兜底单独一份：改弹窗策略不用重发整个流程。
    # required=False —— 老采集端不认这个文件，缺了也不能拦下载。
    if has_failure_config(game):
        fdata = failure_json_text(game).encode("utf-8")
        failure_path = work / "failure.json"
        write_atomic(failure_path, fdata)
        files.append({
            "path": "failure.json",
            "size": len(fdata),
            "sha256": hashlib.sha256(fdata).hexdigest(),
            "required": False,
        })
    launch_path: Path | None = None
    if has_launch_config(game):
        ldata = launch_json_text(game).encode("utf-8")
        launch_path = work / "launch.json"
        write_atomic(launch_path, ldata)
        files.append({
            "path": "launch.json",
            "size": len(ldata),
            "sha256": hashlib.sha256(ldata).hexdigest(),
            "required": False,
        })
    # 模拟器键位表：keymap.<game>.json。引擎 find_keymap() 按这个名字找，
    # 所以文件名不能用 keymap.json。required=False，没有键位的游戏不生成。
    if has_press_keys(game):
        kdata = keymap_json_text(game).encode("utf-8")
        write_atomic(work / keymap_file_name(game), kdata)
        files.append({
            "path": keymap_file_name(game),
            "size": len(kdata),
            "sha256": hashlib.sha256(kdata).hexdigest(),
            "required": False,
        })
    # 模型文件：models/<文件名>。required=False —— 模型是可选能力，
    # 下载失败应该降级成"这台设备没有模型"，**不能**连带脚本一起同步失败。
    for relative, blob in models:
        target = work / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(target, blob)
        files.append({
            "path": relative,
            "size": len(blob),
            "sha256": hashlib.sha256(blob).hexdigest(),
            "required": False,
        })
    latest = {
        "schema": SYNC_SCHEMA,
        "version": version,
        "game_key": game.key,
        "dispatcher_game_id": int(game.dispatcher_game_id or 0),
        "min_app_version": max(int(min_app_version), 102) if any(
            f.python_source is not None for f in game.flows) else int(min_app_version),
        "notes": (notes or "")[:1000],
        "published_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "files": files,
    }
    body = json.dumps(latest, ensure_ascii=False, indent=2).encode("utf-8")
    # 游戏自己的入口：/releases/<game_key>/latest.json
    latest_path = game_root / "latest.json"
    signature = key.sign(body) if key is not None else None
    _write_index(latest_path, body, signature)
    if game.dispatcher_game_id:
        # 编号入口和按 key 的入口发布同一份签名清单，客户端无需内置映射表。
        _write_index(root / "by-game-id" / str(int(game.dispatcher_game_id)) / "latest.json",
                     body, signature)
    # 游戏改编号后，旧编号不应继续指向它的旧版本。
    for old_index in (root / "by-game-id").glob("*/latest.json"):
        if old_index.parent.name == str(int(game.dispatcher_game_id or 0)):
            continue
        previous = json.loads(old_index.read_bytes())
        if previous.get("game_key") == game.key:
            old_index.unlink()
            old_index.with_suffix(".json.sig").unlink(missing_ok=True)
    # 兼容入口：/releases/latest.json 指向最近发布的那个游戏
    _write_index(root / "latest.json", body, signature)
    message = f"已发布 {version}（{len(data)} 字节）"
    if failure_path is not None:
        message += "；另附 failure.json（弹窗/失败策略可单独热更）"
    if launch_path is not None:
        message += "；另附 launch.json（启动方式可单独热更）"
    if models:
        total_kb = sum(len(blob) for _, blob in models) // 1024
        message += f"；随包发布 {len(models)} 个模型文件（{total_kb} KB）"
    if not game.dispatcher_game_id:
        # 不填也能跑（采集端按名字猜 + 内置表兜底），但装到远程机上会不稳
        message += "；没填调度器 game_id，采集端只能按游戏名猜"
    return ReleaseResult(True, version=version, latest_path=latest_path, flow_path=flow_path,
                         sha256=digest, size=len(data),
                         message=message, latest=latest, failure_path=failure_path,
                         launch_path=launch_path,
                         model_paths=[relative for relative, _ in models])


def verify_release(releases_root: Path, base_url: str = "",
                   game_key: str = "") -> tuple[bool, str]:
    """按 app 的逻辑回读一遍：latest.json → 逐项核对 size/sha256。

    ``game_key`` 省略时校验 ``releases/latest.json``（最近发布的那个游戏）；
    给了就校验 ``releases/<game_key>/latest.json``，也就是采集端真正拉的那份。
    """
    root = releases_dir(releases_root)
    if game_key and not GAME_KEY_RE.fullmatch(game_key):
        return False, "游戏 key 不合法"
    latest_dir = (root / game_key) if game_key else root
    latest_path = latest_dir / "latest.json"
    try:
        manifest_bytes = latest_path.read_bytes()
        latest = json.loads(manifest_bytes)
    except (OSError, ValueError) as error:
        return False, f"读不到 latest.json：{error}"
    try:
        key = _signing_key(root)
        if key is not None:
            from cryptography.exceptions import InvalidSignature
            try:
                key.public_key().verify(latest_path.with_suffix(".json.sig").read_bytes(),
                                        manifest_bytes)
            except InvalidSignature:
                return False, "latest.json 签名不匹配"
    except (OSError, ValueError, TypeError, ImportError) as exc:
        return False, f"无法验证发布签名：{exc}"
    if not isinstance(latest, dict):
        return False, "latest.json 不是对象"
    if latest.get("schema") != SYNC_SCHEMA:
        return False, f"schema 不是 {SYNC_SCHEMA}"
    version = str(latest.get("version") or "")
    if not VERSION_RE.fullmatch(version):
        return False, f"版本号不合法：{version}"
    remote_game = str(latest.get("game_key") or "")
    if not GAME_KEY_RE.fullmatch(remote_game):
        return False, "清单 game_key 不合法"
    if game_key and remote_game != game_key:
        return False, (f"latest.json 里的 game_key 是 {remote_game!r}，"
                       f"不是 {game_key!r}（采集端会报 game_mismatch）")
    # 兼容入口 releases/latest.json 没有 game_key 参数时，按它自己声明的游戏目录找文件
    if not game_key and remote_game:
        latest_dir = root / remote_game
    entries = latest.get("files")
    if not isinstance(entries, list) or not entries:
        return False, "清单缺少文件"
    for item in entries:
        if not isinstance(item, dict) or not isinstance(item.get("size"), int):
            return False, "清单文件格式不合法"
        path = (latest_dir / version / str(item.get("path") or "")).resolve()
        if not path.is_relative_to((latest_dir / version).resolve()) or not path.is_relative_to(root.resolve()):
            return False, "清单引用了发布目录外的文件"
        try:
            data = path.read_bytes()
        except OSError:
            return False, f"缺少文件 {item.get('path')}"
        if len(data) != int(item.get("size", -1)):
            return False, f"{item.get('path')} 大小不符"
        if hashlib.sha256(data).hexdigest() != str(item.get("sha256")):
            return False, f"{item.get('path')} sha256 不符"
    message = f"校验通过：{version}，{len(latest.get('files') or [])} 个文件"
    if base_url:
        message += f"；app 里填 {base_url}"
    return True, message


# ---------------------------------------------------------------------------
# 3. vmharvest 规则包（桌面 exe 用）
# ---------------------------------------------------------------------------
@dataclass
class ExportPackage:
    files: dict[str, str] = field(default_factory=dict)
    directory: Path | None = None

    def write(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in self.files.items():
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".py"):
                path.write_bytes(text.encode("utf-8"))
            else:
                path.write_text(text, encoding="utf-8")
        self.directory = directory
        return directory


def game_to_config(ws: Workspace, game: Game, target: Target) -> dict[str, Any]:
    active = game.active()
    # 模拟器键位目标用 key-post：PostMessage 定向投递，不抢焦点、多开可并发
    # （vmharvest 2026-11-16 新增；ESC 等 FORCE_SEND_KEYS 会自动退回 SendInput）
    if target.kind == "emulator":
        mode = "key-post"
    else:
        mode = ws.settings.mode
    config: dict[str, Any] = {
        "//": f"由 vmharvest-studio 生成于 {now_iso()}；直接改这里会被下次推送覆盖",
        "vmharvest": {
            "mode": mode,
            "rule_key": game.key,
            "flow_name": active.key if active else "",
            "serial": target.serial,
            "window_title": target.window_title,
            "hold_ms": int(ws.settings.hold_ms),
            "ocr": ws.settings.ocr_provider,
            "ocr_url": ws.settings.ocr_url,
        },
    }
    if target.kind == "dispatcher":
        config["dispatcher"] = {
            "base_url": target.dispatch_url,
            "game_id": 9004,
            "devices": [{
                "device_id": target.device_id or f"{game.key}-phone-01",
                "serial": target.serial,
                "token": "<在调度控制台「云手机配置」里登记后生成>",
                "flow_name": active.key if active else "",
                "enabled": True,
            }],
        }
    return config


def build_export(ws: Workspace, game: Game, target: Target) -> ExportPackage:
    active = game.active()
    launcher = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "title vmharvest - {name}\r\n"
        "cd /d \"%~dp0\"\r\n"
        "echo [studio] 启动 {name} / 流程 {flow}\r\n"
        "vmharvest.exe --serve --config config.local.json\r\n"
        "if errorlevel 1 (\r\n"
        "  echo.\r\n"
        "  echo 未找到 vmharvest.exe，回退到 Python 模块方式启动\r\n"
        "  python -m vmharvest --serve --config config.local.json\r\n"
        ")\r\n"
        "pause\r\n"
    ).format(name=game.name, flow=active.key if active else "")
    instructions = (
        f"# {game.name}\n\n"
        f"由 vmharvest-studio 于 {now_iso()} 导出。\n\n"
        f"* `{game.key}.flow.json` —— 脚本本体（协议 §5，与推给 app 的**完全同一份**）\n"
        f"* `{keymap_file_name(game)}` —— 模拟器键位表（动作名 → 键盘键），有键位时才生成\n"
        "* `config.local.json` —— vmharvest 运行参数\n"
        "* `run.bat` —— 双击启动\n\n"
        "**桌面 exe 不联网、不能热更**：把整个文件夹拷到目标机器，双击 `run.bat` 即可。\n"
        f"想并入现有 vmharvest 的规则库，把 `{game.key}.flow.json` 放进它的 `local/rules/` 里\n"
        "（名字已经是它认的格式，不用改名）。本应用默认不往 vmharvest 目录里写东西。\n"
        f"键位表 `{keymap_file_name(game)}` 也放进同一个 `local/rules/` 目录，\n"
        "引擎用 `find_keymap()` 按 `keymap.<游戏>.json` 这个名字找它。\n"
    )
    flow_text = flow_json_text(game)
    # 只放一份脚本本体：vmharvest 的 local/rules/ 认 `<游戏>.flow.json`，
    # 所以直接用这个名字，不再额外复制一份 flow.json（两份同内容只会让人改错文件）。
    files = {
        f"{game.key}.flow.json": flow_text,
        "config.local.json": json.dumps(game_to_config(ws, game, target), ensure_ascii=False, indent=2),
        "run.bat": launcher,
        "README.md": instructions,
    }
    files.update({f.python_path(): f.python_source for f in game.flows if f.python_source is not None})
    if any(f.python_source is not None for f in game.flows):
        # 覆盖同一导出目录以前生成的旧启动器，避免它运行不支持的原生流程。
        files["run.bat"] = ("@echo off\r\nchcp 65001 >nul\r\n"
                            "echo 此流程需要通过 Studio 发布到 PC Agent 0.1.2 或更高版本。\r\n"
                            "pause\r\nexit /b 1\r\n")
        files["README.md"] = (
            f"# {game.name}\n\n此包包含由 PC Agent 0.1.2 及以上支持的Python 脚本流程。\n\n"
            f"通过 Studio「发布」向 PC Agent 下发。要继续编辑，请在 Studio 中导入 "
            f"`{game.key}.flow.json`，并将 `python_flows/` 保存在它的同一目录。\n")
    # 键位表跟脚本本体放同一目录：引擎在 local/rules/ 里找 keymap.<游戏>.json
    if has_press_keys(game):
        files[keymap_file_name(game)] = keymap_json_text(game)
    return ExportPackage(files=files)


# ---------------------------------------------------------------------------
# 4. 调度器心跳
# ---------------------------------------------------------------------------
@dataclass
class DispatchProbe:
    ok: bool
    status: int = 0
    message: str = ""
    body: str = ""


def probe_dispatcher(base_url: str, device_id: str, token: str,
                     timeout: float = 8.0, ready: bool = False) -> DispatchProbe:
    base = (base_url or "").strip().rstrip("/")
    if not re.match(r"^https?://", base):
        return DispatchProbe(False, 0, "调度地址必须以 http:// 或 https:// 开头")
    if not device_id:
        return DispatchProbe(False, 0, "缺少设备编号 device_id")
    if len(token) < 16:
        return DispatchProbe(False, 0, "设备令牌至少 16 位（调度台登记时生成）")
    session = re.sub(r"[^a-f0-9]", "", f"{device_id}{int(time.time())}")[:32].ljust(32, "0")
    url = f"{base}/devices/{device_id}/heartbeat"
    payload = json.dumps({"session_id": session, "script_version": "vmharvest-studio",
                          "stage": "studio-push", "ready": bool(ready)}).encode("utf-8")
    request = urlrequest.Request(url, data=payload, method="POST", headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Cache-Control": "no-store",
    })
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            text = response.read(64 * 1024).decode("utf-8", "replace")
            return DispatchProbe(True, response.status, "设备已上线", text)
    except urlerror.HTTPError as error:
        detail = ""
        try:
            detail = error.read(2048).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        hint = {401: "令牌不对", 404: "设备编号没在调度台登记", 409: "设备当前被占用"}.get(error.code, "")
        return DispatchProbe(False, error.code,
                             f"调度器返回状态码 {error.code} {hint}".strip(), detail)
    except urlerror.URLError as error:
        return DispatchProbe(False, 0, f"连不上调度器：{error.reason}")
    except (TimeoutError, OSError) as error:
        return DispatchProbe(False, 0, f"调度请求失败：{error.__class__.__name__}")


# ---------------------------------------------------------------------------
# 5. 模拟器按键映射
# ---------------------------------------------------------------------------
EMULATOR_PROFILES: dict[str, dict[str, Any]] = {
    "mumu": {
        "label": "MuMu 模拟器 12",
        "roots": [r"%APPDATA%\Netease\MuMuPlayer-12.0",
                  r"%APPDATA%\Netease\MuMuPlayer",
                  r"%LOCALAPPDATA%\Netease\MuMuPlayer-12.0"],
        "glob": ["vms/*/*keymap*.json", "**/*keymap*.json"],
        "format": "mumu-json",
    },
    "ld": {
        "label": "雷电模拟器",
        "roots": [r"%APPDATA%\..\Local\leidian", r"%USERPROFILE%\leidian"],
        "glob": ["**/*keymap*.json", "**/keymap.config"],
        "format": "ld-json",
    },
    "nox": {
        "label": "夜神模拟器",
        "roots": [r"%LOCALAPPDATA%\Nox", r"%APPDATA%\Nox"],
        "glob": ["**/*keymap*.json"],
        "format": "generic-json",
    },
    "generic": {
        "label": "通用（导出 json）",
        "roots": [],
        "glob": [],
        "format": "generic-json",
    },
}


def _expand(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(path)))


def emulator_root(kind: str) -> Path | None:
    profile = EMULATOR_PROFILES.get(kind) or EMULATOR_PROFILES["mumu"]
    for root in profile["roots"]:
        candidate = _expand(root)
        if candidate.exists():
            return candidate
    return None


def deploy_keymap(kind: str, game: Game, log: LogFn, dry_run: bool = False) -> tuple[bool, str]:
    """把键位表交给模拟器那边用。

    **不再往 MuMu 自己的键位文件里塞字段**：以前写的是
    ``{"studio_bindings": [...]}``，那是我们自己编的字段名，MuMu 不认，
    实际等于什么都没做。

    MuMu 的虚拟按键是「屏幕坐标 ↔ 键盘键」的绑定，配在它自己的界面里
    （把 B 拖到背包按钮上）。studio 这边能做、而且引擎真正认的，是导出
    ``keymap.<game>.json``——脚本按它知道 ``bag`` 这个动作该按 B。

    所以这里改成：导出标准键位表到模拟器数据目录旁边，并明确告诉用户
    还需要在 MuMu 界面里把键位拖好（那一步没法用文件代替）。
    """
    if not has_press_keys(game):
        return False, "这个游戏没有配键盘键（键位页 → ＋ 键盘键）"

    name = keymap_file_name(game)
    text = keymap_json_text(game)
    rows = "、".join(f"{action}→{key.upper()}"
                     for action, key in game.press_keys().items())

    root = emulator_root(kind)
    if root is None:
        log(f"  没找到 {kind} 的数据目录，键位表随发布包一起导出（{name}）")
        return False, f"没有找到模拟器数据目录；{name} 会随发布包导出"

    target = root / name
    if dry_run:
        log(f"  [预演] 将写入 {target}")
        return True, f"将写入 {target}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(target, text.encode("utf-8"))
    except OSError as error:
        log(f"  写入失败 {target}：{error}")
        return False, f"写入失败：{error}"
    log(f"  已导出 {target}")
    log(f"  键位：{rows}")
    log("  提示：还要在模拟器界面里把这些键拖到对应按钮上（MuMu 按键映射），"
        "文件只能告诉脚本按哪个键")
    return True, f"已导出 {name}（{len(game.press_keys())} 个键）"


# ---------------------------------------------------------------------------
# 6. adb / 端口
# ---------------------------------------------------------------------------
def _no_window_flag() -> int:
    return 0x08000000 if platform.system() == "Windows" else 0


def list_adb_devices(adb: str = "adb", timeout: float = 8.0) -> tuple[bool, str, list[dict[str, str]]]:
    try:
        done = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True,
                              timeout=timeout, creationflags=_no_window_flag())
    except FileNotFoundError:
        return False, f"找不到 adb：{adb}", []
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"adb 执行失败：{error}", []
    rows: list[dict[str, str]] = []
    for line in (done.stdout or "").splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        row = {"serial": parts[0], "state": parts[1]}
        for token in parts[2:]:
            if ":" in token:
                key, _sep, value = token.partition(":")
                row[key] = value
        rows.append(row)
    return True, f"{len(rows)} 台设备", rows


def probe_port(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_latest(url: str, timeout: float = 6.0) -> tuple[bool, dict[str, Any] | str]:
    """像 app 那样 GET 一次 latest.json。"""
    target = (url or "").strip().rstrip("/")
    if not target:
        return False, "没有填发布地址"
    if not target.endswith("/releases"):
        target += "/releases"
    try:
        with urlrequest.urlopen(f"{target}/latest.json", timeout=timeout) as response:
            body = response.read(2 * 1024 * 1024).decode("utf-8", "replace")
    except urlerror.HTTPError as error:
        return False, f"服务返回状态码 {error.code}（{target}/latest.json）"
    except (urlerror.URLError, OSError, TimeoutError) as error:
        return False, f"连不上：{error}"
    try:
        return True, json.loads(body)
    except ValueError:
        return False, "latest.json 不是合法 JSON"


# ---------------------------------------------------------------------------
# 7. 打包与统一推送
# ---------------------------------------------------------------------------
def make_zip(package: ExportPackage) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in package.files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


@dataclass
class PushResult:
    ok: bool
    steps: list[tuple[str, bool, str]] = field(default_factory=list)
    directory: Path | None = None
    zip_bytes: bytes = b""
    version: str = ""

    def add(self, label: str, ok: bool, detail: str = "") -> None:
        self.steps.append((label, ok, detail))
        self.ok = self.ok and ok

    @property
    def summary(self) -> str:
        done = sum(1 for _l, ok, _d in self.steps if ok)
        return f"{done}/{len(self.steps)} 步成功"


def validate_before_push(game: Game) -> list[Issue]:
    return game_for_release(game).errors()


def export_target(ws: Workspace, game: Game, target: Target,
                  output_root: Path, log: LogFn | None = None,
                  sync_vm: bool = False) -> ExportPackage:
    """导出到 ``output_root/<游戏key>/``。

    ``sync_vm`` 默认关闭：**不往 vmharvest 目录里写任何东西**。本应用是独立
    项目，默认只产出到自己的 ``exports/`` 下；用户显式勾选后才会额外复制一份
    到 vmharvest 的 ``local/rules/``（不碰 vmfarm）。
    """
    log = log or (lambda _m: None)
    if sync_vm and any(f.python_source is not None for f in game.flows):
        raise ValueError("旧引擎 local/rules 不支持 python-v1；请关闭额外同步并发布至 PC Agent 0.1.2 或更高版本")
    directory = output_root / game.key
    package = build_export(ws, game, target)
    package.write(directory)
    log(f"导出 {len(package.files)} 个文件 → {directory}")
    if sync_vm:
        vm_root = _expand(ws.settings.vmharvest_dir) if ws.settings.vmharvest_dir else None
        if vm_root and vm_root.is_dir():
            rules = vm_root / "local" / "rules"
            try:
                rules.mkdir(parents=True, exist_ok=True)
                for name in (f"flow.json", f"{game.key}.flow.json"):
                    source = directory / name
                    if source.is_file():
                        shutil.copy2(source, rules / name)
                log(f"已同步到 {rules}")
            except OSError as error:
                log(f"同步到 vmharvest 失败（不影响导出）：{error}")
    return package


def push(ws: Workspace, game: Game, target: Target, *,
         output_root: Path | None = None, token: str = "",
         dry_run: bool = False, log: LogFn | None = None,
         deploy_keys: bool = False, sync_vm: bool = False,
         notes: str = "", version: str = "", channel: str = "") -> PushResult:
    """执行一次推送。返回逐步结果，GUI 直接拿这个画时间线。"""
    log = log or (lambda _m: None)
    result = PushResult(ok=True)

    if sync_vm and target.kind not in ("app", "version_server") and any(f.python_source is not None for f in game.flows):
        result.add("同步到旧引擎", False, "此原生流程需要 PC Agent 0.1.2 或更高版本；请关闭额外同步后发布")
        return result
    issues = validate_before_push(game)
    if issues:
        for issue in issues:
            log(f"✗ {issue.where}：{issue.message}")
        result.add("校验配置", False, f"{len(issues)} 个错误")
        return result
    result.steps.append(("校验配置", True, "0 个错误"))

    if target.kind in ("app", "version_server"):
        return _push_release(ws, game, target, result, log, dry_run, notes, version,
                             output_root=output_root, channel=channel)

    # 桌面 exe（vmharvest-agent-pc）和手机 app 走同一套 latest.json 热更协议，
    # 所以它也要导出规则包（给自己手动跑）+ 写 releases（让采集端自动拉）。
    if target.kind == "desktop":
        released = _push_release(ws, game, target, result, log, dry_run, notes, version,
                                 output_root=output_root, channel=channel)
        if dry_run:
            return released
        # 热更包之外再留一份可直接双击运行的导出包
        pkg_root = (output_root if output_root is not None
                    else _expand(ws.settings.output_root or "exports") / "packages")
        if channel:
            pkg_root = pkg_root / channel
        package = export_target(ws, game, target, pkg_root, log, sync_vm=sync_vm)
        released.directory = pkg_root / game.key
        released.zip_bytes = make_zip(package)
        released.steps.append(("导出规则包", True, str(released.directory)))
        released.steps.append(("打包 zip", True, f"{len(released.zip_bytes) // 1024} KB"))
        if not any(f.python_source is not None for f in game.flows):
            released.steps.append(("生成本地启动入口", True, "run.bat 已就绪"))
        log(f"✓ 桌面 exe：热更包 + 本地导出包都已生成")
        return released

    if output_root is None:
        output_root = _expand(ws.settings.output_root or "exports") / "packages"
    package = export_target(ws, game, target, output_root, log, sync_vm=sync_vm)
    result.directory = output_root / game.key
    result.zip_bytes = make_zip(package)
    result.steps.append(("导出规则包", True, str(result.directory)))
    result.steps.append(("打包 zip", True, f"{len(result.zip_bytes) // 1024} KB"))

    if target.kind == "dispatcher":
        if dry_run:
            result.add("调度器心跳", True, "预演：跳过")
        else:
            probe = probe_dispatcher(target.dispatch_url, target.device_id, token)
            result.add("调度器心跳", probe.ok, probe.message)
            log(f"{'✓' if probe.ok else '✗'} 调度器：{probe.message}")
    elif target.kind == "emulator":
        kind = game.emulator if game.emulator in EMULATOR_PROFILES else "mumu"
        if dry_run:
            result.add("部署模拟器键位", True, "预演：跳过")
        elif deploy_keys:
            ok, detail = deploy_keymap(kind, game, log, dry_run=False)
            result.add("部署模拟器键位", ok, detail)
        else:
            result.add("部署模拟器键位", True, "已跳过（可在发布页勾选部署）")
    elif not any(f.python_source is not None for f in game.flows):
        result.add("生成本地启动入口", True, "run.bat 已就绪")
    return result


def _push_release(ws: Workspace, game: Game, target: Target, result: PushResult,
                  log: LogFn, dry_run: bool, notes: str, version: str,
                  output_root: Path | None = None, channel: str = "") -> PushResult:
    """脚本热更：写 releases/<version>/flow.json + latest.json。

    目录优先级：目标上填的「发布目录」> 调用方给的 ``output_root`` > 设置里的
    导出目录 + ``/script-releases``。
    """
    if target.kind == "version_server":
        if not target.release_dir.strip() or "://" in target.release_dir:
            result.add("选择发布目录", False, "请填写独立版本服务器的数据目录或 releases 目录")
            return result
        root = _expand(target.release_dir.strip())
    elif target.release_dir:
        root = Path(target.release_dir)
    elif output_root is not None:
        root = Path(output_root)
    else:
        root = _expand(ws.settings.output_root or "exports") / "script-releases"
    if channel:
        root = channel_dir(root, channel)
        log(f"脚本发布目录 {root}")
    if dry_run:
        result.add("生成发布包", True, f"预演：将写到 {releases_dir(root)}")
        result.add("回读校验", True, "预演：跳过")
        return result
    release = publish_release(game, root, version=version, notes=notes, require_signature=target.kind == "version_server")
    if not release.ok:
        result.add("生成发布包", False, release.message)
        log(f"✗ {release.message}")
        return result
    result.version = release.version
    result.add("生成发布包", True, f"{release.version} · flow.json {release.size} 字节")
    result.add("latest.json", True, f"sha256 {release.sha256[:16]}…（小写）")
    ok, message = verify_release(root, target.publish_url, game_key=game.key)
    result.add("回读校验", ok, message)
    log(f"{'✓' if ok else '✗'} {message}")
    result.directory = releases_dir(root)
    return result
