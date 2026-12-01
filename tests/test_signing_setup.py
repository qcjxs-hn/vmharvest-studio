import hashlib
import json
import os
import shutil

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from studio import publish
from studio.signing_setup import backfill


def package(root, game, version="v1"):
    out = root / game / version
    out.mkdir(parents=True)
    data = json.dumps({"game": {"key": game}}).encode()
    (out / "flow.json").write_bytes(data)
    body = json.dumps({"schema": 1, "game_key": game, "version": version, "files": [
        {"path": "flow.json", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "required": True}
    ]}, indent=2).replace("\n", "\r\n").encode()
    (out.parent / "latest.json").write_bytes(body)
    (root / "latest.json").write_bytes(body)
    return out.parent / "latest.json"


def run_backfill(root, key):
    return backfill(root, ["aa", "bb", "unreleased"], lambda: key, lambda: pytest.fail("unexpected key creation"),
                    lambda: None)


def test_only_active_original_bytes_and_independent_alias(tmp_path):
    aa, bb = package(tmp_path, "aa"), package(tmp_path, "bb")
    backup = tmp_path / "backup/aa"
    backup.mkdir(parents=True)
    shutil.copy(aa, backup / "latest.json")
    originals = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob("*.json")}
    signer = Ed25519PrivateKey.generate()
    results = run_backfill(tmp_path, signer)
    assert all(x["created"] for x in results["manifests"])
    assert {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.sig")} == {
        "aa/latest.json.sig", "bb/latest.json.sig", "latest.json.sig"}
    all_signatures = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob("*.sig")}
    for p in (aa, bb, tmp_path / "latest.json"):
        signer.public_key().verify(p.with_suffix(".json.sig").read_bytes(), originals[p][0])
    assert not any(x["created"] for x in run_backfill(tmp_path, signer)["manifests"])
    for p, before in (originals | all_signatures).items():
        assert (p.read_bytes(), p.stat().st_mtime_ns) == before


@pytest.mark.parametrize("damage", ["alias", "game", "version", "size", "sha", "dot", "alternate",
                                     "duplicate", "existing_signature", "hardlink", "unlisted_source"])
def test_rejects_entire_batch_before_key_or_signature_writes(tmp_path, damage):
    package(tmp_path, "aa")
    bb = package(tmp_path, "bb")
    contents = json.loads(bb.read_bytes())
    row = contents["files"][0]
    if damage == "alias":
        (tmp_path / "latest.json").write_bytes(bb.read_bytes() + b" ")
    elif damage == "existing_signature":
        bb.with_suffix(".json.sig").write_bytes(b"x" * 64)
    elif damage == "hardlink":
        os.link(bb, tmp_path / "also-linked")
    elif damage == "unlisted_source":
        path = bb.parent / "v1/flow.json"
        data = json.dumps({"game": {"key": "bb"}, "python_flows": {"run": {"path": "python_flows/run.py"}}}).encode()
        path.write_bytes(data)
        row.update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
    elif damage in ("game", "version"):
        contents[{"game": "game_key", "version": "version"}[damage]] = {"game": "aa", "version": "../aa"}[damage]
    elif damage == "duplicate":
        contents["files"] += [dict(row)]
    elif damage in ("dot", "alternate"):
        row["path"] = {"dot": "x/../flow.json", "alternate": "flow.json:stuff"}[damage]
    elif damage == "size":
        row["size"] += 1
    else:
        row["sha256"] = "0" * 64
    if damage not in ("alias", "hardlink", "existing_signature"):
        bb.write_text(json.dumps(contents), encoding="utf-8")
        (tmp_path / "latest.json").write_bytes(bb.read_bytes())
    key = Ed25519PrivateKey.generate()
    with pytest.raises(ValueError):
        backfill(tmp_path, ["aa", "bb"], lambda: key, lambda: pytest.fail(), lambda: pytest.fail())
    assert not (tmp_path / "aa/latest.json.sig").exists()
    if damage == "existing_signature":
        assert bb.with_suffix(".json.sig").read_bytes() == b"x" * 64


def test_absent_key_cannot_replace_existing_signature(tmp_path):
    p = package(tmp_path, "aa")
    p.with_suffix(".json.sig").write_bytes(b"x" * 64)
    with pytest.raises(ValueError):
        backfill(tmp_path, ["aa"], lambda: None, lambda: pytest.fail(), lambda: pytest.fail())


def test_registry_fallback_and_explicit_process_precedence(monkeypatch):
    monkeypatch.setattr(publish, "user_signing_setting", lambda: "stored-key")
    assert publish.signing_key_setting() == "stored-key"
    monkeypatch.setenv(publish.SIGNING_KEY_ENV, "session-key")
    assert publish.signing_key_setting() == "session-key"


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL")
def test_private_key_creation_and_reuse(tmp_path, monkeypatch):
    from studio.windows_signing import UserKey, shell

    monkeypatch.setattr(shell, "SHGetFolderPath", lambda *args: str(tmp_path))
    store = UserKey(tmp_path / "unserved")
    assert store.load() is None
    first = store.create()
    public = first.public_key()
    public.verify(store.load().sign(b"test"), b"test")
    with pytest.raises(FileExistsError):
        store.create()
    public.verify(store.load().sign(b"test"), b"test")
    with pytest.raises(ValueError):
        UserKey(store.private_dir).load()
