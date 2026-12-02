"""还原窗口的分级策略：从温和到强硬，按游戏实际反应自动选。

实测过的差异（真实窗口）：
- 普通窗口：SW_SHOWNOACTIVATE 就够，不需要焦点
- 鹿鼎记这类有进程保护的：ShowWindow 返回错误码 5（拒绝访问），
  只认 PostMessage(WM_SYSCOMMAND, SC_RESTORE)
- 个别 DirectX 客户端后台不渲染，必须真激活一次

所以不能写死一种，也不能每次把四招都打一遍（那等于每次都抢焦点）。
每级之后验证客户区尺寸真的恢复，才决定要不要继续。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import picker  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_levels_go_from_gentle_to_forceful():
    names = [name for name, _fn, _w in picker.RESTORE_LEVELS]
    assert names == ["noactivate", "restore", "sc_restore", "foreground"]


def test_sc_restore_level_exists():
    """鹿鼎记这类游戏只认这条，缺了整个拾取就废。"""
    names = {name for name, _fn, _w in picker.RESTORE_LEVELS}
    assert "sc_restore" in names


def test_foreground_is_last_resort():
    """抢焦点副作用大（一失焦就最小化的游戏会来回拉锯），必须是最后一级。"""
    assert picker.RESTORE_LEVELS[-1][0] == "foreground"


def test_already_ok_returns_early(monkeypatch):
    """窗口本来就正常时，一次都不该调用还原动作。"""
    calls = []
    monkeypatch.setattr(picker, "_hwnd_alive", lambda _h: True)
    monkeypatch.setattr(picker, "_restored", lambda _h, _m=16: True)
    monkeypatch.setattr(
        picker, "RESTORE_LEVELS",
        tuple((n, (lambda h, _n=n: calls.append(_n)), 0) for n in
              ("noactivate", "restore", "sc_restore", "foreground")))
    assert picker.restore_window(12345) == "already_ok"
    assert calls == [], f"不该调用任何还原动作，实际调了 {calls}"


def test_escalates_until_it_works(monkeypatch):
    """前两级无效时，应当在第 3 级成功后停下，不再打第 4 级。"""
    calls = []
    state = {"ok": False}

    def make(name):
        def action(_hwnd):
            calls.append(name)
            if name == "sc_restore":
                state["ok"] = True
        return action

    monkeypatch.setattr(picker, "_hwnd_alive", lambda _h: True)
    monkeypatch.setattr(picker, "_restored", lambda _h, _m=16: state["ok"])
    monkeypatch.setattr(
        picker, "RESTORE_LEVELS",
        tuple((n, make(n), 0) for n in
              ("noactivate", "restore", "sc_restore", "foreground")))
    assert picker.restore_window(12345) == "sc_restore"
    assert calls == ["noactivate", "restore", "sc_restore"], calls
    assert "foreground" not in calls, "成功了就不该再抢焦点"


def test_returns_failed_when_nothing_works(monkeypatch):
    monkeypatch.setattr(picker, "_hwnd_alive", lambda _h: True)
    monkeypatch.setattr(picker, "_restored", lambda _h, _m=16: False)
    monkeypatch.setattr(
        picker, "RESTORE_LEVELS",
        (("noactivate", lambda _h: None, 0),))
    assert picker.restore_window(12345) == "failed"


def test_dead_handle_is_failed():
    """窗口句柄失效（游戏重启过）时不要瞎试。"""
    assert picker.restore_window(0) == "failed"
