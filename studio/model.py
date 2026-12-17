"""vmharvest-studio 核心数据层。

一份「工作区」= 用户所有配置的唯一真相来源：

    workspace.json
      ├─ games[]     游戏（一个游戏一份配置：包名、分辨率、按键、积木、流程）
      │    ├─ keys[]      按键映射（动作名 → 键盘键 / 坐标）
      │    ├─ steps[]     动作步骤
      │    ├─ blocks[]    积木（可复用的动作组）
      │    └─ flows[]     流程（积木的有序组合）
      ├─ targets[]   推送目标（桌面 exe / 调度器 / 模拟器 / Android app）
      └─ settings    全局设置（adb、OCR、调度器地址…）

设计原则（与 vmharvest 保持一致）
----------------------------------
* **配置不是代码**：一切可改的东西都在 JSON 里，程序本身不含游戏知识。
* **按键与流程分离**：换游戏只换按键表，流程结构通常不用动。
* **推之前先校验**：校验失败绝不下发，避免把坏配置送到设备上。
"""

from __future__ import annotations

from .advanced_presets import RECIPES

import copy
import json
import math
import os
import re
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

SCHEMA = 3

# ---------------------------------------------------------------------------
# 取值域：与 vmharvest/vmharvest/rules.py 严格对齐，导入导出不会丢字段
# ---------------------------------------------------------------------------

KEY_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
GAME_KEY_RE = re.compile(r"[a-z0-9_\-]{2,32}")
PKG_RE = re.compile(r"[A-Za-z0-9_.]+")
SHOT_RE = re.compile(r"[A-Za-z0-9_.\-]+\.png")
#: 调度器（9004）对业务图的命名硬要求：数字前缀 + 小写字母数字下划线
DELIVERY_SHOT_RE = re.compile(r"[0-9]{2}_[a-z0-9_]+\.png")

ACTIONS = (*RECIPES, "tap", "long_press", "shot", "swipe", "swipe_to", "scroll_shots",
           "wait", "key", "input", "check", "navigate",
           # 拿文字去画面上找 → 命中跑 then / 没命中跑 else（两段都可嵌套）
           "branch",
           # 等调度器下发手机验证码（引擎 runner._run_wait_code）。
           # 验证码是外面发来的、画面上填进去之前没有，只能问采集端要。
           "wait_code",
           # 向调度器上报执行阶段（引擎 runner._run_report_stage）。
           # 登录成功那一刻只有流程知道，调度器靠它触发登录回调。
           "report_stage",
           # 区域内逐个点，点到目标为止（引擎 runner._run_scan_tap）。
           # 服务器列表选服：不假设网格，认得几个点几个。
           "scan_tap",
           # 图像模型（GEES 极验图标匹配）：认图标/图形再点，OCR 认不出的场景用它
           "detect_tap", "detect", "vision_sequence")
MATCH_KINDS = ("ocr", "coords", "key", "press", "id", "color", "any_text")
ON_MISSING = ("retry", "skip", "stop")
DIRECTIONS = ("up", "down", "left", "right")
NAMED_KEYS = ("back", "home", "enter", "del")
MODES = ("adb", "key-post", "key-window", "auto", "readonly", "self", "accessibility")

#: 积木预置的**占位文字**。预设装进去时故意留这两个字，让人一眼看出
#: "这里要改成画面上真实出现的字"。漏改推出去，设备上就会一直等
#: 「某某」，等到超时——等文字那类积木 on_missing=stop 时整条流程卡死。
#: 所以推送前要拦下来。
PLACEHOLDER_TEXTS = frozenset({"某某", "<改成画面上的文字>"})

#: 动作的中文名与简短说明，GUI 的积木库与候选阶段都从这里取文案
ACTION_LABELS: dict[str, tuple[str, str]] = {
    **{key: (r.label, r.purpose) for key, r in RECIPES.items()},
    "tap": ("点击 / 按键", "点坐标、按文字、按模拟器键位"),
    "long_press": ("长按", "按住某个位置不放"),
    "shot": ("截图", "截一张业务图，文件名进上报清单"),
    "swipe": ("滑动", "从 A 划到 B"),
    "swipe_to": ("定向滑动", "按方向滑一段距离"),
    "scroll_shots": ("滚动连拍", "一边滚一边截，到底自动停"),
    "wait": ("等待", "停顿固定秒数"),
    "key": ("系统键", "按下 back / home / enter"),
    "input": ("输入文字", "往输入框里打字"),
    "check": ("检查", "只看不点：命中则继续，否则按 on_missing"),
    "report_stage": ("上报阶段", "PC 任务状态或手机设备心跳"),
    "navigate": ("返回导航", "连按返回直到回到目标画面"),
    "branch": ("条件分支", "拿文字去画面上找：命中走一段，没命中走另一段"),
    "detect_tap": ("图像匹配点击", "让图像模型（GEES）认出图标该点哪，再点"),
    "detect": ("图像匹配判断", "让图像模型看图，认得出来就继续，否则按 on_missing"),
}

MATCH_LABELS: dict[str, tuple[str, str]] = {
    "press": ("模拟器键位", "按 MuMu 里配好的 B=背包 这类映射"),
    "ocr": ("文字识别", "OCR 找到文字再点，最稳但最慢"),
    "coords": ("屏幕坐标", "固定坐标点按，最快"),
    "key": ("坐标键", "从坐标表里按键名取坐标"),
    "id": ("控件 ID", "按 resource-id 找控件"),
}

#: match 里各定位方式独有的字段（切换定位方式时其它字段保留但导出时丢弃）
_MATCH_FIELDS = {
    "ocr": ("text", "contains", "region", "score_min"),
    "coords": ("x", "y"),
    "key": ("key",),
    "press": ("key",),
    "id": ("resource_id",),
}
_MATCH_COMMON = ("by", "region", "score_min")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def new_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex[:10]
    return f"{prefix}{value}" if prefix else value


def valid_step_timeout(raw: float | str) -> bool:
    try:
        seconds = float(raw)
    except (TypeError, ValueError, OverflowError):
        return False
    # 步骤和流程覆盖都按毫秒精度保存，避免正数被舍入成 0。
    return math.isfinite(seconds) and round(seconds, 3) > 0


def _apply_item(items: list[dict[str, Any]], raw: Any) -> list[dict[str, Any]]:
    """把一条流程项套用到 items 上，语义与 vmharvest ``FlowBook._apply`` 一致。

    * ``{block, disabled: true}`` → 只把**同名**的那项标记为禁用（找不到就忽略）
    * ``{remove: name}``          → 删掉该项
    * ``{replace: {...}}``        → 替换同名项（找不到就追加）
    * ``{action: ...}``           → 追加一个内联控制步骤
    * 其它（字符串 / 片段引用）    → 追加
    """
    if isinstance(raw, str):
        if raw.startswith("@"):
            return [*items, {"kind": "fragment", "block": raw, "id": new_id()}]
        return [*items, {"kind": "block", "block": raw, "disabled": False, "id": new_id()}]
    if not isinstance(raw, dict):
        return items
    kind = raw.get("kind")
    if kind == "fragment" or (kind == "block" and str(raw.get("block", "")).startswith("@")):
        return [*items, {**raw, "kind": "fragment", "id": raw.get("id") or new_id()}]
    if raw.get("disabled") is True and kind in (None, "block"):
        target = str(raw.get("block") or "")
        for index, item in enumerate(items):
            if item.get("kind", "block") == "block" and item.get("block") == target:
                items[index] = {**item, "disabled": True}
                break
        return items
    if "remove" in raw:
        target = str(raw["remove"])
        return [i for i in items if not (i.get("kind", "block") == "block" and i.get("block") == target)]
    if "replace" in raw:
        call = raw["replace"]
        name = str(call.get("block") if isinstance(call, dict) else call).lstrip("@")
        for index, item in enumerate(items):
            if item.get("block") == name:
                items[index] = {"kind": "block", "block": name,
                                "disabled": bool(call.get("disabled")) if isinstance(call, dict) else False,
                                "id": item.get("id") or new_id()}
                return items
        return [*items, {"kind": "block", "block": name, "disabled": False, "id": new_id()}]
    if raw.get("action"):
        return [*items, {"kind": "step", "step": dict(raw), "id": new_id()}]
    return [*items, {**raw, "kind": "block", "id": raw.get("id") or new_id()}]


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def slugify(text: str, fallback: str = "item") -> str:
    """把任意文字变成合法的 key（小写字母数字下划线）。"""
    raw = str(text or "").strip().lower()
    raw = re.sub(r"[^a-z0-9_]+", "_", raw)
    raw = re.sub(r"_+", "_", raw).strip("_")
    if not raw:
        raw = fallback
    if not raw[0].isalpha():
        raw = f"{fallback}_{raw}"
    return raw[:48]


def property_key(label: str, taken: Iterable[str]) -> str:
    import unicodedata
    from pypinyin import lazy_pinyin

    spelling = "".join(lazy_pinyin(unicodedata.normalize("NFKC", label)))
    return unique_key(slugify(spelling, "field"), taken) if re.search("[A-Za-z0-9]", spelling) else ""


def unique_key(base: str, taken: Iterable[str]) -> str:
    taken_set = set(taken)
    if base not in taken_set:
        return base
    index = 2
    while f"{base}_{index}" in taken_set:
        index += 1
    return f"{base}_{index}"


class ValidationError(ValueError):
    """校验错误：每条带出错位置，GUI 可直接拿来高亮。"""

    def __init__(self, message: str, where: str = "") -> None:
        self.where = where
        super().__init__(f"{where}：{message}" if where else message)


@dataclass
class Issue:
    """一条校验问题。level: error 会阻止推送，warn 只提示。"""

    level: str
    where: str
    message: str
    hint: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"level": self.level, "where": self.where,
                "message": self.message, "hint": self.hint}


def _parse_dynamic(raw: Any) -> dict[str, Any] | None:
    """读取流程项上的 ``dynamic``：这一步用调度器下发的哪个字段。

    形状::

        {"field": "server", "target": "text"}   # 识别文字取 server 的值
        {"field": "role_id", "target": "value"} # 只把值交给引擎

    ``field`` 是调度器下发数据里的 key；``target`` 说这个值**替换到哪**：

    * ``text``  —— 替换 OCR 的识别文字（"识别『XX区』"，XX 来自调度器）
    * ``value`` —— 只传值，具体怎么用由引擎决定（比如输入框里要打的字）

    空/非法返回 ``None``，流程项上就不写这个键。
    """
    if not isinstance(raw, dict):
        return None
    key = str(raw.get("field") or "").strip()
    if not key:
        return None
    target = str(raw.get("target") or "text").strip()
    if target not in ("text", "value"):
        target = "text"
    return {"field": key, "target": target}


# ---------------------------------------------------------------------------
# 数据模型（统一用 dataclass + as_dict / from_dict，便于原子写入和迁移）
# ---------------------------------------------------------------------------
@dataclass
class Match:
    """定位方式。只保留 ``by`` 对应分支的字段，其它字段原样保存避免来回丢数据。"""

    by: str = "press"
    text: str = ""
    contains: bool = True
    region: list[int] | None = None
    score_min: float = 0.6
    x: int | None = None
    y: int | None = None
    resource_id: str = ""
    key: str = ""
    #: ``by == "color"``：判断一块区域的**亮像素占比**，用于"复选框有没有
    #: 被勾上"这类纯图形状态（OCR 认不出图形，但勾选前后框内亮度差别明显）。
    bright_ratio_max: float | None = None
    bright_ratio: float | None = None
    ratio_tolerance: float = 0.12
    brightness: int = 120
    #: ``by == "any_text"``：区域内至少凑够几个字才算命中。
    #: ``None`` = 有任意一个字就算。填 6 就是"等 6 位验证码真的出来"，
    #: 而不是"验证码"这三个字的标题一出现就命中。
    min_chars: int | None = None
    #: 原脚本里的 ``"//"`` 注释（导入别人的脚本时保留）
    comment: str = ""

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"by": self.by}
        if self.by == "ocr":
            data["text"] = self.text
            if not self.contains:
                data["contains"] = False
            if self.region:
                data["region"] = list(self.region)
            if abs(self.score_min - 0.6) > 1e-6:
                data["score_min"] = round(float(self.score_min), 3)
        elif self.by == "any_text":
            # 只看那块区域里有没有字，不比对内容。
            # **region 是必需项**（引擎会拒没有区域的 any_text），
            # 所以这里必须写出去。
            if self.region:
                data["region"] = list(self.region)
            if abs(self.score_min - 0.6) > 1e-6:
                data["score_min"] = round(float(self.score_min), 3)
            if self.min_chars is not None:
                data["min_chars"] = int(self.min_chars)
        elif self.by == "color":
            if self.region:
                data["region"] = list(self.region)
            if self.bright_ratio_max is not None:
                data["bright_ratio_max"] = round(float(self.bright_ratio_max), 3)
            if self.bright_ratio is not None:
                data["bright_ratio"] = self.bright_ratio
                data["ratio_tolerance"] = self.ratio_tolerance
            if self.brightness != 120 or self.bright_ratio is not None:
                data["brightness"] = int(self.brightness)
        elif self.by == "coords":
            data["x"] = int(self.x or 0)
            data["y"] = int(self.y or 0)
            if self.region:
                # 带 region = **框选区域内随机点**：每次点在这个矩形里随机
                # 挑一个位置，避免每次都戳同一个像素（有些界面会识别出
                # "同一个点连点"而弹验证）。不带 region 就是固定点。
                data["region"] = list(self.region)
        elif self.by in ("key", "press"):
            data["key"] = self.key
            if self.region:
                data["region"] = list(self.region)
        elif self.by == "id":
            data["resource_id"] = self.resource_id
            if self.region:
                data["region"] = list(self.region)
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "Match":
        if isinstance(raw, str):
            return cls(by="ocr", text=raw)
        raw = dict(raw or {})
        region = raw.get("region")
        ratio = raw.get("bright_ratio_max")
        min_chars = raw.get("min_chars")
        return cls(
            by=str(raw.get("by") or "ocr"),
            text=str(raw.get("text") or ""),
            contains=bool(raw.get("contains", True)),
            region=[int(v) for v in region] if isinstance(region, (list, tuple)) and len(region) == 4 else None,
            score_min=float(raw.get("score_min", 0.6) or 0.6),
            x=int(raw["x"]) if raw.get("x") is not None else None,
            y=int(raw["y"]) if raw.get("y") is not None else None,
            resource_id=str(raw.get("resource_id") or ""),
            key=str(raw.get("key") or ""),
            bright_ratio_max=float(ratio) if ratio is not None else None,
            bright_ratio=raw.get("bright_ratio"),
            ratio_tolerance=float(raw.get("ratio_tolerance", 0.12)),
            brightness=int(raw.get("brightness", 120) or 120),
            min_chars=int(min_chars) if min_chars is not None else None,
            comment=str(raw.get("//") or ""),
        )

    @classmethod
    def wrapped(cls, raw: Any) -> "Match":
        """读取 ``advance`` 里的一项：``{"//": 说明, "match": {...}}`` 或裸 match。"""
        if isinstance(raw, dict) and isinstance(raw.get("match"), dict):
            match = cls.from_dict(raw["match"])
            match.comment = str(raw.get("//") or raw.get("comment") or "")
            return match
        return cls.from_dict(raw)

    def summary(self, key_labels: dict[str, str] | None = None) -> str:
        """一句话描述，用于流程卡片与校验提示。"""
        if self.by == "press":
            label = (key_labels or {}).get(self.key) or self.key
            return f"键位 {self.key.upper()}" + (f"（{label}）" if label != self.key else "")
        if self.by == "key":
            return f"坐标键 {self.key}"
        if self.by == "coords":
            return f"坐标 ({self.x},{self.y})"
        if self.by == "id":
            short = self.resource_id.rsplit("/", 1)[-1]
            return f"控件 {short}"
        if self.by == "any_text":
            # 这条不看内容。走默认分支会显示成 ``文字「」``——空引号看着像坏了，
            # 用户会以为"没有识别文字=配错了"。
            region = f" @{self.region}" if self.region else ""
            need = f"至少 {self.min_chars} 个字" if self.min_chars else "任意文字"
            return f"区域里{need}{region}"
        region = f" @{self.region}" if self.region else ""
        return f"文字「{self.text}」{region}"

    def validate(self, where: str, issues: list[Issue]) -> None:
        if self.by not in MATCH_KINDS:
            issues.append(Issue("error", where, f"定位方式 {self.by!r} 不支持",
                                f"可选：{' / '.join(MATCH_KINDS)}"))
            return
        if self.by == "ocr":
            if not self.text.strip():
                issues.append(Issue("error", where, "文字定位没有填文字"))
            elif self.text.strip() in PLACEHOLDER_TEXTS:
                # 「某某」是**故意留的占位符**，一眼能看出"这里要改"。
                # 报 warn 而不是 error：预设刚装进来时全都是占位符，
                # 报 error 会让「装通用积木」这一步直接把整个游戏判成
                # 推不出去（用户会以为 studio 坏了）。
                # 提醒到就够——真要推的时候，他会在日志里看到这一步一直
                # 等不到「某某」，那时再看这条警告就知道该改哪。
                issues.append(Issue(
                    "warn", where, f"识别文字还是占位符「{self.text.strip()}」",
                    "换成画面上真实会出现的那几个字；"
                    "验证码这类随机内容用「等某块区域出现文字」积木"))
            if not 0 <= self.score_min <= 1:
                issues.append(Issue("error", where, "置信度需在 0~1"))
        elif self.by == "coords":
            if self.x is None or self.y is None or self.x < 0 or self.y < 0:
                issues.append(Issue("error", where, "坐标必须是非负整数"))
        elif self.by in ("key", "press"):
            # 占位符由 Game._validate_known_keys 单独报（那条会说清怎么配），
            # 这里再报一次"键名不合法"只是同一件事换个说法。
            if not is_placeholder_key(self.key) and not KEY_NAME_RE.fullmatch(self.key or ""):
                issues.append(Issue("error", where, f"键名不合法：{self.key!r}",
                                    "小写字母开头，仅 a-z 0-9 _"))
        elif self.by == "id":
            if not self.resource_id.strip():
                issues.append(Issue("error", where, "控件 ID 不能为空"))
        elif self.by == "color":
            if not self.region:
                issues.append(Issue("error", where, "颜色检测必须框一块区域",
                                    "用 color:左,上,右,下@占比 的写法"))
            if self.bright_ratio_max is not None and not 0 <= self.bright_ratio_max <= 1:
                issues.append(Issue("error", where, "亮像素占比需在 0~1"))
            if not 0 <= self.brightness <= 255:
                issues.append(Issue("error", where, "亮度阈值需在 0~255"))
        if self.region and len(self.region) == 4:
            left, top, right, bottom = self.region
            if not (left < right and top < bottom):
                issues.append(Issue("error", where, "区域需要 left<right 且 top<bottom"))


SCROLL_ATTRS = {"from": "from_point", "to": "to_point", "file": "file", "max": "scroll_max",
                "same": "scroll_same", "duration_ms": "duration_ms", "wheel": "wheel",
                "list_region": "list_region", "item_region": "item_region",
                "continue_colors": "continue_colors", "end_marker": "end_marker",
                "first_item_region": "first_item_region"}


