"""流程图节点的颜色要和积木库里那块积木一致。

原来画布上所有节点的序号圆圈都是同一个紫 ``#7B61FF``，看不出哪块是
「稳健性」、哪块是「截图产出」——而积木库那边明明按分组上了色。
同一个东西两副面孔，用户看不出对应关系。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import presets  # noqa: E402
from studio.model import Block, Game  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _graph(game: Game):
    from studio.flowgraph import FlowGraphView

    view = FlowGraphView()
    view.game = game
    return view


def _game_with_all_presets() -> Game:
    game = Game(key="t", name="t", width=1280, height=720)
    presets.install_presets(game)
    return game


def test_node_color_equals_block_color(app):
    """画布颜色必须等于积木自己的 color（积木库图标用的就是它）。"""
    game = _game_with_all_presets()
    view = _graph(game)
    for block in game.blocks:
        expected = (block.color or "#5B8DEF").upper()
        got = view._node_color({"block": block.key, "kind": "block"}).upper()
        assert got == expected, f"{block.key}：画布 {got} != 积木库 {expected}"


def test_canvas_is_not_all_one_color(app):
    """用户的核心诉求：不要全用一样的颜色。"""
    game = _game_with_all_presets()
    view = _graph(game)
    colors = {view._node_color({"block": b.key, "kind": "block"}).upper()
              for b in game.blocks}
    assert len(colors) >= 5, f"只用了 {len(colors)} 种颜色，等于没上色"


def test_each_group_has_its_own_color(app):
    """每个分组至少有一块积木，且落地颜色互不相同。"""
    game = _game_with_all_presets()
    view = _graph(game)
    by_group: dict[str, set[str]] = {}
    for preset in presets.PRESETS:
        block = game.block_by_key(preset.key)
        if block is None:
            continue
        by_group.setdefault(preset.group, set()).add(
            view._node_color({"block": block.key, "kind": "block"}).upper())
    # 各组实际用到的颜色不能糊成一片
    for group, colors in by_group.items():
        assert len(colors) == 1, f"{group} 组内部颜色不统一：{colors}"
    leaders = {next(iter(c)) for c in by_group.values()}
    assert len(leaders) >= 5


def test_copied_block_falls_back_to_group_color(app):
    """复制积木后 key 变成 xxx_2 且 color 为空，要能回退到分组色。"""
    game = _game_with_all_presets()
    source = game.block_by_key("detect_tap")
    game.blocks.append(Block(key="detect_tap_2", label="副本",
                             steps=source.steps, color=""))
    view = _graph(game)
    got = view._node_color({"block": "detect_tap_2", "kind": "block"})
    vision = next(g for g in presets.PRESET_GROUPS if g.key == "vision")
    assert got.upper() == vision.color.upper()


def test_notes_and_fragments_are_not_block_colored(app):
    """备注/片段不是积木，别混进积木色系里。"""
    game = _game_with_all_presets()
    view = _graph(game)
    block_colors = {view._node_color({"block": b.key, "kind": "block"}).upper()
                    for b in game.blocks}
    for kind in ("note", "fragment"):
        assert view._node_color({"kind": kind, "block": ""}).upper() not in block_colors


def test_unknown_block_keeps_fallback(app):
    game = _game_with_all_presets()
    view = _graph(game)
    assert view._node_color({"block": "nosuch", "kind": "block"}) == "#7B61FF"


def test_malformed_color_does_not_crash(app):
    """积木 color 写坏了不能让画布崩。"""
    game = _game_with_all_presets()
    game.blocks.append(Block(key="broken", label="坏色", steps=[], color="not-a-color"))
    view = _graph(game)
    assert view._node_color({"block": "broken", "kind": "block"}) == "#7B61FF"
