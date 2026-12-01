"""模型文件随脚本分发：studio 侧（发布 + 校验）。

需求见 ``docs/req-model-distribution.md``。这里只测 studio 写出来的东西
是否符合协议——设备的拉取行为在各自的仓库里测。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from studio import publish  # noqa: E402
from studio.model import Game, ModelSetting  # noqa: E402


def _game(tmp_path: Path, *model_files: Path) -> Game:
    game = Game(key="demo", name="演示", package="com.demo")
    game.cv = ModelSetting(mode="builtin",
                           publish_files=[str(p) for p in model_files])
    return game


def _onnx(tmp_path: Path, name: str = "pair_net.onnx", size: int = 1024) -> Path:
    path = tmp_path / name
    path.write_bytes(b"\x00ONNX" + b"\x00" * size)
    return path


def test_no_model_files_keeps_release_clean(tmp_path):
    """没配 publish_files 时，发布产物不许多出任何东西。"""
    game = Game(key="demo", name="演示", package="com.demo")
    game.cv = ModelSetting(mode="off")
    result = publish.publish_release(game, tmp_path, version="1.0.0")
    assert result.ok, result.message
    assert result.model_paths == []
    version_dir = tmp_path / "releases" / "demo" / "1.0.0"
    assert not (version_dir / "models").exists()
    latest = json.loads((tmp_path / "releases" / "demo" / "latest.json").read_text("utf-8"))
    assert not [f for f in latest["files"] if f["path"].startswith("models/")]


def test_model_files_are_published_under_models(tmp_path):
    model = _onnx(tmp_path)
    result = publish.publish_release(_game(tmp_path, model), tmp_path, version="1.0.0")
    assert result.ok, result.message
    version_dir = tmp_path / "releases" / "demo" / "1.0.0"
    assert (version_dir / "models" / "pair_net.onnx").read_bytes() == model.read_bytes()
    assert "models/pair_net.onnx" in result.model_paths


def test_manifest_is_generated_when_not_supplied(tmp_path):
    model = _onnx(tmp_path)
    result = publish.publish_release(_game(tmp_path, model), tmp_path, version="1.0.0")
    assert result.ok, result.message
    manifest = json.loads(
        (tmp_path / "releases" / "demo" / "1.0.0" / "models" / "manifest.json").read_text("utf-8"))
    assert manifest == {"models": [
        {"name": "pair_net", "file": "pair_net.onnx", "enabled": True}]}


def test_manifest_is_not_guessed_beyond_name_and_file(tmp_path):
    """不猜 input_size/labels/kind——猜错了会静默认错目标。"""
    model = _onnx(tmp_path)
    publish.publish_release(_game(tmp_path, model), tmp_path, version="1.0.0")
    manifest = json.loads(
        (tmp_path / "releases" / "demo" / "1.0.0" / "models" / "manifest.json").read_text("utf-8"))
    entry = manifest["models"][0]
    assert set(entry) == {"name", "file", "enabled"}


def test_user_supplied_manifest_is_published_as_is(tmp_path):
    model = _onnx(tmp_path)
    manifest = tmp_path / "manifest.json"
    body = {"models": [{"name": "pair", "file": "pair_net.onnx",
                        "kind": "selector", "task": "ordered_match",
                        "question_rect": [1, 2, 3, 4],
                        "background_rect": [5, 6, 7, 8]}]}
    manifest.write_text(json.dumps(body), encoding="utf-8")
    result = publish.publish_release(_game(tmp_path, model, manifest), tmp_path, version="1.0.0")
    assert result.ok, result.message
    written = json.loads(
        (tmp_path / "releases" / "demo" / "1.0.0" / "models" / "manifest.json").read_text("utf-8"))
    assert written == body


def test_model_entries_are_never_required(tmp_path):
    """模型下载失败不能连带脚本一起失败。"""
    model = _onnx(tmp_path)
    result = publish.publish_release(_game(tmp_path, model), tmp_path, version="1.0.0")
    assert result.ok, result.message
    latest = json.loads((tmp_path / "releases" / "demo" / "latest.json").read_text("utf-8"))
    models = [f for f in latest["files"] if f["path"].startswith("models/")]
    assert models, "模型文件必须登记进 latest.json"
    assert all(f["required"] is False for f in models)


def test_model_entries_carry_size_and_sha256(tmp_path):
    model = _onnx(tmp_path)
    result = publish.publish_release(_game(tmp_path, model), tmp_path, version="1.0.0")
    assert result.ok, result.message
    latest = json.loads((tmp_path / "releases" / "demo" / "latest.json").read_text("utf-8"))
    entry = next(f for f in latest["files"] if f["path"] == "models/pair_net.onnx")
    assert entry["size"] == model.stat().st_size
    assert entry["sha256"] == hashlib.sha256(model.read_bytes()).hexdigest()


def test_verify_release_checks_model_files(tmp_path):
    model = _onnx(tmp_path)
    result = publish.publish_release(_game(tmp_path, model), tmp_path, version="1.0.0")
    assert result.ok, result.message
    ok, message = publish.verify_release(tmp_path, game_key="demo")
    assert ok, message
    # 改坏模型文件，校验必须失败
    target = tmp_path / "releases" / "demo" / "1.0.0" / "models" / "pair_net.onnx"
    target.write_bytes(target.read_bytes() + b"tampered")
    ok, message = publish.verify_release(tmp_path, game_key="demo")
    assert not ok
    assert "pair_net.onnx" in message


def test_missing_model_file_fails_before_writing_version_dir(tmp_path):
    """文件没了要在建版本目录**之前**失败，别留半成品。"""
    missing = tmp_path / "gone.onnx"
    game = _game(tmp_path, missing)
    result = publish.publish_release(game, tmp_path, version="1.0.0")
    assert not result.ok
    assert "模型文件读不出来" in result.message
    assert not (tmp_path / "releases" / "demo" / "1.0.0").exists()


def test_duplicate_model_names_are_rejected(tmp_path):
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.mkdir()
    second.mkdir()
    (first / "net.onnx").write_bytes(b"1")
    (second / "net.onnx").write_bytes(b"2")
    game = _game(tmp_path, first / "net.onnx", second / "net.onnx")
    issues = []
    game.cv.validate(issues)
    assert any("重名" in issue.message for issue in issues)


def test_oversized_model_is_rejected_at_validate_time(tmp_path):
    big = tmp_path / "big.onnx"
    big.write_bytes(b"\x00" * (ModelSetting.MAX_MODEL_BYTES + 1))
    issues = []
    ModelSetting(mode="builtin", publish_files=[str(big)]).validate(issues)
    assert any("超过单文件上限" in issue.message for issue in issues)


@pytest.mark.parametrize("raw", ["../evil.onnx", "sub/evil.onnx"])
def test_model_filename_cannot_escape(tmp_path, raw):
    issues = []
    ModelSetting(mode="builtin", publish_files=[raw]).validate(issues)
    assert any("不合法" in issue.message or "读不到" in issue.message for issue in issues)


def test_publish_files_roundtrip_through_studio_json():
    setting = ModelSetting(mode="builtin", publish_files=["a.onnx", "b.onnx"])
    assert ModelSetting.from_dict(setting.studio_dict()).publish_files == ["a.onnx", "b.onnx"]


def test_publish_files_not_written_into_flow_json():
    """publish_files 是 studio 发布用的，**不写进 flow.json**。"""
    setting = ModelSetting(mode="builtin", publish_files=["a.onnx"])
    assert "publish_files" not in setting.as_dict()


# --- 回归：Game 存档读回来时图像模型设置曾经整个丢掉 ----------------------
def test_vision_setting_survives_game_roundtrip():
    """``as_dict`` 写 ``cv``，``from_dict`` 以前错查 ``vision``，读到 None。

    后果是 studio.json 里的图像模型配置**从来没被读回来过**：界面永远显示
    默认的"关闭"，改完重开就丢。这条守住它。
    """
    game = Game(key="demo", name="演示")
    game.cv = ModelSetting(mode="builtin", score_min=0.5,
                           publish_files=["a.onnx"])
    restored = Game.from_dict({**game.as_dict(), "_id": "x"})
    assert restored.cv is not None, "图像模型设置读丢了"
    assert restored.cv.mode == "builtin"
    assert restored.cv.score_min == 0.5
    assert restored.cv.publish_files == ["a.onnx"]


def test_legacy_vision_key_is_still_accepted():
    """早期的存档可能用 ``vision`` 这个键名，要能读回来。"""
    raw = {"_id": "x", "key": "demo", "name": "演示",
           "vision": {"mode": "remote", "remote_url": "http://h:8000"}}
    game = Game.from_dict(raw)
    assert game.cv is not None
    assert game.cv.mode == "remote"
