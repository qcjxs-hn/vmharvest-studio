import io
import json
import os

import pytest
from PIL import Image, ImageDraw

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from studio.launchpage import stop_page_from_snapshot
from studio.model import Flow, Game, LaunchSetting
from studio.page_games import GamePage
from studio.picker import PickSnapshot
from studio.publish import launch_to_json


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def snapshot():
    frame = Image.new("RGB", (800, 600), "black")
    draw = ImageDraw.Draw(frame)
    draw.rectangle((110, 90, 170, 130), fill="white")
    draw.ellipse((140, 100, 190, 150), fill="red")
    stream = io.BytesIO()
    frame.save(stream, "PNG")
    image = QImage.fromData(stream.getvalue())
    return PickSnapshot(image, [100, 80, 200, 160], window_title="Launcher")


def game():
    return Game(key="generic_game", name="Generic", package="Game.exe", width=1280, height=720,
                flows=[Flow(key="warm", label="打开选服页"), Flow(key="entry", label="按任务选服")],
                launch=LaunchSetting(prewarm_flow="warm", task_flow="entry"))


def test_stop_feature_uses_original_capture_coordinates(app):
    result = stop_page_from_snapshot(snapshot())
    assert result["screen_size"] == [800, 600]
    assert result["region"] == [100, 80, 200, 160]
    assert len(result["image_png"]) < 512_000


def test_blank_page_feature_rejected(app):
    pick = snapshot()
    pick.shot_region = [0, 0, 50, 50]
    with pytest.raises(ValueError, match="稳定"):
        stop_page_from_snapshot(pick)


def test_pick_stop_page_persists_preview_and_publishes(app, monkeypatch):
    import studio.picker as picker
    current = game()
    page = GamePage()
    page.current = current
    page._load_launch(current)
    changes = []
    page.changed.connect(lambda: changes.append(1))
    calls = []

    def pick(*args, **kwargs):
        assert args[2] == current.window_hint()
        assert isinstance(args[2], str)
        assert kwargs["raise_on_error"] is True
        calls.append((args, kwargs))
        return snapshot()

    monkeypatch.setattr(picker, "pick_region_with_image", pick)
    try:
        page.btn_pick_stop_page.click()
        assert current.launch.stop_page and changes
        assert calls[0][1]["allow_launcher"] is True
        assert not page.stop_page_thumb.pixmap().isNull()
        assert "已拾取" in page.stop_page_status.text()
        payload = launch_to_json(current)
        assert payload["launch"]["task_flow"] == "entry"
        assert payload["launch"]["prewarm_flow"] == "warm"
        assert payload["launch"]["required_fields"] == ["server"]
        restored = LaunchSetting.from_dict(json.loads(json.dumps(current.launch.studio_dict())))
        assert restored.stop_page == current.launch.stop_page
        page.btn_clear_stop_page.click()
        assert current.launch.stop_page == {}
        assert "未设置" in page.stop_page_status.text()
    finally:
        page.deleteLater()


def test_cancel_pick_preserves_previous_page(app, monkeypatch):
    current = game()
    current.launch.stop_page = stop_page_from_snapshot(snapshot())
    previous = dict(current.launch.stop_page)
    page = GamePage()
    page.current = current
    page._load_launch(current)
    monkeypatch.setattr("studio.picker.pick_region_with_image", lambda *a, **k: None)
    page._pick_stop_page()
    assert current.launch.stop_page == previous
    page.deleteLater()


def test_pick_is_isolated_between_games(app):
    a, b = game(), game()
    b.key = "another_game"
    a.launch.stop_page = stop_page_from_snapshot(snapshot())
    page = GamePage()
    page.current = a
    page._load_launch(a)
    assert "已拾取" in page.stop_page_status.text()
    page.current = b
    page._load_launch(b)
    assert "未设置" in page.stop_page_status.text()
    page.deleteLater()


def test_deleted_launch_flow_fails_validation(app):
    current = game()
    current.launch.stop_page = stop_page_from_snapshot(snapshot())
    current.launch.task_flow = "removed"
    assert any("接单后继续流程不存在" in issue.message for issue in current.validate())


def test_clearing_prewarm_selection_publishes_an_explicit_empty_value(app):
    current = game()
    current.launch.stop_page = stop_page_from_snapshot(snapshot())
    page = GamePage()
    page.current = current
    page._load_launch(current)
    try:
        page.cbo_prewarm_flow.setCurrentIndex(0)
        payload = launch_to_json(current)["launch"]
        assert payload["prewarm_flow"] == ""
        assert payload["task_flow"] == "entry"
        restored = LaunchSetting.from_dict(json.loads(json.dumps(current.launch.studio_dict())))
        assert restored.prewarm_flow == ""
        assert restored.as_dict()["prewarm_flow"] == ""
    finally:
        page.deleteLater()


