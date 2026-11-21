# 引擎需求：`branch` —— 条件分支步骤

> 面向 `vmharvest` 引擎（PC exe 与 app 共用同一份脚本语义）。
>
> **先说明现状**：`failure.rules`（`failurerules.py`）、`guard`、
> `launch.json` / `failure.json` 的读取（`vmharvest-agent-pc/scriptextras.py`）
> 都已经实现好了，本文**不涉及**这些。
>
> 现在唯一缺的是 **`branch` 动作**：studio 已经在产它，引擎还不认。

---

## 0. 为什么现在就要做

studio 已经把「条件分支」做成积木，用户能画出来：

```json
{
  "name": "区服对不对",
  "action": "branch",
  "match": { "by": "ocr", "text": "{{server}}" },
  "then": [ { "name": "已经在目标区服", "action": "wait", "seconds": 1 } ],
  "else": [ { "name": "去换区服", "action": "tap",
              "match": { "by": "ocr", "text": "换区服" } } ]
}
```

推出去之后，采集端加载就炸：

```
RuleError: blocks.login.steps[0].action 必须是
['check','home','input','input_by_ocr','key','launch','long_press',
 'navigate','scroll_shots','shot','stop','swipe','swipe_to','tap','wait'] 之一
```

**整份 `flow.json` 加载失败**，不是"这个步骤被跳过"——一个游戏都跑不起来。

目前 studio 端拿 `Preset.needs_engine` 挡着，不让这块积木被批量安装
（见 `studio/presets.py`）。引擎支持之后把这个标记去掉，它就能跟其他
19 块通用积木一样自动安装、计入 20/20。

---

## 1. 数据格式

### 1.1 字段

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `action` | string | ✅ | 固定 `"branch"` |
| `name` | string | ✅ | 步骤名（和其他 step 一样必填） |
| `match` | object | ✅ | 要认的目标。**只支持 OCR**（见 §1.3） |
| `then` | array | ⬜ | 命中时依次执行的步骤，默认 `[]` |
| `else` | array | ⬜ | 没命中时依次执行的步骤，默认 `[]` |
| `jump_to` | string | ⬜ | 跑完之后跳到主流程的哪一步（按步骤 `name` 找）。空 = 继续往下 |
| `max_loops` | int | ⬜ | `jump_to` 最多生效几次，默认 `3`，范围 1~50 |

`then` / `else` 里的元素就是**普通的 step**，字段完全一样——
所以可以再嵌套 `branch`，不用新概念。

### 1.2 语义

```
1. 用 match（可带 region）在当前画面上找目标
      —— 复用现有 Observation.find / locate，别另写一套
2. 找到 → 依次执行 then 里的步骤
   没找到 → 依次执行 else 里的步骤
3. 两段里任何一步失败，按**那一步自己的** on_missing 处理
      —— 不要把子步骤的失败自动升级成"整个 branch 失败"，
         否则用户配的 skip 会失效
4. 整段跑完后：
     jump_to 为空 → 继续主流程的下一步
     jump_to 非空 → 跳回主流程里 name 匹配的那一步
```

### 1.3 `match` 只支持 OCR —— 这是刻意的

分支的意义是"**画面上有没有这个东西**"。`coords` / `key` / `press`
这类定位方式不存在"有/没有"的概念（坐标永远存在），做进分支只会让人困惑。

**建议**：`action == "branch"` 时校验 `match.by == "ocr"`，
否则报 `RuleError`，错误信息里说明原因。这比默默当成"总命中"好得多。

### 1.4 文字里的占位符

`match.text` 可以写 `{{server}}` / `{{account}}`——采集端
（`loginfill.fill_account`）在跑之前就会把它们替换成任务里的值。

**引擎这边什么都不用做**：等它跑的时候文字已经是具体值了。
但请**不要**对 `match.text` 做"看起来像模板就拒绝"之类的校验。

---

## 2. 关于 `jump_to` 的硬性要求

这是最容易写出死循环的地方，务必按这几条做：

1. **`max_loops` 必须有**，默认 3，范围 1~50。用完就不再跳，
   继续往下走（**不是**报错，也不是无限跳）。
