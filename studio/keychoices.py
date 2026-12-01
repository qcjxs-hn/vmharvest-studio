"""系统键清单：``action="key"`` 能按的那些键。

**按用户看到的键名组织，不按 keycode 数字。** 键盘上印的是 ESC / TAB /
ENTER，没人记得住 82 是菜单键。数字只作为小字附注，填的时候也可以填数字，
但显示永远以键名为准。

值是引擎接受的别名（back/home/enter/del）或 0~300 的 Android keycode
（见 ``vmharvest/rules.py`` 的 ``KEY_ALIASES`` / ``MAX_KEYCODE``）。
"""

from __future__ import annotations

#: ``(分组标题, [(显示名, 值, 说明)])``。
#:
#: 显示名就是**键盘上印着的字**，这样用户能对着自己的键盘找。
SYSTEM_KEY_GROUPS: tuple[tuple[str, tuple[tuple[str, str, str], ...]], ...] = (
    ("方向与确认", (
        ("ESC / 返回", "back", "Android 返回键"),
        ("HOME / 主页", "home", "桌面键"),
        ("ENTER / 回车", "enter", ""),
        ("BACKSPACE / 退格", "del", ""),
        ("↑ 上", "19", "方向键"),
        ("↓ 下", "20", "方向键"),
        ("← 左", "21", "方向键"),
        ("→ 右", "22", "方向键"),
    )),
    ("功能键", (
        ("MENU / 菜单", "82", ""),
        ("TAB / 最近任务", "187", "应用切换"),
        ("音量 +", "24", ""),
        ("音量 −", "25", ""),
        ("POWER / 电源", "26", "会熄屏，慎用"),
        ("播放 / 暂停", "85", "媒体键"),
    )),
)

#: 拍平后的 ``(显示名, 值)``，给下拉框用。
SYSTEM_KEYS: tuple[tuple[str, str], ...] = tuple(
    (label, value)
    for _group, items in SYSTEM_KEY_GROUPS
    for label, value, _hint in items
)


def describe(value: str) -> str:
    """值 → 给人看的说明；不在清单里的（自定义 keycode）返回 ``keycode N``。"""
    for label, item, hint in (it for _g, items in SYSTEM_KEY_GROUPS for it in items):
        if str(item) == str(value):
            return f"{label}" + (f"（{hint}）" if hint else "")
    return f"keycode {value}"


def value_of(label: str) -> str:
    """显示名 → 值；认不出就原样返回（让它当自定义输入用）。"""
    for text, item in SYSTEM_KEYS:
        if text == label:
            return item
    return label
