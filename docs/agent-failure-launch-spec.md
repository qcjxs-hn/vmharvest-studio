# 采集端需求：读 `failure.json` / `launch.json`

> 面向 `vmharvest-agent-pc` + `vmharvest` 引擎的实现方。
> studio 侧已全部完成并发布，**这两个文件已经会出现在采集端的脚本目录里**，
> 但采集端目前没有任何代码去读它们（全仓搜 `failure.json` / `launch.json` 零引用）。
> 本文是采集端要补的部分。

---

## 0. 背景：为什么多两个文件

以前采集出岔子的兜底全塞在 `flow.json` 里。问题有两个：

1. `flow.json` 是对外定死的协议（`docs/script-sync-protocol.md` §5），**加段就要连带升级引擎和采集端**，
   而改的可能只是"多一条弹窗规则"这种小事；
2. 弹窗和失败策略**改得比流程勤得多**（新弹窗几乎每周都有），
   每次都得重发几十 KB 的整个流程。

所以拆出两份小文件。**`flow.json` 里仍然带着这两段**（见 §5），
老采集端不认新文件也不受影响——这是刻意做的向后兼容，请保持。

---

## 1. 文件位置与获取

发布包布局不变，新文件挂在同一层：

```
releases/<game_key>/<version>/
├── flow.json        required: true
├── failure.json     required: false   ← 新增
└── launch.json      required: false   ← 新增
```

`latest.json` 的 `files[]` 里会把它们列出来：

```json
{
  "files": [
    { "path": "flow.json",    "size": 50170, "sha256": "…", "required": true  },
    { "path": "failure.json", "size": 2404,  "sha256": "…", "required": false },
    { "path": "launch.json",  "size": 280,   "sha256": "…", "required": false }
  ]
}
```

**好消息：`update.py` 现在已经能把它们下载并校验到脚本目录了**，
因为它对 `files[]` 是通用的遍历（`update.py:183-225`）。实测无需改动下载逻辑。

需要补的只有两件事：

1. **读**这两个文件并作用到运行时；
2. 确认 `required: false` 的文件缺失/校验失败时**不影响整体更新**（现有代码已经这样处理，
   `update.py:206` / `219` 只是 `log` 后 `continue`，但请补一条回归测试）。

### 兼容要求（重要）

- 文件**不存在** → 完全退化为今天的行为，不报错、不告警成故障。
- `schema` 不认识（不是 `1`）→ 整个文件忽略并 `log` 一行，**不要**让脚本更新失败。
- 文件里出现不认识的键 → 忽略该键，不要抛异常。
- 两个文件都是**可选增强**，任何解析失败都不能让采集任务起不来。

---

## 2. `failure.json`

### 2.1 样例（真实产出）

```json
{
  "schema": 1,
  "game": { "key": "fengyan", "name": "烽烟破晓", "dispatcher_game_id": 9005 },
  "dismiss": [
    { "match": { "by": "ocr", "text": "烽烟公告" }, "press": "esc" },
    { "match": { "by": "ocr", "text": "赛季更新" }, "press": "esc" },
    { "by": "ocr", "text": "今日不再提示" },
    { "match": { "by": "ocr", "text": "版本公告" }, "press": "esc" },
    { "match": { "by": "ocr", "text": "我知道了" }, "press": "esc" },
    { "by": "ocr", "text": "断线重连" },
    { "match": { "by": "ocr", "text": "网络异常" }, "press": "esc" },
    { "match": { "by": "ocr", "text": "重新登录" }, "press": "esc" }
  ],
  "failure": {
    "abort_after": 2,
    "relaunch": true,
    "relaunch_rounds": 1,
    "guard": { "blank": true, "frozen": true },
    "frozen_frames": 3
  }
}
```

### 2.2 `dismiss` —— 格式与引擎现状的**冲突点（最容易踩坑）**

`dismiss` 数组的元素**直接喂给现有的 `rules._parse_dismiss`**，
所以能用的写法和引擎当前实现**完全一致**，只有四种：