@dataclass
class Step:
    """一步动作。字段与 vmharvest 的 Step 一一对应。"""

    id: str = field(default_factory=lambda: new_id())
    name: str = ""
    action: str = "tap"
    match: Match | None = None
    expect: Match | None = None
    when: Match | None = None
    from_point: list[int] | None = None
    to_point: list[int] | None = None
    duration_ms: int = 300
    text: str = ""
    key: str = "back"
    seconds: float = 1.0
    file: str = ""
    masks: list[list[int]] = field(default_factory=list)
    crop: list[int] | None = None
    timeout: float = 10.0
    retries: int = 3
    after_wait: float = 0.5
    on_missing: str = "retry"
    reason: str = ""
    jitter: int = 0
    #: 相对匹配到的文字框中心的位移 ``[dx, dy]``，语义与引擎 ``Step.offset`` 一致。
    #: 用于点「文字旁边那个 OCR 认不出的控件」——典型是协议复选框的方框：
    #: 文字能识别，方框认不出，就按文字定位再往左挪一点。
    offset: list[int] | None = None
    direction: str = "up"
    distance: float = 0.5
    #: ``action == "report_stage"``：上报给调度器的阶段名（登录成功等）。
    #: 引擎只校验格式（小写字母数字下划线），不限定值——阶段名是脚本作者
    #: 和调度器的约定，不同游戏不一样。
    stage: str = "success"
    stage_route: str = "auto"
    #: ``action == "scan_tap"`` 的翻页方式之一：滚轮次数（正=向上）。
    #: 0 = 不用滚轮（要么用 from/to 拖动，要么不翻页）。
    wheel: int = 0
    nav_keys: list[str] = field(default_factory=lambda: ["back"])
    max_steps: int = 4
    scroll_max: int = 4
    scroll_same: int = 2
    first_item_region: list[int] | None = None
    end_marker: list = field(default_factory=list)
    list_region: list[int] | None = None
    item_region: list[int] | None = None
    continue_colors: list[str] = field(default_factory=list)
    #: 分支（``action == "branch"``）：
    #: 拿 ``match.text`` 去画面上找，命中跑 ``then_steps``，没命中跑 ``else_steps``。
    #: 两段都是普通的步骤列表，**可以再嵌套分支**（类似流程图）。
    then_steps: list["Step"] = field(default_factory=list)
    else_steps: list["Step"] = field(default_factory=list)
    #: 子步骤跑完后跳回主流程的哪一步（按步骤 ``name`` 找）。
    #: 空 = 自然继续后面的主流程；填了就跳过去（用于"重来一遍"这类循环）。
    jump_to: str = ""
    #: 真 if/else 的两条出口：命中后跳到流程里哪一项、未命中跳哪一项。
    #:
    #: 值是**流程项的名字**（studio 列表里显示的那个名字），不是 id——
    #: flow.json 里只出现名字，id 是 studio 本地字段、导出时不存在，
    #: 引擎不可能按 id 匹配（见 docs/branch-steps.md §2）。
    #: 引擎按三级匹配：精确名 / ``名字 · `` 前缀 / 来源积木（``_origin_label``），
    #: 所以指向一个多步积木也能落到它的第一步。
    #: 未填 = 维持老行为（跑完内联子步骤后继续往下）。
    then_to: str = ""
    else_to: str = ""
    #: 分支最多走几次，防止「跳回去 → 又不匹配 → 再跳回去」死循环。
    max_loops: int = 3
    #: 原脚本里写的 ``"//"`` 注释，原样保留（导入别人的脚本时别丢信息）
    comment: str = ""
    #: 视觉检测步骤（``action == "detect"`` / ``"detect_tap"``），
    #: 字段名和语义照 ``vmharvest-agent-pc/docs/studio-contract.md``：
    #:
    #: * ``vision_label``  —— 要找的类别名，对应模型清单里的 ``labels``。
    #:   空 = 任何类别都算命中。**不是** ``match``：视觉检测不做 OCR 匹配。
    #: * ``vision_region`` —— 只看这一块 ``[l,t,r,b]``。缩小范围能减误检、也更快。
    #:
    #: 用哪套模型（内置/远程、清单目录）在 ``flow.json`` 的 ``vision`` 段，
    #: 步骤里**不重复写**——换模型只改一处。
    vision_label: str = ""
    vision_region: list[int] | None = None
    #: 有序多点（``action == "vision_sequence"``）：跑哪种任务。
    #: 目前只有 ``ordered_match``（极验"按 1/2/3 点对应的 3 张贴纸"）。
    vision_task: str = "ordered_match"
    #: 两个点之间等多久——第一下点完界面要反应，太快会点在还没换好的一屏上。
    per_point_wait: float = 0.35
    unless: Match | None = None
    image_group: str = ""
    fallback_text: str = ""

    options: dict = field(default_factory=dict)

    @property
    def is_key_press(self) -> bool:
        return self.action == "key" or (
            self.action == "tap" and self.match is not None and self.match.by == "press"
        )

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name or self.action, "action": self.action}
        if self.action in RECIPES:
            data["options"] = copy.deepcopy(self.options or RECIPES[self.action].defaults)
        if self.match is not None:
            data["match"] = self.match.as_dict()
        if self.expect is not None:
            data["expect"] = self.expect.as_dict()
        if self.when is not None:
            data["when"] = self.when.as_dict()
        if self.unless is not None:
            data["unless"] = self.unless.as_dict()
        if self.image_group:
            data["image_group"] = self.image_group
        if self.fallback_text:
            data["fallback_text"] = self.fallback_text
        if self.action == "report_stage":
            data["stage"] = self.stage
            if self.stage_route != "auto":
                data["stage_route"] = self.stage_route
        if self.action in ("swipe", "scroll_shots"):
            data["from"] = list(self.from_point or [0, 0])
            data["to"] = list(self.to_point or [0, 0])
        if self.action == "scan_tap":
            # 翻页：有 from/to 就带上（拖动），有 wheel 就带上（滚轮），
            # 都没有就只点第一屏——别写出空值，那会让引擎以为要翻页。
            if self.from_point and self.to_point:
                data["from"] = list(self.from_point)
                data["to"] = list(self.to_point)
                data["max_scroll"] = int(self.scroll_max)
            if self.wheel:
                data["wheel"] = int(self.wheel)
        if self.action == "scroll_shots":
            data["file"] = self.file or f"{slugify(self.name, 'shot')}_{{n}}.png"
            data["max"] = int(self.scroll_max)
            data["same"] = int(self.scroll_same)
            for field_name in ("list_region", "item_region", "continue_colors", "wheel", "end_marker", "first_item_region"):
                value = getattr(self, field_name)
                if value:
                    data[field_name] = value
            data["duration_ms"] = int(self.duration_ms)
        if self.action == "swipe_to":
            data["direction"] = self.direction
            data["distance"] = round(float(self.distance), 3)
            data["duration_ms"] = int(self.duration_ms)
        if self.action == "swipe":
            data["duration_ms"] = int(self.duration_ms)
        if self.action == "input":
            data["text"] = self.text
        if self.action == "key":
            data["key"] = self.key
        if self.action == "navigate":
            data["keys"] = list(self.nav_keys)
            data["max_steps"] = int(self.max_steps)
        if self.action == "wait":
            data["seconds"] = round(float(self.seconds), 3)
        if self.action == "shot":
            data["file"] = self.file or f"{slugify(self.name, 'shot')}.png"
            if self.masks:
                data["masks"] = [list(m) for m in self.masks]
            if self.crop:
                data["crop"] = list(self.crop)
        if self.action == "stop":
            data["reason"] = self.reason
        if self.action == "branch":
            # 命不命中各跑一段；两段都是普通步骤列表，可再嵌套分支
            data["then"] = [s.as_dict() for s in self.then_steps]
            data["else"] = [s.as_dict() for s in self.else_steps]
            # 真 if/else 的两条出口（按流程项名字跳）。只有填了才写，
            # 老脚本的导出结果一个字节都不变。
            if self.then_to.strip():
                data["then_to"] = self.then_to.strip()
            if self.else_to.strip():
                data["else_to"] = self.else_to.strip()
            if self.jump_to.strip():
                data["jump_to"] = self.jump_to.strip()
            if self.max_loops != 3:
                data["max_loops"] = max(1, int(self.max_loops))
        if self.action in ("detect_tap", "detect"):
            # 照 studio-contract.md：找什么用顶层字段 label / region，
            # 开关和模型清单在 flow.json 的 vision 段，这一步只写自己的东西。
            data["label"] = self.vision_label
            if self.vision_region:
                data["region"] = [int(v) for v in self.vision_region]
        if self.action == "vision_sequence":
            # 有序多点：**不写 label/region**——引擎的 vision_sequence 不读它们，
            # 要点的位置和候选区都在模型清单里（question_rect / background_rect）。
            data["task"] = self.vision_task.strip() or "ordered_match"
            if abs(self.per_point_wait - 0.35) > 1e-6:
                data["per_point_wait"] = round(float(self.per_point_wait), 3)
        # timeout 是 vmharvest 的必填字段（默认 10.0），这里一律写出来，
        # 这样别人读到的脚本字段完整、和我们读回去的结果完全一样。
        data["timeout"] = round(float(self.timeout), 3)
        if self.on_missing != "retry":
            data["on_missing"] = self.on_missing
        if self.retries != 3:
            data["retries"] = int(self.retries)
        if abs(self.after_wait - 0.5) > 1e-6:
            data["after_wait"] = round(float(self.after_wait), 3)
        if self.jitter:
            data["jitter"] = int(self.jitter)
        if self.offset:
            data["offset"] = [int(self.offset[0]), int(self.offset[1])]
        if self.comment:
            data["//"] = self.comment
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Step":
        raw = dict(raw or {})
        step = cls(
            name=str(raw.get("name") or raw.get("action") or "步骤"),
            action=str(raw.get("action") or "tap"),
        )
        if "match" in raw:
            step.match = Match.from_dict(raw["match"])
        if "expect" in raw:
            step.expect = Match.from_dict(raw["expect"])
        if "when" in raw:
            step.when = Match.from_dict(raw["when"])
        if raw.get("unless"):
            step.unless = Match.from_dict(raw["unless"])
        step.image_group = str(raw.get("image_group") or "")
        step.fallback_text = str(raw.get("fallback_text") or "")
        if "from" in raw:
            step.from_point = [int(v) for v in raw["from"]][:2]
        if "to" in raw:
            step.to_point = [int(v) for v in raw["to"]][:2]
        step.duration_ms = int(raw.get("duration_ms", 300))
        step.text = str(raw.get("text") or "")
        step.stage = str(raw.get("stage") or "success")
        step.stage_route = str(raw.get("stage_route", "auto"))
        try:
            step.wheel = int(raw.get("wheel") or 0)
        except (TypeError, ValueError):
            step.wheel = 0
        step.key = str(raw.get("key") or "back")
        step.seconds = float(raw.get("seconds", 1.0))
        if step.action in RECIPES:
            step.options = copy.deepcopy(raw.get("options", RECIPES[step.action].defaults))
        step.file = str(raw.get("file") or "")
        step.masks = [[int(v) for v in row] for row in raw.get("masks", []) if isinstance(row, (list, tuple))]
        if raw.get("crop"):
            step.crop = [int(v) for v in raw["crop"]]
        step.timeout = float(raw.get("timeout", 10.0))
        step.retries = int(raw.get("retries", 3))
        step.after_wait = float(raw.get("after_wait", 0.5))
        step.on_missing = str(raw.get("on_missing", "retry"))
        step.reason = str(raw.get("reason") or "")
        step.jitter = int(raw.get("jitter", 0))
        raw_offset = raw.get("offset")
        if isinstance(raw_offset, (list, tuple)) and len(raw_offset) == 2:
            step.offset = [int(raw_offset[0]), int(raw_offset[1])]
        step.direction = str(raw.get("direction") or "up")
        step.distance = float(raw.get("distance", 0.5))
        if isinstance(raw.get("keys"), list):
            step.nav_keys = [str(v) for v in raw["keys"]]
        step.max_steps = int(raw.get("max_steps", 4))
        step.scroll_max = int(raw.get("max", 4))
        step.scroll_same = int(raw.get("same", 2))
        step.first_item_region = raw.get("first_item_region") or None
        step.end_marker = list(raw.get("end_marker") or [])
        step.list_region = raw.get("list_region") or None
        step.item_region = raw.get("item_region") or None
        step.continue_colors = list(raw.get("continue_colors") or [])
        # 分支的两段子步骤：递归读，允许更深层嵌套
        for key, target in (("then", "then_steps"), ("else", "else_steps")):
            rows = raw.get(key)
            if isinstance(rows, list):
                setattr(step, target, [cls.from_dict(r) for r in rows
                                       if isinstance(r, dict)])
        step.jump_to = str(raw.get("jump_to") or "")
        step.then_to = str(raw.get("then_to") or "")
        step.else_to = str(raw.get("else_to") or "")
        step.max_loops = max(1, _int_or_zero(raw.get("max_loops")) or 3)
        # 视觉检测：label / region 是顶层字段（不是 match），照 contract 写
        step.vision_label = str(raw.get("label") or "")
        raw_region = raw.get("region")
        if isinstance(raw_region, (list, tuple)) and len(raw_region) == 4:
            try:
                step.vision_region = [int(v) for v in raw_region]
            except (TypeError, ValueError):
                step.vision_region = None
        # 有序多点
        step.vision_task = str(raw.get("task") or "ordered_match")
        try:
            step.per_point_wait = max(0.0, min(5.0,
                                             float(raw.get("per_point_wait") or 0.35)))
        except (TypeError, ValueError):
            step.per_point_wait = 0.35
        step.comment = str(raw.get("//") or "")
        return step

    def apply_scroll_options(self, options: dict) -> None:
        for key, attr in SCROLL_ATTRS.items():
            if key in options:
                setattr(self, attr, copy.deepcopy(options[key]))

    def validate(self, where: str, issues: list[Issue]) -> None:
        if not self.name.strip():
            issues.append(Issue("error", where, "步骤没有名字"))
        if self.action not in ACTIONS and self.action != "stop":
            issues.append(Issue("error", where, f"动作 {self.action!r} 不支持",
                                f"可选：{' / '.join(ACTIONS)}"))
            return
        if self.on_missing not in ON_MISSING:
            issues.append(Issue("error", where, f"on_missing={self.on_missing!r} 不支持"))
        if self.action in ("tap", "long_press", "shot", "check", "stop") and self.match is None:
            issues.append(Issue("error", where, f"{ACTION_LABELS.get(self.action, (self.action,))[0]} 缺少定位方式"))
        if self.match is not None:
            self.match.validate(where, issues)
        if self.expect is not None:
            self.expect.validate(f"{where}（完成判定）", issues)
        if self.action == "report_stage" and self.stage_route not in ("auto", "pc", "mobile"):
            issues.append(Issue("error", where, f"上报通道 {self.stage_route!r} 不支持"))
        if self.action == "swipe" and (not self.from_point or not self.to_point):
            issues.append(Issue("error", where, "滑动需要起点和终点"))
        if self.action == "wait" and not 0 < self.seconds <= 600:
            issues.append(Issue("error", where, "等待秒数需在 0~600"))
        if self.action == "shot" and self.file and not SHOT_RE.fullmatch(self.file):
            issues.append(Issue("error", where, f"截图文件名不合法：{self.file}",
                                "只能字母数字和 _ . -，必须以 .png 结尾"))
        if self.action == "scroll_shots":
            if "{n}" not in (self.file or ""):
                issues.append(Issue("error", where, "滚动连拍的文件名需要 {n} 占位"))
            if not 1 <= self.scroll_max <= 20:
                issues.append(Issue("error", where, "滚动连拍 max 需在 1~20"))
            if not 1 <= self.scroll_same <= self.scroll_max:
                issues.append(Issue("error", where, f"连续相同张数需在 1~{self.scroll_max}"))
        if self.action == "swipe_to":
            if self.direction not in DIRECTIONS:
                issues.append(Issue("error", where, f"方向 {self.direction!r} 不支持"))
            if not 0.05 <= self.distance <= 0.95:
                issues.append(Issue("error", where, "滑动距离需在 0.05~0.95"))
        if self.action == "branch":
            # 分支要认的文字：可以是写死的，也可以是调度器下发的占位符
            if self.match is None or self.match.by != "ocr" or not self.match.text.strip():
                issues.append(Issue("error", where, "条件分支需要一段要认的文字",
                                    "可以写死，也可以写 {{server}} 这类占位符，"
                                    "由采集端替换成调度器下发的值"))
            # 两段都空：**只是警告**，不拦推送。
            #
            # 为什么不是 error：「只判断有没有某段字」这块积木的模板本来
            # 两段就是空的——它是给用户在流程里填内容的起点。报 error 会
            # 让这块积木一装进游戏就把整个流程判成推不出去。
            # 引擎那边空分段也只是提示一句就继续（runner._run_branch），
            # 所以推到设备上不会崩，只是这一步什么都没做——够得上提醒，
            # 够不上拦住。
            if not self.then_steps and not self.else_steps:
                issues.append(Issue("warn", where, "条件分支两段都是空的",
                                    "这一步只会判断、不会做任何事；"
                                    "往「命中」或「没命中」里放要做的事"))
            if not 1 <= int(self.max_loops) <= 50:
                issues.append(Issue("error", where, "最多循环次数需在 1~50"))
            # 子步骤递归校验，嵌套再深也要查
            for key, label in (("then_steps", "命中"), ("else_steps", "没命中")):
                for index, child in enumerate(getattr(self, key)):
                    child.validate(f"{where} · {label}第 {index + 1} 步", issues)
        if not 0 <= self.jitter <= 40:
            issues.append(Issue("error", where, "随机抖动需在 0~40"))
        if self.offset is not None:
            if (not isinstance(self.offset, (list, tuple)) or len(self.offset) != 2):
                issues.append(Issue("error", where, "相对位移必须是 [dx, dy] 两个整数"))
            else:
                try:
                    dx, dy = int(self.offset[0]), int(self.offset[1])
                except (TypeError, ValueError):
                    issues.append(Issue("error", where, "相对位移必须是整数"))
                else:
                    if abs(dx) > 2000 or abs(dy) > 2000:
                        issues.append(Issue("error", where, "相对位移超出合理范围",
                                            "偏移是以像素为单位的，通常几十到几百"))
                    elif (dx, dy) == (0, 0):
                        issues.append(Issue("warn", where, "相对位移是 [0,0]，等于没写"))
        if not valid_step_timeout(self.timeout):
            issues.append(Issue("error", where, "超时需为正数，单位为秒，保留三位小数"))


@dataclass
class Block:
    """积木：可复用的动作组。"""

    id: str = field(default_factory=lambda: new_id())
    key: str = "block"
    label: str = ""
    icon: str = "▶"
    color: str = "#5B8DEF"
    steps: list[Step] = field(default_factory=list)
    file: str = ""
    expect: Match | None = None
    when: Match | None = None
    use: str = ""
    description: str = ""

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "key": self.key, "label": self.label or self.key, "icon": self.icon,
            "color": self.color, "description": self.description,
            "use": self.use, "file": self.file,
            "steps": [s.as_dict() for s in self.steps],
            "_id": self.id,
        }
        if self.expect is not None:
            data["expect"] = self.expect.as_dict()
        if self.when is not None:
            data["when"] = self.when.as_dict()
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Block":
        return cls(
            id=str(raw.get("_id") or new_id()),
            key=str(raw.get("key") or "block"),
            label=str(raw.get("label") or raw.get("key") or ""),            icon=str(raw.get("icon") or "▶"),
            color=str(raw.get("color") or "#5B8DEF"),
            steps=[Step.from_dict(s) for s in raw.get("steps", [])],
            file=str(raw.get("file") or ""),
            expect=Match.from_dict(raw["expect"]) if raw.get("expect") else None,
            # flow.json 里页面前置条件叫 requires，内部叫 when
            when=Match.from_dict(raw.get("requires") or raw["when"])
            if (raw.get("requires") or raw.get("when")) else None,
            use=str(raw.get("use") or ""),
            description=str(raw.get("description") or ""),
        )

    def validate(self, where: str, issues: list[Issue], all_keys: set[str]) -> None:
        if not KEY_NAME_RE.fullmatch(self.key or ""):
            issues.append(Issue("error", where, f"积木 key 不合法：{self.key!r}",
                                "小写字母开头，仅 a-z 0-9 _"))
        if self.file and not SHOT_RE.fullmatch(self.file):
            issues.append(Issue("error", where, f"产出文件名不合法：{self.file}"))
        if self.use and self.use not in all_keys:
            issues.append(Issue("error", where, f"引用了不存在的积木：{self.use}"))
        for index, step in enumerate(self.steps):
            step.validate(f"{where} · 步骤 {index + 1}", issues)
        if self.expect is not None:
            self.expect.validate(f"{where}（完成判定）", issues)


