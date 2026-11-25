"""标定锚点的存储与复用：存进游戏配置、下次改分辨率直接套用。"""

from __future__ import annotations

import pytest

from studio.calibration import Anchor, calibrate, reuse_saved
from studio.model import Game

OLD = (1370, 771)
NEW = (1280, 720)


def _game():
    return Game(key="t", name="测试", width=OLD[0], height=OLD[1])


def test_anchors_survive_a_save_load_roundtrip():
    game = _game()
    game.calibration = [Anchor("设置", 1243, 280, 1330, 300),
                        Anchor("邮件", 1160, 112, 1240, 120)]
    again = Game.from_dict(game.as_dict())
    assert [a.text for a in again.calibration] == ["设置", "邮件"]
    assert again.calibration[0].has_old
    assert (again.calibration[0].old_x, again.calibration[0].new_x) == (1330, 1243)


def test_broken_calibration_data_does_not_break_loading():
    """手改坏的 json 不能把整个工程打开失败。"""
    for junk in ("junk", 42, None, [None, 1, {"text": ""}, {"no": "text"}]):
        assert Game.from_dict({"calibration": junk}).calibration == []


def test_new_game_has_no_calibration():
    assert _game().calibration == []


def test_reuse_saved_gives_same_model_as_calibration():
    """存下来的锚点复用出来的换算，要和当场标定的一字不差。"""
    anchors = [Anchor(f"b{i}", round(x * NEW[0] / OLD[0]), round(y * NEW[1] / OLD[1]), x, y)
               for i, (x, y) in enumerate([(120, 120), (1330, 300), (300, 620), (900, 150)])]
    fresh = calibrate(anchors, OLD, NEW)
    reused = reuse_saved(anchors, OLD, NEW)
    assert reused is not None
    for x, y in [(10, 10), (800, 400), (1330, 300)]:
        assert reused.apply(x, y) == fresh.apply(x, y)


def test_reuse_saved_rejects_when_anchors_are_too_few():
    """一个锚点解不出变换——宁可让用户重点，也不能拿推算值冒充实测。"""
    assert reuse_saved([Anchor("a", 1, 2, 3, 4)], OLD, NEW) is None


def test_reuse_saved_rejects_outlier_anchors():
    """残差太大（画面不是整体动的）就不许复用，得重新标定。"""
    anchors = []
    for i, (x, y) in enumerate([(120, 120), (1330, 300), (300, 620), (900, 150)]):
        nx = round(x * NEW[0] / OLD[0])
        ny = round(y * NEW[1] / OLD[1])
        if i == 2:
            nx += 200
            ny += 150
        anchors.append(Anchor(f"b{i}", nx, ny, x, y))
    assert reuse_saved(anchors, OLD, NEW) is None


def test_same_size_is_not_a_conversion():
    assert reuse_saved([Anchor("a", 1, 2, 3, 4)], OLD, OLD) is None


def test_calibration_is_not_exported_to_flow_json():
    """锚点只是 studio 里的东西，绝不能出现在推给引擎的 flow.json 里。"""
    from studio.publish import game_to_flow_json

    game = _game()
    game.calibration = [Anchor("设置", 1243, 280, 1330, 300)]
    text = repr(game_to_flow_json(game))
    assert "calibration" not in text
    assert "1243" not in text or "设置" not in text
