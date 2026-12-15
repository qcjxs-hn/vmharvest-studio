"""新游戏按发布的编号提供清单，无需升级采集端映射表。"""
import json
import urllib.request

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from studio import publish as pub
from studio.model import demo_workspace
from studio.server import ReleaseServer


@pytest.fixture
def release(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(pub, "_signing_key", lambda root: key)
    monkeypatch.setattr(pub, "signing_key_setting", lambda: "")
    game = demo_workspace().games[0]
    game.key, game.dispatcher_game_id = "never_built_in", 78231
    result = pub.publish_release(game, tmp_path, version="v1")
    assert result.ok, result.message
    return game, key, pub.releases_dir(tmp_path)


def test_published_id_manifest_is_signed_and_served(release):
    game, key, root = release
    alias = root / "by-game-id" / str(game.dispatcher_game_id) / "latest.json"
    assert alias.read_bytes() == (root / game.key / "latest.json").read_bytes()
    key.public_key().verify(alias.with_suffix(".json.sig").read_bytes(), alias.read_bytes())
    assert json.loads(alias.read_bytes())["dispatcher_game_id"] == 78231
    server = ReleaseServer(root, host="127.0.0.1", port=0)
    assert server.start(), server.error
    try:
        with urllib.request.urlopen(server.base_url + "/releases/by-game-id/78231/latest.json") as r:
            assert r.read() == alias.read_bytes()
    finally:
        server.stop()


def test_existing_releases_get_id_indexes_without_resigning(release):
    game, key, root = release
    alias = root / "by-game-id" / "78231" / "latest.json"
    alias.unlink()
    alias.with_suffix(".json.sig").unlink()
    canonical = root / game.key / "latest.json"
    previous = canonical.read_bytes()
    assert pub.refresh_game_id_indexes(root) == 1
    assert alias.read_bytes() == previous
    key.public_key().verify(alias.with_suffix(".json.sig").read_bytes(), previous)


def test_duplicate_game_id_is_rejected(release):
    game, _key, root = release
    game.key = "different_game"
    result = pub.publish_release(game, root, version="v2")
    assert not result.ok and "78231" in result.message


def test_changing_id_removes_old_lookup(release):
    game, _key, root = release
    game.dispatcher_game_id = 99117
    result = pub.publish_release(game, root, version="v2")
    assert result.ok, result.message
    assert not (root / "by-game-id" / "78231" / "latest.json").exists()
    assert (root / "by-game-id" / "99117" / "latest.json").is_file()
