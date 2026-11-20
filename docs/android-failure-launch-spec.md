# Android 端需求：失败兜底与启动配置

> 面向 `vmharvest-android`（App 侧）的实现方。
> 配套文档：`vmharvest-studio/docs/agent-failure-launch-spec.md`（PC 采集端那份）。
> 两份讲的是**同一批数据**，但 Android 有一处**与桌面引擎不兼容的历史包袱**，见 §1。

---

## 0. 背景：新增的两个文件

studio 现在把「弹窗处理 / 突发失败策略」和「启动方式」分别单独打成两份小文件：

```
releases/<game_key>/<version>/
├── flow.json        required: true
├── failure.json     required: false   ← 新增
└── launch.json      required: false   ← 新增
```

`latest.json` 的 `files[]` 会列出它们，`required: false`。

**为什么拆出来**：这两块改得比流程勤得多（新弹窗几乎每周都有），
单独成文件就能只推策略、不重发整个流程。

**下载逻辑几乎不用改**：`UpdateClient.kt` 已经是按 `files[]` 通用遍历。
但请确认两件事（见 §4）。

---

## 1. ⚠️ 先修一个会静默丢规则的老问题

**这是本文最重要的一节。**

`Script.kt::parseMatches` 目前是这样用的：

```kotlin
val matchObj = item.optJSONObject("match") ?: item
runCatching { Match.parse(matchObj) }.getOrNull()
```

问题有三个，叠加起来导致**带动作的弹窗规则一条都读不出来**：

1. `dismiss` 被解析成 `List<Match>`，**动作（press / key / tap）没有地方存**；
2. `StepRunner.dismissCover` 只能按 `rule.by` 分支（press/key/coords/else），
   也就是说"按 ESC"这件事只能靠把整条规则写成 `{"by":"press","key":"esc"}` 来表达，
   而不是 `{"match":{...},"press":"esc"}`；
3. 对 `{"match":{...}, "press":"esc"}` 这种（**桌面引擎和 studio 的标准写法**），
   `matchObj` 取到内层 match，`Match.parse` 只认 `by`/`text` —— 内层没有 `by`，
   抛 `IllegalArgumentException("match.by 不支持：")`，然后被 `getOrNull()` **静默吞掉**，
   `Log` 里一行都不会有。

实测对照（同一份规则）：

| 写法 | 桌面引擎 | Android 现在 |
|---|---|---|
| `{"by":"ocr","text":"关闭"}` | ✅ 点文字 | ✅ 点文字 |
| `{"match":{...},"press":"esc"}` | ✅ 按 ESC | ❌ **静默丢失** |

也就是说：**studio 发出去的弹窗规则，Android 端只有"点文字"那一类生效，
"按 ESC / 按返回"那一类全部消失，而且没有任何日志。**

**要求**：把 `dismiss` 解析成 `(Match, Action?)`，与桌面引擎 `rules._parse_dismiss` 对齐：

```kotlin
data class DismissRule(val match: Match, val action: DismissAction?)
sealed class DismissAction {
    data class Press(val key: String) : DismissAction()          // {"press":"esc"}
    data class Key(val name: String) : DismissAction()           // {"key":"back"} 仅 back/home
    data class Tap(val x: Int, val y: Int) : DismissAction()     // {"tap":[x,y]} 整数像素
}
```

解析规则（**照抄桌面引擎，别自己发明**）：

```
有 "press" → Press(key)，key 为空算错
有 "key"   → Key(name)，只能是 back / home，别的报错
有 "tap"   → Tap(x,y)，必须是两个整数像素（不是比例！0.5 会被截断成 0）
都没有     → action = null，整条当裸 match：{"by":"ocr","text":"..."}
             ※ 注意：{"match":{...}} 有 match 却没动作是**非法写法**，
               桌面引擎会解析失败；Android 请**跳过这条并记日志**，不要让它挂掉整份脚本。
```

> `StepRunner.dismissCover` 现在按 `rule.by` 分支（press/key/coords/else），
> 需要相应改成按 `action` 分支。`coords` 那种老写法可以保留兼容。

---

## 2. `failure.json` —— 突发失败规则

### 2.1 格式

