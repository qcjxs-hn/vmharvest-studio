"""dispatcher_game_id 要能随脚本一路走到采集端。

背景：采集端（电脑端 EXE / 手机 app）按数字 ``game_id`` 派单，脚本服务器按
``key`` 分目录，两边原先靠采集端一张写死的映射表对齐——调度器一加新游戏，
采集端就得改代码重打包。现在由 Studio 把编号写进 ``flow.json`` 的
``game.dispatcher_game_id``，采集端读脚本就知道是哪个游戏。

这条链路任何一环丢掉这个字段，采集端就退回"按名字猜"，而名字经常对不上
（脚本叫「梦幻新诛仙：轻享」，调度器叫「梦幻新诛仙」）。所以这里逐环钉住。
"""

import json

from studio import publish as pub
from studio.model import Game, Workspace, demo_workspace


def _game_with_id(value, key="mygame"):
    game = demo_workspace().games[0]
    game.key = key
    game.dispatcher_game_id = value
    return game


# ---------------------------------------------------------------------------
def test_flow_json_writes_dispatcher_game_id():
    game = _game_with_id(9005)
    payload = pub.game_to_flow_json(game)
    assert payload["game"]["dispatcher_game_id"] == 9005


def test_flow_json_omits_when_unset():
    """没配就别写空壳，免得采集端以为配了个 0。"""
    game = _game_with_id(0)
    payload = pub.game_to_flow_json(game)
    assert "dispatcher_game_id" not in payload["game"]


def test_published_flow_json_carries_it(tmp_path):
    """真正发出去的字节里必须带这个字段。"""
    game = _game_with_id(9005)
    result = pub.publish_release(game, tmp_path)
    assert result.ok, result.message
    written = json.loads((result.flow_path).read_text(encoding="utf-8"))
    assert written["game"]["dispatcher_game_id"] == 9005


def test_release_fails_loudly_if_field_lost(tmp_path, monkeypatch):
    """万一以后有人改了序列化把它漏掉，发布要当场报错而不是静默降级。"""
    game = _game_with_id(9005)
    real = pub.game_to_flow_json

    def broken(g):
        payload = real(g)
        payload["game"].pop("dispatcher_game_id", None)
        return payload

    monkeypatch.setattr(pub, "game_to_flow_json", broken)
    monkeypatch.setattr(pub, "flow_json_text",
                        lambda g: json.dumps(broken(g), ensure_ascii=False, indent=2))
    result = pub.publish_release(game, tmp_path)
    assert not result.ok
    assert "dispatcher_game_id" in result.message


def test_release_mentions_missing_id(tmp_path):
    """没填时发布成功，但要在结果里说明——装到远程机上会不稳。"""
    game = _game_with_id(0)
    result = pub.publish_release(game, tmp_path)
    assert result.ok
    assert "game_id" in result.message


# ---------------------------------------------------------------------------
def test_import_roundtrip_keeps_id():
    """从别人发出去的 flow.json 反向导入，编号不能丢。"""
    game = _game_with_id(9005)
    raw = pub.game_to_flow_json(game)
    back = pub.game_from_flow_json(raw)
    assert back.dispatcher_game_id == 9005


def test_workspace_roundtrip_keeps_id(tmp_path):
    ws = demo_workspace()
    ws.games[0].dispatcher_game_id = 9004
    path = tmp_path / "ws.json"
    ws.save(path)
    loaded = Workspace().load(path)
    assert loaded.games[0].dispatcher_game_id == 9004


def test_bad_value_reads_as_unset():
    """脏数据（字符串/负数/垃圾）读进来自动当没配，不能炸。"""
    assert Game.from_dict({"key": "x", "dispatcher_game_id": "9005"}).dispatcher_game_id == 9005
    assert Game.from_dict({"key": "x", "dispatcher_game_id": "-3"}).dispatcher_game_id == 0
    assert Game.from_dict({"key": "x", "dispatcher_game_id": "abc"}).dispatcher_game_id == 0
    assert Game.from_dict({"key": "x"}).dispatcher_game_id == 0