@dataclass
class Flow:
    """流程：积木的有序组合。items 里每项要么是积木引用，要么是内联控制步骤。"""

    id: str = field(default_factory=lambda: new_id())
    key: str = "flow"
    label: str = ""
    description: str = ""
    enabled: bool = True
    items: list[dict[str, Any]] = field(default_factory=list)
    #: 游离积木：画在图上的空白处、**还没接进流程**的积木块。
    #:
    #: 为什么不放进 ``items``：``items`` 的顺序就是执行顺序，放进去它就被执行了。
    #: 拖到空白处新建的积木先落在这里，等用户把它拖到两个节点之间才接进流程。
    #: 只存 studio.json，**永不导出到 flow.json**，引擎完全看不到。
    floating: list[dict[str, Any]] = field(default_factory=list)
    #: **连线的独立数据**，照 AntV G6 的模型：`[[source_id, target_id], ...]`
    #:
    #: 关键区别：连线是**独立对象**，不是"两项相邻"推导出来的。
    #: 所以删线 = 从这张表里删掉一条，节点、顺序、位置全都不受影响。
    #: 这是用户反复要的"删线只删线"。
    #:
    #: 只在 studio.json 里存；推进 flow.json 时按它决定顺序——
    #: 从上往下沿着连线走，走不到的（没接上的）就不推。
    edges: list[list[str]] = field(default_factory=list)
    #: **用户手动指定的起点**（流程项 id）。空 = 自动挑。
    #:
    #: 自动挑的规则是「没有入线的节点里排在 items 最前的那个」。但有环的时候
    #: 每个节点都有入线，自动挑就退化成 items[0]，用户没法表达"从中间那块开始"。
    #: 图上那个绿点画的就是这个起点，右键「设为起点」写这里。
    #:
    #: 只在 studio.json 里存，不导出——导出的是 run_order() 走出来的最终顺序，
    #: 起点已经体现在那份顺序里了。
    start_id: str = ""
    #: extends：继承另一个流程（原样透传；本应用里编辑 items 就是最终结果）
    extends: str = ""
    #: 该流程产出的业务图文件名（按出现顺序推导，可在 GUI 里看）
    color: str = "#7B61FF"
    # None 表示积木流程。空字符串保留为可保存、尚未完成的源码草稿。
    python_source: str | None = None

    def python_path(self) -> str:
        if (not KEY_NAME_RE.fullmatch(self.key)
                or self.key in {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                                *(f"lpt{i}" for i in range(1, 10))}):
            raise ValueError(f"不能用作 Python 流程文件名的 key：{self.key!r}")
        return f"python_flows/{self.key}.py"

    def validate_python(self) -> None:
        from .python_flow import validate_python_source

        self.python_path()
        validate_python_source(self.python_source, self.key)

    def python_descriptor(self) -> dict[str, str]:
        return {"path": self.python_path(), "runtime": "python-v1"}

    def block_keys(self) -> list[str]:
        return [str(i.get("block")) for i in self.items if i.get("kind") == "block"]

    # --- 连线（照 G6 的数据模型：连线是独立对象） ---------------------
    def link_edges(self) -> list[list[str]]:
        """当前有效的连线（两端节点都还在，流程项和游离积木都算）。

        游离积木也要算进来：用户可以先画好 "游离积木 → 流程节点" 的线，
        再把游离积木接进流程。要是这里把游离子过滤掉，那条线就会消失，
        用户看到的是"游离积木连不上"。

        每项是 ``[src, dst]``；分支积木从某个出点拉出来的线带第三位
        ``"then"`` / ``"else"``，记着它从哪个出口出去。**一条线就画一根**——
        用户从左边出口拖的，就只该有左边那根，不能连上之后变成两根。
        """
        alive = {str(i.get("id") or "") for i in self.items}
        alive |= {str(i.get("id") or "") for i in self.floating}
        out: list[list[str]] = []
        for edge in self.edges:
            if not isinstance(edge, (list, tuple)) or len(edge) < 2:
                continue
            src, dst = str(edge[0]), str(edge[1])
            if src in alive and dst in alive and src != dst:
                side = str(edge[2]) if len(edge) > 2 and edge[2] else ""
                out.append([src, dst, side] if side else [src, dst])
        return out

    def edge_side(self, src: str, dst: str) -> str:
        """这条线从分支的哪个出口出去；不是分支口的线返回空串。"""
        for edge in self.link_edges():
            if edge[0] == src and edge[1] == dst:
                return edge[2] if len(edge) > 2 else ""
        return ""

    def ensure_edges(self) -> None:
        """老数据（没有 edges 字段）→ 按列表顺序自动生成一条链。"""
        if self.edges:
            return
        ids = [str(i.get("id") or "") for i in self.items]
        self.edges = [[a, b] for a, b in zip(ids, ids[1:]) if a and b]

    def remove_edge(self, src: str, dst: str) -> bool:
        """删掉一条连线。**只删连线数据**，节点和顺序都不动。"""
        self.ensure_edges()
        before = len(self.edges)
        self.edges = [e for e in self.edges
                      if not (isinstance(e, (list, tuple)) and len(e) >= 2
                              and str(e[0]) == src and str(e[1]) == dst)]
        return len(self.edges) != before

    def add_edge(self, src: str, dst: str, side: str = "") -> bool:
        """加一条连线（已存在就不重复加）。

        ``side`` 是分支出口名（``then`` / ``else``）：从哪个出口拉的就记哪个，
        画的时候只画那一根，不会连上后就冒出两根。
        """
        self.ensure_edges()
        if not src or not dst or src == dst:
            return False
        for edge in self.link_edges():
            if edge[0] == src and edge[1] == dst:
                # 已经连着：如果是同一对端、但这次指明了另一个出口，
                # 就更新出口，不再加一条重复的线。
                if side and len(edge) < 3:
                    for stored in self.edges:
                        if (isinstance(stored, (list, tuple)) and len(stored) >= 2
                                and str(stored[0]) == src and str(stored[1]) == dst):
                            while len(stored) < 3:
                                stored.append("")
                            stored[2] = side
                            return True
                return False
        self.edges.append([src, dst, side] if side else [src, dst])
        return True

    def start_node_id(self) -> str:
        """执行起点是哪一块。用户指定过就用指定那块（还在才认）。

        指定的那块如果被删了、或者跑到 floating 里去了，就退回自动规则，
        不能让一个指向空气的 start_id 把整条流程卡成空。
        """
        ids = {str(i.get("id") or "") for i in self.items}
        want = str(self.start_id or "")
        if want and want in ids:
            return want
        if not self.items:
            return ""
        incoming: set[str] = set()
        for edge in self.link_edges():
            incoming.add(edge[1])
        starts = [str(i.get("id") or "") for i in self.items
                  if str(i.get("id") or "") not in incoming]
        return starts[0] if starts else str(self.items[0].get("id") or "")

    def run_order(self) -> list[dict[str, Any]]:
        """从起点开始**沿着连线往下走**，得到真正会执行的那串积木。

        走不到的（没接上的）不执行——这就是"没接上的流程不运行"。
        同一个节点可能出现多次（循环连线），加了次数上限防止死循环。
        """
        self.ensure_edges()
        by_id = {str(i.get("id") or ""): i for i in self.items}
        if not by_id:
            return []
        outgoing: dict[str, list[str]] = {}
        for edge in self.link_edges():
            outgoing.setdefault(edge[0], []).append(edge[1])
        # 起点：用户右键「设为起点」指定过的优先，否则自动挑
        start = self.start_node_id()

        # 分支节点的两个出口：命中/未命中各有自己的下游。
        #
        # 以前这里只取 `nxt[0]`，于是分支的第二条出口（以及那条支路上的
        # 整串积木）**根本不会出现在执行顺序里**，导出时被静默丢掉。
        # 用户在图上看得到那条橙色虚线，但 flow.json 里没有它——
        # 实测「区服判断 --else--> 坐标点击」就整个消失了。
        branch_side: dict[str, dict[str, str]] = {}
        for edge in self.link_edges():
            side = edge[2] if len(edge) > 2 else ""
            if side in ("then", "else"):
                branch_side.setdefault(edge[0], {})[side] = edge[1]

        # ---- 第一步：走主线 -------------------------------------------
        #
        # 主线 = 从起点开始，每个节点走"不是分支出口"的那条边。
        # 分支的两条出口先不跟，它们单独算（下一步），否则会从支路一路
        # 走到底、把整条主线又走一遍。
        main: list[str] = []
        seen: dict[str, int] = {}
        node = start
        guard = 0
        while node and node in by_id and guard < len(by_id) * 3:
            guard += 1
            seen[node] = seen.get(node, 0) + 1
            if seen[node] > 3:
                break
            main.append(node)
            nxt = outgoing.get(node) or []
            sides = branch_side.get(node, {})
            plain = [dst for dst in nxt if dst not in sides.values()]
            node = (plain or nxt or [""])[0]

        # ---- 第二步：把支路展开成有序列表 ------------------------------
        #
        # 每条支路从出口开始往下走，**遇到主线上的节点就停**——那个节点
        # 是汇合点，主线稍后自己会执行它，支路里不该重复。
        def expand(side_start: str) -> list[str]:
            out: list[str] = []
            walk = side_start
            local: dict[str, int] = {}
            while walk and walk in by_id and walk not in main:
                local[walk] = local.get(walk, 0) + 1
                if local[walk] > 3:
                    break
                out.append(walk)
                nxt = outgoing.get(walk) or []
                walk = nxt[0] if nxt else ""
            return out

        # ---- 第三步：按主线顺序拼起来 ----------------------------------
        #
        # 分支节点后面紧跟它的两条支路（then 优先），这样导出时支路上的
        # 积木紧挨着分支，`then_to`/`else_to` 按名字就能找到它们。
        order: list[dict[str, Any]] = []
        for node_id in main:
            order.append(by_id[node_id])
            sides = branch_side.get(node_id, {})
            for side in ("then", "else"):
                for item_id in expand(sides.get(side, "")):
                    order.append(by_id[item_id])
        return order

    def branch_targets(self) -> dict[str, dict[str, str]]:
        """分支节点 id → ``{"then": 目标项 id, "else": 目标项 id}``。

        导出时用它写 ``then_to`` / ``else_to``（引擎按**名字**跳转，
        所以 publish 会把 id 换成流程项名字）。
        """
        self.ensure_edges()
        alive = {str(i.get("id") or "") for i in self.items}
        out: dict[str, dict[str, str]] = {}
        for edge in self.link_edges():
            src, dst = edge[0], edge[1]
            side = edge[2] if len(edge) > 2 else ""
            if side in ("then", "else") and src in alive and dst in alive:
                out.setdefault(src, {})[side] = dst
        return out

    def unreachable_ids(self) -> list[str]:
        """在 ``items`` 里、但 ``run_order()`` 走不到的积木 id。

        典型来源：把线删了。用户的原则是"删线只删线"——节点留在流程列表里
        （所以还在 ``items``），但那一段从此**不执行**也不导出。
        界面得把这件事说出来，不能让它在列表里安安静静待着、看起来像还在跑。
        """
        ran = {str(i.get("id") or "") for i in self.run_order()}
        return [str(i.get("id") or "") for i in self.items
                if str(i.get("id") or "") and str(i.get("id") or "") not in ran]

    def as_dict(self) -> dict[str, Any]:
        data = {"key": self.key, "label": self.label or self.key,
                "description": self.description, "enabled": self.enabled,
                "extends": self.extends,
                "color": self.color, "items": copy.deepcopy(self.items), "_id": self.id}
        if self.python_source is not None:
            data["python_source"] = self.python_source
        if self.floating:
            data["_floating"] = copy.deepcopy(self.floating)
        if self.edges:
            data["_edges"] = [list(p) for p in self.edges]
        if self.start_id:
            data["_start"] = self.start_id
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Flow":
        items = []
        for item in raw.get("items", []):
            if isinstance(item, str):
                # 原始写法：'@片段' 或积木名
                items.append({"kind": "fragment" if item.startswith("@") else "block",
                              "block": item, "disabled": False, "id": new_id()})
                continue
            if not isinstance(item, dict):
                continue
            entry = dict(item)
            entry.setdefault("id", new_id())
            entry.setdefault("kind", "block")
            items.append(entry)
        # 读盘时清掉一类脏数据：同一个 id 既在 items 又在 floating。
        # 那种节点会一边拿到执行序号、一边被画成虚线"未接入"，自相矛盾。
        # 以 items 里的身份为准（它既然在流程里执行，就不是游离的）。
        item_ids = {str(i.get("id") or "") for i in items}
        floating: list[dict] = []
        seen: set[str] = set()
        for entry in (raw.get("_floating") or []):
            if not isinstance(entry, dict):
                continue
            entry = dict(entry)
            entry_id = str(entry.get("id") or "")
            if entry_id and (entry_id in item_ids or entry_id in seen):
                continue
            if entry_id:
                seen.add(entry_id)
            floating.append(entry)
        # 连线数据。老数据没有 _edges → 留空，后面 ensure_edges() 会按
        # 列表顺序生成一条链，行为和以前一致。
        #
        # 注意第三位：分支出口的连线存成 [src, dst, "then"|"else"]。
        # 这里以前写死 `len(pair) == 2`，于是带出口名的线**读盘时直接被丢掉**，
        # 表现就是"明明保存了，重启后分支积木的线没了"。
        edges: list[list[str]] = []
        for pair in (raw.get("_edges") or []):
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            a, b = str(pair[0]), str(pair[1])
            if not a or not b or a == b:
                continue
            side = str(pair[2]) if len(pair) > 2 and pair[2] else ""
            edges.append([a, b, side] if side else [a, b])
        return cls(
            id=str(raw.get("_id") or new_id()),
            key=str(raw.get("key") or "flow"),
            label=str(raw.get("label") or raw.get("key") or ""),
            description=str(raw.get("description") or ""),
            enabled=bool(raw.get("enabled", True)),
            items=items,
            floating=floating,
            edges=edges,
            start_id=str(raw.get("_start") or ""),
            extends=str(raw.get("extends") or ""),
            color=str(raw.get("color") or "#7B61FF"),
            python_source=raw.get("python_source") if isinstance(raw.get("python_source"), str) else None,
        )

    def validate(self, where: str, issues: list[Issue], block_keys: set[str]) -> None:
        if not KEY_NAME_RE.fullmatch(self.key or ""):
            issues.append(Issue("error", where, f"流程 key 不合法：{self.key!r}"))
        if self.python_source is not None:
            try:
                self.validate_python()
            except ValueError as exc:
                issues.append(Issue("error", where, str(exc), "修正源码后重新校验"))
            return
        active = [i for i in self.items if not i.get("disabled")]
        if self.enabled and not active:
            issues.append(Issue("error", where, "流程里没有启用的项目", "从左侧积木库拖一块进来"))
        for index, item in enumerate(self.items):
            if item.get("kind") != "block":
                continue
            if item.get("block") not in block_keys:
                issues.append(Issue("error", f"{where} · 第 {index + 1} 项",
                                    f"引用了不存在的积木：{item.get('block')}"))


def flow_item_names(items: list[dict[str, Any]], block_label) -> list[str]:
    """流程里每一项"叫什么"。必须和引擎 ``_origin_label`` 的取值规则一致。

    引擎（``blocks.py:416``）：``call.label or block.label or block.name``，
    studio 这边（图视图 ``_label_of``）是 ``item["label"] or block.label or key``。
    两边不一致的话，studio 让用户选的跳转目标名字会引擎认不出来。
    """
    names: list[str] = []
    for item in items:
        if item.get("kind") not in (None, "block", "fragment"):
            continue
        own = str(item.get("label") or "").strip()
        block = str(item.get("block") or "").lstrip("@")
        if not block:
            continue
        names.append(own or block_label(block) or block)
    return names


def _iter_branch_steps(steps: list["Step"]):
    """递归找出所有分支步骤（含 then/else 里嵌套的分支）。"""
    for step in steps:
        if step.action == "branch":
            yield step
            yield from _iter_branch_steps(step.then_steps)
            yield from _iter_branch_steps(step.else_steps)
        else:
            yield from _iter_branch_steps(step.then_steps)
            yield from _iter_branch_steps(step.else_steps)


def resolve_jump_target(target: str, names: list[str]) -> int | None:
    """模拟引擎的三级匹配，返回落点下标；找不到返回 None。

    必须和 ``vmharvest.runner._build_jump_index`` 一致，否则 studio 说
    "能找到"而引擎说"找不到"，用户会被两头的话弄糊涂。
    """
    if not target:
        return None
    for index, name in enumerate(names):
        if name == target:
            return index
    for index, name in enumerate(names):
        if name.startswith(target + " · "):
            return index
    return None


@dataclass
class InputSetting:
    """操作模式：写进 ``flow.json`` 的 ``input`` 段，让采集端按脚本声明的方式操作。

    契约（与 vmharvest-agent-pc 的 ``winwindow.py`` 对齐）::

        "input": {
          "mode": "send",          // send | post | auto
          "lock_cursor": true      // 采集期间把光标锁在游戏窗口内
        }

    * ``send`` —— SendInput 真实鼠标：物理光标会动，必须前台
    * ``post`` —— PostMessage 后台点击：不抢窗口、光标不动；被拒时**不回退**
    * ``auto`` —— 先试 post，不行再退回 send（引擎现在就是这样）
    * ``lock_cursor`` —— 独立开关，true 时采集期间 ClipCursor 锁在客户区

    为什么放在脚本里而不是全局配置：不同游戏、不同窗口**能用的方式不一样**。
    ``_fy_keys`` 在烽烟破晓上实测必须用 ``send``；别的游戏 post 就够。
    没写这个段时采集端保持 ``auto``，不影响已有脚本。

    **Android 是另一套**，见 :class:`AndroidInputSetting`——那边的"输入方式"
    是 shell / uinput / sendevent，"auto" 两边都有但含义完全不同，
    所以分成两段而不是塞进同一个 ``mode``。
    """

    #: 采集端默认 auto（探测）；这里默认 auto 以保持行为不变
    mode: str = "auto"
    lock_cursor: bool = False
    #: Android 端的注入方式（见 AndroidInputSetting）。None = 不写给 app。
    android: "AndroidInputSetting | None" = None
    pace_level: int = 0
    natural_click: bool = False
    adaptive_scroll: bool = False
    confirm_screen: bool = False
    hover_ms: int = 120
    contact_ms: int = 150
    sample_ms: int = 200
    stable_frames: int = 2

    # wire key, displayed label, minimum, maximum, default
    TUNING = (
        ("hover_ms", "按下前悬停（毫秒）", 0, 500, 120),
        ("contact_ms", "按住时长（毫秒）", 20, 500, 150),
        ("sample_ms", "观察间隔（毫秒）", 50, 2000, 200),
        ("stable_frames", "连续稳定帧数", 2, 10, 2),
    )

    MODES = ("auto", "send", "post")
    LABELS = {
        "auto": "自动（先试后台，不行退回真实鼠标）",
        "send": "真实鼠标（SendInput，要前台）",
        "post": "后台点击（PostMessage，不抢窗口）",
    }
    HINTS = {
        "auto": "默认。能后台就后台，不行自动改用真实鼠标——最省心。",
        "send": "物理光标会动、窗口会被拉到前台。"
                "后台点击被游戏拒绝时（烽烟破晓这类）必须用它。",
        "post": "不抢窗口、光标不动，可以多开。被拒时**直接报错**，不会偷偷改用真实鼠标。",
    }

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"mode": self.mode}
        if self.pace_level:
            data["pace_level"] = self.pace_level
        for feature in ("natural_click", "adaptive_scroll", "confirm_screen"):
            if getattr(self, feature):
                data[feature] = True
        for key, _, _, _, default in self.TUNING:
            if getattr(self, key) != default:
                data[key] = getattr(self, key)
        # lock_cursor 只在打开时写：默认不锁，写出来反而会让采集端以为要锁
        if self.lock_cursor:
            data["lock_cursor"] = True
        # Android 段只在用户真的选过、且不是默认 auto 时才写，
        # 保证老脚本一个字节都不变（app 没这个段就用它自己的 auto）。
        if self.android is not None:
            extra = self.android.as_dict()
            if extra:
                data["android"] = extra
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "InputSetting":
        raw = raw if isinstance(raw, dict) else {}
        mode = str(raw.get("mode") or "").strip().lower()
        if mode not in cls.MODES:
            mode = "auto"
        android = raw.get("android")
        pace = raw.get("pace_level", 0)
        return cls(
            mode=mode,
            pace_level=pace if type(pace) is int and 0 <= pace <= 20 else 0,
            natural_click=raw.get("natural_click") is True,
            adaptive_scroll=raw.get("adaptive_scroll") is True,
            confirm_screen=raw.get("confirm_screen") is True,
            **{key: raw[key] for key, _, low, high, _ in cls.TUNING
               if type(raw.get(key)) is int and low <= raw[key] <= high},
            lock_cursor=bool(raw.get("lock_cursor", False)),
            android=(AndroidInputSetting.from_dict(android)
                     if isinstance(android, dict) else None),
        )

    def label(self) -> str:
        return self.LABELS.get(self.mode, self.mode)


@dataclass
class AndroidInputSetting:
    """**Android 专用**的输入注入方式，写进 ``input.android`` 段。

    和上面 exe 的 ``mode`` 是**两套东西**：exe 那边决定"用 SendInput 还是
    PostMessage"，这边决定"用 input 命令还是直接写设备节点"。共用一个
    ``mode`` 字段会打架（`auto` 两边都有但含义不同），所以分开放。

    契约::

        "input": {"mode": "auto", "android": {"mode": "sendevent"}}

    实测状态（2026-12-04，烽烟破晓所在的模拟器）：

    * ``shell`` —— ``su -c 'input tap x y'``。**永远可用**，最稳，
      代价是每次起进程 100~300ms。
    * ``sendevent`` —— 直接写 ``/dev/input/eventN``。工具在、触摸设备
      带 ``ABS_MT_POSITION_X/Y``，但**当时还没实际注入过事件**。
    * ``uinput`` —— 虚拟触摸设备。该机上内核注册了 ``/sys/class/misc/uinput``
      但**设备节点不存在**，``su`` 下 ``mknod`` 被 ``Operation not permitted``
      拒绝 → 用不了。别处有节点时可用。
    * ``auto`` —— 依次试 uinput → sendevent → shell（默认）。

    只列这四种：别的路子（UiAutomation.injectInputEvent、无障碍手势、
    scrcpy --input、ADB 端口转发）要么没测、要么不适用、要么已放弃，
    列出来只会让人选了却跑不通。实测可用后再加。
    """

    mode: str = "auto"

    MODES = ("auto", "shell", "sendevent", "uinput")
    LABELS = {
        "auto": "自动（依次试 uinput → sendevent → shell）",
        "shell": "input 命令（最稳，每次起进程慢一点）",
        "sendevent": "直接写触摸设备（快，需要 root）",
        "uinput": "虚拟触摸设备（最快，需要 /dev/uinput）",
    }
    HINTS = {
        "auto": "默认，最省心。探测到 uinput 可用就用它，不行退到 sendevent 再退到 shell。",
        "shell": "永远能用。用的是系统自带的 input，稳但慢"
                 "（每次点击都要起一个进程，100~300ms）。",
        "sendevent": "直接往 /dev/input/eventN 写事件，毫秒级。需要 root，"
                     "而且要能认出触摸设备（带 ABS_MT_POSITION_X/Y）。",
        "uinput": "往 /dev/uinput 建虚拟触摸设备，最快。"
                  "很多机器没有这个节点（内核注册了但没创建），选它可能跑不通——"
                  "不确定就用 auto。",
    }
    #: 默认值：没写这个段时 app 自己就是 auto。
    DEFAULT = "auto"

    def as_dict(self) -> dict[str, Any]:
        """默认 auto 不写出去——老脚本要保持"没有这个段"。"""
        return {} if self.mode == self.DEFAULT else {"mode": self.mode}

    @classmethod
    def from_dict(cls, raw: Any) -> "AndroidInputSetting":
        raw = raw if isinstance(raw, dict) else {}
        mode = str(raw.get("mode") or "").strip().lower()
        if mode not in cls.MODES:
            mode = cls.DEFAULT
        return cls(mode=mode)

    def label(self) -> str:
        return self.LABELS.get(self.mode, self.mode)