```json
{
  "schema": 1,
  "game": { "key": "mhxzx", "name": "梦幻新诛仙：轻享", "dispatcher_game_id": 9004 },
  "dismiss": [
    { "match": { "by": "ocr", "text": "版本公告" }, "press": "esc" },
    { "by": "ocr", "text": "断线重连" }
  ],
  "failure": {
    "rules": [
      { "when": "text",        "text": "连接失败", "action": "retry" },
      { "when": "frozen",      "frames": 5,        "action": "wait", "seconds": 30 },
      { "when": "fail_streak", "count": 2,         "action": "relaunch", "rounds": 1 },
      { "when": "blank",                            "action": "stop" }
    ]
  }
}
```

`dismiss` 的写法见 §1。下面是 `failure.rules`。

### 2.2 `when` —— 什么情况（六种，全部要实现）

| 值 | 含义 | 附加 | Android 上的判定建议 |
|---|---|---|---|
| `text` | 屏幕上出现某段文字 | `text`（必填，包含匹配） | 对当前帧 OCR 结果做包含匹配 |
| `fail_streak` | 连续 N 步失败 | `count`（≥1，默认 2） | **连续**计数，任一步成功清零 |
| `frozen` | 画面一直没变 | `frames`（≥2，默认 3） | 连拍 N 帧 PNG 哈希相同 |
| `blank` | 全黑/全白（游戏挂了） | — | 整屏亮度极差很小 |
| `timeout` | 某一步超时 | — | 沿现有 `Step.timeout` |
| `empty_ocr` | OCR 认不出任何字 | — | 整帧 OCR 结果为空 |

### 2.3 `action` —— 就干什么（六种，全部要实现）

| 值 | 含义 | 附加 |
|---|---|---|
| `relaunch` | 重新启动游戏，再重跑 | `rounds`（≥1） |
| `retry` | 重试当前这一步 | — |
| `skip` | 跳过这一步继续 | — |
| `dismiss` | 关掉弹窗再试 | `press`（默认 `"esc"`） |
| `stop` | 停下来报警 | — |
| `wait` | 等一会儿再试 | `seconds`（默认 10） |

### 2.4 语义要求

- **按顺序试，第一条命中就执行**，不再往下匹配。
- `wait` / `retry` **必须有次数上限**，否则「卡 → 等 → 还卡 → 等」是死循环。
- `relaunch` 用完 `rounds` 仍失败 → 任务失败上报，不要无限重试。
- `stop` 的结果里要写明**是哪条规则命中的**（`when` + 描述），
  否则用户只看到"失败了"不知道为什么。
- `empty_ocr` 在**纯画面页**天然命中，所以 studio 默认不加这条；App 按规则执行，不要自己判断"该不该"。

### 2.5 Android 的特殊考虑

**`relaunch` 在手机上是「重新拉起 App/游戏」**，不是回桌面。注意：

- 如果 App 自己就是宿主，`relaunch` 不能重启自己（会丢掉采集上下文），
  应该只做「把游戏拉回前台 + 重新走登录流程」；
- 拉起游戏用 `am start`（已有 `RootShell` / `MainActivity` 里的能力复用），
  不要新写一套。

---

## 3. `launch.json` —— 启动方式

### 3.1 格式

```json
{
  "schema": 1,
  "game": { "key": "mhxzx", "name": "梦幻新诛仙：轻享", "dispatcher_game_id": 9004 },
  "launch": {
    "slots": ["1号客户端", "开始游戏"],
    "click_launcher": true,
    "click_mode": "send",
    "check_after_click": true,
    "launch_timeout_s": 120,
    "prefer_launcher": true
  }
}
```

### 3.2 字段

| 字段 | 含义 | Android 适用性 |
|---|---|---|
| `slots` | 要开的入口列表，一条一个 | 见 §3.3 |
| `click_launcher` | 要不要点按钮 | 适用 |
| `click_mode` | 点按钮的输入方式 | **不适用，见 §3.4** |
| `check_after_click` | 点完核对是否真的进去了 | 适用 |
| `launch_timeout_s` | 等启动多久 | 适用 |
| `prefer_launcher` | 有启动器就优先用 | **不适用**（手机上没启动器概念） |

### 3.3 `slots` —— 想开几个就开几个

**启动器上摆着几个，不等于要开几个。** `slots` 是用户勾出来的名单，长度由用户定。

```
对 slots 里每一项，在当前画面上找包含它的按钮，找到就点；
按列表顺序来。某一项找不到就记日志跳过，不要让整轮启动失败。
```

