# 需求：视觉检测支持「有序多点选择」（极验图标题）

> 提出方：vmharvest-studio（配置端）+ `gee_project`（模型侧）
> 接收方：vmharvest-agent-pc（`vmharvest_agent_pc/vision.py`）与 vmharvest 桌面引擎（`vmharvest/runner.py`）
> 状态：**引擎侧已实现**（2026-12-01）。studio 侧还差「图像有序选择点击」积木。
>
> 已落地（引擎侧，实测通过）：
> * `rules.py`：`vision_sequence` 进 `STEP_ACTIONS`，解析 `task` / `per_point_wait`
> * `runner.py`：`_run_vision_sequence` —— 按 `order` 逐个点，点不动立刻停
> * `vision.py`：`ModelSpec.kind/task/question_rect/background_rect`、
>   `SequenceHit`、`Vision.select()`、`RemoteVision.select()`（响应里的 `sequences`）
> * `vision` 段新增可选键 `selector`（指定用哪个选择器模型）
> * 本地 `select()` **明确报"还没有 ONNX 模型"**，不假装成功
>
> 测试：桌面引擎 385 passed；agent-pc 1072 passed（含新增 18 条有序选择测试，
> 用一个假远程服务把 runner → Vision → HTTP 整条链跑通）。

---

## 1. 要解决的问题

引擎现在的视觉检测（`vision.py`）接口是**单目标检测**：

```python
def detect(self, png, width, height) -> list[Box]
```

`Box(label, left, top, right, bottom, score)`，`_run_detect` 里
**取置信度最高的一个框**去点：

```python
best = max(candidates, key=lambda b: b.score)
...
session.tap_point(best.center)
```

这对「找到背包图标就点它」完全够用。但极验那种题不是这样：

> 屏幕上方给 3 个**题面图标**（有顺序 1→2→3），下方打乱放着对应的**贴纸**。
> 要**按 1、2、3 的顺序**分别点三张对应的贴纸。

也就是说需要的是 **3 个有顺序的点，一次算出来**，而不是「哪个框分最高」。
用现在的接口做不了：单类检测器只会吐出 N 个无顺序的框，`detect_tap` 只能点
其中一个。

`gee_project` 已经有这个能力，实测数据（`RESULTS.md` 第八轮）：

| 模型 | 25 张人工标注，排列全对 |
|---|---|
| v1 | 80.0% |
| v7（210 张真实标注 + 合成混合） | 88.0% |
| **v1+v7+v8 集成** | **92.0%** |

部署口径（YOLO 检测 + IoU 判定，17 张）：**82.4%**，单图标 90.7%。
随机基线：排列全对 16.7%。

---

## 2. 现状：两边的形状对不上

### 2.1 gee_project 侧的接口（已实现，`code/gt_select.py`）

```python
class PairSelector:
    def solve_screen(self, screen):
        ...
        return {"ok": True, "models": self.model_names, "points": [
            {"order": 1, "box": [x, y, w, h], "point": [cx, cy], "score": 0.93},
            {"order": 2, "box": [...],          "point": [...], "score": 0.88},
            {"order": 3, "box": [...],          "point": [...], "score": 0.81},
        ]}
```

失败时：`{"ok": False, "error": "only-2-detections"}` 或 `"question-split-failed"`。

### 2.2 引擎侧接口

`detect()` 只返回 `list[Box]`，**没有顺序概念**，也**没有"这题我没做出来"** 这种
整体失败（只有"没检测到目标"）。

### 2.3 还有一个硬编码

`gt_select.py` 里这些是**本设备 1280×720 的实测坐标**：

```python
BG_RECT = (377, 130, 529, 352)   # 贴纸背景区
qrow = screen[49:109, 762:914]   # 题面那一行
```

换分辨率/换设备必须重测。这一点要在接入时显式暴露成配置，不能悄悄失效。

---

## 3. 请求的改动

### 3.1 清单里区分「检测模型」和「选择模型」（新增模型类型）

`manifest.json` 现在是"一个模型 = 一个 ONNX 检测器"。加一种：

```json
{
  "models": [
    {
      "name": "sticker_det",
      "kind": "detector",
      "file": "sticker_det.onnx",
      "input_size": [960, 960],
      "labels": ["sticker"],
      "score_min": 0.2
    },
    {
      "name": "gee_pair",
      "kind": "selector",
      "file": "pair_net.onnx",
      "task": "ordered_match",
      "question_rect": [762, 49, 914, 109],
      "background_rect": [377, 130, 906, 482],
      "score_min": 0.0
    }
  ]
}
```

