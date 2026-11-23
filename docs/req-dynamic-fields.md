# 需求：流程项按调度器下发的 key 取值（`dynamic` 字段）

> 提出方：vmharvest-studio（配置端）
> 接收方：vmharvest 引擎（`vmharvest/`）
> 状态：studio 侧已实现并随 `flow.json` 导出，**等引擎实现运行时取值**

---

## 1. 要解决的问题

同一个脚本要跑**不同区服 / 不同账号**。区服不同，登录界面上那行字也不同
（「XX区」），角色名、账号也可能是下发下来的。

现在脚本里只能写死文字：

```json
{"name": "点区服", "action": "tap", "match": {"by": "ocr", "text": "某某区"}}
```

换个区服就对不上，只能每个区服复制一份脚本。

**要做的是**：脚本里写「这个文字去调度器下发的 `server` 字段里取」，
运行时由引擎把值填进去。

---

## 2. 协议：流程项新增 `dynamic`

位置：`flow.json` → `flows.<流程key>.blocks[]` 里**单个流程项**上（不是积木定义）。

```json
{
  "block": "login_pick_server",
  "dynamic": {
    "field": "server",
    "target": "text"
  }
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `field` | string | 是 | 调度器下发数据里的 key，如 `server` / `role_id` |
| `target` | string | 否 | `text`（默认）或 `value`，见下 |

### `target` 的两种取值

* **`text`** —— 把这块积木里要用的**识别文字**换成下发的值。
  典型：`match.text = "某某区"` → 运行时变成 `match.text = "云岚区"`。
  换的是**本次展开的副本**，不改积木定义（同 `overrides` 的做法）。

* **`value`** —— 只把值交给引擎，怎么用由引擎按动作类型决定。
  典型：`input`（在输入框里打这个字）、`check`（判断画面里有没有这个字）。

> 两者区别只在"值落到哪"。如果引擎觉得没必要分，也可以统一成"提供
> `{{dynamic}}` 这个变量让规则自己引用"，见 §5 备选方案。

---

## 3. 数据从哪来

调度器心跳 / 认领任务时下发的那份数据（引擎现在的 `Session` 里已有）。
引擎需要把它挂到执行上下文上，形如：

```python
session.fields = {"server": "云岚区", "role_id": "1000231"}
```

**取值规则**（建议）：

1. 先用下发数据里的值；
2. 没有就用 `flow.json` 里 `game.fields` 的默认值（studio 里叫「任务字段」）；
3. 都没有 → **报一条明确的失败**，不要静默退回脚本里写死的文字。
   理由：静默退回会让"区服没下发"变成"点了错的东西"，比直接报错更糟。

---

## 4. 引擎要改的地方（建议）

| 文件 | 改动 |
|---|---|
| `rules.py` | `BlockCall.parse` 读入 `dynamic`，做形状校验（`field` 非空、`target` ∈ {text,value}） |
| `blocks.py` | 展开流程项时把 `dynamic` 带进 `Step` 的副本；`target=text` 就替换 `match.text` |
| `runner.py` / `Session` | 执行前解析一次 `dynamic`，把值塞进 `session.fields`；解析不到按 §3 报错 |
| `steps.py` | `Step` 上加 `dynamic: dict \| None`（或者只在展开阶段消化掉，不进 `Step`） |

**注意**：`dynamic` 是**流程项**参数，不是积木参数。同一个积木在不同流程里
可以绑不同的 key，所以不能写进积木定义。

---

## 5. 备选方案（如果引擎觉得 `target` 多余）

让规则里直接写占位符，引擎统一替换：

```json
{"name": "点区服", "action": "tap",
 "match": {"by": "ocr", "text": "{{server}}"}}
```

引擎在 `Text`/`Match` 求值时把 `{{server}}` 换成下发的值。

* 好处：不用新增字段，规则自己看得见哪里是动态的；
* 坏处：占位符藏在字符串里，写错了不报错（拼成 `{{serve}}` 就变成
  去识别字面量 `{{serve}}`，很难发现）。

**studio 侧两种都能生成**，你们定哪个，我这边跟着改导出格式。

---

## 6. 验收标准

1. `flow.json` 里带 `dynamic` 的流程项能被引擎正常解析，不带的不受影响（兼容老脚本）。
2. 下发 `{"server": "云岚区"}` 时，`target=text` 的步骤去识别「云岚区」。
3. 没下发 `server` 时，执行**报错**并说明缺哪个字段，不静默退回写死的文字。
4. 同一个积木在两个流程里绑不同 key，各自取各自的值，互不影响。
5. `python -m pytest` 全绿；老脚本（无 `dynamic`）行为不变。

---

## 7. studio 侧现状（已完成）

* **分支积木**和**输入类积木**的流程项参数弹窗里有「调度器字段」一行
  （key 输入框 + 「用在哪里」下拉）。其他积木整行不出现。
  * 分支：默认 `target=text`（换的是判据文字）
  * 输入（`action == "input"`）：默认 `target=value`（填的是内容）
  * 分支可以嵌套，`then_steps`/`else_steps` 里再套也认
* 存进 `studio.json` 的流程项上，字段名 `dynamic`
* 推送时写进 `flow.json`；反向导入同样读回
* 解析函数 `studio/model.py::_parse_dynamic`，形状非法就当没填
* 没填的流程项**完全不写** `dynamic` 键，老脚本行为不变
