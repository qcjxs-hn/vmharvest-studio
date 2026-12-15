"""批量导入采集目录里的 outcome_* 样本。

用户场景：一次采集能产生几十个
``diagnostics/outcome_<纳秒>/{before.png,after.png,region.json}``。
原来的界面一次只能导一个文件夹，逐个点等于让人放弃标注。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PIL import Image


def _make_pair(root: Path, name: str, *, size=(64, 48), color=128, region=None):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (color, color, color)).save(folder / "before.png")
    Image.new("RGB", size, (color + 10, color, color)).save(folder / "after.png")
    if region is not None:
        (folder / "region.json").write_text(json.dumps(region), encoding="utf-8")
    return folder


@pytest.fixture()
def editor():
    from PySide6.QtWidgets import QApplication

    from studio.outcome_editor import OutcomeEditor

    QApplication.instance() or QApplication([])
    widget = OutcomeEditor({"rows": []})
    yield widget
    widget.deleteLater()


def test_scans_nested_outcome_folders(editor, tmp_path, monkeypatch):
    """采集目录下的 outcome_* 会被递归扫到。"""
    nested = tmp_path / "cache" / "tasks" / "abc" / "capture" / "round-0000" / "diagnostics"
    nested.mkdir(parents=True)
    # 颜色各不相同，避免被"重复画面"逻辑跳过
    _make_pair(nested, "outcome_100", color=30)
    _make_pair(nested, "outcome_200", color=90)
    other = tmp_path / "cache" / "tasks" / "def" / "diagnostics"
    other.mkdir(parents=True)
    _make_pair(other, "outcome_300", color=200)

    picked = []
    editor.label_pair = lambda row, images, progress="": picked.append(row["name"]) or True
    monkeypatch.setattr("studio.outcome_editor.QFileDialog.getExistingDirectory",
                        lambda *a, **k: str(tmp_path))
    monkeypatch.setattr("studio.outcome_editor.QMessageBox.information",
                        lambda *a, **k: None)

    editor.add_folder()
    assert len(picked) == 3, f"应当扫到 3 个样本，实际 {picked}"


def test_skips_already_imported_pairs(editor, tmp_path, monkeypatch):
    """同一对画面不重复导入。"""
    root = tmp_path / "diag"
    root.mkdir()
    # 两张图内容完全相同 -> 特征一致 -> 第二个应当被跳过
    _make_pair(root, "outcome_1", color=128)
    _make_pair(root, "outcome_2", color=128)

    calls = []
    editor.label_pair = lambda row, images, progress="": calls.append(1) or True
    monkeypatch.setattr("studio.outcome_editor.QFileDialog.getExistingDirectory",
                        lambda *a, **k: str(tmp_path))
    monkeypatch.setattr("studio.outcome_editor.QMessageBox.information",
                        lambda *a, **k: None)

    editor.add_folder()
    assert len(calls) == 1, f"重复画面不该再问标注，实际问了 {len(calls)} 次"
    assert len(editor.rows) == 1


def test_reports_when_nothing_found(editor, tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr("studio.outcome_editor.QFileDialog.getExistingDirectory",
                        lambda *a, **k: str(tmp_path))
    monkeypatch.setattr("studio.outcome_editor.QMessageBox.information",
                        lambda _p, title, text: said.append((title, text)))
    editor.add_folder()
    assert said, "没找到样本时应当告诉用户"
    assert "没找到" in said[0][1]


def test_cancel_keeps_already_labeled(editor, tmp_path, monkeypatch):
    """批量标注中途取消：已经标好的要保留。"""
    root = tmp_path / "diag"
    root.mkdir()
    for i in range(4):
        _make_pair(root, f"outcome_{i}", color=10 * i + 20)

    answers = iter([True, True, False])       # 第 3 个取消

    def label(row, images, progress=""):
        try:
            return next(answers)
        except StopIteration:
            return False

    editor.label_pair = label
    monkeypatch.setattr("studio.outcome_editor.QFileDialog.getExistingDirectory",
                        lambda *a, **k: str(tmp_path))
    monkeypatch.setattr("studio.outcome_editor.QMessageBox.information",
                        lambda *a, **k: None)

    editor.add_folder()
    assert len(editor.rows) == 2, f"取消前应保留 2 个，实际 {len(editor.rows)}"


def test_reads_region_context(editor, tmp_path, monkeypatch):
    root = tmp_path / "diag"
    root.mkdir()
    _make_pair(root, "outcome_1", region={"reference": [1280, 720], "region": [0, 0, 10, 10],
                                          "slot": "背包"})

    editor.label_pair = lambda row, images, progress="": True
    monkeypatch.setattr("studio.outcome_editor.QFileDialog.getExistingDirectory",
                        lambda *a, **k: str(tmp_path))
    monkeypatch.setattr("studio.outcome_editor.QMessageBox.information",
                        lambda *a, **k: None)

    editor.add_folder()
    assert editor.rows, "应当导入 1 个"
    assert editor.rows[0]["context"]["slot"] == "背包"


def test_ignores_broken_folders(editor, tmp_path, monkeypatch):
    """缺 after.png / 尺寸不一致的跳过，不中断整批。"""
    root = tmp_path / "diag"
    root.mkdir()
    good = _make_pair(root, "outcome_good")
    bad = root / "outcome_bad"
    bad.mkdir()
    Image.new("RGB", (64, 48), (100, 100, 100)).save(bad / "before.png")   # 缺 after

    editor.label_pair = lambda row, images, progress="": True
    monkeypatch.setattr("studio.outcome_editor.QFileDialog.getExistingDirectory",
                        lambda *a, **k: str(tmp_path))
    monkeypatch.setattr("studio.outcome_editor.QMessageBox.information",
                        lambda *a, **k: None)

    editor.add_folder()
    assert len(editor.rows) == 1, "只应收下完整的那一个"
