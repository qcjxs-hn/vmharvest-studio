# vmharvest-studio

游戏采集脚本的**可视化配置应用**（PySide6）。一个窗口里完成「配游戏 → 拖流程 →
改键位 → 发布」，发布出去的就是手机 app 直接热更新、vmharvest 直接执行的
`flow.json`。

独立项目：**不修改** `vmfarm`、`vmharvest`、`Capture-Dispatcher`、`vmharvest-android`，
只按它们已经定稿的公开格式读写。

## 它和另外几个项目的关系

| 项目 | 关系 |
| --- | --- |
| **vmharvest-android**（手机 app） | 按《脚本下发协议 v1》拉 `latest.json` → 下载 `flow.json` → 校验 → 原子替换 |
| **vmharvest**（采集引擎） | `flow.json` 就是它的 schema 2 脚本；导出结果已用它的真实解析器逐条比对 |
| **Capture-Dispatcher** | 可选的推送目标：心跳证明设备能带配置上线 |
| **vmfarm** | 只读参考，一行不改 |

## 快速开始

```bash
cd E:\deepseek\vmharvest-studio
python run.py                    # 需要 Python 3.10+ 与 PySide6
python run.py 我的配置.json       # 打开已有工作区
```

也可以直接**双击 `启动.cmd`**（自动找 Python，不需要打包）。

首次打开载入内置示例（梦幻新诛仙，键位坐标与 app 实机验证过的那份 `flow.json`
一致），可以直接改、直接发。

> **不要用单文件 exe**。PyInstaller 的 `--onefile` 版每次启动都要解压到
> `%TEMP%\_MEIxxxx`，在禁止建临时目录的环境里会直接弹
> `Could not create temporary directory!` 并在任何 Python 代码运行前退出。
> 本项目的打包脚本默认输出**目录版**，没有这一步。


## 界面

| 总览 | 流程编排 |
| --- | --- |
| ![总览](docs-overview.png) | ![流程](docs-flows.png) |

| 键位映射 | 发布推送 |
| --- | --- |
| ![键位](docs-keys.png) | ![发布](docs-publish.png) |

积木库右键菜单：

![右键菜单](docs-menu.png)

### 内置功能说明

不确定怎么操作？点顶栏「功能说明」或按 `F1`。里面按主题分块，每块配一张
矢量示意图（不依赖图片文件，跟着主题换色）：

![功能说明](docs-help.png)

* **整体流程**：配游戏 → 配键位 → 拖流程 → 校验 → 推送 → 四个去处
* **拖拽换顺序**：插到上半 / 追加末尾、插入指示线、禁用、双击编辑
* **发布包结构**：`releases/` 目录、`latest.json`、app 的五步校验
* **两种发键方式**：`key-post` 与 `key-window` 的取舍
* **常见问题**：删不掉流程/积木、推送被拒、`%TEMP%` 报错等

![整体流程](docs-workflow.png)


## 六个页面

| 页 | 干什么 |
| --- | --- |
| **总览** | 当前游戏/流程一览、adb / OCR / 调度器是否就绪 |
| **游戏** | 每个游戏一份配置：包名、分辨率、区服、进游戏推进序列 |
| **键位映射** | 就是 `flow.json` 的 `keymap`：**名字 → 屏幕坐标** |
| **流程编排** | 积木拖进流程，**上下拖动卡片换执行顺序** |
| **发布推送** | 校验 → 生成发布包 → 发到 app / exe / 调度器 / 模拟器 |
| **设置** | adb、OCR、发布目录、主题 |
| **功能说明** | 内置帮助：每个功能配示意图 + 操作步骤 + 常见问题 |

快捷键 `Ctrl+S` 保存、`Ctrl+1`~`Ctrl+7` 切页、**`F1` 打开功能说明**
（顶栏右上角也有「功能说明」按钮）。

### 操作反馈

每个动作都会在**右上角弹出提示**（绿=成功、黄=注意、红=失败），
同时底部状态栏也留一行：

