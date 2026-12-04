"""Qt 自带控件的中文翻译必须装上。

用户实测：对话框底部按钮显示 ``Yes`` / ``No`` / ``Save``。

那些字**不在我们的代码里**——``QMessageBox`` / ``QInputDialog`` /
``QFileDialog`` 的按钮文案由 Qt 自己从 ``qtbase_zh_CN.qm`` 翻出来。
所以只改自己的 ``setText`` 永远改不到，必须在建窗口**之前**
``app.installTranslator()``。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_standard_buttons_are_chinese(app):
    """QMessageBox 的标准按钮要是中文。"""
    from PySide6.QtWidgets import QMessageBox

    from studio.__main__ import _install_translators

    _install_translators(app)
    box = QMessageBox()
    box.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel | QMessageBox.Save
                           | QMessageBox.Yes | QMessageBox.No)
    got = {
        "ok": box.button(QMessageBox.Ok).text(),
        "cancel": box.button(QMessageBox.Cancel).text(),
        "save": box.button(QMessageBox.Save).text(),
    }
    assert got["ok"] == "确定", got
    assert got["cancel"] == "取消", got
    assert got["save"] == "保存", got
    # Yes/No 带助记符 (&Y)，用包含判断
    assert "是" in box.button(QMessageBox.Yes).text(), got
    assert "否" in box.button(QMessageBox.No).text(), got


def test_translators_kept_alive(app):
    """翻译器不能被 GC 回收——回收后 Qt 那边立刻变回英文。"""
    from studio.__main__ import _install_translators

    _install_translators(app)
    from studio import __main__ as entry

    assert entry._TRANSLATORS, "翻译器列表是空的，说明没装成功"


def test_file_dialog_open_is_chinese(app):
    from PySide6.QtWidgets import QFileDialog

    from studio.__main__ import _install_translators

    _install_translators(app)
    assert QFileDialog.tr("Open") == "打开"


def test_packaging_ships_translations():
    """打包命令必须带 Qt 翻译目录。

    源码跑能看到中文、exe 里没有，这种"只在发布版出现"的问题最容易漏。
    """
    import importlib.util

    # 不能 `from packaging import build`：site-packages 里有个同名的
    # 第三方 `packaging` 包会把我们自己的目录挡住。按文件路径直接加载。
    path = ROOT / "packaging" / "build.py"
    spec = importlib.util.spec_from_file_location("_studio_build", path)
    build_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build_module)

    folder = build_module._qt_translations_dir()
    assert folder is not None, "找不到 PySide6 的 translations 目录"
    assert (folder / "qtbase_zh_CN.qm").is_file()

    # 命令里真的要带 --add-data ...translations
    cmd = " ".join(build_module.pyinstaller_command(False, path))
    assert "translations" in cmd, cmd