#: 突发失败规则能认的「什么情况」
FAILURE_TRIGGERS = ("text", "fail_streak", "frozen", "blank", "timeout", "empty_ocr")
FAILURE_TRIGGER_LABELS = {
    "text": "屏幕上有某段字",
    "fail_streak": "连续几步都没成功",
    "frozen": "画面一直没变（卡加载）",
    "blank": "全黑或全白（游戏挂了）",
    "timeout": "某一步超时",
    "empty_ocr": "OCR 认不出任何字",
}
#: 突发失败规则能做的「就干什么」
FAILURE_ACTIONS = ("relaunch", "retry", "retry_steps", "skip", "dismiss", "stop", "wait")
FAILURE_ACTION_LABELS = {
    "relaunch": "重进游戏（回桌面重新启动）",
    "retry": "重试当前这一步",
    "retry_steps": "重试最近 N 步（含当前步）",
    "skip": "跳过这一步继续",
    "dismiss": "关掉弹窗再试",
    "stop": "停下来报警",
    "wait": "等一会儿再试",
}


@dataclass
class FailureRule:
    """一条突发失败规则：**什么情况 → 就干什么**。

    跟流程/积木是一个路子：规则是列表，按顺序试，想加多少条加多少条，
    不限于几个固定复选框。

    ::

        {"when": "text", "text": "连接失败", "action": "relaunch"}
        {"when": "frozen", "frames": 5, "action": "wait", "seconds": 30}
        {"when": "fail_streak", "count": 2, "action": "stop"}

      ``when``      -- 见 :data:`FAILURE_TRIGGERS`
      ``action``    -- 见 :data:`FAILURE_ACTIONS`
      ``text``      -- when=text 时要认的文字（也可填弹窗动作见 dismiss_*）
      ``count``     -- when=fail_streak 时连续几步
      ``frames``    -- when=frozen 时连拍几张一样
      ``seconds``   -- action=wait 时等多少秒
      ``rounds``    -- action=relaunch 时最多重来几轮
      ``dismiss``   -- action=dismiss 时怎么关，格式同 game.dismiss
    """

    when: str = "text"
    action: str = "stop"
    text: str = ""
    count: int = 2
    frames: int = 3
    seconds: float = 10.0
    rounds: int = 1
    #: action=dismiss 时用哪条关闭动作（复用 game.dismiss 的写法）
    dismiss_press: str = "esc"
    retry_steps: int = 2
    max_hits: int = 3

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"when": self.when}
        if self.when == "text":
            data["text"] = self.text.strip()
        elif self.when == "fail_streak":
            data["count"] = max(1, int(self.count))
        elif self.when == "frozen":
            data["frames"] = max(2, int(self.frames))
        data["action"] = self.action
        if self.action == "relaunch":
            data["rounds"] = max(1, int(self.rounds))
        elif self.action == "wait":
            data["seconds"] = float(self.seconds)
        elif self.action == "dismiss":
            data["press"] = self.dismiss_press or "esc"
        elif self.action == "retry_steps":
            data["steps"] = max(1, int(self.retry_steps))
        if self.max_hits != 3:
            data["max_hits"] = max(1, int(self.max_hits))
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "FailureRule":
        raw = raw if isinstance(raw, dict) else {}
        when = str(raw.get("when") or "text")
        if when not in FAILURE_TRIGGERS:
            when = "text"
        action = str(raw.get("action") or "stop")
        if action not in FAILURE_ACTIONS:
            action = "stop"
        return cls(
            when=when, action=action,
            text=str(raw.get("text") or ""),
            count=max(1, _int_or_zero(raw.get("count")) or 2),
            frames=max(2, _int_or_zero(raw.get("frames")) or 3),
            seconds=float(raw.get("seconds") or 10.0),
            rounds=max(1, _int_or_zero(raw.get("rounds")) or 1),
            dismiss_press=str(raw.get("press") or "esc"),
            retry_steps=max(1, _int_or_zero(raw.get("steps")) or 2),
            max_hits=max(1, _int_or_zero(raw.get("max_hits")) or 3),
        )

    def summary(self) -> str:
        if self.when == "text":
            what = f'出现「{self.text.strip() or "？"}」'
        elif self.when == "fail_streak":
            what = f"连挂 {self.count} 步"
        elif self.when == "frozen":
            what = f"连拍 {self.frames} 张一样"
        else:
            what = FAILURE_TRIGGER_LABELS.get(self.when, self.when)
        doing = FAILURE_ACTION_LABELS.get(self.action, self.action)
        if self.action == "wait":
            doing = f"等 {self.seconds:g} 秒再试"
        elif self.action == "relaunch":
            doing = f"重进游戏（最多 {self.rounds} 轮）"
        elif self.action == "retry_steps":
            doing = f"重试最近 {self.retry_steps} 步（含当前步，最多触发 {self.max_hits} 次）"
        return f"{what} → {doing}"

    def validate(self, where: str, issues: list[Issue]) -> None:
        if self.when not in FAILURE_TRIGGERS:
            issues.append(Issue("error", where, f"情况 {self.when!r} 不支持",
                                f"可选：{' / '.join(FAILURE_TRIGGERS)}"))
        if self.action not in FAILURE_ACTIONS:
            issues.append(Issue("error", where, f"动作 {self.action!r} 不支持",
                                f"可选：{' / '.join(FAILURE_ACTIONS)}"))
        if self.when == "text" and not self.text.strip():
            issues.append(Issue("error", where, "要认的文字没填"))


@dataclass
class FailureSetting:
    """突发失败策略：一串规则，按顺序试，第一条命中的执行。

    跟 ``steps[].on_missing`` 不是一回事：那是**某一步**找不到东西怎么办，
    这里是**采集时整体出岔子**怎么兜底（卡加载、掉线、黑屏、连续失败…）。

    写成 ``failure.json``，``flow.json`` 的同名段也照带一份::

        "failure": {
          "rules": [
            {"when": "text", "text": "连接失败", "action": "relaunch", "rounds": 1},
            {"when": "frozen", "frames": 5, "action": "wait", "seconds": 30},
            {"when": "fail_streak", "count": 2, "action": "stop"}
          ]
        }
    """

    rules: list[FailureRule] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        if not self.rules:
            return {}
        return {"rules": [r.as_dict() for r in self.rules]}

    @classmethod
    def from_dict(cls, raw: Any) -> "FailureSetting":
        raw = raw if isinstance(raw, dict) else {}
        rows = raw.get("rules")
        if not isinstance(rows, list):
            # 兼容旧的固定字段写法（abort_after / relaunch / guard.*），翻成规则
            return cls(rules=_legacy_rules(raw))
        return cls(rules=[FailureRule.from_dict(r) for r in rows])

    def enabled(self) -> bool:
        return bool(self.rules)

    def validate(self, issues: list[Issue]) -> None:
        for index, rule in enumerate(self.rules):
            rule.validate(f"突发失败 #{index + 1}", issues)


def _legacy_rules(raw: dict[str, Any]) -> list[FailureRule]:
    """把第一版的固定字段翻成规则列表，老配置不丢。"""
    rules: list[FailureRule] = []
    abort = _int_or_zero(raw.get("abort_after"))
    if abort > 0:
        relaunch = bool(raw.get("relaunch", False))
        rules.append(FailureRule(
            when="fail_streak", count=abort,
            action="relaunch" if relaunch else "stop",
            rounds=max(1, _int_or_zero(raw.get("relaunch_rounds")) or 1)))
    guard = raw.get("guard") if isinstance(raw.get("guard"), dict) else {}
    if guard.get("blank"):
        rules.append(FailureRule(when="blank", action="stop"))
    if guard.get("frozen"):
        rules.append(FailureRule(
            when="frozen", frames=max(2, _int_or_zero(raw.get("frozen_frames")) or 3),
            action="stop"))
    if guard.get("empty_ocr"):
        rules.append(FailureRule(when="empty_ocr", action="stop"))
    return rules


@dataclass
class LaunchSetting:
    """启动游戏的方式：按**游戏**存一份，可以单独推送热更，不写进 flow.json。

    为什么跟采集端的「启动配置」不是一回事：采集端那份是**这台机器**的属性
    （``E:\\FengYan\\fy.exe`` 换台机器就不存在），而这里存的是**这个游戏怎么进**
    ——启动器上有几个入口、每个入口叫什么。这些跨机器通用，
    所以放 studio 里按游戏记一份，推一份 ``launch.json`` 就能热更。

    采集端把本机的 ``game_exe``/``launcher`` 路径留着，只覆盖这里这几项。

    **几个客户端就开几个**：``slots`` 是一个列表，一条 = 一个要开的入口。
    启动器上写着「1号客户端」「2号客户端」就加两条；只有一个「开始游戏」就加一条。
    不写死任何叫法，存的就是界面上那几个字，采集端做「包含即匹配」。

    契约::

        "launch": {
          "slots": ["1号客户端", "2号客户端"],
          "click_launcher": true,
          "click_mode": "auto",
          "check_after_click": true,
          "launch_timeout_s": 120,
          "prefer_launcher": true
        }
    """

    #: 要开的入口，一条一个，按顺序点；空 = 用采集端内置通用词
    slots: list[str] = field(default_factory=list)
    #: 走启动器时要不要点按钮（少数启动器自己会进游戏）
    click_launcher: bool = True
    #: **点启动按钮**用哪种输入方式：auto / send / post。
    #:
    #: 跟 ``flow.json`` 里的 ``input`` 段**不是一回事**：那个管整个采集过程，
    #: 这里只管"启动器上那个按钮怎么点"。启动器常常和游戏本体不是同一个程序，
    #: 能接受的方式也不一样——实测有的启动器后台点击没反应，必须真实鼠标。
    click_mode: str = "auto"
    #: 点完按钮后核对游戏窗口是否真的出来了
    check_after_click: bool = True
    #: 启动后等窗口出现最多几秒
    launch_timeout_s: float = 120.0
    #: 有启动器就优先走启动器
    prefer_launcher: bool = True
    #: 空闲预启动的停止画面，由框选拾取生成，自带小图，跨机器发布。
    stop_page: dict[str, Any] = field(default_factory=dict)
    prewarm_flow: str = ""
    task_flow: str = ""
    required_fields: list[str] = field(default_factory=lambda: ["server"])
    phase_configured: bool = field(default=False, compare=False, repr=False)
    #: 启动后把游戏窗口客户区固定成 ``(宽, 高)``；None = 不动。
    #:
    #: **为什么跟脚本走、不跟机器走**（引擎那边的原话）：窗口大小和脚本里
    #: ``region`` 的坐标是**配套**的——1280×720 下框的那块，到 1920×1080
    #: 就不是那块了。谁写的脚本谁知道该用多大。
    #:
    #: 引擎实测过的范围：宽 320~3840、高 240~2160，超出直接忽略并打日志。
    window_size: tuple[int, int] | None = None
    follow_window_size: bool = False
    #: 游戏窗口的标题（**可选**）。空 = 按游戏名去匹配窗口。
    #:
    #: 为什么需要：studio 的拾取要按标题找游戏窗口，而**游戏名和窗口标题
    #: 经常不是一回事**——实测「鹿鼎记怀旧」的窗口标题是
    #: 「鹿鼎记 · 自动上号截图」，按游戏名匹配永远找不到，用户看到的就是
    #: "明明有窗口，就是不给框选"。
    #:
    #: 这里只存**一个标题片段**，用来找窗口；它不进 ``launch.json``
    #: （那是采集端的事，采集端有自己的 ``game_exe``/``launcher``），
    #: 也不需要引擎认。
    window_title: str = ""

    #: 采集端按此模式为绑定窗口选择输入方式。
    #:
    #: 推的是**机制**，不是具体设备：HID 接口路径带本机 VID/PID/序列号，
    #: 换台机器就不一样，studio 无从知道。真正绑哪一路由采集端界面选，
    #: 这里只告诉它"这个游戏的窗口任务可以各用各的光标并行跑"。
    #:
    #: ``parallel`` 时采集端会把本机枚举到的 VirtualHid 实例**按设备序号
    #: 轮流分配**（第 1 台拿第 1 路、第 2 台拿第 2 路），而不是各自去点界面上
    #: 那一个——否则两台都选了同一路，物理上还是同一个光标，照样抢。
    hid_mode: str = "off"

    #: ``hid_mode=parallel`` 时，排第 i 的设备用第几路光标（0 起）。
    #:
    #: 留 ``None`` = 按设备序号自动（第 1 台 → 0、第 2 台 → 1…）。
    #: 显式填同一个值给多台设备会被采集端拒绝——那等于让它们抢同一个光标。
    hid_cursor_index: int | None = None

    #: 多光标可选的模式
    HID_MODES = ("off", "window", "touch", "multimouse", "parallel")
    HID_LABELS = {
        "off": "不用（走真鼠标，多任务排队）",
        "window": "内置多光标并行（窗口消息）",
        "touch": "Windows 独立触点（并行触控）",
        "multimouse": "MultiMouse 独立席位（每设备一席）",
        "parallel": "HID 多光标并行（MouseMux）",
    }

    #: 点启动按钮能用的方式（跟 InputSetting.MODES 同名，语义一致）
    CLICK_MODES = ("auto", "send", "post")
    CLICK_LABELS = {
        "auto": "自动（先试后台，不行退回真实鼠标）",
        "send": "真实鼠标（SendInput，要前台）",
        "post": "后台点击（PostMessage，不抢窗口）",
    }
    #: 窗口尺寸范围，照抄引擎 ``scriptextras._as_window_size``
    SIZE_LIMITS = ((320, 3840), (240, 2160))
    #: 常用尺寸。**第一个必须是"不固定"**——默认不动窗口，
    #: 免得给没配过的游戏平白改变行为。
    COMMON_SIZES = ((0, 0), (1280, 720), (1600, 900), (1920, 1080),
                    (1024, 576), (2340, 1080))

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.phase_configured or self.stop_page or self.prewarm_flow or self.task_flow:
            data["stop_page"] = dict(self.stop_page)
            data["prewarm_flow"] = self.prewarm_flow
            data["task_flow"] = self.task_flow
        if self.task_flow:
            data["required_fields"] = list(self.required_fields)
        if self.slots:
            data["slots"] = [str(s) for s in self.slots]
        if not self.click_launcher:
            data["click_launcher"] = False
        # auto 是默认，不写——保持老脚本"没有这个键"的语义
        if self.click_mode != "auto":
            data["click_mode"] = self.click_mode
        if not self.check_after_click:
            data["check_after_click"] = False
        if abs(float(self.launch_timeout_s) - 120.0) > 0.01:
            data["launch_timeout_s"] = float(self.launch_timeout_s)
        if not self.prefer_launcher:
            data["prefer_launcher"] = False
        # 窗口尺寸：不固定就不写（引擎的"没有这个键"= 不动窗口）
        if self.follow_window_size:
            data["window_size"] = "follow"
        elif self.window_size is not None:
            data["window_size"] = [int(self.window_size[0]),
                                   int(self.window_size[1])]
        # 多光标：off 是默认，不写——保持老脚本"没有这个键"的语义
        if self.hid_mode != "off":
            hid: dict[str, Any] = {"mode": self.hid_mode}
            if self.hid_mode == "parallel" and self.hid_cursor_index is not None:
                hid["cursor_index"] = int(self.hid_cursor_index)
            data["hid"] = hid
        # window_title 是 studio 自己找窗口用的，**故意不写进 launch.json**
        # （见 Game.launch 字段说明与 Game.window_hint）。它由 Game.as_dict 单独存。
        return data

    def studio_dict(self) -> dict[str, Any]:
        """studio 自己那份（``studio.json``）：launch.json 的内容 + 窗口标题。

        拆成两个方法而不是一个：``as_dict()`` 的产物**直接推给采集端**，
        多一个它不认的键只会让人以为采集端会用它。
        """
        data = self.as_dict()
        title = (self.window_title or "").strip()
        if title:
            data["window_title"] = title
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "LaunchSetting":
        raw = raw if isinstance(raw, dict) else {}
        slots = raw.get("slots")
        if not isinstance(slots, list):
            # 兼容旧结构：launch_buttons（通用词）+ client_slot（账号位）
            slots = _legacy_slots(raw)
        mode = str(raw.get("click_mode") or "").strip().lower()
        if mode not in cls.CLICK_MODES:
            mode = "auto"
        hid = raw.get("hid") if isinstance(raw.get("hid"), dict) else {}
        hid_mode = str(hid.get("mode") or "").strip().lower()
        if hid_mode not in cls.HID_MODES:
            hid_mode = "off"
        return cls(
            slots=[str(s).strip() for s in (slots or []) if str(s).strip()],
            click_mode=mode,
            click_launcher=bool(raw.get("click_launcher", True)),
            check_after_click=bool(raw.get("check_after_click", True)),
            launch_timeout_s=float(raw.get("launch_timeout_s") or 120.0),
            prefer_launcher=bool(raw.get("prefer_launcher", True)),
            stop_page=dict(raw["stop_page"]) if isinstance(raw.get("stop_page"), dict) else {},
            prewarm_flow=str(raw.get("prewarm_flow") or "").strip(),
            task_flow=str(raw.get("task_flow") or "").strip(),
            phase_configured=any(key in raw for key in ("prewarm_flow", "task_flow", "stop_page")),
            required_fields=[s.strip().lower() for s in raw.get("required_fields", ["server"])
                             if isinstance(s, str) and s.strip()]
                            if isinstance(raw.get("required_fields", ["server"]), list) else ["server"],
            window_size=cls.parse_size(raw.get("window_size")),
            follow_window_size=raw.get("window_size") == "follow",
            window_title=str(raw.get("window_title") or "").strip(),
            hid_mode=hid_mode,
            hid_cursor_index=cls.parse_cursor_index(hid.get("cursor_index")),
        )

    @classmethod
    def parse_cursor_index(cls, raw: Any) -> int | None:
        """解析"用第几路光标"。非法值当没填（交给采集端按序号自动）。"""
        if raw is None or isinstance(raw, bool):
            return None
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None
        return value if value >= 0 else None

    @classmethod
    def parse_size(cls, raw: Any) -> tuple[int, int] | None:
        """解析窗口尺寸。跟引擎 ``_as_window_size`` 一样认两种写法。

        ``[1280, 720]`` 或 ``{"width": 1280, "height": 720}``；超出
        320~3840 / 240~2160 的当没填（引擎那边也是忽略并打日志——
        静默用错尺寸会让所有带 region 的步骤稳定失败）。
        """
        if isinstance(raw, dict):
            raw = [raw.get("width"), raw.get("height")]
        if (not isinstance(raw, (list, tuple)) or isinstance(raw, str)
                or len(raw) != 2):
            return None
        try:
            width, height = int(raw[0]), int(raw[1])
        except (TypeError, ValueError):
            return None
        (w_lo, w_hi), (h_lo, h_hi) = cls.SIZE_LIMITS
        if not (w_lo <= width <= w_hi and h_lo <= height <= h_hi):
            return None
        return width, height

    def enabled(self) -> bool:
        return bool(self.as_dict())

    @staticmethod
    def split_buttons(text: str) -> list[str]:
        """把一行文字按 ``；，,、`` 拆成按钮列表。

        中文输入法打出来的都是全角「；」，不归一就会变成一整个按钮
        （``"1号客户端；2号客户端"`` 被当成一个关键词，永远匹配不上）。
        """
        for full, half in (("；", ";"), ("，", ";"), (",", ";"), ("、", ";")):
            text = str(text or "").replace(full, half)
        return [part.strip() for part in text.split(";") if part.strip()]


def _legacy_slots(raw: dict[str, Any]) -> list[str]:
    """把旧的两个字段合成现在的「入口列表」，老配置不丢。

    旧结构是 ``launch_buttons``（通用词）+ ``client_slot``（账号位），
    实际含义只有一个：启动器上那个入口叫什么。合并规则：

    * 两者都有 → 账号位是更精确的，用它一条；通用词留着做备选；
    * 只有按钮 → 原样用；
    * 只有账号位 → 用它。

    这样「1号客户端 + 2号客户端」这种被误填进一个框的情况也能读出来
    （``split_buttons`` 会拆开）。
    """
    buttons = [str(b).strip() for b in (raw.get("launch_buttons") or []) if str(b).strip()]
    slot = str(raw.get("client_slot") or "").strip()
    if not slot:
        index = _int_or_zero(raw.get("client_index"))
        slot = f"{index}号" if index else ""
    merged: list[str] = []
    if slot:
        merged.append(slot)
    for word in buttons:
        if word not in merged:
            merged.append(word)
    return merged