| 操作 | 提示示例 |
| --- | --- |
| 新建流程 | 已新建「新流程 4」——拖入积木后点「设为默认」才推送它 |
| 拖入积木 | 已加入流程（末尾） |
| 换顺序 | 已调整顺序（第 1 位） |
| 设为默认 | 「core」已设为默认流程，推送时将使用它 |
| 删除流程 | 已删除流程「新流程 4」 |
| 改键位坐标 | 已更新「背包入口」：(676,474) |
| 保存 | 已保存到 studio.json |

同一类消息连续触发会合并计数（`×2`），不会叠一屏。

## 流程编排（拖拽换位置）

左「积木库」—中「流程画布」—右「细节」：

* **拖积木进流程**：拖到某张卡片的上半部分 → 插到它前面；拖到空白 → 追加到末尾
  （拖动时有青色插入线）。
* **拖卡片换顺序**：按住卡片上下拖；也能用卡片右侧 `↑ ↓` 微调。
* **临时禁用**：点 `×`，该步保留但不执行（灰化显示）。
* **双击卡片**：打开积木编辑器，改「怎么开」；双击片段卡片编辑片段成员。
* **右键**：
  * 积木库里 — 添加到当前流程 / 编辑步骤 / 重命名 / **删除积木**
  * 流程卡片 — 从流程移除 / 编辑积木 / 上移下移 / 启用禁用

> 删除积木会把流程项、别的积木的 `use` 前置引用、片段里的成员一起清掉，
> 弹窗会先列出影响面，避免留下指向不存在积木的坏配置。

流程支持三种组织方式，和协议完全对应：

```jsonc
"fragments": { "core": ["open_bag", "back_to_main", "open_pets", "back_to_main"] },
"flows": {
  "full":            { "blocks": ["@core", "open_welfare", "back_to_main"] },   // 引用片段
  "lite":            { "blocks": ["open_bag", "back_to_main", "open_appearance", "back_to_main"] },
  "appearance_only": { "extends": "lite",
                       "blocks": [{ "block": "open_bag", "disabled": true }] }   // 继承 + 禁用
}
```

`extends` 的语义和 vmharvest 一致：**只把同名项标记为禁用，不删除**——所以
「只要外观」里 `back_to_main` 还在（否则外观面板关不掉）。

### 默认流程 vs 正在编辑的流程

这两件事是分开的，理解这一点很重要：

| | 含义 |
| --- | --- |
| **默认流程** | 推送时写进 `flow.json` 的 `flow` 字段，app / 引擎跑的就是它 |
| **正在编辑** | 画布上现在显示的那条（点标签切换，不影响默认） |

- 点流程标签 = 切过去**编辑**，不动默认流程
- 点画布上的 **「设为默认」** 才改默认（空流程会二次确认）
- **新建的流程不会自动变成默认**（否则一推送就把能用的流程换成空的了）
- 再点不回去时看标题旁的胶囊：`默认·推送用` / `非默认` / `已停用`

流程标签**右键**：复制这个流程 / 重命名… / **删除这个流程**（至少保留一条）。


## 键位映射

这一页维护的就是协议里的 `keymap`：

```json
"keymap": {
  "menu_button": [680, 460],
  "bag_entry":   [672, 474],
  "pet_entry":   [369, 553]
}
```

流程里写 `{"by": "key", "key": "bag_entry"}` 就点这个坐标。改坐标只动 `keymap`，
不改 `blocks` / `flows` 的结构——这正是 handoff 要求的。右侧另有「坐标别名表」，
给老写法的 `by: key` 用。

页面上方还会单独列出**键盘键**（如 `esc` 关面板）：它们走模拟器键位映射，不写进
`keymap`（没有坐标），用 `{"by": "press", "key": "esc"}` 引用。

## 跟 vmharvest 的同步（2026-11-16 更新）

vmharvest 当天改了三处，studio 已对齐：