| 写法 | 效果 |
|---|---|
| `{"by": "ocr", "text": "关闭"}` | 点 OCR 命中的文字本身（**裸 match，没有 match 包一层**） |
| `{"match": {...}, "press": "esc"}` | 按模拟器映射键（`Session.press_key`） |
| `{"match": {...}, "key": "back"}` 或 `"home"` | 走安卓按键通道，**只能是 back / home** |
| `{"match": {...}, "tap": [x, y]}` | 点绝对坐标，**整数像素** |

**必须注意：`{"match": {...}}`（有 `match`、没动作）会解析失败。**
`_parse_dismiss` 只在这三种动作键存在时才拆 `match`，否则整条当裸 match 交给
`Match.parse`，而外层没有 `by`，直接抛
`RuleError: dismiss[i].by 只能是 ocr / coords / key / press / id / color，当前 ''`。
**这条错误会让整份 flow.json 加载失败，一个游戏都跑不起来。**

> ⚠️ `vmharvest-agent-pc/docs/failure-handling.md`（约 26-51 行）现在写的
> `{"match": {...}, "action": "tap"}` / `{"action": "key", "key": "esc"}`
> **四种写法实测全部解析失败**。这份文档与 `rules._parse_dismiss` 不一致，
> 请一并订正（见 §6）。

### 2.3 `failure` —— 突发失败策略

与 `steps[].on_missing` 不是一回事：那是**某一步**找不到怎么办，
这里管**整条流程连着崩**和**采集前画面自检**。

| 键 | 类型 | 含义 | 缺省 |
|---|---|---|---|
| `abort_after` | int | 连续这么多步失败就认定整条流崩了；`0`/缺省 = 不启用 | 0 |
| `relaunch` | bool | 崩了先回桌面重新拉起游戏再重跑 | false |
| `relaunch_rounds` | int | 最多重来几轮（≥1） | 1 |
| `guard.blank` | bool | 采集前自检：整屏几乎全黑/全白 → 判定挂死，停下报原因 | false |
| `guard.frozen` | bool | 采集前自检：连拍 N 张一模一样 → 判定卡住 | false |
| `guard.empty_ocr` | bool | 采集前自检：整张图一个字都认不出 | false |
| `frozen_frames` | int | 上面 `frozen` 的 N（≥2） | 3 |

**语义要求**

- `abort_after`：**连续**失败计数，任何一步成功就清零。
- `relaunch`：重新拉起走**已有的启动流程**（`windowdevice.py` 的 launch 路径），
  失败就放弃并上报，不要无限重试。轮次用完仍失败 → 任务失败。
- `guard.*`：在**真正采集之前**跑，命中就**不录图**，直接把原因写进任务结果/日志。
  这三个检查是"别浪费一轮采集录一堆废图"，不是致命错误，要能区分「跳过这次」和「报故障」。
- `empty_ocr` 默认关闭是有原因的：**纯画面页**（没有文字的场景）也会命中，只有用户显式打开才起作用。

---

## 3. `launch.json`

### 3.1 样例

```json
{
  "schema": 1,
  "game": { "key": "fengyan", "name": "烽烟破晓", "dispatcher_game_id": 9005 },
  "launch": {
    "launch_buttons": ["开始游戏", "进入江湖", "登 录"],
    "client_slot": "2号",
    "launch_timeout_s": 150.0
  }
}
```

### 3.2 字段与对应关系

| `launch.*` | 含义 | 采集端怎么用 | 缺省 |
|---|---|---|---|
| `launch_buttons` | 进游戏按钮上真实显示的文字，按优先级排 | 逐个对 OCR 结果做**包含匹配**（现有 `launcher.find_button` 就是这个语义） | `[]` → 用 `launcher.DEFAULT_BUTTONS` |
| `client_slot` | 多个账号位时，要点的那个位子上显示的字 | 见 §3.3，**自由文本，不是数字** | `""` → 不区分，按顺序点第一个 |
| `click_launcher` | 走启动器时要不要点按钮 | `.click_launcher` | true |
| `check_after_click` | 点完按钮后核对游戏窗口是否真的出来了 | 见 §3.4 | true |
| `launch_timeout_s` | 点了之后最多等窗口多久 | `.launch_timeout_s` | 120.0 |
| `prefer_launcher` | 有启动器就优先走启动器 | `gameruntime.make_plan(prefer_launcher=…)` | true |