def test_clearing_all_phase_settings_still_clears_remote_configuration():
    setting = LaunchSetting.from_dict({"prewarm_flow": "warm", "task_flow": "entry", "stop_page": {"picked": True}})
    setting.prewarm_flow = setting.task_flow = ""
    setting.stop_page = {}
    assert setting.as_dict() == {"prewarm_flow": "", "task_flow": "", "stop_page": {}}


def test_button_reaches_real_capture_and_region_picker(app, monkeypatch):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    import studio.picker as picker

    current = game()
    current.launch.window_title = "Configured launcher"
    page = GamePage()
    page.current = current
    page._load_launch(current)
    page.show()
    app.processEvents()
    captured = snapshot().image.convertToFormat(QImage.Format_ARGB32)
    pixels = captured.bits().tobytes()
    observed = []

    def find(hint, **kwargs):
        assert hint == "Configured launcher" and isinstance(hint, str)
        assert kwargs["allow_launcher"]
        observed.append(hint)
        return 123

    def select(overlay):
        assert overlay.capture.window_title == "Configured launcher"
        overlay.show()
        app.processEvents()
        QTest.mousePress(overlay, Qt.LeftButton, pos=QPoint(100, 80))
        QTest.mouseMove(overlay, QPoint(199, 159))
        QTest.mouseRelease(overlay, Qt.LeftButton, pos=QPoint(199, 159))
        return overlay.result()

    monkeypatch.setattr(picker, "find_game_window", find)
    monkeypatch.setattr(picker, "grab_client_bytes", lambda _: (pixels, captured.width(), captured.height()))
    monkeypatch.setattr(picker, "window_client_rect", lambda _: (0, 0, 800, 600))
    monkeypatch.setattr(picker.RegionPicker, "exec", select)
    try:
        page.btn_pick_stop_page.click()
        assert observed == ["Configured launcher"]
        assert current.launch.stop_page["region"] == [100, 80, 200, 160]
        assert "已拾取" in page.stop_page_status.text()
        assert page.isVisible() and page.isEnabled()
        assert page.btn_pick_stop_page.isEnabled()
    finally:
        page.close()
        page.deleteLater()


@pytest.mark.parametrize("failure", ["missing_window", "capture_error"])
def test_capture_failure_is_visible_and_previous_feature_is_preserved(app, monkeypatch, failure):
    import studio.picker as picker

    current = game()
    current.launch.stop_page = stop_page_from_snapshot(snapshot())
    previous = dict(current.launch.stop_page)
    page = GamePage()
    page.current = current
    page._load_launch(current)
    page.show()
    messages = []
    page.notify.connect(lambda text, level: messages.append((text, level)))
    monkeypatch.setattr(picker, "find_game_window", lambda *_a, **_k: 0 if failure == "missing_window" else 123)

    def failed_capture(_):
        raise OSError("capture denied")

    monkeypatch.setattr(picker, "grab_client_bytes", failed_capture)
    monkeypatch.setattr(picker.RegionPicker, "exec", lambda _: pytest.fail("no picker without a screenshot"))
    try:
        page.btn_pick_stop_page.click()
        assert "拾取失败" in page.stop_page_status.text()
        assert messages and messages[0][1] == "warn"
        assert current.launch.stop_page == previous
        assert page.isVisible() and page.isEnabled()
        assert page.btn_pick_stop_page.isEnabled()
    finally:
        page.close()
        page.deleteLater()


def test_capture_timeout_reports_failure_without_blocking(app, monkeypatch):
    import threading
    import time
    from PySide6.QtCore import QTimer
    import studio.picker as picker

    release = threading.Event()
    ticks = []
    monkeypatch.setattr(picker, "find_game_window", lambda *_a, **_k: 123)
    monkeypatch.setattr(picker, "grab_client_bytes", lambda _: release.wait(3) or None)
    timer = QTimer()
    timer.setInterval(5)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(picker.CaptureError, match="超过"):
            picker._capture_blocking(800, 600, "Launcher", delay_ms=0, timeout_ms=80,
                                     raise_on_error=True)
        assert ticks and time.monotonic() - started < 1
    finally:
        timer.stop()
        release.set()
