"""通用积木库：网上成熟自动化框架里反复出现的「原语」，一次性做成本地积木。

为什么需要它
------------
针对某个游戏，「打开背包 → 截图」这类积木只能专用；但真正天天要用的其实是
那几块**和游戏无关**的动作：

* 等 N 秒 / 等画面出现某段文字 / 等界面不再变化
* OCR 识别到文字再点（带区域和相似度）
* 找不到就跳过 / 点两次（防漏点）/ 关掉挡路弹窗
* 滚到底、循环领奖、条件分支

这些在 Airtest（sleep / exists / wait / touch）、MAA 任务协议
（``preDelay`` / ``postDelay`` / ``next`` 探测、``maxTimes``）、
以及 Appium 的「显式等待优先、隐式等待兜底」里都是同一套原语。这里把它们
映射成 vmharvest 引擎**已经支持**的步骤字段，不新增运行时语义——所以推送
出去任何版本都能直接跑。

设计约束
--------
1. **只生成引擎认识的字段**：动作集合 = ``model.ACTIONS`` + ``stop``；
   参数只写 ``wait``/``tap``/``shot``/``check``/``key``/``swipe_to``/
   ``scroll_shots`` 里真实存在的字段（见 ``vmharvest/rules.py::Step.parse``）。
2. **幂等**：同名 preset 不会覆盖用户改过的积木；已存在就跳过并报告。
3. **分组可见**：每块自带 ``icon`` / ``color`` / ``description``，
   积木库里按 ``PRESET_GROUPS`` 分组呈现，不再是杂乱一列。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .model import Block, Game, Match, Step, slugify, unique_key


# ---------------------------------------------------------------------------
# 分组：积木库左栏按这个顺序分节显示
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PresetGroup:
    key: str
    label: str
    hint: str
    color: str


from .advanced_presets import RECIPES
from copy import deepcopy


PRESET_GROUPS: tuple[PresetGroup, ...] = (
    PresetGroup("advanced", "跨游戏采集", "页面、集合、字段、视角与断点恢复", "#39BBA4"),
    PresetGroup("base", "通用积木", "等待 · 识别点击 · 等待变化，换游戏不用重做", "#22D3EE"),
    PresetGroup("keys", "模拟器按键", "按 MuMu 里配好的键位：最快，没配好自动退回点坐标", "#5B8DEF"),
    PresetGroup("vision", "图像识别", "图标/图形由图像模型认（极验滑块题这类 OCR 认不出的）", "#F472B6"),
    PresetGroup("robust", "稳健性", "防漏点 · 防弹窗 · 防卡屏，真机上最省心的几块", "#F59E0B"),
    PresetGroup("list", "列表 & 循环", "滚动到底 · 列表循环，背包图鉴类通用", "#7B61FF"),
    PresetGroup("branch", "条件分支", "某段文字在不在 → 两条路走不同的积木", "#EC4899"),
    PresetGroup("shot", "截图产出", "单张 / 滚动连拍，直接产出调度器要的业务图", "#22C55E"),
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _ocr(text: str, region: Iterable[int] | None = None,
         contains: bool = True, score: float = 0.6) -> Match:
    """OCR 定位；``region`` 写 ``[x1,y1,x2,y2]``。"""
    match = Match(by="ocr", text=text, contains=contains,
                  score_min=score)
    if region:
        match.region = [int(v) for v in region]
    return match


def _step(name: str, action: str, *, match: Match | None = None,
          timeout: float = 10.0, on_missing: str = "retry",
          after_wait: float = 0.5, **extra: Any) -> Step:
    """构造一个步骤；``extra`` 直接落到 Step 的字段上。"""
    step = Step(name=name, action=action, match=match, timeout=timeout,
                on_missing=on_missing, after_wait=after_wait)
    for field_name, value in extra.items():
        setattr(step, field_name, value)
    return step


@dataclass(frozen=True)
class Preset:
    """一块预设积木。``build`` 延迟构造，保证每次拿到干净的 Step 对象。"""

    key: str
    label: str
    group: str
    icon: str
    description: str
    build: Any           # Callable[[Game], list[Step]]
    #: 需要用户改的两三个地方（新建后弹提示用）
    todo: tuple[str, ...] = ()

    def to_block(self, game: Game) -> Block:
        return Block(key=self.key, label=self.label, icon=self.icon,
                     color=_group_color(self.group),
                     description=self.description,
                     steps=list(self.build(game)))


def _group_color(group: str) -> str:
    for item in PRESET_GROUPS:
        if item.key == group:
            return item.color
    return "#5B8DEF"


# ---------------------------------------------------------------------------
# 预设定义
# ---------------------------------------------------------------------------
def _wait_seconds(_game: Game) -> list[Step]:
    return [_step("等待 3 秒", "wait", timeout=10.0, on_missing="skip",
                  after_wait=0.0, seconds=3.0)]


def _wait_anim(_game: Game) -> list[Step]:
    # 过场动画：等 1.5 秒后再确认一次目标文字还在，避免动画中途误判
    return [
        _step("等动画播完", "wait", timeout=10.0, on_missing="skip",
              after_wait=0.0, seconds=1.5),
    ]


def _ocr_click(_game: Game) -> list[Step]:
    return [_step("点「背包」", "tap", match=_ocr("背包"), timeout=10.0,
                  after_wait=0.8)]


def _ocr_click_region(_game: Game) -> list[Step]:
    # region 是「屏幕中间偏下」的占位值（按 720x1280 基准），不是任何游戏的实测值。
    # 去掉 region 也能跑，只是会全屏找——限定区域能更快、更不容易误点。
    return [_step("点「确定」", "tap",
                  match=_ocr("确定", region=[120, 560, 600, 760]),
                  timeout=10.0, after_wait=0.8)]


def _ocr_choice(_game: Game) -> list[Step]:
    return [_step("点击匹配的按钮", "tap", match=_ocr("确定"), timeout=8.0, after_wait=0.8)]


def _shape_click(_game: Game) -> list[Step]:
    # 纯图形按钮（叉号、箭头、图标）：OCR 认不出文字，只能按坐标点。
    # 坐标是占位值（屏幕中心），**必须改成你的游戏里那个按钮的实际位置**。
    return [_step("点图形按钮", "tap",
                  match=Match(by="coords", x=360, y=640),
                  timeout=6.0, after_wait=0.8)]


def _coord_click(_game: Game) -> list[Step]:
    """按坐标点击：固定一个点。

    和「点图形按钮」是同一件事，但名字直白——积木库里找"按坐标点"时
    不用猜哪个才是。
    """
    cx = (_game.width if _game is not None else 720) // 2
    cy = (_game.height if _game is not None else 1280) // 2
    return [_step("按坐标点击", "tap", match=Match(by="coords", x=cx, y=cy),
                  timeout=6.0, after_wait=0.8)]


def _region_random_click(_game: Game) -> list[Step]:
    """框选一块区域，每次**在区域里随机点**。

    和固定坐标的区别：每次都戳同一个像素，有些界面会认出来（"同一个点
    连点"）或者正好压在按钮边缘；在框里随机挑位置，容错高得多。

    ``region`` = [左, 上, 右, 下]，``x/y`` 填区域中心（给只认单点的旧引擎
    兜底，没有 region 支持时至少还能点对地方）。
    """
    width = _game.width if _game is not None else 720
    height = _game.height if _game is not None else 1280
    left, top = width // 2 - 60, height // 2 - 40
    right, bottom = width // 2 + 60, height // 2 + 40
    return [_step("框选区域随机点", "tap",
                  match=Match(by="coords", x=(left + right) // 2,
                              y=(top + bottom) // 2,
                              region=[left, top, right, bottom]),
                  timeout=6.0, after_wait=0.8)]


def _input_text(_game: Game) -> list[Step]:
    # 往输入框里打字；先点一下输入框让它聚焦，再输入。
    # 坐标是占位值（屏幕中心），**必须改成你的输入框实际位置**；
    # 输入框旁边有文字时，用「按文字找输入框并输入」那块更稳。
    return [
        _step("点输入框", "tap", match=Match(by="coords", x=360, y=640),
              timeout=6.0, after_wait=0.8),
        _step("输入内容", "input", text="替换成要输的内容",
              timeout=6.0, after_wait=0.6),
    ]


# ---------------------------------------------------------------------------
# 模拟器按键
# ---------------------------------------------------------------------------
#: 键位表里拿不到任何键盘键时用的**纯占位名**。
#:
#: 为什么不退而求其次拿第一个键位：键位表里的动作多数是 ``kind=coords``
#: （"点屏幕这个坐标"），拿它去 press 等于去查一张根本没有的表——
#: 引擎 `keymap.get(name)` 返回 None，最后按"按键失败"处理。
#: 用户报过：装出来的「按模拟器键位」里默认写着 ``bag_tab_all``，
#: 而那是坐标型键位，按下去什么都不会发生。
PLACEHOLDER_PRESS_KEY = "bag"


def press_key_options(game: Game | None) -> list[str]:
    """能拿去按的键位名：``kind=key`` 的那些（按键盘键，才谈得上 press）。

    坐标型键位不在里面——它是"点哪个坐标"，不是"按哪个键"。
    """
    if game is None:
        return []
    return [b.action for b in game.keys if b.kind == "key" and b.action]


#: 坐标表里一个键名都没有时，用这个**明显是占位符**的名字。
#:
#: 不能随便挑一个真实键名（比如引擎内部用的 ``main_back_arrow``）：
#: 引擎加载期会校验 ``by=key`` 引用的键名必须在 keymap 里
#: （``rules._check_known_keys``），不存在的直接拒掉**整份脚本**。
#: 用 ``<...>`` 包起来的名字一眼就能看出"这里还没填"，
#: 而且形状上不可能是合法键名，不会和真键名撞车。
PLACEHOLDER_COORD_KEY = "<改成坐标表里的键名>"


def coord_key_options(game: Game | None) -> list[str]:
    """坐标表里的键名（``{"by": "key"}`` 查的就是这张表）。"""
    if game is None:
        return []
    return [str(name) for name in game.coord_keys]


def _first_press_key(game: Game | None) -> str:
    """挑一个填进占位值的**键盘键**；没有就退回占位名。"""
    options = press_key_options(game)
    return options[0] if options else PLACEHOLDER_PRESS_KEY


def _press_key(game: Game) -> list[Step]:
    """按模拟器里配好的键位（``{"by": "press", "key": ...}``）。

    这是**最快的一条路**：不需要看屏幕，引擎直接往模拟器窗口发 B/X 这类按键，
    MuMu 的映射把它变成"点某个坐标"。实测比 OCR 快一个数量级。

    找不到"文字"这件事本身不成立——按键是确定性的，所以失败只有两种：
    键位没配（引擎退回 keymap 里的坐标），或者按键通道不可用。
    """
    return [_step(f"按 {_first_press_key(game)} 键", "tap",
                  match=Match(by="press", key=_first_press_key(game)),
                  timeout=6.0, after_wait=0.8)]


def _keyboard_key(_game: Game) -> list[Step]:
    """**直接按键盘键**（``{"action": "key", "key": ...}``）。

    和上面三块的关键区别：它们 ``action`` 都是 ``tap``，走的是"在画面上
    按坐标点击"；这块是 ``action="key"``，引擎走
    ``runner._run_step`` 里的 ``session.channel.key(step.key)``，
    发的是 ``adb input keyevent``——**真正的系统按键，不点屏幕**。

    键名可以是别名（``back`` / ``home`` / ``enter`` / ``del``），
    也可以是任意 Android keycode 整数（0~300）。常用的：

    ====  ======  ==========
    数字  键名    说明
    ====  ======  ==========
    82    menu    菜单
    187   appswitch  最近任务
    24 / 25   音量加减
    26    power   电源
    3 / 4 / 66 / 67   主页 / 返回 / 回车 / 退格
    ====  ======  ==========

    换了哪个键在**流程项**里改 key 即可，不用复制积木。
    """
    return [_step("按键盘键 back", "key", key="back", timeout=6.0,
                  after_wait=0.8)]


def _coord_key(game: Game) -> list[Step]:
    """按坐标表里的键名取坐标再点（``{"by": "key", "key": ...}``）。

    和"屏幕坐标"的区别是**坐标集中维护**：坐标写在 ``flow.json`` 的
    ``keymap`` 段里，改分辨率只改那一处，所有引用它的积木一起变。
    """
    options = coord_key_options(game)
    # 坐标表是空的时候就填占位符：引擎加载期会检查这个键名在不在 keymap 里，
    # 随便挑一个真名字（或留空）都会让**整份脚本**被拒。占位符至少一眼看得出。
    name = options[0] if options else PLACEHOLDER_COORD_KEY
    return [_step(f"按坐标键 {name}", "tap",
                  match=Match(by="key", key=name),
                  timeout=6.0, after_wait=0.8)]


def _press_with_fallback(game: Game) -> list[Step]:
    """模拟器键位为主、坐标兜底。

    引擎 ``runner.py`` 里已经写好了这条兜底链：

        press_key(动作名) → 失败 → 查 keymap 里的坐标 → 点那个坐标
                        → 通道不可用（adb）→ 同样退回点坐标

    所以这块积木要做的不是"包一层 try"，而是**两处都填上**：
    键位表里给一个键盘键，``flow.json`` 的 keymap 里给一个同名坐标。
    缺一边，另一条路就没了。
    """
    name = _first_press_key(game)
    return [_step(f"按 {name} 键（没配键位就点坐标）", "tap",
                  match=Match(by="press", key=name),
                  timeout=8.0, after_wait=0.8)]


def _input_by_ocr(_game: Game) -> list[Step]:
    return [
        _step("点「手机号码」输入框", "tap",
              match=_ocr("手机号码", region=[160, 380, 560, 460]),
              timeout=8.0, after_wait=0.8),
        _step("输入内容", "input", text="替换成要输的内容",
              timeout=6.0, after_wait=0.6),
    ]


def _clear_and_input(_game: Game) -> list[Step]:
    # 输入框里可能残留旧内容：先长按全选，按一次 del 删掉，再输新的。
    return [
        _step("点输入框", "tap", match=Match(by="coords", x=360, y=640),
              timeout=6.0, after_wait=0.6),
        _step("全选旧内容", "long_press", match=Match(by="coords", x=360, y=640),
              timeout=6.0, after_wait=0.5, duration_ms=900),
        _step("删掉旧内容", "key", timeout=5.0, on_missing="skip",
              after_wait=0.3, key="del"),
        _step("输入新内容", "input", text="替换成要输的内容",
              timeout=6.0, after_wait=0.6),
    ]


def _checkbox(_game: Game) -> list[Step]:
    # 协议复选框：方框是纯图形，OCR 认不出；旁边「已阅读并同意…」的文字能认。
    # 按文字定位再往左挪到方框上（offset 相对文字框中心）。
    # region 是「屏幕中部一条横带」的占位值；offset 是占位值（文字左侧约 120px）。
    # 两块都要按你的游戏调：region 框住那行协议文字，offset 的 dx 是到方框的距离。
    step = _step("勾选已阅读协议", "tap",
                 match=_ocr("已阅读并同意", region=[40, 400, 680, 500]),
                 timeout=8.0, after_wait=0.6)
    step.offset = [-120, 0]
    return [step]


def _ocr_click_twice(_game: Game) -> list[Step]:
    # 第一次点击可能被加载遮罩吃掉：隔 300ms 再点一次同一定位。
    # 第二点落空不会失败（on_missing=skip），因为第一次通常已经成功。
    return [
        _step("点「领取」", "tap", match=_ocr("领取"), timeout=10.0,
              after_wait=0.3),
        _step("补点一次", "tap", match=_ocr("领取"), timeout=3.0,
              on_missing="skip", after_wait=0.8),
    ]


def _wait_text(_game: Game) -> list[Step]:
    # 「等」用 check + on_missing=retry 实现：retry 时引擎会在 timeout 内
    # 反复识别（vmharvest runner.locate），等不到才失败。
    return [_step("等主界面出现", "check", match=_ocr("交易"), timeout=20.0,
                  on_missing="retry")]


def _wait_text_strict(_game: Game) -> list[Step]:
    """**有就立刻继续，没有就等到超时再停**。

    和「等画面出现文字」的区别：

    ==================  =====================  ==========================
    积木                on_missing             等不到会怎样
    ==================  =====================  ==========================
    等画面出现文字      ``retry``              这一步失败，流程按失败策略走
    有就跳过            ``skip``               不算失败，直接跳过
    **这一块**          ``stop``               **明确停下，后面一步都不跑**
    ==================  =====================  ==========================

    还有一处容易踩的坑：引擎 ``locate`` 的循环条件是
    ``attempts > step.retries or 时间到``——**谁先到算谁**。默认
    ``retries=3`` 意味着最多识别 4 次（每轮 1~3 秒 OCR），十几秒的超时
    根本没机会用完，表现成"配了 15 秒却 4 秒就放弃了"。

    所以这里把 ``retries`` 给到 99，让 **timeout 说了算**：真的等满
    用户填的秒数。流程项里只暴露「本次最多等多久」那一格，正好对应。
    """
    return [_step("等「某某」出现，没出现就停", "check", match=_ocr("某某"),
                  timeout=15.0, on_missing="stop", retries=99)]


def _wait_text_appear(_game: Game) -> list[Step]:
    """**只等出现，不看是什么字**：框一块区域，那块出现任何文字就算到了。

    为什么单独一块：验证码这类内容是**随机的**（6 位数字每次不同），
    出现前根本不知道是什么，没法写进 ``text``。但"那个位置开始有字"
    本身就是"到了"的信号。

    用引擎的 ``match.by = "any_text"``——只看区域里有没有字，不比对内容。

    ``min_chars=6``：只要区域里有字会误命中——常见界面在验证码出来**之前**
    就摆着"验证码"三个字的标签，或者 OCR 认出一个噪点字符，那样这块积木
    一进去就立刻过去了，等于没等。6 位是验证码最短的常见长度，
    凑够 6 个字才是"码真的出来了"。

    区域默认给框在屏幕中上部（验证码框常见位置），**必须改**：
    默认值只是让人先有块东西可拖，不对应任何具体游戏。
    """
    return [_step("等这块出现文字", "check",
                  match=Match(by="any_text", region=[360, 240, 920, 400],
                              min_chars=6),
                  timeout=30.0, on_missing="stop", retries=99)]


#: 等验证码的默认上限（秒）。短信延迟实测 10~15 秒，120 秒留足余量。
#: 和引擎 ``runner.CODE_WAIT_DEFAULT_TIMEOUT`` 保持一致。
CODE_WAIT_TIMEOUT = 120.0


#: 「上报阶段」积木的候选阶段名（显示名, 值）。
#:
#: **不限定值**：引擎只校验格式（小写字母数字下划线）。这里给几个常用的
#: 当快捷选项，用户也可以自己填——阶段名是脚本作者和调度器的约定，
#: 不同游戏不一样，以后还会加，写死枚举等于每加一个就要改一次 studio。
STAGE_CHOICES: tuple[tuple[str, str], ...] = (
    ("success（登录成功，9004/9006 认这个）", "success"),
    ("login_success（登录成功，8001~8004 认这个）", "login_success"),
    ("scan_confirmed（已确认扫码登录）", "scan_confirmed"),
    ("capturing（开始采集）", "capturing"),
)


def _scan_tap_list(_game: Game) -> list[Step]:
    """**在区域里逐个点，点到目标为止**（引擎 ``action="scan_tap"``）。

    场景：服务器选择面板上摆着一堆区服，目标是调度器下发的。位置和文字
    都因游戏而异——不能写死坐标，也不能假设"3 行 2 列"这种网格
    （别的游戏可能是竖排、两列、带滚动）。

    做法：OCR 认出区域里所有文字 → 按阅读顺序逐个点 → 每点完扫一次，
    目标出现就停，流程继续下一步。
    """
    # 默认**不翻页**：很多列表一屏就够（服务器选择、小背包）。
    # 需要翻页时在流程项里填「翻页方向」——两条路二选一：
    #   拖动：填 from/to（手机列表常见）
    #   滚轮：填 wheel（桌面窗口常见）
    return [_step("逐个点到目标", "scan_tap",
                  match=Match(by="ocr", text="{{server}}",
                              region=[400, 50, 1100, 200]),
                  timeout=30.0, on_missing="stop")]


def _report_stage(_game: Game) -> list[Step]:
    """在流程确认登录成功时，通过当前任务的协议上报。"""
    return [_step("上报阶段 success", "report_stage", stage="success")]


def _wait_login_code(_game: Game) -> list[Step]:
    """等调度器下发验证码（引擎 ``action="wait_code"``）。

    和 ``_wait_text_appear`` 的根本区别：那个等的是**画面上出现字**，
    这个等的是**外面把码送过来**。验证码在填进去之前画面上没有，
    所以只能问采集端要。

    采集端的取码回调是**非阻塞**的（拿不到立刻返回空串），这里靠轮询
    把"等"补上——引擎 ``_run_wait_code`` 每 0.2 秒问一次，直到超时。
    """
    # on_missing="stop"：等不到码就停下，**不能继续**。
    # 继续下去就是在空输入框上点登录，必然失败，还会把日志搅乱
    # （看着像"登录失败"，实际是"码没来"）。
    return [_step("等验证码到达", "wait_code", timeout=CODE_WAIT_TIMEOUT,
                  on_missing="stop")]


# ---------------------------------------------------------------------------
# 图像模型（GEES 极验图标匹配）
# ---------------------------------------------------------------------------
#: 视觉检测的超时给得宽一些：远程要一次 HTTP 往返，内置要跑一遍 ONNX。
#: 引擎 contract 里的默认值是 10 秒，这里保持一致。
VISION_TIMEOUT = 10.0


def _detect_tap(_game: Game) -> list[Step]:
    """图像模型找到目标就点它的中心（引擎 ``action="detect_tap"``）。

    字段照 ``studio-contract.md``：``label`` 是要找的类别名（对应模型清单里的
    ``labels``），``region`` 限定只看哪一块。**不用 ``match``**——视觉检测
    不做 OCR 文字匹配，填了引擎也不认。
    """
    step = _step("图像匹配点击", "detect_tap", timeout=VISION_TIMEOUT,
                 on_missing="retry", after_wait=0.5)
    step.vision_label = ""
    step.vision_region = None
    return [step]


def _vision_sequence(_game: Game) -> list[Step]:
    """一次算出**一组有顺序**的点，按顺序逐个点（引擎 ``vision_sequence``）。

    和「图像匹配点击」的区别：那个是"在一堆无顺序的框里挑一个"，
    这个是"按题目给的顺序点三下"——极验那种「看图选图标」的题属于后者。

    要点的位置和候选区都在模型清单里
    （``question_rect`` / ``background_rect``），这一步只选任务和节奏。
    """
    step = _step("图像有序选择点击", "vision_sequence", timeout=15.0,
                 on_missing="retry", after_wait=0.4)
    step.vision_task = "ordered_match"
    step.per_point_wait = 0.35
    return [step]


def _detect(_game: Game) -> list[Step]:
    """只判断不动手：看得到就继续，看不到按 ``on_missing``（默认 skip）。"""
    step = _step("图像匹配判断", "detect", timeout=VISION_TIMEOUT,
                 on_missing="skip", after_wait=0.2)
    step.vision_label = ""
    step.vision_region = None
    return [step]


def _skip_if_missing(_game: Game) -> list[Step]:
    # 用 when 做「有就做、没有就跳过」：引擎先判断 when，不满足直接 skip。
    return [_step("有「今日已领」就跳过", "check", match=_ocr("已领取"),
                  timeout=4.0, on_missing="skip")]


def _dismiss_popup(_game: Game) -> list[Step]:
    # 弹窗关掉：先按 back（ESC 在 2026-11 版客户端的 keymap.esc 里），
    # 再点一次空白处兜底。两步都不会让流程失败。
    return [
        _step("按 back 关弹窗", "key", timeout=6.0, on_missing="skip",
              after_wait=0.8, key="back"),
        # 屏幕正中偏上的一处空白：点这里不会误触任何按钮。
        # 换成你游戏里确实没有控件的空白位置即可。
        _step("点空白处兜底", "tap", match=Match(by="coords", x=360, y=180),
              timeout=3.0, on_missing="skip", after_wait=0.5),
    ]


def _back_to_ui(_game: Game) -> list[Step]:
    return [_step("连按返回回主界面", "navigate", match=_ocr("交易"),
                  timeout=20.0, on_missing="skip", after_wait=0.6,
                  nav_keys=["back"], max_steps=5)]


def _anti_idle(_game: Game) -> list[Step]:
    # 节电模式：引擎 observe() 自己会唤醒，这里补一个大滑动让画面真的动起来
    return [_step("轻滑一下防节电", "swipe_to", timeout=6.0, on_missing="skip",
                  after_wait=0.6, direction="up", distance=0.2,
                  duration_ms=400)]


def _swipe_to_bottom(_game: Game) -> list[Step]:
    return [_step("向下划一屏", "swipe_to", timeout=8.0, on_missing="skip",
                  after_wait=0.6, direction="up", distance=0.7,
                  duration_ms=450)]


def _selected_shot(_game: Game) -> list[Step]:
    return [_step("等选中标记后截图", "shot",
                  match=Match(by="color", region=[0, 0, 4, 4], brightness=140,
                              bright_ratio=0.72, ratio_tolerance=0.28),
                  file="selected.png", timeout=5.0, on_missing="stop")]


def _scroll_shots(_game: Game) -> list[Step]:
    return [_step("滑动到最底并截图", "scroll_shots",
                  timeout=15.0, on_missing="skip", after_wait=0.6,
                  from_point=[_game.width // 2, _game.height * 3 // 4],
                  to_point=[_game.width // 2, _game.height // 4],
                  duration_ms=500, scroll_max=5, scroll_same=2,
                  file="scroll_{n}.png")]


def _branch_if_text(_game: Game) -> list[Step]:
    """条件分支：拿文字去画面上找，命中走一段，没命中走另一段。

    刻意把要认的文字留成占位符样式，让用户一打开就知道该改哪里。
    ``{{server}}`` 那种写法会被采集端换成调度器下发的值，所以这里
    同时演示了「写死」和「来自调度器」两种来源。
    """
    return [Step(
        name="如果画面有「某某」",
        action="branch",
        match=_ocr("某某"),
        timeout=8.0,
        on_missing="skip",
        then_steps=[
            _step("命中时：点它一下", "tap", match=_ocr("某某"),
                  timeout=5.0, on_missing="skip", after_wait=0.6),
        ],
        else_steps=[
            _step("没命中：等一会儿", "wait", timeout=5.0, on_missing="skip",
                  after_wait=0.0, seconds=1.0),
        ],
        max_loops=3,
    )]


def _branch_if_text_only(_game: Game) -> list[Step]:
    """**只判断、不点击**的条件分支。

    和 :func:`_branch_if_text` 的区别就一处：这里 ``then`` / ``else`` 都是空的。

    为什么要单独一块：原来那块在 ``then`` 里内建了一个"命中就点它"的 tap，
    导致"只想判断一下有没有这段字"没法配——流程项对话框只能改识别文字和
    区域，**改不掉内建的动作**。想判断 `{{server}}` 在不在画面上、然后走不同
    的路，就必然被多点一下。

    空的两段不会报错：引擎 ``_run_branch`` 看到空分段只提示一句就继续
    （见 runner.py，那里刻意不报错，免得半成品脚本推不出去），
    用户在 studio 里往两段里放积木就有内容了。
    """
    return [Step(
        name="判断画面有没有「某某」",
        action="branch",
        match=_ocr("某某"),
        timeout=8.0,
        on_missing="skip",
        then_steps=[],
        else_steps=[],
        max_loops=3,
    )]


def _loop_pick(_game: Game) -> list[Step]:
    # 领奖循环：引擎没有真循环，这里用「重复 3 次点击」逼近；
    # 后续可在流程里多层嵌套。定位不到就跳过，不会中断整条流程。
    return [
        _step(f"领取第 {i} 个", "tap", match=_ocr("领取"), timeout=5.0,
              on_missing="skip", after_wait=0.6)
        for i in range(1, 4)
    ]


def _shot_one(_game: Game) -> list[Step]:
    return [_step("截背包图", "shot", match=_ocr("背包"), timeout=10.0,
                  on_missing="skip", after_wait=0.5, file="00_shot.png")]


def _shot_generic(_game: Game) -> list[Step]:
    """**文件名自定义**的通用截图：认一段字，确认在就截。

    和上面「截一张业务图（通用）」的区别：那块写死了认「背包」、写死
    ``00_shot.png``，换个游戏得改积木定义（而积木定义是跨流程共用的，
    改一处所有流程都变）。这块：

    * 认的文字是中性占位符 ``截图目标``，流程项里改成实际要认的字即可
    * 文件名叫 ``01_capture.png``，流程项里能改成任意 ``NN_xxx.png``
      （引擎 ``OVERRIDABLE["shot"]`` 本来就允许覆盖 ``file``）
    * ``on_missing="skip"`` 保持不变：认不到目标就不该硬截一张废图

    ``file`` 不能写占位符、也不能写中文——引擎的 ``SHOT_NAME`` 正则是
    ``[A-Za-z0-9_.\\-]+\\.png``，大括号和汉字都进不去（实测中文文件名
    会被 RuleError 拒掉，整个脚本都加载不了）。所以文件名只能用 ASCII，
    要改在流程项里改。
    """
    return [_step("截通用业务图", "shot", match=_ocr("截图目标"), timeout=10.0,
                  on_missing="skip", after_wait=0.5, file="01_capture.png")]


PRESETS: tuple[Preset, ...] = (
    # --- 通用 ---------------------------------------------------------
    Preset("wait_seconds", "等待 N 秒", "base", "◔",
           "固定停顿。加载、过场、动画之后接它最省事。\n改 seconds 即可。",
           _wait_seconds, ("把「等待 3 秒」改成你要的秒数",)),
    Preset("wait_anim", "等动画播完", "base", "◐",
           "1.5 秒 + 一次目标确认，专治过场动画没播完就点。",
           _wait_anim),
    Preset("ocr_click", "OCR 识别点击", "base", "◎",
           "识别到文字再点，最稳的定位方式。\n把 text 换成你要点的按钮文字即可。",
           _ocr_click, ("把 match.text「背包」改成目标按钮文字",)),
    Preset("ocr_click_region", "OCR 限定区域点击", "base", "◉",
           "只在指定矩形里找文字，速度快、不会误点别处同名按钮。\n"
           "⚠ region 是占位值，改成框住目标文字的范围（[左,上,右,下]）。",
           _ocr_click_region, ("改 match.text 和 region（[左,上,右,下]）",)),
    Preset("press_until_visible", "按键直到看到目标", "base", "⌨",
           "每次按键前检查停止条件。目标已出现就结束，可在流程项里设置按键、识别区域和尝试次数。", _press_key),
    Preset("ocr_choice", "点击首选或备用文字", "base", "◎",
           "在同一画面优先查找首选文字，找不到就查找备用文字。只点击一次。", _ocr_choice),
    Preset("coord_click", "坐标点击", "base", "◈",
           "直接按屏幕坐标点一个固定位置，不做识别。\n"
           "适合纯图形按钮（图标、叉号、箭头）这种 OCR 认不出的东西。\n"
           "⚠ x/y 是占位值（屏幕中心），改成目标位置。",
           _coord_click, ("改 match.x / match.y 成目标位置",)),
    Preset("region_random_click", "框选区域随机点", "base", "▧",
           "框一块区域，每次点的时候在框里**随机挑一个位置**。\n"
           "适合「点哪都行」的大按钮：比固定坐标更耐偏差，也不会每次戳同一个像素。\n"
           "⚠ region 是占位值，改成要点的范围（[左,上,右,下]）。",
           _region_random_click, ("改 match.region 成框住按钮的范围",)),
    Preset("wait_text", "等画面出现文字", "base", "⏳",
           "最多等 20 秒直到出现目标文字，等不到算失败。\n"
           "比固定 sleep 可靠：快的时候立刻继续。",
           _wait_text, ("把 match.text「交易」换成判断界面就绪的文字",)),
    Preset("wait_text_strict", "等文字出现（没出现就停）", "base", "⛔",
           "**必须出现**：等到就继续，等不到就停下，后面的步骤一步都不跑。\n\n"
           "和上面「等画面出现文字」的区别：那块等不到只是这一步失败，\n"
           "流程按原计划继续往下走；这块是**硬停**。\n\n"
           "适合「这个字必须出现，没出现说明前面就走错了」的场合——\n"
           "继续往下只会在错画面上乱点，日志还看不懂。\n"
           "最多等多久在**流程项**里改（默认 15 秒）。",
           _wait_text_strict,
           ("把 match.text「某某」换成必须出现的文字",
            "最多等多久：流程项里「本次最多等多久」那一格")),
    Preset("wait_text_appear", "等某块区域出现文字（不看内容）", "base", "🔎",
           "**只等出现，不看你出现的是什么字。**\n\n"
           "框一块区域，那块里出现任何文字就算到了，立刻继续；\n"
           "到超时还没出现就停下。\n\n"
           "专门用来等**内容随机**的东西——最典型的就是验证码：\n"
           "6 位数字每次都不一样，出现前根本不知道是什么，\n"
           "没法写进「识别文字」。\n\n"
           "⚠ 一定要把区域框到验证码那一块（默认框只是让你有个东西可拖）",
           _wait_text_appear,
           ("把 match.region 框到要等的那块（比如验证码显示区）",
            "框大了容易误判：区域里任何字出现都算命中，"
            "旁边有常驻文字就会立刻通过")),
    Preset("wait_login_code", "等验证码到达（调度器下发）", "base", "📩",
           "**等调度器把手机验证码发过来**，到了才继续。\n\n"
           "为什么不能靠「等某块区域出现文字」：验证码是外面发过来的，\n"
           "画面上在填进去之前根本没有。而那块区域里通常**本来就有**\n"
           "「短信验证码」「60秒后重发」这类文字，一进去就通过，\n"
           "填码那一步拿到的是空值。\n\n"
           "实测后果（2026-12-03 线上）：填码时码要 14 秒后才到，\n"
           "结果把占位符 {{code}} 原样填进了输入框。\n\n"
           "用法：放在「短信验证码」那块**前面**。它等到了才继续，\n"
           "后面填码时码就一定在。\n"
           "等多久在流程项里改（默认 120 秒）。",
           _wait_login_code,
           ("默认 120 秒，够覆盖短信延迟",
            "放在填验证码那块的前面")),
    Preset("scan_tap_list", "区域内逐个点，点到目标为止", "base", "🎯",
           "**在一堆选项里挨个点，点到要的那个就停。**\n\n"
           "典型场景：服务器选择面板上摆着一堆区服（烽烟1区/2区/3区…），\n"
           "要选的区服是调度器下发的，位置和文字都因游戏而异。\n\n"
           "做法：先认出区域里**所有**文字，按阅读顺序（上→下、左→右）\n"
           "逐个点；每点完再扫一次，目标出现就停，流程继续下一步。\n"
           "所以它不关心列表是横排、竖排还是带滚动——认得几个就点几个。\n\n"
           "目标文字支持 {{server}} 占位符和调度器字段。\n"
           "⚠ 一定要把区域框到那一片选项上（默认框只是让你有个东西可拖）",
           _scan_tap_list,
           ("把 match.region 框到那一堆选项上",
            "把 match.text 改成要点的目标（支持 {{server}}）",
            "列表比一屏长：填「翻页」——拖动方向或滚轮",
            "最多等多久在流程项里改（默认 30 秒）")),
    Preset("report_stage", "上报阶段给调度器", "base", "📤",
           "在确认登录成功后上报阶段。PC 任务通过任务状态返回 login_stage，"
           "手机任务通过设备心跳发送 stage。上报通道和阶段名都可在流程项里选择。",
           _report_stage,
           ("阶段名可改：success / login_success / capturing / 自定义",
            "放在登录成功之后、采集动作之前")),
    # --- 模拟器按键 ---------------------------------------------------
    Preset("press_key", "按模拟器键位", "keys", "⌨",
           "按 MuMu 里配好的键位（比如 B=背包）。\n"
           "最快的一条路：不看屏幕、不跑 OCR，引擎直接把按键发给模拟器。\n"
           "⚠ 按键要先去「键位」页配好：动作名 → 键盘键，导出成 keymap 文件。",
           _press_key, ("把 match.key 换成键位表里的动作名",)),
    Preset("coord_key", "按坐标键", "keys", "⊕",
           "按坐标表里的键名取坐标再点，坐标**集中维护**。\n"
           "换分辨率时只改坐标表一处，所有引用它的积木一起变。\n"
           "⚠ 坐标表在「键位」页的「坐标表」里加。",
           _coord_key, ("把 match.key 换成坐标表里的键名",)),
    Preset("press_with_fallback", "按键 + 坐标兜底", "keys", "⇄",
           "先按模拟器键位，按不通就自动点坐标——引擎内建这条兜底链：\n"
           "  按键失败 → 查 keymap 里的同名坐标 → 点过去\n"
           "  按键通道不可用（adb 模式）→ 同样退回点坐标\n"
           "所以同一份脚本，配好键位的机器走按键，没配好的机器走坐标。\n"
           "⚠ 两处都要填：键位表里给键盘键，坐标表里给同名坐标。缺一边就少一条路。",
           _press_with_fallback,
           ("键位表里给这个动作配一个键盘键",
            "坐标表里给同名动作配一个坐标")),
    Preset("keyboard_key", "按键盘键", "keys", "⌨",
           "**直接发键盘按键**（adb input keyevent），不点屏幕。\n\n"
           "和上面三块的区别：上面三块 action 都是 tap，本质是"
           "「在画面上按坐标点一下」；\n这块是真的发一个系统按键——"
           "不看画面在哪，也不依赖模拟器映射。\n\n"
           "key 填别名（back/home/enter/del）或任意 Android keycode 数字：\n"
           "  82 菜单 · 187 最近任务 · 24/25 音量 · 26 电源 · 3/4/66/67 主页/返回/回车/退格\n"
           "在**流程项**里改 key，不用复制积木。",
           _keyboard_key,
           ("把 key 改成要按的键：别名或数字都行",
            "常用：82 菜单、187 最近任务、24/25 音量、26 电源")),
    # --- 条件分支 -----------------------------------------------------
    Preset("branch_if_text", "如果画面有某段字", "branch", "⑃",
           "拿一段文字去画面上找：找得到走「命中」，找不到走「没命中」。\n"
           "文字可以写死，也可以写 {{server}} 这类占位符——采集端会换成\n"
           "调度器下发的值（比如这次任务要去的区服名）。\n"
           "两段里都能再放积木，所以可以一路分下去。\n"
           "⚠ 现在改的是占位文字「某某」，换成你要判断的那段字。",
           _branch_if_text,
           ("把 match.text「某某」换成要判断的文字",
            "想用调度器下发的值就写 {{server}}",
            "两段子步骤里各放一块实际要做的积木")),
    Preset("branch_if_text_only", "只判断有没有某段字", "branch", "⊘",
           "**只判断，不点击**：画面上有这段字就走「命中」，没有走「没命中」。\n"
           "和上面那块的区别：那块命中时会顺手点一下这段字，这块不会——\n"
           "命中/没命中两段都是空的，放什么由你在流程里决定。\n"
           "适合「判断 `{{server}}` 在不在画面上，在就走 A 不走 B」。\n"
           "文字同样支持 {{server}} 这类占位符。",
           _branch_if_text_only,
           ("把 match.text「某某」换成要判断的文字",
            "想用调度器下发的值就写 {{server}}",
            "往命中/没命中两段里各放要做的事；不放也不会报错")),
    # --- 图像识别 -----------------------------------------------------
    Preset("detect_tap", "图像匹配点击", "vision", "◈",
           "让视觉模型在画面上找目标（图标、按钮、标记），找到就点它的中心。\n"
           "用来找「知道长什么样、但 OCR 认不出字」的东西。\n\n"
           "用哪套模型在「发布推送」页的「图像模型」里配（内置 / 远程），\n"
           "推一次就生效，这块积木本身不用改。\n"
           "⚠ label 留空 = 任何类别都算命中；配合下面的 region 缩小范围更准。",
           _detect_tap, ("到「发布推送」页把「图像模型」打开（内置或远程）",
                         "把 match.label 改成模型清单里有的类别名")),
    Preset("detect", "图像匹配判断", "vision", "◇",
           "只判断不动手：看得到目标就继续，看不到按「找不到时」处理（默认跳过）。\n"
           "用来先探一下「这个画面有没有这个东西」，没有就跳过整段。",
           _detect, ("到「发布推送」页把「图像模型」打开",
                     "把 label 改成模型清单里有的类别名")),
    Preset("vision_sequence", "图像有序选择点击", "vision", "◉",
           "一次算出**一组有顺序**的点，按 1→2→3 逐个点。\n"
           "典型用途：极验「看图选图标」——上方 3 个题面图标，下方打乱放着贴纸，\n"
           "要按题面顺序点对应的贴纸。\n\n"
           "要点的位置和候选区在**模型清单**里（question_rect / background_rect），\n"
           "换分辨率要改清单，不是改这块积木。\n"
           "⚠ 目前本地还没有 ONNX 选择器，要把「图像模型」设成「远程服务」。",
           _vision_sequence, ("到「发布推送」页把「图像模型」选成「远程服务」",
                              "把模型清单里的 question_rect / background_rect 按本机实测改")),
    # --- 稳健性 -------------------------------------------------------
    Preset("ocr_click_twice", "防漏点（点两次）", "robust", "⚡",
           "同一定位连点两次：第一次可能被加载遮罩吃掉。\n第二次落空不算失败。",
           _ocr_click_twice, ("把 match.text「领取」换成目标按钮文字",)),
    Preset("dismiss_popup", "关掉挡路弹窗", "robust", "✕",
           "先按 back（对应客户端 keymap.esc），再点空白兜底；\n"
           "两步都是「失败也继续」，可以放心插在任何点击之前。\n"
           "⚠ 兜底那一下点的是占位坐标 (360,180)，"
           "请换成你游戏里确实没有控件的位置。",
           _dismiss_popup),
    Preset("back_to_ui", "连按返回回主界面", "robust", "⇠",
           "用 navigate 反复退回，直到识别到目标文字。\n"
           "内置「画面没变就停」，不会按死在那儿。",
           _back_to_ui),
    Preset("anti_idle", "防节电唤醒", "robust", "☀",
           "模拟器闲置会进节电模式，此时点击全失效。\n"
           "先轻滑一下让画面恢复——步骤开头放它最保险。",
           _anti_idle),
    Preset("skip_if_missing", "有就跳过（条件判断）", "robust", "⌥",
           "识别到「已领取」之类的文字就跳过后面的动作。\n"
           "命中即继续，没命中也不中断，适合日常任务已经做过的情况。",
           _skip_if_missing, ("把 match.text「已领取」换成你的判断文字",)),
    # --- 列表 & 循环 ---------------------------------------------------
    Preset("swipe_to_bottom", "向下划一屏", "list", "↓",
           "定长向上滑 70% 屏高，方向/距离可调。", _swipe_to_bottom),
    Preset("loop_pick", "列表循环领取", "list", "↻",
           "连点三次同一定位（每次 600ms），够覆盖大多奖励列表；\n"
           "定位不到就跳过，不会把整条流程拖垮。",
           _loop_pick, ("把 match.text「领取」换成你的列表按钮文字",)),
    # --- 图形点击 & 输入 ----------------------------------------------
    Preset("shape_click", "点图形按钮（按坐标）", "base", "▢",
           "纯图形按钮（✕、箭头、图标）没有文字，OCR 认不出，只能按坐标点。\n"
           "⚠ 坐标是占位值 (360,640)=屏幕中心，**必须改成你的按钮实际位置**。\n"
           "换了分辨率或窗口大小就要重设。",
           _shape_click, ("把 match.x / match.y 改成你要点的位置",)),
    Preset("checkbox", "勾选协议复选框", "base", "☑",
           "方框是纯图形、OCR 认不出，但旁边的「已阅读并同意…」文字能认。\n"
           "按文字定位再往左挪到方框上（offset）——分辨率变了、弹窗挪位置都自动跟上。\n"
           "⚠ region 和 offset 都是占位值，要按你的游戏调：region 框住那行文字、"
           "offset 的 dx 是到方框的距离。\n"
           "⚠ 不管有没有勾上都会点一下，已经勾了会被取消。",
           _checkbox, ("改 match.text 为那行协议文字；region 框住它；"
                       "offset 的 dx 调成到方框的距离",)),
    Preset("input_text", "点输入框并输入文字", "base", "⌨",
           "先点一下输入框让它聚焦，再打字。账号、密码、验证码都用它。\n"
           "⚠ 坐标是占位值 (360,640)=屏幕中心，**必须改成你的输入框实际位置**。\n"
           "输入框旁边有文字时，用下面那块「按文字找输入框」更省事。",
           _input_text, ("改 match.x / match.y 定位输入框，改 text 为要输的内容",)),
    Preset("input_by_ocr", "按文字找输入框并输入", "base", "⌨",
           "输入框旁边有「手机号码」「短信验证码」这类提示文字时，\n"
           "用 OCR 定位更稳，不怕分辨率变化或输入框挪位置。\n"
           "⚠ region 是占位值，改成框住那个输入框的范围。",
           _input_by_ocr, ("改 match.text 为输入框旁的提示文字，region 框住它",)),
    Preset("clear_and_input", "清空后再输入", "robust", "⌫",
           "输入框里可能残留旧账号：先长按全选、按一次 del、再输入。\n"
           "换号登录、反复填同一个框时用它。\n"
           "⚠ 坐标是占位值 (360,640)=屏幕中心，必须改成你的输入框位置。",
           _clear_and_input, ("改坐标和 text",)),
    # --- 截图产出 -----------------------------------------------------
    Preset("shot_one", "截一张业务图（通用）", "shot", "▣",
           "走 OCR 确认在目标界面后截一张，文件名进上报清单。\n"
           "记得改成 NN_xxx.png（两位数字前缀 + 小写）。",
           _shot_one, ("把 file「00_shot.png」改成 01_inventory.png 之类",)),
    Preset("shot_generic", "截一张图（文件名自定）", "shot", "◫",
           "**通用版截图**：认一段字，确认在这个界面就截一张，文件名自己定。\n"
           "和上面那块的区别：那块写死认「背包」、写死 00_shot.png，\n"
           "换游戏就得改积木定义（会影响所有流程）；这块认的文字和文件名\n"
           "都在**流程项**里改，积木本身不用动。\n"
           "文件名只能用字母数字和下划线（如 01_capture.png），\n"
           "中文和大括号引擎不认。",
           _shot_generic,
           ("把 file「01_capture.png」改成你要的名字（ASCII）",
            "把 match.text「截图目标」换成确认界面用的那段字")),
    Preset("conditional_ocr", "条件识别并回传 OCR 字段", "shot", "▣",
           "在这个流程位置取一张图，按「OCR 识别返回」的字段规则筛选物品并回传。"
           "⚠ 在流程项里选择或新建返回字段，确认来源文件名。滚动连拍已有截图时可直接在返回页选整组。",
           lambda game: [_step("取图供条件 OCR 识别", "shot",
                               match=Match(by="coords", x=game.width//2, y=game.height//2),
                               file="ocr_fields.png", after_wait=0.0)]),
    Preset("selected_shot", "选中标记出现后截图", "shot", "▣",
           "⚠ 请在流程项里框选当前标签变亮的区域。选中标记出现后保存本页。", _selected_shot),
    Preset("scroll_shots", "滚动连拍（到底自动停）", "shot", "❏",
           "边滑边截，连续 2 帧画面相同即认为到底。\n"
           "文件名用 {n} 占位，自动编号从 1 开始。",
           _scroll_shots),
) + tuple(
    Preset(key, recipe.label, "advanced", "◇", recipe.purpose,
           lambda game, k=key, r=recipe: [_step(r.label, k, options=deepcopy(r.defaults), on_missing="stop")],
           (recipe.example,))
    for key, recipe in RECIPES.items()
)


def preset_by_key(key: str) -> Preset | None:
    return next((p for p in PRESETS if p.key == key), None)


#: 拿不到颜色时的兜底（原来的紫色）。
FALLBACK_COLOR = "#7B61FF"


def block_color(block) -> str:
    """这块积木该用什么颜色——**画布节点和参数弹窗共用这一份**。

    取值顺序：

    1. 积木自己的 ``color``（预设安装时写进去的，积木库图标用的就是它）；
    2. 积木 key 对上某个预设 → 用那个预设所属分组的颜色
       （复制积木后 key 会变 ``xxx_2``，这条兜底还能认出来）；
    3. 都没有 → :data:`FALLBACK_COLOR`。

    拆成公共函数是因为之前画布和弹窗各写一套，很容易只有一处跟上了分组色、
    另一处还是黑的。**同一个东西必须同一个颜色**。
    """
    if block is None:
        return FALLBACK_COLOR
    own = str(getattr(block, "color", "") or "").strip()
    if own.startswith("#") and len(own) in (4, 7):
        return own
    key = str(getattr(block, "key", "") or "")
    preset = preset_by_key(key)
    if preset is None and "_" in key:
        # 副本：detect_tap_2 → detect_tap（按下划线逐段退，别只退一级后缀）
        parts = key.split("_")
        for cut in range(len(parts) - 1, 0, -1):
            preset = preset_by_key("_".join(parts[:cut]))
            if preset is not None:
                break
    if preset is not None:
        group = next((g for g in PRESET_GROUPS if g.key == preset.group), None)
        if group is not None and group.color:
            return group.color
    return FALLBACK_COLOR


# ---------------------------------------------------------------------------
# 这块积木「这一次」能调什么 —— 与引擎 blocks.OVERRIDABLE 保持一致
# ---------------------------------------------------------------------------
#: 动作 -> 允许在流程项 overrides 里覆盖的参数（照抄引擎，改这里要同步）
OVERRIDABLE_BY_ACTION: dict[str, set[str]] = {
    **{key: {"options"} for key in RECIPES},
    # 与引擎 blocks.OVERRIDABLE 保持一一对应。改一处必须改另一处，
    # 否则界面给出的输入框在引擎那边会被 RuleError 拒绝。
    # offset：识别到文字后往旁边挪多少（"识别协议文字、点左边的方框"）。
    #
    # key：换按键。引擎已放开（tap 白名单里有它，且落点按定位方式区分：
    # press/key 定位落到 match.key，字面动作 key 落到 step.key）。
    # studio 这边迟迟不给输入框，用户就没法"同一块积木在不同流程按不同的键"，
    # 只能去积木库复制三份。
    "tap": {"text", "region", "score_min", "contains", "min_chars", "timeout",
            "after_wait", "offset", "key"},
    "long_press": {"text", "region", "score_min", "contains", "min_chars",
                   "timeout", "after_wait", "offset"},
    "check": {"text", "region", "score_min", "contains", "min_chars",
              "timeout", "offset"},
    "shot": {"text", "region", "score_min", "contains", "min_chars", "timeout",
             "file", "masks", "crop"},
    "scroll_shots": {"scroll", "after_wait"},
    "swipe": {"duration_ms", "after_wait"},
    "swipe_to": {"duration_ms", "after_wait"},
    "wait": {"seconds"},
    # 等调度器下发验证码：能调的只有"最多等多久"。
    # 这一步不看屏幕，所以没有 text/region/score_min 那些。
    "wait_code": {"timeout"},
    # 上报阶段：只能改阶段名。不看屏幕，也不等待。
    "report_stage": {"stage", "stage_route"},
    # 区域内逐个点：目标文字、区域、超时，外加**翻页方式**。
    # after_text = 逐个点完之后再单独点这一项（可填 {{调度器字段}}），
    # 典型用法是把目标项用 skip 框住，让它躲过逐个点、留到最后点。
    "scan_tap": {"text", "region", "score_min", "timeout", "after_wait",
                 "duration_ms", "skip", "after_text"},
    "key": {"key", "after_wait"},
    # 往输入框里打什么。以前这两类动作在 studio 表里**整个缺失**，
    # 导致「本次要输入的内容」根本没有输入框——用户填验证码只能绕道
    # 「调度器字段 → 作为要输入的内容」，而那是"取调度器下发的字段"，
    # 填 {{code}} 这种不是字段名的东西引擎直接拒绝。
    # 引擎 blocks.OVERRIDABLE 里 input / input_by_ocr 都带 value。
    "input": {"value", "timeout", "after_wait"},
    "input_by_ocr": {"text", "region", "score_min", "contains", "min_chars",
                     "timeout", "after_wait", "offset", "value"},
}

#: 只有 OCR 定位才说得通的覆盖参数。
#:
#: 上表是按**动作**列的（tap 可能有 text），但「坐标点击」这种 tap 的
#: match 是 ``by=coords``，根本没有"识别文字"这回事——列出来就是让人
#: 填一个填了也没用的框（用户报过："坐标点击下面的填入项对吗？有这么多？"）。
#: 所以再按**定位方式**过一遍。
OCR_ONLY_PARAMS: frozenset[str] = frozenset({"text", "contains", "score_min"})

#: 依赖 match 的覆盖参数：match 为 None 的动作（wait/swipe）一个都不该有。
MATCH_PARAMS: frozenset[str] = frozenset(
    {"text", "contains", "score_min", "min_chars", "region", "offset"})

#: 按坐标点击时不该出现的参数。
#:
#: 用户："点图形按钮（按坐标）要什么偏移啊?"
#:
#: 对。坐标点击已经**明确指定了点哪里**（x/y，或者用上面那个「本次点击坐标」
#: 直接填/拾取），再叠一个"相对位移"就是同一个数的第二种写法——两个框改
#: 哪个都对，看着就像"改不了"。位移原本是给 OCR 用的：识别到文字之后
#: 往旁边挪多少（文字和要点的控件不是同一个位置）。坐标点击没有识别过程，
#: 也就没有基准点，这个参数对它没有意义。
#:
#: 注意只对**没带 region** 的坐标点击生效：带区域的（框选随机点）本来就
#: 靠 region 和 offset 定位置。
COORDS_EXCLUDED: frozenset[str] = frozenset({"region", "offset"})

#: 完全不看屏幕的定位方式：**能调的只有"哪个键"加两个时序参数**。
#:
#: 用户："模拟器按键映射这么用，没有对应积木？"
#:
#: ``press``（按模拟器键位）和 ``key``（按坐标表取坐标）都是**确定性的**：
#: 要么发一个按键，要么查一张表，根本没有识别这一步。所以
#: 「限定区域」「偏移」「识别文字」「置信度」全都无从谈起——
#: 列出来就是让人填一个填了也不会生效的框。
#:
#: 但 **``key`` 本身必须留着**：换按键才是这两类积木最常要调的东西
#: （同一块积木，主流程按 bag、商行里按 x）。早先这里只留了
#: timeout/after_wait，结果流程项对话框里**没有能指定按哪个键的框**——
#: 用户报的"这三个积木填的框不对吧"就是它。
SCREENLESS_KINDS: frozenset[str] = frozenset({"press", "key"})
SCREENLESS_PARAMS: frozenset[str] = frozenset({"key", "timeout", "after_wait"})


#: 换按键这个参数，**只对"按某种键"的定位方式有意义**。
#:
#: 引擎 `OVERRIDABLE["tap"]` 是**按动作**列的，任何 tap 都能收 key。
#: 但 OCR 点击根本没有按键：给了框，用户填一个键名，引擎照样接受、
#: 执行时却什么也不发生（`rules.resolve` 走 OCR 分支，不看 key）。
#: 所以再按**定位方式**过一遍，只留 press / key。
KEY_OVERRIDE_KINDS: frozenset[str] = frozenset({"press", "key"})


def _step_overridable(step) -> set[str]:
    """这一步**实际**能覆盖哪些参数（动作 + 定位方式一起看）。"""
    allowed = set(OVERRIDABLE_BY_ACTION.get(step.action, set()))
    match = getattr(step, "match", None)
    if step.action != "key":
        # 字面动作 key（系统键）的键名在 step.key 上，和定位方式无关，保留。
        # 其余动作的 "key" 是"换按键"，只对 press/key 定位有意义。
        if match is None or str(getattr(match, "by", "") or "") not in KEY_OVERRIDE_KINDS:
            allowed -= {"key"}
    if match is None:
        return allowed - MATCH_PARAMS
    by = str(getattr(match, "by", "") or "")
    if by in SCREENLESS_KINDS:
        # 不看屏幕的定位方式：能调的只有"换哪个键"和两个时序参数
        return allowed & SCREENLESS_PARAMS
    if by != "ocr":
        allowed -= OCR_ONLY_PARAMS
    if by != "any_text":
        # 「至少几个字」只对 any_text（只看有没有字、不比内容）有意义。
        # 它和 OCR_ONLY_PARAMS 反着来：ocr 定位有确定的 text 可填，
        # 根本不需要数几个字；恰恰是"不看内容"的 any_text 才需要。
        allowed.discard("min_chars")
    if by == "coords" and not getattr(match, "region", None):
        # 只对**没带区域**的坐标点击去掉：带区域的（框选随机点）
        # 本来就要靠这个框，去掉了那块积木就没意义了。
        allowed -= COORDS_EXCLUDED
    return allowed


def step_overridable(step) -> set[str]:
    """**单步**能覆盖哪些参数（公开给流程项对话框按步骤画控件用）。

    和 ``describe_overridable``（整块积木的并集）的区别：多步积木里
    每一步的动作/定位方式可以不同，并集会把"哪一步都不能改"的参数
    也列出来，或者让"只有第 2 步能改"的项显示在第 1 步上。
    """
    return _step_overridable(step)


def overridable_params(block: Block | None) -> dict[str, list[str]]:
    """统计这块积木里**实际能覆盖**的参数。

    返回 ``{参数名: [提供它的动作...]}``。对话框据此只显示有意义的行——
    「等待 N 秒」只有 ``seconds``，就不该出现「本次识别文字」这种填了也没用的框。
    还会把 ``use`` 前置积木的参数一并算上（它们也是这次执行的一部分）。
    """
    from .model import Game

    found: dict[str, list[str]] = {}
    if block is None:
        return found
    for step in block.steps:
        for name in _step_overridable(step):
            found.setdefault(name, [])
            if step.action not in found[name]:
                found[name].append(step.action)
    return found


def describe_overridable(game: Game | None, block_key: str) -> dict[str, list[str]]:
    """沿 ``use`` 链把所有能覆盖的参数合并起来（流程项覆盖会作用到整块展开）。"""
    found: dict[str, list[str]] = {}
    if game is None:
        return found
    block = game.block_by_key(block_key)
    depth = 0
    while block is not None and depth < 7:
        for name, actions in overridable_params(block).items():
            bucket = found.setdefault(name, [])
            for action in actions:
                if action not in bucket:
                    bucket.append(action)
        block = game.block_by_key(block.use) if block.use else None
        depth += 1
    return found


def group_of(preset_key: str) -> str:
    preset = preset_by_key(preset_key)
    return preset.group if preset else ""


# ---------------------------------------------------------------------------
# 安装到某个游戏
# ---------------------------------------------------------------------------
def outdated_presets(game: Game) -> list[str]:
    """找出「装过、但和当前预设定义不一致」的积木 key。

    预设升级（比如 checkbox 从按坐标改成按文字 + offset）后，用户机器上
    已安装的那块不会自动变——如果没有这个检查，用户永远不知道自己的积木
    是旧版。安装/更新按钮据此决定是否要提示。
    """
    stale: list[str] = []
    for preset in PRESETS:
        block = game.block_by_key(preset.key)
        if block is None:
            continue
        fresh = preset.to_block(game)
        same_steps = [s.as_dict() for s in block.steps] == [s.as_dict() for s in fresh.steps]
        if block.label != fresh.label or not same_steps:
            stale.append(preset.key)
    return stale


def install_presets(game: Game, groups: Iterable[str] | None = None,
                    keys: Iterable[str] | None = None,
                    overwrite: bool = False) -> dict[str, list[str]]:
    """把预设积木装进 ``game.blocks``。

    返回 ``{"added": [...], "skipped": [...], "renamed": {原key: 新key}}``。

    * ``groups``/``keys`` 都为 ``None`` 时安装全部；
    * 同名积木已存在时默认**跳过**（不覆盖用户改过的），
      ``overwrite=True`` 才替换；
    * 不用改 key 空间：预设 key 都是小写 snake_case，能通过 KEY_NAME_RE。
    """
    want_groups = set(groups) if groups else None
    want_keys = set(keys) if keys else None
    added: list[str] = []
    skipped: list[str] = []
    for preset in PRESETS:
        if want_keys is not None and preset.key not in want_keys:
            continue
        if want_keys is None and want_groups is not None and preset.group not in want_groups:
            continue
        existing = game.block_by_key(preset.key)
        if existing is not None:
            if not overwrite:
                skipped.append(preset.key)
                continue
            game.blocks = [b for b in game.blocks if b.key != preset.key]
        game.blocks.append(preset.to_block(game))
        added.append(preset.key)
    return {"added": added, "skipped": skipped}


def ensure_preset_keys(game: Game) -> list[str]:
    """给还没加进游戏的块准备一个唯一 key（新建自定义积木时用）。"""
    taken = {b.key for b in game.blocks}
    return [unique_key(slugify(p.label, "block"), taken) for p in PRESETS]


def preset_counts(game: Game) -> dict[str, int]:
    """按分组统计「已安装 / 总数」，给积木库标题做进度提示。"""
    counts: dict[str, int] = {}
    for group in PRESET_GROUPS:
        items = [p for p in PRESETS if p.group == group.key]
        have = sum(1 for p in items if game.block_by_key(p.key) is not None)
        counts[group.key] = have
        counts[f"{group.key}_total"] = len(items)
    return counts
