"""视觉主题：QSS 样式表和矢量图标。

颜色取自同一套色板，保证界面、流程卡片、按键徽章、状态色是一家人：

    midnight（默认）  深蓝黑 + 靛紫强调
    graphite         中性深灰 + 青绿强调
    daylight         浅色 + 蓝紫强调
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QIcon, QLinearGradient, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import QProxyStyle, QStyle


class StudioStyle(QProxyStyle):
    """让 Qt 自建的下拉框（如 QInputDialog）也把滚轮交给外层。"""

    def styleHint(self, hint, option=None, widget=None, returnData=None):  # noqa: N802
        if hint == QStyle.StyleHint.SH_ComboBox_AllowWheelScrolling:
            return 0
        return super().styleHint(hint, option, widget, returnData)

# ---------------------------------------------------------------------------
# 色板
# ---------------------------------------------------------------------------
PALETTE = {
    "bg": "#0B0F17",
    "bg2": "#0E1420",
    "panel": "#131A28",
    "panel2": "#18202F",
    "card": "#1B2434",
    "card_hi": "#222D40",
    "line": "#243044",
    "line_hi": "#33425C",
    "text": "#E8EEF9",
    "muted": "#8B9AB5",
    "dim": "#5D6B85",
    "accent": "#7B61FF",
    "accent2": "#5B8DEF",
    "cyan": "#22D3EE",
    "green": "#22C55E",
    "amber": "#F59E0B",
    "red": "#EF4444",
    "pink": "#EC4899",
}

ACCENTS = ["#7B61FF", "#5B8DEF", "#22D3EE", "#22C55E", "#F59E0B", "#EC4899", "#EF4444", "#A855F7"]

KIND_COLORS = {
    "press": "#7B61FF",
    "ocr": "#22D3EE",
    "coords": "#F59E0B",
    "key": "#22C55E",
    "id": "#EC4899",
}


@dataclass(frozen=True)
class Theme:
    name: str
    palette: dict[str, str]

    def color(self, key: str, fallback: str = "#FFFFFF") -> str:
        return self.palette.get(key, fallback)

    def qcolor(self, key: str, alpha: int = 255) -> QColor:
        color = QColor(self.color(key))
        color.setAlpha(alpha)
        return color


THEMES: dict[str, Theme] = {
    "midnight": Theme("midnight", PALETTE),
    "graphite": Theme("graphite", {**PALETTE, "bg": "#0C0D10", "bg2": "#101216",
                                   "panel": "#16181D", "panel2": "#1B1E24",
                                   "card": "#1F232A", "card_hi": "#262B33",
                                   "line": "#2A2F38", "accent": "#14B8A6",
                                   "accent2": "#0EA5E9", "text": "#EEF1F5"}),
    "daylight": Theme("daylight", {**PALETTE, "bg": "#F4F6FB", "bg2": "#EDF0F7",
                                   "panel": "#FFFFFF", "panel2": "#F7F9FD",
                                   "card": "#FFFFFF", "card_hi": "#F1F4FB",
                                   "line": "#E2E8F2", "line_hi": "#CBD5E5",
                                   "text": "#111827", "muted": "#5B6B85",
                                   "dim": "#8B98AD", "accent": "#5B54E8",
                                   "accent2": "#3B82F6"}),
}


def theme(name: str = "midnight") -> Theme:
    return THEMES.get(name, THEMES["midnight"])


# ---------------------------------------------------------------------------
# QSS
# ---------------------------------------------------------------------------
def stylesheet(theme_name: str = "midnight", scale: float = 1.0) -> str:
    """整份样式表。``scale`` 用于高 DPI 下统一放大圆角与内边距。"""

    p = theme(theme_name).palette
    icons = Path(__file__).with_name("icons").as_posix()
    r = lambda v: max(1, int(round(v * scale)))  # noqa: E731
    light = theme_name == "daylight"
    shadow = "rgba(0,0,0,0.35)" if not light else "rgba(15,23,42,0.10)"

    return f"""