### 3.3 `client_slot` —— 为什么不是数字

**每个启动器对账号位的叫法都不一样**：`1号客户端` / `2号` / `一号` / `角色B` / `甲服`…
studio 里写死过「多客户端选第 N 个」，被否了——界面根本不叫"客户端"。

所以这里存的是**界面上真实显示的那几个字**，用**包含匹配**：

```
在候选按钮的文字里，优先挑「包含 client_slot 的那一个」；
挑不到就按 launch_buttons 的顺序点第一个（不要报错，那只是没命中偏好）。
```

匹配前两边都去掉空白（`launcher._squash` 已经在做这件事，OCR 常把 `1号 客户端` 拆开）。
多个候选用 `；` 分隔，按顺序试。留空 = 不区分。

> **兼容**：老数据里是 `"client_index": 1`（数字），studio 读的时候会转成
> `client_slot = "1号"`，所以两种都能读。新写入的一律用 `client_slot`。

### 3.4 `check_after_click`

勾上（默认）时：点完按钮 → 等一小会儿 → **确认游戏窗口真的出来了**才算启动成功；
没出来就报「点了没进去」，而不是闷头继续跑后面的步骤
（现在没这个核对的话，点空了也要等到超时才报，日志里看不出来是哪儿出的问题）。
实现上直接复用 `windowdevice` 里已有的窗口等待逻辑，不要新写一套。

### 3.5 绝对不要放进来的东西

`game_exe` / `launcher` **不在** `launch.json` 里，且**永远不要**用脚本里的值去覆盖它们。
那两个是**这台机器**的文件路径，`E:\FengYan\fy.exe` 换台机器就没了。
覆盖过去会让所有别的机器都启动失败。studio 端也是刻意不导出它们的。

### 3.4 优先级

```
launch.json（如果有） > data/config.json 里本机的手工配置 > 自动探测
```

`update.py` 校验下来的 **`data/config.json` 手工配置**是否要保留，请按这个规则：

- `launch.json` 存在 → 用它覆盖上面表里那 5 个字段（**仅这 5 个**）；
- `launch.json` 不存在 / `schema` 不认 → 完全沿用现有本机配置与探测。

---

## 4. 读文件的时机

1. `update.py` 下载校验完、`flow.json` 落到 staging 后，把 `failure.json` /
   `launch.json` 一起原子替换进去（现有代码已经把 `manifest` 记全了）。
2. 每次任务开始、加载 `flow.json` 时，**顺便**读同目录的这两个文件。
3. 两个文件缺失/损坏 → 退化为现有行为（见 §1 兼容要求）。

建议放在 `engine_bridge.py` 里 flow 加载完成之后，紧邻 `dismiss=[],`（`engine_bridge.py:728`）那一处。

---

## 5. `flow.json` 里的同名段（向后兼容）

studio 推送时，`flow.json` **仍然带** `dismiss` 和 `failure` 两段（`failure` 是新增段，
不改协议版本，只是多一个可选键）。规则：

- 有 `failure.json` → 以它为准；
- 没有 `failure.json` → 退回读 `flow.json` 里的 `dismiss` / `failure`；
- 两边都有 → `failure.json` 优先（它就是为"单独热更"存在的）。

**`launch` 不进 `flow.json`**，这是刻意的，别去 `flow.json` 里找它。

> 注意：给老版本引擎用新的 `flow.json` 时，`failure` 这个未知段必须被**忽略**而不是报错。
> **已实测确认（2026-11-20）**：拿 `releases/tlbbhj/2026.11.20.3/flow.json` 作基线，
> 额外塞进 `{"failure": {...}}` 或 `{"xyz": 1}` 后 `flows.parse_game_flow` 都返回 OK，
> 说明 `rules.py` 的严格未知字段检查**只作用于 step / match 内部**，顶层未知段是宽容的。
> 所以新 studio 发出去的脚本老 exe 能吃。请在加新段时**保持这个特性**，别顺手把顶层也收严了。

