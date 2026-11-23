# 需求：app 端（vmharvest-android）补齐 studio 已支持的能力

> 提出方：vmharvest-studio（配置端）
> 接收方：vmharvest-android（`app/src/main/java/com/vmharvest/agent/`）
> 状态：**待实现**。已按代码逐条核对，不是推测。

---

## 0. 一句话

studio 现在能配的东西，app 有一大半**不认**。有些是静默丢弃（用户完全看不出来），
有些会直接抛异常。下面按"会造成什么后果"排优先级。

---

## 1. 现状核对表

逐条对照 app 源码得出。✅ = 支持，❌ = 没有，⚠️ = 部分。

| 能力 | flow.json 里的样子 | app 现状 | 后果 |
|---|---|---|---|
| 积木 / 片段展开 | `blocks` / `flows` / `fragments` | ✅ | — |
| OCR 定位 | `{"by":"ocr","text":"…"}` | ✅ | — |
| 坐标定位 | `{"by":"coords","x":…,"y":…}` | ✅ | — |
| 键位定位 | `{"by":"key"}` / `{"by":"press"}` | ✅ | — |
| 控件 id | `{"by":"id","resource_id":…}` | ✅ | — |
| **颜色判据** | `{"by":"color",…}` | ❌ **抛异常** | `Match.parse` 的 `else -> throw` |
| **条件分支** | `{"action":"branch","then_steps":…}` | ❌ **完全没有** | 分支里的步骤不执行 |
| **流程项参数覆盖** | `{"block":"x","label":…,"overrides":{…}}` | ❌ **整项被丢** | 改的名字/文字/区域/超时全失效 |
| **操作模式** | `input: {mode, lock_cursor}` | ❌ 不解析 | 手机端本来也无需，可忽略 |
| **模拟器键位表** | `keymap.<game>.json` | ⚠️ 只读坐标 | 按键型键位不生效 |
| `disabled` 项 | `{"block":"x","disabled":true}` | ⚠️ 跳过整项 | 行为与桌面**不同**（见 §3.2） |

---

## 2. P0-A：条件分支（`branch`）

### 2.1 现状

`Script.kt` 和 `StepRunner.kt` 里**搜不到 `branch` 这个词**。
`Step` 数据类也**没有** `thenSteps` / `elseSteps` / `jumpTo` / `thenTo` / `elseTo` 字段。

studio 导出的分支步骤长这样：

```json
{
  "name": "画面有某段字",
  "action": "branch",
  "match": {"by": "ocr", "text": "某某"},
  "then_steps": [ {"name":"点确定","action":"tap","match":{...}} ],
  "else_steps": [ ... ],
  "then_to": "某流程项名",
  "else_to": ""
}
```

### 2.2 要实现的语义

**必须和 `vmharvest/runner.py::_run_branch` 完全一致**，否则同一份脚本在桌面和手机上
跑出两种结果——这种不一致比不支持更难查。

照桌面实现，语义是：

1. 拿 `match` 去画面上找：
   * 找到 → 依次执行 `then_steps`
   * 没找到 → 依次执行 `else_steps`
2. **两段跑完都继续主流程的下一步**（`then_steps`/`else_steps` 是**内联子步骤**，
   不是流程项，不会"跳走"）
3. **子步骤失败不上抛**：每个子步骤按自己的 `on_missing` 处理，只有"这一段有步骤
   没跑成"才体现在分支自己的结果里（`branch_child_failed:…`）。
   否则用户配的 `skip` 会被分支吞掉，一段可选步骤失败能把整条流程带崩。
4. **`then_steps` / `else_steps` 都空是允许的**：只提示"直接继续"，不报错
   （报错会让半成品脚本整个推不出去）。
5. `jump_to` 非空 → 跑完子步骤后跳回本积木里名为 `jump_to` 的步骤重新开始，
   次数上限 `max_loops`（默认 3），防止"跳回去 → 又不匹配 → 再跳"死循环
6. `then_to` / `else_to` 非空 → 跳到**流程里名为该名字的项**继续（这是真 if/else）。

### 2.2.1 日志要求

桌面版会打这几行，app 建议照抄，方便两端对比：

```
分支 画面有某段字：未命中「某某」 → 走 else（2 步）
  画面有某段字 › 点返回
分支 画面有某段字：then 是空的，直接继续
```

### 2.3 要改的地方

| 文件 | 改动 |
|---|---|
| `Model.kt` `Step` | 加 `thenSteps: List<Step>`、`elseSteps: List<Step>`、`jumpTo: String`、`thenTo: String`、`elseTo: String`、`maxLoops: Int = 3` |
| `Model.kt` `Step.parse` | 递归解析 `then_steps` / `else_steps` / `jump_to` / `then_to` / `else_to` / `max_loops` |
| `StepRunner.kt` | `action == "branch"` 分支：按 §2.2 执行 |
| `StepRunner.kt` | `then_to` / `else_to` 需要"按名字在流程项里找"，所以 Runner 要能拿到**当前流程的项名列表** |

