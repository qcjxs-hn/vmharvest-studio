import base64
import hashlib
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace
import zipfile

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from studio import component_update as u, update_runtime as rt


@pytest.fixture
def site(tmp_path, monkeypatch):
    web = tmp_path / "www"
    web.mkdir()
    key = Ed25519PrivateKey.generate()
    raw_key = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(u, "PUBLIC_KEY", base64.b64encode(raw_key).decode("ascii"))
    handler = partial(SimpleHTTPRequestHandler, directory=web)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    root = tmp_path / "private"
    root.mkdir()

    def publish(version="1.3.0", *, exe=b"fixture-exe", extra=(), component=u.COMPONENT):
        directory = web / "components" / u.COMPONENT / version
        directory.mkdir(parents=True)
        artifact = f"{u.APP}-{version}-win64.zip"
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(f"{u.APP}/{u.APP}.exe", exe)
            archive.writestr(f"{u.APP}/_internal/fixture.dll", b"signed-test-library")
            for name in extra:
                archive.writestr(name, b"fixture")
        data = stream.getvalue()
        (directory / artifact).write_bytes(data)
        body = json.dumps(dict(schema=1, component=component, version=version, artifact=artifact,
                               sha256=hashlib.sha256(data).hexdigest(), size=len(data))).encode()
        (directory / "manifest.json").write_bytes(body)
        (directory / "manifest.json.sig").write_bytes(key.sign(body))
        (directory.parent / "latest.json").write_bytes(body)
        return directory

    yield root, base, publish
    server.shutdown()
    server.server_close()
    thread.join()


def test_signed_http_installs_and_preserves_workspace(site):
    root, base, publish = site
    workspace = rt.data_dir(root) / "studio.json"
    workspace.write_bytes(b"saved local workspace")
    publish()
    release = u.check("1.2.0", base)
    assert not u.check("1.3.0", base)
    exe = u.prepare(root, release, base)
    assert exe.read_bytes() == b"fixture-exe" and u.active_release(root) is None
    u.activate(root, release)
    assert u.active_release(root) == release
    (exe.parent / "_internal/fixture.dll").write_bytes(b"changed")
    with pytest.raises(ValueError):
        u.prepare(root, release, base)
    assert workspace.read_bytes() == b"saved local workspace"


@pytest.mark.parametrize("damage", ["signature", "older", "index", "digest", "component", "traversal", "case"])
def test_rejects_inconsistent_release(site, damage):
    root, base, publish = site
    extras = {"traversal": [f"{u.APP}/_internal/../outside"], "case": [f"{u.APP}/_internal/FIXTURE.DLL"]}
    p = publish(extra=extras.get(damage, []), component="studio" if damage == "component" else u.COMPONENT)
    if damage in ("signature", "older"):
        (p / "manifest.json.sig").write_bytes(b"x" * 64)
    if damage == "index":
        with (p.parent / "latest.json").open("ab") as file:
            file.write(b" ")
    if damage == "digest":
        with next(p.glob("*.zip")).open("ab") as file:
            file.write(b"x")
    with pytest.raises((ValueError, InvalidSignature)):
        release = u.check("1.4.0" if damage == "older" else "1.2.0", base)
        u.prepare(root, release, base)
    assert not (root / "current").exists()
    assert not list(root.rglob("*.exe"))


@pytest.mark.skipif(os.name != "nt", reason="Windows process and ACL test")
def test_startup_handoff_and_rollback(site, tmp_path, monkeypatch):
    from win32com.shell import shell
    monkeypatch.setattr(shell, "SHGetKnownFolderPath", lambda *args: str(tmp_path))
    root = rt.state_root()
    assert rt.state_root() == root
    _, base, publish = site
    # A windowless fixture acts as the child process in the actual Windows handoff.
    source = tmp_path / "fixture.cs"
    source.write_text(r'''
using System;
using System.IO;
using System.Reflection;
using System.Threading;
class Fixture {
    static int Main(string[] args) {
        if (args.Length != 2 || args[0] != "--business-update-start") return 2;
        var app = new FileInfo(Assembly.GetExecutingAssembly().Location).Directory;
        var d = Path.Combine(app.Parent.Parent.FullName, "start-" + args[1]);
        File.WriteAllText(Path.Combine(d, "ready"), "");
        for (int n=0; n<100 && !File.Exists(Path.Combine(d,"proceed")); n++) Thread.Sleep(50);
        File.WriteAllText(Path.Combine(d, "alive"), "");
        for (int n=0; n<100 && !File.Exists(Path.Combine(d,"commit")); n++) Thread.Sleep(50);
        return 0;
    }
}''', encoding="utf-8")
    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    exe = tmp_path / "fixture.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", f"/out:{exe}", str(source)], check=True)
    publish(exe=exe.read_bytes())
    first = u.check("1.2.0", base)
    u.prepare(root, first, base)
    workspace = rt.data_dir(root) / "studio.json"
    workspace.write_bytes(b"unchanged")
    rt.switch(root, first, workspace, workspace.parent)
    assert u.active_release(root) == first
    publish("1.4.0", exe=b"invalid executable")
    broken = u.check(first.version, base)
    u.prepare(root, broken, base)
    with pytest.raises(OSError):
        rt.switch(root, broken, workspace, workspace.parent)
    assert u.active_release(root) == first and workspace.read_bytes() == b"unchanged"
    def interrupted():
        raise OSError("marker write failed")
    with pytest.raises(OSError):
        u.activate(root, broken, interrupted)
    assert u.active_release(root) == first