| vmharvest 变化 | studio 里的体现 |
| --- | --- |
| 关面板改用 **ESC**（`keymap` 新增 `esc`），比点返回箭头快且不怕坐标漂移 | 示例积木「回到主界面」= `press: esc`；键位页单独列出 ESC |
| 新增 **`key-post`** 模式：`PostMessage` 定向投递，**不抢焦点、多开可并发**（ESC 等 `FORCE_SEND_KEYS` 自动退回 SendInput） | 模拟器目标的 `config.local.json` 出 `mode: key-post`；设置页可选 |
| 新增 **焦点检测** `has_focus` / `require_focus`：窗口在前台但没键盘焦点时按键会丢 | 需要前台焦点的场景请用 `key-window`；追求并发用 `key-post` |

`send_method` **不是**配置字段——vmharvest 由 `mode` 决定（`key-post` → post，
`key-window` → send），所以 studio 只写 `mode`。


## 发布推送

选目标 → 点「推送」。**先校验**：有 error 一律不下发（例如坐标超出画面、
引用了不存在的积木/键位/片段）。

| 目标 | 产物 | 给谁用 |
| --- | --- | --- |
| **app**（脚本热更） | `releases/<版本>/flow.json` + `releases/latest.json` | 手机 app 自动热更新 |
| **独立版本服务器** | `releases/<游戏>/latest.json`、`latest.json.sig` 和版本文件 | 采集端从独立服务获取游戏脚本 |
| **桌面 exe** | `flow.json` + `<游戏>.flow.json` + `config.local.json` + `run.bat` | 本机 vmharvest |
| **调度器 / 云手机** | 同上 + 一次真实心跳 | Capture-Dispatcher |
| **模拟器键位** | 动作 → 键位表写进 MuMu/雷电/夜神（先备份） | 模拟器按键映射 |

在「发布推送 → 新目标」选择「独立版本服务器（发布游戏脚本）」，通过「选择目录…」指定服务器使用的数据目录或其 `releases` 子目录。已有 `exports/script-releases` 可以直接作为数据目录。本机或共享盘需要对 Studio 发布者开放写入权限。配置 Ed25519 发布密钥后，选择游戏并推送，独立服务即可在 Studio 关闭后继续提供下载。

### OCR 模式（内置 / 远程 / 关闭，随推送生效）

OCR 决定「到没到那一页、该关哪个弹窗」，所以它**跟着脚本走**：写在
`flow.json` 的 `ocr` 段，推一次 exe 和 app 都生效，不用重装。

```json
"ocr": {
  "mode": "auto",                          // auto | builtin | remote | off
  "remote_url": "http://10.132.1.26:8000",
  "timeout_ms": 30000,
  "min_score": 0.5
}
```

| 模式 | 含义 |
| --- | --- |
| `auto` | **远程优先，内置兜底**（agent 默认值，最省心） |
| `builtin` | 软件自带模型，完全离线，不依赖 8000 端口 |
| `remote` | 只调远程服务，多台设备共用一份模型 |
| `off` | 不做识别（靠文字判定的步骤会失效） |

在「发布推送」页的 **OCR 模式** 卡片里选，旁边有「测远程」。

> 远程地址的坑：`127.0.0.1` 在模拟器里指**模拟器自己**。
> 模拟器用 `10.0.2.2`，真机用本机内网 IP。

`ocr` 段不在协议 §5 的段列表里，属于双方约定的**向后兼容附加段**：
agent-pc 的 `OcrSettings.from_flow()` 按此读取；手机 app 只校验 `latest.json`，
对 `flow.json` 的多余字段不做限制。脚本里没有这段时，客户端退回各自本地配置
且不擅自开启。

### 脚本热更包的规则（与协议一致）

依据 `vmharvest-android/docs/script-sync-protocol.md` 与 `handoff.md`，
逐条核查结果见 **[docs/protocol-compliance.md](docs/protocol-compliance.md)**（18 项全过）。

* `latest.json` **原子替换**（临时文件 + `fsync` + `os.replace`），app 可能正好在读；
* `sha256` **小写**十六进制，`size` 字节数；
* 版本号 `YYYY.MM.DD.N`，同一天连发自增；也可手填，须匹配
  `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`；
