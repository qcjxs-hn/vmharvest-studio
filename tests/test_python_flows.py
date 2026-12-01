"""本地工作区、桌面导出和签名热更新都保留每个游戏自己的 Python 流程。"""
import hashlib
import io
import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from studio import publish
from studio.model import Flow, Game, Target, Workspace, demo_workspace
from studio.server import ReleaseServer


def game_for(key):
    source = f'def run(ctx):\n    if ctx.visible("背包"):\n        ctx.shot("01_{key}.png")\n'
    return Game(key=key, name=key, package="test.game", active_flow="bag",
                flows=[Flow(key="bag", label="背包", python_source=source)])


def test_python_only_metadata_has_no_legacy_mirror():
    game = game_for("first")
    raw = publish.game_to_flow_json(game)
    assert raw["python_flows"] == {"bag": {"path": "python_flows/bag.py", "runtime": "python-v1"}}
    assert raw["flows"]["bag"] == {"label": "背包", "blocks": []}
    assert not raw["blocks"]
    assert not game.errors()


def test_workspace_export_and_import_roundtrip(tmp_path):
    game = demo_workspace().games[0]
    ordinary = game.active()
    game.flows.append(game_for("first").active())
    other = game_for("second")
    ws = Workspace(games=[game, other])
    ws.save(tmp_path / "studio.json")
    a, b = Workspace().load(tmp_path / "studio.json").games
    assert a.active_flow == ordinary.key
    assert a.flow_by_key("bag").python_source == game.flow_by_key("bag").python_source
    assert a.flow_by_key("bag").python_source != b.flow_by_key("bag").python_source

    package = publish.build_export(ws, a, Target())
    with zipfile.ZipFile(io.BytesIO(publish.make_zip(package))) as archive:
        assert archive.read("python_flows/bag.py") == a.flow_by_key("bag").python_source.encode()
    package.write(tmp_path / "export")
    raw = json.loads(package.files[f"{a.key}.flow.json"])
    load = lambda: publish.game_from_flow_json(raw, source_dir=tmp_path / "export")
    restored = load()
    assert restored.active_flow == ordinary.key
    assert restored.flow_by_key("bag").python_source == a.flow_by_key("bag").python_source
    raw["python_flows"]["bag"]["path"] = "../elsewhere.py"
    with pytest.raises(ValueError):
        load()
    raw["python_flows"]["bag"]["path"] = "python_flows/bag.py"
    raw["flows"]["bag"]["blocks"] = [{"action": "wait", "seconds": 1}]
    with pytest.raises(ValueError, match="不一致"):
        load()


def test_existing_native_source_through_studio(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QFileDialog
    from studio.page_flows import FlowPage

    original = Path(__file__).resolve().parents[2] / "_fy_keys" / "62_collect_v3.py"
    if not original.is_file():
        pytest.skip("验收样本 62_collect_v3.py 未安装")
    data = original.read_bytes()
    game = game_for("first")
    ws = Workspace(games=[game])
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    page = FlowPage()
    page.bind(game)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(original), ""))
    page.btn_import_python.click()
    native = page.current_flow()
    assert "main()" in page.python_status.text()
    assert "__main__" in page.python_status.text()
    page.set_as_default()
    assert game.active_flow == native.key
    assert native.python_source.encode() == data
    assert not game.errors()
    ws.save(tmp_path / "ws.json")
    assert Workspace().load(tmp_path / "ws.json").games[0].active().python_source.encode() == data
    output = tmp_path / "published"
    release = publish.publish_release(game, output, version="v1")
    assert release.ok, release.message
    assert release.latest["min_app_version"] == 102
    raw = json.loads(release.flow_path.read_bytes())
    path = native.python_path()
    assert raw["python_flows"][native.key] == {"path": path, "runtime": "python-v1"}
    assert raw["flows"][native.key] == {"blocks": [], "label": original.stem}
    item = next(row for row in release.latest["files"] if row["path"] == path)
    assert item == {"path": path, "size": len(data), "required": True,
                    "sha256": hashlib.sha256(data).hexdigest()}
    assert (release.flow_path.parent / path).read_bytes() == data
    assert publish.game_from_flow_json(raw, source_dir=release.flow_path.parent).active().python_source.encode() == data
    export = publish.export_target(ws, game, Target(), tmp_path / "export")
    assert (export.directory / path).read_bytes() == data
    assert "vmharvest.exe --serve" not in export.files["run.bat"]
    with pytest.raises(ValueError, match="旧引擎"):
        publish.export_target(ws, game, Target(), tmp_path / "other", sync_vm=True)
    assert not publish.push(ws, game, Target(), output_root=tmp_path / "blocked", sync_vm=True).ok
    assert not (tmp_path / "blocked").exists()
    native.python_source += "\n# 新增采集辅助函数\ndef custom_page_count():\n    return 7\n"
    newer = publish.publish_release(game, output, version="v2")
    assert newer.ok
    assert (newer.flow_path.parent / path).read_bytes() == native.python_source.encode()
    native.python_source += "\ndef syntax_error(:"
    assert not publish.publish_release(game, output, version="broken").ok
    assert json.loads(release.latest_path.read_bytes())["version"] == "v2"
    page.close()
    app.processEvents()


