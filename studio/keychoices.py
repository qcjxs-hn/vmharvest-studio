"""键盘上能按的键 → 引擎接受的值。

**按用户看到的键名组织，不按 keycode 数字。** 键盘上印的是 A / ENTER /
TAB，没人记得住 29 是 A。数字只作为附注，填的时候也可以填数字，
但显示永远以键名为准。

值必须是引擎认的：别名（见 ``vmharvest/rules.py`` 的 ``KEY_ALIASES``）
或 0~300 的 Android keycode。

组合键在**另一处**拼：用户在「本次按键」里按 Ctrl+A 这样的形式选，
存进 ``flow.json`` 是 ``["ctrl", "a"]``。
"""

from __future__ import annotations

#: ``(分组, [(显示名, 值)])``
KEY_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("字母 A-Z", tuple((ch.upper(), ch) for ch in "abcdefghijklmnopqrstuvwxyz")),
    ("数字 0-9", tuple((ch, ch) for ch in "0123456789")),
    ("功能键 F1-F12", tuple((f"F{i}", f"f{i}") for i in range(1, 13))),
    ("符号 / 编辑", (
        ("SPACE 空格", "space"),
        ("ENTER 回车", "enter"),
        ("BACKSPACE 退格", "del"),
        ("TAB", "tab"),
        ("ESC 返回", "back"),
        ("DELETE 向后删除", "delete"),
        ("HOME 行首", "move_home"),
        ("END 行尾", "move_end"),
        ("PAGE UP", "page_up"),
        ("PAGE DOWN", "page_down"),
        (", 逗号", "55"),
        (". 句号", "56"),
        ("- 减号", "69"),
        ("= 等号", "70"),
        ("[ 左方括号", "71"),
        ("] 右方括号", "72"),
        ("; 分号", "74"),
        ("' 单引号", "75"),
        ("/ 斜杠", "76"),
        ("\\ 反斜杠", "73"),
    )),
    ("方向", (
        ("↑ 上", "19"),
        ("↓ 下", "20"),
        ("← 左", "21"),
        ("→ 右", "22"),
    )),
    ("系统 / 媒体", (
        ("HOME 主页键", "home"),
        ("MENU 菜单", "82"),
        ("TAB 最近任务", "187"),
        ("音量 +", "24"),
        ("音量 −", "25"),
        ("POWER 电源", "26"),
        ("播放 / 暂停", "85"),
        ("相机", "27"),
        ("静音", "86"),
    )),
)

#: 组合键用的修饰键：``(显示名, 值)``
MODIFIERS: tuple[tuple[str, str], ...] = (
    ("Ctrl", "ctrl"),
    ("Shift", "shift"),
    ("Alt", "alt"),
    ("Win", "meta"),
)

#: 拍平后的 ``(显示名, 值)``
SYSTEM_KEYS: tuple[tuple[str, str], ...] = tuple(
    item for _group, items in KEY_GROUPS for item in items
)

#: 显示名 → 值
_BY_LABEL: dict[str, str] = {label: value for label, value in SYSTEM_KEYS}
#: 值 → 显示名
_BY_VALUE: dict[str, str] = {value: label for label, value in SYSTEM_KEYS}


def label_of(value: str) -> str:
    """值 → 显示名；认不出就原样返回（自定义 keycode）。"""
    key = str(value)
    return _BY_VALUE.get(key, key)


def value_of(text: str) -> str:
    """显示名 → 值；认不出就原样返回（当自定义输入用）。"""
    raw = str(text).strip()
    if raw in _BY_LABEL:
        return _BY_LABEL[raw]
    upper = raw.upper()
    for label, value in SYSTEM_KEYS:
        if label.upper() == upper:
            return value
    return raw


def describe(value) -> str:
    """值 → 给人看的说明。组合键（list）拼成 ``Ctrl+A``。"""
    if isinstance(value, (list, tuple)):
        return "+".join(label_of(str(v)) for v in value)
    return label_of(str(value))


def parse_combo(text: str) -> list[str]:
    """``"Ctrl+A"`` / ``"ctrl+a"`` → ``["ctrl", "a"]``。

    每段先按显示名查（Ctrl→ctrl），查不到就当原始值。**统一转小写**——
    引擎的别名表全小写，混着大写会被拒；用户手打 "Ctrl+Shift+S"
    不该因为大小写就存不进去。
    """
    parts = [part.strip() for part in str(text).split("+") if part.strip()]
    out: list[str] = []
    for part in parts:
        value = value_of(part)
        out.append(value.lower() if isinstance(value, str) and not value.isdigit() else value)
    return out
