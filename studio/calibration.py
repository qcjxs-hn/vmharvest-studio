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