@pytest.mark.parametrize("source, entry", [
    ("def main():\n    return sum(range(5))\n", "main()"),
    ("def run(ctx):\n    for point in ctx.list_points():\n        ctx.tap(*point)\n", "run(ctx)"),
    ("if __name__ == '__main__':\n    print('采集流程')\n", "__main__"),
])
def test_general_python_source_is_accepted_without_execution(tmp_path, source, entry):
    from studio.page_flows import _python_preview
    game = game_for("unrelated")
    flow = game.active()
    # 若发布层执行模块顶级代码，这个测试将无法完成。
    flow.python_source = "raise RuntimeError('publish must only read source')\n" + source
    assert entry in _python_preview(flow.python_source)
    assert not game.errors()
    result = publish.publish_release(game, tmp_path, "v1")
    assert result.ok and result.latest["min_app_version"] == 102
    assert (result.flow_path.parent / flow.python_path()).read_bytes() == flow.python_source.encode()
    assert json.loads(result.flow_path.read_bytes())["python_flows"][flow.key]["runtime"] == "python-v1"


def test_unused_builtin_template_survives_only_in_workspace(tmp_path):
    from studio.presets import PRESETS
    template = next(p for p in PRESETS if p.key == "coord_key").to_block(Game())
    game = game_for("example")
    game.blocks.append(template)
    flow = game.active()
    flow.floating.append({"id": "free", "kind": "block", "block": "coord_key"})
    assert not publish.validate_before_push(game)
    assert "coord_key" not in publish.game_to_flow_json(game)["blocks"]
    assert game.block_by_key("coord_key") is template and flow.floating[0]["block"] == "coord_key"
    untouched = game.as_dict()
    legacy = Flow(key="legacy", label="引用模板",
                  items=[{"kind": "block", "block": "coord_key", "id": "used"}])
    game.flows.append(legacy)
    assert any("占位符" in error.message for error in publish.validate_before_push(game))
    assert not publish.publish_release(game, tmp_path / "used").ok
    for attr, value in (("fragments", {"frag": ["coord_key"]}), ("blocks", [])):
        game = Game.from_dict(untouched)
        if attr == "fragments":
            game.fragments = value
        else:
            game.block_by_key("coord_key").label = "自定义积木"
        assert any("占位符" in error.message for error in publish.validate_before_push(game))