def test_save_cancel_or_failure_keeps_old_window(monkeypatch):
    from studio.update_ui import UpdateController, QMessageBox
    calls = []
    window = SimpleNamespace(publish_page=SimpleNamespace(worker=None), ws=SimpleNamespace(path=None),
                             dirty=True, save_workspace=lambda **kwargs: calls.append("save"))
    updater = SimpleNamespace(window=window, _work=lambda *args: calls.append("switch"))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Cancel)
    UpdateController._restart(updater, None)
    assert calls == []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Save)
    UpdateController._restart(updater, None)
    assert calls == ["save"]


def test_background_check_offers_clickable_verified_update(site, monkeypatch):
    import time
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QPushButton, QWidget
    from studio.update_ui import UpdateController

    root, base, publish = site
    publish()
    monkeypatch.setenv("VMHARVEST_COMPONENT_BASE_URL", base)
    monkeypatch.setattr(rt, "state_root", lambda: root)
    app = QApplication.instance() or QApplication([])
    window = QWidget()
    window.btn_update = QPushButton(window)
    window.notify = lambda *args: None
    controller = UpdateController(window)
    downloaded = []
    monkeypatch.setattr(controller, "_restart", downloaded.append)

    def process_until(predicate):
        end = time.monotonic() + 8
        while not predicate() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert predicate()

    try:
        process_until(lambda: window.btn_update.text() == "更新" and window.btn_update.isEnabled())
        window.btn_update.click()
        process_until(lambda: bool(downloaded))
        release = downloaded[0]
        assert release.version == "1.3.0" and u.installed_release(root, release.folder) == release
        assert u.active_release(root) is None
    finally:
        controller.timer.stop()
        window.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows workspace layout")
def test_frozen_workspace_respects_portable_marker(tmp_path, monkeypatch):
    from studio import __main__ as entry
    from sys import modules
    monkeypatch.setattr(modules["sys"], "frozen", True, raising=False)
    folder = tmp_path / "program"
    folder.mkdir()
    root = tmp_path / "user"
    root.mkdir()
    monkeypatch.setattr(entry, "app_dir", lambda: folder)
    monkeypatch.setattr(rt, "state_root", lambda: root)
    assert entry.user_data_dir() == root / "workspace"
    (folder / "portable.flag").touch()
    assert entry.user_data_dir() == folder / "data"
    (folder / "portable.flag").unlink()
    assert entry.user_data_dir() == folder / "data"


def test_close_waits_for_environment_and_publish_workers_without_freezing(monkeypatch):
    import time
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from studio.main_window import MainWindow
    from studio.page_overview import EnvWorker

    app = QApplication.instance() or QApplication([])
    gate = threading.Event()
    monkeypatch.setattr(EnvWorker, "run", lambda _: gate.wait(5))
    window = MainWindow(probe_environment=False)
    assert window.overview.worker is None
    window.overview.probes_enabled = True
    window.overview.probe_env()
    worker = window.overview.worker
    publishing = EnvWorker(window.ws)
    window.publish_page.worker = publishing
    publishing.start()
    try:
        assert not window.close()
        assert window.overview.worker is worker and window._close_retry.isActive()
        assert window.publish_page.worker is publishing
        assert worker.isInterruptionRequested()
    finally:
        gate.set()
    end = time.monotonic() + 3
    while window.overview.worker and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert window.overview.worker is None and window.publish_page.worker is None
