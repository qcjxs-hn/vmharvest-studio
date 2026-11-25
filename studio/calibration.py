"""坐标标定：用**锚点**把旧坐标换算到新画面，并在新画面上验证。

为什么需要它
------------
用户改分辨率时，如果游戏是「等比拉伸铺满窗口」渲染的，``Game.rescale()``
的纯比例换算就是精确的。但游戏也可能是**重新排版**：按钮到右边距不变、
整块菜单整体平移、某个按钮单独挪了位置。这时比例公式会系统性偏掉。

做法（都由 studio 自动做，用户只认文字）
----------------------------------------
1. 用户给几个**锚点**：一句画面上独一无二的文字 + 它现在应该在哪。
   最省事的取法是「取旧坐标，让 studio 去新画面上找它到底在哪」。
2. 拿至少 3 个**不共线**的锚点解一个仿射变换::

       x' = a·x + b·y + c
       y' = d·x + e·y + f

   仿射能同时表达缩放、平移、旋转、切变——「整块菜单一起动」全在里面。
   只有 2 个点解不出 6 个未知数，退化成纯比例（和 ``rescale()`` 等价）。
3. **用剩下的锚点验证**，报告每个点偏了多少像素。
   偏得明显就说明菜单不是整体动，而是个别按钮自己挪了——这时别信换算，
   给那几个按钮单独配锚点。

坐标约定
--------
全部是**游戏坐标**（``game.width × game.height``，画面的左上角是 0,0），
不是屏幕坐标。studio 内部一律按这个约定换算，边界只在拾取器那里。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

#: 少于这个数量的锚点解不出仿射，只能退化成纯比例
MIN_AFFINE_ANCHORS = 3
#: 残差超过这个像素就提示"别整体换算"
RESIDUAL_WARN_PX = 8.0


@dataclass
class Anchor:
    """一个锚点：某句文字在**旧画面**和**新画面**里的位置。

    ``old`` 可以不给——不给就用比例公式预测一个，这时这个锚点只用来
    **验证**比例换算准不准，不参与解方程。
    """

    text: str
    new_x: int
    new_y: int
    old_x: int | None = None
    old_y: int | None = None

    @property
    def has_old(self) -> bool:
        return self.old_x is not None and self.old_y is not None

    def as_dict(self) -> dict:
        data = {"text": self.text, "new_x": int(self.new_x), "new_y": int(self.new_y)}
        if self.has_old:
            data["old_x"] = int(self.old_x)  # type: ignore[arg-type]
            data["old_y"] = int(self.old_y)  # type: ignore[arg-type]
        return data

    @classmethod
    def from_dict(cls, raw: dict) -> "Anchor":
        def num(value):
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        return cls(
            text=str(raw.get("text") or "").strip(),
            new_x=num(raw.get("new_x")) or 0,
            new_y=num(raw.get("new_y")) or 0,
            old_x=num(raw.get("old_x")),
            old_y=num(raw.get("old_y")),
        )


@dataclass
class Affine:
    """``x' = a·x + b·y + c`` / ``y' = d·x + e·y + f``。"""

    a: float = 1.0
    b: float = 0.0
    c: float = 0.0
    d: float = 0.0
    e: float = 1.0
    f: float = 0.0
    #: 解方程用掉几个锚点（0 = 纯比例兜底）
    solved_with: int = 0
    #: 每个验证锚点的偏差（像素）
    residuals: list[tuple[str, float, float]] = field(default_factory=list)
    #: 为什么退回纯比例（给用户看的）
    note: str = ""

    @classmethod
    def proportional(cls, old_w: int, old_h: int,
                     new_w: int, new_h: int, note: str = "") -> "Affine":
        sx = new_w / old_w if old_w else 1.0
        sy = new_h / old_h if old_h else 1.0
        return cls(a=sx, e=sy, note=note)

    def apply(self, x: float, y: float) -> tuple[float, float]:
        return (self.a * x + self.b * y + self.c,
                self.d * x + self.e * y + self.f)

    def apply_int(self, x: float, y: float,
                  width: int | None = None, height: int | None = None) -> tuple[int, int]:
        """换算并四舍五入；给了画幅就夹在 ``0..宽-1 / 0..高-1`` 内。"""
        nx, ny = self.apply(x, y)
        ix, iy = int(round(nx)), int(round(ny))
        if width:
            ix = min(max(0, ix), int(width) - 1)
        if height:
            iy = min(max(0, iy), int(height) - 1)
        return ix, iy

    @property
    def max_residual(self) -> float:
        return max((math.hypot(dx, dy) for _, dx, dy in self.residuals), default=0.0)

    def is_usable(self) -> bool:
        """残差太大说明画面不是整体动的，别拿它去批量换算。"""
        return self.max_residual <= RESIDUAL_WARN_PX

    def describe(self) -> str:
        if self.solved_with:
            head = f"按 {self.solved_with} 个锚点拟合（缩放 {self.a:.4f}/{self.e:.4f}、" \
                   f"平移 {self.c:+.1f}/{self.f:+.1f}）"
        else:
            head = f"纯比例换算（x×{self.a:.4f}、y×{self.e:.4f}）"
        if self.note:
            head += f"；{self.note}"
        if self.residuals:
            worst = max(self.residuals, key=lambda r: math.hypot(r[1], r[2]))
            head += f"；验证最大偏差 {self.max_residual:.1f}px（{worst[0]}）"
        return head


def _singular_hint(points: list[tuple[float, float]]) -> str:
    """锚点共线/重复时给一句人话。"""
    if len(points) < 2:
        return "锚点太少"
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    if max(xs) - min(xs) < 1e-6:
        return "所有锚点的 x 都一样，排成了一条竖线"
    if max(ys) - min(ys) < 1e-6:
        return "所有锚点的 y 都一样，排成了一条横线"
    # 面积判共线：三点以上时用最大三角形面积的近零判断
    best = 0.0
    n = len(points)
    for i in range(n):
        for j in range(i + 1, n):
            for k in range(j + 1, n):
                (x1, y1), (x2, y2), (x3, y3) = points[i], points[j], points[k]
                area = abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1))
                best = max(best, area)
    if best < 1e-6:
        return "锚点共线（都落在一条直线上），解不出旋转/切变"
    return "锚点几乎重复，解不稳定"


def solve_affine(pairs: list[tuple[float, float, float, float]]) -> Affine | None:
    """最小二乘解仿射：``pairs`` 是 ``(旧x, 旧y, 新x, 新y)``。

    3 个不共线的点可以精确解出 6 个未知数；更多的点用最小二乘
    （个别按钮自己挪了也不会把整体变换带歪）。
    退化（共线/重复）时返回 ``None``——调用方据此退回纯比例。
    """
    if len(pairs) < MIN_AFFINE_ANCHORS:
        return None
    # 正规方程 (AᵀA)θ = Aᵀb，A 每行 [x, y, 1]
    ata = [[0.0] * 3 for _ in range(3)]
    for x, y, _nx, _ny in pairs:
        row = (x, y, 1.0)
        for i in range(3):
            for j in range(3):
                ata[i][j] += row[i] * row[j]
    inverse = _invert3(ata)
    if inverse is None:
        return None
    bx = [0.0] * 3
    by = [0.0] * 3
    for x, y, nx, ny in pairs:
        row = (x, y, 1.0)
        for i in range(3):
            bx[i] += row[i] * nx
            by[i] += row[i] * ny
    coef_x = [sum(inverse[i][j] * bx[j] for j in range(3)) for i in range(3)]
    coef_y = [sum(inverse[i][j] * by[j] for j in range(3)) for i in range(3)]
    if not all(math.isfinite(v) for v in coef_x + coef_y):
        return None
    return Affine(a=coef_x[0], b=coef_x[1], c=coef_x[2],
                  d=coef_y[0], e=coef_y[1], f=coef_y[2],
                  solved_with=len(pairs))


def _invert3(m: list[list[float]]) -> list[list[float]] | None:
    """3×3 求逆（伴随矩阵法）。行列式太小时返回 None。"""
    (a, b, c), (d, e, f), (g, h, i) = m
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if abs(det) < 1e-9:
        return None
    inv_det = 1.0 / det
    return [
        [(e * i - f * h) * inv_det, (c * h - b * i) * inv_det, (b * f - c * e) * inv_det],
        [(f * g - d * i) * inv_det, (a * i - c * g) * inv_det, (c * d - a * f) * inv_det],
        [(d * h - e * g) * inv_det, (b * g - a * h) * inv_det, (a * e - b * d) * inv_det],
    ]


def calibrate(anchors: list[Anchor], old_size: tuple[int, int],
              new_size: tuple[int, int]) -> Affine:
    """从锚点算出换算函数，并留下每个锚点的残差供界面展示。

    有旧坐标的锚点参与解方程；**全部**锚点都参与验证——只在新画面上
    找到位置的锚点（``has_old`` 为假）也能证明比例换算准不准。
    """
    old_w, old_h = max(1, int(old_size[0])), max(1, int(old_size[1]))
    usable = [a for a in anchors if a.text]
    pairs = [(float(a.old_x), float(a.old_y), float(a.new_x), float(a.new_y))
             for a in usable if a.has_old]
    if len(pairs) < MIN_AFFINE_ANCHORS:
        note = "" if not pairs else f"只有 {len(pairs)} 个锚点带旧坐标，凑不出 3 个以上"
        model = Affine.proportional(old_w, old_h, new_size[0], new_size[1], note)
    else:
        model = solve_affine(pairs)
        if model is None:
            pts = [(p[0], p[1]) for p in pairs]
            model = Affine.proportional(old_w, old_h, new_size[0], new_size[1],
                                        _singular_hint(pts))
    # 残差：换算后位置 ^ 新画面实测位置
    for anchor in usable:
        if anchor.has_old:
            ox, oy = float(anchor.old_x), float(anchor.old_y)
        else:
            # 没给旧坐标：按比例反推一个旧坐标，纯为验证用
            ox = anchor.new_x * old_w / max(1, new_size[0])
            oy = anchor.new_y * old_h / max(1, new_size[1])
        px, py = model.apply(ox, oy)
        model.residuals.append((anchor.text, float(anchor.new_x) - px,
                                float(anchor.new_y) - py))
    return model


def convert_value(value, model: Affine, new_width: int | None = None,
                  new_height: int | None = None):
    """把一个坐标值（点 / 矩形 / 位移）按 ``model`` 换算。

    和 :meth:`Game.rescale` 保持同样的形状约定：

    * ``[x, y]``（两个数）= 点或位移 → 换算成点；（位移也按点处理，
      调用方自己决定要不要夹边界）
    * ``[l, t, r, b]``（四个数）= 区域
    """
    if not isinstance(value, (list, tuple)):
        return value
    if len(value) == 2:
        return list(model.apply_int(value[0], value[1], new_width, new_height))
    if len(value) == 4:
        left, top = model.apply_int(value[0], value[1], new_width, new_height)
        right, bottom = model.apply_int(value[2], value[3], new_width, new_height)
        if right <= left:
            right = left + 1
        if bottom <= top:
            bottom = top + 1
        if new_width:
            right = min(right, int(new_width))
        if new_height:
            bottom = min(bottom, int(new_height))
        return [left, top, right, bottom]
    return value


# ---------------------------------------------------------------------------
# 模型选择：偏差的"形态"决定用哪个算法
# ---------------------------------------------------------------------------
#
# 用户不该被要求"选算法"。量到几个锚点的偏差之后，形态本身就把答案说出来了：
#
#   偏差都在 1~2px 内          → 比例公式已经够了，别过拟合
#   几乎同向同量（散度很小）   → 整体平移；取中位数再加一次平移
#   偏差跟位置有关（成梯度）   → 整块缩放/平移；解仿射
#   个别点飞出去（离群）       → 别整体换算，那几个按钮单独识别
#
# 判据全是"偏差的中位数/散度/与位置的相关系数"，没有魔数依赖。

#: 小于这个像素就当"没有偏差"，保留纯比例（取整误差的量级）
NEGLIGIBLE_PX = 2.0
#: 平移模型要求各点方向的散度（中位绝对偏差）不超过它
TRANSLATION_SPREAD_PX = 2.5
#: 拟合模型要求残差不超过它
AFFINE_MAX_RESIDUAL_PX = 8.0
#: 单点离群判据：比"整体残差中位数"大这么多倍
OUTLIER_FACTOR = 3.0
OUTLIER_FLOOR_PX = 4.0

MODEL_LABELS = {
    "proportional": "纯比例（沿用改分辨率时的换算）",
    "translation": "比例 + 整体平移",
    "affine": "仿射（缩放/平移/旋转/切变一起拟合）",
    "per_point": "个别按钮单独识别",
}


@dataclass
class FitResult:
    """一个候选模型在**验证集**上的表现。"""

    model: str
    calibrated: Affine
    #: 没用它拟合的锚点数（真正的验证集）
    validation_count: int
    #: 每点偏差的模长
    errors: list[float]

    @property
    def max_error(self) -> float:
        """最大误差——比平均误差重要：一个偏远的按钮不会被平均值掩盖。"""
        return max(self.errors, default=0.0)

    @property
    def mean_error(self) -> float:
        return sum(self.errors) / len(self.errors) if self.errors else 0.0

    def score(self) -> tuple[float, float]:
        """越小越好：先比最大误差，再比平均误差。"""
        return (self.max_error, self.mean_error)

    def describe(self) -> str:
        name = MODEL_LABELS.get(self.model, self.model)
        if not self.validation_count:
            return f"{name}：没有留出验证集，只能信拟合残差"
        return (f"{name}：留出验证 {self.validation_count} 点，"
                f"最大偏差 {self.max_error:.1f}px、平均 {self.mean_error:.1f}px")


def translation_model(offsets: list[tuple[float, float]]) -> tuple[float, float]:
    """各点偏差的中位数——比平均抗离群。"""
    if not offsets:
        return 0.0, 0.0
    xs = sorted(dx for dx, _ in offsets)
    ys = sorted(dy for _, dy in offsets)
    mid = len(xs) // 2
    if len(xs) % 2:
        return xs[mid], ys[mid]
    return (xs[mid - 1] + xs[mid]) / 2.0, (ys[mid - 1] + ys[mid]) / 2.0


def _spread(values: list[float]) -> float:
    """中位绝对偏差（MAD）：抗离群版的"散度"。"""
    if not values:
        return 0.0
    med = sorted(values)[len(values) // 2]
    return sorted(abs(v - med) for v in values)[len(values) // 2]


def _corr(a: list[float], b: list[float]) -> float:
    """皮尔逊相关系数；任一列为常数时返回 0（说明"没关系"）。"""
    n = len(a)
    if n < 3:
        return 0.0
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((v - ma) ** 2 for v in a)
    vb = sum((v - mb) ** 2 for v in b)
    if va <= 1e-9 or vb <= 1e-9:
        return 0.0
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


@dataclass
class Diagnosis:
    """偏差形态的诊断结论。"""

    kind: str                  # negligible / translation / gradient / outlier
    title: str
    detail: str
    offsets: list[tuple[str, float, float]] = field(default_factory=list)

    def describe(self) -> str:
        return f"{self.title}：{self.detail}"


def _offsets(anchors: list[Anchor], old_size, new_size) -> list[tuple[str, float, float, float, float]]:
    """比例公式下的偏差：``(文字, 旧x, 旧y, dx, dy)``。"""
    old_w, old_h = max(1, old_size[0]), max(1, old_size[1])
    sx = max(1, new_size[0]) / old_w
    sy = max(1, new_size[1]) / old_h
    out = []
    for anchor in anchors:
        if not anchor.text or not anchor.has_old:
            continue
        px, py = anchor.old_x * sx, anchor.old_y * sy
        out.append((anchor.text, float(anchor.old_x), float(anchor.old_y),
                    anchor.new_x - px, anchor.new_y - py))
    return out


def diagnose(anchors: list[Anchor], old_size, new_size) -> Diagnosis:
    """看偏差的**形态**，判断画面属于哪种变化。

    这是"该用哪个算法"的真正答案：不是让用户选，而是量出来是什么形态，
    就自动用对应的模型。

    判断顺序有讲究：**先看离群点**。中位数和散度都是抗离群的，
    只有一两个按钮乱跑时，它们看起来仍然"同向同量"——会被误判成平移。
    """
    data = _offsets(anchors, old_size, new_size)
    if not data:
        return Diagnosis("negligible", "没有可用的锚点",
                         "每个锚点都要有「旧画面位置」和「新画面位置」才能算偏差")
    mags = [math.hypot(dx, dy) for _, _, _, dx, dy in data]
    offsets = [(t, dx, dy) for t, _, _, dx, dy in data]
    if max(mags) <= NEGLIGIBLE_PX:
        return Diagnosis("negligible", "比例公式已经够准",
                         f"最大偏差 {max(mags):.1f}px（取整量级），不用换算法", offsets)

    rel_x = [d[1] for d in data]
    rel_y = [d[2] for d in data]
    dx_list = [d[3] for d in data]
    dy_list = [d[4] for d in data]
    mag_list = mags
    spread_x = _spread(dx_list)
    spread_y = _spread(dy_list)
    # 偏差是否随位置变化（梯度）？相关系数高就是成梯度的
    grad = max(abs(_corr(rel_x, dx_list)), abs(_corr(rel_y, dy_list)))

    # 1) 离群点：比"整体偏差中位数"大得多的点
    typical = sorted(mag_list)[len(mag_list) // 2]
    limit = max(OUTLIER_FLOOR_PX, typical * OUTLIER_FACTOR)
    rogues = [d for d in data if math.hypot(d[3], d[4]) > limit]
    if rogues:
        names = "、".join(d[0] for d in rogues)
        return Diagnosis(
            "outlier", "个别按钮自己动了",
            f"整体偏差中位数 {typical:.1f}px，但这几个超出 {limit:.1f}px：{names}"
            f"——整块共用一个公式容易点错，这几个按钮要单独识别", offsets)

    # 2) 成梯度：偏差随位置变大 → 缩放/间距变了
    if len(data) >= MIN_AFFINE_ANCHORS and grad >= 0.8 and spread_x + spread_y >= 2.0:
        worst = max(data, key=lambda d: math.hypot(d[3], d[4]))
        return Diagnosis(
            "gradient", "偏差随位置变化（成梯度）",
            f"偏差与位置的相关系数 {grad:.2f}，说明缩放/间距变了，"
            f"不是整体平移；最大偏差 {math.hypot(worst[3], worst[4]):.1f}px（{worst[0]}）",
            offsets)

    # 3) 同向同量：整体平移
    if spread_x <= TRANSLATION_SPREAD_PX and spread_y <= TRANSLATION_SPREAD_PX:
        med_x, med_y = translation_model([(d[3], d[4]) for d in data])
        return Diagnosis(
            "translation", "整块菜单整体平移",
            f"各点偏差同向同量（散度 x±{spread_x:.1f}、y±{spread_y:.1f}px），"
            f"统一加 ({med_x:+.1f}, {med_y:+.1f}) 即可", offsets)

    worst = max(data, key=lambda d: math.hypot(d[3], d[4]))
    worst_mag = math.hypot(worst[3], worst[4])
    return Diagnosis(
        "outlier", "个别按钮自己动了",
        f"偏差散度 x±{spread_x:.1f}、y±{spread_y:.1f}px，最大 {worst_mag:.1f}px"
        f"（{worst[0]}）——整块共用一个公式容易点错，这几个按钮要单独识别", offsets)


def _split_validation(anchors: list[Anchor], ratio: float = 0.3) -> tuple[list[Anchor], list[Anchor]]:
    """按顺序**均匀**留出验证点：不能把聚在一起的点全拿去拟合。"""
    usable = [a for a in anchors if a.text and a.has_old]
    if len(usable) < 4:
        return usable, []
    hold = max(1, int(round(len(usable) * ratio)))
    step = len(usable) / hold
    held_index = {int(i * step) for i in range(hold)}
    fit = [a for i, a in enumerate(usable) if i not in held_index]
    val = [a for i, a in enumerate(usable) if i in held_index]
    return fit, val


def _model_translation(anchors: list[Anchor], old_size, new_size) -> Affine:
    model = Affine.proportional(*old_size, *new_size)
    med_x, med_y = translation_model(
        [(dx, dy) for _, _, _, dx, dy in _offsets(anchors, old_size, new_size)])
    model.c += med_x
    model.f += med_y
    model.note = f"比例 + 整体平移({med_x:+.1f}, {med_y:+.1f})"
    return model


def _fit(method: str, fit_set: list[Anchor], old_size, new_size) -> Affine:
    if method == "translation":
        return _model_translation(fit_set, old_size, new_size)
    if method == "affine":
        pairs = [(float(a.old_x), float(a.old_y), float(a.new_x), float(a.new_y))
                 for a in fit_set]
        solved = solve_affine(pairs)
        if solved is not None:
            return solved
        return Affine.proportional(*old_size, *new_size)
    return Affine.proportional(*old_size, *new_size)


def _errors(model: Affine, val_set: list[Anchor]) -> list[float]:
    out = []
    for anchor in val_set:
        px, py = model.apply(float(anchor.old_x), float(anchor.old_y))
        out.append(math.hypot(anchor.new_x - px, anchor.new_y - py))
    return out


def _outliers(model: Affine, fit_set: list[Anchor]) -> list[str]:
    """拟合完还留在残差外面的点，就是"自己动了"的按钮。"""
    errs = [(a.text, e) for a, e in
            ((a, math.hypot(*(v - w for v, w in zip(
                (a.new_x, a.new_y), model.apply(float(a.old_x), float(a.old_y))))))
             for a in fit_set)]
    if len(errs) < MIN_AFFINE_ANCHORS + 1:
        return []
    med = sorted(e for _, e in errs)[len(errs) // 2]
    limit = max(OUTLIER_FLOOR_PX, med * OUTLIER_FACTOR)
    return [t for t, e in errs if e > limit]


def choose_model(anchors: list[Anchor], old_size, new_size) -> tuple[str, Affine, list[FitResult], Diagnosis]:
    """在比例 / 平移 / 仿射 里挑一个，**用留出的锚点比最大误差**。

    返回 ``(选中模型名, 换算函数, 全部候选的得分, 诊断)``。
    候选得分按"最大误差优先"排序——一个偏远按钮不能被平均掉。
    """
    diag = diagnose(anchors, old_size, new_size)
    usable = [a for a in anchors if a.text and a.has_old]
    fit_set, val_set = _split_validation(usable)

    results: list[FitResult] = []
    for method in ("proportional", "translation", "affine"):
        model = _fit(method, fit_set, old_size, new_size)
        if method == "affine" and model.solved_with == 0 and not val_set:
            # 锚点太少、解不出仿射，和比例一样，不必列成候选
            continue
        errors = _errors(model, val_set)
        results.append(FitResult(method, model, len(val_set), errors))

    if not results:
        model = Affine.proportional(*old_size, *new_size)
        return "proportional", model, [], diag

    ranked = sorted(results, key=lambda r: r.score())
    best = ranked[0]
    # 过拟合闸门：赢家自己没能通过残差检查，就不能信它
    if best.model != "proportional" and best.calibrated.max_residual > AFFINE_MAX_RESIDUAL_PX \
            and best.calibrated.residuals:
        return "proportional", Affine.proportional(*old_size, *new_size,
                                                  "候选模型残差过大，退回纯比例"), ranked, diag
    # 离群闸门：留着"自己动了"的按钮，就不能整体换算
    if best.model != "proportional" and _outliers(best.calibrated, fit_set):
        diag2 = diag
        diag2.detail += "；拟合后仍有按钮残差超出，建议单独识别：" + \
                        "、".join(_outliers(best.calibrated, fit_set))
        return "proportional", Affine.proportional(*old_size, *new_size,
                                                  "个别按钮自己动了，退回纯比例"), ranked, diag2
    return best.model, best.calibrated, ranked, diag


def report(anchors: list[Anchor], old_size, new_size) -> str:
    """给用户看的一段结论：诊断 + 各候选的误差 + 最终选谁。"""
    name, model, ranked, diag = choose_model(anchors, old_size, new_size)
    lines = [diag.describe()]
    for item in ranked:
        mark = "←选中" if item.model == name else ""
        lines.append("  " + item.describe() + (" " + mark if mark else ""))
    lines.append("最终：" + MODEL_LABELS.get(name, name))
    if model.note:
        lines.append("  " + model.note)
    return "\n".join(lines)


def reuse_saved(anchors: list[Anchor], old_size, new_size) -> Affine | None:
    """把**存下来的锚点**直接套到这一对新尺寸上，没有任何交互。

    用户标定过一次之后，锚点记的就是"这个按钮在旧画面和新画面各在哪"。
    下次再改分辨率，只要解得出、解出来还站得住，就直接用，不用重新点。

    什么时候**不许**复用（返回 ``None``，让调用方退回真标定或纯比例）：

    * 带旧坐标的锚点不足 3 个——那就退化成纯比例了，不如老实走比例；
    * 解出来的仍然是纯比例（锚点共线等）；
    * 残差超过阈值——说明画面不是整体动的，这条公式会把按钮点歪。

    **宁可让用户再点一次，也不要拿站不住的公式冒充实测。**
    """
    usable = [a for a in anchors if a.text and a.has_old]
    if len(usable) < MIN_AFFINE_ANCHORS:
        return None
    o = (int(old_size[0]), int(old_size[1]))
    n = (int(new_size[0]), int(new_size[1]))
    if o == n:
        return None
    model = calibrate(usable, o, n)
    if not model.is_usable() or model.solved_with == 0:
        return None
    return model