def test_game_editor_import_reload_save_and_invalid_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton
    from studio.page_flows import FlowPage

    app = QApplication.instance() or QApplication([])
    a, b = game_for("first"), game_for("second")
    page = FlowPage()
    page.bind(a)
    page.btn_new_python.click()
    assert page.current_flow() is not a.active()
    assert a.active_flow == "bag"
    imported = tmp_path / "extra.py"
    imported.write_bytes(b.active().python_source.encode())
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(imported), ""))
    page.btn_import_python.click()
    assert page.current_flow().key == "extra"
    assert "校验通过" in page.python_status.text()
    page.python_editor.setPlainText("unfinished =")
    page.validate_python()
    assert "第 1 行" in page.python_status.text()
    draft = tmp_path / "draft.py"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(draft), ""))
    commands = {button.text(): button for button in page.findChildren(QPushButton)}
    help_messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda _, title, text: help_messages.append(text))
    commands["Python 流程帮助"].click()
    assert "ctx.sections" in help_messages[0] and "ctx.output_dir" in help_messages[0]
    commands["另存 .py 草稿"].click()
    assert draft.read_text() == "unfinished ="
    assert not publish.publish_release(a, tmp_path / "out").ok
    assert not (tmp_path / "out/releases/latest.json").exists()
    page.bind(b)
    assert page.current_flow().python_source == b.active().python_source
    page.bind(a)
    page._switch_flow("extra")
    assert page.python_editor.toPlainText() == "unfinished ="
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    commands["从 .py 重新载入"].click()
    assert page.current_flow().python_source == imported.read_bytes().decode()
    assert page.current_flow().key == "extra"
    page.duplicate_flow("extra")
    assert page.current_flow().key != "extra"
    assert page.current_flow().python_source == a.flow_by_key("extra").python_source
    page.close()
    app.processEvents()


def signing_key(tmp_path, monkeypatch):
    signer = Ed25519PrivateKey.generate()
    key = tmp_path / "test-publisher.pem"
    key.write_bytes(signer.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    monkeypatch.setenv("VMHARVEST_STUDIO_SIGNING_KEY", str(key))
    return signer.public_key()


def test_signed_concurrent_games_serve_each_required_resource(tmp_path, monkeypatch):
    public_key = signing_key(tmp_path, monkeypatch)
    games = [game_for("first"), game_for("second")]
    output = tmp_path / "published"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda g: publish.publish_release(g, output, version="v1"), games))
    assert all(r.ok for r in results), [r.message for r in results]
    server = ReleaseServer(output, host="127.0.0.1", port=0)
    assert server.start(), server.error
    try:
        base = f"http://127.0.0.1:{server._httpd.server_port}/releases"

        def fetch(path):
            with urlopen(base + path, timeout=3) as response:
                return response.read()

        for key in ["first", "second", ""]:
            prefix = f"/{key}" if key else ""
            manifest = fetch(prefix + "/latest.json")
            signature = fetch(prefix + "/latest.json.sig")
            public_key.verify(signature, manifest)
            payload = json.loads(manifest)
            game = next(g for g in games if g.key == payload["game_key"])
            assert not key or game.key == key
            assert {f["path"] for f in payload["files"] if f["required"]} == {
                "flow.json", "python_flows/bag.py"}
            for item in payload["files"]:
                data = fetch(prefix + "/v1/" + item["path"])
                assert len(data) == item["size"]
                assert hashlib.sha256(data).hexdigest() == item["sha256"]
                if item["path"].endswith(".py"):
                    assert data.decode() == game.active().python_source
            assert publish.verify_release(output, game_key=key)[0]
    finally:
        server.stop()


def test_signature_or_source_tampering_and_bad_key_fail_closed(tmp_path, monkeypatch):
    signing_key(tmp_path, monkeypatch)
    output = tmp_path / "published"
    game = game_for("first")
    result = publish.publish_release(game, output, "v1")
    assert result.ok
    base = result.latest_path.parent
    sig = base / "latest.json.sig"
    original_body, original_sig = result.latest_path.read_bytes(), sig.read_bytes()
    sig.write_bytes(b"broken")
    assert not publish.verify_release(output, game_key=game.key)[0]
    sig.write_bytes(original_sig)
    (base / "v1/python_flows/bag.py").write_bytes(b"changed")
    assert not publish.verify_release(output, game_key=game.key)[0]
    monkeypatch.setenv("VMHARVEST_STUDIO_SIGNING_KEY", str(tmp_path / "missing.pem"))
    assert not publish.publish_release(game, output, "v2").ok
    assert result.latest_path.read_bytes() == original_body
    assert sig.read_bytes() == original_sig
    monkeypatch.delenv("VMHARVEST_STUDIO_SIGNING_KEY")
    assert publish.publish_release(game, output, "v2").ok
    assert not sig.exists() and not (base.parent / "latest.json.sig").exists()
    assert publish.verify_release(output, game_key=game.key)[0]