* {{
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", "Noto Sans CJK SC", sans-serif;
    font-size: {r(13)}px;
    color: {p['text']};
    outline: none;
}}
QMainWindow, QDialog, #Root {{ background: {p['bg']}; }}
#Sidebar {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                stop:0 {p['panel']}, stop:1 {p['bg2']});
    border-right: 1px solid {p['line']};
}}
#SidebarBrand {{ padding: {r(18)}px {r(16)}px {r(10)}px {r(18)}px; }}
#BrandTitle {{ font-size: {r(17)}px; font-weight: 700; letter-spacing: 0.3px; }}
#BrandSub {{ color: {p['dim']}; font-size: {r(11)}px; }}

QPushButton#NavItem {{
    background: transparent; border: none; border-radius: {r(10)}px;
    padding: {r(10)}px {r(12)}px; text-align: left; color: {p['muted']};
    font-size: {r(13)}px;
}}
QPushButton#NavItem:hover {{ background: {p['panel2']}; color: {p['text']}; }}
QPushButton#NavItem:checked {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {_alpha(p['accent'], 0.30)}, stop:1 {_alpha(p['accent'], 0.06)});
    color: {p['text']}; font-weight: 600;
    border-left: 3px solid {p['accent']};
}}

#TopBar {{ background: transparent; border-bottom: 1px solid {p['line']}; }}
#PageTitle {{ font-size: {r(20)}px; font-weight: 700; }}
#PageSub {{ color: {p['muted']}; font-size: {r(12)}px; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QSlider#InputPace::groove:horizontal {{
    height: {r(5)}px; border-radius: {r(2)}px; background: {p['line_hi']};
}}
QSlider#InputPace::sub-page:horizontal {{
    background: {p['accent']}; border-radius: {r(2)}px;
}}
QSlider#InputPace::handle:horizontal {{
    background: {p['accent']}; border: 1px solid {p['bg']}; border-radius: {r(7)}px;
    width: {r(13)}px; margin: -{r(5)}px 0;
}}
QSlider#InputPace::handle:horizontal:focus {{ border-color: {p['text']}; }}
QScrollBar:vertical {{
    background: {p['card']}; width: {r(14)}px; margin: 0;
    border-radius: {r(7)}px;
}}
QScrollBar::handle:vertical {{
    background: {p['line_hi']}; border-radius: {r(5)}px; min-height: {r(36)}px;
    margin: {r(2)}px;
}}
QScrollBar::handle:vertical:hover {{ background: {p['accent']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QScrollBar:horizontal {{
    background: {p['card']}; height: {r(14)}px; margin: 0;
    border-radius: {r(7)}px;
}}
QScrollBar::handle:horizontal {{
    background: {p['line_hi']}; border-radius: {r(5)}px; min-width: {r(36)}px;
    margin: {r(2)}px;
}}
QScrollBar::handle:horizontal:hover {{ background: {p['accent']}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
}}

#Card {{
    background: {p['card']}; border: 1px solid {p['line']}; border-radius: {r(14)}px;
}}
#Card:hover {{ border: 1px solid {p['line_hi']}; }}
#CardTitle {{ font-size: {r(14)}px; font-weight: 600; }}
#CardSub {{ color: {p['muted']}; font-size: {r(12)}px; }}
#Muted {{ color: {p['muted']}; }}
#Dim {{ color: {p['dim']}; font-size: {r(11)}px; }}
#Mono {{ font-family: "Cascadia Code", "Consolas", "JetBrains Mono", monospace;
         font-size: {r(12)}px; color: {p['muted']}; }}

QPushButton {{
    background: {p['panel2']}; border: 1px solid {p['line_hi']};
    border-radius: {r(9)}px; padding: {r(7)}px {r(14)}px; color: {p['text']};
}}
QPushButton:hover {{ background: {p['card_hi']}; border-color: {p['accent2']}; }}
QPushButton:pressed {{ background: {p['panel']}; }}
QPushButton:disabled {{ color: {p['dim']}; border-color: {p['line']}; background: transparent; }}
QPushButton#Primary {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {p['accent']}, stop:1 {p['accent2']});
    border: none; color: #FFFFFF; font-weight: 600;
    padding: {r(9)}px {r(20)}px;
}}
QPushButton#Primary:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {_lighten(p['accent'], 0.12)}, stop:1 {_lighten(p['accent2'], 0.12)}); }}
QPushButton#Primary:disabled {{ background: {p['line']}; color: {p['dim']}; }}
QPushButton#Ghost, QPushButton#Compact {{ background: transparent; border: 1px solid {p['line_hi']}; }}
QPushButton#Ghost:hover, QPushButton#Compact:hover {{ background: {p['panel2']}; }}
QPushButton#Compact {{ padding: {r(2)}px {r(8)}px; }}
QPushButton#Danger {{ background: transparent; border: 1px solid {_alpha(p['red'], 0.55)};
                      color: {p['red']}; }}
