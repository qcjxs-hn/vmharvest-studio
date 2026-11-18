"""矢量流程/示意图绘制：帮助页用，不依赖任何图片文件。

每个函数返回一个 QPixmap，内部分辨率按设备比例放大，保证高分屏下不糊。
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)

from . import themes


def _canvas(width: int, height: int) -> tuple[QPixmap, QPainter, float]:
    ratio = 2
    pix = QPixmap(int(width * ratio), int(height * ratio))
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    return pix, painter, ratio


def _palette(name: str = "midnight") -> dict[str, str]:
    return themes.theme(name).palette


def _box(painter: QPainter, rect: QRectF, text: str, color: str, *,
         filled: bool = False, text_color: str = "#E8EEF9", size: int = 12,
         bold: bool = True, radius: float = 9.0) -> None:
    """画一个圆角节点。"""
    base = QColor(color)
    if filled:
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0.0, base.lighter(112))
        grad.setColorAt(1.0, base.darker(115))
        painter.setBrush(grad)
        painter.setPen(Qt.NoPen)
    else:
        fill = QColor(base)
        fill.setAlpha(38)
        painter.setBrush(fill)
        border = QColor(base)
        border.setAlpha(200)
        painter.setPen(QPen(border, 1.4))
    painter.drawRoundedRect(rect, radius, radius)

    font = QFont(painter.font())
    font.setPixelSize(size)
    font.setBold(bold)
    painter.setFont(font)
    if filled:
        painter.setPen(QColor(text_color))
    else:
        painter.setPen(base.lighter(140))
    painter.drawText(rect, Qt.AlignCenter, text)


def _arrow(painter: QPainter, start: QPointF, end: QPointF, color: str,
           width: float = 1.8, dashed: bool = False) -> None:
    pen = QPen(QColor(color), width, Qt.DashLine if dashed else Qt.SolidLine,
               Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    path = QPainterPath(start)
    if abs(start.x() - end.x()) > 1 and abs(start.y() - end.y()) > 1:
        # 折线：先竖后横
        mid_y = (start.y() + end.y()) / 2
        path.lineTo(QPointF(start.x(), mid_y))
        path.lineTo(QPointF(end.x(), mid_y))
    path.lineTo(end)
    painter.drawPath(path)

    # 箭头
    painter.setBrush(QColor(color))
    painter.setPen(Qt.NoPen)
    head = 6.0
    direction = "down" if end.y() >= start.y() else "up"
    path2 = QPainterPath()
    path2.moveTo(end)
    if direction == "down":
        path2.lineTo(end.x() - head, end.y() - head)
        path2.lineTo(end.x() + head, end.y() - head)
    else:
        path2.lineTo(end.x() - head, end.y() + head)
        path2.lineTo(end.x() + head, end.y() + head)
    path2.closeSubpath()
    painter.drawPath(path2)
    painter.setBrush(Qt.NoBrush)


def _caption(painter: QPainter, x: float, y: float, text: str, color: str,
             size: int = 11, bold: bool = False) -> None:
    font = QFont(painter.font())
    font.setPixelSize(size)
    font.setBold(bold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(QPointF(x, y), text)


def _title(painter: QPainter, text: str, palette: dict[str, str], width: int) -> float:
    font = QFont(painter.font())
    font.setPixelSize(13)
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor(palette["text"]))
    painter.drawText(QRectF(18, 10, width - 36, 20), Qt.AlignLeft | Qt.AlignVCenter, text)
    return 40.0


# ---------------------------------------------------------------------------
# 图 1：整体工作流（配 → 拖 → 发）
# ---------------------------------------------------------------------------
def workflow_diagram(width: int = 760) -> QPixmap:
    p = _palette()
    height = 250
    pix, painter, _ = _canvas(width, height)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(p["bg2"]))
    painter.drawRoundedRect(QRectF(0, 0, width, height), 12, 12)

    y = _title(painter, "整体流程：配一次，推到各处", p, width)

    nodes = [
        ("游戏", "包名 / 分辨率\n推进序列", "#5B8DEF"),
        ("键位映射", "名字 → 坐标\n(keymap)", "#F59E0B"),
        ("流程编排", "积木拖进流程\n换顺序", "#7B61FF"),
        ("校验", "有 error\n不准推", "#22D3EE"),
        ("推送", "app / exe\n调度器 / 键位", "#22C55E"),
    ]
    box_w, box_h, gap = 124, 62, 22
    total = len(nodes) * box_w + (len(nodes) - 1) * gap
    start_x = (width - total) / 2
    first_center: QPointF | None = None
    last_center: QPointF | None = None
    box_bottom = y + 26 + box_h
    for index, (label, sub, color) in enumerate(nodes):
        x = start_x + index * (box_w + gap)
        rect = QRectF(x, y + 26, box_w, box_h)
        _box(painter, rect, label, color, filled=True, size=13)
        center = QPointF(rect.center().x(), rect.center().y())
        if first_center is None:
            first_center = center
        last_center = QPointF(rect.center().x(), rect.center().y())
        font = QFont(painter.font())
        font.setPixelSize(10)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QColor(p["muted"]))
        painter.drawText(QRectF(x - 6, rect.bottom() + 6, box_w + 12, 34),
                         Qt.AlignHCenter | Qt.AlignTop, sub)
        if index:
            # 前一个方块的右边 → 当前方块的左边
            prev_right = x - gap
            _arrow(painter, QPointF(prev_right + 3, center.y()),
                   QPointF(x - 3, center.y()), p["line_hi"], width=2.0)

    assert first_center is not None and last_center is not None
    # 推送之后散到四个去处
    out_y = box_bottom + 56
    outs = [("手机 app", "#22C55E"), ("桌面 exe", "#5B8DEF"),
            ("调度器/云手机", "#22D3EE"), ("模拟器键位", "#F59E0B")]
    out_w, out_gap = 150, 14
    out_total = len(outs) * out_w + (len(outs) - 1) * out_gap
    out_start = max(16, min(last_center.x() - out_total / 2, width - out_total - 16))
    bus_top = out_y - 14
    # 竖线：从"推送"底部下来到横向母线
    painter.setPen(QPen(QColor(p["line_hi"]), 1.8))
    painter.drawLine(QPointF(last_center.x(), box_bottom + 34), QPointF(last_center.x(), bus_top))
    # 横向母线
    painter.drawLine(QPointF(out_start + out_w / 2, bus_top),
                     QPointF(out_start + out_total - out_w / 2, bus_top))
    for index, (label, color) in enumerate(outs):
        x = out_start + index * (out_w + out_gap)
        rect = QRectF(x, out_y, out_w, 34)
        _box(painter, rect, label, color, filled=False, size=11)
        _arrow(painter, QPointF(rect.center().x(), bus_top),
               QPointF(rect.center().x(), out_y - 2), p["line_hi"], width=1.4)

    painter.end()
    return pix


# ---------------------------------------------------------------------------
# 图 2：拖拽换顺序（流程编排的核心交互）
# ---------------------------------------------------------------------------
def drag_diagram(width: int = 760) -> QPixmap:
    p = _palette()
    height = 236
    pix, painter, _ = _canvas(width, height)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(p["bg2"]))
    painter.drawRoundedRect(QRectF(0, 0, width, height), 12, 12)
    y = _title(painter, "拖拽换顺序：拖到上半 → 插到它前面；拖到空白 → 追加到末尾", p, width)

    cards = [("01", "背包", "#5B8DEF"), ("02", "关闭面板", "#64748B"),
             ("03", "外观", "#EC4899")]
    card_w, card_h = 200, 40
    left = 40
    positions = [y + 20, y + 74, y + 128]
    for index, ((num, label, color), cy) in enumerate(zip(cards, positions)):
        rect = QRectF(left, cy, card_w, card_h)
        _box(painter, rect, f"{num}   {label}", color, filled=False, size=12)
        _caption(painter, rect.left() + 10, rect.top() + 14, "", p["muted"])

    # 拖动中的卡片（半透明、跟随鼠标位置）
    ghost = QRectF(left + 216, y + 60, card_w, card_h)
    painter.setOpacity(0.55)
    _box(painter, ghost, "02   关闭面板", "#64748B", filled=True, size=12)
    painter.setOpacity(1.0)
    _caption(painter, ghost.left() + 4, ghost.top() - 8, "正在拖动…", p["muted"], size=10)

    # 插入指示线（插到 03 前面）
    line_y = positions[2] - 6
    grad = QLinearGradient(left, line_y, left + card_w, line_y)
    grad.setColorAt(0.0, QColor("#22D3EE"))
    grad.setColorAt(1.0, QColor("#7B61FF"))
    painter.setBrush(grad)
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(QRectF(left, line_y, card_w, 3), 1.5, 1.5)
    painter.setBrush(QColor("#22D3EE"))
    painter.drawEllipse(QPointF(left + 2, line_y + 1.5), 3.5, 3.5)
    _caption(painter, left + card_w + 10, line_y + 8, "插入指示线", "#22D3EE", size=10, bold=True)

    # 右侧说明
    rx = left + card_w + 240
    tips = [
        ("拖积木进流程", "从左栏积木库拖到中间的虚线框", "#7B61FF"),
        ("换顺序", "按住卡片上下拖，或点卡片右侧 ↑ ↓", "#22C55E"),
        ("临时禁用", "点 × ，该步保留但不执行", "#F59E0B"),
        ("编辑这一步", "双击卡片打开积木编辑器", "#22D3EE"),
    ]
    for index, (head, body, color) in enumerate(tips):
        ty = y + 24 + index * 40
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(QRectF(rx, ty + 2, 3, 28), 1.5, 1.5)
        _caption(painter, rx + 12, ty + 12, head, p["text"], size=11, bold=True)
        _caption(painter, rx + 12, ty + 27, body, p["muted"], size=10)

    painter.end()
    return pix


# ---------------------------------------------------------------------------
# 图 3：发布包结构（latest.json + flow.json）
# ---------------------------------------------------------------------------
def release_diagram(width: int = 760) -> QPixmap:
    p = _palette()
    height = 250
    pix, painter, _ = _canvas(width, height)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(p["bg2"]))
    painter.drawRoundedRect(QRectF(0, 0, width, height), 12, 12)
    y = _title(painter, "脚本热更包：app 只认 latest.json，校验通过才替换", p, width)

    # 左侧：目录树
    tree_x, tree_y = 28, y + 12
    _caption(painter, tree_x, tree_y + 10, "releases/", p["text"], size=12, bold=True)
    lines = [
        ("latest.json", "唯一入口（原子替换）", "#22C55E"),
        ("2026.11.16.1/", "旧版本，保留可回滚", "#8B9AB5"),
        ("2026.11.16.2/", "当前版本", "#7B61FF"),
        ("  flow.json", "脚本本体（schema 2）", "#22D3EE"),
    ]
    for index, (name, note, color) in enumerate(lines):
        ly = tree_y + 30 + index * 26
        indent = 14 if name.startswith("  ") else 0
        painter.setBrush(QColor(color))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(QRectF(tree_x + indent, ly - 8, 6, 6), 1.5, 1.5)
        _caption(painter, tree_x + indent + 14, ly, name.strip(), p["text"], size=11, bold=True)
        _caption(painter, tree_x + 180, ly, note, p["muted"], size=10)

    # 右侧：app 的校验步骤
    steps = [
        ("GET latest.json", "#22D3EE"),
        ("比对 version", "#22D3EE"),
        ("下载 flow.json", "#5B8DEF"),
        ("size + sha256 校验", "#F59E0B"),
        ("原子替换 / 失败保留旧版", "#22C55E"),
    ]
    sx, sy, sw, sh, sgap = 470, y + 16, 230, 30, 12
    for index, (label, color) in enumerate(steps):
        rect = QRectF(sx, sy + index * (sh + sgap), sw, sh)
        _box(painter, rect, label, color, filled=False, size=11)
        if index:
            _arrow(painter, QPointF(rect.center().x(), rect.top() - sgap + 1),
                   QPointF(rect.center().x(), rect.top() - 2), p["line_hi"], width=1.2)

    painter.end()
    return pix


# ---------------------------------------------------------------------------
# 图 4：两种发键方式（key-post vs key-window）
# ---------------------------------------------------------------------------
def sendmethod_diagram(width: int = 760) -> QPixmap:
    p = _palette()
    height = 210
    pix, painter, _ = _canvas(width, height)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(p["bg2"]))
    painter.drawRoundedRect(QRectF(0, 0, width, height), 12, 12)
    y = _title(painter, "两种发键方式：追求并发用 key-post，要求真正键盘用 key-window", p, width)

    halves = [
        ("key-post", "#22C55E", "PostMessage 定向投递",
         ["不抢焦点 → 多开可并发", "ESC/Backspace 等自动退回 SendInput", "个别游戏只认真实键盘时不响应"]),
        ("key-window", "#5B8DEF", "SendInput 真实键盘",
         ["需要窗口前台 + 键盘焦点", "多开要轮流抢焦点（时分复用）", "最接近真人按键"]),
    ]
    half_w = (width - 3 * 20) / 2
    for index, (name, color, sub, bullets) in enumerate(halves):
        hx = 20 + index * (half_w + 20)
        rect = QRectF(hx, y + 10, half_w, 34)
        _box(painter, rect, f"{name} — {sub}", color, filled=True, size=12)
        for bi, bullet in enumerate(bullets):
            by = y + 62 + bi * 26
            painter.setBrush(QColor(color))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QPointF(hx + 6, by - 4), 2.5, 2.5)
            _caption(painter, hx + 16, by, bullet, p["muted"], size=10)

    painter.end()
    return pix
