import pytest

from studio import publish


@pytest.fixture(autouse=True)
def isolate_publish_credentials(monkeypatch):
    """临时测试发布只使用测试自己设置的签名密钥。"""
    monkeypatch.delenv(publish.SIGNING_KEY_ENV, raising=False)
    monkeypatch.setattr(publish, "user_signing_setting", lambda: None)


@pytest.fixture(scope="module", autouse=True)
def close_test_windows():
    """在 QApplication 仍然可用时回收这个模块创建的顶层窗口。"""
    try:
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication
    except ImportError:
        yield
        return
    previous = set(QApplication.topLevelWidgets()) if QApplication.instance() else set()
    yield
    if QApplication.instance():
        for widget in set(QApplication.topLevelWidgets()) - previous:
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