QPushButton#Danger:hover {{ background: {_alpha(p['red'], 0.12)}; }}
QPushButton#Chip {{
    background: {p['panel2']}; border: 1px solid {p['line']}; border-radius: {r(14)}px;
    padding: {r(5)}px {r(13)}px; color: {p['muted']};
}}
QPushButton#Chip:hover {{ border-color: {p['accent']}; color: {p['text']}; }}
QPushButton#Chip:checked {{
    background: {_alpha(p['accent'], 0.20)}; border-color: {p['accent']}; color: {p['text']};
}}

QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {p['panel2']}; border: 1px solid {p['line']}; border-radius: {r(8)}px;
    padding: {r(6)}px {r(9)}px; selection-background-color: {_alpha(p['accent'], 0.45)};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus,
QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {p['accent']}; }}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {p['line_hi']};
}}
QLineEdit:disabled, QSpinBox:disabled {{ color: {p['dim']}; }}
QComboBox::drop-down {{
    border: none; width: {r(20)}px; margin-right: {r(2)}px;
    subcontrol-origin: padding; subcontrol-position: center right;
}}
QComboBox::down-arrow {{
    image: url("{icons}/chevron-down.svg"); width: {r(12)}px; height: {r(8)}px;
}}
QComboBox QAbstractItemView {{
    background: {p['panel']}; border: 1px solid {p['line_hi']}; border-radius: {r(8)}px;
    padding: {r(4)}px; selection-background-color: {_alpha(p['accent'], 0.30)};
    outline: none;
}}
QSpinBox, QDoubleSpinBox {{ padding-right: {r(24)}px; }}
/* Qt 默认将上下按钮各分半高。百分比高度在 QSS 中会被读成固定像素。 */
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border; subcontrol-position: top right;
    width: {r(22)}px; border: none; border-left: 1px solid {p['line']};
    background: transparent; border-top-right-radius: {r(8)}px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; subcontrol-position: bottom right;
    width: {r(22)}px; border: none; border-left: 1px solid {p['line']};
    background: transparent; border-bottom-right-radius: {r(8)}px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {_alpha(p['accent'], 0.25)};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{icons}/chevron-up.svg"); width: {r(12)}px; height: {r(8)}px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{icons}/chevron-down.svg"); width: {r(12)}px; height: {r(8)}px;
}}

QCheckBox {{ spacing: {r(8)}px; color: {p['text']}; }}
QCheckBox::indicator {{
    width: {r(16)}px; height: {r(16)}px; border-radius: {r(5)}px;
    border: 1px solid {p['line_hi']}; background: {p['panel2']};
}}
QCheckBox::indicator:checked {{ background: {p['accent']}; border-color: {p['accent']}; }}
QCheckBox#ToggleSwitch::indicator {{
    width: {r(30)}px; height: {r(16)}px; border-radius: {r(8)}px;
}}
QCheckBox#ToggleSwitch::indicator:focus {{ border-color: {p['text']}; }}
QCheckBox::indicator:hover {{ border-color: {p['accent2']}; }}

QListWidget, QTreeWidget, QTableWidget, QListView, QTreeView {{
    background: transparent; border: none; outline: none;
}}
QListWidget::item, QTreeWidget::item {{ border-radius: {r(8)}px; padding: {r(3)}px; }}
QListWidget::item:hover, QTreeWidget::item:hover {{ background: {p['panel2']}; }}
QListWidget::item:selected, QTreeWidget::item:selected {{
    background: {_alpha(p['accent'], 0.22)}; color: {p['text']};
}}
QHeaderView::section {{
    background: {p['panel2']}; border: none; border-bottom: 1px solid {p['line']};
    padding: {r(7)}px {r(9)}px; color: {p['muted']}; font-size: {r(12)}px;
}}
QTableWidget {{ background: {p['card']}; alternate-background-color: {p['panel2']}; color: {p['text']};
    border: 1px solid {p['line']}; border-radius: {r(12)}px;
    gridline-color: {p['line']}; }}