* `game_key` 等于 `flow.json` 的 `game.key`（不一致会**拒绝发布**，因为 app 会报 `game_mismatch`）；
* **旧版本目录不删**（app 回滚、排查要用）；
* 发布后会按 app 的规则**回读校验**一遍，结果写进推送日志。

### Windows 发布机的 Ed25519 签名

在正式 Studio 源目录使用发布者自己的 Windows 账户运行一次。按实际位置填写工作区和包含根级 `latest.json` 的目录。

```powershell
python -m studio.signing_setup --workspace data/studio.json --releases exports/script-releases/releases
```

工具在发布锁内核对工作区中已发布游戏的版本、所引用文件的长度和 SHA-256，以及根入口对应的游戏清单。校验通过后，它为各活动入口生成 64 字节的 `latest.json.sig`。已有相符签名可重复验证。若发现签名、密钥或文件内容不匹配，命令会报错。

私钥保存在当前用户本机的 `%LOCALAPPDATA%\VMHarvest-Studio-Signing`，受 Windows 访问权限和中完整性标签保护。工具会写入当前用户的 `VMHARVEST_STUDIO_SIGNING_KEY`，供后续 Studio 发布使用。将输出的 `public_key_base64` 和 `public_key_raw_sha256` 交给负责采集端配置的管理员，分别用于安装和核对公钥。

### 内置发布服务（推完手机才拉得到）

app 是**主动 HTTP 拉取**的，光把文件写到硬盘没用——手机日志会报
`download_failed` / `Failed to connect`。

所以推送 app 目标时，应用会**自动启动一个内置静态服务**（默认 19010），
只对外提供 `releases/` 下的文件：

* 「发布服务」卡片显示当前地址，可手动启动/停止
* `latest.json` 带 `Cache-Control: no-store`，手机不会吃到旧清单
* 只读、防目录穿越；关窗口时自动停止

手机端地址：

* MuMu 等模拟器 → `http://10.0.2.2:19010`
* 真机 → `http://<本机内网IP>:19010`

（填到端口即可，app 会自动补 `/releases`。）


默认只写自己的 `exports/` 目录。想在本地起服务联调：

```powershell
python -m http.server 19010 --directory E:\deepseek\vmharvest-studio\exports\script-releases --bind 0.0.0.0
# 模拟器里填 http://10.0.2.2:19010，真机填 http://<本机内网IP>:19010
```

## 导出的 flow.json（协议 §5）

只写协议规定的段：

```
schema / game / keymap / advance / dismiss / account / login /
blocks / flows / flow / fragments
```

`game` 段里有个 ``dispatcher_game_id``（游戏信息页「调度器 game_id」），见下一节。

示例（节选）：

```json
{
  "schema": 2,
  "game": { "key": "mhxzx", "name": "梦幻新诛仙：轻享",
            "package": "com.pwrd.mzlite.laohu", "width": 720, "height": 1280,
            "dispatcher_game_id": 9004 },
  "keymap": { "bag_entry": [672, 474] },
  "blocks": {
    "open_menu": { "label": "打开主菜单",
                   "steps": [{ "name": "开菜单", "action": "tap",
                               "match": { "by": "key", "key": "menu_button" },
                               "expect": { "by": "ocr", "text": "修仙道" },
                               "after_wait": 1.5, "on_missing": "skip", "timeout": 10.0 }] },
    "open_bag": { "label": "背包", "file": "02_inventory.png", "use": "open_menu",
                  "requires": { "by": "ocr", "text": "修仙道" }, "steps": [ ... ] }
  },
  "flows": { "full": { "label": "完整", "blocks": ["@core", "open_welfare", "back_to_main"] } },
  "flow": "full",
  "fragments": { "core": ["open_bag", "back_to_main", "open_pets", "back_to_main"] }
}
```

## 调度器 game_id（2026-11-19）

「游戏信息」页的 **调度器 game_id**（如 `9005`）会写进 `flow.json` 的
`game.dispatcher_game_id`。