def test_independent_server_appends_to_existing_data_root_and_releases(tmp_path, monkeypatch):
    key = signing_key(tmp_path, monkeypatch)
    data = tmp_path / "script-releases"
    component = data / "components/agent/stable.json"
    component.parent.mkdir(parents=True)
    component.write_bytes(b"component-owned")
    original, game = game_for("previous"), game_for("current")
    ws = Workspace(games=[original, game])
    seeded = publish.publish_release(original, data, "v1")
    assert seeded.ok
    previous = {p: p.read_bytes() for p in seeded.latest_path.parent.rglob("*") if p.is_file()}
    target = Target(kind="version_server", release_dir=str(data))
    fallback = tmp_path / "unused"
    result = publish.push(ws, game, target, version="v2", output_root=fallback, sync_vm=True, deploy_keys=True)
    assert result.ok and result.directory == data / "releases" and not result.zip_bytes
    for prefix in (result.directory, result.directory / game.key):
        raw = (prefix / "latest.json").read_bytes()
        key.verify((prefix / "latest.json.sig").read_bytes(), raw)
        assert json.loads(raw)["game_key"] == game.key
    assert (result.directory / game.key / "v2/python_flows/bag.py").read_bytes() == game.active().python_source.encode()
    target.release_dir = str(result.directory)
    assert publish.push(ws, game, target, version="v3", output_root=fallback).ok
    assert component.read_bytes() == b"component-owned"
    assert not (result.directory / "releases").exists() and not fallback.exists()
    for path, body in previous.items():
        assert path.read_bytes() == body


def test_independent_server_requires_directory_and_signing_key(tmp_path, monkeypatch):
    game = game_for("active")
    ws = Workspace(games=[game])
    target = Target(kind="version_server")
    fallback = tmp_path / "unused"
    for invalid in ("", "http://example.invalid"):
        target.release_dir = invalid
        result = publish.push(ws, game, target, output_root=fallback)
        assert not result.ok and "目录" in result.steps[-1][2] and not fallback.exists()
    target.release_dir = str(tmp_path / "data")
    assert publish.push(ws, game, target, dry_run=True).ok
    assert not (tmp_path / "data").exists()
    result = publish.push(ws, game, target)
    assert not result.ok and "签名" in result.steps[-1][2]
    assert not list((tmp_path / "data").rglob("*.json"))
    exposed = tmp_path / "data/components/signing.pem"
    exposed.parent.mkdir()
    exposed.write_bytes(b"placeholder")
    monkeypatch.setenv(publish.SIGNING_KEY_ENV, str(exposed))
    result = publish.push(ws, game, target)
    assert not result.ok and "静态发布服务目录" in result.steps[-1][2]
    assert not list((tmp_path / "data").rglob("*.json"))


def test_independent_target_dialog_and_publish_page(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QFileDialog
    from studio.page_publish import PublishPage, TargetDialog

    app = QApplication.instance() or QApplication([])
    dialog = TargetDialog()
    dialog.f_kind.setCurrentIndex(dialog.f_kind.findData("version_server"))
    assert dialog.f_kind.currentText() == "独立版本服务器（发布游戏脚本）"
    assert not dialog.pick_release.isHidden() and not dialog.save_button.isEnabled()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    dialog.pick_release.click()
    assert dialog.save_button.isEnabled()
    target = Target.from_dict(dialog.result_target().as_dict())
    assert target.kind == "version_server" and target.release_dir == str(tmp_path)
    game = game_for("first")
    ws = Workspace(games=[game], targets=[target])
    own = tmp_path / "releases/first"
    own.mkdir(parents=True)
    (own / "latest.json").write_text('{"version":"v_game"}')
    (own.parent / "latest.json").write_text('{"version":"v_alias"}')
    page = PublishPage()
    page.bind(ws, game)
    assert page.serve_card.isHidden() and not page._servers
    assert not page.chk_sync.isEnabled() and not page.chk_keys.isEnabled()
    assert "v_game" in page.version_hint.text() and "v_alias" not in page.version_hint.text()
    page.close()
    dialog.close()
    app.processEvents()