@dataclass
class SpeedSetting:
    """执行节奏：写进 ``flow.json`` 的顶层 ``speed`` 段。

    对齐 vmharvest-agent-pc 的 ``speed.py``::

        "speed": {
          "preset": "fast",        // slow | normal | fast | turbo
          "after_wait": 0.2,       // 可选：覆盖预设
          "retries": 2,            // 可选
          "missing_wait": 0.4      // 可选：找不到时每次重试前等多久
        }

    ``preset`` 是主开关，"不写 speed 段"和"写 preset: normal"完全等价，
    所以**默认不写**——老脚本行为一个字都不用改。

    ⚠ 引擎那边的提醒很重要：``after_wait`` 只占整条流程耗时的一小部分
    （实测 8 步 65 秒里累计约 4 秒，占 6%），真正的大头是 OCR 和失败重试。
    调这个主要是省"点完等多久"，别指望它解决"整体慢"。
    """

    #: 不写 speed 段时的值，同时也是 preset=normal 的值（引擎保证两者等价）
    preset: str = "normal"
    #: 显式覆盖（None = 用预设的值）。范围超出会被引擎报错，所以这里先校验。
    after_wait: float | None = None
    retries: int | None = None
    missing_wait: float | None = None
    #: **快速校验开关**（引擎顶层 ``fast`` 字段，不是 speed 段里的）。
    #:
    #: 打开后按键/截图前不再跑一次整屏 OCR 确认。实测一次整屏 OCR 约 2.8 秒，
    #: 而 ``tap`` 一步通常是"观察→点→再确认"，光校验就吃掉 5~8 秒。
    #: 批量采集时这个校验几乎总是白跑（按键是确定性的，点了就是点了）。
    #:
    #: ``None`` = 按档位自动（turbo 开、其余关），显式 True/False 尊重用户选择。
    fast: bool | None = None

    PRESETS = ("slow", "normal", "fast", "turbo")
    #: 照抄引擎 speed.PRESETS：档位 → (after_wait, retries, missing_wait)
    TABLE = {
        "slow": (1.0, 3, 1.5),
        "normal": (0.5, 3, 1.0),
        "fast": (0.2, 3, 0.4),
        "turbo": (0.05, 2, 0.2),
    }
    LABELS = {
        "slow": "慢（等画面稳定）",
        "normal": "标准（和以前一样）",
        "fast": "快",
        "turbo": "极速（重试只有 2 次）",
    }
    #: 照抄引擎 speed.LIMITS：超出范围引擎会直接报错，这里也挡一下
    LIMITS = {
        "after_wait": (0.0, 5.0),
        "retries": (0, 10),
        "missing_wait": (0.0, 5.0),
    }
    #: 档位 → 是否默认跳过按键/截图前的 OCR 校验。
    #:
    #: 只开 turbo：slow/normal/fast 都还要确认画面（用户选这两档就是为了稳），
    #: 只有明确选"极速"才认为"别校验了，我接受按错了后面报错"。
    FAST_BY_PRESET = {"turbo": True}

    def resolved_fast(self) -> bool:
        """这一步跑起来到底跳不跳 OCR 校验。"""
        if self.fast is not None:
            return bool(self.fast)
        return self.FAST_BY_PRESET.get(self.preset or "", False)

    def resolved(self, preset: str | None = None) -> tuple[float, int, float]:
        """某个档位最终生效的 (after_wait, retries, missing_wait)，含逐项覆盖。

        不认识的档位按 normal 算（只是给界面显示用；导出时 `validate()`
        会把它当错误报出来，不会悄悄按 normal 推出去）。
        """
        name = preset or self.preset
        base = self.TABLE.get(name) or self.TABLE["normal"]
        after = base[0] if self.after_wait is None else float(self.after_wait)
        tries = base[1] if self.retries is None else int(self.retries)
        missing = base[2] if self.missing_wait is None else float(self.missing_wait)
        return after, tries, missing

    def is_default(self) -> bool:
        """没做任何调整（等价于不写 speed 段）。"""
        # 只看 speed 段自己的三项：fast 走顶层字段，不算 speed 段的内容。
        return (self.preset == "normal" and self.after_wait is None
                and self.retries is None and self.missing_wait is None)

    def as_dict(self) -> dict[str, Any]:
        # 什么都不调就不写这个段：写出来等于给老脚本塞新东西
        if self.is_default():
            return {}
        data: dict[str, Any] = {"preset": self.preset}
        if self.after_wait is not None:
            data["after_wait"] = round(float(self.after_wait), 3)
        if self.retries is not None:
            data["retries"] = int(self.retries)
        if self.missing_wait is not None:
            data["missing_wait"] = round(float(self.missing_wait), 3)
        # ``fast`` **不写进 speed 段**：引擎读的是顶层 ``data.get("fast")``，
        # 塞在这里引擎看不见，还会让「只勾了跳过校验」也凭空多出一个
        # 只有 preset 的 speed 段。由 publish 写到顶层。
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "SpeedSetting":
        raw = raw if isinstance(raw, dict) else {}
        # **不认识的档位原样保留**，交给 validate() 报错。
        # 静默改成 normal 会让人以为生效了，实际按默认跑——这正是引擎
        # 注释里强调"填错要直接报错"的原因。
        preset = str(raw.get("preset") or "").strip().lower() or "normal"

        def _num(name: str, cast):
            value = raw.get(name)
            if value in (None, ""):
                return None
            try:
                return cast(value)
            except (TypeError, ValueError):
                return None

        raw_fast = raw.get("fast")
        return cls(
            preset=preset,
            after_wait=_num("after_wait", float),
            retries=_num("retries", int),
            missing_wait=_num("missing_wait", float),
            fast=None if raw_fast is None else bool(raw_fast),
        )

    @property
    def preset_known(self) -> bool:
        return self.preset in self.PRESETS

    def validate(self, issues: list[Issue], where: str = "执行节奏") -> None:
        if self.preset not in self.PRESETS:
            issues.append(Issue("error", where, f"速度档位 {self.preset!r} 不支持",
                                "可选：" + " / ".join(self.PRESETS)))
        for name in ("after_wait", "missing_wait"):
            value = getattr(self, name)
            if value is None:
                continue
            low, high = self.LIMITS[name]
            if not (low <= float(value) <= high):
                issues.append(Issue(
                    "error", where, f"{name} = {value} 超出范围 {low}~{high}",
                    "引擎会直接拒绝，不会帮你夹到范围内"))
        if self.retries is not None:
            low, high = self.LIMITS["retries"]
            if not (low <= int(self.retries) <= high):
                issues.append(Issue(
                    "error", where, f"retries = {self.retries} 超出范围 {low}~{high}"))


@dataclass
class OcrSetting:
    """OCR 模式：写进 ``flow.json`` 的 ``ocr`` 段，推一次就生效。

    契约（与 vmharvest-agent-pc 的 ``ocr.py::OcrSettings.from_flow`` 对齐）::

        "ocr": {
          "mode": "builtin",              // builtin | remote | off
          "remote_url": "http://127.0.0.1:8000",
          "timeout_ms": 30000,
          "min_score": 0.5
        }

    * ``builtin`` —— 软件内置（exe/app 自带模型，完全离线）
    * ``remote``  —— 调远程 HTTP 服务（多台设备共用一份，省内存）
    * ``off``     —— 不做识别

    exe 和 app **都**认这个段；本地配置里的 ocr_url 只作为 remote 的兜底地址。
    """

    mode: str = "remote"
    remote_url: str = "http://127.0.0.1:8000"
    timeout_ms: int = 30000
    min_score: float = 0.5
    #: 内置 OCR 的检测输入尺寸 ``(限制方式, 边长)``，None = 用 RapidOCR 默认。
    #:
    #: RapidOCR 默认 ``("min", 736)`` 意思是**短边至少 736**；1920×1080 的
    #: 短边 1080 > 736，检测模型吃满 1080 高，实测 3.1~3.5 秒。
    #: 改成 ``("max", 960)``（限制**长边**）实测 1.4 秒，快 2.5 倍、识别块数不变。
    #: 压到 736 会开始丢字，所以推荐 960。
    detect: tuple[str, int] | None = None

    #: 与 vmharvest-agent-pc 的 ``ocr.MODES`` 保持一致（含 auto）
    MODES = ("auto", "builtin", "remote", "off")
    LABELS = {
        "auto": "自动（远程优先，内置兜底）",
        "builtin": "软件内置（离线）",
        "remote": "远程服务",
        "off": "关闭",
    }

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"mode": self.mode}
        # 地址总是保留：切到 builtin 只是为了不调它，切回来时不该丢配置
        data["remote_url"] = self.remote_url
        data["timeout_ms"] = int(self.timeout_ms)
        data["min_score"] = round(float(self.min_score), 3)
        # 检测尺寸只在设过时写：不写 = 保持引擎原来的行为
        if self.detect is not None:
            limit, side = self.detect
            data["detect"] = {"limit": str(limit), "side": int(side)}
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "OcrSetting":
        raw = raw if isinstance(raw, dict) else {}
        mode = str(raw.get("mode") or "").strip().lower()
        if mode not in cls.MODES:
            # 兼容 {"enabled": true} 这种简写
            if isinstance(raw.get("enabled"), bool):
                mode = "builtin" if raw["enabled"] else "off"
            else:
                mode = "remote"
        try:
            timeout_ms = max(1000, int(raw.get("timeout_ms") or 30000))
        except (TypeError, ValueError):
            timeout_ms = 30000
        try:
            min_score = min(1.0, max(0.0, float(raw.get("min_score") or 0.0)))
        except (TypeError, ValueError):
            min_score = 0.5
        # 检测尺寸：{"limit": "max", "side": 960} 或简写 {"limit_side": 960}
        detect: tuple[str, int] | None = None
        section = raw.get("detect")
        limit = side = None
        if isinstance(section, dict):
            limit = str(section.get("limit") or "max").strip().lower()
            side = section.get("side")
        elif raw.get("limit_side"):
            limit, side = "max", raw.get("limit_side")
        if limit in ("max", "min") and side is not None:
            try:
                value = int(side)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                detect = (limit, value)
        return cls(
            mode=mode,
            remote_url=str(raw.get("remote_url") or "http://127.0.0.1:8000").rstrip("/"),
            timeout_ms=timeout_ms,
            min_score=min_score,
            detect=detect,
        )

    def validate(self, issues: list[Issue], where: str = "OCR") -> None:
        if self.mode not in self.MODES:
            issues.append(Issue("error", where, f"OCR 模式 {self.mode!r} 不支持",
                                "可选：auto / builtin / remote / off"))
            return
        if self.mode in ("remote", "auto") and not self.remote_url.strip():
            issues.append(Issue("error", where,
                                f"{self.LABELS[self.mode]} 模式必须填远程服务地址"))
        if self.mode == "off":
            issues.append(Issue("warn", where,
                                "OCR 已关闭：靠文字判定的步骤（到没到那一页、关哪个弹窗）会失效"))
        if not 1000 <= self.timeout_ms <= 120000:
            issues.append(Issue("error", where, "OCR 超时需在 1000~120000 毫秒"))


@dataclass
class ModelSetting:
    """视觉检测开关：写进 ``flow.json`` 顶层的 ``vision`` 段。

    和 :class:`OcrSetting` **同构**——OCR 怎么做文字识别，这里怎么做图像检测。
    exe 和 app 都认这一段，推一次就生效。

    契约照抄 ``vmharvest-agent-pc/docs/studio-contract.md``（2026-12-01）::

        "vision": {
          "mode": "auto",                   // auto | builtin | remote | off
          "remote_url": "http://127.0.0.1:8020",
          "timeout_ms": 30000,
          "score_min": 0.25,
          "models_dir": "models"
        }

    * ``off``     —— **默认**，关闭。不写这一段就是关的，老脚本行为不变
    * ``auto``    —— 本地优先（快、离线），本地没模型/失败再退远程
    * ``builtin`` —— 只用本地 ONNX（``<设备数据目录>/models/`` 下的 manifest）
    * ``remote``  —— 只用远程 HTTP

    注意引擎这边的 ``auto`` 是**内置优先**，和 OCR 的 ``auto``（远程优先）
    方向相反——这个是引擎定的，studio 不要"统一"它。
    """

    mode: str = "off"
    remote_url: str = "http://127.0.0.1:8020"
    timeout_ms: int = 30000
    #: 全局置信度门槛（每个模型还能在自己的 manifest 里覆盖）
    score_min: float = 0.25
    #: 模型目录，相对设备数据目录；空 = 用引擎默认的 ``models``
    models_dir: str = "models"
    #: 要随脚本一起发布的**本地模型文件**（路径，可绝对可相对）。
    #:
    #: 空 = 不发布模型，设备沿用已有的。这是「模型文件随脚本分发」的入口：
    #: 填了之后 studio 会把它们拷到 ``releases/<game>/<version>/models/``，
    #: 并在 ``latest.json`` 里登记 size/sha256，采集端据此拉取。
    #: 细节见 ``docs/req-model-distribution.md``。
    publish_files: list[str] = field(default_factory=list)

    MODES = ("auto", "builtin", "remote", "off")

    #: 单个模型文件上限，和采集端 ``MAX_MODEL_BYTES`` **必须一致**——
    #: 放行比设备宽，用户看到的就是一次莫名其妙的同步失败。
    MAX_MODEL_BYTES = 32 * 1024 * 1024
    #: 模型总量上限：移动网络下同步一次不至于几十分钟。
    MAX_MODEL_TOTAL_BYTES = 64 * 1024 * 1024
    LABELS = {
        "auto": "自动（本地优先，失败退远程）",
        "builtin": "软件内置（离线 ONNX）",
        "remote": "远程服务",
        "off": "关闭",
    }

    def as_dict(self) -> dict[str, Any]:
        # 地址总是保留：切到 builtin 只是为了不调它，切回来时不该丢配置
        return {
            "mode": self.mode,
            "remote_url": self.remote_url,
            "timeout_ms": int(self.timeout_ms),
            "score_min": round(float(self.score_min), 3),
            "models_dir": self.models_dir or "models",
        }

    def studio_dict(self) -> dict[str, Any]:
        """studio 自己那份（``studio.json``）：``as_dict()`` + 要发布的模型文件。

        拆成两个方法而不是一个：``as_dict()`` 的产物**直接推给采集端**，
        ``publish_files`` 是 studio 发布时用来找本机文件的，设备上毫无意义。
        参考 :meth:`LaunchSetting.studio_dict`。
        """
        data = self.as_dict()
        if self.publish_files:
            data["publish_files"] = list(self.publish_files)
        return data

    @classmethod
    def from_dict(cls, raw: Any) -> "ModelSetting":
        raw = raw if isinstance(raw, dict) else {}
        mode = str(raw.get("mode") or "").strip().lower()
        if mode not in cls.MODES:
            # 兼容 {"enabled": true} 这种简写
            if isinstance(raw.get("enabled"), bool):
                mode = "builtin" if raw["enabled"] else "off"
            else:
                mode = "off"
        try:
            timeout_ms = max(1000, int(raw.get("timeout_ms") or 30000))
        except (TypeError, ValueError):
            timeout_ms = 30000
        try:
            score_min = min(1.0, max(0.0, float(raw.get("score_min") or 0.25)))
        except (TypeError, ValueError):
            score_min = 0.25
        return cls(
            mode=mode,
            remote_url=str(raw.get("remote_url") or "http://127.0.0.1:8020").rstrip("/"),
            timeout_ms=timeout_ms,
            score_min=score_min,
            models_dir=str(raw.get("models_dir") or "models"),
            publish_files=[str(x) for x in (raw.get("publish_files") or []) if str(x).strip()],
        )

    def validate(self, issues: list[Issue], where: str = "视觉检测") -> None:
        if self.mode not in self.MODES:
            issues.append(Issue("error", where, f"模式 {self.mode!r} 不支持",
                                "可选：auto / builtin / remote / off"))
            return
        if self.mode in ("remote", "auto") and not self.remote_url.strip():
            issues.append(Issue("error", where,
                                f"{self.LABELS[self.mode]} 模式必须填远程服务地址"))
        # 关闭是**默认值**，不是用户做的选择——对它报警只会给每个新游戏
        # 加一条永远消不掉的黄条。真的用了 detect 积木却没开，另外单独报。
        if not 1000 <= self.timeout_ms <= 120000:
            issues.append(Issue("error", where, "超时需在 1000~120000 毫秒"))
        self._validate_publish_files(issues, where)

    def _validate_publish_files(self, issues: list[Issue], where: str) -> None:
        """模型文件在**发布前**就要报错，别等设备上同步失败才发现。

        这里只查"能不能发出去"：文件在不在、多大、重不重名。模型内容
        对不对（输入尺寸、类别）不在这里判断——那是 manifest 的事。
        """
        if not self.publish_files:
            return
        seen: set[str] = set()
        total = 0
        for raw in self.publish_files:
            name = Path(raw).name
            if not name:
                issues.append(Issue("error", where, f"模型路径 {raw!r} 没有文件名"))
                continue
            if "/" in name or "\\" in name or name.startswith("."):
                issues.append(Issue("error", where, f"模型文件名 {name!r} 不合法",
                                    "会作为设备上的文件名，不能含路径分隔符"))
                continue
            if name in seen:
                issues.append(Issue("error", where, f"模型文件重名：{name}",
                                    "两个不同路径的文件会被写成同一个名字"))
                continue
            seen.add(name)
            path = Path(raw)
            try:
                size = path.stat().st_size
            except OSError:
                # studio 可能在另一台机器上编辑，文件不在这儿也能发——
                # 但那样就发布不了，所以要报出来。
                issues.append(Issue("error", where, f"模型文件读不到：{raw}"))
                continue
            if size > self.MAX_MODEL_BYTES:
                issues.append(Issue(
                    "error", where, f"{name} 有 {size // 1024 // 1024} MB，超过单文件上限 "
                                    f"{self.MAX_MODEL_BYTES // 1024 // 1024} MB"))
            total += size
        if total > self.MAX_MODEL_TOTAL_BYTES:
            issues.append(Issue(
                "error", where,
                f"模型合计 {total // 1024 // 1024} MB，超过上限 "
                f"{self.MAX_MODEL_TOTAL_BYTES // 1024 // 1024} MB"))


@dataclass
class KeyBinding:
    """一个键位的**两种操作手段**，可以同时都配。

    * ``kind="key"`` —— **按模拟器的键**。脚本真的往模拟器窗口发 B 键，
      MuMu 的按键映射把这个键变成"点某个屏幕坐标"。走
      ``keymap.<game>.json``。
    * ``kind="coords"`` —— **直接点坐标**。脚本用 adb/鼠标点屏幕上那个
      位置，不经过模拟器的按键映射。走 ``flow.json`` 的 ``keymap``。

    这是两件不同的事，不是同一件事的两种写法：按 B 键依赖 MuMu 里配好的
    映射，点坐标不需要配任何东西。

    一行可以**同时**留着 ``key`` 和 ``x/y``：``kind`` 决定默认用哪种，
    另一种留着当备份（MuMu 没配键位时可以退回点坐标）。
    """

    id: str = field(default_factory=lambda: new_id())
    action: str = "bag_entry"
    label: str = "背包入口"
    key: str = "b"             # 模拟器里绑的键盘键（kind=key 时生效）
    kind: str = "coords"       # coords（点坐标）| key（按模拟器的键）
    x: int = 0
    y: int = 0
    note: str = ""
    color: str = "#5B8DEF"

    def as_dict(self) -> dict[str, Any]:
        return {"_id": self.id, "action": self.action, "label": self.label,
                "key": self.key, "kind": self.kind, "x": self.x, "y": self.y,
                "note": self.note, "color": self.color}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "KeyBinding":
        return cls(
            id=str(raw.get("_id") or new_id()),
            action=str(raw.get("action") or "action"),
            label=str(raw.get("label") or raw.get("action") or ""),
            key=str(raw.get("key") or ""),
            kind=str(raw.get("kind") or "coords"),
            x=int(raw.get("x") or 0),
            y=int(raw.get("y") or 0),
            note=str(raw.get("note") or ""),
            color=str(raw.get("color") or "#5B8DEF"),
        )

    @property
    def display(self) -> str:
        if self.kind == "coords":
            return f"({self.x},{self.y})"
        return (self.key or "?").upper()

    def validate(self, where: str, issues: list[Issue], width: int = 0, height: int = 0) -> None:
        if not KEY_NAME_RE.fullmatch(self.action or ""):
            issues.append(Issue("error", where, f"键位名不合法：{self.action!r}",
                                "小写字母开头，仅 a-z 0-9 _"))
        if self.kind == "key":
            good = len(self.key) == 1 or self.key.lower() in ("back", "home", "enter", "del", "esc")
            if not good:
                issues.append(Issue("error", where, f"按键值不合法：{self.key!r}",
                                    "写单字符如 b，或 back/home/enter/del/esc"))
            return
        if self.x < 0 or self.y < 0:
            issues.append(Issue("error", where, "坐标不能为负"))
        elif width and height and (self.x > width or self.y > height):
            issues.append(Issue("error", where,
                                f"坐标 ({self.x},{self.y}) 超出了画面 {width}×{height}"))