| 新字段 | 说明 |
|---|---|
| `kind` | `detector`（默认，现在的行为）或 `selector`（一次算出一组有序点） |
| `task` | `selector` 才有：目前只有 `ordered_match` |
| `question_rect` | 题面区域 `[l,t,r,b]`。**换分辨率要改这里**，不是改代码 |
| `background_rect` | 候选区 `[l,t,r,b]`，同上是配置不是常量 |

**默认 `kind: "detector"`**，老清单不用改。

### 3.2 `.onnx` 放进现成的模型目录

`models/<设备数据目录>/pair_net.onnx` 直接放进去，走 `models_dir` 那套——
**不新增目录概念**，和现有 `bag_icon.onnx` 并列。

### 3.3 本地推理：配对网络转 ONNX

`gee_project` 的配对网络是 PyTorch（`pair_net.pt` 1.1 MB × 3 个集成）。
需要导成 ONNX：

```python
# gee_project 侧提供（脚本在 docs 附带，不塞进 EXE）
torch.onnx.export(model, (tpl_white, tpl_dark), "pair_net.onnx",
                  input_names=["a", "b"], output_names=["score"])
```

输入是**两个 64×64 单通道**图（白/深两路），输出一个同符号概率。
三模型集成 = 三个 `.onnx`，分数 z-score 平均（规则写在引擎里，见 §3.5）。

> 若导出受阻，退一步：`selector` 只在 `remote` 模式下可用。但那样每台设备
> 都要联网才能做这道题，和 OCR 的离线优先相悖，所以**优先做本地**。

### 3.4 远程协议扩展（`POST {remote_url}/detect`）

现在的响应：

```json
{"boxes": [{"label": "bag_icon", "left": 1, "top": 2,
            "right": 3, "bottom": 4, "score": 0.9}]}
```

**向后兼容地**加一个可选字段：

```json
{
  "boxes": [...],
  "sequences": [
    {
      "task": "ordered_match",
      "model": "gee_pair",
      "ok": true,
      "points": [
        {"order": 1, "left": 880, "top": 300, "right": 940, "bottom": 360, "score": 0.93},
        {"order": 2, "left": 520, "top": 410, "right": 580, "bottom": 470, "score": 0.88},
        {"order": 3, "left": 700, "top": 520, "right": 760, "bottom": 580, "score": 0.81}
      ]
    }
  ]
}
```

* 不返回 `sequences` → 老行为，`detect()` 照旧返回 `boxes`；
* 服务端做不到（题面没切出 3 个图标）→ `"ok": false, "error": "question-split-failed"`，
  **不要**返回空数组冒充成功。

### 3.5 引擎侧结构

```python
@dataclass(frozen=True)
class SequenceHit:
    """一次算出来的一组**有序**目标。"""
    order: int
    left: int
    top: int
    right: int
    bottom: int
    score: float = 0.0
    model: str = ""

    @property
    def center(self) -> tuple[int, int]: ...

class Vision:
    def detect(...) -> list[Box]                                  # 不变
    def select(self, png, task="ordered_match") -> list[SequenceHit]   # 新增
```

`select()` 的语义：

* 按 `manifest` 里第一个 `kind=selector` 且 `task` 匹配的模型跑；
* 找不到模型 → 抛 `VisionError("没有可用的选择模型")`，**不要**返回空；
* 模型说 `ok: false` → 抛 `VisionError(<error>)`；
* 成功 → 返回按 `order` 升序排好的 `SequenceHit`。

### 3.6 `runner.py` 新动作：`vision_sequence`

```json
{
  "action": "vision_sequence",
  "name": "极验点三个图标",
  "task": "ordered_match",
  "timeout": 15,
  "after_wait": 0.4,
  "per_point_wait": 0.35
}
```

行为：

1. 截图 → `session.vision.select(png)`；
2. **按 order 顺序**逐个 `tap_point(center)`，每点一下等 `per_point_wait`
   （默认 0.35 秒，给界面反应时间）；
3. 点完等 `after_wait` 返回成功。

参数：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `task` | string | 否 | 默认 `ordered_match` |
| `timeout` | number | 否 | 整组算出来最多等多久（远程可能慢），默认 15 |
| `per_point_wait` | number | 否 | 两点之间等多久，默认 0.35 |
| `after_wait` | number | 否 | 全部点完等多久，默认 0.4 |

失败要如实报：

