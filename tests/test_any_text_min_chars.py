"""any_text 的「至少几个字」门槛。

只判"区域里有字"在两种情况下不够用：
* 区域里本来就有固定背景文字（"验证码"三个字），一出现就命中；
* OCR 偶尔认出一个噪点字符，也算"有字"。
所以给 any_text 加 min_chars：区域内命中的字加起来不够就不算命中。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_ENGINE = Path(__file__).resolve().parents[2] / "vmharvest"
if _ENGINE.is_dir() and str(_ENGINE) not in sys.path:
    sys.path.insert(0, str(_ENGINE))

from vmharvest.rules import Match, Rect, RuleError, TextBlock  # noqa: E402


def _blk(text: str, left: int, top: int = 260,
         width: int = 120, height: int = 40, score: float = 0.95) -> TextBlock:
    return TextBlock(text=text, left=left, top=top,
                     right=left + width, bottom=top + height, score=score)


REGION = [360, 240, 920, 400]


def _match(**kw) -> Match:
    return Match.parse({"by": "any_text", "region": REGION, **kw}, "t")


# --- 解析 -------------------------------------------------------------
def test_parse_without_min_chars_means_any_char():
    m = _match()
    assert m.min_chars is None


def test_parse_min_chars():
    assert _match(min_chars=6).min_chars == 6


def test_parse_rejects_zero():
    with pytest.raises(RuleError, match="至少是 1"):
        _match(min_chars=0)


def test_parse_rejects_negative():
    with pytest.raises(RuleError, match="至少是 1"):
        _match(min_chars=-3)


def test_parse_rejects_too_large():
    with pytest.raises(RuleError, match="太大"):
        _match(min_chars=500)


def test_parse_rejects_non_integer():
    with pytest.raises(RuleError, match="必须是整数"):
        _match(min_chars="abc")


def test_region_still_required():
    with pytest.raises(RuleError, match="必须给 region"):
        Match.parse({"by": "any_text", "min_chars": 6}, "t")


# --- 判定 -------------------------------------------------------------
def test_no_min_chars_any_single_char_hits():
    m = _match()
    assert m.resolve([_blk("验", 400)]) is not None


def test_min_chars_blocks_background_label():
    """区域里只有"验证码"三个字的标签 → 6 字门槛下不该命中。"""
    m = _match(min_chars=6)
    assert m.resolve([_blk("验证码", 400)]) is None


def test_min_chars_passes_full_code():
    m = _match(min_chars=6)
    assert m.resolve([_blk("483920", 400)]) is not None


def test_min_chars_sums_across_blocks():
    """OCR 常把验证码切成几段，单块不够 6 字，加起来够了就算。"""
    m = _match(min_chars=6)
    blocks = [_blk("483", 400), _blk("920", 540)]
    assert m.resolve(blocks) is not None


def test_min_chars_sums_but_still_short():
    m = _match(min_chars=6)
    blocks = [_blk("483", 400), _blk("9", 540)]
    assert m.resolve(blocks) is None


def test_min_chars_ignores_blocks_outside_region():
    """区域外的字不算数。"""
    m = _match(min_chars=6)
    outside = _blk("483920", 40, top=40)   # 左上角，不在 region 里
    assert m.resolve([outside]) is None


def test_min_chars_ignores_low_score_blocks():
    """置信度不够的块既不算命中，也不该凑字数。"""
    m = _match(min_chars=6, score_min=0.8)
    assert m.resolve([_blk("483920", 400, score=0.5)]) is None


def test_min_chars_ignores_whitespace_only():
    m = _match(min_chars=2)
    assert m.resolve([_blk("   ", 400)]) is None


def test_min_chars_counts_after_normalize():
    """归一化后再数长度：中间的空格不算字。"""
    m = _match(min_chars=4)
    # "48 39 20" 归一化后是 6 个字
    assert m.resolve([_blk("48 39 20", 400)]) is not None
    m2 = _match(min_chars=7)
    assert m2.resolve([_blk("48 39 20", 400)]) is None


def test_min_chars_one_is_same_as_no_threshold():
    m = _match(min_chars=1)
    assert m.resolve([_blk("验", 400)]) is not None


# --- 标签 -------------------------------------------------------------
def test_label_mentions_count():
    assert "至少 6 个字" in _match(min_chars=6).label()


def test_label_without_count():
    label = _match().label()
    assert "区域内出现文字" in label
    assert "至少" not in label