2. **`jump_to` 找不到对应步骤名** → 记一条日志，然后当作"继续往下"，
   **不要**让整份脚本加载失败。用户把步骤改名了不该让脚本报废。
3. 跳回的目标是**主流程展开后**的步骤列表里那个 name
   （即 `flows.py` 展开完 `blocks` / `fragments` / `use` 之后的线性序列）。
4. `branch` 在 `then`/`else` 里嵌套时，`jump_to` 依然是跳到**主流程**，
   不是跳到某个子步骤——语义要保持单一，别让用户猜。

> 循环计数建议挂在 `Session` 上（跟 `dismiss` 计数一个位置），
> 按 `jump_to` 的步骤名分别计数，而不是全局一个计数器。

---

## 3. 实现位置建议

| 要改的地方 | 怎么改 |
|---|---|
| `rules.py:406` `STEP_ACTIONS` | 加 `"branch"` |
| `rules.py` `Step` 数据类 | 加 `then: list[Step]`、`else_steps: list[Step]`、`jump_to: str`、`max_loops: int`（注意 `else` 是关键字，字段名用 `else_steps`，序列化时写回 `"else"`） |
| `rules.py` `Step.parse` | 递归解析 `then` / `else`；校验 branch 必须有 OCR match |
| `runner.py` `_run_step` | 加 `branch` 分支：定位 → 跑对应那段 → 返回 `StepOutcome` |
| `runner.py` `run_steps` | 支持 `jump_to`：主流程是可索引的列表时，跳到指定 name 那一步，按 `max_loops` 限制 |

**递归要注意**：子步骤的 `name` 在日志里最好带上层级前缀
（如 `区服对不对 › 去换区服`），否则嵌套深了日志分不清是谁在跑。

**不要**把 `branch` 写进 `OVERRIDABLE`（流程项覆盖参数那一套）——
分支本身没有可覆盖的参数，覆盖应该作用到子步骤上。

---

## 4. 兼容性

- **老脚本**：没有 `branch` 动作，行为一点不变。
- **未知字段**：`then`/`else`/`jump_to`/`max_loops` 只对 `action == "branch"` 有意义；
  别的动作里出现就当没看见（`Step.parse` 目前是宽松的，保持即可）。
- **`then` / `else` 都为空**：允许加载，但记一条 warn 日志
  （studio 那边的校验会提前拦住，引擎不用报错）。
  —— 报错会让"用户正在编辑中的半成品脚本"整个推不出去，没必要卡这么死。

---

## 5. 验收清单

- [ ] 含 `branch` 的 `flow.json` 能正常加载，**不再**报 action 不认识。
- [ ] 目标文字在画面上 → 只执行 `then`；不在 → 只执行 `else`。
- [ ] `then`/`else` 里的步骤失败时，按**子步骤自己的** `on_missing` 处理。
- [ ] 嵌套：`branch` 的 `then` 里再放一个 `branch` 能正常跑。
- [ ] `jump_to` 指向一个存在的步骤名 → 跳过去；跑满 `max_loops` 后停止跳转、继续往下。
- [ ] `jump_to` 指向不存在的步骤名 → 记日志，继续往下，**不加载失败**。
- [ ] `branch` 的 `match.by` 不是 `ocr` → 明确的 `RuleError`。
- [ ] 日志里能看出是哪一层分支在跑（带层级前缀）。
- [ ] 老脚本（无 `branch`）行为完全不变。
- [ ] studio 端删掉 `Preset.needs_engine` 后，「装通用积木」能自动装上条件分支，进度显示 20/20。

---

## 6. 和另外两份需求书的关系

| 文档 | 状态 |
|---|---|
| `agent-failure-launch-spec.md`（PC 采集端） | **已实现**（`scriptextras.py` + `service.py`） |
| `android-failure-launch-spec.md`（Android） | 未确认，另有 §1 的 `dismiss` 动作丢失问题 |
| 本文（引擎 `branch`） | **待实现** |

三份里只有本文是当前缺口。另外两份里 Android 那份的 `dismiss` 问题
（`Script.kt::parseMatches` 丢掉 press/key/tap，带动作的规则被静默丢弃）
是独立的 bug，跟 `branch` 无关，但同样会让线上脚本行为不对。
