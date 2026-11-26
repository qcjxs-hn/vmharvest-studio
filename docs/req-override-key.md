# 需求：流程项按覆盖换按键（`overrides.key`）

> 提出方：vmharvest-studio（配置端）
> 接收方：vmharvest 引擎（`vmharvest/`）
> 状态：**引擎待实现**（studio 侧已完成导出与反向导入，等引擎放开白名单）

---

## 1. 要解决的问题

「按模拟器键位」（`{"by": "press", "key": "bag"}`）和「按坐标键」
（`{"by": "key", "key": "main_back"}`）是目前最快的两种定位方式：
不看屏幕、不跑 OCR，引擎直接把按键发出去，或者从 `keymap` 里查一个坐标。

问题出在**复用**上：同一个动作，在不同流程里往往要按不同的键。

举个真实场景：

```json
// 积木：打开背包
"open_bag": {
  "steps": [{"name": "按 bag", "action": "tap",
             "match": {"by": "press", "key": "bag"}}]
}
```

* 主流程里用 `bag`（B 键）没问题；
* 但「在商行界面里打开随身背包」要用 `x`（X 键，MuMu 里映射到另一个位置）；
* 「竞技场里快速开背包」又要用 `v`。

现在的做法只有一种：**去积木库复制一份，改成别的键**。复制三份以后：

* 改一处逻辑要改三遍；
* 积木库里堆一堆 `open_bag_2`、`open_bag_3`，谁也分不清哪个是哪的；
* 键位表换了（MuMu 重配），三份都要跟着改。

这正是用户提的：

> 「模拟器流程编排模拟器按键映射这么用没有对应积木？」
> （补完积木之后）「同一块积木，在另一个流程里想按 V，现在只能去积木库复制一块。」

**要做的是**：让流程项能覆盖这个键名，和现在覆盖 `text` / `region` /
`offset` / `value` 完全一样。

---

## 2. 现状：引擎已经支持，只差一个白名单

这一节是**实测结论**，不是推测。当前 `vmharvest/blocks.py`：

```python
OVERRIDABLE = {
    "tap": {"text", "region", "score_min", "contains", "timeout", "after_wait", "offset"},
    ...
    "key": {"key", "after_wait"},        # ← 字面动作 key（系统键 back/home/enter）
}
```

`_apply_overrides()` 的落点逻辑（`blocks.py:352`）**已经写好了**：

```python
elif key == "key":
    step.key = str(value)
```

类型校验（`_OVERRIDE_TYPES`）也有：

```python
"key": (str, "键名"),
```

问题只有一个：**`"key"` 只在字面动作 `key`（系统键）的白名单里，
`tap` 的白名单里没有。** 而「按模拟器键位」「按坐标键」都是
`action: "tap"` + `match.by: press|key`，于是：

```json
{"block": "open_bag", "overrides": {"key": "x"}}
```

会走 `_apply_overrides()` 的 `missing` 分支，抛

```
RuleError: ...overrides 里的 ['key'] 没能落到任何一步上。积木 open_bag 的动作是 ['tap']；
参数只能覆盖到它对应动作的那一步（例如 text/region 只能覆盖 tap/check/shot 步骤）。
```

**所以这个需求在引擎侧的实际工作量很小**——但必须按 §3.1 + §3.2
**两条一起**改，原因见下节末尾的实测输出。

> 实测（直接调用 `_apply_overrides`，不猜）：
>
> ```
> tap 白名单: ['after_wait', 'contains', 'offset', 'region', 'score_min', 'text', 'timeout']
> key 在白名单里吗: False
> 覆盖报错 -> flows.main.blocks[0].overrides 里的 ['key'] 没能落到任何一步上。
>             积木 open_bag 的动作是 ['tap']；...
> ```

---

## 3. 请求的改动

### 3.1 `blocks.py::OVERRIDABLE` 放开 `key`

```python
"tap": {"text", "region", "score_min", "contains", "timeout",
        "after_wait", "offset", "key"},
"long_press": {..., "key"},     # 如果 long_press 也要支持
"check": {..., "key"},          # 可选：只看不点的场景
```

**建议只放开 `tap`**，理由见 §3.3。

### 3.2 `_apply_overrides()` 落点要区分定位方式

现在 `key` 的落点是 `step.key = str(value)`——那是**字面动作** `key`
（系统键 `back`/`home`/`enter`）的字段。而 `press` / `key` 两种定位方式
的键名在 **`step.match.key`** 上：

```python
elif key == "key":
    if step.action == "key":
        step.key = str(value)              # 字面系统键（老行为，不变）
    elif step.match is not None and step.match.by in {"press", "key"}:
        step.match.key = str(value)        # ← 新增：模拟器键位 / 坐标键
```

**这一条比 §3.1 还重要**，实测过（`_apply_overrides` 直接调用）：

```
只放开白名单、不改落点时：
  used 无异常 = 覆盖被当成成功
  step.match.key = 'bag'   ← 执行时真正读的，没变
  step.key       = 'x'     ← 没人读，白写了
```

也就是说，如果只做 §3.1、不做本节，覆盖会**静默无效**：

* `step.key` 对 `action="tap"` 的步骤根本不被使用，
  覆盖会"成功"（`used.add("key")`）但完全没生效——
  这正是你们在 `_apply_overrides()` 文档里最忌惮的
  "静默忽略会让人以为改了但实际没生效"；
