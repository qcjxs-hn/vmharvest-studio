# 协议合规核查（对照 handoff.md / script-sync-protocol.md）

> 依据：`vmharvest-android/docs/script-sync-protocol.md`（协议 v1）与
> `vmharvest-android/docs/handoff.md`（对两个协作会话的对接说明）。
> 核查脚本：`_t/handoff_audit.py`（18 项，可重复运行）。

## handoff「必须遵守」五条 + 结构约束

| # | 要求 | 实现 | 核查 |
| --- | --- | --- | --- |
| 1 | `latest.json` **原子替换** | `write_atomic()`：同目录临时文件 → `flush` → `os.fsync` → `os.replace` | ✅ 连续两次推送后 `latest.json` 仍是完整 JSON |
| 2 | `sha256` 用小写十六进制 | `hashlib.sha256(...).hexdigest()`（天然小写） | ✅ `[0-9a-f]{64}`，且与 `flow.json` 实际字节一致 |
| 3 | 版本号 `[A-Za-z0-9][A-Za-z0-9._-]{0,63}` | `VERSION_RE` 校验，非法直接拒绝 | ✅ `../escape` 被拒 |
| 4 | `game_key` 必须等于 `flow.json` 的 `game.key` | 从**实际要发出去的字节**里读回 `game.key` 比对，不一致拒绝发布 | ✅ 不一致时拒绝且不落 `latest.json` |
| 5 | 旧版本目录**别删** | 只新增目录，从不清理 | ✅ 两个版本目录并存 |
| 6 | 拖拽只改 `flows[x].blocks`，键位表格只改 `keymap`，**结构别动** | `flow_to_json()` 只输出协议段；改坐标只影响 `keymap` | ✅ 顶层段集合前后一致；`blocks` 键集合不变 |

## 协议 §2：`latest.json` 字段

必填 `schema / version / game_key / files` 全部输出；`files[]` 必填
`path / size / sha256` 全部输出，并固定 `required: true`；`schema` 固定 `1`；
`path` 为安全相对路径（无 `/` 开头、无 `..`、无反斜杠）。

## 协议 §5：`flow.json` 内容

只输出协议规定的段，**没有多余字段**：

```
schema / game / keymap / advance / dismiss / account / login /
blocks / flows / flow / fragments
```

各段语义与 vmharvest 一致：
- `blocks`：积木定义（`label / file / use / requires / expect / steps`）
- `flows`：`{label, blocks}`，`blocks` 里可写积木名、`@片段`、`{block, disabled:true}`
- `fragments`：片段 = 积木名数组
- `keymap`：`名字 → [x, y]` 坐标

## handoff「app 接收端已实测通过」对应的自查

| app 侧行为 | 配置端对应 |
| --- | --- |
| 拉 `latest.json` → 下载 → 校验 → 写入 | 内置 `ReleaseServer` 提供静态文件；`verify_release()` 按同样规则回读校验 |
| 脚本解析（6 积木 / 3 流程 / 6 键位） | 用 **vmharvest 真实解析器** `FlowBook` 解析导出结果，展开步数逐条比对一致 |
| 热更新（改 `bag_entry` 真的写进手机） | 改坐标 → `keymap.bag_entry` 变化、`blocks` 结构不变；版本号自增 |
| 不需要重装 app | 只写 `releases/`，不涉及 APK |
| 路径少一层（`{base}/releases/`） | 服务端同时接受 `/releases/...` 与 `/...`；手机填到端口会自动补 `/releases` |
| 不认的 schema 就忽略 | 发布端固定 `schema: 1` |
| 校验严格（size + sha256） | 发布端 `required: true` + 真实字节 sha256 |

## 采集引擎侧的两条（不是本应用的职责，但影响联调）

- 引擎只通过 `ScriptStore.current()` 读一次，一次任务全程用同一份
- **阶段心跳不能省**：任务一进 `cleanup` 调度器就拒收 manifest

这两条属于采集引擎，配置端只保证「发出去的 `flow.json` 结构正确、版本可回滚」。

## 9004 结果契约（引擎交结果时看）

`capture_dispatcher/mobile/mhxzx.py::normalize_result` 的硬要求（节选）：

| 要求 | 不合规报错 |
| --- | --- |
| `timing.finished === true` | `result_not_finished` |
| `game_key === "mhxzx"` | `invalid_result_status` |
| `status ∈ success/partial/failed` | `invalid_result_status` |
| `capture_execution_status ∈ not_run/completed/incomplete/aborted` | `invalid_capture_execution_status` |
| `capture_outcome ∈ success/partial/failed` | `invalid_capture_outcome` |
| `category_results` 的 key ⊆ 任务所选步骤 | `invalid_categories` |
| 各分类 `files` 汇总必须与 `data.content.images` 完全一致 | `result_images_mismatch` |
| 图片名必须匹配 `[0-9]{2}_[a-z0-9_]+\.png` | `invalid_images` |
| `status=success/partial` 还要求 `device_status=ready`、执行态 `completed` | `success_requires_capture_and_cleanup` |

12 个分类键：
`role_info inventory inlay spirit_box pets yunlu appearance mount companions
xianyuan trade welfare`

> 配置端的责任是「让流程产出符合命名的业务图」：`shots_of_flow()` 会列出每条流程
> 产出的文件名，命名须匹配 `[0-9]{2}_[a-z0-9_]+\.png`。


## 通用积木（presets）与引擎的兼容性

`studio/presets.py` 里的 14 块预设，全部用引擎**已有**的步骤字段拼装，
不新增运行时语义。核查方式：导出 `flow.json` → 交给 vmharvest 真实解析器
`FlowBook.parse()` → 逐条展开，动作序列与界面显示完全一致。

| 预设 | 展开后的动作 | 依据的引擎能力 |
| --- | --- | --- |
| `wait_seconds` | `wait` | `runner._run_step` → `time.sleep(seconds)` |
| `wait_text` | `check` + `on_missing=retry` | `locate()` 在 `timeout` 内反复识别 |
| `ocr_click` / `ocr_click_region` | `tap`(by=ocr) | `match.region` / `score_min` |
| `ocr_click_twice` | `tap` ×2（第二次 `skip`） | 单步 `on_missing` |
| `dismiss_popup` | `key`(back) + `tap`(coords) | `channel.key` |
| `back_to_ui` | `navigate` | `runner.navigate()`，含「画面没变就停」 |
| `anti_idle` / `swipe_to_bottom` | `swipe_to` | `swipe_points()` |
| `loop_pick` | `tap` ×3（`skip`） | 引擎无循环，用重复步骤逼近 |
| `shot_one` | `shot` | `save_shot(...)` |
| `scroll_shots` | `scroll_shots` | 连续同帧即到底（`scroll_same`） |

约束（`test_presets_only_use_actions_the_engine_supports` 守住）：

* 动作 ∈ `rules.STEP_ACTIONS`，不含本应用自造的 `stop`/`launch` 之外的东西；
* 字段只出现在 `rules.Step.parse` 真正读取的分支里；
* 装进游戏后 `Game.errors()` 不新增 error；
* `install_presets` 幂等：已存在的同名积木默认**跳过不覆盖**，
  用户改过的 `seconds` / `text` 不会被重置（`overwrite=True` 才替换）。