匹配前两边去掉空白（OCR 常把 `1号 客户端` 拆开）。

### 3.4 `click_mode` —— 手机上是另一回事

桌面端的 `send`/`post` 是 Windows 的 SendInput/PostMessage。
**Android 上不要照搬**，按自己的等价物映射：

| `click_mode` | Android 上的意思 |
|---|---|
| `auto`（默认） | 用现有默认方式 |
| `send` | 走无障碍/真实触摸注入（需要高权限，等价"前台真实操作"） |
| `post` | 走 `input tap` / root 注入（不依赖无障碍，等价"后台注入"） |

如果暂时无法映射，**忽略这个字段**并在日志里说一句即可——不要因为它报错。

### 3.5 不要因为这些字段不适用就报错

Android 没有"启动器路径"这类概念，`launch.json` 里也不会出现
`game_exe`/`launcher`（studio 刻意不导出）。读到不认识的键**忽略**，不要抛异常。

---

## 4. App 侧要补的同步逻辑

### 4.1 下载（几乎不用改，但要验证）

`UpdateClient.kt` 已经是按 `files[]` 通用遍历，理论上不用动。请确认：

- [ ] `failure.json` / `launch.json` 能下载并校验到 `scripts/<game_key>/` 下；
- [ ] 它们是 `required: false` 时，下载失败/校验失败**不影响整体更新**（旧脚本继续有效）；
- [ ] `.manifest` 里记全了这三份文件的 sha256。

### 4.2 读取优先级

```
failure.json 存在 → 用它
否则            → 退回读 flow.json 里的 dismiss / failure 段
都没有          → 没有弹窗兜底（今天的行为）
```

`launch` **只在 launch.json 里**，`flow.json` 里没有这个段，别去那儿找。

### 4.3 兼容要求

- 文件**不存在** → 完全退化为今天的行为，不报错。
- `schema` 不认识（不是 `1`）→ 整个文件忽略并 `Log` 一行，**不要让更新失败**。
- 有未知键 → 忽略，不抛异常。
- 任何解析失败都不能让采集任务起不来。

### 4.4 `flow.json` 里的同名段

studio 推送时 `flow.json` **仍然带** `dismiss` 和 `failure` 两段，
这样老版本 App 不认新文件也能工作。已实测桌面引擎对**顶层未知段是宽容的**，
Android 解析器同理（它是按 key 取的），请保持这个特性。

---

## 5. 验收清单

- [ ] `dismiss` 里 `{"match":{...},"press":"esc"}` 能真的按 ESC 关弹窗（**现在不行，§1**）。
- [ ] `{"match":{...}}`（有 match 没动作）只跳过这一条并记日志，不挂整份脚本。
- [ ] `{"by":"ocr","text":"..."}` 裸 match 仍然点文字（不能回归）。
- [ ] 六种 `when` × 六种 `action` 至少各跑通一次。
- [ ] `wait`/`retry` 有次数上限，不会无限循环。
- [ ] `stop` 的结果里写明是哪条规则命中的。
- [ ] `click_mode` 不认识时忽略 + 记日志，不报错。
- [ ] 删掉 `failure.json` 后，`flow.json` 里的 `dismiss` 仍然生效。
- [ ] `failure.json` 的 `schema` 改成 `99` → 忽略该文件，任务照常。
- [ ] 老版本 App 读新的 `flow.json`（含未知 `failure` 段）不报错。

---

## 6. 参考位置

| 要改的地方 | 现状 |
|---|---|
| `engine/Script.kt:104` `parseMatches` | 丢动作，需改成 `(Match, Action?)`（§1） |
| `engine/Script.kt:83` `Script.parse` | 读 `dismiss` 的入口 |
| `engine/Session.kt:42` `dismissRules` | 类型要从 `List<Match>` 改成规则列表 |
| `engine/StepRunner.kt:374` `dismissCover` | 按 `rule.by` 分支 → 改成按 `action` 分支 |
| `UpdateClient.kt` | 按 `files[]` 通用遍历，基本不用改 |
| `ScriptStore.kt` | 脚本落盘的唯一入口；两个新文件要跟着一起落 |
| `docs/script-sync-protocol.md` | §5 说"不新增字段"——需要补上 `failure.json` / `launch.json` |