**注意 `then_to` 的匹配规则**（照桌面三级匹配）：
1. 精确等于流程项名字
2. 流程项名字以 `目标名 + " · "` 开头
3. 目标名命中某个积木的 key

### 2.4 验收

1. 一份带分支的 flow.json（studio 导出），app 上执行：命中和没命中各走对应一段。
2. `then_steps` 里放一个 `input`，`else_steps` 为空 → **不报错**，提示"else 是空的，
   直接继续"，然后接着跑主流程下一步。
3. `then_steps` 里某一步 `on_missing:"skip"` 且找不到 → **只跳过那一步**，
   分支继续，不把外层流程带崩。
4. `then_to` 指向流程里第 3 项 → 命中后从第 3 项开始跑。
5. 环（`jump_to` 指回自己）时 `max_loops` 生效，不会死循环。
6. **和桌面版跑同一份脚本，日志里的执行顺序一致**（连 `分支 … 走 then` 这种
   提示行都应该对得上，便于逐行比对）。

---

## 3. P0-B：流程项参数覆盖（`overrides`）

### 3.1 现状（这是最隐蔽的问题）

`Script.kt` 第 389-401 行，流程项的解析是这样：

```kotlin
val items = if (arr == null) emptyList() else (0 until arr.length()).mapNotNull { i ->
    when (val v = arr.opt(i)) {
        is String -> v
        is JSONObject -> {
            if (v.optBoolean("disabled", false)) null else v.optString("block").ifBlank { null }
        }
        else -> null
    }
}
return FlowDef(name, json.optString("label").ifBlank { name }, items)
```

也就是说：**对象形式只取 `block` 这一个字段，`label` / `file` / `overrides` /
`after_wait` 全部丢弃**，`items` 的类型是 `List<String>`。

而 studio 导出的带参数流程项长这样：

```json
{"block": "ocr_click", "label": "点「登录」",
 "overrides": {"text": "登录", "timeout": 12.0}}
```

后果：用户在 studio 流程项弹窗里改的**每一个字**，app 上都不生效——app 按积木
原始定义跑。用户会以为改成功了（studio 里显示着），跑起来却还是老行为。

### 3.2 顺带修：`disabled`

现在对象形式只要 `disabled: true` 就**整个丢掉**。

但桌面版 `disabled` 的语义是 **"把这之前最近的一个同名项标记为禁用，本身不产生步骤"**
（见 `flows.py::_apply`）：

```python
if isinstance(raw, dict) and raw.get("disabled") is True:
    call = BlockCall.parse(raw, where)
    for item in items:
        if item.call is not None and item.call.block == call.block:
            item.disabled = True
            break
    return items          # 注意：不 append，本身不是一步
```

两个后果：

1. 在 `extends` 链里，`{block: X, disabled: true}` 是"把上游那一步关掉"，
   app 现在完全做不到；
2. 在普通流程里，这两个写法跑出的步骤数不同：

```json
["open_bag", {"block": "open_bag", "disabled": true}, "close_bag"]
```

* 桌面：第一个 `open_bag` 被禁用 → 实际跑 `close_bag`
* app 现在：第二条整个丢掉 → 实际跑 `open_bag, close_bag`（**多跑一次开背包**）

既然要动 `expandItem`，一起改成按名字禁用。

### 3.3 要实现的

`OVERRIDABLE` 白名单（照 `blocks.py`）：

```
tap        : text region score_min contains timeout after_wait offset
long_press : text region score_min contains timeout after_wait offset
check      : text region score_min contains timeout offset
shot       : text region score_min contains timeout file masks crop
swipe      : duration_ms after_wait
swipe_to   : duration_ms after_wait
wait       : seconds
key        : key after_wait
input      : value timeout after_wait
input_by_ocr: text region score_min contains timeout after_wait offset value
```

**规则：只改参数，不能改动作。** 展开某个流程项时，把 `overrides` 应用到
这一项展开出来的 `Step` 列表的**副本**上：

* `text` → 换 `match.text`
* `region` → 换 `match.region`
* `score_min` → 换 `match.scoreMin`
* `contains` → 换 `match.contains`
* `timeout` → 换 `Step.timeout`
* `after_wait` → 换 `Step.afterWait`
* `offset` → 加 `Step` 上的偏移（**当前 `Step` 没有这个字段，要加**）
* `value` → 换 `input` 步骤要填的内容（**当前 `Step.text` 复用了这个，注意别和
  "要识别的文字"混淆**）