---

## 6. 顺带要修的文档 bug

`vmharvest-agent-pc/docs/failure-handling.md` 第 26-51 行的 `dismiss` 示例与说明
与 `vmharvest/rules.py::_parse_dismiss` 的实现**不一致**，四种写法全都解析失败：

```json
// 文档现在写的（全部 ❌ 解析失败）
{ "match": { "by": "ocr", "text": "关闭" }, "action": "tap" }      // ❌ match 无动作 → by 缺失
{ "match": { "by": "ocr", "text": "我知道了" } }                    // ❌ 同上
{ "match": { "by": "ocr", "text": "公告" }, "action": "key", "key": "esc" }  // ❌ key 只能 back/home

// 实际能用的（✅）
{ "by": "ocr", "text": "关闭" }                                     // 点文字
{ "match": { "by": "ocr", "text": "公告" }, "press": "esc" }        // 按 ESC
{ "match": { "by": "ocr", "text": "返回" }, "key": "back" }         // 按返回
```

请把文档改成跟实现一致；或者——如果 `action` 风格才是你们想要的正规写法——
那就改 `_parse_dismiss` 去支持它，**但两边必须统一**。
studio 目前按"实现"这一侧生成数据。

---

## 7. 验收清单

- [ ] 采集端拿到带 `failure.json` / `launch.json` 的发布包后，脚本目录里两个文件都在。
- [ ] 删掉 `failure.json` → 采集照常跑，`flow.json` 里的 `dismiss` 仍然生效。
- [ ] `failure.json` 的 `schema` 改成 `99` → 忽略该文件并 log，任务不失败。
- [ ] `failure.json` 的 `dismiss` 里塞一条 `{"match": {"by":"ocr","text":"x"}}` →
      **确认整份 flow 会不会挂**；如果会挂，说明这里是硬失败点，要在加载阶段兜住并跳过这条规则。
- [ ] `launch.json` 覆盖 `launch_buttons` 后，启动器点的是对的按钮（换一种叫法如「进入江湖」也能命中）。
- [ ] `launch.json` 里**不含** `game_exe`/`launcher`，且本机路径没有被覆盖。
- [ ] `guard.blank` 打开时，对着黑屏跑一次 → 不产生截图，结果里写明原因。
- [ ] `abort_after: 2` 时，连续两步失败 → 停下并按 `relaunch` 重新拉起（`relaunch_rounds` 上限生效）。
- [ ] 老版本 exe 读新的 `flow.json`（含未知 `failure` 段）**不报错**。
      （引擎侧已实测通过：`parse_game_flow` 对顶层未知段宽容，见 §5。）

---

## 8. 参考实现位置

| 要改的地方 | 现状 |
|---|---|
| `vmharvest_agent_pc/update.py:183-225` | 已能下载并校验任意 `files[]` 条目，**无需改动** |
| `vmharvest_agent_pc/engine_bridge.py:728` | `dismiss=[],` —— flow 加载后接两个新文件的入口 |
| `vmharvest_agent_pc/windowdevice.py:110-126` | `WindowBinding` 的 5 个 launch 字段，被 `launch.json` 覆盖 |
| `vmharvest_agent_pc/windowdevice.py:411-469` | `_click_launcher`，用 `launch_buttons` / `client_index`；`client_slot` 要接在这里 |
| `vmharvest_agent_pc/windowdevice.py:493-552` | 启动流程，`launch_timeout_s` / `click_launcher` 在这里生效 |
| `vmharvest/rules.py:863-890` | `_parse_dismiss`，`dismiss` 的格式由它定义 |
| `vmharvest/runner.py:648-691` | `dismiss_cover` / `_dismiss_hit`，弹窗动作的分发处 |
| `vmharvest-agent-pc/docs/failure-handling.md` | §6 要订正的文档 |