| 情况 | reason |
|---|---|
| 没配视觉 | `vision_not_configured` |
| 没有 selector 模型 | `vision_error: 没有可用的选择模型` |
| 题面切不出 3 个图标 | `vision_error: question-split-failed` |
| 检出的贴纸不足 3 个 | `vision_error: only-N-detections` |
| 点不动 | `tap_failed: ...` |

### 3.7 建议加一个「置信度不够就别点」的闸门

集成模型平均分现在没有统一尺度（z-score 平均，可正可负）。建议引擎在
`select()` 里对**每个点**算一个归一化置信度，低于 `score_min` 就整组放弃
（返回 `vision_error: low_confidence`）。

理由：整题全对 92% 意味着**每 12 题错 1 题**。错一题可能连着错下去，不如
"认不准就交给人"，比乱点安全。这一条**优先级低于前几条**，可以先不做。

---

## 4. 兼容性

* 老 `manifest.json`（全是 `detector`）→ 行为完全不变；
* 老远程服务（不返回 `sequences`）→ `select()` 抛
  `VisionError("远程服务不支持有序选择")`，`detect()` 不受影响；
* 没写 `vision` 段 → 全关，老脚本一个字节不变；
* `detect` / `detect_tap` 的语义、字段一个都不动。

---

## 5. studio 侧现状与待办

**已完成**（提交 `2a034dc`）：

| 能力 | 状态 |
|---|---|
| `vision` 段开关（auto/builtin/remote/off，和 OCR 同构） | ✅ |
| 发布页「图像模型」卡片（模式/地址/测远程/阈值/模型目录） | ✅ |
| `detect` / `detect_tap` 积木（顶层 `label`/`region`，对齐契约） | ✅ |
| 导入 `flow.json` 时读回 `vision` 段 | ✅ |

**本需求落地后 studio 要补的**（一次提交）：

1. 新增积木「图像有序选择点击」→ `action: "vision_sequence"`；
   参数对应 §3.6：`task` / `per_point_wait`；
2. `vision` 段要加一个字段让引擎知道用哪个选择模型（现在这五个键
   `mode` / `remote_url` / `timeout_ms` / `score_min` / `models_dir`
   里没有它）：

   ```json
   "vision": { "mode": "builtin", ..., "selector": "gee_pair" }
   ```

   空 = 交给引擎按清单里第一个 `task` 匹配的 selector 挑。
   **需要引擎确认这个键名**，确认后 studio 加一行、写一个输入框即可；
3. 发布页「图像模型」卡片里，选了 selector 模型时提示
   "题面/候选区坐标随分辨率变，换设备要重测"。

> studio 的 `ModelSetting` 已经按 `vision.py` 的实际解析写好了，
> 加 `selector` 只是多一个可选键，不影响老脚本。

---

## 6. 验收标准

1. 清单里加 `kind: "selector"` 的模型，`Vision.select()` 返回 3 个按
   `order` 升序的 `SequenceHit`；
2. `vision_sequence` 步骤**按顺序**点 3 个点，日志能看出每个点的坐标和分数；
3. 题面切不出 3 个图标时，步骤**如实失败**（`question-split-failed`），
   不静默成功、不乱点；
4. 没配视觉 / 没有 selector 模型 → 明确 reason，不崩；
5. 老清单（只有 detector）行为不变；老远程服务不返回 `sequences` 时
   `detect()` 照常工作；
6. `question_rect` / `background_rect` 改了清单就能适配别的分辨率，
   **不用改代码**；
7. `vision.selector` 指定某个模型名时只用它；留空时按清单顺序挑第一个
   `task` 匹配的；
8. 桌面引擎 `python -m pytest` 全绿。

---

## 7. 附：为什么值得做

这道题是**纯图形**的——OCR 一点忙都帮不上（题面是图标，贴纸也是图标）。
现在流程走到极验只能停下来等人工，整条链断在这里。

三模型集成已经到 **92%（25 张）**，部署口径 82.4%。虽然还不到无人值守的水平，
但配合 §3.7 的置信度闸门，可以做到「有把握的就自动做，没把握的标记出来交给人」——
这比现在"整题必停"好得多。

另外 `gee_project` 的实验记录里有个重要教训值得写进实现：

> 真实域微调（20 张训练 + 合成混合）反而从 80% 降到 68%，样本太少过拟合；
> 打乱标签能回落到 17.6%，说明 88% 的提升是真实的、不是评测偏差。

也就是说**不要指望"再多训一会儿"能解决**，增量在数据标注不在算力。
