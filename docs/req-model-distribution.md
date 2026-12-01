# 需求书：模型文件随脚本分发（拉取）

状态：待实现
日期：2026-12-01
涉及：`vmharvest-studio`（发布）、`vmharvest-agent-pc`（exe 拉取）、`vmharvest-android`（app 拉取）

---

## 1. 为什么

视觉检测（`vision` 段）现在有三个模式，但 `builtin` / `auto` 要用的
`.onnx` 模型**得人工拷到设备上**：

- exe：`<设备数据目录>/models/`（`worker_service.py::_vision_models_dir`）
- app：`<app 私有目录>/models/`

后果是每换一台设备就要手抄一遍模型，而且**版本对不上**没人能发现：
脚本已经要求新模型了，设备上还是旧的，`detect` 步骤就报"没检测到"，
排查方向全歪——看起来像脚本写错，其实是模型没换。

脚本本身早就解决了这个问题（`latest.json` → 下载 → 校验 → 原子替换）。
**模型文件走同一条路**。

---

## 2. 范围

只做**拉取**，不做远程推理以外的任何事。具体：

| 端 | 做什么 |
| --- | --- |
| studio | 把模型文件打进 `releases/<game>/<version>/models/`，在 `latest.json.files` 里登记 |
| exe | 拉到 `<设备数据目录>/models/`，校验通过才替换 |
| app | 拉到 `<app 私有目录>/models/`，校验通过才替换 |

**不做**：增量/断点续传；模型单独的热更频道（模型版本跟脚本版本走）；
自动下载训练样本。

---

## 3. studio：发布

### 3.1 模型来源

`ModelSetting` 增加一个字段：

```python
#: 要随脚本一起发布的本地模型文件（相对 studio 工作目录或绝对路径）
#: 空 = 不发布模型，设备沿用已有的
publish_files: list[str] = field(default_factory=list)
```

界面上是「图像模型」卡片里的一个多行输入框 / 选择器，每行一个文件路径。
用户填的通常是训练目录里导出的 `pair_net.onnx` 之类。

### 3.2 发布布局

```
releases/<game_key>/<version>/
    flow.json
    failure.json
    launch.json
    keymap.<game>.json
    models/
        manifest.json
        <模型文件>.onnx
```

`models/manifest.json` 可以被用户一起放进 `publish_files`（那样就原样发布）；
没放就**自动生成**一份只登记这些文件的清单（见 3.3）。

### 3.3 自动生成的 manifest

用户只给 `.onnx` 时，studio 按文件名生成最小清单：

```json
{
  "models": [
    {"name": "pair_net", "file": "pair_net.onnx", "enabled": true}
  ]
}
```

`name` = 文件名去掉扩展名。**不猜** `input_size` / `labels` / `kind`：
猜错了会静默认错目标，比缺失更糟。要这些字段就自己写 manifest.json
放进 `publish_files`，studio 原样发布。

### 3.4 latest.json 登记

每个模型文件都是一条普通 `files` 记录，`path` 是 `models/<文件名>`：

```json
{"path": "models/pair_net.onnx", "size": 5242880,
 "sha256": "…", "required": false}
```

**`required` 一律 `false`**。理由：模型是可选能力，下载失败应该降级成
"这台设备没有模型"，而不是让整个脚本同步失败、连流程都不更新。
这和 `failure.json` / `launch.json` 的处理一致。

`models/manifest.json` 同样是 `required: false`。

### 3.5 大小限制

单文件上限 32 MiB，模型总上限 64 MiB，超出**发布时**就报错。
理由：采集端的 `MAX_FILE_BYTES` 是 8 MiB，但模型确实可能更大；这里放宽
到 32 MiB，同时把总盘账控制在 64 MiB（移动网络下同步一次不至于几十分钟）。

> 注意：这条要同步放宽采集端的单文件上限，见 §4.4。**两边必须一致**，
> 否则 studio 放行、设备拒绝，用户看到的是一次莫名其妙的同步失败。

---

## 4. exe：拉取

### 4.1 落点

`<设备数据目录>/models/`

和脚本目录**平级**，不放进 `scripts/<game_key>/`：
模型往往多个游戏共用，按游戏各存一份会白白占几十 MB。
`worker_service.py::_vision_models_dir` 已经指向这里，不用改。

### 4.2 更新时机

复用现有的 `UpdateClient`，**不另起一套**：

- 脚本同步时顺带处理 `models/` 开头的文件
- 只在脚本版本**已经是最新**或**刚刚更新**时才动模型——
  脚本没变而模型变了，是允许的（模型单独换版），所以模型要走自己的比对：
  按 `sha256` 和目标文件比对，不同才下载

### 4.3 原子性

模型目录**单独一套 staging**：`<设备数据目录>/models.staging-<version>/`，
全部下完校验通过后整体 `os.replace`。

任何一步失败：旧模型继续有效，日志说明，**不影响脚本**。

### 4.4 上限

`MAX_FILE_BYTES` 8 MiB 只对**脚本文件**成立。模型文件另用一个更宽的上限：

```python
MAX_MODEL_BYTES = 32 * 1024 * 1024
```

判断依据是路径前缀 `models/`，不是文件内容。

### 4.5 失败不拦脚本

模型下载失败只记日志 + 在界面上标一行，脚本照常更新。
理由同 §3.4。

---

## 5. app：拉取

### 5.1 落点

`<app 私有目录>/models/`（`filesDir/models`），和 `ScriptStore` 的
`scriptsDir` 平级。

### 5.2 实现

`UpdateClient.kt` 里同样按 `models/` 前缀分流：

- `MAX_FILE_BYTES` 8 MiB 用于脚本文件
- `MAX_MODEL_BYTES` 32 MiB 用于 `models/` 前缀

### 5.3 与 exe 的差异

app 的 `VisionClient` **没有本地推理**（见 `VisionClient.requireRemote`），
所以模型下载到 app 上**目前不会被用到**。

这一节仍然要做，理由：
1. 协议一致——同一个服务端、同一份 `latest.json`，两端行为应该对称；
2. 等 app 接上 ONNX 运行时就能直接用，不用再改协议。

界面上要**如实标注**"已下载但当前版本不使用"，
不能让人以为下载了就在跑。

---

## 6. 校验标准

1. studio：发布后 `verify_release` 能按 app 逻辑回读并核对每个 `models/*` 的 size/sha256。
2. exe：断网 / 模型文件 404 时，脚本正常更新，模型保持旧版本，日志有一行说明。
3. exe：模型全部校验通过后，`<设备>/models/` 里出现新文件，旧文件被替换。
4. app：同上（即便当前不消费模型）。
5. 两端：`MAX_MODEL_BYTES` 与 studio 发布上限一致（32 MiB）。
6. 没有 `vision.publish_files` 的游戏，发布产物**和现在逐字节一致**
   （不生成空的 `models/`）。

---

## 7. 不做的事（明确排除）

- 不在 studio 里训练模型
- 不自动推送模型更新频道（跟脚本版本绑定）
- 不做模型签名（用 `latest.json` 的整体签名覆盖，和脚本文件一样）
- 不删除设备上"这次没发布"的旧模型文件（可能是别的游戏在用）
