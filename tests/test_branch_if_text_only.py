"""「只判断有没有某段字」积木：和原来那块的关键区别是**不点击**。

用户报的坑：用「如果画面有某段字」判断 `{{server}}` 在不在，结果日志里
多出一个「点「天下无双」」——因为那块积木在 ``then`` 里内建了一个 tap
「命中就点它一下」，而流程项对话框改不掉内建动作。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Game  # noqa: E402


def _preset(key: str):
    found = [p for p in presets.PRESETS if p.key == key]
    assert found, f"没有 {key} 这块积木"
    return found[0]


def _steps(key: str):
    return _preset(key).build(Game(key="t", name="t", width=1280, height=720))


def test_new_block_exists_in_branch_group():
    assert _preset("branch_if_text_only").group == "branch"


def test_new_block_has_no_built_in_click():
    """这是这块积木存在的**唯一理由**：then 里不能有点击。"""
    step = _steps("branch_if_text_only")[0]
    assert step.action == "branch"
    assert step.then_steps == [], "命中段不该内建任何动作"
    assert step.else_steps == [], "未命中段不该内建任何动作"


def test_old_block_still_clicks():
    """对照：原来那块仍然内建点击，保证老脚本行为不变。"""
    step = _steps("branch_if_text")[0]
    actions = [s.action for s in step.then_steps]
    assert "tap" in actions, "老积木的行为不该被这次改动影响"


def test_both_blocks_share_the_same_match_semantics():
    """两块都用 OCR 认文字，占位符写法也一致。"""
    for key in ("branch_if_text", "branch_if_text_only"):
        step = _steps(key)[0]
        assert step.match is not None
        assert step.match.by == "ocr"
        assert step.match.text == "某某"


def test_new_block_is_previewed_in_palette():
    """积木库里要能看到它，而且说明里讲清"不点击"。"""
    preset = _preset("branch_if_text_only")
    assert preset.label
    assert "不点击" in preset.description


def test_engine_accepts_empty_branches():
    """空 then/else 必须能被引擎解析——否则推出去就废。"""
    pytest.importorskip("vmharvest")
    from vmharvest import rules

    raw = {"name": "判断画面有没有「某某」", "action": "branch",
           "match": {"by": "ocr", "text": "某某"},
           "then": [], "else": [], "timeout": 8.0, "on_missing": "skip"}
    step = rules.Step.parse(raw, "test")
    assert step.action == "branch"
    assert step.then == [] and step.else_steps == []
