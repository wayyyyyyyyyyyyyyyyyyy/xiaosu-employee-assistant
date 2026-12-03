"""全局测试夹具：隔离数据目录，禁止读取宿主机真实凭证。"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from xiaosu.web.app import create_app


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEFAULT_MODEL", "mock")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("BRIDGE_TOKEN", "test-bridge-token")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("SECONDARY_API_KEY", raising=False)
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("DINGTALK_CLIENT_ID", raising=False)
    with TestClient(create_app(root=tmp_path, enable_bridge=False)) as browser:
        yield browser


def send_im(client: TestClient, text: str, *, channel: str = "feishu", user: str = "emp-A", chat: str = "grp-1", event: str | None = None) -> dict:
    resp = client.post(
        "/internal/im",
        headers={"X-Bridge-Token": "test-bridge-token"},
        json={
            "channel": channel,
            "user_id": user,
            "chat_id": chat,
            "event_id": event or f"evt-{uuid4().hex}",
            "text": text,
        },
    )
    assert resp.is_success, resp.text
    return resp.json()