* 而 `step.match.key` 才是 `runner.py:1063` / `rules.py:394` 真正读的那个。

**§3.1 和 §3.2 必须一起改**，只做一半比不做更糟——不做会在加载期报错，
只做一半会一路"成功"到执行时按错键。

### 3.3 为什么只放开 `tap`，不建议放开 `long_press` / `check`

* `press` 的语义是"发一个按键"，`long_press` 发的是长按——引擎目前
  `runner.py` 的长按分支不看 `match.by == "press"`，放开白名单会让
  一个 `press` 长按步骤走不到对应分支，行为未定义；
* `check` 在 `press` 下 `resolve()` 直接返回 `None`（`rules.py:390`），
  "检查某个按键在不在"没有意义。

如果确实要，请先定义清楚语义再放，不要为了对称一律放开。

### 3.4 校验键名（可选但建议）

`_apply_overrides()` 现在只管类型（`str`）。建议加一条
**加载期**检查，把配置写错挡在推送之前：

```python
# press: 必须是 keymap 里存在的动作名
if step.match.by == "press" and step.match.key not in keymap.keys:
    raise RuleError(f"...按键 {key} 不在 keymap 里（现有：{sorted(keymap.keys)}）")

# key（坐标键）: 必须在 flow.json 的 keymap 坐标段里
if step.match.by == "key" and step.match.key not in coord_keymap:
    raise RuleError(f"...坐标键 {key} 不在 keymap 里（现有：{sorted(coord_keymap)}）")
```

为什么值得加：`press` 的兜底链（`runner.py:1067`）在键名不存在时
`keymap.get(...)` 返回 `None`，最后落到"按键不可用"的失败分支，
日志只说按键失败、不说**名字打错了**。加载期报出来能省一轮排查。

---

## 4. 兼容性

* 老脚本不含 `overrides.key` → 行为完全不变；
* 字面动作 `key`（`action: "key"`，系统键 back/home/enter）走
  `step.key`，**保持现状**，不要把它的键名搬到 `match.key`；
* 覆盖了但积木里没有 `press`/`key` 定位的步骤 → 仍按现有规则报
  `没能落到任何一步上`（这条规则要保留，它是防线不是障碍）。

---

## 5. studio 侧现状

**已实现**（提交 `da0c648` 及其前后）：

| 能力 | 状态 |
|---|---|
| 通用积木「按模拟器键位」`{"by":"press"}` | ✅ |
| 通用积木「按坐标键」`{"by":"key"}` | ✅ |
| 通用积木「按键 + 坐标兜底」 | ✅（兜底链由引擎内建，积木只保证两处都配） |
| 流程项对话框按白名单显隐参数 | ✅ 已按 `OVERRIDABLE` 逐项对齐 |
| `overrides.key` 的**输入框** | ⏸ **等引擎放开后一起上** |

studio 的显隐规则在 `studio/presets.py::OVERRIDABLE_BY_ACTION`，
目前刻意**没有**给 `tap` 加 `key`——因为引擎不接受，给了输入框
用户填完会在推送/加载时被 `RuleError` 拒绝，比没有更糟。

引擎放开白名单后，studio 侧需要改动的地方（我这边一次提交即可）：

1. `OVERRIDABLE_BY_ACTION["tap"]` 加 `"key"`；
2. 流程项对话框在积木含 `press`/`key` 定位时，多一行「本次按键」；
   取值来源是当前游戏的键位表（`press`）或坐标表（`key`）；
3. `Game.rescale()` 不受影响（键名不是坐标）。

---

## 6. 验收标准

1. 引擎加载含 `{"block": "...", "overrides": {"key": "x"}}` 的 `flow.json`
   不再报 `没能落到任何一步上`。
2. 该覆盖**真的生效**：`_apply_overrides()` 之后
   `step.match.key == "x"`，且 `step.key` 没被乱改。
   （只看"没报错"不算通过——见 §3.2 的实测。）
3. 同一块积木在两个流程里分别覆盖成 `x` 和 `v`，互不影响
   （覆盖只落在 `deepcopy` 出来的副本上）。
4. 字面动作 `key`（系统键）行为不变：`{"action": "key", "key": "back"}`
   仍走 `step.key`。
5. 覆盖到不含 `press`/`key` 步骤的积木上 → 仍报
   `没能落到任何一步上`，不能静默忽略。
6. `python -m pytest` 全绿；老脚本（无 `overrides.key`）行为不变。

---

## 7. 附：为什么这个需求值得做

引擎里 `press` 这条路的实际价值在 `runner.py:1061-1073`：

```python
pressed = session.press_key(step.match.key)
...
fallback = session.keymap.get(step.match.key)   # 按键失败 → 点同名坐标
```

**同一份脚本，配好键位的机器走按键、没配好的走坐标。** 这让脚本可以
一份发给所有机器。但如果"换一个键"就必须复制积木，这个优势会被
"复制三份、各改一处"重新抵消掉——积木复用本来就是这套框架的核心卖点。

放开 `overrides.key` 之后，同一块积木可以：

* 主流程按 `bag`；
* 商行流程覆盖成 `x`；
* 竞技场流程覆盖成 `v`；
* 三份流程共享同一份积木定义，改一次全生效。