**白名单外的字段 → 报错并拒绝这份脚本**，不要静默忽略（参考 `_OVERRIDE_TYPES`）。

### 3.4 要改的地方

| 文件 | 改动 |
|---|---|
| `Script.kt` `FlowDef`（约 383 行） | `items: List<String>` → 能表示对象：改成 `List<FlowItem>`，`FlowItem(block, label, file, overrides, disabled)` |
| `Script.kt` `expandItem` | 接受 `FlowItem`，记下它的 `overrides` / `label` / `file` / `disabled` |
| `Script.kt` `stepsOf` | 展开后对**本次展开的副本**套用 overrides |
| `Model.kt` `Step` | 加 `offset: Pair<Int,Int>?`；`input` 的内容字段和 `match.text` 分开 |

### 3.5 验收

1. 流程项写 `overrides.text = "登录"`，app 去识别「登录」而不是积木默认文字。
2. `overrides.timeout = 12` 生效。
3. `overrides.offset = [-58, 0]`，点击位置相对识别结果左移 58。
4. 同一个积木在两个流程里带不同 overrides，**互不影响**（不能被第一次覆盖污染全局）。
5. `disabled: true` → 该项按名字被禁用，后续同名项不受影响（对齐桌面）。
6. 白名单外的键 → 明确报错，日志里写清是哪个流程项、哪个字段。

---

## 4. P1-A：颜色判据（`by: "color"`）

### 4.1 现状

`Model.kt::Match.parse` 的 `when` 里没有 `"color"`：

```kotlin
else -> throw IllegalArgumentException("match.by 不支持：$by")
```

studio 的「勾选协议复选框」就用它判"有没有勾上"。推到 app 上会抛异常；
外层 `runCatching` 兜住的地方会**静默把这个 match 变成 null**。

### 4.2 要实现的

```json
{"by": "color", "region": [488,421,508,440], "bright_ratio_max": 0.08, "brightness": 120}
```

语义（照桌面 `rules.py`）：

* 截图 → 裁 `region`
* 统计**亮度 ≥ `brightness`** 的像素占比
* 占比 **≤ `bright_ratio_max`** → 认为"已勾选 / 命中"

### 4.3 验收

1. 未勾选时占比高 → 不命中；勾选后占比低 → 命中。
2. `region` 非法（超屏、右<=左）→ 报错，不静默当没命中。

---

## 5. P1-B：`keymap.<game>.json` 的按键型键位

### 5.1 现状

`Script.kt` 读 `keymap`（`root.optJSONObject("keymap")`），但只当**坐标表**用。
studio 现在会额外导出 `keymap.<game>.json`：

```json
{"game":"mhxzx","name":"…","keys":{"bag":"b"},"labels":{"bag":"背包"}}
```

按键型键位（`by:"press"`）要按这张表把 `bag` 换成 `b`，再发给模拟器。

### 5.2 要实现的

1. 更新包里如果带了 `keymap.<game>.json`，解析成 `Map<String,String>`。
2. `by:"press"` 的 `key` 先查这张表：`bag` → `b`；查不到再按原值发。
3. 表里没有这个动作 → **报错**并说明缺哪个键位，不要静默按名字发
   （`bag` 这种名字当键码发出去不会有任何效果）。

### 5.3 验收

1. 带键位表时，`{"by":"press","key":"bag"}` 实际按下的是 B 键。
2. 不带表（老包）时行为不变。
3. 表里缺 `bag` → 明确报错。

---

## 6. P2：等引擎侧的两个需求

这两项 studio 已能导出，官方需求书在 studio 仓库里：

| 能力 | 需求书 |
|---|---|
| `dynamic`（调度器字段） | `vmharvest-studio/docs/req-dynamic-fields.md` |
| `coords` + `region`（框选随机点） | `vmharvest-studio/docs/req-region-random-click.md` |

app 实现时建议**和桌面版保持同一套语义**，避免两端跑出不同结果。

---

## 7. 建议顺序

1. **P0-B `overrides`**（改 `expandItem` 的结构问题，顺带修 `disabled`）
   —— 影响面最大：所有流程项参数现在都是失效的。
2. **P0-A `branch`** —— 带分支的流程在手机上完全是错的。
3. P1-A `color` —— 补一个定位方式，工作量小。
4. P1-B 键位表。
5. P2 等桌面引擎先定，再一起实现。

---

## 8. 一个必须守住的约束

**同一份 flow.json，app 和桌面 exe 的执行结果必须一致。**

现在两端已经在 `disabled` 语义上不一致了（见 §3.2）。建议每实现一项，
都拿同一份脚本在两端各跑一次，对比日志里的步骤顺序——这比单测更能发现问题。