QTableWidget::item {{ padding: {r(5)}px; }}
QTableWidget::item:selected {{ background: {_alpha(p['accent'], 0.25)}; }}
QTableWidget#OcrResultsTable::item:selected {{ background: {p['line_hi']}; color: {p['text']}; }}

QTabWidget::pane {{ border: 1px solid {p['line']}; border-radius: {r(12)}px;
    background: {p['panel']}; top: {r(-1)}px; }}
QTabBar::tab {{
    background: transparent; color: {p['muted']}; padding: {r(8)}px {r(16)}px;
    border-bottom: 2px solid transparent; margin-right: {r(4)}px;
}}
QTabBar::tab:hover {{ color: {p['text']}; }}
QTabBar::tab:selected {{ color: {p['text']}; border-bottom: 2px solid {p['accent']};
    font-weight: 600; }}

QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: {r(10)}px; }}
QSplitter::handle:hover {{ background: {_alpha(p['accent'], 0.25)}; border-radius: {r(5)}px; }}

#Separator {{ background: {p['line']}; max-height: 1px; min-height: 1px; border: none; }}

QToolTip {{
    background: {p['panel']}; color: {p['text']}; border: 1px solid {p['line_hi']};
    border-radius: {r(8)}px; padding: {r(6)}px {r(9)}px;
}}
QMenu {{
    background: {p['panel']}; border: 1px solid {p['line_hi']}; border-radius: {r(10)}px;
    padding: {r(6)}px;
}}
QMenu::item {{
    padding: {r(7)}px {r(26)}px {r(7)}px {r(30)}px; border-radius: {r(7)}px;
    color: {p['text']};
}}
QMenu::icon {{ left: {r(8)}px; }}
QMenu::item:selected {{ background: {_alpha(p['accent'], 0.28)}; color: {p['text']}; }}
QMenu::item:disabled {{ color: {p['dim']}; }}
QMenu::separator {{ height: 1px; background: {p['line']}; margin: {r(4)}px {r(8)}px; }}

QProgressBar {{
    background: {p['panel2']}; border: none; border-radius: {r(5)}px;
    height: {r(8)}px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{
    border-radius: {r(5)}px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                stop:0 {p['accent']}, stop:1 {p['cyan']});
}}

