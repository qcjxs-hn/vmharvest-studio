"""端到端：改分辨率 → 选「先标定」→ 用标定模型换算所有坐标。

不走真弹窗（那是 QMessageBox.exec），而是直接调 GamePage 的换算方法，
把「标定模型 → 六处坐标全换到」这条链路整条走一遍。

⚠ 这里**不能**构造真的 ``GamePage``：GIL 一关，Windows 上会在
Python 解释器退出时崩在 qwindows.dll（测试全过但进程 access violation）。
所以只借一个空壳对象，调的是纯数据逻辑。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from studio.calibration import Anchor, Affine, calibrate  # noqa: E402
from studio.model import Block, Flow, Game, KeyBinding, Match, Step  # noqa: E402

OLD = (1370, 771)
NEW = (1280, 720)


class _PageShell:
    """只提供换算方法用到的那几个钩子，不碰 Qt。"""

    def __init__(self) -> None:
        self.changes: list[int] = []

    def _after_resolution_change(self) -> None:
        pass

    def _refresh_launch_hint(self) -> None:
        pass

    def _rebuild_dismiss(self) -> None:
        pass

    def _rebuild_rules(self) -> None:
        pass

    def _refresh_stats(self) -> None:
        pass


def _game():
    game = Game(key="t", name="测试", width=OLD[0], height=OLD[1])
    game.keys.append(KeyBinding(action="bag", kind="coords", x=1330, y=300))
    game.coord_keys["mail"] = [1240, 120]
    step = Step(action="tap", match=Match(by="coords", x=800, y=400,
                                          region=[100, 100, 300, 300]))
    game.blocks.append(Block(key="pick", steps=[step]))
    flow = Flow(key="main")
    game.flows.append(flow)
    flow.items.append({"block": "pick",
                       "overrides": {"region": [10, 10, 110, 110],
                                     "offset": [-100, -50]}})
    game.dismiss.append({"text": "广告",
                         "match": {"by": "ocr", "text": "广告",
                                   "region": [0, 0, 500, 250]}})
    game.launch.window_size = OLD
    return game


def _rescale_with(game, model, new_size):
    """直接调 GamePage 上那个实现（它只用到 self 上的几个刷新钩子）。"""
    from studio.page_games import GamePage

    class _FakeChanges:
        emitted = 0

        def emit(self) -> None:
            _FakeChanges.emitted += 1

    shell = _PageShell()
    shell.changed = _FakeChanges()
    return GamePage._rescale_with(shell, game, model, new_size)


def test_calibrated_rescale_covers_every_coordinate():
    """标定模型（比如整体平移）也要把六处坐标全换到，不能只换键位。"""
    game = _game()
    anchors = [Anchor("设置", 1243 + 8, 280 - 3, 1330, 300),
               Anchor("邮件", 1160 + 8, 112 - 3, 1240, 120),
               Anchor("背包", 187 + 8, 560 - 3, 200, 600),
               Anchor("世界", 840 + 8, 374 - 3, 900, 400)]
    model = calibrate(anchors, OLD, NEW)
    count = _rescale_with(game, model, NEW)

    assert count > 0
    assert (game.width, game.height) == NEW
    assert game.keys[0].x == 1243 + 8 and game.keys[0].y == 280 - 3
    assert game.coord_keys["mail"] == [1160 + 8, 112 - 3]
    step = game.blocks[0].steps[0]
    assert (step.match.x, step.match.y) == (model.apply_int(800, 400, *NEW))
    assert len(step.match.region) == 4
    assert step.match.region[0] < step.match.region[2]
    region = game.dismiss[0]["match"]["region"]
    assert region[0] < region[2] and region[2] <= NEW[0]
    ovr = game.flows[0].items[0]["overrides"]
    assert ovr["region"][0] < ovr["region"][2]
    # 位移只缩放不夹边界：大模型下 -100 仍应是负数
    assert ovr["offset"][0] < 0
    assert game.launch.window_size == NEW


def test_proportional_calibration_matches_plain_rescale():
    """锚点正好是等比关系时，标定结果要和 game.rescale() 一致。"""
    game = _game()
    plain = _game()
    anchors = [Anchor(f"b{i}", round(x * NEW[0] / OLD[0]), round(y * NEW[1] / OLD[1]), x, y)
               for i, (x, y) in enumerate([(120, 120), (1330, 300), (300, 620), (900, 150)])]
    model = calibrate(anchors, OLD, NEW)
    _rescale_with(game, model, NEW)
    plain.rescale(*NEW)
    assert game.keys[0].x == plain.keys[0].x
    assert game.coord_keys["mail"] == plain.coord_keys["mail"]
    assert game.blocks[0].steps[0].match.region == plain.blocks[0].steps[0].match.region


def test_calibrated_rescale_clamps_and_keeps_rects_valid():
    """缩小到很小时，坐标夹在画面内、区域不翻转。"""
    game = _game()
    from studio.calibration import Affine

    tiny = Affine.proportional(*OLD, 100, 50)
    _rescale_with(game, tiny, (100, 50))
    assert (game.width, game.height) == (100, 50)
    assert 0 <= game.keys[0].x < 100 and 0 <= game.keys[0].y < 50
    left, top, right, bottom = game.blocks[0].steps[0].match.region
    assert left < right <= 100 and top < bottom <= 50