def _int_or_zero(value: Any) -> int:
    """把可能是字符串/None 的 game_id 读成 int，认不出来就 0（= 没配）。"""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def is_placeholder_key(name: str) -> bool:
    """这个键名是不是 studio 自己塞的占位符（``<改成坐标表里的键名>``）。

    占位符和"用户填错了名字"要分开说：前者根本没配过，后者配错了。
    混在一起报"不在坐标表里"，用户看到的是一句废话。
    """
    text = str(name or "").strip()
    return text.startswith("<") and text.endswith(">")


def _parse_calibration(raw: Any) -> list:
    """读标定锚点。坏数据直接丢掉，不能让一个手改坏的 json 打不开工程。"""
    from .calibration import Anchor

    if not isinstance(raw, list):
        return []
    anchors = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            anchor = Anchor.from_dict(item)
        except (TypeError, ValueError):
            continue
        if anchor.text:
            anchors.append(anchor)
    return anchors


def _cv_section(raw: dict[str, Any]) -> Any:
    """``Game.from_dict`` 里取图像模型那段：优先 ``cv``（现在写的），
    再退 ``vision``（早期/手改存档可能用这个名字）。"""
    if raw.get("cv") is not None:
        return raw["cv"]
    return raw.get("vision")


@dataclass
class Game:
    """一个游戏的完整配置。"""
    id: str = field(default_factory=lambda: new_id())
    key: str = "game"
    name: str = "新游戏"
    package: str = "com.example.game"
    activity: str = ""
    width: int = 720
    height: int = 1280
    servers: list[str] = field(default_factory=list)
    #: 调度器里的 game_id（8001/9004/9005…）。0 = 没配。
    #:
    #: 为什么要写进脚本：采集端按数字 game_id 派单，脚本服务器按 ``key``
    #: 分目录，两边原本靠采集端一张写死的映射表对齐——调度器一加新游戏，
    #: 采集端就得改代码重打包。把它随脚本发下去，采集端读脚本就知道
    #: 是哪��游戏，装到远程机上也不用配任何东西。
    dispatcher_game_id: int = 0
    #: game.fields：任务里要填的字段（区服/角色名…），原样保留
    fields: list[dict[str, Any]] = field(default_factory=list)
    accent: str = "#5B8DEF"
    icon: str = "🎮"
    emulator: str = "mumu"
    note: str = ""
    keys: list[KeyBinding] = field(default_factory=list)
    coord_keys: dict[str, list[int]] = field(default_factory=dict)
    steps: list[Step] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    flows: list[Flow] = field(default_factory=list)
    #: 片段：可复用的积木序列，流程里用 "@名字" 引用（协议里的 fragments）
    fragments: dict[str, list[Any]] = field(default_factory=dict)
    active_flow: str = ""
    advance: list[Match] = field(default_factory=list)
    dismiss: list[dict[str, Any]] = field(default_factory=list)
    #: 多账号：怎么看当前账号、怎么切换（解析后原样写回 flow.json）
    account: dict[str, Any] = field(default_factory=dict)
    #: 登录段（解析后原样写回 flow.json）
    login: dict[str, Any] = field(default_factory=dict)
    result_ocr: list[dict[str, Any]] = field(default_factory=list)
    #: OCR 模式（写进 flow.json 的 ocr 段；None = 不写，让客户端用本地配置）
    ocr: "OcrSetting | None" = field(default_factory=OcrSetting)
    #: 操作模式（写进 flow.json 的 input 段；None = 不写，采集端保持 auto）
    #: 字段名避开内置 ``input``，导出时再映射成协议里的 ``input`` 段
    input_mode: "InputSetting | None" = field(default_factory=InputSetting)
    #: 执行节奏（写进 flow.json 的顶层 speed 段；默认值 = 不写，老行为不变）
    speed: "SpeedSetting | None" = field(default_factory=SpeedSetting)
    #: 图像模型（写进 flow.json 的 cv 段；模式跟 OCR 一个套路）
    cv: "ModelSetting | None" = field(default_factory=ModelSetting)
    #: 突发失败策略（写进 failure.json，flow.json 里也带一份；None = 没配）
    failure: "FailureSetting | None" = field(default_factory=FailureSetting)
    #: 启动方式（按游戏记一份，推 launch.json 热更；**不写进 flow.json**）
    launch: "LaunchSetting | None" = field(default_factory=LaunchSetting)
    #: 坐标标定锚点（只在 studio 里用，**永不导出到 flow.json**）。
    #:
    #: 为什么要存：改分辨率时可以标定一次，测出真实的缩放/平移
    #: （游戏重新排版时纯比例会偏）。锚点存下来，下次再改分辨率
    #: 就不用重新点一遍，直接沿用——锚点说的是"这个按钮在旧画面和新画面
    #: 各在哪"，只要两边分辨率对得上就一直有效。
    calibration: list = field(default_factory=list)
    redaction: dict = field(default_factory=dict)
    created: str = field(default_factory=now_iso)
    updated: str = field(default_factory=now_iso)

    # --- 查询 ---------------------------------------------------------
    def ocr_result_region(self, region, reference) -> list[int]:
        """将来源图片上的半开选区换算到当前游戏的基准分辨率。"""
        if not region:
            return []
        width, height = self.width, self.height
        if (not isinstance(reference, (list, tuple)) or len(reference) != 2
                or not all(isinstance(n, int) and n > 0 for n in reference)
                or list(reference) == [width, height] or len(region) != 4
                or not all(isinstance(n, int) for n in region)):
            return list(region)
        rw, rh = reference
        l, t, r, b = region
        left = min(width - 1, max(0, round(l * width / rw)))
        top = min(height - 1, max(0, round(t * height / rh)))
        right = min(width, max(left + 1, round(r * width / rw)))
        bottom = min(height, max(top + 1, round(b * height / rh)))
        return [left, top, right, bottom]

    def ocr_fields_at_game_size(self) -> list[dict[str, Any]]:
        fields = []
        for row in self.result_ocr:
            reference = row.get("reference")
            field = {**row, "reference": [self.width, self.height],
                     "region": self.ocr_result_region(row.get("region"), reference)}
            if row.get("fallbackSources"):
                field["fallbackSources"] = [
                    {**source, "region": self.ocr_result_region(source.get("region"), reference)}
                    for source in row["fallbackSources"]]
            fields.append(field)
        return fields

    def picked_point(self, point, frame_size, *, offset=False):
        """Convert a picked client pixel to the script reference in follow mode."""
        if not (self.launch and self.launch.follow_window_size):
            return tuple(point)
        x = round(point[0] * self.width / frame_size[0])
        y = round(point[1] * self.height / frame_size[1])
        if offset:
            return x, y
        return min(self.width - 1, max(0, x)), min(self.height - 1, max(0, y))

    def window_hint(self) -> str:
        """拾取/截图时拿去**找窗口**的标题片段。

        优先用 ``launch.window_title``（用户在「游戏」页填的），
        没填才退回游戏名。两者不一样是常态：实测「鹿鼎记怀旧」的窗口标题
        是「鹿鼎记 · 自动上号截图」——按游戏名找永远找不到，
        用户看到的就是"明明有窗口，就是不给框选"。
        """
        launch = getattr(self, "launch", None)
        explicit = (getattr(launch, "window_title", "") or "").strip() if launch else ""
        if explicit:
            return explicit
        return (self.name or "").strip() or self.key

    def key_labels(self) -> dict[str, str]:
        return {k.action: k.label for k in self.keys}

    def key_options(self) -> list[str]:
        return [k.action for k in self.keys]

    def press_keys(self) -> dict[str, str]:
        """能当键盘键用的（kind=key）。"""
        return {k.action: k.key for k in self.keys if k.kind == "key"}

    def keymap_payload(self) -> dict[str, Any]:
        """导出成独立的 ``keymap.<game>.json``（引擎 ``vmharvest/keymap.py`` 的格式）。

        ::

            {
              "game": "mhxzx",
              "name": "梦幻新诛仙：轻享",
              "keys":   {"bag": "b", "inlay": "v", "shop": "x"},
              "labels": {"bag": "背包", "inlay": "镶嵌", "shop": "商行"}
            }

        为什么单独一个文件而不是塞进 flow.json：引擎里 ``Keymap.load()``
        读的就是这个格式，一套键位跟**模拟器 + 游戏**绑定。流程里只写
        ``{"by": "press", "key": "bag"}``，换游戏只换这份配置。
        ``keys`` 为空时返回空字典——调用方据此决定不写这个文件，
        免得导出个空壳把引擎报"键位文件里 keys 不能为空"。
        """
        keys = self.press_keys()
        if not keys:
            return {}
        labels = {name: self.key_labels().get(name, name) for name in keys}
        return {
            "game": self.key,
            "name": self.name,
            "keys": keys,
            "labels": labels,
        }

    def rescale(self, new_width: int, new_height: int) -> int:
        """把整个游戏的所有坐标按比例换算到新分辨率。返回换算了多少处。

        **用户改分辨率时自动调用**——窗口从 1370×771 变成 1280×720，
        键位、积木里的坐标、流程项的区域和位移全都要跟着变，
        否则坐标全部超界，引擎直接拒绝加载整份脚本。

        为什么按比例就够准：游戏画面是**等比拉伸铺满窗口**渲染的
        （不是加黑边letterbox），所以画面里相对位置 u = x/宽 不变，
        缩放后 x' = u × 新宽 与真实位置无误差——不存在"越靠边误差越大"。

        要处理六处（都是``flow.json``里会出现的坐标）：

        1. 键位 ``keys[].x/y``（只处理 ``kind=coords``）
        2. ``coord_keys``
        3. 积木步骤的 ``match.x/y`` 和 ``match.region``（含嵌套分支）
        4. 流程项 ``overrides`` 的 ``region`` / ``crop`` / ``offset``
        5. ``dismiss`` 弹窗规则的限定区域
        6. ``launch.window_size``

        ``offset`` 是**位移量**不是绝对坐标，只缩放、不夹到画面边界
        （往左挪 100 像素，缩放后还是往左挪，不能变成 0）。
        """
        old_w = int(self.width or 0)
        old_h = int(self.height or 0)
        new_w = int(new_width or 0)
        new_h = int(new_height or 0)
        if old_w <= 0 or old_h <= 0 or new_w <= 0 or new_h <= 0:
            return 0
        if (old_w, old_h) == (new_w, new_h):
            return 0
        sx = new_w / old_w
        sy = new_h / old_h

        def point(x, y) -> tuple[int, int]:
            """绝对坐标：缩放后夹在画面内（引擎要求 < 宽/高）。"""
            nx = min(max(0, round(int(x) * sx)), new_w - 1)
            ny = min(max(0, round(int(y) * sy)), new_h - 1)
            return nx, ny

        def rect(value):
            """[左,上,右,下]：缩放后保证左<右、上<下，否则引擎解析报错。"""
            if not isinstance(value, (list, tuple)) or len(value) != 4:
                return value
            left, top = point(value[0], value[1])
            right = min(new_w, max(left + 1, round(int(value[2]) * sx)))
            bottom = min(new_h, max(top + 1, round(int(value[3]) * sy)))
            return [left, top, right, bottom]

        def delta(value):
            """位移量 [dx,dy]：只缩放，不夹边界。"""
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                return value
            return [round(value[0] * sx), round(value[1] * sy)]

        visited = set()

        def geometry(obj) -> int:
            if isinstance(obj, (Step, Match, Block)):
                obj = vars(obj)
            if not isinstance(obj, dict) or id(obj) in visited:
                return 0
            visited.add(id(obj))
            count = 0
            if obj.get("by") == "coords" and None not in (obj.get("x"), obj.get("y")):
                obj["x"], obj["y"] = point(obj["x"], obj["y"])
                count += 1
            for key in ("region", "crop", "list_region", "item_region", "first_item_region", "vision_region", "detail_name", "tap_region"):
                if isinstance(obj.get(key), (list, tuple)) and len(obj[key]) == 4:
                    obj[key] = rect(obj[key])
                    count += 1
            for key in ("from", "to", "from_point", "to_point", "offset", "tap"):
                if isinstance(obj.get(key), (list, tuple)) and len(obj[key]) == 2:
                    obj[key] = delta(obj[key]) if key == "offset" else list(point(*obj[key]))
                    count += 1
            for key in ("skip", "masks"):
                if isinstance(obj.get(key), list) and obj[key]:
                    obj[key] = [rect(box) for box in obj[key]]
                    count += len(obj[key])
            policy = obj.get("redaction", {})
            for layer in (policy, *policy.get("by_file", {}).values()):
                for zone in layer.get("regions", []):
                    count += geometry(zone)
            for key in ("match", "expect", "when", "unless", "skip_if", "overrides"):
                count += geometry(obj.get(key))
            # Screenshot-referenced queries retain their own coordinate system.
            options = obj.get("options")
            if isinstance(options, dict) and not options.get("reference"):
                count += geometry(options)
            for key in ("steps", "then_steps", "else_steps", "fields"):
                children = obj.get(key)
                if isinstance(children, (dict, list)):
                    for child in children.values() if isinstance(children, dict) else children:
                        count += geometry(child)
            return count

        self.width, self.height = new_w, new_h
        changed = 0

        # 1) 键位
        for binding in self.keys:
            if binding.kind != "coords":
                continue
            binding.x, binding.y = point(binding.x, binding.y)
            changed += 1

        # 2) coord_keys
        for name, value in list(self.coord_keys.items()):
            if isinstance(value, (list, tuple)) and len(value) == 2:
                self.coord_keys[name] = list(point(value[0], value[1]))
                changed += 1

        # 3) 积木步骤
        for item in (*self.blocks, *self.steps, *self.advance):
            changed += geometry(item)

        # 4) 流程项 overrides
        changed += geometry({"redaction": self.redaction})
        for entries in [*(flow.items for flow in self.flows),
                        *(flow.floating for flow in self.flows), *self.fragments.values()]:
            for entry in entries:
                changed += geometry(entry)

        # 5) 弹窗规则里的限定区域（game.dismiss 里每条 match 的 region）
        for entry in (*self.dismiss, *self.account.values()):
            changed += geometry(entry)
        for entry in self.login.values():
            for target in entry if isinstance(entry, list) else (entry,):
                changed += geometry(target)
        for row in self.result_ocr:
            if not row.get("reference"):
                for source in (row, *row.get("fallbackSources", [])):
                    changed += geometry(source)

        # 6) launch.window_size 跟着改，别让 exe 又把窗口拉回旧尺寸
        launch = getattr(self, "launch", None)
        if launch is not None and launch.window_size is not None:
            launch.window_size = (new_w, new_h)

        return changed

    def keymap_coords(self) -> dict[str, list[int]]:
        """写进 flow.json 的 ``keymap``：键位名 → 坐标。

        坐标型键位照旧写。**键盘键如果也填了坐标，同样写进来当兜底**——
        万一 MuMu 里没把这套键位配好，采集端还能退回点坐标，不至于整步失败。
        没填坐标（0,0）的键盘键不写，免得导出个点到屏幕左上角的假坐标。
        """
        coords: dict[str, list[int]] = {}
        for k in self.keys:
            if k.kind == "coords":
                coords[k.action] = [int(k.x), int(k.y)]
            elif k.kind == "key" and (k.x or k.y):
                coords[k.action] = [int(k.x), int(k.y)]
        # 坐标表里手动加的也算，但不覆盖同名键位
        for name, value in self.coord_keys.items():
            coords.setdefault(name, [int(value[0]), int(value[1])])
        return coords

    def block_by_key(self, key: str) -> Block | None:
        return next((b for b in self.blocks if b.key == key), None)

    def block_by_id(self, ident: str) -> Block | None:
        return next((b for b in self.blocks if b.id == ident), None)

    def flow_by_key(self, key: str) -> Flow | None:
        return next((f for f in self.flows if f.key == key), None)

    def flow_by_id(self, ident: str) -> Flow | None:
        return next((f for f in self.flows if f.id == ident), None)

    def active(self) -> Flow | None:
        return self.flow_by_key(self.active_flow) or (self.flows[0] if self.flows else None)

    def resolved_items(self, flow: Flow) -> list[dict[str, Any]]:
        """把流程展开成积木项：先套 ``extends``，再展开 ``"@片段"``。

        顺序必须和 vmharvest 一致（``flows.py::_build`` → ``_apply``）：
        先拿父流程的 items，再按顺序套用本流程自己的 ``blocks`` 列表——其中
        ``{block, disabled:true}`` **只把同名的那一项标记为禁用**，不新增项。
        所以「只要外观」写成 extends=lite + 禁用 open_bag 之后，back_to_main
        仍然在（否则外观面板关不掉）。

        片段里可以再引用片段，做一次性展开；找不到的原样保留（校验会报错）。
        """
        base: list[dict[str, Any]] = []
        seen_extends: set[str] = set()

        def pull(name: str) -> list[dict[str, Any]]:
            parent = self.flow_by_key(name)
            if parent is None or name in seen_extends:
                return []
            seen_extends.add(name)
            items = pull(parent.extends) if parent.extends else []
            items = [dict(i) for i in items]
            for raw in parent.items:
                items = _apply_item(items, raw)
            return items

        base = pull(flow.extends) if flow.extends else []
        seen_extends.add(flow.key)
        for raw in flow.items:
            base = _apply_item(base, raw)

        # 片段展开
        result: list[dict[str, Any]] = []

        def push(raw: Any, depth: int = 0) -> None:
            if depth > 6:
                return
            if isinstance(raw, str):
                if raw.startswith("@"):
                    body = self.fragments.get(raw[1:])
                    if isinstance(body, list):
                        for entry in body:
                            push(entry, depth + 1)
                        return
                result.append({"kind": "block", "block": raw.lstrip("@"), "id": new_id()})
                return
            if isinstance(raw, dict):
                item = dict(raw)
                item.setdefault("kind", "block")
                item.setdefault("id", new_id())
                result.append(item)

        for item in base:
            if item.get("kind") == "fragment" or (
                    item.get("kind") == "block" and str(item.get("block", "")).startswith("@")):
                push("@" + str(item.get("block", "")).lstrip("@"))
            else:
                push(item)
        return result

    def shots_of_flow(self, flow: Flow) -> list[str]:
        """按流程顺序推导会产出的业务图文件名（展开积木、片段、``use``）。

        与 vmharvest 的展开规则一致：积木自己的 ``steps`` 里的截图、以及积木
        级 ``file``（展开时额外补的那一步截图）都算产出。

        **保留重复**：同名出现两次意味着后一张会覆盖前一张，调用方要能看见
        （``shots_of_flow`` 返回前会去重，而 ``validate`` 用未去重的列表判断）。
        """
        return self._raw_shots_of_flow(flow)

    def shot_names_of_flow(self, flow: "Flow") -> list[str]:
        """去重后的产出图清单（``shots_of_flow`` 的别名，语义更明确）。"""
        return self.shots_of_flow(flow)

    def _raw_shots_of_flow(self, flow: "Flow") -> list[str]:
        """未去重的产出图清单（保留重复，用于校验重名）。"""
        return [name for name, _crop in self.shot_sources_of_flow(flow, include_inline=False)]

    def shot_sources_of_flow(self, flow: "Flow", *, include_inline: bool = True,
                             detail_sources=None) -> list[tuple[str, tuple[int, ...]]]:
        """业务截图名和该图在游戏里的裁剪范围。空范围表示整张画面。"""
        if flow.python_source is not None:
            return []
        sources = []

        def emit_step(step, specific):
            crop = tuple(specific.get("crop", step.crop) or ())
            if step.action == "foreach_item":
                options = step.options | specific.get("options", {})
                if options.get("detail_mode"):
                    if detail_sources is not None and options.get("detail_file"):
                        records = detail_sources.setdefault(options["detail_file"], [])
                        if options not in records:
                            records.append(options)
                    for field in ("overview_file", "detail_file"):
                        template = options.get(field, "")
                        if "{n}" in template:
                            sources.append((template.replace("{n}", "1"), crop))
            if step.action == "shot":
                name = specific.get("file") or step.file or f"{slugify(step.name, 'shot')}.png"
                sources.append((name, crop))
            elif step.action == "scroll_shots":
                settings = specific.get("scroll", {})
                template = settings.get("file") or step.file or "shot_{n}.png"
                sources.extend((template.format(n=n), crop)
                               for n in range(1, settings.get("max", step.scroll_max) + 1))
            if include_inline:
                for child in (*step.then_steps, *step.else_steps):
                    emit_step(child, {})

        def emit_block(block_key: str, depth: int = 0,
                       override_file: str = "", overrides=None, output_crop=None) -> None:
            block = self.block_by_key(block_key)
            if block is None or depth > 6:
                return
            if block.use:
                emit_block(block.use, depth + 1)
            overrides = overrides or {}
            used = set()
            for number, step in enumerate(block.steps, 1):
                specific = dict(overrides.get("steps", {}).get(str(number), {}))
                if output_crop and not (override_file or block.file) and len(block.steps) == 1 and step.action == "shot":
                    specific["crop"] = output_crop
                for key, action in (("scroll", "scroll_shots"), ("file", "shot"), ("crop", "shot"),
                                    ("options", "foreach_item")):
                    if key in overrides and key not in used and step.action == action:
                        specific[key] = overrides[key]
                        used.add(key)
                emit_step(step, specific)
            # 流程项参数优先于积木自身的产出图（与引擎 _expand_one 一致）
            produced = override_file or block.file
            if produced:
                sources.append((produced, tuple(output_crop or ())))

        for item in self.resolved_items(flow):
            if item.get("disabled"):
                continue
            if item.get("kind") == "block":
                emit_block(str(item.get("block")), override_file=str(item.get("file") or ""),
                           overrides=item.get("overrides"), output_crop=item.get("crop"))
            elif include_inline and item.get("step"):
                emit_step(Step.from_dict(item["step"]), {})
        return sources

    def expanded_steps(self, flow: "Flow | None" = None, *, expand_retries: bool = True) -> list[Step]:
        """把流程展开成扁平步骤列表（与 vmharvest 的 steps() 同构）。

        ``flow`` 省略时用默认流程；界面上编辑的是哪条就传哪条。

        vmharvest 的展开规则是：积木先展开 ``use``，再依次展开自己的 ``steps``，
        最后如果积木带 ``file``（产图），**多补一步截图**。这里必须一模一样，
        否则界面显示的步数会和真正跑的对不上。
        """
        if flow is None:
            flow = self.active()
        if flow is None:
            return []
        if flow.python_source is not None:
            return []
        result: list[Step] = []
        # 延迟导入：presets 依赖 model，模块级导入会成环
        from .presets import OVERRIDABLE_BY_ACTION

        def apply_overrides(body: list[Step], overrides: dict[str, Any]) -> None:
            """把流程项的 ``overrides`` 落到本次展开的副本上（对齐引擎实现）。

            引擎 ``blocks._apply_overrides`` 的规则：
            * 只改副本，不影响积木定义；
            * 按键所在动作各自校验——``tap`` 才允许 ``text``/``region``；
            * 覆盖必须真的落到某一步上。

            不在这里做的话，界面预览会显示积木的**原始**文字（「点背包」），
            而实际推出去的是覆盖后的（「点击短信登录」）——用户会以为推错了。
            """
            if not overrides:
                return
            for step in body:
                allowed = OVERRIDABLE_BY_ACTION.get(step.action, set())
                for name, value in overrides.items():
                    if name not in allowed:
                        continue
                    if name in ("text", "region", "score_min", "contains"):
                        if step.match is None:
                            continue
                        if name == "text":
                            step.match.text = str(value)
                        elif name == "contains":
                            step.match.contains = bool(value)
                        elif name == "score_min":
                            step.match.score_min = float(value)
                        else:
                            step.match.region = [int(v) for v in value]
                    elif name in ("masks", "crop"):
                        if name == "crop":
                            step.crop = [int(v) for v in value]
                        else:
                            step.masks = [[int(v) for v in row] for row in value]
                    elif name == "timeout":
                        step.timeout = float(value)
                    elif name == "after_wait":
                        step.after_wait = float(value)
                    elif name == "duration_ms":
                        step.duration_ms = int(value)
                    elif name == "scroll":
                        step.apply_scroll_options(value)
                    elif name == "seconds":
                        step.seconds = float(value)
                    elif name == "file":
                        step.file = str(value)
                    elif name == "key":
                        step.key = str(value)

        def emit(block_key: str, depth: int = 0, label_override: str = "",
                 overrides: dict[str, Any] | None = None) -> None:
            """与 vmharvest ``BlockLibrary._expand_one`` 逐条对齐。"""
            block = self.block_by_key(block_key)
            if block is None or depth > 6:
                return
            # 流程项自己的名字优先（引擎：call.label or block.label）
            label = label_override or block.label or block.key
            requires = block.when
            if block.use:
                # 引擎给前置积木传的是 label=f"{label}-前置"，名字要和它一致
                # 否则界面预览和真实执行的步骤名对不上（测试会抓出来）
                emit(block.use, depth + 1, label_override=f"{label}-前置")
            body = [Step.from_dict(step.as_dict()) for step in block.steps]
            stage_defaults = {k: v for k, v in (overrides or {}).items() if k in ("stage", "stage_route")}
            groups = (overrides or {}).get("steps", {})
            flat_options = (overrides or {}).get("options", {})
            for index, step in enumerate(body, 1):
                if "options" in OVERRIDABLE_BY_ACTION.get(step.action, ()):
                    step.options.update(copy.deepcopy(groups.get(str(index), {}).get("options", {})))
                    step.options.update(copy.deepcopy(flat_options))
                    flat_options = {}
                if step.action == "report_stage":
                    params = {**groups.get(str(index), {}), **stage_defaults}
                    step.stage = params.get("stage", step.stage)
                    step.stage_route = params.get("stage_route", step.stage_route)
                    stage_defaults.clear()
            # 前置检查：requires 存在且第一步没写 when 时，插一个 check
            if requires is not None and (not body or body[0].when is None):
                guard = Step(name=f"{label}-检查", action="check",
                             match=Match.from_dict(requires.as_dict()), timeout=8.0,
                             on_missing="skip")
                body.insert(0, guard)
            # 应用本次覆盖（只改副本）
            apply_overrides(body, overrides or {})
            # 识别文字被覆盖时，步骤名整个重写成「点「新文字」」——
            # 与引擎 _apply_overrides 完全一致（它不是替换括号里的内容，
            # 而是把名字整条换掉，所以原来的"输入框"之类后缀会消失）
            for step in body:
                if overrides and "text" in overrides and step.match is not None:
                    step.name = f"点「{overrides['text']}」"
            # 引擎 blocks._expand_one 的命名规则（顺序在 overrides 之后，
            # 所以流程项 label 优先级更高）：
            #   * 有 call.label 时——单步积木直接把步骤名换成 label，
            #     多步积木用 "label · 原步骤名"，因为 label 是作者对这一项
            #     业务的叫法，比积木里写死的示例名（"点「背包」"）准确；
            #   * use 前置传的 label 是 "<label>-前置"，同样套用这条。
            if label_override and body:
                if len(body) == 1:
                    body[0].name = label
                else:
                    for item in body:
                        item.name = f"{label} · {item.name}"
            shown = str((overrides or {}).get("text") or "") or label
            result.extend(body)
            # 有产出图 → 补一步 shot；没产出图但有完成判定 → 补一步 check
            if block.file:
                shot = Step(name=shown, action="shot", file=block.file, timeout=10.0,
                            on_missing="skip")
                match = block.expect or requires or (body[0].match if body else None)
                shot.match = Match.from_dict(match.as_dict()) if match is not None else None
                result.append(shot)
            elif block.expect is not None:
                result.append(Step(name=f"{label}-确认", action="check",
                                   match=Match.from_dict(block.expect.as_dict()),
                                   timeout=8.0, on_missing="skip"))

        for item in self.resolved_items(flow):
            if item.get("disabled"):
                continue
            if item.get("kind") == "block":
                overrides = item.get("overrides")
                start = len(result)
                emit(str(item.get("block")),
                     label_override=str(item.get("label") or ""),
                     overrides=overrides if isinstance(overrides, dict) else None)
                body = result[start:]
                unless = Match.from_dict(item["unless"]) if item.get("unless") else None
                for step in body:
                    if unless:
                        step.unless = unless
                    if step.action in ("shot", "scroll_shots") and item.get("image_group"):
                        step.image_group = item["image_group"]
                tap = next((step for step in body if step.action == "tap" and step.match and step.match.by == "ocr"), None)
                if tap and item.get("fallback_text"):
                    tap.fallback_text = item["fallback_text"]
                attempts = item.get("attempts", 1)
                if expand_retries and unless and isinstance(attempts, int) and 1 < attempts <= 20 and len(body) == 1:
                    press = body[0]
                    press.unless = None
                    rest = []
                    for n in reversed(range(1, attempts + 1)):
                        rest = [Step(name=f"{press.name}（{n}/{attempts}）", action="branch",
                                     match=unless, else_steps=[copy.deepcopy(press), *rest])]
                    result[start:] = rest
            elif item.get("step"):
                result.append(Step.from_dict(item["step"]))
        return result

    # --- 序列化 -------------------------------------------------------
    def as_dict(self) -> dict[str, Any]:
        return {
            "_id": self.id, "key": self.key, "name": self.name,
            "package": self.package, "activity": self.activity,
            "width": self.width, "height": self.height,
            "servers": list(self.servers), "fields": copy.deepcopy(self.fields),
            "dispatcher_game_id": int(self.dispatcher_game_id or 0),
            "accent": self.accent, "icon": self.icon,
            "emulator": self.emulator, "note": self.note,
            "keys": [k.as_dict() for k in self.keys],
            "coord_keys": {k: list(v) for k, v in self.coord_keys.items()},
            "steps": [s.as_dict() for s in self.steps],
            "blocks": [b.as_dict() for b in self.blocks],
            "flows": [f.as_dict() for f in self.flows],
            "fragments": copy.deepcopy(self.fragments),
            "active_flow": self.active_flow,
            "advance": [m.as_dict() for m in self.advance],
            "dismiss": copy.deepcopy(self.dismiss),
            **({"redaction": copy.deepcopy(self.redaction)} if self.redaction else {}),
            "account": copy.deepcopy(self.account),
            "login": copy.deepcopy(self.login),
            "result_ocr": copy.deepcopy(self.ocr_fields_at_game_size()),
            "ocr": self.ocr.as_dict() if self.ocr is not None else None,
            "input_mode": self.input_mode.as_dict() if self.input_mode is not None else None,
            "speed": self.speed.as_dict() if self.speed is not None else None,
            "cv": self.cv.studio_dict() if self.cv is not None else None,
            "failure": self.failure.as_dict() if self.failure is not None else None,
            "launch": self.launch.studio_dict() if self.launch is not None else None,
            "calibration": [a.as_dict() for a in self.calibration],
            "created": self.created, "updated": self.updated,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Game":
        return cls(
            id=str(raw.get("_id") or new_id()),
            key=str(raw.get("key") or "game"),
            name=str(raw.get("name") or "未命名游戏"),
            package=str(raw.get("package") or ""),
            activity=str(raw.get("activity") or ""),
            width=int(raw.get("width") or 720),
            height=int(raw.get("height") or 1280),
            servers=[str(s) for s in raw.get("servers", [])],
            dispatcher_game_id=_int_or_zero(raw.get("dispatcher_game_id")),
            fields=copy.deepcopy(raw.get("fields") or []),
            result_ocr=copy.deepcopy(raw.get("result_ocr") or []),
            accent=str(raw.get("accent") or "#5B8DEF"),
            icon=str(raw.get("icon") or "🎮"),
            emulator=str(raw.get("emulator") or "mumu"),
            note=str(raw.get("note") or ""),
            keys=[KeyBinding.from_dict(k) for k in raw.get("keys", [])],
            coord_keys={str(k): [int(v) for v in val] for k, val in (raw.get("coord_keys") or {}).items()},
            steps=[Step.from_dict(s) for s in raw.get("steps", [])],
            blocks=[Block.from_dict(b) for b in raw.get("blocks", [])],
            flows=[Flow.from_dict(f) for f in raw.get("flows", [])],
            fragments=copy.deepcopy(raw.get("fragments") or {}),
            active_flow=str(raw.get("active_flow") or ""),
            advance=[Match.wrapped(m) for m in raw.get("advance", [])],
            dismiss=copy.deepcopy(raw.get("dismiss") or []),
            redaction=copy.deepcopy(raw.get("redaction", {})),
            account=copy.deepcopy(raw.get("account") or {}),
            login=copy.deepcopy(raw.get("login") or {}),
            ocr=OcrSetting.from_dict(raw["ocr"]) if raw.get("ocr") is not None else None,
            input_mode=(InputSetting.from_dict(raw["input_mode"])
                        if raw.get("input_mode") is not None else None),
            speed=(SpeedSetting.from_dict(raw["speed"])
                   if raw.get("speed") is not None else None),
            # 存的是 "cv"（as_dict 写的就是这个），读的时候以前错查了 "vision"，
            # 导致 studio.json 里的图像模型设置**从来没被读回来过**——界面永远
            # 显示默认值，改完重开就丢。这里两个键都认，兼容可能存在的旧档。
            cv=(ModelSetting.from_dict(_cv_section(raw))
                if _cv_section(raw) is not None else None),
            failure=(FailureSetting.from_dict(raw["failure"])
                     if raw.get("failure") is not None else None),
            launch=(LaunchSetting.from_dict(raw["launch"])
                    if raw.get("launch") is not None else None),
            calibration=_parse_calibration(raw.get("calibration")),
            created=str(raw.get("created") or now_iso()),
            updated=str(raw.get("updated") or now_iso()),
        )

    # --- 校验 ---------------------------------------------------------
    def _export_dismiss_entry(self, entry: dict) -> dict:
        """Studio 保留按钮框，发布为现有引擎支持的客户区点击坐标。"""
        rule = copy.deepcopy(entry)
        if not isinstance(rule, dict) or "tap_region" not in rule:
            return rule
        rect = rule.pop("tap_region")
        if (not isinstance(rect, (list, tuple)) or len(rect) != 4
                or not all(type(v) is int for v in rect)
                or not (0 <= rect[0] < rect[2] <= self.width and 0 <= rect[1] < rect[3] <= self.height)):
            raise ValueError("点击限定区必须是游戏画面内的矩形")
        if any(k in rule for k in ("tap", "press", "key")):
            raise ValueError("每条弹窗规则只能选一个关闭动作")
        left, top, right, bottom = rect
        rule["tap"] = [(left + right) // 2, (top + bottom) // 2]
        return rule

    def exported_dismiss(self) -> list[dict]:
        return [self._export_dismiss_entry(entry) for entry in self.dismiss]

    def _validate_dismiss(self, issues: list[Issue]) -> None:
        """弹窗规则：引擎 ``_parse_dismiss`` 认哪些、不认哪些，这里先拦住。

        写错了不是「不生效」而是**整份脚本解析失败**，采集端一个游戏都跑不起来，
        所以在 studio 里推之前就要报出来。
        """
        for index, entry in enumerate(self.dismiss):
            where = f"弹窗处理 #{index + 1}"
            if not isinstance(entry, dict):
                issues.append(Issue("error", where, "规则必须是对象"))
                continue
            if "tap_region" in entry:
                try:
                    entry = self._export_dismiss_entry(entry)
                except ValueError as exc:
                    issues.append(Issue("error", where, str(exc)))
                    continue
            # 引擎 _parse_dismiss 的真实分支：有 press / key / tap 才拆 match，
            # 否则整条当**裸 match** 解析。所以「有 match、没动作」是非法写法。
            has_action = any(k in entry for k in ("press", "key", "tap"))
            if has_action:
                allowed = {"match", "press", "key", "tap"}
                extra = sorted(set(entry) - allowed)
                if extra:
                    issues.append(Issue(
                        "error", where, f"不认识的键：{', '.join(extra)}",
                        "只能有 match / press / key / tap；注释也别写，引擎会解析失败"))
                match = entry.get("match")
                if not isinstance(match, dict):
                    issues.append(Issue("error", where, "缺 match（要认什么）"))
                    continue
                check = Match.from_dict(match)
                check.validate(f"{where} · 匹配", issues)
                if not (check.by == "ocr" and check.text.strip()):
                    issues.append(Issue("error", where, "弹窗规则要用 OCR 文字定位"))
            else:
                if "match" in entry:
                    issues.append(Issue(
                        "error", where, "有 match 却没有动作，引擎会解析失败",
                        '要点这个字就写成裸 match {"by":"ocr","text":…}；'
                        '要按键就加 "press":"esc"'))
                    continue
                check = Match.from_dict(entry)
                check.validate(where, issues)
                if not (check.by == "ocr" and check.text.strip()):
                    issues.append(Issue("error", where, "弹窗规则要用 OCR 文字定位"))
            if "key" in entry:
                key = str(entry["key"]).strip().lower()
                if key not in ("back", "home"):
                    issues.append(Issue(
                        "error", where, f"key 只能是 back 或 home，实际 {key!r}",
                        "要按 ESC 请用 press 写法，别写 key"))
            if "press" in entry:
                key = str(entry["press"]).strip().lower()
                if not key:
                    issues.append(Issue("error", where, "press 不能为空"))
            if "tap" in entry:
                tap = entry["tap"]
                ok = (isinstance(tap, (list, tuple)) and len(tap) == 2
                      and all(isinstance(v, int) and not isinstance(v, bool) for v in tap))
                if not ok:
                    issues.append(Issue(
                        "error", where, "tap 必须是两个整数像素坐标 [x, y]",
                        "引擎按整数截断，写 0.5 会变成 0，点左上角——比例坐标不受支持"))
                elif any(int(v) < 0 for v in tap):
                    issues.append(Issue("error", where, "tap 坐标不能为负"))

    #: 引擎 keywindow 内置、不用配就能按的键（``vmharvest/keywindow.py``）
    BUILTIN_PRESS_KEYS = frozenset({
        "esc", "back", "home", "enter", "del", "tab", "space",
        "left", "up", "right", "down", "pgup", "pgdn", "end",
    })

    def _validate_known_keys(self, block, issues: list[Issue]) -> None:
        """``by=press`` / ``by=key`` 引用的键名必须真的存在。

        引擎加载期会做这件事（``rules._check_known_keys``）：引用一个
        keymap 里没有的键名，会**拒掉整份脚本**，采集端一个游戏都跑不起来。
        在 studio 里先拦下来，比推下去等引擎报错好得多——尤其是这个错误
        会让**所有游戏**都加载失败。

        * ``by=key`` （坐标键）→ 查 ``flow.json`` 的 keymap 坐标段
        * ``by=press``（模拟器键位）→ 查 ``keymap.<游戏>.json`` 的动作名，
          外加引擎 keywindow 内置的那些键（esc/back/tab…不用配）

        **占位符单独一条**：``<改成坐标表里的键名>`` 这类名字是 studio
        自己塞进去提醒用户"这里还没填"的。对它说"不在坐标表里"等于
        废话——答案直接是"去坐标表加一行，或把这块积木的键名改掉"。
        """
        where = f"积木 {block.label or block.key}"
        coord_names = set(self.keymap_coords())
        press_names = set(self.press_keys())
        known_press = press_names | self.BUILTIN_PRESS_KEYS
        reported: set[tuple[str, str]] = set()
        stack = list(block.steps)
        while stack:
            step = stack.pop()
            stack.extend(getattr(step, "then_steps", None) or [])
            stack.extend(getattr(step, "else_steps", None) or [])
            for match in (getattr(step, "match", None),
                          getattr(step, "when", None),
                          getattr(step, "expect", None)):
                if match is None or not getattr(match, "key", ""):
                    continue
                key = str(match.key)
                if (match.by, key) in reported:
                    continue
                reported.add((match.by, key))
                if is_placeholder_key(key):
                    issues.append(Issue(
                        "error", where,
                        f"键名还是占位符「{key}」，没换成真名字——引擎会拒绝加载",
                        "① 到「按键映射」页加一行（坐标键填 X/Y，模拟器键位填键盘键）；\n"
                        "② 或者删掉这块积木——它现在只是让你记着该配这个键"))
                elif match.by == "key" and key not in coord_names:
                    available = "、".join(sorted(coord_names)) or "（坐标表是空的）"
                    issues.append(Issue(
                        "error", where,
                        f"坐标键「{key}」不在坐标表里。可用：{available}",
                        "到「按键映射」页把键名加进坐标表，或改成表里已有的名字"))
                elif match.by == "press" and known_press and key not in known_press:
                    # "可用"里只列**这个游戏自己的键位**。把内置键
                    # （back/del/esc/home/…）也堆进来，一串十几个名字反而
                    # 淹没了真正该看的那几个。
                    available = ("、".join(sorted(press_names))
                                 or "（这个游戏还没配任何键盘键）")
                    issues.append(Issue(
                        "warn", where,
                        f"按键「{key}」不在键位表里。这个游戏配好的键盘键：{available}",
                        "到「按键映射」页把它配成键盘键，或确认 keymap 里有同名坐标；\n"
                        "内置键（esc/back/home/enter/del/tab…）不用配，直接填就能按"))

    def _validate_vision_usage(self, issues: list[Issue]) -> None:
        """**流程真的用到** detect 积木、却没开视觉检测 → 提醒一句。

        只在这个组合下提醒：光"视觉检测关着"是**默认状态**，不是错误。
        引擎的报错是一句 ``vision_not_configured``，用户看不出"去发布页开一下"。

        两条约束：
        * 只算流程**引用到**的积木——装通用积木会把 detect 积木一起装进来，
          装了不等于用了；
        * 级别是 **warn 不是 error**——装个积木就让整个游戏不许推送，
          比它想防的问题更糟。
        """
        if self.cv is not None and self.cv.mode != "off":
            return
        wired = {str(item.get("block") or "")
                 for flow in self.flows for item in flow.items}
        used: list[str] = []
        stack: list[Step] = [s for b in self.blocks if b.key in wired for s in b.steps]
        while stack:
            step = stack.pop()
            if step.action in ("detect", "detect_tap"):
                used.append(step.name or step.action)
            stack.extend(step.then_steps or [])
            stack.extend(step.else_steps or [])
        if not used:
            return
        issues.append(Issue(
            "warn", "视觉检测",
            f"流程里用了 {len(used)} 个图像匹配步骤（{'、'.join(used[:3])}…），"
            "但视觉检测是关闭的——这些步骤会直接失败（vision_not_configured）",
            "到「发布推送」页的「图像模型」里选「内置」或「远程」，再推一次"))

    def validate(self) -> list[Issue]:
        issues: list[Issue] = []
        if not GAME_KEY_RE.fullmatch(self.key or ""):
            issues.append(Issue("error", "游戏信息", f"游戏 key 不合法：{self.key!r}",
                                "小写字母数字下划线短横线，2~32 位"))
        if not self.name.strip():
            issues.append(Issue("error", "游戏信息", "游戏名称不能为空"))
        if not PKG_RE.fullmatch(self.package or ""):
            issues.append(Issue("error", "游戏信息", f"包名不合法：{self.package!r}"))
        if not (100 <= self.width <= 4096 and 100 <= self.height <= 4096):
            issues.append(Issue("error", "游戏信息", "分辨率需在 100~4096"))
        if self.dispatcher_game_id < 0:
            issues.append(Issue("error", "游戏信息",
                                f"调度器 game_id 不合法：{self.dispatcher_game_id}",
                                "留空，或填调度器里的数字编号如 9005"))
        if not self.flows:
            issues.append(Issue("error", "流程", "至少需要一个流程"))
        if self.launch:
            enabled_flows = {flow.key for flow in self.flows if flow.enabled}
            for caption, key in (("预启动流程", self.launch.prewarm_flow),
                                 ("接单后继续流程", self.launch.task_flow)):
                if key and key not in enabled_flows:
                    issues.append(Issue("error", "启动方式", f"{caption}不存在或未启用：{key}"))
            if self.launch.prewarm_flow and not self.launch.stop_page:
                issues.append(Issue("error", "启动方式", "配置预启动流程后，请拾取停止页面"))
        self._validate_dismiss(issues)
        try:
            from .redaction import validate_game
            validate_game(self)
        except ValueError as exc:
            issues.append(Issue("error", "截图打码", str(exc)))
        if self.ocr is not None:
            self.ocr.validate(issues)
        if self.cv is not None:
            self.cv.validate(issues)
        self._validate_vision_usage(issues)
        if self.failure is not None:
            self.failure.validate(issues)
        if not self.blocks and not any(f.python_source is not None for f in self.flows):
            issues.append(Issue("warn", "积木", "还没有任何积木，流程只能走内联步骤"))

        seen_actions: set[str] = set()
        for index, binding in enumerate(self.keys):
            binding.validate(f"键位 {binding.label or binding.action} #{index + 1}", issues,
                             self.width, self.height)
            if binding.action in seen_actions:
                issues.append(Issue("error", f"键位 {binding.action}", "键位名重复"))
            seen_actions.add(binding.action)

        block_keys: set[str] = set()
        for index, block in enumerate(self.blocks):
            if block.key in block_keys:
                issues.append(Issue("error", f"积木 {block.key}", "积木 key 重复"))
            block_keys.add(block.key)
        for block in self.blocks:
            block.validate(f"积木 {block.label or block.key}", issues, block_keys)
            self._validate_known_keys(block, issues)
        # use 成环检测
        state: dict[str, int] = {}

        def visit(name: str, trail: list[str]) -> None:
            if state.get(name) == 2:
                return
            if state.get(name) == 1:
                cycle = " → ".join([*trail[trail.index(name):], name])
                issues.append(Issue("error", f"积木 {name}", f"积木循环引用：{cycle}"))
                return
            state[name] = 1
            block = self.block_by_key(name)
            if block is not None and block.use and block.use in block_keys:
                visit(block.use, [*trail, name])
            state[name] = 2

        for block in self.blocks:
            visit(block.key, [])

        flow_keys: set[str] = set()
        for flow in self.flows:
            if flow.key in flow_keys:
                issues.append(Issue("error", f"流程 {flow.key}", "流程 key 重复"))
            flow_keys.add(flow.key)
            flow.validate(f"流程 {flow.label or flow.key}", issues, block_keys)
            # 分支跳转目标必须能在本流程里找到（三级匹配，与引擎一致）。
            # 引擎找不到只会 warn 后继续，但那是"静默失效"——用户配了半天
            # 没生效还不知道。在保存时就提醒出来。
            names = flow_item_names(
                flow.items,
                lambda key: (self.block_by_key(key).label
                             if self.block_by_key(key) else ""))
            for item in flow.items:
                if item.get("kind") not in (None, "block"):
                    continue
                block = self.block_by_key(str(item.get("block") or ""))
                if block is None:
                    continue
                shown = str(item.get("label") or block.label or block.key)
                for step in _iter_branch_steps(block.steps):
                    for field, label in (("then_to", "命中"), ("else_to", "未命中")):
                        target = str(getattr(step, field) or "").strip()
                        if not target:
                            continue
                        if resolve_jump_target(target, names) is None:
                            issues.append(Issue(
                                "warn", f"流程 {flow.label or flow.key} · {shown}",
                                f"分支「{step.name}」{label}跳转目标找不到：{target!r}",
                                "目标要写流程里某一项的名字；引擎找不到时只会"
                                "记一条警告然后继续往下跑"))
            # 片段引用必须存在
            for entry in self.resolved_items(flow):
                if not entry.get("disabled"):
                    block = self.block_by_key(entry.get("block", ""))
                    for index, step in enumerate(block.steps if block else [], 1):
                        if step.action not in ("qr_capture", "icon_property"):
                            continue
                        overrides = entry.get("overrides") or {}
                        scoped = overrides.get("steps", {}).get(str(index), {})
                        opts = {**step.options, **scoped.get("options", {})}
                        if index == 1:
                            opts.update(overrides.get("options", {}))
                        where = f"流程 {flow.label or flow.key} · {entry.get('label') or block.label}"
                        if not opts.get("region") or not opts.get("reference"):
                            issues.append(Issue("error", where, "请先双击流程项框选区域"))
                        if step.action == "icon_property":
                            if not all(opts.get(k) for k in ("fieldName", "fieldKey", "samples")):
                                issues.append(Issue("error", where, "请配置图标样本、属性名和 Key"))
                            elif any(f.get("fieldKey") == opts["fieldKey"] for f in self.result_ocr):
                                issues.append(Issue("error", where, "图标属性 Key 与 OCR 识别返回重复"))
                if entry.get("block") == "press_until_visible" and not entry.get("disabled") and not entry.get("unless"):
                    issues.append(Issue("error", f"流程 {flow.label}", "「按键直到看到目标」缺少停止条件",
                                        "双击流程项，填写「命中时跳过」及目标区域"))
            for item in flow.items:
                name = str(item.get("block") or "")
                if item.get("kind") == "fragment" or name.startswith("@"):
                    frag = name.lstrip("@")
                    if frag not in self.fragments:
                        issues.append(Issue(
                            "error", f"流程 {flow.label}",
                            f"引用了不存在的片段：@{frag}",
                            "在「流程编排」里新建片段，或去掉这个引用"))

        # 键位引用检查**统一在 _validate_known_keys 里做**（按积木粒度，
        # 报错会带上"可用的名字"）。这里不再重复逐步骤报一遍，
        # 否则同一个缺失会变成两条错误，用户以为有两个问题。
        if self.active_flow and self.active_flow not in flow_keys:
            issues.append(Issue("warn", "流程", f"默认流程 {self.active_flow} 不存在，推送时用第一个"))

        # 每条流程展开后的截图文件名必须唯一——vmharvest 加载期就会拒绝重名，
        # 因为后一张会覆盖前一张。本应用必须在推送前就拦住，别等引擎报错。
        for flow in self.flows:
            names = self._raw_shots_of_flow(flow)
            duplicated = sorted({n for n in names if names.count(n) > 1})
            if not duplicated:
                continue
            # 找出是哪几块积木产出了同名文件，方便用户定位
            owners: dict[str, list[str]] = {}
            for item in self.resolved_items(flow):
                if item.get("disabled") or item.get("kind") != "block":
                    continue
                block = self.block_by_key(str(item.get("block")))
                if block is None:
                    continue
                # 收集这块积木自己（含 use 前置）会产出的文件名
                chain: list[Block] = []
                cursor: Block | None = block
                depth = 0
                while cursor is not None and depth < 7:
                    chain.append(cursor)
                    cursor = self.block_by_key(cursor.use) if cursor.use else None
                    depth += 1
                local: list[str] = []
                for link in chain:
                    for step in link.steps:
                        if step.action == "shot" and step.file:
                            local.append(step.file)
                        elif step.action == "scroll_shots" and step.file:
                            local.extend(step.file.format(n=n)
                                         for n in range(1, max(1, step.scroll_max) + 1))
                    if link.file:
                        local.append(link.file)
                # 流程项自己的产出图覆盖也算
                if item.get("file"):
                    local.append(str(item.get("file")))
                for produced in local:
                    if produced and produced in duplicated:
                        owners.setdefault(produced, []).append(
                            str(item.get("label") or block.label or block.key))
            detail = "；".join(
                f"{name}（{('、'.join(owners.get(name, []))) or '多处'}）"
                for name in duplicated)
            issues.append(Issue(
                "error", f"流程 {flow.label or flow.key}",
                f"截图文件名重复，后一张会覆盖前一张：{detail}",
                "同一积木在同一流程里用了两次、或积木的产出图和它内部步骤的截图同名。"
                "改其中一处的文件名，或在流程项参数里覆盖产出文件名"))

        flow = self.active()
        if flow is not None and flow.enabled and flow.python_source is None and not self.shots_of_flow(flow):
            issues.append(Issue("warn", "流程",
                                f"流程「{flow.label}」没有产出任何业务图，调度器会拒收空成功单"))

        # 业务图命名：调度器 9004 要求 [0-9]{2}_[a-z0-9_]+\.png，
        # 不合规的图会在交结果时被判 invalid_images。这里提前提醒。
        for flow in self.flows:
            for name in self.shots_of_flow(flow):
                if not DELIVERY_SHOT_RE.fullmatch(name):
                    issues.append(Issue(
                        "warn", f"流程 {flow.label}",
                        f"业务图「{name}」不符合调度器命名规则",
                        "需形如 02_inventory.png：两位数字前缀 + 小写字母数字下划线"))
                    break
        return issues

    def errors(self) -> list[Issue]:
        return [i for i in self.validate() if i.level == "error"]


@dataclass
class Target:
    """推送目标：配置要送到哪里去执行。"""

    id: str = field(default_factory=lambda: new_id())
    name: str = "本机"
    kind: str = "desktop"          # desktop | dispatcher | emulator | app | version_server
    enabled: bool = True
    device_id: str = ""
    serial: str = ""
    window_title: str = ""
    dispatch_url: str = "http://127.0.0.1:19000/internal/mobile"
    #: app 目标：静态发布根目录（里面是 releases/）
    release_dir: str = ""
    #: app 目标：手机里填的地址，只用来提示
    publish_url: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"_id": self.id, "name": self.name, "kind": self.kind,
                "enabled": self.enabled, "device_id": self.device_id,
                "serial": self.serial, "window_title": self.window_title,
                "dispatch_url": self.dispatch_url, "release_dir": self.release_dir,
                "publish_url": self.publish_url}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Target":
        return cls(
            id=str(raw.get("_id") or new_id()),
            name=str(raw.get("name") or "目标"),
            kind=str(raw.get("kind") or "desktop"),
            enabled=bool(raw.get("enabled", True)),
            device_id=str(raw.get("device_id") or ""),
            serial=str(raw.get("serial") or ""),
            window_title=str(raw.get("window_title") or ""),
            dispatch_url=str(raw.get("dispatch_url") or "http://127.0.0.1:19000/internal/mobile"),
            release_dir=str(raw.get("release_dir") or ""),
            publish_url=str(raw.get("publish_url") or ""),
        )


@dataclass
class Settings:
    adb_path: str = "adb"
    adb_port: int = 5037
    ocr_url: str = "http://127.0.0.1:8000"
    ocr_provider: str = "service"
    hold_ms: int = 60
    mode: str = "adb"
    output_root: str = "exports"
    dispatcher_url: str = "http://127.0.0.1:19000"
    vmharvest_dir: str = r"E:\deepseek\vmharvest"
    auto_validate: bool = True
    theme: str = "midnight"

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Settings":
        base = cls()
        for key, value in (raw or {}).items():
            if hasattr(base, key):
                current = getattr(base, key)
                try:
                    setattr(base, key, type(current)(value) if current is not None else value)
                except (TypeError, ValueError):
                    pass
        return base


@dataclass
class Workspace:
    games: list[Game] = field(default_factory=list)
    targets: list[Target] = field(default_factory=list)
    settings: Settings = field(default_factory=Settings)
    path: Path | None = None
    version: int = SCHEMA
    #: 上次选的是哪个游戏（存的是 game.id）。重开软件时恢复选择，
    #: 不用每次都从头点一遍——以前靠下拉框当前项，重启就是第一个游戏。
    active_game: str = ""

    @property
    def name(self) -> str:
        return self.path.stem if self.path else "未命名工作区"

    def game(self, ident: str) -> Game | None:
        return next((g for g in self.games if g.id == ident or g.key == ident), None)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "saved": now_iso(),
            "active_game": self.active_game,
            "games": [g.as_dict() for g in self.games],
            "targets": [t.as_dict() for t in self.targets],
            "settings": self.settings.as_dict(),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], path: Path | None = None) -> "Workspace":
        return cls(
            games=[Game.from_dict(g) for g in raw.get("games", [])],
            targets=[Target.from_dict(t) for t in raw.get("targets", [])],
            settings=Settings.from_dict(raw.get("settings") or {}),
            path=path,
            version=int(raw.get("schema") or SCHEMA),
            active_game=str(raw.get("active_game") or ""),
        )

    # --- 文件读写（原子写：先写临时文件再替换，断电不会写坏） ---------
    def load(self, path: Path | str) -> "Workspace":
        target = Path(path)
        try:
            raw = json.loads(target.read_text(encoding="utf-8-sig"))
        except OSError as error:
            raise ValidationError(f"工作区文件无法读取：{error}") from error
        except ValueError as error:
            raise ValidationError(f"工作区文件不是合法 JSON：{error}") from error
        data = Workspace.from_dict(raw, target)
        self.__dict__.update(data.__dict__)
        return self

    def save(self, path: Path | str | None = None) -> Path:
        target = Path(path) if path else self.path
        if target is None:
            raise ValidationError("还没有指定工作区文件")
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.as_dict(), ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(prefix=".ws-", suffix=".json", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            # Windows 上 os.replace 可覆盖已存在的目标，且是原子的
            os.replace(tmp, target)
            self.path = target
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return target


# ---------------------------------------------------------------------------
# 示例工作区：新用户第一次打开就有能跑的东西
# ---------------------------------------------------------------------------
def demo_workspace() -> Workspace:
    """内置「梦幻新诛仙」示例：结构与 app 实际解析通过的 flow.json 一致。

    键位是对外约定里的坐标 keymap（``bag_entry: [672, 474]``），界面点按走
    ``key`` 定位；``press`` 只在把「动作 → 键盘键」也填了的时候才用得上。
    """
    game = Game(
        key="mhxzx",
        name="梦幻新诛仙：轻享",
        package="com.pwrd.mzlite.laohu",
        activity="com.pwrd.mzlite.LaunchActivity",
        width=720, height=1280,
        servers=["一梦诛仙", "瑶光映雪"],
        accent="#7B61FF", icon="⚔️", emulator="mumu",
        note="键位坐标来自 app 实测通过的 flow.json（bag_entry 672,474）",
    )
    game.coord_keys = {"main_back_arrow": [60, 1230]}
    # 键位表：名字 → 坐标。这就是 flow.json 的 keymap
    key_rows = [
        ("menu_button", "主菜单按钮", 680, 460),
        ("bag_entry", "背包入口", 672, 474),
        ("pet_entry", "战宠入口", 369, 553),
        ("appearance_entry", "外观入口", 114, 785),
        ("welfare_entry", "福利入口", 366, 1123),
        ("main_back_button", "返回按钮", 60, 1230),
    ]
    palette = ["#5B8DEF", "#22C55E", "#F59E0B", "#EC4899", "#06B6D4", "#A855F7", "#EF4444"]
    for index, (name, label, x, y) in enumerate(key_rows):
        game.keys.append(KeyBinding(action=name, label=label, kind="coords", x=x, y=y,
                                    color=palette[index % len(palette)]))
    # 方便用模拟器键位试跑：只是备注，不会写进 keymap
    for name, key in (("bag_entry", "b"), ("appearance_entry", "h"), ("pet_entry", "p")):
        binding = next(k for k in game.keys if k.action == name)
        binding.key = key
        binding.note = f"MuMu 里也可以按 {key.upper()}"
    # vmharvest 2026-11-16：关面板改用 ESC（比点返回箭头快，且不怕坐标漂移）
    game.keys.append(KeyBinding(action="esc", label="关闭面板", kind="key", key="esc",
                                note="按 ESC 关面板（vmharvest 实测最快）",
                                color="#EF4444"))

    # 打开主菜单：所有面板共用的前置积木
    game.blocks.append(Block(
        key="open_menu", label="打开主菜单", icon="☰", color="#64748B",
        description="先点出主菜单，后面的面板入口都在它上面",
        steps=[Step(name="开菜单", action="tap",
                    match=Match(by="key", key="menu_button"),
                    when=Match(by="ocr", text="背包"),
                    expect=Match(by="ocr", text="修仙道"),
                    after_wait=1.5, on_missing="skip")],
    ))
    panels = [
        ("open_bag", "背包", "包", "bag_entry", "整理", "02_inventory.png"),
        ("open_pets", "战宠", "宠", "pet_entry", "战宠", "05_pets.png"),
        ("open_appearance", "外观", "衣", "appearance_entry", "外观", "07_appearance.png"),
        ("open_welfare", "福利", "礼", "welfare_entry", "福利", "12_welfare.png"),
    ]
    for index, (key, label, icon, entry, expect_text, file) in enumerate(panels):
        game.blocks.append(Block(
            key=key, label=label, icon=icon, color=palette[index % len(palette)],
            file=file, use="open_menu",
            description=f"点主菜单上的「{label}」并截图",
            expect=Match(by="ocr", text=expect_text),
            when=Match(by="ocr", text="修仙道"),
            steps=[Step(name=f"点{label}", action="tap",
                        match=Match(by="key", key=entry),
                        when=Match(by="ocr", text="修仙道"),
                        expect=Match(by="ocr", text=expect_text),
                        after_wait=2.5, on_missing="skip")],
        ))
    game.blocks.append(Block(
        key="back_to_main", label="回到主界面", icon="↩", color="#64748B",
        description="按 ESC 关闭面板（vmharvest 实测比点返回箭头快，也不怕坐标漂移）",
        expect=Match(by="ocr", text="背包", region=[600, 520, 719, 610]),
        steps=[Step(name="按 ESC 关闭", action="tap",
                    match=Match(by="press", key="esc"),
                    after_wait=1.8, on_missing="skip")],
    ))

    def seq(names: Sequence[Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for name in names:
            if isinstance(name, str) and name.startswith("@"):
                out.append({"kind": "fragment", "block": name, "id": new_id()})
            else:
                out.append({"kind": "block", "block": name, "disabled": False, "id": new_id()})
        return out

    # 片段：三个面板 + 返回，被两条流程共用
    game.fragments = {"core": ["open_bag", "back_to_main", "open_pets", "back_to_main",
                               "open_appearance", "back_to_main"]}
    game.flows = [
        Flow(key="full", label="完整（背包+战宠+外观+福利）",
             description="@core 片段 + 福利", color="#7B61FF",
             items=seq(["@core", "open_welfare", "back_to_main"])),
        Flow(key="lite", label="精简（背包+外观）", description="只开两个面板",
             color="#22C55E",
             items=seq(["open_bag", "back_to_main", "open_appearance", "back_to_main"])),
        Flow(key="appearance_only", label="只要外观", description="在精简基础上去掉背包",
             color="#F59E0B",
             items=[{"kind": "block", "block": "open_bag", "disabled": True, "id": new_id()},
                    {"kind": "block", "block": "back_to_main", "disabled": True, "id": new_id()},
                    {"kind": "block", "block": "open_appearance", "id": new_id()},
                    {"kind": "block", "block": "back_to_main", "id": new_id()}]),
    ]
    game.active_flow = "full"
    game.advance = [
        Match(by="ocr", text="登录", region=[250, 660, 470, 745]),
        Match(by="ocr", text="踏入仙途", region=[150, 940, 570, 1080]),
        Match(by="ocr", text="再续仙缘", region=[150, 940, 570, 1080]),
    ]
    targets = [
        Target(name="本机模拟器", kind="desktop", device_id="pc-local",
               serial="emulator-5554", window_title="MuMu安卓设备-1"),
        Target(name="脚本热更（19010）", kind="app", device_id="mhxzx-phone-01",
               dispatch_url="http://10.132.1.26:19010"),
        Target(name="云端调度器", kind="dispatcher", device_id="mhxzx-phone-01",
               serial="emulator-5556"),
        Target(name="模拟器键位", kind="emulator", device_id="mumu-01",
               window_title="MuMu安卓设备-1", serial="emulator-5554"),
    ]
    return Workspace(games=[game], targets=targets)
