import pytest

from studio import publish


@pytest.fixture(autouse=True)
def isolate_publish_credentials(monkeypatch):
    """临时测试发布只使用测试自己设置的签名密钥。"""
    monkeypatch.delenv(publish.SIGNING_KEY_ENV, raising=False)
    monkeypatch.setattr(publish, "user_signing_setting", lambda: None)