#LogView {{
    background: {p['bg2']}; border: 1px solid {p['line']}; border-radius: {r(10)}px;
    font-family: "Cascadia Code", "Consolas", monospace; font-size: {r(12)}px;
    color: {p['muted']}; padding: {r(10)}px;
}}
#Stage {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                stop:0 {p['bg2']}, stop:1 {p['bg']});
    border: 1px solid {p['line']}; border-radius: {r(14)}px;
}}
#Pill {{
    border-radius: {r(10)}px; padding: {r(2)}px {r(9)}px; font-size: {r(11)}px;
    font-weight: 600;
}}
#Banner {{
    border-radius: {r(10)}px; padding: {r(8)}px {r(12)}px; font-size: {r(12)}px;
}}
QStatusBar {{ background: {p['bg2']}; color: {p['dim']}; border-top: 1px solid {p['line']}; }}
QStatusBar::item {{ border: none; }}
QToolButton {{ background: transparent; border: none; border-radius: {r(7)}px; padding: {r(5)}px; }}
QToolButton:hover {{ background: {p['panel2']}; }}
QToolButton:checked {{ background: {_alpha(p['accent'], 0.25)}; }}
QGraphicsView {{ background: transparent; border: none; }}
"""


def _alpha(hex_color: str, factor: float) -> str:
    color = QColor(hex_color)
    return f"rgba({color.red()},{color.green()},{color.blue()},{factor:.3f})"


def _lighten(hex_color: str, amount: float) -> str:
    color = QColor(hex_color)
    return color.lighter(int(100 + amount * 100)).name()


# ---------------------------------------------------------------------------
# 矢量图标
# ---------------------------------------------------------------------------
_ICON_CACHE: dict[tuple[str, str, int], QIcon] = {}


def icon(name: str, color: str = "#E8EEF9", size: int = 20) -> QIcon:
    """按名字画一个线性图标，缓存后复用。

    全部走矢量绘制（不依赖任何字体字形），所以不会出现"缺字形变方块"。
    """
    key = (name, color, size)
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    ratio = 3
    pix = QPixmap(size * ratio, size * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color))
    pen.setWidthF(max(1.5, size * 0.085))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    _draw_glyph(painter, name, float(size))
    painter.end()
    result = QIcon(pix)
    _ICON_CACHE[key] = result
    return result


def _draw_glyph(p: QPainter, name: str, s: float) -> None:
    m = s * 0.16  # 外边距
    inner = s - 2 * m
    if name == "dashboard":
        p.drawRoundedRect(QRectF(m, m, inner * 0.44, inner * 0.44), 2, 2)
        p.drawRoundedRect(QRectF(m + inner * 0.56, m, inner * 0.44, inner * 0.44), 2, 2)
        p.drawRoundedRect(QRectF(m, m + inner * 0.56, inner * 0.44, inner * 0.44), 2, 2)
        p.drawRoundedRect(QRectF(m + inner * 0.56, m + inner * 0.56, inner * 0.44, inner * 0.44), 2, 2)
    elif name == "games":
        p.drawRoundedRect(QRectF(m, m + inner * 0.18, inner, inner * 0.64), s * 0.14, s * 0.14)
        p.drawLine(QPointF(m + inner * 0.26, s / 2), QPointF(m + inner * 0.42, s / 2))
        p.drawLine(QPointF(m + inner * 0.34, s / 2 - inner * 0.08), QPointF(m + inner * 0.34, s / 2 + inner * 0.08))
        p.drawPoint(QPointF(m + inner * 0.68, s / 2 - inner * 0.07))
        p.drawPoint(QPointF(m + inner * 0.80, s / 2 + inner * 0.05))
    elif name == "keyboard":
        p.drawRoundedRect(QRectF(m, m + inner * 0.22, inner, inner * 0.56), s * 0.10, s * 0.10)
        for i in range(3):
            for j in range(2):
                x = m + inner * (0.22 + i * 0.28)
                y = m + inner * (0.36 + j * 0.20)
                p.drawPoint(QPointF(x, y))
        p.drawLine(QPointF(m + inner * 0.30, m + inner * 0.66), QPointF(m + inner * 0.70, m + inner * 0.66))
    elif name == "flow":
        dots = [(m + inner * 0.12, m + inner * 0.16), (m + inner * 0.12, m + inner * 0.5),
                (m + inner * 0.12, m + inner * 0.84)]
        for cx, cy in dots:
            p.drawRoundedRect(QRectF(cx - inner * 0.08, cy - inner * 0.08, inner * 0.16, inner * 0.16), 2, 2)
        p.drawLine(QPointF(m + inner * 0.34, m + inner * 0.16), QPointF(s - m, m + inner * 0.16))
        p.drawLine(QPointF(m + inner * 0.34, m + inner * 0.5), QPointF(s - m - inner * 0.2, m + inner * 0.5))
        p.drawLine(QPointF(m + inner * 0.34, m + inner * 0.84), QPointF(s - m, m + inner * 0.84))
    elif name == "rocket":
        path = QPainterPath()
        path.moveTo(s * 0.5, m)
        path.cubicTo(s * 0.80, s * 0.34, s * 0.78, s * 0.58, s * 0.66, s * 0.70)
        path.lineTo(s * 0.34, s * 0.70)
        path.cubicTo(s * 0.22, s * 0.58, s * 0.20, s * 0.34, s * 0.5, m)
        p.drawPath(path)
        p.drawEllipse(QPointF(s * 0.5, s * 0.40), inner * 0.10, inner * 0.10)
        p.drawLine(QPointF(s * 0.38, s * 0.74), QPointF(s * 0.44, s * 0.88))
        p.drawLine(QPointF(s * 0.62, s * 0.74), QPointF(s * 0.56, s * 0.88))
    elif name == "settings":
        p.drawEllipse(QPointF(s / 2, s / 2), inner * 0.20, inner * 0.20)
        for i in range(8):
            angle = math.pi * 2 * i / 8
            x1 = s / 2 + math.cos(angle) * inner * 0.32
            y1 = s / 2 + math.sin(angle) * inner * 0.32
            x2 = s / 2 + math.cos(angle) * inner * 0.5
            y2 = s / 2 + math.sin(angle) * inner * 0.5
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    elif name == "plus":
        p.drawLine(QPointF(s / 2, m + inner * 0.1), QPointF(s / 2, s - m - inner * 0.1))
        p.drawLine(QPointF(m + inner * 0.1, s / 2), QPointF(s - m - inner * 0.1, s / 2))
    elif name == "play":
        path = QPainterPath()
        path.moveTo(s * 0.34, m + inner * 0.04)
        path.lineTo(s * 0.78, s / 2)
        path.lineTo(s * 0.34, s - m - inner * 0.04)
        path.closeSubpath()
        p.setBrush(p.pen().color())
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
    elif name == "check":
        path = QPainterPath()
        path.moveTo(m + inner * 0.06, s * 0.52)
        path.lineTo(s * 0.42, s - m - inner * 0.08)
        path.lineTo(s - m, m + inner * 0.10)
        p.drawPath(path)
    elif name == "close":
        p.drawLine(QPointF(m + inner * 0.12, m + inner * 0.12), QPointF(s - m - inner * 0.12, s - m - inner * 0.12))
        p.drawLine(QPointF(s - m - inner * 0.12, m + inner * 0.12), QPointF(m + inner * 0.12, s - m - inner * 0.12))
    elif name == "trash":
        p.drawLine(QPointF(m, m + inner * 0.22), QPointF(s - m, m + inner * 0.22))
        p.drawRect(QRectF(m + inner * 0.16, m + inner * 0.30, inner * 0.68, inner * 0.62))
        p.drawLine(QPointF(m + inner * 0.34, m + inner * 0.10), QPointF(m + inner * 0.66, m + inner * 0.10))
        p.drawLine(QPointF(s / 2 - inner * 0.10, m + inner * 0.44), QPointF(s / 2 - inner * 0.10, s - m - inner * 0.08))
        p.drawLine(QPointF(s / 2 + inner * 0.10, m + inner * 0.44), QPointF(s / 2 + inner * 0.10, s - m - inner * 0.08))
    elif name == "copy":
        p.drawRoundedRect(QRectF(m, m + inner * 0.16, inner * 0.70, inner * 0.70), 3, 3)
        p.drawRoundedRect(QRectF(m + inner * 0.30, m, inner * 0.70, inner * 0.70), 3, 3)
    elif name == "grip":
        for i in range(3):
            for j in range(2):
                p.drawPoint(QPointF(m + inner * 0.30 + j * inner * 0.34, m + inner * (0.18 + i * 0.32)))
    elif name == "eye":
        path = QPainterPath()
        path.moveTo(m, s / 2)
        path.cubicTo(s * 0.28, m, s * 0.72, m, s - m, s / 2)
        path.cubicTo(s * 0.72, s - m, s * 0.28, s - m, m, s / 2)
        p.drawPath(path)
        p.drawEllipse(QPointF(s / 2, s / 2), inner * 0.15, inner * 0.15)
    elif name == "eye_off":
        path = QPainterPath()
        path.moveTo(m, s / 2)
        path.cubicTo(s * 0.28, m, s * 0.72, m, s - m, s / 2)
        path.cubicTo(s * 0.72, s - m, s * 0.28, s - m, m, s / 2)
        p.drawPath(path)
        p.drawLine(QPointF(m + inner * 0.05, s - m - inner * 0.05), QPointF(s - m - inner * 0.05, m + inner * 0.05))
    elif name == "up":
        p.drawLine(QPointF(s / 2, s - m), QPointF(s / 2, m + inner * 0.1))
        p.drawLine(QPointF(m + inner * 0.22, m + inner * 0.42), QPointF(s / 2, m + inner * 0.1))
        p.drawLine(QPointF(s - m - inner * 0.22, m + inner * 0.42), QPointF(s / 2, m + inner * 0.1))
    elif name == "down":
        p.drawLine(QPointF(s / 2, m), QPointF(s / 2, s - m - inner * 0.1))
        p.drawLine(QPointF(m + inner * 0.22, s - m - inner * 0.42), QPointF(s / 2, s - m - inner * 0.1))
        p.drawLine(QPointF(s - m - inner * 0.22, s - m - inner * 0.42), QPointF(s / 2, s - m - inner * 0.1))
    elif name == "folder":
        path = QPainterPath()
        path.moveTo(m, m + inner * 0.22)
        path.lineTo(m + inner * 0.40, m + inner * 0.22)
        path.lineTo(m + inner * 0.50, m + inner * 0.36)
        path.lineTo(s - m, m + inner * 0.36)
        path.lineTo(s - m, s - m - inner * 0.10)
        path.lineTo(m, s - m - inner * 0.10)
        path.closeSubpath()
        p.drawPath(path)
    elif name == "save":
        p.drawRoundedRect(QRectF(m, m, inner, inner), 3, 3)
        p.drawRect(QRectF(m + inner * 0.28, m, inner * 0.44, inner * 0.32))
        p.drawRect(QRectF(m + inner * 0.20, m + inner * 0.58, inner * 0.60, inner * 0.42))
    elif name == "refresh":
        p.drawArc(QRectF(m, m, inner, inner), 40 * 16, 280 * 16)
        p.drawLine(QPointF(s - m, m + inner * 0.10), QPointF(s - m, m + inner * 0.36))
        p.drawLine(QPointF(s - m, m + inner * 0.36), QPointF(s - m - inner * 0.26, m + inner * 0.36))
    elif name == "phone":
        p.drawRoundedRect(QRectF(m + inner * 0.22, m, inner * 0.56, inner), s * 0.10, s * 0.10)
        p.drawLine(QPointF(s / 2 - inner * 0.06, s - m - inner * 0.10), QPointF(s / 2 + inner * 0.06, s - m - inner * 0.10))
    elif name == "cloud":
        path = QPainterPath()
        path.moveTo(m + inner * 0.24, s - m - inner * 0.12)
        path.lineTo(m + inner * 0.22, s - m - inner * 0.12)
        path.cubicTo(m - inner * 0.10, s * 0.60, m + inner * 0.10, m + inner * 0.18, m + inner * 0.34, m + inner * 0.28)
        path.cubicTo(m + inner * 0.44, m, s - m - inner * 0.10, m + inner * 0.10, s - m - inner * 0.08, m + inner * 0.42)
        path.cubicTo(s - m + inner * 0.14, s * 0.62, s - m - inner * 0.04, s - m - inner * 0.12, s - m - inner * 0.24, s - m - inner * 0.12)
        path.lineTo(m + inner * 0.24, s - m - inner * 0.12)
        p.drawPath(path)
    elif name == "monitor":
        p.drawRoundedRect(QRectF(m, m + inner * 0.10, inner, inner * 0.60), 3, 3)
        p.drawLine(QPointF(s / 2, m + inner * 0.70), QPointF(s / 2, s - m - inner * 0.10))
        p.drawLine(QPointF(s / 2 - inner * 0.22, s - m - inner * 0.10), QPointF(s / 2 + inner * 0.22, s - m - inner * 0.10))
    elif name == "layers":
        for i, offset in enumerate((0.0, 0.2, 0.4)):
            path = QPainterPath()
            path.moveTo(s / 2, m + inner * offset)
            path.lineTo(s - m, m + inner * (offset + 0.3))
            path.lineTo(s / 2, m + inner * (offset + 0.6))
            path.lineTo(m, m + inner * (offset + 0.3))
            path.closeSubpath()
            p.drawPath(path)
    elif name == "search":
        p.drawEllipse(QPointF(s * 0.44, s * 0.44), inner * 0.30, inner * 0.30)
        p.drawLine(QPointF(s * 0.66, s * 0.66), QPointF(s - m, s - m))
    elif name == "bolt":
        path = QPainterPath()
        path.moveTo(s * 0.58, m)
        path.lineTo(m + inner * 0.12, s * 0.56)
        path.lineTo(s * 0.48, s * 0.56)
        path.lineTo(s * 0.42, s - m)
        path.lineTo(s - m - inner * 0.12, s * 0.44)
        path.lineTo(s * 0.52, s * 0.44)
        path.closeSubpath()
        p.setBrush(p.pen().color())
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
    elif name == "help":
        # 问号圆圈
        p.drawEllipse(QPointF(s / 2, s / 2), inner * 0.5, inner * 0.5)
        font = QFont()
        font.setPixelSize(max(8, int(s * 0.5)))
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(0, 0, s, s), Qt.AlignCenter, "?")
    elif name == "grip_h":
        # 三横点：表示"可拖动排序"
        for row in range(3):
            y = m + inner * (0.18 + row * 0.32)
            p.drawPoint(QPointF(s * 0.36, y))
            p.drawPoint(QPointF(s * 0.64, y))
    elif name == "pen":
        # 铅笔（编辑）
        path = QPainterPath()
        path.moveTo(m + inner * 0.10, s - m - inner * 0.10)
        path.lineTo(m + inner * 0.22, s - m - inner * 0.34)
        path.lineTo(s - m - inner * 0.16, m + inner * 0.22)
        path.lineTo(s - m - inner * 0.40, m + inner * 0.16)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(m + inner * 0.30, s - m - inner * 0.26),
                   QPointF(s - m - inner * 0.30, m + inner * 0.32))
    elif name == "fragment":
        # 片段：两层虚线方块
        p.drawRoundedRect(QRectF(m, m + inner * 0.14, inner * 0.66, inner * 0.66), 3, 3)
        p.drawLine(QPointF(m + inner * 0.34, m + inner * 0.14),
                   QPointF(s - m, m + inner * 0.14))
        p.drawLine(QPointF(s - m, m + inner * 0.14),
                   QPointF(s - m, s - m - inner * 0.20))
        p.drawLine(QPointF(s - m, s - m - inner * 0.20),
                   QPointF(m + inner * 0.34, s - m - inner * 0.20))
    else:
        p.drawEllipse(QPointF(s / 2, s / 2), inner * 0.4, inner * 0.4)


def app_icon(size: int = 256) -> QIcon:
    """窗口/任务栏图标：渐变圆角方块 + 积木层。"""
    ratio = 1
    pix = QPixmap(size * ratio, size * ratio)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, QColor("#7B61FF"))
    grad.setColorAt(1.0, QColor("#22D3EE"))
    p.setBrush(grad)
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(QRectF(size * 0.05, size * 0.05, size * 0.90, size * 0.90),
                      size * 0.24, size * 0.24)
    p.setPen(QPen(QColor("#FFFFFF"), size * 0.035, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(QColor(255, 255, 255, 40))
    for index, offset in enumerate((0.26, 0.43, 0.60)):
        path = QPainterPath()
        y = size * offset
        path.moveTo(size * 0.50, y)
        path.lineTo(size * 0.78, y + size * 0.09)
        path.lineTo(size * 0.50, y + size * 0.18)
        path.lineTo(size * 0.22, y + size * 0.09)
        path.closeSubpath()
        p.drawPath(path)
    p.end()
    return QIcon(pix)


def pill_badge(text: str, color: str, theme_name: str = "midnight") -> QPixmap:
    """小圆角徽章（按键名、定位方式等）。"""
    from PySide6.QtWidgets import QApplication  # 延迟导入，避免无 QApplication 时崩

    font = QFont(QApplication.font() if QApplication.instance() else QFont())
    font.setPixelSize(11)
    font.setBold(True)
    metrics = QPixmap(1, 1)
    from PySide6.QtGui import QFontMetrics
    fm = QFontMetrics(font)
    width = fm.horizontalAdvance(text) + 18
    height = 20
    ratio = 2
    pix = QPixmap(width * ratio, height * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    bg = QColor(color)
    bg.setAlpha(48)
    p.setBrush(bg)
    p.setPen(QPen(QColor(color), 1))
    p.drawRoundedRect(QRectF(0.5, 0.5, width - 1, height - 1), 9, 9)
    p.setPen(QColor(color))
    p.setFont(font)
    p.drawText(QRectF(0, 0, width, height), Qt.AlignCenter, text)
    p.end()
    return pix