为什么需要它：采集端是按**数字 game_id** 接单的（调度器派 `9005` 这种），
而脚本服务器按 `key`（`fengyan`）分目录。两边原本靠采集端一张**写死的映射表**
对齐，于是调度器一加新游戏、采集端就得改代码重新打包；更麻烦的是装在远程机上
时，采集端拉不到调度器游戏表就完全认不出这些脚本。

写进脚本后，采集端读 `flow.json` 就知道自己是哪个游戏——**远程机零配置**。
建议每个游戏都填上。不填也能跑（采集端会按游戏名猜，再用内置表兜底），
但发布结果里会提醒一句。

可信度顺序（采集端）：脚本自带编号 → 中文名与调度器一致 → 内置表 → 界面手工填。

注意名字常常对不上，所以别指望名字兜底：脚本叫「梦幻新诛仙：轻享」，
调度器叫「梦幻新诛仙」。这类情况只有编号能救。

## 验证（都跑过）

```bash
python -m pytest -q tests        # 30 项
```

* **与 vmharvest 真实解析器逐条比对**：每条流程展开出的 `(action, name, 产出图)`
  序列完全一致；`use` 前置、`requires` 检查步、`expect` 确认步、积木级 `file`
  截图都没有偏差。
* **导入实机脚本**：把 app 实际吃过的那份 `2026.11.16.2/flow.json` 导进来再导出，
  `blocks / flows / fragments / keymap / use / extends` 结构无损。
* **发布包**：版本号递增、旧版本保留、`sha256` 小写、篡改能被发现、
  真实 `http.server` 上按 app 流程下载并校验通过。

`_t/` 下有这些验证脚本：`e2e_release.py`（发布全流程）、`e2e_http.py`（HTTP
下载校验）、`drag_test.py`（拖拽落点）、`shoot3.py`（离屏截图）。

## 目录

```
vmharvest-studio/
├── run.py                 启动入口
├── studio/
│   ├── model.py           数据模型 / 校验 / 原子读写 / 示例工作区
│   ├── publish.py         flow.json 导出、发布包、心跳、模拟器键位
│   ├── flowcanvas.py      可拖拽流程画布 + 积木库
│   ├── dialogs.py         积木编辑器
│   ├── themes.py          QSS 主题 + 矢量图标
│   ├── widgets.py         卡片、胶囊、日志等通用件
│   ├── page_*.py          六个页面
│   └── main_window.py     主窗口
└── tests/test_studio.py
```

## 打包

```bash
pip install pyinstaller
python packaging/build.py          # 默认：目录版 → dist\vmharvest-studio\
python packaging/build.py --onefile  # 单文件版（部分环境会启动失败，见上）
```

目录版运行：双击 `dist\vmharvest-studio\vmharvest-studio.exe`（`_internal`
要一起带走）。

## 出错了怎么查

未捕获的异常会写入工作区根目录的 `studio-error.log`（打包版写在 exe 同级），
同时弹窗提示。把这个文件发我就能直接定位。

推送日志里出现 `TypeError: push() got an unexpected keyword argument ...`，
说明 GUI 和 `publish.push()` 的参数签名漂移了——`tests/` 里有专门的
`test_pushworker_kwargs_match_push_signature` 会直接拦住这类问题。

## 已知边界

* 单文件 exe（`--onefile`）在禁止创建 `%TEMP%` 子目录的环境会启动失败并弹出
  `Could not create temporary directory!`——用目录版或直接跑源码。
* 真实鼠标拖动没有自动化测试（离屏环境模拟不了 `QDrag`），但落点计算与重排
  调用的逻辑都有用例覆盖。
* 模拟器键位部署是保守实现：找文件 → 备份 → 合并写入；认不出的格式跳过并在
  日志里点名，不盲写。MuMu 内部格式各版本会变，所以写的是可读的
  `studio_bindings` 结构。
* 调度器推送只做心跳验证，不代替 vmharvest / app 常驻接单。
